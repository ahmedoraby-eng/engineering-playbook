"""atl jira-reopen (BASITA-273): back from Released or Ready for Release to an earlier status. Offline with fakes."""

import json

import pytest
from test_atl_done import CLOUD, COMMENTED, MOVED, TOKEN, FakeTransport, client, comment_text, issue

from atl_agent import AtlError
from atl_agent.__main__ import main
from atl_agent.client import AGENTS, RELEASE_HOLD_LABEL, REOPEN_LANES, REOPENERS
from atl_agent.release import HOLD_LABEL
from atl_agent.release_mofa import release_issues

WHY = "Two acceptance criteria were never built."
LABELLED = (204, "")


def moves(*names):
    """Jira's answer: the workflow offers every status from every status, the current one included."""
    names = names or (*REOPEN_LANES, "Closed")
    return (200, json.dumps({"transitions": [{"id": f"{n}1", "to": {"name": s}} for n, s in enumerate(names, 1)]}))


def released(**kw):
    return issue(status=kw.pop("status", "Released"), category="done", kind=kw.pop("kind", "Story"), **kw)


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
    assert client(happy(), "adam").jira_reopen("MOFA-7", to.upper(), WHY) == ("Released", to)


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


def test_the_mofa_release_job_leaves_a_reopened_issue_even_in_ready_for_release():
    class Git:
        def load(self):
            pass

    class Jira:
        def jira_jql(self, jql, limit):
            return {"issues": []}

    held = {
        "key": "MOFA-7",
        "type": "Story",
        "status": "Ready for Release",
        "summary": "[ADO-1] x",
        "labels": [RELEASE_HOLD_LABEL],
        "fix_versions": ["V1"],
    }
    lines, moved, failed = release_issues(Jira(), Git(), issues=[held], versions=frozenset({"V1"}))
    assert lines == ["MOFA-7: left, labelled release-hold"] and not moved and not failed


# ---------- the command ----------


def run(transport, *args, agent="adam"):
    return main([agent, *args, "--cloud-id", CLOUD], token_source=lambda *_: TOKEN, transport=transport)


def test_the_command_reports_the_move(capsys):
    assert run(happy(), "jira-reopen", "MOFA-7", "--to", "In Testing", "--why", WHY) == 0
    assert capsys.readouterr().out == "MOFA-7: Released -> In Testing, labelled release-hold, by Adam\n"


def test_dry_run_checks_everything_and_writes_nothing(capsys):
    transport = FakeTransport(released(), moves())
    assert run(transport, "jira-reopen", "MOFA-7", "--to", "In Testing", "--why", WHY, "--dry-run") == 0
    assert writes(transport) == [] and len(transport.calls) == 2
    assert "would move Released -> In Testing" in capsys.readouterr().out


def test_dry_run_still_refuses(capsys):
    transport = FakeTransport(released(status="In Testing"))
    assert run(transport, "jira-reopen", "MOFA-7", "--to", "Refinement", "--why", WHY, "--dry-run") == 1
    assert "only leaves" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [
        ("jira-reopen", "MOFA-7", "--why", WHY),
        ("jira-reopen", "MOFA-7", "--to", "In Testing"),
        ("jira-reopen", "MOFA-7", "extra", "--to", "In Testing", "--why", WHY),
        ("jira-reopen", "MOFA-7", "--to", "In Testing", "--why", WHY, "--assignee", "malek"),
        ("jira-done", "BASITA-7", "--why", WHY, "--dry-run"),
        ("jira-comment", "MOFA-7", "text", "--dry-run"),
        ("jira-flow", "MOFA-7", "accept", "ok", "--to", "In Testing"),
    ],
)
def test_wrong_options_are_refused_before_any_call(args):
    transport = FakeTransport()
    assert run(transport, *args) == 2
    assert transport.calls == []
