"""atl jira-reopen (BASITA-273): back from Released or Ready for Release to an earlier status. Offline with fakes."""

import json

import pytest
from test_atl_done import CLOUD, COMMENTED, MOVED, TOKEN, FakeTransport, client, comment_text, issue

from atl_agent import AtlError
from atl_agent.__main__ import main
from atl_agent.client import AGENTS, JIRA_ACCOUNTS, RELEASE_HOLD_LABEL, REOPEN_LANES, REOPEN_QUEUED, REOPENERS
from atl_agent.release import HOLD_LABEL
from atl_agent.release_mofa import release_issues
from atl_agent.reopen import parse_list

WHY = "Two acceptance criteria were never built."
LABELLED = (204, "")


def moves(*names):
    """Jira's answer: the workflow offers every status from every status, the current one included."""
    names = names or (*REOPEN_LANES, "Closed")
    return (200, json.dumps({"transitions": [{"id": f"{n}1", "to": {"name": s}} for n, s in enumerate(names, 1)]}))


def released(**kw):
    versions = kw.pop("versions", [{"name": "V1", "released": False}])
    parent = kw.pop("parent", None)
    code, body = issue(status=kw.pop("status", "Released"), category="done", kind=kw.pop("kind", "Story"), **kw)
    data = json.loads(body)
    data["fields"].update(fixVersions=versions, parent={"key": parent} if parent else None)
    return code, json.dumps(data)


def happy(**kw):
    return FakeTransport(released(**kw), moves(), LABELLED, COMMENTED, MOVED)


def writes(transport):
    return [(c[0], c[1].split("?")[0], c[3]) for c in transport.calls if c[0] != "GET"]


def refused(transport, text, key="MOFA-7", to="In Development", why=WHY, agent="adam", via=""):
    with pytest.raises(AtlError) as error:
        client(transport, agent, via).jira_reopen(key, to, why)
    assert text in str(error.value)
    assert writes(transport) == []


# ---------- the move ----------


@pytest.mark.parametrize("agent", REOPENERS)
@pytest.mark.parametrize("key", ["MOFA-7", "DFP-7"])
def test_holds_then_comments_then_moves(agent, key):
    transport = happy()
    assert client(transport, agent).jira_reopen(key, "In Development", WHY) == ("Released", "In Development")
    sent = writes(transport)
    assert [(m, u) for m, u, _ in sent] == [
        ("PUT", f"/rest/api/3/issue/{key}"),
        ("POST", f"/rest/api/3/issue/{key}/comment"),
        ("POST", f"/rest/api/3/issue/{key}/transitions"),
    ]
    assert sent[0][2] == {"update": {"labels": [{"add": "release-hold"}]}}
    text = comment_text(transport.calls[3])
    assert "Reopened: Released -> In Development. " + WHY in text
    assert f"— {agent.capitalize()} (Basita AI)" in text
    assert sent[2][2] == {"transition": {"id": "31"}}


@pytest.mark.parametrize("to", REOPEN_LANES[:-1])
def test_released_goes_back_to_every_earlier_status(to):
    assert client(happy(), "adam").jira_reopen("DFP-7", to.upper(), WHY) == ("Released", to)


def test_ready_for_release_goes_back_too():
    transport = happy(status="Ready for Release")
    assert client(transport, "adam").jira_reopen("MOFA-7", "In Testing", WHY) == ("Ready for Release", "In Testing")


def test_an_issue_already_held_is_not_labelled_twice():
    transport = FakeTransport(released(labels=["release-hold", "agent-picked"]), moves(), COMMENTED, MOVED)
    client(transport, "adam").jira_reopen("MOFA-7", "In Testing", WHY)
    assert [w[0] for w in writes(transport)] == ["POST", "POST"]


# ---------- refusals, all before any write ----------


@pytest.mark.parametrize("agent", [a for a in AGENTS if a not in REOPENERS])
def test_other_agents_are_refused_before_any_call(agent):
    transport = FakeTransport()
    refused(transport, "jira-reopen is for Adam or Talia", agent=agent, via="sherif" if agent == "maya" else "")
    assert transport.calls == []


@pytest.mark.parametrize("key", ["BASITA-7", "ELB-7", "SLM-7"])
def test_other_projects_are_refused(key):
    refused(FakeTransport(), "is for DFP and MOFA issues only", key=key)


@pytest.mark.parametrize("key", ["mofa-7", "MOFA", "MOFA-7/../DFP-1"])
def test_a_bad_key_is_refused(key):
    refused(FakeTransport(), "is not an issue key", key=key)


def test_an_empty_reason_is_refused():
    refused(FakeTransport(), "say why", why="  \n")


@pytest.mark.parametrize("to", ["Released", "Closed", "Done", ""])
def test_a_target_that_is_not_a_working_status_is_refused(to):
    refused(FakeTransport(), "is not a status to reopen to", to=to)


@pytest.mark.parametrize("status", ["In Testing", "Ready for Acceptance", "Refinement", "Closed"])
def test_any_other_source_status_is_refused(status):
    refused(FakeTransport(released(status=status)), "only leaves Ready for Release or Released")


def test_ready_for_release_to_itself_is_refused():
    refused(FakeTransport(released(status="Ready for Release")), "is not earlier than", to="Ready for Release")


def test_an_epic_is_refused():
    refused(FakeTransport(released(kind="Epic")), "an Epic is never worked as a ticket")


def test_a_workflow_without_the_move_is_refused():
    refused(FakeTransport(released(), moves("Released", "Closed")), "no transition to 'In Development'")


# ---------- failures ----------


def test_a_failed_label_stops_before_the_comment_and_the_move():
    transport = FakeTransport(released(), moves(), (403, "{}"))
    with pytest.raises(AtlError):
        client(transport, "adam").jira_reopen("MOFA-7", "In Testing", WHY)
    assert [w[0] for w in writes(transport)] == ["PUT"]


def test_a_failed_move_says_what_was_written_and_a_second_run_finishes():
    transport = FakeTransport(released(), moves(), LABELLED, COMMENTED, (500, "{}"))
    with pytest.raises(AtlError, match="labelled 'release-hold' and commented, but the move"):
        client(transport, "adam").jira_reopen("MOFA-7", "In Testing", WHY)
    again = FakeTransport(released(labels=["release-hold"]), moves(), COMMENTED, MOVED)
    assert client(again, "adam").jira_reopen("MOFA-7", "In Testing", WHY) == ("Released", "In Testing")


# ---------- a reopened issue is not released again ----------


def test_the_label_is_the_one_the_release_jobs_skip():
    assert RELEASE_HOLD_LABEL == HOLD_LABEL


class Board:
    """One issue in a fake Jira that keeps what is written to it, read by jira_reopen and by the release job."""

    def __init__(self, status="Released"):
        self.status, self.labels, self.calls = status, ["agent-picked"], []

    def __call__(self, method, url, headers, body):
        path, sent = url.split(CLOUD, 1)[1], json.loads(body) if body else None
        self.calls.append((method, path, headers, sent))
        if method == "PUT":
            self.labels += [x["add"] for x in sent["update"]["labels"]]
        elif method == "POST" and path.endswith("/transitions"):
            self.status = REOPEN_LANES[int(sent["transition"]["id"][:-1]) - 1]
        elif method == "GET":
            return moves() if path.endswith("/transitions") else released(status=self.status, labels=self.labels)
        return (200, "{}")

    def jira_jql(self, jql, limit):
        return {"issues": [self.as_read()]}

    def as_read(self):
        return {
            "key": "MOFA-7",
            "type": "Story",
            "status": self.status,
            "summary": "[ADO-1] x",
            "labels": self.labels,
            "fix_versions": ["V1"],
        }


class Shipped:
    """Git evidence that would release the issue: one commit, and it is in main."""

    def load(self):
        pass

    def claimed_evidence(self, key):
        return ["abc1234"], [], []

    def evidence(self, key, ado):
        return ["abc1234"], []


def release_run(board):
    records = []
    lines, moved, failed = release_issues(
        board, Shipped(), dry_run=True, issues=[board.as_read()], versions=frozenset({"V1"}), records=records
    )
    assert not failed
    return records[0]["verdict"], records[0]["reason"]


def test_the_release_job_would_release_this_issue_without_the_label():
    """The control: the same issue and evidence, accepted and not held, is released."""
    assert release_run(Board("Ready for Release")) == ("release", "ok")


@pytest.mark.parametrize("start", ["Released", "Ready for Release"])
@pytest.mark.parametrize("to", ["In Development", "Ready for Testing"])
def test_the_release_job_never_puts_a_reopened_issue_back(start, to):
    board = Board(start)
    client(board, "adam").jira_reopen("MOFA-7", to, WHY)
    assert board.status == to
    assert release_run(board) == ("left", "wrong_status")
    board.status = "Ready for Release"  # worked again and accepted again
    assert release_run(board) == ("left", "release_hold")


# ---------- the assignee and agent-hold ----------


def test_the_assignee_and_both_labels_go_in_one_request_before_the_move():
    transport = happy()
    client(transport, "adam").jira_reopen("DFP-7", "Refinement", WHY, assignee="none", agent_hold=True)
    sent = writes(transport)
    assert [w[0] for w in sent] == ["PUT", "POST", "POST"]
    assert sent[0][2] == {
        "fields": {"assignee": None},
        "update": {"labels": [{"add": "release-hold"}, {"add": "agent-hold"}]},
    }
    assert "no agent starts on it" in comment_text(transport.calls[3])


def test_a_name_assigns_and_agent_hold_is_not_added_where_nothing_starts():
    transport = happy()
    client(transport, "adam").jira_reopen("MOFA-7", "In Development", WHY, assignee="Malek", agent_hold=True)
    assert writes(transport)[0][2] == {
        "fields": {"assignee": {"accountId": JIRA_ACCOUNTS["malek"]}},
        "update": {"labels": [{"add": "release-hold"}]},
    }


@pytest.mark.parametrize("agent,who,text", [("talia", "adam", "does not assign"), ("adam", "nobody", "no Jira seat")])
def test_a_wrong_assignee_is_refused_before_any_call(agent, who, text):
    transport = FakeTransport()
    with pytest.raises(AtlError, match=text):
        client(transport, agent).jira_reopen("DFP-7", "Refinement", WHY, assignee=who)
    assert transport.calls == []


def test_queued_statuses_are_lanes():
    assert set(REOPEN_QUEUED) < set(REOPEN_LANES) and "In Development" not in REOPEN_QUEUED


# ---------- the Fix Version, and MOFA's Refinement ----------

NO_VERSION = [[], [{"name": "V0", "released": True}]]


@pytest.mark.parametrize("versions", NO_VERSION)
@pytest.mark.parametrize("to", ["Ready for Development", "In Development"])
@pytest.mark.parametrize("dry", [False, True])
def test_development_needs_an_unreleased_fix_version(to, versions, dry):
    transport = FakeTransport(released(versions=versions), moves())
    with pytest.raises(AtlError, match=f"no unreleased Fix Version.*goes to {to}"):
        client(transport, "adam").jira_reopen("DFP-7", to, WHY, dry_run=dry)
    assert writes(transport) == []


def test_a_subtask_uses_its_parents_fix_version():
    parent = (200, json.dumps({"fields": {"fixVersions": [{"name": "V1", "released": False}]}}))
    ok = FakeTransport(
        released(kind="Subtask", versions=[], parent="DFP-1"), parent, moves(), LABELLED, COMMENTED, MOVED
    )
    assert client(ok, "adam").jira_reopen("DFP-7", "In Development", WHY)[1] == "In Development"
    none = (200, json.dumps({"fields": {"fixVersions": []}}))
    refused(FakeTransport(released(kind="Subtask", versions=[], parent="DFP-1"), none), "its parent DFP-1 has no")


def test_other_targets_only_get_a_note(capsys):
    transport = FakeTransport(released(versions=[], labels=["agent-picked"]), moves())
    assert run(transport, "jira-reopen", "DFP-7", "--to", "In Testing", "--why", WHY, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "; note: no unreleased Fix Version; note: still labelled agent-picked" in out


def test_mofa_never_goes_back_to_refinement(tmp_path, capsys):
    transport = FakeTransport()
    refused(transport, "never goes back to Refinement", to="refinement")
    text = f"{HEAD}| MOFA-7 | Released | refinement | none | x |\n"
    assert listed(tmp_path, transport, "--dry-run", text=text) == 1
    assert transport.calls == [] and "never goes back to Refinement" in capsys.readouterr().err


# ---------- the list ----------

HEAD = "| Ticket | From | To | Assignee | Reason |\n|---|---|---|---|---|\n"
LIST = f"""# A list

## Build again
{HEAD}| DFP-1 | Released | In Development | malek | First gap |

## Wait
{HEAD}| DFP-2 | Ready for Release | refinement | none | Second gap |
| DFP-3 | Released | Refinement | keep | Third gap |
"""


def listed(tmp_path, transport, *args, text=LIST, agent="adam"):
    path = tmp_path / "list.md"
    path.write_text(text, encoding="utf-8")
    return run(transport, "jira-reopen", str(path), "--list", *args, agent=agent)


def test_the_list_dry_run_prints_every_ticket_and_writes_nothing(tmp_path, capsys):
    transport = FakeTransport(
        released(), moves(), released(status="Ready for Release"), moves(), released(status="In Testing")
    )
    assert listed(tmp_path, transport, "--dry-run") == 0
    assert writes(transport) == []
    queued = "(a status the agent queues start work from)"
    assert capsys.readouterr().out.splitlines() == [
        "would move  DFP-1: Released -> In Development, assigned to Malek, +release-hold",
        "    reason: First gap",
        f"would move  DFP-2: Ready for Release -> Refinement, unassigned, +release-hold {queued}",
        "    reason: Second gap",
        "SKIPPED  DFP-3: now in 'In Testing', the list says 'Released' (target: Refinement)",
        "    reason: Third gap",
        "3 tickets: 2 would move, 1 skipped, 0 failed. Dry run: nothing was written.",
    ]


def test_released_is_not_ready_for_release_on_the_list(tmp_path, capsys):
    """Both can be reopened, but a ticket that moved between them since the list was written is still skipped."""
    text = f"{HEAD}| DFP-2 | Ready for Release | Refinement | none | x |\n"
    transport = FakeTransport(released())
    assert listed(tmp_path, transport, text=text) == 0
    assert writes(transport) == [] and "1 skipped" in capsys.readouterr().out


def test_one_failure_does_not_stop_the_others(tmp_path, capsys):
    transport = FakeTransport(
        *(released(), moves(), LABELLED, COMMENTED, (500, "{}")),
        *(released(status="Ready for Release"), moves(), LABELLED, COMMENTED, MOVED),
        *(released(), moves(), LABELLED, COMMENTED, MOVED),
    )
    assert listed(tmp_path, transport, "--agent-hold") == 1
    out = capsys.readouterr().out
    assert "FAILED  DFP-1" in out and "moved  DFP-2" in out and "+release-hold +agent-hold" in out
    assert "3 tickets: 2 moved, 0 skipped, 1 failed." in out and "Dry run" not in out


@pytest.mark.parametrize(
    "row,text",
    [
        ("| 7 | Released | Refinement | none | x |", "'7' is not a DFP or MOFA issue key"),
        ("| BASITA-7 | Released | Refinement | none | x |", "is not a DFP or MOFA issue key"),
        ("| DFP-7 | In Testing | Refinement | none | x |", "From is 'In Testing'"),
        ("| DFP-7 | Released | Closed | none | x |", "'Closed' is not a status before"),
        ("| DFP-7 | Ready for Release | Released | none | x |", "'Released' is not a status before"),
        ("| DFP-7 | Released | Refinement | someone | x |", "Assignee is 'someone'"),
        ("| DFP-7 | Released | Refinement | none | |", "no reason"),
        ("| DFP-7 | Released | Refinement | none | a | b |", "6 cells, not 5"),
        ("| DFP-1 | Released | Refinement | none | again |", "on the list twice"),
    ],
)
def test_one_wrong_row_refuses_the_whole_list_before_any_call(tmp_path, capsys, row, text):
    transport = FakeTransport()
    good = "| DFP-1 | Released | Refinement | none | fine |\n"
    assert listed(tmp_path, transport, text=HEAD + good + row + "\n") == 1
    assert transport.calls == []
    err = capsys.readouterr().err
    assert "line 4: " in err and text in err


@pytest.mark.parametrize(
    "text", ["no table here", "| Ticket | From | Reason |\n|---|---|---|\n| DFP-1 | Released | x |"]
)
def test_a_list_without_the_right_table_is_refused(text):
    with pytest.raises(AtlError):
        parse_list(text)


def test_only_adam_and_talia_run_a_list(tmp_path, capsys):
    transport = FakeTransport()
    text = f"{HEAD}| DFP-1 | Released | Refinement | keep | x |\n"
    assert listed(tmp_path, transport, text=text, agent="basel") == 1
    assert transport.calls == [] and "is for Adam or Talia, not Basel" in capsys.readouterr().err


@pytest.mark.parametrize("dry", [(), ("--dry-run",)])
def test_a_list_talia_may_not_fully_run_is_refused_whole(tmp_path, capsys, dry):
    """Only its last row names an assignee: the rows before it are not moved either."""
    transport = FakeTransport()
    text = f"{HEAD}| DFP-1 | Released | In Testing | keep | x |\n| DFP-2 | Released | In Testing | none | y |\n"
    assert listed(tmp_path, transport, *dry, text=text, agent="talia") == 1
    assert transport.calls == [] and "does not assign" in capsys.readouterr().err


def test_talia_runs_a_list_that_assigns_nobody(tmp_path, capsys):
    text = f"{HEAD}| DFP-1 | Released | In Testing | keep | x |\n"
    assert listed(tmp_path, happy(), text=text, agent="talia") == 0
    assert "1 moved" in capsys.readouterr().out


def test_a_missing_list_file_is_an_error(capsys):
    assert run(FakeTransport(), "jira-reopen", "/nowhere/list.md", "--list") == 1
    assert "atl: " in capsys.readouterr().err


# ---------- the command ----------


def run(transport, *args, agent="adam"):
    return main([agent, *args, "--cloud-id", CLOUD], token_source=lambda *_: TOKEN, transport=transport)


def test_the_command_reports_the_move(capsys):
    assert run(happy(), "jira-reopen", "MOFA-7", "--to", "In Testing", "--why", WHY) == 0
    assert capsys.readouterr().out == "moved  MOFA-7: Released -> In Testing, +release-hold\n"


def test_dry_run_checks_everything_and_writes_nothing(capsys):
    transport = FakeTransport(released(), moves())
    assert run(transport, "jira-reopen", "MOFA-7", "--to", "In Testing", "--why", WHY, "--dry-run") == 0
    assert writes(transport) == [] and len(transport.calls) == 2
    assert "would move  MOFA-7: Released -> In Testing" in capsys.readouterr().out


def test_dry_run_still_refuses(capsys):
    transport = FakeTransport(released(status="In Testing"))
    assert run(transport, "jira-reopen", "DFP-7", "--to", "Refinement", "--why", WHY, "--dry-run") == 1
    assert "only leaves" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [
        ("jira-reopen", "MOFA-7", "--why", WHY),
        ("jira-reopen", "MOFA-7", "--to", "In Testing"),
        ("jira-reopen", "MOFA-7", "extra", "--to", "In Testing", "--why", WHY),
        ("jira-reopen", "MOFA-7", "--to", "In Testing", "--why", WHY, "--label", "x"),
        ("jira-reopen", "list.md", "--list", "--to", "In Testing"),
        ("jira-reopen", "list.md", "--list", "--why", WHY),
        ("jira-reopen", "list.md", "--list", "--assignee", "malek"),
        ("jira-comment", "MOFA-7", "text", "--agent-hold"),
        ("jira-start", "BASITA-7", "--list"),
        ("jira-done", "BASITA-7", "--why", WHY, "--dry-run"),
        ("jira-comment", "MOFA-7", "text", "--dry-run"),
        ("jira-flow", "MOFA-7", "accept", "ok", "--to", "In Testing"),
    ],
)
def test_wrong_options_are_refused_before_any_call(args):
    transport = FakeTransport()
    assert run(transport, *args) == 2
    assert transport.calls == []
