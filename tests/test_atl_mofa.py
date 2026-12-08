"""MOFA in atl (Ahmed, 08/12/2026): DFP's lanes and Fix Version rule, never basita-ops. Offline, with fakes."""

import json

import pytest
from test_atl_agent import _status_issue, _to
from test_atl_jira_md import CLOUD, TOKEN, FakeTransport, _cli, _responses, client

from atl_agent import AtlClient, AtlError
from atl_agent.client import CREATE_PROJECTS, DFP_LIKE, EPIC_CREATORS, JIRA_ACCOUNTS, snapshot_comment
from atl_agent.fixversion import in_scope, load_scope
from atl_agent.flowchart import check


def test_mofa_is_a_create_project_and_adam_may_create_its_epics():
    assert "MOFA" in CREATE_PROJECTS and "MOFA" in EPIC_CREATORS["adam"]


# --- jira-flow, jira-done, jira-wontdo ---------------------------------------------------------------------------


def test_jira_flow_runs_mofa_with_dfp_lanes():
    transport = FakeTransport(
        _status_issue("In Development", "indeterminate"),
        _to(("Ready for Testing", "indeterminate")),
        (204, ""),
        (204, ""),
    )
    assert client(transport, "malek").jira_flow("MOFA-1", "submit") == "Ready for Testing"
    assert transport.calls[2][3] == {"accountId": JIRA_ACCOUNTS["salma"]}


def test_jira_flow_still_refuses_other_projects():
    with pytest.raises(AtlError, match="DFP only"):
        client(FakeTransport(), "malek").jira_flow("BASITA-1", "submit")


@pytest.mark.parametrize("call", ["jira_done", "jira_wontdo"])
def test_jira_done_and_wontdo_leave_mofa_to_the_flow_like_dfp(call):
    transport = FakeTransport()  # no response: it refuses before any call
    with pytest.raises(AtlError, match="MOFA issues move through jira-flow"):
        getattr(client(transport, "malek"), call)("MOFA-1", "Delivered.")
    assert transport.calls == []


def test_dfp_like_is_dfp_and_mofa():
    assert DFP_LIKE == ("DFP", "MOFA")


def test_flow_check_reads_the_project_it_is_given():
    seen = []

    def transport(method, url, headers, body):
        seen.append(url)
        return 200, json.dumps({"issues": []})

    check(AtlClient("malek", CLOUD, TOKEN, transport=transport), "MOFA")
    assert seen and all("project%20%3D%20MOFA" in q for q in seen)


# --- the Fix Version rule ----------------------------------------------------------------------------------------


def test_the_fix_version_scope_covers_mofa():
    scope = load_scope()
    assert "MOFA" in scope["projects"]
    assert in_scope("MOFA-1", "Story", [], scope) and not in_scope("MOFA-1", "Epic", [], scope)
    assert not in_scope("MOFA-1", "Task", ["project-plan"], scope)


# --- jira-md and jira-get never touch basita-ops -----------------------------------------------------------------


def test_the_mofa_link_comment_names_no_basita_ops_and_no_github():
    text = snapshot_comment("MOFA-7")
    assert "basita-ops" not in text and "github" not in text.lower() and "work/jira/MOFA-7.md" in text
    assert "basita-ops/work/jira/BASITA-7.md" in snapshot_comment("BASITA-7")  # other projects are unchanged


def test_jira_md_for_mofa_writes_to_the_given_folder_with_a_clean_link_comment(tmp_path):
    transport = FakeTransport(*_responses([]))
    result = client(transport).jira_md("MOFA-7", tmp_path)
    assert result["path"] == str(tmp_path / "work" / "jira" / "MOFA-7.md") and result["commented"]
    comment = json.dumps(transport.calls[-1][3])
    assert "basita-ops" not in comment and "github.com" not in comment


def test_jira_md_for_mofa_refuses_a_folder_inside_basita_ops(tmp_path, monkeypatch):
    ops = tmp_path / "ops"
    (ops / "inner").mkdir(parents=True)
    monkeypatch.setenv("BASITA_OPS_DIR", str(ops))
    transport = FakeTransport()
    with pytest.raises(AtlError, match="never goes there"):
        client(transport).jira_md("MOFA-7", ops / "inner")
    assert transport.calls == [] and not (ops / "inner" / "work").exists()


def test_cli_jira_md_for_mofa_needs_out_and_ignores_basita_ops_dir(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BASITA_OPS_DIR", str(tmp_path))
    transport = FakeTransport()
    assert _cli(["malek", "jira-md", "MOFA-7"], transport) == 2
    assert "needs --out" in capsys.readouterr().err
    assert transport.calls == [] and not (tmp_path / "work").exists()


def test_cli_jira_md_for_mofa_with_out_writes_there(tmp_path, capsys):
    out = tmp_path / "mazeed"
    out.mkdir()
    assert _cli(["malek", "jira-md", "MOFA-7", "--out", str(out)], FakeTransport(*_responses([]))) == 0
    assert capsys.readouterr().out.strip() == str(out / "work" / "jira" / "MOFA-7.md")


def test_cli_jira_get_for_mofa_without_out_prints_and_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BASITA_OPS_DIR", str(tmp_path))
    transport = FakeTransport(*_responses([], post=False)[1:])
    assert _cli(["malek", "jira-get", "MOFA-7"], transport) == 0
    assert "Snapshot the issue" in capsys.readouterr().out
    assert not (tmp_path / "work").exists()
