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
  - a ticket with a line in `--claims` (`MOFA-118 <sha> ...`, kept by whoever pushes the batch; no Basita key ever
    reaches ADO) is judged on its own claimed commits: each must be in origin/main (a claimed sha found nowhere leaves
    it), and a sibling's claimed commits and the shared-AB# rule don't apply to it;
  - otherwise one ADO story is often several MOFA issues (commits carry only AB#, so an AB# match could be another
    key's commit): an issue without claims whose AB# is shared with another issue never releases, with an
    ATTENTION line; an unshared AB# works as before;
  - otherwise it moves to Released, with a comment naming the repositories and commits.
A `no-ado` issue with no ADO id (Basita-only work such as documentation, not shipped through ADO) with no commit at all
is released like DFP's «no PR» case. It never moves an issue from another status, never an Epic, never an issue with the
label `release-hold`, never one whose Fix Version isn't in `--versions` (the same gate as release.py), and never when a
fetch or a read failed: the clones are then not trustworthy, so nothing at all is released.

    python -m atl_agent.release_mofa --agent sherif --versions "MOFA 0.1,MOFA 0.2" [--dry-run] [--clones DIR]
        [--repos composer,frontend,mofa-governance-body-service] [--no-fetch] [--log FILE]

It also refuses to run unless the playbook checkout it runs from contains commit c3911b2 (`--require-commit`).

Run hourly by basita-ops jira-attention.sh, behind AUTO_RELEASE_MOFA in jira-agents.conf. The output and the log name
issue keys, repo folder names and counts only, never a ticket summary, a branch name or git's own
error text: MOFA ticket text stays out of basita-ops (Ahmed, 08/12/2026).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from .client import AtlClient, AtlError, account_for, default_cloud_id, keychain_token
from .release import HOLD_LABEL, parse_versions, version_gate

_UTC = datetime.timezone.utc  # noqa: UP017 - datetime.UTC is Python 3.11, and the CLI also runs on macOS's 3.9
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
# The playbook merge that made this rule reviewed (#86). The job runs only from a checkout that contains it (Yousef):
# a stale or side-branch checkout could run an older rule with the job switched on.
REQUIRED_COMMIT = "c3911b2"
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
        self,
        base: str,
        repos: tuple,
        fetch: bool = True,
        run: Callable = subprocess.run,
        superseded: str = "",
        claims: str = "",
        manifest: str = "",
    ):
        self.manifest_file = manifest
        self.chains: list[tuple[str, ...]] = []
        self.claims_file = claims
        self.claims: dict[str, list[str]] = {}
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
        self._load_claims()
        self._load_manifest()
        self.loaded = True

    def _load_manifest(self) -> None:
        """`chain|<name>|MOFA-a,MOFA-b,...|<branch>` lines of release.manifest: keys that ship only together. Read fresh
        every run. Unreadable or a malformed chain line is an error (fail closed); other line kinds are the merge
        gate's business and ignored here."""
        if not self.manifest_file:
            return
        try:
            text = Path(self.manifest_file).expanduser().read_text(encoding="utf-8")
        except OSError as error:
            raise AtlError("the release manifest could not be read") from error
        for number, line in enumerate(text.splitlines(), 1):
            line = line.split("#", 1)[0].strip()
            if not line.startswith("chain|"):
                continue
            fields = line.split("|")
            keys = tuple(k.strip().upper() for k in fields[2].split(",")) if len(fields) >= 3 else ()
            if len(keys) < 2 or not all(re.fullmatch(rf"{PROJECT}-\d+", k) for k in keys):
                raise AtlError(f"the release manifest has a malformed chain line ({number})")
            self.chains.append(keys)

    def _load_claims(self) -> None:
        """Per-ticket claims: `MOFA-118 <sha> [<sha> ...]` per line (7 to 40 hex chars, any clone). ADO commits carry
        only AB#, never a Basita key, so a ticket that shares its AB# with others says here which commits are its own.
        `--claims` is a file or a folder of `*.md` / `*.txt` files. Claims list ADO shas: the commits as they landed on
        origin/main, not local cherry-pick shas. A `.md` file (a push-batch file) is read only through its fenced block
        with the info string `claims`, which must be exactly one, and is skipped when it has none; a `.txt` file is
        plain lines, `#` starts a comment. A malformed line is an error: the claims decide a release."""
        if not self.claims_file:
            return
        base = Path(self.claims_file).expanduser()
        try:
            files = sorted(f for f in base.iterdir() if f.suffix in (".md", ".txt")) if base.is_dir() else [base]
            texts = [f.read_text(encoding="utf-8") for f in files]
        except OSError as error:
            raise AtlError("the claims file could not be read") from error
        for name, text in zip(files, texts):  # noqa: B905 - strict= is Python 3.10; the CLI also runs on macOS's 3.9
            fenced = re.findall(r"^```claims[ \t]*\n(.*?)^```[ \t]*$", text, flags=re.DOTALL | re.MULTILINE)
            if "```claims" in text and len(fenced) != 1:
                raise AtlError("a claims file must hold exactly one claims block")
            if name.suffix == ".md":
                if fenced:  # a .md file (a push-batch file) is read only through its claims block, else skipped
                    self._parse_claims(fenced[0])
            else:
                self._parse_claims(fenced[0] if fenced else text)

    def _parse_claims(self, text: str) -> None:
        for number, line in enumerate(text.splitlines(), 1):
            fields = line.split("#", 1)[0].split()
            if not fields:
                continue
            key, shas = fields[0].upper(), [f.lower() for f in fields[1:]]
            valid = [bool(re.fullmatch(r"[0-9a-f]{7,40}", x)) for x in shas]
            if not re.fullmatch(rf"{PROJECT}-\d+", key) or not shas or not all(valid):
                raise AtlError(f"the claims file has a malformed line ({number})")
            self.claims.setdefault(key, []).extend(shas)

    def claimed_evidence(self, key: str) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]], list[str]] | None:
        """For a ticket with claims: (shipped, pending, missing). `shipped` are its claimed commits in origin/main;
        `pending` its claimed commits only on another branch or local main; `missing` its claimed shas found nowhere
        (not pushed, or mistyped). None when the ticket has no claims."""
        self.load()
        mine = self.claims.get(key)
        if not mine:
            return None
        shipped, pending, found = [], [], set()
        for r in self.repos:
            for sha, _ in self._main[r]:
                hit = [c for c in mine if sha.startswith(c)]
                if hit:
                    shipped.append((r, sha))
                    found.update(hit)
            for b, sha, _ in self._open[r]:
                hit = [c for c in mine if sha.startswith(c)]
                if hit:
                    pending.append((r, b, sha))
                    found.update(hit)
        return shipped, pending, [c for c in mine if c not in found]

    def exists_locally(self, sha: str) -> bool:
        """Read only: whether the clones hold this commit anywhere (a local branch, an unpushed commit), though ADO
        does not have it yet. Tells «unpushed» from «does not exist» for a claimed sha."""
        for repo in self.repos:
            try:
                done = self.run(
                    ["git", "-C", str(self.base / repo), "cat-file", "-e", f"{sha}^{{commit}}"],
                    capture_output=True,
                    timeout=60,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if done.returncode == 0:
                return True
        return False

    def claimed_by_others(self, key: str, sha: str) -> bool:
        return any(sha.startswith(c) for other, shas in self.claims.items() if other != key for c in shas)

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
        """(repo, sha) of the commits in main that name the issue; (repo, branch, sha) of the ones still open. Open
        commits that another ticket has claimed don't count against this one."""
        self.load()
        shipped = [(r, sha) for r in self.repos for sha, msg in self._main[r] if names_issue(msg, key, ado)]
        seen: set = set()
        pending = []
        for r in self.repos:
            for b, sha, msg in self._open[r]:
                if (r, sha) not in seen and names_issue(msg, key, ado) and not self.claimed_by_others(key, sha):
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


def gate_code(text: str) -> str:
    """A short code for a version_gate() reason."""
    if "no current versions" in text:
        return "no_current_versions"
    if "no Fix Version" in text:
        return "no_fix_version"
    return "planned_version"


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
    records: list[dict] | None = None,
) -> tuple[list[str], list[str], bool]:
    """Release what qualifies. Returns (one line per issue, the log rows of the moves, whether anything failed). The
    lines carry keys and counts, no ticket text. `records`, when given, gets one {key, verdict, reason, shipped,
    pending} per issue (reason is a short code), for the verified file read by n8n."""

    def rec(key: str, verdict: str, reason: str, shipped: int = 0, pending: int = 0) -> None:
        if records is not None:
            records.append({"key": key, "verdict": verdict, "reason": reason, "shipped": shipped, "pending": pending})

    issues = client.jira_jql(JQL, limit=ISSUE_LIMIT)["issues"] if issues is None else issues
    lines: list[str] = []
    moved: list[str] = []
    failed = False
    try:
        git.load()  # one fetch and read for the run; a failure leaves every issue
    except AtlError as error:
        for i in issues:
            rec(i["key"], "left", "clones_unreadable")
        return [f"{i['key']}: left, the ADO clones could not be read ({error})" for i in issues], [], True
    group: dict[str, list[dict]] = {}
    try:
        everything = client.jira_jql(ALL_JQL, limit=ALL_LIMIT)["issues"] if issues else []
    except AtlError as error:
        for i in issues:
            rec(i["key"], "left", "shared_ids_unreadable")
        return [f"{i['key']}: left, the shared ADO ids could not be read ({error})" for i in issues], [], True
    for other in everything:
        if ado_id(other):
            group.setdefault(ado_id(other), []).append(other)

    def member_state(member: str) -> tuple[int, bool]:
        """(commits in main, fully on main) for one key of a chain, through its CLAIMS only: AB# ids are shared across
        keys, so an AB# match could mark a member complete with another key's commits. No claims = not complete."""
        claimed = git.claimed_evidence(member)
        if claimed is None:
            return 0, False
        done, pend, miss = claimed
        return len(done), bool(done) and not pend and not miss

    def chain_of(member: str) -> tuple[str, ...]:
        return next((c for c in git.chains if member in c), ())

    for issue in issues:
        key = issue["key"]
        if not key.startswith(f"{PROJECT}-"):
            lines.append(f"{key}: left, not a {PROJECT} issue")
            rec(key, "left", "not_mofa")
            continue
        if issue.get("type") == "Epic":
            lines.append(f"{key}: left, an Epic is never released automatically")
            rec(key, "left", "epic")
            continue
        if (issue.get("status") or "").lower() != FROM.lower():
            lines.append(f"{key}: left in {issue.get('status')}, only {FROM} moves")
            rec(key, "left", "wrong_status")
            continue
        if HOLD_LABEL in (issue.get("labels") or []):
            lines.append(f"{key}: left, labelled {HOLD_LABEL}")
            rec(key, "left", "release_hold")
            continue
        held = version_gate(list(issue.get("fix_versions") or []), versions)
        if held:
            lines.append(f"{key}: left, {held}")
            rec(key, "left", gate_code(held))
            continue
        ado = ado_id(issue)
        claimed = git.claimed_evidence(key)
        if claimed is not None:
            # Per ticket: its own claimed commits decide; a sibling's claimed commits don't block it. Unclaimed commits
            # that name the AB# still do (they may be this ticket's).
            shipped, pending, missing = claimed
            _, others = git.evidence(key, ado)
            pending = pending + [p for p in others if p not in pending]
            if missing:
                nowhere = [c for c in missing if not git.exists_locally(c)]
                kept = f", {len(shipped)} already in main" if shipped else ""
                if nowhere:
                    lines.append(
                        f"ATTENTION {key}: left, {len(nowhere)} claimed commit(s) exist in no clone (mistyped?){kept}"
                    )
                    rec(key, "left", "partial_chain" if shipped else "claimed_missing", len(shipped), len(pending))
                elif shipped:
                    lines.append(
                        f"ATTENTION {key}: left, {len(missing)} claimed commit(s) local only, not pushed{kept}"
                    )
                    rec(key, "left", "partial_chain", len(shipped), len(pending))
                else:
                    lines.append(f"{key}: left, {len(missing)} claimed commit(s) local only, not pushed to ADO yet")
                    rec(key, "left", "pending_unpushed", 0, len(missing))
                continue
        else:
            if ado and any(i["key"] != key for i in group.get(ado, [])):
                lines.append(f"ATTENTION {key}: left, AB#{ado} shared, no claims (list its commits in the claims)")
                rec(key, "left", "shared_no_claims")
                continue
            shipped, pending = git.evidence(key, ado)
        chain = chain_of(key)
        if chain:
            states = {m: member_state(m) for m in chain}
            if not all(done for _, done in states.values()) and any(n for n, _ in states.values()):
                waiting = ", ".join(m for m in chain if not states[m][1])
                lines.append(f"ATTENTION {key}: left, its chain is partial ({waiting} not fully in ADO main yet)")
                rec(key, "left", "partial_chain", len(shipped), len(pending))
                continue
        verdict, reason = decide(issue, shipped, pending)
        if verdict == "leave":
            partial = bool(pending and shipped)
            lines.append(f"{'ATTENTION ' if partial else ''}{key}: left, {reason}")
            code = "partial_chain" if partial else ("pending_unpushed" if pending else "no_commit")
            rec(key, "left", code, len(shipped), len(pending))
            continue
        shown = f"{len(shipped)} commit(s) in main" if shipped else "no commit"
        try:
            status, kind, fix_now, labels_now = _now_status(client, key)
        except AtlError as error:
            lines.append(f"{key}: left, could not read it again ({error})")
            rec(key, "left", "reread_failed", len(shipped))
            failed = True
            continue
        if status.lower() != FROM.lower():
            lines.append(f"{key}: left, now in {status}")
            rec(key, "left", "wrong_status", len(shipped))
            continue
        if kind == "Epic":
            lines.append(f"{key}: left, an Epic is never released automatically")
            rec(key, "left", "epic", len(shipped))
            continue
        if HOLD_LABEL in labels_now:
            lines.append(f"{key}: left, labelled {HOLD_LABEL} (read again)")
            rec(key, "left", "release_hold", len(shipped))
            continue
        held = version_gate(fix_now, versions)
        if held:
            lines.append(f"{key}: left, {held} (read again)")
            rec(key, "left", gate_code(held), len(shipped))
            continue
        if dry_run:
            lines.append(f"{key}: would move {FROM} -> {TO} ({shown})")
            rec(key, "release", "ok" if shipped else "no_ado_no_commit", len(shipped), 0)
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


def playbook_has(commit: str, run: Callable = subprocess.run, where: str = "") -> bool:
    """Whether `commit` is an ancestor of HEAD in the playbook checkout this module runs from. False when it is not a
    git checkout or the commit is unknown: the job then runs nothing."""
    folder = where or str(Path(__file__).resolve().parent)
    try:
        done = run(
            ["git", "-C", folder, "merge-base", "--is-ancestor", commit, "HEAD"], capture_output=True, timeout=60
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


SCHEMA = 1


def playbook_sha(where: str = "", run: Callable = subprocess.run) -> str:
    """The full HEAD sha of the playbook checkout this module runs from, or ""."""
    folder = where or str(Path(__file__).resolve().parent)
    try:
        done = run(["git", "-C", folder, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def verified_payload(
    records: list[dict], versions: frozenset[str], guard_ok: bool, sha: str, now: datetime.datetime | None = None
) -> dict:
    """The file n8n reads (schema 1): keys, verdicts, reason codes and counts only; no ticket text, no commit text. With
    the guard failed it carries no issues at all."""
    when = (now or datetime.datetime.now(_UTC)).astimezone(_UTC)
    return {
        "schema": SCHEMA,
        "generated_at": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "playbook_sha": sha,
        "guard_ok": bool(guard_ok),
        "versions": sorted(versions),
        "issues": sorted(records, key=lambda r: int(r["key"].split("-")[1])) if guard_ok else [],
    }


def write_verified(path: str, payload: dict) -> None:
    """Atomically (temp file in the same folder, then rename) write the payload, readable by the owner's group."""
    target = Path(path)
    temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        temp.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
        temp.chmod(0o640)
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink()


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
        "--require-commit",
        default=REQUIRED_COMMIT,
        help="run only when this commit is an ancestor of the playbook checkout's HEAD (empty: no check)",
    )
    parser.add_argument(
        "--claims",
        default="",
        help="file or folder of `MOFA-n <sha> ...` lines (or push-batch files with a claims block)",
    )
    parser.add_argument(
        "--superseded", default="", help="file of `<local sha> <ADO sha>` lines: reshaped commits already in ADO main"
    )
    parser.add_argument(
        "--manifest",
        default="",
        help="release.manifest: keys of a `chain|name|MOFA-a,MOFA-b|branch` line release only when every key of the "
        "chain is fully in ADO main (unreadable or malformed: nothing is released)",
    )
    parser.add_argument(
        "--json-out",
        default="",
        help="read only, never writes to Jira: write the verified file for n8n (schema 1) here, atomically",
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
    if args.require_commit and not playbook_has(args.require_commit):
        if args.json_out:  # the file says so: n8n then refuses and posts one notice
            write_verified(args.json_out, verified_payload([], versions, False, playbook_sha()))
        print(
            f"atl-release-mofa: the playbook checkout does not contain {args.require_commit}, nothing read or released",
            file=sys.stderr,
        )
        return 1
    try:
        agent = args.agent.lower()
        token = environ.get("ATL_TOKEN") or token_source(account_for(agent), "jira")
        kwargs = {"transport": transport} if transport else {}
        client = AtlClient(
            agent, default_cloud_id(environ), token, environ.get("BASITA_AGENT_DOMAIN", "basitasolutions.com"), **kwargs
        )
        reader = git or MofaGit(
            args.clones,
            repos,
            fetch=not args.no_fetch,
            superseded=args.superseded,
            claims=args.claims,
            manifest=args.manifest,
        )
        records: list[dict] = []
        lines, moved, failed = release_issues(
            client, reader, args.dry_run or bool(args.json_out), versions=versions, records=records
        )
    except AtlError as error:
        print(f"atl-release-mofa: {error}", file=sys.stderr)
        return 1
    dry = args.dry_run or bool(args.json_out)
    mode = "dry run, nothing written" if dry else f"{len(moved)} moved"
    print(f"atl-release-mofa: {len(lines)} {FROM} issue(s), {mode}")
    for line in lines:
        print(line)
    if args.json_out and not failed:  # a failed read leaves the old file to go stale: n8n then refuses
        write_verified(args.json_out, verified_payload(records, versions, True, playbook_sha()))
    if args.log and not dry:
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
