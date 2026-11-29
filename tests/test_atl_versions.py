"""atl jira-version-create, jira-component-create and jira-components-set: offline, with a fake transport."""

import base64
import json

import pytest

from atl_agent import AtlClient, AtlError
from atl_agent.__main__ import main

TOKEN = "tok-" + "v" * 12  # assembled at runtime; not a real credential
CLOUD = "cloud-1"
NO_SCOPE = (401, '{"code":401,"message":"Unauthorized; scope does not match"}')


class FakeTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, json.loads(body) if body else None))
        return self.responses.pop(0)

    def paths(self):
        return [(m, u.split(f"/ex/jira/{CLOUD}")[1]) for m, u, _, _ in self.calls]


def client(transport, agent="sherif"):
    return AtlClient(agent, CLOUD, TOKEN, transport=transport)


def ok(payload, status=200):
    return (status, json.dumps(payload))


PROJECT = ok({"id": "10001", "key": "DFP"})
NO_VERSIONS = ok({"isLast": True, "values": []})
CREATED = ok({"id": "10042", "name": "0.4", "released": False}, 201)
ALREADY = (400, '{"errors":{"name":"A version with this name already exists in this project."}}')


def test_create_resolves_the_project_id_checks_the_name_and_posts():
    transport = FakeTransport(PROJECT, NO_VERSIONS, CREATED)
    made, created = client(transport).jira_version_create(
        "DFP", "0.4", "Next line — Sherif (Basita AI)", "2026-12-31", "2026-12-01"
    )
    assert created and made == {"id": "10042", "name": "0.4", "released": False}
    assert transport.paths() == [
        ("GET", "/rest/api/3/project/DFP"),
        ("GET", "/rest/api/3/project/DFP/version?startAt=0&maxResults=50"),
        ("POST", "/rest/api/3/version"),
    ]
    assert transport.calls[2][3] == {
        "name": "0.4",
        "projectId": 10001,
        "description": "Next line — Sherif (Basita AI)",
        "releaseDate": "2026-12-31",
        "startDate": "2026-12-01",
    }
    assert base64.b64decode(transport.calls[0][2]["Authorization"].split()[1]).decode().startswith("sherif@")


def test_create_without_optional_fields_sends_only_name_and_project():
    transport = FakeTransport(PROJECT, NO_VERSIONS, CREATED)
    client(transport).jira_version_create("DFP", "0.4")
    assert transport.calls[2][3] == {"name": "0.4", "projectId": 10001}


def test_create_is_idempotent_when_the_version_is_listed():
    page = ok({"isLast": True, "values": [{"id": "9", "name": "0.3", "released": True}, {"id": "10", "name": "0.4"}]})
    transport = FakeTransport(PROJECT, page)
    made, created = client(transport).jira_version_create("DFP", "0.4")
    assert not created and made["id"] == "10"
    assert [m for m, _ in transport.paths()] == ["GET", "GET"]  # nothing written


def test_the_name_match_ignores_case_like_jira_does():
    page = ok({"isLast": True, "values": [{"id": "10", "name": "BASITA Nov-2026", "released": False}]})
    transport = FakeTransport(ok({"id": "1"}), page)
    made, created = client(transport).jira_version_create("BASITA", "basita nov-2026")
    assert not created and made["name"] == "BASITA Nov-2026"


def test_the_version_list_is_read_page_by_page():
    first = ok({"isLast": False, "values": [{"id": str(n), "name": f"v{n}"} for n in range(50)]})
    second = ok({"isLast": True, "values": [{"id": "77", "name": "0.4", "released": False}]})
    transport = FakeTransport(PROJECT, first, second)
    made, created = client(transport).jira_version_create("DFP", "0.4")
    assert not created and made["id"] == "77"
    assert transport.paths()[2][1].endswith("startAt=50&maxResults=50")


def test_create_survives_a_project_read_and_version_read_without_scope():
    """Agent tokens get 401 on /project: the id comes from an issue, the version from the issues' Fix Versions."""
    one_issue = ok(
        {
            "issues": [
                {"key": "DFP-1", "fields": {"summary": "s", "status": {"name": "Done"}, "issuetype": {"name": "Task"}}}
            ]
        }
    )
    no_issue = ok({"issues": []})
    issue_project = ok({"fields": {"project": {"id": "10001", "key": "DFP"}}})
    transport = FakeTransport(NO_SCOPE, one_issue, issue_project, NO_SCOPE, no_issue, CREATED)
    made, created = client(transport).jira_version_create("DFP", "0.4")
    assert created and made["id"] == "10042"
    paths = transport.paths()
    assert paths[0][1] == "/rest/api/3/project/DFP" and paths[1][1].startswith(
        "/rest/api/3/search/jql?jql=project%20%3D%20DFP"
    )
    assert paths[2][1] == "/rest/api/3/issue/DFP-1?fields=project"
    assert "fixVersion%20%3D%20%220.4%22" in paths[4][1]
    assert transport.calls[5][3]["projectId"] == 10001


def test_fallback_finds_an_existing_version_through_an_issue_that_uses_it():
    issue = ok(
        {
            "issues": [
                {"key": "DFP-5", "fields": {"summary": "s", "status": {"name": "Done"}, "issuetype": {"name": "Task"}}}
            ]
        }
    )
    fields = ok({"fields": {"fixVersions": [{"id": "55", "name": "0.4", "released": False}]}})
    transport = FakeTransport(PROJECT, NO_SCOPE, issue, fields)
    made, created = client(transport).jira_version_create("DFP", "0.4")
    assert not created and made["id"] == "55"
    assert all(m == "GET" for m, _ in transport.paths())


def test_a_duplicate_name_refused_by_jira_counts_as_already_there():
    """The fallback cannot see a version no issue uses yet: Jira's own refusal still keeps the call idempotent."""
    transport = FakeTransport(PROJECT, NO_SCOPE, ok({"issues": []}), ALREADY, NO_SCOPE, ok({"issues": []}))
    made, created = client(transport).jira_version_create("DFP", "0.4")
    assert not created and made == {"id": None, "name": "0.4", "released": None}


def test_unknown_project_is_refused_offline_or_by_a_404():
    transport = FakeTransport()
    with pytest.raises(AtlError, match="not a project an agent writes in"):
        client(transport).jira_version_create("NOPE", "1")
    assert transport.calls == []
    gone = FakeTransport((404, '{"errorMessages":["No project could be found with key \'DFP\'."]}'))
    with pytest.raises(AtlError, match="unknown project 'DFP'"):
        client(gone).jira_version_create("DFP", "1")
    assert len(gone.calls) == 1


def test_a_project_with_no_issue_and_no_project_read_is_an_error():
    transport = FakeTransport(NO_SCOPE, ok({"issues": []}))
    with pytest.raises(AtlError, match="could not read the id of project DFP"):
        client(transport).jira_version_create("DFP", "1")


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_create_names_the_missing_scope(status):
    transport = FakeTransport(PROJECT, NO_VERSIONS, (status, '{"message":"Unauthorized; scope does not match"}'))
    with pytest.raises(AtlError) as caught:
        client(transport).jira_version_create("DFP", "0.4")
    message = str(caught.value)
    assert f"HTTP {status}" in message and "no scope for Jira project versions" in message
    assert TOKEN not in message


def test_another_failure_is_not_taken_for_a_duplicate():
    transport = FakeTransport(PROJECT, NO_VERSIONS, (400, '{"errors":{"releaseDate":"Invalid date"}}'))
    with pytest.raises(AtlError, match="Invalid date"):
        client(transport).jira_version_create("DFP", "0.4")


@pytest.mark.parametrize(
    "args, message",
    [
        (("DFP", "  "), "one line"),
        (("DFP", "a\nb"), "one line"),
        (("DFP", "x" * 256), "one line"),
        (("DFP", "1", "", "2026-13-01"), "not a release date"),
        (("DFP", "1", "", "31/12/2026"), "not a release date"),
        (("DFP", "1", "", "", "tomorrow"), "not a start date"),
        (("DFP", "1", "", "2026-01-01", "2026-02-01"), "start date is after"),
    ],
)
def test_create_refuses_bad_input_before_any_call(args, message):
    transport = FakeTransport()
    with pytest.raises(AtlError, match=message):
        client(transport).jira_version_create(*args)
    assert transport.calls == []


def test_component_create_posts_by_project_key_and_is_idempotent():
    transport = FakeTransport(
        ok({"id": "20", "name": "Herd"}, 201),
        (400, '{"errors":{"name":"A component with name \'Herd\' already exists."}}'),
    )
    made, created = client(transport).jira_component_create("DFP", "Herd", "d")
    assert created and made == {"id": "20", "name": "Herd"}
    assert transport.calls[0][3] == {"name": "Herd", "project": "DFP", "description": "d"}
    again, created = client(transport).jira_component_create("DFP", "Herd")
    assert not created and again["name"] == "Herd"


def test_component_create_without_scope_names_it_and_unknown_project_is_refused():
    with pytest.raises(AtlError, match="no scope for Jira project versions or components"):
        client(FakeTransport(NO_SCOPE)).jira_component_create("DFP", "Herd")
    with pytest.raises(AtlError, match="not a project"):
        client(FakeTransport()).jira_component_create("XYZ", "Herd")


def test_components_set_puts_the_names_and_reads_them_back():
    transport = FakeTransport((204, ""), ok({"fields": {"components": [{"name": "Herd"}, {"name": "Feeding"}]}}))
    assert client(transport).jira_components_set("DFP-7", ("Herd", " Feeding ", "Herd")) == ["Herd", "Feeding"]
    method, url, _, body = transport.calls[0]
    assert method == "PUT" and url.endswith("/rest/api/3/issue/DFP-7")
    assert body == {"fields": {"components": [{"name": "Herd"}, {"name": "Feeding"}]}}


def test_components_set_can_empty_the_list_and_refuses_what_jira_did_not_record():
    empty = FakeTransport((204, ""), ok({"fields": {"components": []}}))
    assert client(empty).jira_components_set("DFP-7", ()) == []
    assert empty.calls[0][3] == {"fields": {"components": []}}
    off = FakeTransport((204, ""), ok({"fields": {"components": [{"name": "Other"}]}}))
    with pytest.raises(AtlError, match="now shows: Other"):
        client(off).jira_components_set("DFP-7", ("Herd",))


def test_components_set_surfaces_an_unknown_component_and_refuses_bad_keys_offline():
    transport = FakeTransport((400, '{"errors":{"components":"Component name \'Nope\' is not valid"}}'))
    with pytest.raises(AtlError, match="not valid"):
        client(transport).jira_components_set("DFP-7", ("Nope",))
    for key in ("OTHER-1", "not a key"):
        with pytest.raises(AtlError):
            client(FakeTransport()).jira_components_set(key, ("A",))
    with pytest.raises(AtlError, match="not a component"):
        client(FakeTransport()).jira_components_set("DFP-7", ("a\nb",))


# The command line


def run(argv, transport, capsys):
    code = main([*argv, "--cloud-id", CLOUD], token_source=lambda a, p: TOKEN, transport=transport)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_cli_version_create_signs_the_description_and_prints_the_id(capsys):
    transport = FakeTransport(PROJECT, NO_VERSIONS, CREATED)
    argv = ["sherif", "jira-version-create", "DFP", "0.4", "--description", "Herd line", "--release-date", "2026-12-31"]
    code, out, _ = run(argv, transport, capsys)
    assert code == 0 and out.strip() == 'version 10042 "0.4" created in DFP, by Sherif'
    assert transport.calls[2][3]["description"] == "Herd line — Sherif (Basita AI)"
    assert transport.calls[2][3]["releaseDate"] == "2026-12-31"


def test_cli_version_create_without_description_still_signs_who_made_it(capsys):
    transport = FakeTransport(PROJECT, NO_VERSIONS, CREATED)
    run(["sherif", "jira-version-create", "DFP", "0.4"], transport, capsys)
    assert transport.calls[2][3]["description"] == "— Sherif (Basita AI)"


def test_cli_version_create_twice_prints_the_existing_one_and_exits_zero(capsys):
    page = ok({"isLast": True, "values": [{"id": "10042", "name": "0.4"}]})
    code, out, _ = run(["sherif", "jira-version-create", "DFP", "0.4"], FakeTransport(PROJECT, page), capsys)
    assert code == 0 and out.strip() == 'version 10042 "0.4" already exists in DFP: nothing created, by Sherif'


def test_cli_via_works_through_the_other_agents_token_and_signature(capsys):
    seen = []

    def token(agent, product):
        seen.append((agent, product))
        return TOKEN

    transport = FakeTransport(PROJECT, NO_VERSIONS, CREATED)
    argv = ["maya", "--via", "sherif", "jira-version-create", "DFP", "0.4", "--cloud-id", CLOUD]
    assert main(argv, token_source=token, transport=transport) == 0
    assert seen == [("sherif", "jira")]
    assert transport.calls[2][3]["description"] == "— Maya (Basita AI, via Sherif)"


def test_cli_a_401_exits_one_with_the_scope_message(capsys):
    transport = FakeTransport(PROJECT, NO_VERSIONS, NO_SCOPE)
    code, _, err = run(["sherif", "jira-version-create", "DFP", "0.4"], transport, capsys)
    assert code == 1 and "atl: POST jira/rest/api/3/version: HTTP 401" in err and "re-issues the token" in err


def test_cli_unknown_project_exits_one_without_a_call(capsys):
    transport = FakeTransport()
    code, _, err = run(["sherif", "jira-version-create", "OTHER", "1"], transport, capsys)
    assert code == 1 and "not a project an agent writes in" in err and transport.calls == []


def test_cli_component_create_and_components_set(capsys):
    transport = FakeTransport(ok({"id": "20", "name": "Herd"}, 201))
    code, out, _ = run(
        ["sherif", "jira-component-create", "DFP", "Herd", "--description", "Herd screens"], transport, capsys
    )
    assert code == 0 and out.strip() == 'component 20 "Herd" created in DFP, by Sherif'
    assert transport.calls[0][3]["description"] == "Herd screens — Sherif (Basita AI)"
    transport = FakeTransport((204, ""), ok({"fields": {"components": [{"name": "Herd"}, {"name": "Feeding"}]}}))
    code, out, _ = run(["malek", "jira-components-set", "DFP-7", "Herd, Feeding"], transport, capsys)
    assert code == 0 and out.strip() == "DFP-7 components: Herd, Feeding, by Malek"
    cleared = FakeTransport((204, ""), ok({"fields": {"components": []}}))
    code, out, _ = run(["malek", "jira-components-set", "DFP-7", "none"], cleared, capsys)
    assert code == 0 and out.strip() == "DFP-7 components: (none), by Malek"
    assert cleared.calls[0][3] == {"fields": {"components": []}}


@pytest.mark.parametrize(
    "argv",
    [
        ["jira-version-create"],
        ["jira-version-create", "DFP"],
        ["jira-version-create", "DFP", "  "],
        ["jira-components-set", "DFP-7"],
        ["jira-components-set", "DFP-7", "A", "extra"],
        ["jira-version-create", "DFP", "1", "extra", "more"],
        ["jira-version-create", "DFP", "1", "--label", "x"],
        ["jira-version-create", "DFP", "1", "--add-label", "x"],
        ["jira-component-create", "DFP", "C", "--release-date", "2026-12-31"],
        ["jira-components-set", "DFP-7", "A", "--description", "d"],
        ["jira-comment", "DFP-7", "x", "--release-date", "2026-12-31"],
    ],
)
def test_cli_refuses_a_malformed_call_before_any_request(argv, capsys):
    transport = FakeTransport()
    if len(argv) == 1:
        with pytest.raises(SystemExit):
            main(["sherif", *argv, "--cloud-id", CLOUD], token_source=lambda a, p: TOKEN, transport=transport)
    else:
        assert run(["sherif", *argv], transport, capsys)[0] == 2
    assert transport.calls == []


def test_the_new_options_do_not_leak_into_jira_edit(capsys):
    transport = FakeTransport()
    assert run(["sherif", "jira-edit", "DFP-1", "--start-date", "2026-01-01"], transport, capsys)[0] == 2
    assert transport.calls == []
