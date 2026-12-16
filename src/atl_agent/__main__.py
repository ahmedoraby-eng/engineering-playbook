"""Command line:

    atl <agent> jira-get BASITA-1 [--json [--comments all|N] [--history]] [--history] [--out DIR]
    atl <agent> jira-md BASITA-1 [--out DIR]
    atl <agent> jira-jql "project = DFP AND status = 'To Do'"
    atl <agent> jira-comment BASITA-1 "text" [--mention <account id> ...]
    atl <agent> jira-start BASITA-1 ["text"]
    atl <agent> jira-done BASITA-1 --why "what was delivered"
    atl <agent> jira-wontdo BASITA-1 --why "reason" [--ahmed "his words, verbatim"]
    atl <agent> jira-ready BASITA-1 ["text"]
    atl adam jira-return DFP-1 "reason"
    atl <adam|talia> jira-reopen DFP-1 --to "In Development" --why "reason" [--assignee <name|none>] [--agent-hold]
        [--dry-run]
    atl <adam|talia> jira-reopen list.md --list [--agent-hold] [--dry-run]
    atl salma jira-dismiss DFP-1 --reason "Not a Bug" ["text"]
    atl <agent> jira-edit DFP-1 [--add-label L] [--remove-label L] [--set-labels "a,b"] [--assignee <name|none>]
        [--description "text"] [--priority High] [--fix-version V] [--remove-fix-version V] [--set-fix-versions "a,b"]
        [--summary "text"] [--parent DFP-2] [--due-date YYYY-MM-DD|none]
    atl <agent> jira-link DFP-1 DFP-2 [--type "blocks"]
    atl <agent> confluence-get <page id or URL> [--storage]
    atl <agent> confluence-search "words or CQL"
    atl <agent> confluence-create <space key> "text" --title "Title" [--parent <page id>] [--storage] [--label L ...]
    atl <agent> confluence-edit <page id or URL> ["text"] [--title "New title"] [--storage] [--parent <page id>]
        [--label L ...]
    atl <agent> confluence-attach <page id or URL> <file>
    atl <agent> confluence-append <page id> "text"

--via <agent> uses that agent's user and token for the command, and signs "— Maya (Basita AI, via Sherif)". Maya has
no Jira seat, so her Jira commands take --via sherif; her Confluence commands don't, because she has her own user there.

Text `-` reads the text from stdin. The cloud id comes from --cloud-id or ATL_CLOUD_ID, and defaults to Basita's
site. Jira comments end with an attribution line, "— <Agent> (Basita AI)", which the comment relay uses to
recognise agents' own replies. `jira-start` moves a To Do issue to In Progress, labels it `agent-picked` and
comments. `jira-done <KEY> --why "..."` moves the agent's own BASITA or ELB issue from In Progress to Done
(BASITA-178), for work with no open PR: it refuses DFP, an Epic, someone else's issue, `needs-ahmed`, any open PR
that mentions the issue (PR work closes through `Closes` on merge) and PRs it can't read; it comments, then moves,
and changes no label. Maya's issues (assigned to Sherif, labelled agent-maya) take --via sherif. `jira-ready` moves
a Refinement issue to Ready (never an Epic) and comments.
BASITA-203: `jira-wontdo <KEY> --why "reason" [--ahmed "his words"]` cancels a BASITA or ELB issue (a lead's own
issue, or any issue Ahmed cancelled, whose words go in `--ahmed` and into the comment verbatim, with the agent that
ran it; only Sherif may use `--ahmed`, any other agent is refused). It refuses DFP, an
Epic, an issue already Done, any open PR that mentions the issue and PRs it can't read; for the agent's own issue it
also applies jira-done's ownership rules and `needs-ahmed`. It posts a signed comment (reason, Ahmed's words, the
merged PRs), then moves the issue to the status "Won't Do" when its workflow has one. Until then (BASITA and ELB have
none) it moves the issue to Done and adds the label `wont-do`, saying so in the comment. It removes no label and
deletes nothing.
`jira-reopen <KEY> --to "<status>" --why "reason" [--dry-run]` (BASITA-273) moves a DFP or MOFA issue back from
Released or Ready for Release to an earlier status, for Adam and Talia only. It adds the label `release-hold` first, so
no auto-release job releases it again, posts the reason as a signed comment, then moves it. The label stays until
someone removes it with jira-edit. --assignee reassigns it (Adam only). --agent-hold also adds the label `agent-hold`
when the new status is one the agent queues start work from. --dry-run makes every check and writes nothing. With
--list the target is a Markdown file with tables | Ticket | From | To | Assignee | Reason | (see reopen.py): the whole
file is checked first, and a ticket no longer in its From status is skipped. Ready for Development and In Development
need an unreleased Fix Version, and a MOFA issue never goes back to Refinement.
`jira-create <PROJECT> <Story|Task|Bug|Sub-task|Epic> "summary" "description"` creates an issue, signed in its
description and unassigned unless --assignee says otherwise.
`jira-edit <KEY>` changes the fields named by its options in one request, as the agent's own user (BASITA-169):
labels and Fix Versions are added, removed or set as a whole list (comma-separated; "" empties it); the labels only
Ahmed sets (reviewed-by-ahmed, human-reviewed, needs-ahmed, jira-status-waived, any case) are refused in every form,
and a whole list must keep them exactly as they are, case included. Issues are in BASITA, DFP or ELB. `--assignee`
takes a name with a Jira seat or `none`, for the agents that assign; `--description` replaces the description and
signs it (`-` reads stdin); `--due-date` takes YYYY-MM-DD or `none`. `jira-link <KEY> <KEY> --type T` links two
issues so that the first one "<T>" the second: T is a link type's name or phrase (relates to, blocks, is blocked by,
duplicates, clones; default relates to). It reads the link back and prints what this call recorded, compared with the
links there before.
`jira-scope <KEY> [--json]` (BASITA-245, G1) prints the issue's scope: its numbered ACs (in scope) and its open linked
issues (out of scope, each with its own ticket), parent and open sub-tasks, from Jira's fields only; it reads only.
`jira-flow <KEY> fail|reject ["why"] --findings F` and `jira-changes <KEY> ["why"] --findings F` (G2) send work back
only from a findings file: each finding cites one of the issue's ACs or an open linked issue, else nothing is written;
out-of-scope findings are posted on their own tickets, and only in-scope ones move the issue and reach its developer.
`jira-flow <KEY> <action> "why"` makes one step of DFP's flow (submit, pass, fail, accept, reject, and approve once
it is switched on): the table in client.py gives who may, the next status and the next assignee. With FLOW_REVIEW_GUARD
on in basita-ops jira-agents.conf, submit waits for Architecture review green on the head of every open PR that
mentions the issue; approve (Yousef's, FLOW_APPROVE) always does (BASITA-151). Both switches are off by default.
BASITA-205 (ADR-B001): `jira-md <KEY>` writes the issue as Markdown to <DIR>/work/jira/<KEY>.md and prints only that
path, followed by " (unchanged)" when the file already had the issue's latest `updated` (then it makes one small read
and writes nothing). DIR is --out, else BASITA_OPS_DIR, else ~/Code/basita-ops; a folder inside the app repository
(origin elbayoumy-farm-nutrition-platform) is refused. The file holds the fields, the description, links, sub-tasks
and the comments the rules pin; Jira stays the master. BASITA-219 (Yousef's design, work/yousef/BASITA-219-snapshot-
design.md): there are two files. `<KEY>.md` is the core: the fields (with Created, Due date, Resolution and Components
when set), the description, links with the other issue's status at the fetch, sub-tasks, attachments by name, a
Current state block (last status change, and where each author's latest comment is), then the comments a
deterministic rule pins, verbatim, and one index line (id, date, author, first 80 characters, archive line range) for
every other comment. A strong pin (Ahmed's own comment, a quote of him, an @Ahmed ask, an AC change, a
Decision:/Handoff:/State:/Blocked:/AC change: tag, a comment cited or replacing one, Yousef's verdict) is shown whole;
a weak pin (a keyword, a mention of Ahmed, Adam's, an edited one) shows its first 600 characters and the archive lines
of the rest; the last three are shown whole. Ahmed's words and AC changes are never moved for size below the 8k-token
cap; the rest of the core stays within 80% of the old "last 10" file of the same issue (weak pins leave first, shown
in the index with 240 characters and "pinned, over cap"). An AC line a later comment changes says "[see comment #id]".
`<KEY>.full.md` is the archive: every comment verbatim, then the changelog, one line per change (when, who, field,
from, to). Nothing is summarised and no model is called. `jira-get <KEY> --history` prints the changelog read live;
`jira-get <KEY> --json` takes `--comments N` (the latest N, with `comments_total`) and `--history` (adds `history`).
The first time, it posts one comment on the issue with the file's
link, and never a second one. `jira-get <KEY>` refreshes that file the same way and prints it, so every agent read
goes through the snapshot; `jira-get <KEY> --json` prints the JSON below instead, reads only, and writes nothing.
The other read commands print JSON and change nothing: `jira-get --json` gives an issue with its comments, sub-tasks
and linked issues; `jira-jql` runs a JQL query; `confluence-get` gives a page with its body, comments, attachments and
children (with --storage, also the body in storage format, so a table can be edited and written back exactly with
`confluence-edit --storage`, BASITA-191); `confluence-search` finds pages by words or CQL. Each result names the agent
whose token answered (`read_by`). `confluence-create` and `confluence-edit` take plain text, or Confluence storage
format with --storage. `confluence-edit` replaces the body; Confluence keeps every earlier version. Nothing here
deletes.
BASITA-188: `confluence-attach <page> <file>` uploads a file (up to 25 MB) under its base name, or adds a new version
when the page already has an attachment of that name, and prints the name to use in `<ri:attachment ri:filename>`
and a ready `<ac:image>` line. `--label L` (repeatable) on `confluence-create` and `confluence-edit` adds labels
(lowercase, no spaces) and never removes any; `confluence-edit` with only labels makes no new page version.
`confluence-edit --parent <page id>` moves the page under another page of the same space, keeping its id (another
space, the page itself or its own descendants are refused before any write); with no text it keeps the body.
`jira-link` maps Relates, Blocks, Duplicate and Cloners (and their phrases) without reading the link-type list.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .client import (
    CLOSE_REASONS,
    ISSUE_KEY,
    SEND_BACK_AGENTS,
    WONT_DO_LABEL,
    AtlClient,
    AtlError,
    LinkCommentError,
    account_for,
    default_cloud_id,
    github_prs,
    keychain_token,
)
from .reopen import describe, parse_list, reopen_list
from .scope import ScopeError, load_findings
from .scope import brief_lines as scope_brief_lines

READS = {
    "jira-get": lambda c: c.jira_get,
    "jira-jql": lambda c: c.jira_jql,
    "confluence-get": lambda c: c.confluence_get,
    "confluence-search": lambda c: c.confluence_search,
}


def main(argv: list[str] | None = None, token_source=keychain_token, transport=None, pr_source=github_prs) -> int:
    parser = argparse.ArgumentParser(prog="atl", description="Read and write Jira and Confluence as a named agent.")
    parser.add_argument("agent", help="agent name, e.g. salma")
    parser.add_argument(
        "command",
        choices=[
            "jira-get",
            "jira-md",
            "jira-jql",
            "jira-comment",
            "jira-start",
            "jira-done",
            "jira-wontdo",
            "jira-ready",
            "jira-flow",
            "jira-scope",
            "jira-changes",
            "jira-create",
            "jira-return",
            "jira-dismiss",
            "jira-reopen",
            "jira-edit",
            "jira-link",
            "confluence-get",
            "confluence-search",
            "confluence-create",
            "confluence-edit",
            "confluence-attach",
            "confluence-append",
        ],
    )
    parser.add_argument("target", help="issue key, JQL query, page id or URL, space key or search words, by command")
    parser.add_argument("text", nargs="?", default="", help="text to write, or - to read it from stdin")
    parser.add_argument(
        "why", nargs="?", default="", help="jira-flow: why, posted as the comment; jira-create: summary"
    )
    parser.add_argument("description", nargs="?", default="", help="jira-create: the description, or - for stdin")
    parser.add_argument("--mention", action="append", default=[], help="account id to @mention (repeatable)")
    parser.add_argument("--reason", choices=CLOSE_REASONS, help="jira-dismiss: why the issue is closed")
    parser.add_argument("--title", default="", help="confluence-create, confluence-edit: the page title")
    parser.add_argument(
        "--parent",
        default="",
        help="confluence-create: the parent page's id or URL; confluence-edit: move the page under this page "
        "(same space); jira-create: the parent issue",
    )
    parser.add_argument(
        "--label",
        action="append",
        default=[],
        help="jira-create, confluence-create, confluence-edit: a label to add (repeatable; Confluence never removes)",
    )
    parser.add_argument("--assignee", default="", help="jira-create, jira-ready, jira-reopen: who gets the issue")
    parser.add_argument("--link", default="", help="jira-create: an issue this one relates to")
    parser.add_argument("--storage", action="store_true", help="the text is Confluence storage format")
    parser.add_argument("--add-label", action="append", default=[], help="jira-edit: add a label (repeatable)")
    parser.add_argument("--remove-label", action="append", default=[], help="jira-edit: remove a label (repeatable)")
    parser.add_argument(
        "--set-labels", default=None, help='jira-edit: the whole label list, comma-separated ("" empties)'
    )
    parser.add_argument("--description", dest="new_description", default="", help="jira-edit: the new description")
    parser.add_argument("--priority", default="", help="jira-edit: Highest, High, Medium, Low or Lowest")
    parser.add_argument("--fix-version", action="append", default=[], help="jira-edit: add a Fix Version (repeatable)")
    parser.add_argument("--remove-fix-version", action="append", default=[], help="jira-edit: remove a Fix Version")
    parser.add_argument(
        "--set-fix-versions", default=None, help="jira-edit: the whole Fix Version list, comma-separated"
    )
    parser.add_argument("--summary", default="", help="jira-edit: the new summary")
    parser.add_argument("--due-date", default="", help="jira-edit: YYYY-MM-DD, or none")
    parser.add_argument("--type", dest="link_type", default="", help="jira-link: the link type or phrase (relates to)")
    parser.add_argument(
        "--why",
        dest="done_why",
        default="",
        help="jira-done: what was delivered; jira-wontdo: why it is cancelled; jira-reopen: why it goes back "
        "(or - for stdin)",
    )
    parser.add_argument("--to", default="", help="jira-reopen: the earlier status the issue goes back to")
    parser.add_argument("--dry-run", action="store_true", help="jira-reopen: check everything, write nothing")
    parser.add_argument("--list", dest="from_list", action="store_true", help="jira-reopen: the target is a list file")
    parser.add_argument(
        "--agent-hold",
        action="store_true",
        help="jira-reopen: also label agent-hold where the new status is one the agent queues start work from",
    )
    parser.add_argument("--ahmed", default="", help="jira-wontdo: Ahmed's words when he cancelled the issue, verbatim")
    parser.add_argument(
        "--out",
        default="",
        help="jira-md, jira-get: the folder that holds work/jira/ (default BASITA_OPS_DIR, else ~/Code/basita-ops)",
    )
    parser.add_argument("--json", action="store_true", help="jira-get, jira-scope: print it as JSON, and write nothing")
    parser.add_argument(
        "--review-out",
        default="",
        help="jira-changes: also write the PR review text (with its BASITA-245 marker) to this file, for "
        "agent-gh yousef pr review <N> --request-changes --body-file <file>",
    )
    parser.add_argument(
        "--findings",
        default="",
        help="jira-flow fail|reject, jira-changes: the findings file (BASITA-245), - for stdin; each finding cites "
        'one of the issue\'s ACs or an open linked issue: [{"ac": "AC3", "file": "…", "what": "…"}, '
        '{"out_of_scope": "DFP-273", "what": "…"}]',
    )
    parser.add_argument(
        "--comments", default="all", help="jira-get --json: all (default) or N, the latest N comments (BASITA-219)"
    )
    parser.add_argument(
        "--history",
        action="store_true",
        help="jira-get: the changelog, one line per change; with --json, added to the JSON as `history`",
    )
    parser.add_argument("--via", default="", help="the agent whose Atlassian user to work through, e.g. sherif")
    parser.add_argument("--cloud-id", default=default_cloud_id())
    parser.add_argument("--domain", default=os.environ.get("BASITA_AGENT_DOMAIN", "basitasolutions.com"))
    args = parser.parse_args(argv)
    edit_options = (
        args.add_label,
        args.remove_label,
        args.set_labels is not None,
        args.new_description,
        args.priority,
        args.fix_version,
        args.remove_fix_version,
        args.set_fix_versions is not None,
        args.summary,
        args.due_date,
    )
    if args.command != "jira-edit" and any(edit_options):
        print(f"atl: those options are for jira-edit, not {args.command}", file=sys.stderr)
        return 2
    if args.command != "jira-link" and args.link_type:
        print(f"atl: --type is for jira-link, not {args.command}", file=sys.stderr)
        return 2
    if args.label and args.command not in ("jira-create", "jira-edit", "confluence-create", "confluence-edit"):
        print(
            f"atl: --label is for jira-create, confluence-create and confluence-edit, not {args.command}",
            file=sys.stderr,
        )
        return 2
    if args.command not in ("jira-done", "jira-wontdo", "jira-reopen") and args.done_why:
        print(f"atl: --why is for jira-done, jira-wontdo and jira-reopen, not {args.command}", file=sys.stderr)
        return 2
    if args.command != "jira-reopen" and (args.to or args.dry_run or args.from_list or args.agent_hold):
        # --dry-run above all: another command would ignore it and write.
        print(f"atl: --to, --list, --agent-hold and --dry-run are for jira-reopen, not {args.command}", file=sys.stderr)
        return 2
    if args.command != "jira-wontdo" and args.ahmed:
        print(f"atl: --ahmed is for jira-wontdo, not {args.command}", file=sys.stderr)
        return 2
    if args.command == "jira-wontdo" and args.ahmed and not args.ahmed.strip():
        print("atl: --ahmed needs his words, not an empty text", file=sys.stderr)
        return 2
    if args.json and args.command not in ("jira-get", "jira-scope"):
        print(f"atl: --json is for jira-get and jira-scope, not {args.command}", file=sys.stderr)
        return 2
    # BASITA-245 (G2): a send-back goes only through a findings file, checked against the issue's scope.
    send_back = args.command == "jira-changes" or (args.command == "jira-flow" and args.text in SEND_BACK_AGENTS)
    if args.findings and not send_back:
        print("atl: --findings is for jira-flow fail|reject and jira-changes", file=sys.stderr)
        return 2
    if send_back and not args.findings:
        what = "jira-changes" if args.command == "jira-changes" else f"jira-flow {args.text}"
        print(
            f"atl: {what} takes --findings <file> (BASITA-245): each finding cites one of {args.target}'s acceptance "
            "criteria (AC1…) or an open linked issue; see atl --help",
            file=sys.stderr,
        )
        return 2
    if args.review_out and args.command != "jira-changes":
        print("atl: --review-out is for jira-changes", file=sys.stderr)
        return 2
    if send_back:
        return _send_back(args, token_source, transport, pr_source)
    if args.command == "jira-scope":
        return _scope(args, token_source, transport)
    if args.out and (args.command not in ("jira-md", "jira-get") or args.json or args.history):
        print("atl: --out is for jira-md and jira-get (without --json or --history)", file=sys.stderr)
        return 2
    if (args.history or args.comments != "all") and args.command != "jira-get":
        print(f"atl: --history and --comments are for jira-get, not {args.command}", file=sys.stderr)
        return 2
    if args.comments != "all" and not args.json:
        print("atl: --comments is for jira-get --json (the Markdown snapshot has every comment)", file=sys.stderr)
        return 2
    if args.command == "jira-get" and args.history and not args.json:
        return _history(args, token_source, transport)
    if args.command == "jira-md" or (args.command == "jira-get" and not args.json):
        return _snapshot(args, token_source, transport)
    if args.command in ("jira-edit", "jira-link"):
        return _edit_or_link(args, token_source, transport)
    if args.command in ("jira-done", "jira-wontdo"):
        return _done(args, token_source, transport, pr_source)
    if args.command == "jira-reopen":
        return _reopen(args, token_source, transport)

    if args.command in READS:
        if args.storage and args.command != "confluence-get":
            print(f"atl: --storage is for confluence-get, create and edit, not {args.command}", file=sys.stderr)
            return 2
        try:
            agent = args.agent.lower()
            kwargs = {"transport": transport} if transport else {}
            product = args.command.split("-")[0]
            client = AtlClient(
                agent,
                args.cloud_id,
                token_source(account_for(agent, args.via), product),
                args.domain,
                via=args.via,
                **kwargs,
            )
            if args.command == "confluence-get" and args.storage:  # BASITA-191: the body as storage, to edit it exactly
                result = client.confluence_get(args.target, storage=True)
            elif args.command == "jira-get":  # BASITA-219: --comments N, --history
                result = client.jira_get(args.target, comments=args.comments, history=args.history)
            else:
                result = READS[args.command](client)(args.target)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        except AtlError as error:
            print(f"atl: {error}", file=sys.stderr)
            return 1
        return 0

    if args.command == "jira-create":
        description = sys.stdin.read() if args.description == "-" else args.description
        if not (args.text and args.why.strip() and description.strip()):
            print('atl: jira-create needs <PROJECT> <type> "summary" "description"', file=sys.stderr)
            return 2
        try:
            agent = args.agent.lower()
            kwargs = {"transport": transport} if transport else {}
            client = AtlClient(
                agent,
                args.cloud_id,
                token_source(account_for(agent, args.via), "jira"),
                args.domain,
                via=args.via,
                **kwargs,
            )
            signed = f"{description.rstrip()}\n\n— {client.signature}"
            if args.link and not ISSUE_KEY.match(args.link):
                raise AtlError(f"'{args.link}' is not an issue key")
            key = client.jira_create(
                args.target, args.text, args.why, signed, args.parent, tuple(args.label), args.assignee, args.link
            )
            assignee = client.create_assignee(args.target, args.text, args.assignee)
            to = f"assigned to {assignee.capitalize()}" if assignee else "unassigned"
            print(f"{key} created, {to}, by {client.reader}")
            if args.link:
                try:
                    client.jira_link(key, args.link)
                except AtlError as error:
                    raise AtlError(f"{key} was created, but not linked to {args.link}: {error}") from error
                print(f"{key} relates to {args.link}")
        except AtlError as error:
            print(f"atl: {error}", file=sys.stderr)
            return 1
        return 0
    if args.description or (args.why and args.command != "jira-flow"):
        print(f"atl: {args.command} takes one text", file=sys.stderr)
        return 2
    flow_action = args.text if args.command == "jira-flow" else ""
    text = args.why if args.command == "jira-flow" else args.text
    if args.command == "confluence-attach":
        return _attach(args, token_source, transport)
    text = sys.stdin.read() if text == "-" else text
    if args.command in ("confluence-create", "confluence-edit"):
        if args.command == "confluence-create" and not (args.title.strip() and text.strip()):
            print("atl: confluence-create needs --title and the text", file=sys.stderr)
            return 2
        try:
            agent = args.agent.lower()
            kwargs = {"transport": transport} if transport else {}
            client = AtlClient(
                agent,
                args.cloud_id,
                token_source(account_for(agent, args.via), "confluence"),
                args.domain,
                via=args.via,
                **kwargs,
            )
            if args.command == "confluence-create":
                result = client.confluence_create(
                    args.target, args.title.strip(), text, args.parent, args.storage, tuple(args.label)
                )
            else:
                result = client.confluence_edit(
                    args.target, text, args.title, args.storage, parent=args.parent, labels=tuple(args.label)
                )
            links = result.get("_links") or {}
            url = (links.get("base") or "") + (links.get("webui") or "")
            version = (result.get("version") or {}).get("number")
            if version or not result.get("labels_added"):  # labels alone make no new version
                print(f"page {result.get('id')} version {version} by {client.display} {url}".rstrip())
            if result.get("labels_added"):
                print(f"page {result.get('id')} labels added: {', '.join(result['labels_added'])}")
        except AtlError as error:
            print(f"atl: {error}", file=sys.stderr)
            return 1
        return 0
    if args.command == "jira-start" and not text.strip():
        text = "Picked up; working on it now."
    if args.command == "jira-ready" and not text.strip():
        text = "Refined; moving to Ready."
    if args.command == "jira-dismiss":
        if not args.reason:
            print("atl: jira-dismiss needs --reason", file=sys.stderr)
            return 2
        text = f"Closed: {args.reason}." + (f" {text.strip()}" if text.strip() else "")
    if not text.strip():
        print("atl: empty text (jira-return and jira-flow need the reason)", file=sys.stderr)
        return 2
    try:
        agent = args.agent.lower()
        kwargs = {"transport": transport} if transport else {}
        product = args.command.split("-")[0]
        client = AtlClient(
            agent,
            args.cloud_id,
            token_source(account_for(agent, args.via), product),
            args.domain,
            via=args.via,
            **kwargs,
        )
        signed = f"{text.rstrip()}\n\n— {client.signature}"
        if args.command == "jira-start":
            status = client.jira_start(args.target)
            client.jira_comment(args.target, signed)
            print(f"{args.target} -> {status}, labelled agent-picked, by {client.display}")
        elif args.command == "jira-ready":
            status = client.jira_ready(args.target, args.assignee)
            client.jira_comment(args.target, signed)
            to = f", assigned to {args.assignee.capitalize()}" if args.assignee else ""
            print(f"{args.target} -> {status}{to}, by {client.display}")
        elif args.command == "jira-flow":
            status = client.jira_flow(args.target, flow_action)
            client.jira_comment(args.target, f"{flow_action}: moved to {status}. {signed}")
            print(f"{args.target} -> {status}, {flow_action}, by {client.display}")
        elif args.command == "jira-return":
            status = client.jira_return(args.target)
            client.jira_comment(args.target, signed)
            print(f"{args.target} -> {status}, assigned to Salma, by {client.display}")
        elif args.command == "jira-dismiss":
            status = client.jira_dismiss(args.target, args.reason)
            client.jira_comment(args.target, signed)
            print(f"{args.target} -> {status} ({args.reason}), by {client.display}")
        elif args.command == "jira-comment":
            result = client.jira_comment(args.target, signed, tuple(args.mention))
            print(f"comment {result.get('id')} on {args.target} by {result.get('author', {}).get('displayName')}")
        else:
            result = client.confluence_append(args.target, text)
            print(f"page {args.target} now version {result.get('version', {}).get('number')} by {client.display}")
    except AtlError as error:
        print(f"atl: {error}", file=sys.stderr)
        return 1
    return 0


def _client(args, token_source, transport, product: str = "jira") -> AtlClient:
    agent = args.agent.lower()
    kwargs = {"transport": transport} if transport else {}
    return AtlClient(
        agent, args.cloud_id, token_source(account_for(agent, args.via), product), args.domain, via=args.via, **kwargs
    )


def _scope(args, token_source, transport) -> int:
    """G1 (BASITA-245): the issue's scope, as the brief block (or JSON). Reads only."""
    try:
        if args.text or args.why:
            raise AtlError("jira-scope takes only the issue key")
        client = _client(args, token_source, transport)
        result = client.issue_scope(args.target)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print("\n".join(scope_brief_lines(result, args.agent.lower())))
    except AtlError as error:
        print(f"atl: {error}", file=sys.stderr)
        return 1
    return 0


def _send_back(args, token_source, transport, pr_source) -> int:
    """G2 (BASITA-245): jira-flow fail|reject and jira-changes, from a findings file."""
    action = args.text if args.command == "jira-flow" else "changes"
    why = args.why if args.command == "jira-flow" else args.text
    if args.command == "jira-changes" and args.why:
        print("atl: jira-changes takes the issue key and, at most, one text", file=sys.stderr)
        return 2
    try:
        source = "stdin" if args.findings == "-" else args.findings
        text = sys.stdin.read() if args.findings == "-" else None
        try:
            findings = load_findings(source, text)
        except ScopeError as error:
            raise AtlError(str(error)) from error
        why = sys.stdin.read() if why == "-" and text is None else why
        client = _client(args, token_source, transport)
        result = client.send_back(args.target, action, findings, why, prs=pr_source)
        outside = ", ".join(dict.fromkeys(f["out_of_scope"] for f in result["out_of_scope"])) or "none"
        moved = f"-> {result['status']}" if result["status"] else "not moved"
        print(
            f"{args.target} {moved}, {action}: {len(result['in_scope'])} finding(s) in scope, "
            f"{len(result['out_of_scope'])} out of scope (posted on {outside}), by {client.display}"
        )
        if result["review_text"]:
            if args.review_out:
                Path(args.review_out).write_text(result["review_text"] + "\n", encoding="utf-8")
                print(f"PR review text written to {args.review_out}")
            print("--- PR review text (post it when GitHub writes resume, unchanged: agent-gh checks its marker) ---")
            print(result["review_text"])
    except AtlError as error:
        print(f"atl: {error}", file=sys.stderr)
        return 1
    return 0


def _split(value: str | None) -> tuple | None:
    """A comma-separated list from an option: None when the option is absent, () for an empty string."""
    if value is None:
        return None
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _snapshot(args, token_source, transport) -> int:
    """jira-md prints the snapshot's path; jira-get prints the snapshot itself (BASITA-205)."""
    others = (args.mention, args.reason, args.title, args.parent, args.label, args.assignee, args.link, args.storage)
    if args.text or args.why or args.description or any(others):
        print(f"atl: {args.command} takes the issue key, and --out DIR only", file=sys.stderr)
        return 2
    mofa = args.target.split("-")[0] == "MOFA"
    if mofa:  # MOFA text never goes to basita-ops: only an explicit --out, never the default or BASITA_OPS_DIR
        out = args.out or ""
        if not out and args.command == "jira-md":
            print("atl: jira-md for a MOFA issue needs --out DIR (never basita-ops)", file=sys.stderr)
            return 2
    else:
        default = os.path.join(os.path.expanduser("~"), "Code", "basita-ops")
        out = args.out or os.environ.get("BASITA_OPS_DIR") or default
    try:
        agent = args.agent.lower()
        kwargs = {"transport": transport} if transport else {}
        client = AtlClient(
            agent,
            args.cloud_id,
            token_source(account_for(agent, args.via), "jira"),
            args.domain,
            via=args.via,
            **kwargs,
        )
        if args.command == "jira-md":
            result = client.jira_md(args.target, out)
            print(result["path"] + ("" if result["changed"] else " (unchanged)"))
            return 0
        # jira-get: reading never fails for want of the folder or of the link comment.
        if not out or not os.path.isdir(os.path.expanduser(out)):
            sys.stdout.write(client.jira_md_text(args.target))
            print("jira-get: no basita-ops folder here; printed the ticket without saving a snapshot", file=sys.stderr)
            return 0
        try:
            path = client.jira_md(args.target, out)["path"]
        except LinkCommentError as error:
            print(f"jira-get: {error}", file=sys.stderr)
            path = error.path
        with open(path, encoding="utf-8") as snapshot:
            sys.stdout.write(snapshot.read())
    except (AtlError, OSError) as error:
        print(f"atl: {error}", file=sys.stderr)
        return 1
    return 0


def _history(args, token_source, transport) -> int:
    """jira-get <KEY> --history: the changelog read now, one line per change (BASITA-219). Writes nothing."""
    try:
        agent = args.agent.lower()
        kwargs = {"transport": transport} if transport else {}
        client = AtlClient(
            agent,
            args.cloud_id,
            token_source(account_for(agent, args.via), "jira"),
            args.domain,
            via=args.via,
            **kwargs,
        )
        print("\n".join(client.jira_history(args.target)))
    except AtlError as error:
        print(f"atl: {error}", file=sys.stderr)
        return 1
    return 0


def _attach(args, token_source, transport) -> int:
    others = (args.mention, args.title, args.parent, args.label, args.assignee, args.link, args.storage)
    if not args.text or args.why or args.description or any(others):
        print("atl: confluence-attach takes a page and a file: confluence-attach <page> <file>", file=sys.stderr)
        return 2
    try:
        agent = args.agent.lower()
        kwargs = {"transport": transport} if transport else {}
        client = AtlClient(
            agent,
            args.cloud_id,
            token_source(account_for(agent, args.via), "confluence"),
            args.domain,
            via=args.via,
            **kwargs,
        )
        result = client.confluence_attach(args.target, args.text)
        shown = f"{result['name']} (id {result['id']}, version {result['version']})"
        print(f"attachment {shown} on page {args.target}, by {client.display}")
        print(f"use: {result['ref']}")
    except AtlError as error:
        print(f"atl: {error}", file=sys.stderr)
        return 1
    return 0


def _done(args, token_source, transport, pr_source) -> int:
    """jira-done and jira-wontdo: both take the issue key and --why, and close the issue with the PR checks."""
    others = (args.mention, args.reason, args.title, args.parent, args.label, args.assignee, args.link, args.storage)
    wontdo = args.command == "jira-wontdo"
    if args.text or args.why or args.description or any(others):
        meaning = "why it is cancelled" if wontdo else "what was delivered"
        extra = ' [--ahmed "his words"]' if wontdo else ""
        print(f'atl: {args.command} takes the issue key and --why "{meaning}"{extra} only', file=sys.stderr)
        return 2
    why = sys.stdin.read() if args.done_why == "-" else args.done_why
    if not why.strip():
        meaning = "why it is cancelled" if wontdo else "what was delivered"
        print(f'atl: {args.command} needs --why "{meaning}"', file=sys.stderr)
        return 2
    try:
        agent = args.agent.lower()
        kwargs = {"transport": transport} if transport else {}
        client = AtlClient(
            agent,
            args.cloud_id,
            token_source(account_for(agent, args.via), "jira"),
            args.domain,
            via=args.via,
            **kwargs,
        )
        if wontdo:
            status, labelled, merged = client.jira_wontdo(args.target, why, args.ahmed, pr_source)
            prs = f", {len(merged)} merged PR(s)" if merged else ", no PR"
            how = f" (no Won't Do status here: labelled {WONT_DO_LABEL})" if labelled else ""
            by_ahmed = ", on Ahmed's word" if args.ahmed.strip() else ""
            print(f"{args.target} -> {status}{how}{prs}{by_ahmed}, by {client.display}")
            return 0
        status, merged = client.jira_done(args.target, why, pr_source)
        prs = f", {len(merged)} merged PR(s)" if merged else ", no PR"
        print(f"{args.target} -> {status}{prs}, by {client.display}")
    except AtlError as error:
        print(f"atl: {error}", file=sys.stderr)
        return 1
    return 0


def _reopen(args, token_source, transport) -> int:
    """jira-reopen (BASITA-273): back from Released or Ready for Release to an earlier status."""
    others = (args.mention, args.reason, args.title, args.parent, args.label, args.link, args.storage)
    if args.text or args.why or args.description or any(others):
        print("atl: jira-reopen takes the issue key or --list file and its own options only", file=sys.stderr)
        return 2
    if args.from_list:
        if args.to or args.done_why or args.assignee:
            print("atl: with --list, the file gives each ticket's status, reason and assignee", file=sys.stderr)
            return 2
        try:
            rows = parse_list(Path(args.target).read_text(encoding="utf-8"))
            lines, failed = reopen_list(_client(args, token_source, transport), rows, args.dry_run, args.agent_hold)
        except (AtlError, OSError, UnicodeDecodeError) as error:
            print(f"atl: {error}", file=sys.stderr)
            return 1
        print("\n".join(lines))
        return 1 if failed else 0
    why = sys.stdin.read() if args.done_why == "-" else args.done_why
    if not args.to.strip() or not why.strip():
        print('atl: jira-reopen needs --to "status" and --why "reason"', file=sys.stderr)
        return 2
    try:
        client = _client(args, token_source, transport)
        notes: list[str] = []
        was, now = client.jira_reopen(
            args.target, args.to, why, args.dry_run, args.assignee, args.agent_hold, notes=notes
        )
        line = describe(args.target, was, now, args.assignee, args.agent_hold, notes)
        print(f"would move  {line}. Dry run: nothing was written." if args.dry_run else f"moved  {line}")
    except AtlError as error:
        print(f"atl: {error}", file=sys.stderr)
        return 1
    return 0


def _edit_or_link(args, token_source, transport) -> int:
    if args.command == "jira-edit":
        if args.text or args.why or args.description:
            print("atl: jira-edit takes the issue key and options only", file=sys.stderr)
            return 2
        if args.label or args.link:
            print("atl: jira-edit takes --add-label, --remove-label or --set-labels, and no --link", file=sys.stderr)
            return 2
    elif not args.text or args.why or args.description:
        print('atl: jira-link needs two issue keys: jira-link <KEY> <KEY> [--type "blocks"]', file=sys.stderr)
        return 2
    try:
        agent = args.agent.lower()
        kwargs = {"transport": transport} if transport else {}
        client = AtlClient(
            agent,
            args.cloud_id,
            token_source(account_for(agent, args.via), "jira"),
            args.domain,
            via=args.via,
            **kwargs,
        )
        if args.command == "jira-link":
            relation = client.jira_link_typed(args.target, args.text, args.link_type or "relates to")
            print(f"{args.target} {relation} {args.text}, by {client.display}")
            return 0
        description = sys.stdin.read() if args.new_description == "-" else args.new_description
        if args.new_description and not description.strip():
            raise AtlError("the description is empty")
        signed = f"{description.rstrip()}\n\n— {client.signature}" if description.strip() else ""
        changes = client.jira_edit(
            args.target,
            add_labels=tuple(args.add_label),
            remove_labels=tuple(args.remove_label),
            set_labels=_split(args.set_labels),
            assignee=args.assignee,
            description=signed,
            priority=args.priority,
            add_fix_versions=tuple(args.fix_version),
            remove_fix_versions=tuple(args.remove_fix_version),
            set_fix_versions=_split(args.set_fix_versions),
            summary=args.summary,
            parent=args.parent,
            duedate=args.due_date,
        )
        print(f"{args.target} edited by {client.display}: {'; '.join(changes)}")
    except AtlError as error:
        print(f"atl: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
