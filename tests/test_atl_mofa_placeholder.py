"""R141a (Ahmed, 17/12/2026): Adam's `accept` of a MOFA ticket needs its placeholder answer. Offline, with fakes."""

import json

import pytest

from atl_agent import AtlClient, AtlError

TOKEN = "tok-" + "x" * 12  # assembled at runtime; not a real credential
CLOUD = "cloud-1"


class FakeTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url))
        return self.responses.pop(0) if self.responses else (200, "{}")


def _status(name):
    return (200, json.dumps({"fields": {"status": {"name": name, "statusCategory": {"key": "indeterminate"}}}}))


def _fields(labels, subtasks=(), links=()):
    body = {"fields": {"labels": list(labels), "subtasks": [{"key": k} for k in subtasks], "issuelinks": list(links)}}
    return (200, json.dumps(body))


def _partner(labels, done=False):
    key = "done" if done else "new"
    return (
        200,
        json.dumps({"fields": {"labels": list(labels), "status": {"name": "x", "statusCategory": {"key": key}}}}),
    )


def _moves():
    return (200, json.dumps({"transitions": [{"id": "9", "to": {"name": "Ready for Release"}}]}))


def accept(*middle):
    t = FakeTransport(_status("Ready for Acceptance"), *middle, _moves(), (204, ""), (204, ""))
    return t, AtlClient("adam", CLOUD, TOKEN, transport=t)


def writes(t):
    return [c for c in t.calls if c[0] in ("PUT", "POST")]


def test_none_label_passes():
    t, c = accept(_fields(["placeholder-none"]))
    assert c.jira_flow("MOFA-5", "accept") == "Ready for Release"
    assert len(writes(t)) == 2


def test_no_answer_refuses_before_any_write_and_names_the_command():
    t, c = accept(_fields([]))
    with pytest.raises(
        AtlError, match=r"MOFA-5: accept waits for the placeholder answer.*--add-label placeholder-none"
    ):
        c.jira_flow("MOFA-5", "accept")
    assert writes(t) == []


def test_both_labels_refuse():
    t, c = accept(_fields(["placeholder-none", "has-placeholder"]))
    with pytest.raises(AtlError, match="together"):
        c.jira_flow("MOFA-5", "accept")
    assert writes(t) == []


def test_has_placeholder_with_an_open_sub_task_passes():
    t, c = accept(_fields(["has-placeholder"], subtasks=["MOFA-6"]), _partner(["replaces-placeholder"]))
    assert c.jira_flow("MOFA-5", "accept") == "Ready for Release"


def test_has_placeholder_with_an_open_blocks_link_passes():
    link = {"type": {"name": "Blocks"}, "inwardIssue": {"key": "MOFA-7"}}
    t, c = accept(_fields(["has-placeholder"], links=[link]), _partner(["replaces-placeholder"]))
    assert c.jira_flow("MOFA-5", "accept") == "Ready for Release"


def test_has_placeholder_but_the_partner_is_done_refuses():
    t, c = accept(_fields(["has-placeholder"], subtasks=["MOFA-6"]), _partner(["replaces-placeholder"], done=True))
    with pytest.raises(AtlError, match="no open replacing ticket"):
        c.jira_flow("MOFA-5", "accept")
    assert writes(t) == []


def test_a_link_that_is_not_blocks_does_not_tie_a_pair():
    link = {"type": {"name": "Relates"}, "inwardIssue": {"key": "MOFA-8"}}
    t, c = accept(_fields(["has-placeholder"], links=[link]))
    with pytest.raises(AtlError, match="no open replacing ticket"):
        c.jira_flow("MOFA-5", "accept")
    assert writes(t) == []


def test_a_jira_error_on_the_answer_refuses_and_writes_nothing():
    t, c = accept((500, "boom"))
    with pytest.raises(AtlError):
        c.jira_flow("MOFA-5", "accept")
    assert writes(t) == []


def test_dfp_accept_is_unchanged():
    t = FakeTransport(_status("Ready for Acceptance"), _moves(), (204, ""), (204, ""))
    assert AtlClient("adam", CLOUD, TOKEN, transport=t).jira_flow("DFP-5", "accept") == "Ready for Release"
    assert len(t.calls) == 4
