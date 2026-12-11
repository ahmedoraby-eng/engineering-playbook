"""Release accepted MOFA issues whose code has reached the ministry's ADO `main` (refs BASITA-208; Ahmed, 11/12/2026).

MOFA code is not merged on GitHub: Ahmed pushes batches to the ministry's Azure DevOps, so release.py (GitHub PRs, DFP)
cannot judge it. The rule here is the same idea on git: a MOFA issue moves from `Ready for Release` to `Released` only
when (a) it is in Ready for Release, so Adam accepted it, and (b) every commit that carries its key (`MOFA-21`) or its
ADO id (`AB#1232`; the issue's summary starts `[ADO-1232]`) is contained in `origin/main` of the local clones, after a
`git fetch`. The clones are read only: this module never pushes, never writes to ADO, never changes a working tree.

For each issue, in the clones of every repository:
  - the commits in `origin/main` that name it are the evidence; none at all means nothing shipped, so it is left;
  - a commit that names it and sits only on another `origin/*` branch, or only on the clone's LOCAL main (unpushed
    work), and is not patch-equivalent to a commit in origin/main (so a squash merge doesn't count), means a batch is
    still open: left. A reshaped commit whose change reached ADO under another sha is listed in `--superseded`
    (`<local sha> <ADO sha>` per line, each ADO sha checked to be in origin/main), never dropped by loosening the check;
  - one ADO story is often several MOFA issues (commits carry only AB#): an issue whose AB# is shared is released only
    when every issue that mirrors it is in Ready for Release or Released;
  - otherwise it moves to Released, with a comment naming the repositories and commits.
A `no-ado` issue with no ADO id (Basita-only work such as documentation, not shipped through ADO) with no commit at all
is released like DFP's «no PR» case. It never moves an issue from another status, never an Epic, never an issue with the
label `release-hold`, never one whose Fix Version isn't in `--versions` (the same gate as release.py), and never when a
fetch or a read failed: the clones are then not trustworthy, so nothing at all is released.

    python -m atl_agent.release_mofa --agent sherif --versions "MOFA 0.1,MOFA 0.2" [--dry-run] [--clones DIR]
        [--repos composer,frontend,mofa-governance-body-service] [--no-fetch] [--log FILE]

Run hourly by basita-ops jira-attention.sh, behind AUTO_RELEASE_MOFA in jira-agents.conf. The output and the log name
issue keys, repo folder names and counts only, never a ticket summary, a branch name or git's own
error text: MOFA ticket text stays out of basita-ops (Ahmed, 08/12/2026).
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from .client import AtlClient, AtlError, account_for, default_cloud_id, keychain_token
from .release import HOLD_LABEL, parse_versions, version_gate

PROJECT = "MOFA"
FROM, TO = "Ready for Release", "Released"
JQL = f'project = {PROJECT} AND status = "{FROM}" AND issuetype != Epic'
ISSUE_LIMIT = 200
ALL_JQL = f"project = {PROJECT} AND issuetype != Epic"
ALL_LIMIT = 1000
OK_STATUSES = (FROM.lower(), TO.lower())
NO_ADO_LABEL = "no-ado"
DEFAULT_CLONES = "~/Code/mazeed/mofa"
DEFAULT_REPOS = ("composer", "frontend", "mofa-governance-body-service")
MAIN = "origin/main"
LOG_HEADING = "## Released automatically, MOFA (BASITA-208)"
LOG_INTRO = (
    "Moved from Ready for Release to Released by `python -m atl_agent.release_mofa` (playbook), run by "
    "`jira-attention.sh`: accepted, and every commit that names the issue is in ADO `origin/main`. Keys only here; the "
    "evidence is in the Jira comment."
)

_ADO_SUMMARY = re.compile(r"^\s*\[ADO-(\d+)\]", re.IGNORECASE)
_FS, _RS = "\x1f", "\x1e"  # field and record separators of the git log format

Git = Callable[..., str]


def ado_id(issue: dict) -> str:
    """The ADO work item id the issue mirrors (its summary starts `[ADO-1232]`), or ""."""
    found = _ADO_SUMMARY.match(issue.get("summary") or "")
    return found.group(1) if found else ""


def names_issue(message: str, key: str, ado: str) -> bool:
    """Whether a commit message carries the issue's key or its ADO id, as a whole token: MOFA-2 is not MOFA-21 and AB#14
    is not AB#1475."""
    patterns = [rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_-])"]
    if ado:
        patterns.append(rf"(?<![A-Za-z0-9_])AB#{re.escape(ado)}(?![0-9])")
    return any(re.search(p, message, re.IGNORECASE) for p in patterns)


class MofaGit:
    """The local clones, read once per run: `git fetch`, then the messages of `origin/main` and of the commits that sit
    only on other `origin/*` branches. Any git failure raises AtlError, so a partial read never releases anything."""

    def __init__(
        self, base: str, repos: tuple, fetch: bool = True, run: Callable = subprocess.run, superseded: str = ""
    ):
        self.superseded_file = superseded
        self.superseded: dict[str, str] = {}
        self.base = Path(base).expanduser()
        self.repos = tuple(repos)
        self.fetch = fetch
        self.run = run
        self._main: dict[str, list[tuple[str, str]]] = {}
        self._open: dict[str, list[tuple[str, str, str]]] = {}
        self.loaded = False

    def _git(self, repo: str, *args: str) -> str:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
        try:
            done = self.run(
                ["git", "-C", str(self.base / repo), *args], capture_output=True, text=True, env=env, timeout=300
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise AtlError(f"{repo}: git {args[0]} could not run") from error
        if done.returncode != 0:
            # No stderr or branch names in the message: it is printed into basita-ops (repo folder only).
            raise AtlError(f"{repo}: git {args[0]} failed")
        return done.stdout

    def load(self) -> None:
        if self.loaded:
            return
        for repo in self.repos:
            if not (self.base / repo / ".git").exists():
                raise AtlError(f"{repo}: no clone under {self.base}")
            if self.fetch:
                self._git(repo, "fetch", "--prune", "origin")
            self._git(repo, "rev-parse", "--verify", "--quiet", MAIN)
            self._main[repo] = self._records(self._git(repo, "log", MAIN, "--no-merges", f"--format=%H{_FS}%B{_RS}"))
            self._open[repo] = self._open_commits(repo)
        self._apply_superseded()
        self.loaded = True

    def _apply_superseded(self) -> None:
        """Drop the pending commits listed as `<local sha> <ADO sha>` in the superseded file: a reshaped commit whose
        change reached ADO main under another sha (a reviewed list; each ADO sha must really be in origin/main)."""
        if not self.superseded_file:
            return
        try:
            text = Path(self.superseded_file).expanduser().read_text(encoding="utf-8")
        except OSError as error:
            raise AtlError("the superseded list could not be read") from error
        pairs = []
        for line in text.splitlines():
            fields = line.split("#", 1)[0].split()
            if len(fields) >= 2:
                pairs.append((fields[0].lower(), fields[1].lower()))
        main_shas = {repo: {sha for sha, _ in self._main[repo]} for repo in self.repos}
        for local, ado in pairs:
            hit = [
                (repo, sha)
                for repo in self.repos
                for _, sha, _ in self._open[repo]
                if sha.startswith(local) and len(local) >= 7
            ]
            for repo, sha in hit:
                if any(full.startswith(ado) for full in main_shas[repo]) and len(ado) >= 7:
                    self._open[repo] = [row for row in self._open[repo] if row[1] != sha]
                    self.superseded[sha] = ado

    @staticmethod
    def _records(text: str) -> list[tuple[str, str]]:
        rows = []
        for record in text.split(_RS):
            sha, _, message = record.strip("\n").partition(_FS)
            if sha.strip():
                rows.append((sha.strip(), message))
        return rows

    def _open_commits(self, repo: str) -> list[tuple[str, str, str]]:
        """(branch, sha, message) of each commit on an origin branch other than main whose change is not already in
        main (`--cherry-pick` drops the patch-equivalent ones, so a squashed or rebased merge isn't pending)."""
        refs = self._git(repo, "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin").split()
        # Our unpushed work lives on the clone's LOCAL main, ahead of origin/main: it is pending too.
        local = self._git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/main").split()
        out = []
        for ref in [*refs, *local]:
            if ref in (MAIN, "origin", "origin/HEAD"):
                continue
            text = self._git(
                repo,
                "log",
                "--right-only",
                "--cherry-pick",
                "--no-merges",
                f"--format=%H{_FS}%B{_RS}",
                f"{MAIN}...{ref}",
            )
            out += [(ref, sha, message) for sha, message in self._records(text)]
        return out

    def evidence(self, key: str, ado: str) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
        """(repo, sha) of the commits in main that name the issue; (repo, branch, sha) of the ones still open."""
        self.load()
        shipped = [(r, sha) for r in self.repos for sha, msg in self._main[r] if names_issue(msg, key, ado)]
        seen: set = set()
        pending = []
        for r in self.repos:
            for b, sha, msg in self._open[r]:
                if (r, sha) not in seen and names_issue(msg, key, ado):
                    seen.add((r, sha))
                    pending.append((r, b, sha))
        return shipped, pending


def decide(issue: dict, shipped: list, pending: list) -> tuple[str, str]:
    """("release", "") or ("leave", reason)."""
    if pending:
        repos = ", ".join(sorted({repo for repo, _, _ in pending}))
        return "leave", f"{len(pending)} commit(s) not in ADO main yet ({repos})"
    if shipped:
        return "release", ""
    if NO_ADO_LABEL in (issue.get("labels") or []) and not ado_id(issue):
        return "release", ""
    return "leave", "no commit in ADO main names it yet" if ado_id(issue) else "no ADO id and no commit names it"


def shared_block(ado: str, key: str, group: dict[str, list[dict]]) -> str:
    """Why an ADO id shared with other MOFA issues keeps this one, or "": every issue that mirrors the same ADO story
    must be in Ready for Release or Released (one story is often several issues, and commits carry only AB#)."""
    others = [i for i in group.get(ado, []) if i["key"] != key]
    waiting = [i["key"] for i in others if (i.get("status") or "").lower() not in OK_STATUSES]
    if waiting:
        return f"AB#{ado} is shared with {', '.join(sorted(waiting))}, not yet in {FROM} or {TO}"
    return ""


def comment_text(key: str, ado: str, shipped: list) -> str:
    head = f"Released automatically (BASITA-208): accepted ({FROM}) and "
    if not shipped:
        return head + f"{key} is Basita-only work ({NO_ADO_LABEL}); no commit names it."
    ids = f"{key} / AB#{ado}" if ado else key
    repos = sorted({r for r, _ in shipped})
    lines = "\n".join(f"{r}: {sha[:10]}" for r, sha in shipped)
    return (
        head
        + f"every commit that names it ({ids}) is in ADO origin/main of {', '.join(repos)}, as of the last fetch:\n"
        + lines
    )


def _now_status(client: AtlClient, key: str) -> tuple[str, str, list[str], list[str]]:
    found = client.jira_jql(f"key = {key}", limit=1)["issues"]
    if not found:
        raise AtlError(f"{key}: not found when read again")
    i = found[0]
    return i["status"], i["type"], list(i.get("fix_versions") or []), list(i.get("labels") or [])


def release_issues(
    client: AtlClient,
    git: MofaGit,
    dry_run: bool = False,
    issues: list[dict] | None = None,
    versions: frozenset[str] = frozenset(),
) -> tuple[list[str], list[str], bool]:
    """Release what qualifies. Returns (one line per issue, the log rows of the moves, whether anything failed). The
    lines carry keys and counts, no ticket text."""
    issues = client.jira_jql(JQL, limit=ISSUE_LIMIT)["issues"] if issues is None else issues
    lines: list[str] = []
    moved: list[str] = []
    failed = False
    try:
        git.load()  # one fetch and read for the run; a failure leaves every issue
    except AtlError as error:
        return [f"{i['key']}: left, the ADO clones could not be read ({error})" for i in issues], [], True
    group: dict[str, list[dict]] = {}
    try:
        everything = client.jira_jql(ALL_JQL, limit=ALL_LIMIT)["issues"] if issues else []
    except AtlError as error:
        return [f"{i['key']}: left, the shared ADO ids could not be read ({error})" for i in issues], [], True
    for other in everything:
        if ado_id(other):
            group.setdefault(ado_id(other), []).append(other)
    for issue in issues:
        key = issue["key"]
        if not key.startswith(f"{PROJECT}-"):
            lines.append(f"{key}: left, not a {PROJECT} issue")
            continue
        if issue.get("type") == "Epic":
            lines.append(f"{key}: left, an Epic is never released automatically")
            continue
        if (issue.get("status") or "").lower() != FROM.lower():
            lines.append(f"{key}: left in {issue.get('status')}, only {FROM} moves")
            continue
        if HOLD_LABEL in (issue.get("labels") or []):
            lines.append(f"{key}: left, labelled {HOLD_LABEL}")
            continue
        held = version_gate(list(issue.get("fix_versions") or []), versions)
        if held:
            lines.append(f"{key}: left, {held}")
            continue
        ado = ado_id(issue)
        shared = shared_block(ado, key, group) if ado else ""
        if shared:
            lines.append(f"{key}: left, {shared}")
            continue
        shipped, pending = git.evidence(key, ado)
        verdict, reason = decide(issue, shipped, pending)
        if verdict == "leave":
            lines.append(f"{key}: left, {reason}")
            continue
        shown = f"{len(shipped)} commit(s) in main" if shipped else "no commit"
        try:
            status, kind, fix_now, labels_now = _now_status(client, key)
        except AtlError as error:
            lines.append(f"{key}: left, could not read it again ({error})")
            failed = True
            continue
        if status.lower() != FROM.lower():
            lines.append(f"{key}: left, now in {status}")
            continue
        if kind == "Epic":
            lines.append(f"{key}: left, an Epic is never released automatically")
            continue
        if HOLD_LABEL in labels_now:
            lines.append(f"{key}: left, labelled {HOLD_LABEL} (read again)")
            continue
        held = version_gate(fix_now, versions)
        if held:
            lines.append(f"{key}: left, {held} (read again)")
            continue
        if dry_run:
            lines.append(f"{key}: would move {FROM} -> {TO} ({shown})")
            continue
        try:
            new_status = client.jira_close(key, TO)
        except AtlError as error:
            lines.append(f"{key}: left, the move failed ({error})")
            failed = True
            continue
        when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        moved.append(f"| {when} | {key} | {FROM} -> {new_status} | {shown} |")
        try:
            client.jira_comment(key, f"{comment_text(key, ado, shipped)}\n\n— {client.signature}")
        except AtlError as error:
            lines.append(f"{key}: {FROM} -> {new_status} ({shown}), but the comment failed ({error})")
            failed = True
            continue
        lines.append(f"{key}: {FROM} -> {new_status} ({shown})")
    return lines, moved, failed


def append_log(path: str, rows: list[str]) -> None:
    """Append the moves to the log file's own section; add the section when it is missing."""
    if not rows:
        return
    file = Path(path)
    text = file.read_text(encoding="utf-8") if file.exists() else ""
    with file.open("a", encoding="utf-8") as handle:
        if LOG_HEADING not in text.splitlines():
            if text and not text.endswith("\n"):
                handle.write("\n")
            handle.write(f"\n{LOG_HEADING}\n\n{LOG_INTRO}\n\n| When | Issue | Move | Evidence |\n|---|---|---|---|\n")
        handle.write("".join(f"{row}\n" for row in rows))


def main(
    argv: list[str] | None = None,
    environ=None,
    transport=None,
    token_source=keychain_token,
    git: MofaGit | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="atl-release-mofa", description=__doc__.splitlines()[0])
    parser.add_argument("--agent", required=True, help="whose Atlassian account moves and comments, e.g. sherif")
    parser.add_argument("--dry-run", action="store_true", help="read only: print what would move, write nothing")
    parser.add_argument("--clones", default=DEFAULT_CLONES, help="folder that holds the ADO clones")
    parser.add_argument("--repos", default=",".join(DEFAULT_REPOS), help="clone folder names, comma-separated")
    parser.add_argument(
        "--superseded", default="", help="file of `<local sha> <ADO sha>` lines: reshaped commits already in ADO main"
    )
    parser.add_argument("--no-fetch", action="store_true", help="skip `git fetch` (tests, or a fetch done just before)")
    parser.add_argument("--log", default="", help="append the moves to this Markdown file")
    parser.add_argument("--versions", required=True, help='the Fix Versions open now, e.g. "MOFA 0.1,MOFA 0.2"')
    args = parser.parse_args(argv)
    environ = os.environ if environ is None else environ
    repos = tuple(r.strip() for r in args.repos.split(",") if r.strip())
    if not repos:
        print("atl-release-mofa: --repos is empty, nothing read", file=sys.stderr)
        return 2
    versions = parse_versions(args.versions)
    if not versions:
        print("atl-release-mofa: --versions is empty, nothing released", file=sys.stderr)
        return 2
    try:
        agent = args.agent.lower()
        token = environ.get("ATL_TOKEN") or token_source(account_for(agent), "jira")
        kwargs = {"transport": transport} if transport else {}
        client = AtlClient(
            agent, default_cloud_id(environ), token, environ.get("BASITA_AGENT_DOMAIN", "basitasolutions.com"), **kwargs
        )
        reader = git or MofaGit(args.clones, repos, fetch=not args.no_fetch, superseded=args.superseded)
        lines, moved, failed = release_issues(client, reader, args.dry_run, versions=versions)
    except AtlError as error:
        print(f"atl-release-mofa: {error}", file=sys.stderr)
        return 1
    mode = "dry run, nothing written" if args.dry_run else f"{len(moved)} moved"
    print(f"atl-release-mofa: {len(lines)} {FROM} issue(s), {mode}")
    for line in lines:
        print(line)
    if args.log and not args.dry_run:
        try:
            append_log(args.log, moved)
        except OSError as error:
            print(
                f"atl-release-mofa: the moves happened but {args.log} could not be written ({error})", file=sys.stderr
            )
            return 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
