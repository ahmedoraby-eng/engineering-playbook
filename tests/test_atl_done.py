"""atl jira-done (BASITA-178): an agent's own BASITA or ELB issue, In Progress to Done, offline with fakes."""

import base64
import io
import json
import os
import subprocess

import pytest

from atl_agent import AtlClient, AtlError
from atl_agent.__main__ import main
from atl_agent.client import AGENT_GH, JIRA_ACCOUNTS, PR_LIST_LIMIT, PR_REPOS, github_prs, mentions

TOKEN = "tok-" + "d" * 12  # assembled at runtime; not a real credential
CLOUD = "cloud-1"
MALEK = JIRA_ACCOUNTS["malek"]
BASEL = JIRA_ACCOUNTS["basel"]
TALIA = JIRA_ACCOUNTS["talia"]
SHERIF = JIRA_ACCOUNTS["sherif"]


class FakeTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url.split(CLOUD, 1)[1], headers, json.loads(body) if body else None))
        return self.responses.pop(0)


def issue(status="In Progress", category="indeterminate", account=MALEK, labels=(), kind="Task", summary="A ticket"):
    fields = {
        "status": {"name": status, "statusCategory": {"key": category}},
        "assignee": {"accountId": account, "displayName": "Someone"} if account else None,
        "labels": list(labels),
        "issuetype": {"name": kind},
        "summary": summary,
    }
    return (200, json.dumps({"fields": fields}))


MINE = (200, json.dumps({"issues": [{"key": "BASITA-7"}]}))
NOT_MINE = (200, json.dumps({"issues": []}))
TRANSITIONS = (
    200,
    json.dumps(
        {
            "transitions": [
                {"id": "11", "to": {"name": "To Do", "statusCategory": {"key": "new"}}},
                {"id": "31", "to": {"name": "Done", "statusCategory": {"key": "done"}}},
            ]
        }
    ),
)
COMMENTED = (201, "{}")
MOVED = (204, "")


def no_prs(key):
    return []


def prs(*states):
    def source(key):
        return [
            {"repo": "basitasolutions/basita-ops", "number": n, "state": s, "url": f"https://x/pull/{n}"}
            for n, s in enumerate(states, start=1)
        ]

    return source


def client(transport, agent="malek", via=""):
    return AtlClient(agent, CLOUD, TOKEN, transport=transport, via=via)


def happy(*extra):
    return FakeTransport(issue(), MINE, TRANSITIONS, COMMENTED, MOVED, *extra)


def comment_text(call):
    return json.dumps(call[3]["body"], ensure_ascii=False)


# ---------- the move ----------


def test_comments_then_moves_to_the_done_category():
    transport = happy()
    assert client(transport).jira_done("BASITA-7", "Page 123 written.", no_prs) == ("Done", [])
    methods = [(c[0], c[1].split("?")[0]) for c in transport.calls]
    assert methods == [
        ("GET", "/rest/api/3/issue/BASITA-7"),
        ("GET", "/rest/api/3/search/jql"),
        ("GET", "/rest/api/3/issue/BASITA-7/transitions"),
        ("POST", "/rest/api/3/issue/BASITA-7/comment"),
        ("POST", "/rest/api/3/issue/BASITA-7/transitions"),
    ]
    text = comment_text(transport.calls[3])
    assert "Done: Page 123 written." in text and "No pull request mentions BASITA-7." in text
    assert "— Malek (Basita AI)" in text
    assert transport.calls[4][3] == {"transition": {"id": "31"}}


def test_picks_the_transition_by_category_not_by_name():
    moves = (
        200,
        json.dumps({"transitions": [{"id": "77", "to": {"name": "Finished", "statusCategory": {"key": "done"}}}]}),
    )
    transport = FakeTransport(issue(), MINE, moves, COMMENTED, MOVED)
    assert client(transport).jira_done("ELB-3", "Delivered.", no_prs)[0] == "Finished"
    assert transport.calls[-1][3] == {"transition": {"id": "77"}}


def test_all_merged_prs_may_close_and_are_listed():
    transport = happy()
    status, merged = client(transport).jira_done("BASITA-7", "Docs too.", prs("MERGED", "CLOSED", "MERGED"))
    assert status == "Done" and [p["number"] for p in merged] == [1, 3]
    text = comment_text(transport.calls[3])
    assert "https://x/pull/1" in text and "https://x/pull/3" in text and "pull/2" not in text


def test_never_touches_labels_or_deletes():
    transport = happy()
    client(transport).jira_done("BASITA-7", "Done.", no_prs)
    assert all(c[0] in ("GET", "POST") for c in transport.calls)
    assert not any("labels" in json.dumps(c[3] or {}) for c in transport.calls if c[0] == "POST")


def test_maya_closes_her_issue_through_sherif():
    transport = FakeTransport(issue(account=SHERIF, labels=["agent-maya"]), MINE, TRANSITIONS, COMMENTED, MOVED)
    assert client(transport, "maya", "sherif").jira_done("BASITA-7", "Rules page.", no_prs)[0] == "Done"
    assert "— Maya (Basita AI, via Sherif)" in comment_text(transport.calls[3])


def test_sherif_closes_his_own_issue():
    transport = FakeTransport(issue(account=SHERIF), MINE, TRANSITIONS, COMMENTED, MOVED)
    assert client(transport, "sherif").jira_done("ELB-2", "Plan.", no_prs)[0] == "Done"


# ---------- refusals: nothing is written ----------


def refused(transport, message, agent="malek", via="", key="BASITA-7", source=no_prs):
    with pytest.raises(AtlError, match=message):
        client(transport, agent, via).jira_done(key, "Delivered.", source)
    assert not [c for c in transport.calls if c[0] != "GET"]


@pytest.mark.parametrize(
    "key, message",
    [
        ("DFP-4", "DFP issues move through jira-flow"),
        ("OTHER-1", "BASITA, ELB, SLM, MOFA issues only"),
        ("basita-1", "not an"),
    ],
)
def test_refuses_dfp_and_other_projects_before_any_call(key, message):
    transport = FakeTransport()
    refused(transport, message, key=key)
    assert transport.calls == []


def test_refuses_an_empty_why():
    with pytest.raises(AtlError, match="--why"):
        client(FakeTransport()).jira_done("BASITA-7", "  ", no_prs)


@pytest.mark.parametrize(
    "response, message",
    [
        (issue(account=SHERIF), "not Malek; jira-done closes only the agent's own issue"),
        (issue(account=None), "assigned to no one"),
        (issue(kind="Epic"), "an Epic"),
        (issue("To Do", "new"), "only closes an issue In Progress"),
        (issue("Done", "done"), "already Done"),
        (issue(labels=["needs-ahmed"]), "waits for Ahmed"),
        (issue(labels=["Needs-Ahmed"]), "waits for Ahmed"),
    ],
)
def test_refuses_from_the_issue_itself(response, message):
    transport = FakeTransport(response)
    refused(transport, message)
    assert len(transport.calls) == 1


def test_refuses_when_the_token_is_not_the_assignee():
    transport = FakeTransport(issue(), NOT_MINE)
    refused(transport, "not assigned to the user whose token this is")


def test_refuses_an_open_pr():
    transport = FakeTransport(issue(), MINE)
    refused(transport, r"an open PR mentions it \(https://x/pull/2\).*Closes BASITA-7", source=prs("MERGED", "OPEN"))


def test_refuses_an_unknown_pr_state():
    transport = FakeTransport(issue(), MINE)
    refused(transport, "unknown state", source=prs("DRAFT"))


def test_fails_closed_when_prs_cannot_be_read():
    def broken(key):
        raise AtlError("could not read the pull requests of basitasolutions/basita-ops: auth")

    transport = FakeTransport(issue(), MINE)
    refused(transport, "can't tell whether every PR that mentions it is merged", source=broken)


def test_refuses_without_a_done_transition():
    moves = (
        200,
        json.dumps({"transitions": [{"id": "11", "to": {"name": "To Do", "statusCategory": {"key": "new"}}}]}),
    )
    transport = FakeTransport(issue(), MINE, moves)
    refused(transport, "no transition to a Done status")


def test_maya_needs_via_sherif():
    refused(FakeTransport(), "run it as atl maya --via sherif jira-done", agent="maya")


def test_maya_refuses_sherifs_own_issue():
    transport = FakeTransport(issue(account=SHERIF))
    refused(transport, "no 'agent-maya' label", agent="maya", via="sherif")


def test_sherif_refuses_mayas_issue_and_says_how():
    transport = FakeTransport(issue(account=SHERIF, labels=["agent-maya"]))
    refused(transport, "atl maya --via sherif jira-done", agent="sherif")


def test_another_agent_through_via_is_refused():
    refused(FakeTransport(), "without --via", agent="malek", via="sherif")


def test_basel_closes_his_own_issue_as_himself():
    transport = FakeTransport(issue(account=BASEL), MINE, TRANSITIONS, COMMENTED, MOVED)
    assert client(transport, "basel").jira_done("BASITA-247", "Account added.", no_prs)[0] == "Done"
    assert "— Basel (Basita AI)" in comment_text(transport.calls[3])


def test_basel_refuses_an_issue_assigned_to_malek():
    refused(FakeTransport(issue(account=MALEK)), "assigned to", agent="basel")


def test_talia_closes_her_own_issue_as_herself():
    transport = FakeTransport(issue(account=TALIA), MINE, TRANSITIONS, COMMENTED, MOVED)
    assert client(transport, "talia").jira_done("BASITA-247", "Seat added.", no_prs)[0] == "Done"
    assert "— Talia (Basita AI)" in comment_text(transport.calls[3])


def test_a_failed_move_after_the_comment_says_so():
    transport = FakeTransport(issue(), MINE, TRANSITIONS, COMMENTED, (409, "conflict"))
    with pytest.raises(AtlError, match="the comment is posted, but the move to 'Done' failed"):
        client(transport).jira_done("BASITA-7", "Delivered.", no_prs)


# ---------- reading the PRs ----------


def test_mentions_follows_jira_attention():
    assert mentions({"title": "BASITA-7: page"}, "BASITA-7")
    assert mentions({"headRefName": "malek/basita-7-x"}, "BASITA-7")
    assert mentions({"body": "Refs BASITA-7"}, "BASITA-7")
    assert mentions({"body": "closes: basita-7"}, "BASITA-7")
    assert not mentions({"title": "BASITA-78"}, "BASITA-7")
    assert not mentions({"body": "see BASITA-7"}, "BASITA-7")  # a plain mention in the body doesn't count
    assert not mentions({"body": "<!-- Closes BASITA-7 -->"}, "BASITA-7")


class Done:
    def __init__(self, returncode=0, stdout="[]", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def test_github_prs_reads_every_repo_as_the_reader_and_keeps_the_mentions():
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        repo = command[command.index("-R") + 1]
        pr = {"number": 5, "title": "BASITA-7 x" if "ops" in repo else "other", "state": "MERGED", "url": "u"}
        return Done(stdout=json.dumps([pr]))

    found = github_prs("BASITA-7", run)
    assert [c[:4] for c in calls] == [[AGENT_GH, "reader", "pr", "list"]] * len(PR_REPOS)
    assert [c[c.index("-R") + 1] for c in calls] == list(PR_REPOS)
    assert all(c[c.index("--state") + 1] == "all" for c in calls)
    assert not any(c[0] == "gh" for c in calls)  # never the Mac's own gh login
    assert found == [{"repo": "basitasolutions/basita-ops", "number": 5, "state": "MERGED", "url": "u"}]


def test_agent_gh_is_the_playbooks_own_script():
    assert AGENT_GH.endswith("/scripts/agent-gh") and os.path.isabs(AGENT_GH) and os.path.isfile(AGENT_GH)


@pytest.mark.parametrize(
    "answer, message",
    [
        (Done(returncode=1, stderr="HTTP 401"), "HTTP 401"),
        (Done(returncode=1, stderr="agent-gh: refused: basita-reader is not set up yet (S2)"), "not set up yet"),
        (Done(stdout="not json"), "did not answer with JSON"),
        (Done(stdout="{}"), "did not answer with a list"),
        (Done(stdout=json.dumps([{"number": n} for n in range(PR_LIST_LIMIT)])), "more than atl reads"),
    ],
)
def test_github_prs_fails_closed(answer, message):
    with pytest.raises(AtlError, match=message):
        github_prs("BASITA-7", lambda command, **kwargs: answer)


def test_github_prs_fails_closed_without_gh():
    def run(command, **kwargs):
        raise FileNotFoundError("gh")

    with pytest.raises(AtlError, match="could not read"):
        github_prs("BASITA-7", run)

    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 120)

    with pytest.raises(AtlError, match="could not read"):
        github_prs("BASITA-7", slow)


# ---------- the CLI ----------


def run(args, transport, token=None, source=no_prs, stdin=None, monkeypatch=None):
    if stdin is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return main(
        [*args, "--cloud-id", CLOUD], token_source=token or (lambda a, p: TOKEN), transport=transport, pr_source=source
    )


def test_cli_closes_and_prints(capsys):
    transport = happy()
    assert run(["malek", "jira-done", "BASITA-7", "--why", "Runbook page."], transport) == 0
    assert capsys.readouterr().out.strip() == "BASITA-7 -> Done, no PR, by Malek"


def test_cli_reads_why_from_stdin(monkeypatch):
    transport = happy()
    assert (
        run(["malek", "jira-done", "BASITA-7", "--why", "-"], transport, stdin="From stdin.", monkeypatch=monkeypatch)
        == 0
    )
    assert "From stdin." in comment_text(transport.calls[3])


def test_cli_maya_goes_through_sherif():
    seen = []

    def token(agent, product):
        seen.append((agent, product))
        return TOKEN

    transport = FakeTransport(issue(account=SHERIF, labels=["agent-maya"]), MINE, TRANSITIONS, COMMENTED, MOVED)
    assert run(["maya", "--via", "sherif", "jira-done", "BASITA-7", "--why", "W."], transport, token) == 0
    assert seen == [("sherif", "jira")]
    assert base64.b64decode(transport.calls[0][2]["Authorization"].split()[1]).decode().startswith("sherif@")


def test_cli_refusal_exits_1(capsys):
    transport = FakeTransport()
    assert run(["malek", "jira-done", "DFP-1", "--why", "W."], transport) == 1
    assert "jira-flow" in capsys.readouterr().err and transport.calls == []


@pytest.mark.parametrize(
    "args",
    [
        ["malek", "jira-done", "BASITA-7"],
        ["malek", "jira-done", "BASITA-7", "--why", " "],
        ["malek", "jira-done", "BASITA-7", "text", "--why", "W."],
        ["malek", "jira-done", "BASITA-7", "--why", "W.", "--add-label", "x"],
        ["malek", "jira-done", "BASITA-7", "--why", "W.", "--mention", "acc"],
        ["malek", "jira-done", "BASITA-7", "--why", "W.", "--assignee", "adam"],
        ["malek", "jira-comment", "BASITA-7", "text", "--why", "W."],
        ["malek", "jira-start", "BASITA-7", "--why", "W."],
    ],
)
def test_cli_wrong_arguments_exit_2_and_send_nothing(args):
    transport = FakeTransport()
    assert run(args, transport) == 2
    assert transport.calls == []


def test_jira_done_fails_closed_while_the_reader_is_pending():
    def pending(command, **kwargs):
        return Done(returncode=1, stderr="agent-gh: refused: basita-reader is not set up yet (Ahmed's setup S2)")

    transport = FakeTransport(issue(), MINE)
    refused(transport, "can't tell.*basita-reader is not set up yet", source=lambda key: github_prs(key, pending))


# ---------- SLM (SLM-11): Released is its only Done status ----------

SLM_MOVES = (
    200,
    json.dumps(
        {
            "transitions": [
                {"id": "11", "to": {"name": "Refinement", "statusCategory": {"key": "new"}}},
                {"id": "3", "to": {"name": "In Testing", "statusCategory": {"key": "indeterminate"}}},
                {"id": "9", "to": {"name": "Closed", "statusCategory": {"key": "done"}}},
                {"id": "4", "to": {"name": "Released", "statusCategory": {"key": "done"}}},
            ]
        }
    ),
)


def test_slm_closes_to_released_even_when_another_done_status_comes_first():
    transport = FakeTransport(issue("In Development"), MINE, SLM_MOVES, COMMENTED, MOVED)
    assert client(transport).jira_done("SLM-3", "Shipped by hand.", no_prs)[0] == "Released"
    assert transport.calls[-1][3] == {"transition": {"id": "4"}}


def test_slm_without_a_released_transition_writes_nothing():
    moves = (
        200,
        json.dumps({"transitions": [{"id": "9", "to": {"name": "Closed", "statusCategory": {"key": "done"}}}]}),
    )
    refused(FakeTransport(issue("In Testing"), MINE, moves), "no transition to 'Released'", key="SLM-3")


def test_slm_repo_is_read_for_prs():
    assert "ahmedoraby-eng/smart-library-management-system" in PR_REPOS


# ---------- MOFA (Mazeed delivery plan D-13; Ahmed's standing OK D23a): only a ticket with no ADO mirror ----------

MOFA_MINE = (200, json.dumps({"issues": [{"key": "MOFA-86"}]}))
ADAM = JIRA_ACCOUNTS["adam"]


def test_mofa_ticket_labelled_no_ado_closes():
    transport = FakeTransport(
        issue("In Development", account=ADAM, labels=("no-ado",)), MOFA_MINE, TRANSITIONS, COMMENTED, MOVED
    )
    assert client(transport, "adam").jira_done("MOFA-86", "Delivered, ancestor of GB c21b766.", no_prs)[0] == "Done"
    assert transport.calls[-1][3] == {"transition": {"id": "31"}}
    assert "— Adam (Basita AI)" in comment_text(transport.calls[3])


@pytest.mark.parametrize("labels", [(), ("backend",), ("ado-mirror",)])
def test_mofa_ticket_without_no_ado_is_refused_before_any_write(labels):
    transport = FakeTransport(issue("In Development", account=ADAM, labels=labels))
    refused(transport, "no 'no-ado' label.*Ahmed's", agent="adam", key="MOFA-86")


def test_mofa_still_honours_needs_ahmed_and_ownership_and_open_prs():
    held = FakeTransport(issue("In Development", account=ADAM, labels=("no-ado", "needs-ahmed")))
    refused(held, "waits for Ahmed", agent="adam", key="MOFA-86")
    others = FakeTransport(issue("In Development", account=MALEK, labels=("no-ado",)))
    refused(others, "assigned to", agent="adam", key="MOFA-86")
    pr_open = FakeTransport(issue("In Development", account=ADAM, labels=("no-ado",)), MOFA_MINE)
    refused(pr_open, "an open PR mentions it", agent="adam", key="MOFA-86", source=prs("OPEN"))


def test_dfp_is_still_refused_even_though_mofa_is_not():
    refused(FakeTransport(), "DFP issues move through jira-flow", key="DFP-4")


@pytest.mark.parametrize(
    "labels, summary, message",
    [
        (("no-ado", "ado-mirror"), "Plain", "label 'ado-mirror'"),
        (("no-ado", "Ado-Mirror"), "Plain", "label 'ado-mirror'"),
        (("no-ado", "ado-story"), "Plain", "label 'ado-story'"),
        (("no-ado", "ado-epic"), "Plain", "label 'ado-epic'"),
        (("no-ado", "ado-12"), "Plain", "label 'ado-12'"),
        (("no-ado", "ado-epic-1442", "ado-theme-1441", "ado-mirror"), "Plain", "label 'ado-mirror'"),
        (("no-ado", "ado-theme-1441", "ado-story"), "Plain", "label 'ado-story'"),
        (("no-ado", "ado-epic-12x"), "Plain", "label 'ado-epic-12x'"),
        (("no-ado",), "[ADO-12] x", "summary starting"),
        (("no-ado",), "  [ado-1455] Title", "summary starting"),
    ],
)
def test_mofa_no_ado_label_is_not_proof_when_the_ticket_shows_an_ado_mirror(labels, summary, message):
    transport = FakeTransport(issue("In Development", account=ADAM, labels=labels, summary=summary))
    refused(transport, message, agent="adam", key="MOFA-86")


@pytest.mark.parametrize(
    "labels",
    [
        ("no-ado", "ado-epic-1442", "ado-theme-1441"),
        ("no-ado", "Ado-Theme-1441"),
        ("agent-picked", "no-ado", "ado-epic-7"),
    ],
)
def test_mofa_lineage_labels_only_do_not_count_as_a_mirror(labels):
    # Real MOFA scheme: a mirrored ticket carries ado-mirror + ado-story|task|feature; ado-theme-<n> / ado-epic-<n> only
    # name the mirrored parent of a ticket that has no mirror of its own (MOFA-86, MOFA-91).
    transport = FakeTransport(
        issue("In Development", account=ADAM, labels=labels), MOFA_MINE, TRANSITIONS, COMMENTED, MOVED
    )
    assert client(transport, "adam").jira_done("MOFA-86", "Delivered.", no_prs)[0] == "Done"


def test_mofa_summary_that_only_mentions_ado_later_is_fine():
    transport = FakeTransport(
        issue("In Development", account=ADAM, labels=("no-ado",), summary="Fix the [ADO-12] import note"),
        MOFA_MINE,
        TRANSITIONS,
        COMMENTED,
        MOVED,
    )
    assert client(transport, "adam").jira_done("MOFA-86", "Delivered.", no_prs)[0] == "Done"
