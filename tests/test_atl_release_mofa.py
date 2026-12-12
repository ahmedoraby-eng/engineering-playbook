"""atl_agent.release_mofa (refs BASITA-208): MOFA Ready for Release -> Released when every commit naming the issue is in
ADO origin/main of the local clones. Offline: real throwaway git repos, a fake Jira."""

import json
import subprocess
from urllib.parse import parse_qs, urlparse

import pytest

from atl_agent import AtlClient, AtlError
from atl_agent.release_mofa import (
    ALL_JQL,
    JQL,
    LOG_HEADING,
    MofaGit,
    ado_id,
    append_log,
    main,
    names_issue,
    playbook_has,
    release_issues,
)

TOKEN = "tok-" + "m" * 12  # assembled at runtime; not a real credential
CLOUD = "cloud-1"
RFR = "Ready for Release"
VERSIONS = frozenset({"MOFA 0.2"})
ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(cwd, *args):
    import os

    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env={**os.environ, **ENV}
    ).stdout


class Ado:
    """A fake ADO: a bare `origin` per repo and a clone under `base`, like ~/Code/mazeed/mofa."""

    count = 0

    def __init__(self, base, repos=("composer", "frontend")):
        self.base = base
        self.origin = {}
        for repo in repos:
            bare = base / "_origin" / f"{repo}.git"
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
            work = base / repo
            subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True, capture_output=True)
            git(work, "checkout", "-q", "-B", "main")
            self.origin[repo] = bare
            self.commit(repo, "init")

    def commit(self, repo, message, branch="main", file=None):
        work = self.base / repo
        git(work, "checkout", "-q", "-B", branch, *([] if branch == "main" else ["main"]))
        Ado.count += 1
        name = file or f"f{Ado.count}.txt"
        (work / name).write_text(message)
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", message)
        git(work, "push", "-q", "origin", branch)
        git(work, "checkout", "-q", "main")

    def clone_view(self, repos=None):
        return MofaGit(str(self.base), tuple(repos or self.origin), fetch=True)


def issue(key, ado=None, status=RFR, kind="Story", fixes=("MOFA 0.2",), labels=()):
    summary = f"[ADO-{ado}] text" if ado else "text"
    return {
        "key": key,
        "summary": summary,
        "status": status,
        "type": kind,
        "labels": list(labels),
        "fix_versions": list(fixes),
    }


class FakeJira:
    def __init__(self, issues):
        self.issues = {i["key"]: dict(i) for i in issues}
        self.calls = []

    def _row(self, i):
        fields = {
            "summary": i["summary"],
            "status": {"name": i["status"]},
            "issuetype": {"name": i["type"]},
            "labels": i["labels"],
            "fixVersions": [{"name": n} for n in i["fix_versions"]],
        }
        return {"key": i["key"], "fields": fields}

    def __call__(self, method, url, headers, body):
        path = url.split(CLOUD, 1)[1]
        payload = json.loads(body) if body else None
        self.calls.append((method, path, payload))
        parsed = urlparse(path)
        if method == "GET" and parsed.path == "/rest/api/3/search/jql":
            jql = parse_qs(parsed.query)["jql"][0]
            if jql.startswith("key = "):
                key = jql.split(" = ", 1)[1]
                return 200, json.dumps({"issues": [self._row(self.issues[key])] if key in self.issues else []})
            if jql == ALL_JQL:
                return 200, json.dumps({"issues": [self._row(i) for i in self.issues.values()]})
            assert jql == JQL
            rows = [self._row(i) for i in self.issues.values() if i["status"] == RFR and i["type"] != "Epic"]
            return 200, json.dumps({"issues": rows})
        key = parsed.path.split("/")[5]
        if method == "GET" and parsed.path.endswith("/transitions"):
            return 200, json.dumps(
                {"transitions": [{"id": "31", "to": {"name": "Released", "statusCategory": {"key": "done"}}}]}
            )
        if method == "POST" and parsed.path.endswith("/transitions"):
            self.issues[key]["status"] = "Released"
            return 204, ""
        if method == "POST" and parsed.path.endswith("/comment"):
            return 201, json.dumps({"id": "9"})
        raise AssertionError(f"unexpected call {method} {path}")

    def moved(self):
        return [p.split("/")[5] for m, p, _ in self.calls if m == "POST" and p.endswith("/transitions")]

    def writes(self):
        return [(m, p) for m, p, _ in self.calls if m != "GET"]

    def comment_text(self, key):
        for m, p, payload in self.calls:
            if m == "POST" and p.endswith("/comment") and p.split("/")[5] == key:
                return "\n".join(
                    "".join(n.get("text", "") for n in para.get("content", [])) for para in payload["body"]["content"]
                )
        return ""


def run(ado, issues, dry_run=False, versions=VERSIONS):
    jira = FakeJira(issues)
    client = AtlClient("sherif", CLOUD, TOKEN, transport=jira)
    lines, moved, failed = release_issues(client, ado.clone_view(), dry_run, versions=versions)
    return jira, lines, moved, failed


# ---------- matching ----------


@pytest.mark.parametrize(
    "message, named",
    [
        ("fix(x): thing (User Story AB#1232)", True),
        ("fix(x): thing (AB#1475, AB#1232)", True),
        ("fix(x): thing AB#12320", False),
        ("fix(x): thing AB#123", False),
        ("MOFA-21: thing", True),
        ("mofa-21 thing", True),
        ("MOFA-210: thing", False),
        ("MOFA-2 thing", False),
        ("XMOFA-21 thing", False),
        ("nothing here", False),
    ],
)
def test_names_issue_whole_token_only(message, named):
    assert names_issue(message, "MOFA-21", "1232") is named


def test_ado_id_from_summary_prefix():
    assert ado_id({"summary": "[ADO-1232] A body"}) == "1232"
    assert ado_id({"summary": "A body [ADO-1232]"}) == ""
    assert ado_id({}) == ""


# ---------- the rule, on real git ----------


def test_releases_when_every_commit_is_in_main_and_comments_evidence(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1232)")
    ado.commit("frontend", "feat: b (AB#1232)")
    jira, lines, moved, failed = run(ado, [issue("MOFA-21", 1232)])
    assert lines == ["MOFA-21: Ready for Release -> Released (2 commit(s) in main)"]
    assert jira.moved() == ["MOFA-21"] and not failed
    assert len(moved) == 1 and "MOFA-21" in moved[0] and "text" not in moved[0]  # keys and counts only
    text = jira.comment_text("MOFA-21")
    assert "AB#1232" in text and "composer" in text and "frontend" in text and "Sherif" in text


def test_leaves_when_a_commit_sits_only_on_another_origin_branch(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1232)")
    ado.commit("frontend", "feat: b (AB#1232)", branch="feature/x")
    jira, lines, _, _ = run(ado, [issue("MOFA-21", 1232)])
    assert jira.moved() == [] and jira.writes() == []
    assert "1 commit(s) not in ADO main yet (frontend)" in lines[0]


def test_squash_merged_branch_leftover_is_not_pending(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1232)", branch="feature/x", file="same.txt")
    # the same change reaches main as a different commit (squash/rebase): patch-equivalent
    work = tmp_path / "composer"
    (work / "same.txt").write_text("feat: a (AB#1232)")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "Merged PR: feat: a (AB#1232)")
    git(work, "push", "-q", "origin", "main")
    jira, lines, _, _ = run(ado, [issue("MOFA-21", 1232)])
    assert jira.moved() == ["MOFA-21"], lines


def test_leaves_when_nothing_names_it_in_main(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: other (AB#9999)")
    jira, lines, _, _ = run(ado, [issue("MOFA-21", 1232)])
    assert jira.writes() == [] and "no commit in ADO main names it yet" in lines[0]


def test_commit_naming_the_jira_key_counts(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (MOFA-30)")
    jira, _, _, _ = run(ado, [issue("MOFA-30")])
    assert jira.moved() == ["MOFA-30"]


def test_no_ado_issue_with_no_commit_is_released_but_a_mirrored_one_is_not(tmp_path):
    ado = Ado(tmp_path)
    jira, lines, _, _ = run(ado, [issue("MOFA-103", labels=["no-ado"]), issue("MOFA-104")])
    assert jira.moved() == ["MOFA-103"]
    assert "MOFA-104: left, no ADO id and no commit names it" in lines
    assert "Basita-only" in jira.comment_text("MOFA-103")


def test_other_statuses_epics_hold_label_and_versions_are_left(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: (AB#1) (AB#2) (AB#3) (AB#4) (AB#5) (AB#6)")
    issues = [
        issue("MOFA-1", 1, status="Ready for Acceptance"),
        issue("MOFA-2", 2, kind="Epic"),
        issue("MOFA-3", 3, labels=["release-hold"]),
        issue("MOFA-4", 4, fixes=("MOFA 0.3",)),
        issue("MOFA-5", 5, fixes=()),
        issue("MOFA-6", 6),
    ]
    jira = FakeJira(issues)
    client = AtlClient("sherif", CLOUD, TOKEN, transport=jira)
    lines, _, _ = release_issues(client, ado.clone_view(), issues=issues, versions=VERSIONS)
    assert jira.moved() == ["MOFA-6"]
    assert any("only Ready for Release moves" in ln for ln in lines)
    assert any("Epic" in ln for ln in lines) and any("release-hold" in ln for ln in lines)
    assert any("planned work" in ln for ln in lines) and any("no Fix Version" in ln for ln in lines)


def test_dry_run_writes_nothing(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1232)")
    jira, lines, moved, _ = run(ado, [issue("MOFA-21", 1232)], dry_run=True)
    assert lines == ["MOFA-21: would move Ready for Release -> Released (1 commit(s) in main)"]
    assert jira.writes() == [] and moved == []


def test_a_failed_fetch_or_missing_clone_releases_nothing(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1232)")
    git(tmp_path / "composer", "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))
    jira, lines, _, failed = run(ado, [issue("MOFA-21", 1232)])
    assert failed and jira.writes() == [] and "could not be read" in lines[0]
    ado2 = Ado(tmp_path / "b")
    jira2 = FakeJira([issue("MOFA-21", 1232)])
    client = AtlClient("sherif", CLOUD, TOKEN, transport=jira2)
    lines2, _, failed2 = release_issues(
        client,
        MofaGit(str(tmp_path / "b"), ("composer", "absent"), fetch=False),
        issues=[issue("MOFA-21", 1232)],
        versions=VERSIONS,
    )
    assert failed2 and jira2.writes() == [] and "no clone" in lines2[0] and ado2


def test_status_changed_between_search_and_move_is_left(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1232)")
    jira = FakeJira([issue("MOFA-21", 1232)])
    listed = [dict(jira.issues["MOFA-21"])]
    jira.issues["MOFA-21"]["status"] = "Released"
    client = AtlClient("sherif", CLOUD, TOKEN, transport=jira)
    lines, _, _ = release_issues(client, ado.clone_view(), issues=listed, versions=VERSIONS)
    assert jira.writes() == [] and "now in Released" in lines[0]


# ---------- log and command line ----------


def test_append_log_adds_its_own_section_once(tmp_path):
    log = tmp_path / "a.md"
    log.write_text("# x\n")
    append_log(str(log), ["| t | MOFA-1 | a -> b | 1 commit(s) in main |"])
    append_log(str(log), ["| t | MOFA-2 | a -> b | 1 commit(s) in main |"])
    assert log.read_text().count(LOG_HEADING) == 1 and "MOFA-2" in log.read_text()
    append_log(str(log), [])


def test_main_dry_run_and_refusals(tmp_path, capsys):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1232)")
    jira = FakeJira([issue("MOFA-21", 1232)])
    # no dependence on the checkout's git history (CI is a shallow merge commit): the guard is off here, tested apart
    argv = ["--agent", "sherif", "--versions", "MOFA 0.2", "--clones", str(tmp_path), "--repos", "composer,frontend"]
    argv += ["--require-commit", ""]
    assert main(argv + ["--dry-run"], environ={"ATL_TOKEN": TOKEN, "ATL_CLOUD_ID": CLOUD}, transport=jira) == 0
    out = capsys.readouterr().out
    assert "MOFA-21: would move" in out and jira.writes() == []
    assert main(["--agent", "sherif", "--versions", " , "]) == 2
    assert main(["--agent", "sherif", "--versions", "MOFA 0.2", "--repos", ","]) == 2


# ---------- Yousef's review of #86: local main, shared AB#, superseded list, quiet output ----------


def local_commit(ado, repo, message):
    """Unpushed work: a commit on the clone's LOCAL main, ahead of origin/main."""
    work = ado.base / repo
    Ado.count += 1
    (work / f"local{Ado.count}.txt").write_text(message)
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", message)
    return git(work, "rev-parse", "HEAD").strip()


def test_unpushed_commit_on_local_main_keeps_the_issue(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1461)")
    local_commit(ado, "composer", "feat: b (AB#1461)")  # AB#1461 is partly in ADO main, partly local
    jira, lines, _, _ = run(ado, [issue("MOFA-21", 1461)])
    assert jira.writes() == [] and lines == ["ATTENTION MOFA-21: left, 1 commit(s) not in ADO main yet (composer)"]


def test_superseded_list_clears_a_reshaped_commit_only_when_its_ado_copy_is_in_main(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1450)")
    sha = local_commit(ado, "composer", "feat: a reshaped (AB#1450)")
    other = tmp_path / "other-clone"  # the ADO copy is pushed by someone else, not from our local main
    subprocess.run(["git", "clone", "-q", str(ado.origin["composer"]), str(other)], check=True, capture_output=True)
    (other / "ado.txt").write_text("x")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", "feat: a as it reached ADO (AB#1450)")
    git(other, "push", "-q", "origin", "main")
    adosha = git(other, "rev-parse", "HEAD").strip()
    listing = tmp_path / "superseded.txt"
    listing.write_text(f"# reviewed\n{sha[:10]} {adosha[:10]}  # batch 1\n")
    view = MofaGit(str(tmp_path), ("composer", "frontend"), superseded=str(listing))
    jira = FakeJira([issue("MOFA-21", 1450)])
    lines, _, _ = release_issues(AtlClient("sherif", CLOUD, TOKEN, transport=jira), view, versions=VERSIONS)
    assert jira.moved() == ["MOFA-21"], lines
    assert view.superseded == {sha: adosha[:10]}
    # an ADO sha that is not in origin/main clears nothing
    listing.write_text(f"{sha[:10]} 0000000\n")
    jira2 = FakeJira([issue("MOFA-21", 1450)])
    view2 = MofaGit(str(tmp_path), ("composer", "frontend"), superseded=str(listing))
    lines2, _, _ = release_issues(AtlClient("sherif", CLOUD, TOKEN, transport=jira2), view2, versions=VERSIONS)
    assert jira2.writes() == [] and "not in ADO main yet" in lines2[0]


def test_shared_ado_id_without_claims_never_releases_and_says_so(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1476)")
    for sibling_status in ("In Development", RFR, "Released"):
        jira = FakeJira([issue("MOFA-120", 1476), issue("MOFA-128", 1476, status=sibling_status)])
        client = AtlClient("sherif", CLOUD, TOKEN, transport=jira)
        lines, _, _ = release_issues(client, ado.clone_view(), versions=VERSIONS)
        assert jira.writes() == []
        assert lines[0] == "ATTENTION MOFA-120: left, AB#1476 shared, no claims (list its commits in the claims)"
    solo = FakeJira([issue("MOFA-120", 1476)])  # an unshared AB# keeps working
    release_issues(AtlClient("sherif", CLOUD, TOKEN, transport=solo), ado.clone_view(), versions=VERSIONS)
    assert solo.moved() == ["MOFA-120"]


def test_printed_lines_hold_no_branch_names_or_git_errors(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#1232)", branch="feature/secret-branch-name")
    jira, lines, _, _ = run(ado, [issue("MOFA-21", 1232)])
    assert "secret-branch-name" not in "\n".join(lines)
    git(tmp_path / "composer", "remote", "set-url", "origin", str(tmp_path / "nowhere-path.git"))
    _, lines, _, failed = run(ado, [issue("MOFA-21", 1232)])
    assert failed and lines == ["MOFA-21: left, the ADO clones could not be read (composer: git fetch failed)"]


# ---------- per-ticket claims and the checkout guard (follow-up to #86) ----------


def claims_file(tmp_path, text):
    path = tmp_path / "claims.txt"
    path.write_text(text)
    return str(path)


def sha_of(repo_path, ref="origin/main"):
    return git(repo_path, "rev-parse", ref).strip()


def test_claimed_ticket_releases_without_waiting_for_its_siblings(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "fix: small defect (AB#1451)")
    claim = sha_of(tmp_path / "composer")[:10]
    path = claims_file(tmp_path, f"MOFA-118 {claim}  # the defect\n")
    view = MofaGit(str(tmp_path), ("composer", "frontend"), claims=path)
    issues = [issue("MOFA-118", 1451), issue("MOFA-115", 1451, status="Refinement")]
    jira = FakeJira(issues)
    lines, _, _ = release_issues(AtlClient("sherif", CLOUD, TOKEN, transport=jira), view, versions=VERSIONS)
    assert jira.moved() == ["MOFA-118"], lines
    # the same ticket without a claim never releases while its AB# is shared
    jira2 = FakeJira(issues)
    lines2, _, _ = release_issues(
        AtlClient("sherif", CLOUD, TOKEN, transport=jira2), ado.clone_view(), versions=VERSIONS
    )
    assert jira2.writes() == [] and "AB#1451 shared, no claims" in lines2[0]


def test_a_siblings_claimed_pending_commit_does_not_block_but_an_unclaimed_one_does(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "fix: small defect (AB#1451)")
    mine = sha_of(tmp_path / "composer")[:10]
    sibling = local_commit(ado, "composer", "feat: feed (AB#1451)")  # unpushed, belongs to MOFA-115
    path = claims_file(tmp_path, f"MOFA-118 {mine}\nMOFA-115 {sibling[:10]}\n")
    issues = [issue("MOFA-118", 1451), issue("MOFA-115", 1451, status="Refinement")]
    jira = FakeJira(issues)
    view = MofaGit(str(tmp_path), ("composer", "frontend"), claims=path)
    release_issues(AtlClient("sherif", CLOUD, TOKEN, transport=jira), view, versions=VERSIONS)
    assert jira.moved() == ["MOFA-118"]
    # an unclaimed unpushed AB#1451 commit may be MOFA-118's own: it blocks
    local_commit(ado, "composer", "fix: more (AB#1451)")
    jira2 = FakeJira(issues)
    view2 = MofaGit(str(tmp_path), ("composer", "frontend"), claims=path)
    lines, _, _ = release_issues(AtlClient("sherif", CLOUD, TOKEN, transport=jira2), view2, versions=VERSIONS)
    assert jira2.writes() == [] and "not in ADO main yet" in lines[0]


def test_a_claimed_commit_that_is_not_pushed_or_not_found_leaves_the_ticket(tmp_path):
    ado = Ado(tmp_path)
    unpushed = local_commit(ado, "composer", "fix: mine (AB#1451)")
    for text, expect in (
        (f"MOFA-118 {unpushed[:10]}\n", "not in ADO main yet"),
        ("MOFA-118 deadbeef\n", "ATTENTION MOFA-118: left, 1 claimed commit(s) exist in no clone"),
    ):
        jira = FakeJira([issue("MOFA-118", 1451)])
        view = MofaGit(str(tmp_path), ("composer", "frontend"), claims=claims_file(tmp_path, text))
        lines, _, _ = release_issues(AtlClient("sherif", CLOUD, TOKEN, transport=jira), view, versions=VERSIONS)
        assert jira.writes() == [] and expect in lines[0], lines


@pytest.mark.parametrize("text", ["MOFA-118\n", "MOFA-118 xyz\n", "BASITA-1 abcdef1\n", "MOFA-118 abc\n"])
def test_malformed_claims_fail_closed(tmp_path, text):
    ado = Ado(tmp_path)
    ado.commit("composer", "fix: a (AB#1451)")
    jira = FakeJira([issue("MOFA-118", 1451)])
    view = MofaGit(str(tmp_path), ("composer", "frontend"), claims=claims_file(tmp_path, text))
    lines, _, failed = release_issues(AtlClient("sherif", CLOUD, TOKEN, transport=jira), view, versions=VERSIONS)
    assert failed and jira.writes() == [] and "could not be read" in lines[0]


def test_guard_runs_only_when_the_required_commit_is_an_ancestor(tmp_path):
    repo = tmp_path / "pb"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "a").write_text("1")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "one")
    first = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "-b", "side")
    (repo / "b").write_text("2")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "two")
    second = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "other")
    assert playbook_has(first, where=str(repo)) is True
    assert playbook_has(second, where=str(repo)) is False  # on a side branch, not in HEAD
    assert playbook_has("0000000", where=str(repo)) is False
    assert playbook_has(first, where=str(tmp_path)) is False  # not a git checkout


def test_main_refuses_when_the_checkout_lacks_the_required_commit(tmp_path, capsys):
    ado = Ado(tmp_path)
    jira = FakeJira([issue("MOFA-21", 1232)])
    argv = [
        "--agent",
        "sherif",
        "--versions",
        "MOFA 0.2",
        "--clones",
        str(tmp_path),
        "--repos",
        "composer",
        "--no-fetch",
    ]
    env = {"ATL_TOKEN": TOKEN, "ATL_CLOUD_ID": CLOUD}
    assert main(argv + ["--require-commit", "0000000"], environ=env, transport=jira) == 1
    assert "does not contain 0000000" in capsys.readouterr().err
    assert jira.calls == [] and ado
    assert main(argv + ["--dry-run", "--require-commit", ""], environ=env, transport=jira) == 0


def test_claims_read_from_a_fenced_block_in_batch_files_in_a_folder(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "fix: small defect (AB#1451)")
    full = sha_of(tmp_path / "composer")
    folder = tmp_path / "claims"
    folder.mkdir()
    (folder / "batch4.md").write_text(f"# Batch 4\nnotes MOFA-999 nonsense\n```claims\nMOFA-118 {full}\n```\nmore\n")
    (folder / "ignore.json").write_text("not read")
    view = MofaGit(str(tmp_path), ("composer", "frontend"), claims=str(folder))
    jira = FakeJira([issue("MOFA-118", 1451), issue("MOFA-115", 1451, status="Refinement")])
    release_issues(AtlClient("sherif", CLOUD, TOKEN, transport=jira), view, versions=VERSIONS)
    assert jira.moved() == ["MOFA-118"] and view.claims == {"MOFA-118": [full]}


@pytest.mark.parametrize(
    "text",
    [
        "```claims\nMOFA-1 abcdef1\n```\n```claims\nMOFA-2 abcdef1\n```\n",
        "```claims\nMOFA-1 abcdef1\n",
        "```claims\nMOFA-1\n```\n",
    ],
)
def test_a_batch_file_with_two_blocks_an_open_block_or_a_bad_line_fails_closed(tmp_path, text):
    Ado(tmp_path)
    path = tmp_path / "b.md"
    path.write_text(text)
    view = MofaGit(str(tmp_path), ("composer",), claims=str(path))
    with pytest.raises(AtlError):
        view.load()


def test_in_a_folder_a_md_file_without_a_claims_block_is_skipped_and_a_txt_file_is_plain(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "fix: small defect (AB#1451)")
    full = sha_of(tmp_path / "composer")
    folder = tmp_path / "claims"
    folder.mkdir()
    (folder / "README.md").write_text("Notes. MOFA-1 is not a claim, and neither is this line: not a sha\n")
    (folder / "extra.txt").write_text(f"MOFA-118 {full}  # plain line\n")
    view = MofaGit(str(tmp_path), ("composer", "frontend"), claims=str(folder))
    view.load()
    assert view.claims == {"MOFA-118": [full]}


# ---------- the verified file for n8n (schema 1) ----------


def read_json(path):
    return json.loads(path.read_text())


def run_json(tmp_path, issues, extra=(), env_token=True):
    ado_issues = issues
    jira = FakeJira(ado_issues)
    out = tmp_path / "in" / "verified-mofa.json"
    out.parent.mkdir(exist_ok=True)
    argv = ["--agent", "sherif", "--versions", "MOFA 0.2", "--clones", str(tmp_path), "--repos", "composer,frontend"]
    argv += ["--no-fetch", "--require-commit", "", "--json-out", str(out), *extra]
    rc = main(argv, environ={"ATL_TOKEN": TOKEN, "ATL_CLOUD_ID": CLOUD}, transport=jira)
    return rc, out, jira


def test_json_out_writes_keys_verdicts_codes_and_counts_only_and_never_writes_to_jira(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: secret commit text (AB#1232)")
    rc, out, jira = run_json(
        tmp_path, [issue("MOFA-21", 1232), issue("MOFA-22", 9999), issue("MOFA-23", 1, fixes=("MOFA 9",))]
    )
    data = read_json(out)
    assert rc == 0 and jira.writes() == []
    assert data["schema"] == 1 and data["guard_ok"] is True and data["versions"] == ["MOFA 0.2"]
    assert data["generated_at"].endswith("Z") and data["playbook_sha"] != ""
    assert data["issues"] == [
        {"key": "MOFA-21", "verdict": "release", "reason": "ok", "shipped": 1, "pending": 0},
        {"key": "MOFA-22", "verdict": "left", "reason": "no_commit", "shipped": 0, "pending": 0},
        {"key": "MOFA-23", "verdict": "left", "reason": "planned_version", "shipped": 0, "pending": 0},
    ]
    text = out.read_text()
    assert "secret commit text" not in text and "text" not in {k for i in data["issues"] for k in i}
    assert oct(out.stat().st_mode & 0o777) == "0o640"


def test_json_out_reason_codes_for_pending_shared_and_missing_claims(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "fix: a (AB#910)")
    local_commit(ado, "composer", "feat: b (AB#1461)")
    issues = [
        issue("MOFA-17", 910),
        issue("MOFA-110", 910, status="In Development"),
        issue("MOFA-30", 1461),
    ]
    rc, out, _ = run_json(tmp_path, issues)
    reasons = {i["key"]: (i["verdict"], i["reason"]) for i in read_json(out)["issues"]}
    assert reasons["MOFA-17"] == ("left", "shared_no_claims")
    assert reasons["MOFA-30"] == ("left", "pending_unpushed")  # AB#1461 is only on local main
    claims = tmp_path / "claims.txt"
    claims.write_text("MOFA-17 deadbeef1\n")
    _, out2, _ = run_json(tmp_path, issues, ["--claims", str(claims)])
    assert {i["key"]: i["reason"] for i in read_json(out2)["issues"]}["MOFA-17"] == "claimed_missing"


def test_json_out_with_the_guard_failed_has_guard_ok_false_and_no_issues(tmp_path):
    Ado(tmp_path)
    out = tmp_path / "verified.json"
    argv = ["--agent", "sherif", "--versions", "MOFA 0.2", "--clones", str(tmp_path), "--require-commit", "0000000"]
    jira = FakeJira([issue("MOFA-21", 1232)])
    rc = main(argv + ["--json-out", str(out)], environ={"ATL_TOKEN": TOKEN, "ATL_CLOUD_ID": CLOUD}, transport=jira)
    data = read_json(out)
    assert rc == 1 and data["guard_ok"] is False and data["issues"] == [] and jira.calls == []


def test_json_out_empty_when_nothing_is_ready_and_old_file_kept_on_a_failed_read(tmp_path):
    ado = Ado(tmp_path)
    rc, out, _ = run_json(tmp_path, [])
    assert rc == 0 and read_json(out)["issues"] == []
    before = out.read_text()
    git(tmp_path / "composer", "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))
    argv = ["--agent", "sherif", "--versions", "MOFA 0.2", "--clones", str(tmp_path), "--repos", "composer,frontend"]
    argv += ["--require-commit", "", "--json-out", str(out)]
    jira = FakeJira([issue("MOFA-21", 1232)])
    rc = main(argv, environ={"ATL_TOKEN": TOKEN, "ATL_CLOUD_ID": CLOUD}, transport=jira)
    assert rc == 1 and out.read_text() == before and ado  # a failed fetch writes nothing: the old file goes stale


def test_write_verified_is_atomic_and_leaves_no_temp_file(tmp_path):
    from atl_agent.release_mofa import verified_payload, write_verified

    path = tmp_path / "v.json"
    write_verified(str(path), verified_payload([], frozenset({"MOFA 0.2"}), True, "abc"))
    assert [p.name for p in tmp_path.iterdir()] == ["v.json"]
    assert read_json(path)["playbook_sha"] == "abc"


# --- Mazeed merges our batch/<NN>-<date> branches into ADO main later: only main counts, a partial chain waits ---


def test_a_commit_only_on_a_batch_branch_never_releases(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#2001)", branch="batch/01-2026-12-12")
    rc, out, jira = run_json(tmp_path, [issue("MOFA-40", 2001)])
    row = read_json(out)["issues"][0]
    assert (row["verdict"], row["reason"], row["shipped"], row["pending"]) == ("left", "pending_unpushed", 0, 1)
    assert jira.writes() == []


def test_a_partial_chain_waits_with_an_attention_line(tmp_path, capsys):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: part 1 (MOFA-41)")  # already in ADO main
    ado.commit("frontend", "feat: part 2 (MOFA-41)", branch="batch/02-2026-12-12")  # still on a batch branch
    rc, out, jira = run_json(tmp_path, [issue("MOFA-41")])
    row = read_json(out)["issues"][0]
    assert (row["verdict"], row["reason"], row["shipped"], row["pending"]) == ("left", "partial_chain", 1, 1)
    assert "ATTENTION MOFA-41" in capsys.readouterr().out and jira.writes() == []


def test_a_claimed_chain_with_a_missing_member_is_partial_and_fails_closed(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: part 1")
    first = sha_of(tmp_path / "composer")
    claims = tmp_path / "claims.txt"
    claims.write_text(f"MOFA-42 {first[:10]} deadbeef12\n")
    rc, out, jira = run_json(tmp_path, [issue("MOFA-42", 2002)], ["--claims", str(claims)])
    row = read_json(out)["issues"][0]
    assert (row["verdict"], row["reason"], row["shipped"]) == ("left", "partial_chain", 1)
    assert jira.writes() == []


def test_the_whole_chain_in_ado_main_releases_after_the_batch_is_merged(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: part 1 (MOFA-43)")
    ado.commit("frontend", "feat: part 2 (MOFA-43)")
    rc, out, _ = run_json(tmp_path, [issue("MOFA-43")])
    row = read_json(out)["issues"][0]
    assert (row["verdict"], row["reason"], row["shipped"], row["pending"]) == ("release", "ok", 2, 0)


# --- chains across keys (release.manifest) and a squash sha claimed by several keys ---


def chain_manifest(tmp_path, *chains):
    path = tmp_path / "release.manifest"
    path.write_text(
        "# manifest\nhold|MOFA-1|x|y\n" + "".join(f"chain|c{i}|{c}|integration/c{i}\n" for i, c in enumerate(chains))
    )
    return path


def test_a_chain_moves_only_when_every_key_is_fully_in_ado_main(tmp_path, capsys):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: gb side")  # key A, GB only, merged
    a = sha_of(tmp_path / "composer")
    ado.commit("frontend", "feat: fe side", branch="batch/03-2026-12-12")  # key B, FE only, not merged
    b = git(tmp_path / "frontend", "rev-parse", "origin/batch/03-2026-12-12").strip()
    claims = tmp_path / "claims.txt"
    claims.write_text(f"MOFA-96 {a[:10]}\nMOFA-100 {b[:10]}\n")
    manifest = chain_manifest(tmp_path, "MOFA-96,MOFA-100")
    extra = ["--claims", str(claims), "--manifest", str(manifest)]
    rc, out, jira = run_json(tmp_path, [issue("MOFA-96", 1), issue("MOFA-100", 2)], extra)
    rows = {i["key"]: (i["verdict"], i["reason"]) for i in read_json(out)["issues"]}
    assert rows == {"MOFA-96": ("left", "partial_chain"), "MOFA-100": ("left", "partial_chain")}
    assert "ATTENTION MOFA-96" in capsys.readouterr().out and jira.writes() == []


def test_a_complete_chain_releases_every_member(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: gb side")
    a = sha_of(tmp_path / "composer")
    ado.commit("frontend", "feat: fe side")
    b = sha_of(tmp_path / "frontend")
    claims = tmp_path / "claims.txt"
    claims.write_text(f"MOFA-96 {a[:10]}\nMOFA-100 {b[:10]}\n")
    manifest = chain_manifest(tmp_path, "MOFA-96,MOFA-100")
    rc, out, _ = run_json(
        tmp_path, [issue("MOFA-96", 1), issue("MOFA-100", 2)], ["--claims", str(claims), "--manifest", str(manifest)]
    )
    assert {i["key"]: i["verdict"] for i in read_json(out)["issues"]} == {"MOFA-96": "release", "MOFA-100": "release"}


def test_a_chain_member_with_no_claims_and_not_found_keeps_the_chain_waiting(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: gb side")
    a = sha_of(tmp_path / "composer")
    claims = tmp_path / "claims.txt"
    claims.write_text(f"MOFA-96 {a[:10]}\n")
    manifest = chain_manifest(tmp_path, "MOFA-96,MOFA-127")  # MOFA-127 unknown to Jira and the claims
    rc, out, _ = run_json(tmp_path, [issue("MOFA-96", 1)], ["--claims", str(claims), "--manifest", str(manifest)])
    assert read_json(out)["issues"][0]["reason"] == "partial_chain"


def test_an_unreadable_or_malformed_manifest_releases_nothing(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: a (AB#5)")
    for name, text in (("missing", None), ("bad", "chain|x|MOFA-1|b\n"), ("junk", "chain|x|MOFA-1,oops|b\n")):
        path = tmp_path / f"{name}.manifest"
        if text is not None:
            path.write_text(text)
        out = tmp_path / "in" / "verified-mofa.json"
        if out.exists():
            out.unlink()
        rc, out, jira = run_json(tmp_path, [issue("MOFA-50", 5)], ["--manifest", str(path)])
        assert jira.writes() == []
        assert all(i["verdict"] == "left" for i in read_json(out)["issues"]) if out.exists() else rc != 0


def test_one_squash_sha_claimed_by_two_keys_releases_both_once_the_chain_is_complete(tmp_path):
    ado = Ado(tmp_path)
    ado.commit("composer", "squash of history work")
    squash = sha_of(tmp_path / "composer")
    claims = tmp_path / "claims.txt"
    claims.write_text(f"MOFA-120 {squash[:10]}\nMOFA-128 {squash[:10]}\n")
    manifest = chain_manifest(tmp_path, "MOFA-120,MOFA-128")
    rc, out, _ = run_json(
        tmp_path, [issue("MOFA-120", 7), issue("MOFA-128", 8)], ["--claims", str(claims), "--manifest", str(manifest)]
    )
    assert {i["key"]: i["verdict"] for i in read_json(out)["issues"]} == {"MOFA-120": "release", "MOFA-128": "release"}


def test_a_chain_member_without_claims_is_not_complete_even_when_its_shared_ab_is_on_main(tmp_path, capsys):
    ado = Ado(tmp_path)
    ado.commit("composer", "feat: history work (AB#1476)")  # 120's commit; AB#1476 is shared with 128
    first = sha_of(tmp_path / "composer")
    claims = tmp_path / "claims.txt"
    claims.write_text(f"MOFA-120 {first[:10]}\n")  # MOFA-128 has no claims at all
    manifest = chain_manifest(tmp_path, "MOFA-120,MOFA-128")
    issues = [issue("MOFA-120", 1476), issue("MOFA-128", 1476)]
    rc, out, jira = run_json(tmp_path, issues, ["--claims", str(claims), "--manifest", str(manifest)])
    rows = {i["key"]: i["reason"] for i in read_json(out)["issues"]}
    assert rows["MOFA-120"] == "partial_chain" and rows["MOFA-128"] != "ok" and jira.writes() == []
    assert "ATTENTION MOFA-120" in capsys.readouterr().out


def test_a_claimed_sha_on_a_local_branch_only_is_unpushed_not_missing(tmp_path):
    Ado(tmp_path)
    work = tmp_path / "composer"
    git(work, "checkout", "-q", "-b", "integration/history-supersedes", "main")
    (work / "local-only.txt").write_text("x")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "feat: local branch work")
    local = git(work, "rev-parse", "HEAD").strip()
    git(work, "checkout", "-q", "main")
    for text, reason in (
        (f"MOFA-120 {local[:10]}\n", "pending_unpushed"),
        ("MOFA-120 deadbeef12\n", "claimed_missing"),
    ):
        claims = claims_file(tmp_path, text)
        rc, out, jira = run_json(tmp_path, [issue("MOFA-120", 1476)], ["--claims", str(claims)])
        row = read_json(out)["issues"][0]
        assert (row["verdict"], row["reason"]) == ("left", reason) and jira.writes() == []
