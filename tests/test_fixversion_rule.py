"""The Fix Version rule (Ahmed, 24/11/2026, decision 21): jira-start refuses an in-scope issue with no unreleased
Fix Version; jira-ready only warns; one shared scope list."""

import json

import pytest

from atl_agent import AtlClient, AtlError
from atl_agent.client import ADAM_ACCOUNT, SALMA_ACCOUNT
from atl_agent.fixversion import has_unreleased, in_scope, load_scope

TOKEN = "tok-" + "x" * 12


class FakeTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url.split("/jira/cloud-1")[-1], json.loads(body) if body else None))
        return self.responses.pop(0)


def client(transport, agent="malek"):
    return AtlClient(agent, "cloud-1", TOKEN, transport=transport)


def issue(kind="Story", versions=(), labels=(), status="Ready for Development", category="new", parent=None):
    fields = {
        "status": {"name": status, "statusCategory": {"key": category}},
        "labels": list(labels),
        "issuetype": {"name": kind},
        "fixVersions": list(versions),
    }
    if parent:
        fields["parent"] = {"key": parent}
    return (200, json.dumps({"fields": fields}))


OPEN = {"id": "7", "name": "0.3.2", "released": False}
DONE = {"id": "6", "name": "0.3.1", "released": True}
MOVES = (
    200,
    json.dumps(
        {"transitions": [{"id": "21", "to": {"name": "In Development", "statusCategory": {"key": "indeterminate"}}}]}
    ),
)


@pytest.mark.parametrize("versions", [(), (DONE,)])
@pytest.mark.parametrize("kind", ["Story", "Task", "Bug"])
def test_start_refuses_an_in_scope_issue_without_an_unreleased_version(kind, versions):
    transport = FakeTransport(issue(kind, versions))
    with pytest.raises(AtlError, match="no unreleased Fix Version"):
        client(transport).jira_start("DFP-9")
    assert len(transport.calls) == 1  # nothing written, no transition read


def test_start_with_an_unreleased_version_goes_on():
    transport = FakeTransport(issue("Story", (DONE, OPEN)), MOVES, (204, ""), (204, ""))
    assert client(transport).jira_start("DFP-9") == "In Development"


@pytest.mark.parametrize(
    ("key", "kind", "labels"),
    [
        ("DFP-9", "Epic", ()),
        ("ELB-9", "Story", ("milestone",)),
        ("ELB-9", "Task", ("project-plan",)),
        ("ELB-9", "Task", ("ahmed-decision", "x")),
        ("BASITA-9", "Task", ()),
    ],
)
def test_start_leaves_out_of_scope_issues_alone(key, kind, labels):
    transport = FakeTransport(issue(kind, (), labels), MOVES, (204, ""), (204, ""))
    assert client(transport).jira_start(key) == "In Development"


def test_a_subtask_uses_its_parents_version():
    ok = FakeTransport(
        issue("Subtask", (), parent="DFP-1"),
        (200, json.dumps({"fields": {"fixVersions": [OPEN]}})),
        MOVES,
        (204, ""),
        (204, ""),
    )
    assert client(ok).jira_start("DFP-2") == "In Development"
    assert ok.calls[1][1] == "/rest/api/3/issue/DFP-1?fields=fixVersions"
    # its own version does not count, the parent's does
    bad = FakeTransport(
        issue("Subtask", (OPEN,), parent="DFP-1"), (200, json.dumps({"fields": {"fixVersions": [DONE]}}))
    )
    with pytest.raises(AtlError, match="its parent DFP-1 has no unreleased Fix Version"):
        client(bad).jira_start("DFP-2")


def refining(versions, kind="Story", labels=(), parent=None):
    doc = {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "AC1 It works."}]}]}
    fields = {
        "status": {"name": "Refinement"},
        "issuetype": {"name": kind},
        "fixVersions": list(versions),
        "description": doc,
        "labels": list(labels),
    }
    if parent:
        fields["parent"] = {"key": parent}
    return (200, json.dumps({"fields": fields}))


@pytest.mark.parametrize("versions", [(), (DONE,)])
def test_ready_refuses_without_an_unreleased_version_and_writes_nothing(versions):
    transport = FakeTransport(refining(versions))
    with pytest.raises(AtlError) as error:
        client(transport, "adam").jira_ready("DFP-88", "malek")
    assert "no unreleased Fix Version" in str(error.value) and "assign it to Adam again" in str(error.value)
    assert len(transport.calls) == 1


def test_ready_with_a_version_moves():
    transport = FakeTransport(
        refining((OPEN,)),
        (200, json.dumps({"transitions": [{"id": "3", "to": {"name": "Ready for Development"}}]})),
        (204, ""),
        (204, ""),
    )
    c = client(transport, "adam")
    c._assignee_account = lambda name: "712020:e4253d3d-fed6-43d0-bbcb-acaf9b299bc3"
    assert c.jira_ready("DFP-88", "malek") == "Ready for Development"


def test_ready_leaves_out_of_scope_issues_alone():
    transport = FakeTransport(
        refining((), kind="Story", labels=["milestone"]),
        (200, json.dumps({"transitions": [{"id": "3", "to": {"name": "Ready for Development"}}]})),
        (204, ""),
        (204, ""),
    )
    c = client(transport, "adam")
    c._assignee_account = lambda name: "712020:e4253d3d-fed6-43d0-bbcb-acaf9b299bc3"
    assert c.jira_ready("DFP-88", "malek") == "Ready for Development"


def test_ready_for_a_subtask_uses_its_parents_version():
    bad = FakeTransport(
        refining((OPEN,), kind="Subtask", parent="DFP-1"), (200, json.dumps({"fields": {"fixVersions": [DONE]}}))
    )
    with pytest.raises(AtlError, match="its parent DFP-1 has no unreleased Fix Version"):
        client(bad, "adam").jira_ready("DFP-88", "malek")
    ok = FakeTransport(
        refining((), kind="Subtask", parent="DFP-1"),
        (200, json.dumps({"fields": {"fixVersions": [OPEN]}})),
        (200, json.dumps({"transitions": [{"id": "3", "to": {"name": "Ready for Development"}}]})),
        (204, ""),
        (204, ""),
    )
    c = client(ok, "adam")
    c._assignee_account = lambda name: "712020:e4253d3d-fed6-43d0-bbcb-acaf9b299bc3"
    assert c.jira_ready("DFP-88", "malek") == "Ready for Development"


def test_the_scope_file_is_valid_and_matches_the_rule():
    scope = load_scope()
    assert scope["projects"] == ["DFP", "ELB", "MOFA"]
    assert scope["issue_types"] == ["Story", "Task", "Bug", "Subtask"]
    assert set(scope["exclude_labels"]) == {"milestone", "project-plan", "ahmed-decision"}
    assert "In Development" in scope["guarded_statuses"] and "Ready for Development" in scope["ready_statuses"]
    assert in_scope("DFP-1", "Story", [], scope) and not in_scope("DFP-1", "Epic", [], scope)
    assert has_unreleased([DONE, OPEN]) and not has_unreleased([DONE]) and not has_unreleased(None)


def test_unready_sends_a_ready_issue_back_to_refinement_for_adam():
    transport = FakeTransport(
        (200, json.dumps({"fields": {"status": {"name": "Ready for Development", "statusCategory": {"key": "new"}}}})),
        (200, json.dumps({"transitions": [{"id": "9", "to": {"name": "Refinement"}}]})),
        (204, ""),
        (204, ""),
    )
    assert client(transport, "adam").jira_flow("DFP-5", "unready") == "Refinement"
    assert transport.calls[-2][2] == {"accountId": "712020:74556401-e243-4c53-9f59-75f28fdf6cec"}


def test_unready_is_adams_and_leaves_only_ready_for_development():
    with pytest.raises(AtlError, match="is for Adam"):
        client(FakeTransport(), "malek").jira_flow("DFP-5", "unready")
    transport = FakeTransport(
        (
            200,
            json.dumps({"fields": {"status": {"name": "In Development", "statusCategory": {"key": "indeterminate"}}}}),
        )
    )
    with pytest.raises(AtlError, match="only leaves 'Ready for Development'"):
        client(transport, "adam").jira_flow("DFP-5", "unready")


def test_mofa_is_in_the_fix_version_scope():
    scope = load_scope()
    assert in_scope("MOFA-1", "Story", [], scope) and in_scope("MOFA-2", "Bug", [], scope)
    assert not in_scope("MOFA-1", "Epic", [], scope)
    assert not in_scope("MOFA-1", "Task", ["project-plan"], scope)


def own(assignee, status="Ready for Development", labels=("test-work",)):
    status_code, body = issue("Task", (OPEN,), labels, status=status)
    data = json.loads(body)
    data["fields"]["assignee"] = {"accountId": assignee}
    return (status_code, json.dumps(data))


def test_salma_starts_her_own_dfp_issue_from_ready_for_development():
    transport = FakeTransport(own(SALMA_ACCOUNT), MOVES, (204, ""), (204, ""))
    assert client(transport, "salma").jira_start("DFP-9") == "In Development"


@pytest.mark.parametrize(
    ("key", "assignee", "status"),
    [
        ("DFP-9", "someone-else", "Ready for Development"),
        ("DFP-9", SALMA_ACCOUNT, "Refinement"),
        ("MOFA-9", SALMA_ACCOUNT, "Ready for Development"),
    ],
)
def test_salma_still_pulls_nothing_else(key, assignee, status):
    transport = FakeTransport(own(assignee, status))
    with pytest.raises(AtlError, match="pulls only from"):
        client(transport, "salma").jira_start(key)
    assert len(transport.calls) == 1


def test_start_reads_a_lowercase_key_like_any_other():
    transport = FakeTransport(own("someone-else"))
    with pytest.raises(AtlError, match="DFP-9: in DFP Salma pulls only from"):
        client(transport, "salma").jira_start("dfp-9")
    assert "/issue/DFP-9?" in transport.calls[0][1]


def submit_replies(assignee, labels=("test-work",)):
    status = (
        200,
        json.dumps({"fields": {"status": {"name": "In Development", "statusCategory": {"key": "indeterminate"}}}}),
    )
    who = (200, json.dumps({"fields": {"assignee": {"accountId": assignee}, "labels": list(labels)}}))
    moves = (200, json.dumps({"transitions": [{"id": "5", "to": {"name": "Ready for Acceptance"}}]}))
    return status, who, moves, (204, ""), (204, "")


def test_salma_submits_her_own_test_work_to_adam():
    transport = FakeTransport(*submit_replies(SALMA_ACCOUNT))
    moved = client(transport, "salma").jira_flow("dfp-9", "submit", settings={})
    assert moved == "Ready for Acceptance"
    assert transport.calls[3][2] == {"accountId": ADAM_ACCOUNT}


@pytest.mark.parametrize(("key", "assignee"), [("DFP-9", "someone-else"), ("MOFA-9", SALMA_ACCOUNT)])
def test_salma_submits_nothing_else(key, assignee):
    transport = FakeTransport(*submit_replies(assignee))
    with pytest.raises(AtlError, match="only a DFP issue assigned to her"):
        client(transport, "salma").jira_flow(key, "submit", settings={})
    assert [c[0] for c in transport.calls] == ["GET", "GET"]


def test_salma_needs_the_test_work_label_to_start_or_submit():
    transport = FakeTransport(own(SALMA_ACCOUNT, labels=()))
    with pytest.raises(AtlError, match="pulls only from"):
        client(transport, "salma").jira_start("DFP-9")
    transport = FakeTransport(*submit_replies(SALMA_ACCOUNT, labels=()))
    with pytest.raises(AtlError, match="labelled 'test-work'"):
        client(transport, "salma").jira_flow("DFP-9", "submit", settings={})
    assert [c[0] for c in transport.calls] == ["GET", "GET"]


@pytest.mark.parametrize("assignee_now", [ADAM_ACCOUNT, "someone-else"])
def test_reject_sends_test_work_back_to_salma_without_reading_history(assignee_now):
    status = (200, json.dumps({"fields": {"status": {"name": "Ready for Acceptance", "statusCategory": {"key": "x"}}}}))
    who = (200, json.dumps({"fields": {"assignee": {"accountId": assignee_now}, "labels": ["Test-Work"]}}))
    moves = (200, json.dumps({"transitions": [{"id": "9", "to": {"name": "Ready for Development"}}]}))
    transport = FakeTransport(status, who, moves, (204, ""), (204, ""))
    assert client(transport, "adam").jira_flow("DFP-9", "reject", settings={}) == "Ready for Development"
    assert transport.calls[3][2] == {"accountId": SALMA_ACCOUNT}
    assert not any("changelog" in c[1] for c in transport.calls)


def test_ready_reads_a_lowercase_key_like_any_other():
    transport = FakeTransport(issue("Story", (), status="Refinement"))
    with pytest.raises(AtlError):
        client(transport, "adam").jira_ready("dfp-9", "malek")
    assert "/issue/DFP-9?" in transport.calls[0][1]


@pytest.mark.parametrize("agent", ["salma", "malek"])
@pytest.mark.parametrize("edit", [{"add_labels": ("test-work",)}, {"remove_labels": ("Test-Work",)}])
def test_only_adam_adds_or_removes_the_test_work_label(agent, edit):
    transport = FakeTransport()
    with pytest.raises(AtlError, match="only Adam may"):
        client(transport, agent).jira_edit("DFP-9", **edit)
    assert not transport.calls


@pytest.mark.parametrize(("current", "new"), [([], ("test-work",)), (["test-work"], ())])
def test_set_labels_cannot_change_the_test_work_label_for_salma(current, new):
    transport = FakeTransport((200, json.dumps({"fields": {"labels": current}})))
    with pytest.raises(AtlError, match="only Adam may"):
        client(transport, "salma").jira_edit("DFP-9", set_labels=new)
    assert [c[0] for c in transport.calls] == ["GET"]


def test_salma_cannot_create_an_issue_with_the_test_work_label():
    transport = FakeTransport()
    with pytest.raises(AtlError, match="only Adam may"):
        client(transport, "salma").jira_create("DFP", "Task", "s", "d", labels=("test-work",))
    assert not transport.calls


def test_adam_adds_the_test_work_label():
    transport = FakeTransport((204, ""))
    client(transport, "adam").jira_edit("DFP-9", add_labels=("test-work",))
    assert transport.calls[0][2] == {"update": {"labels": [{"add": "test-work"}]}}
