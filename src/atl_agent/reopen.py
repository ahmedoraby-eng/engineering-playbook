"""The list `atl <adam|talia> jira-reopen <file> --list` works through (BASITA-273).

The file is Markdown: any text, plus one or more tables with exactly these columns, in this order:

    | Ticket | From | To | Assignee | Reason |
    |---|---|---|---|---|
    | DFP-1 | Released | In Development | keep | The second criterion was never built |

Ticket is the full key. From is the status the ticket had when the list was written: a ticket that is somewhere else now
is skipped. Assignee is a name with a Jira seat, `none` to unassign, or `keep`. The whole file is checked before any
call, and one wrong row, or one change the agent may not make, refuses all of it. A `|` inside a cell is a wrong row.
"""

import re
from dataclasses import dataclass

from .client import (
    DFP_LIKE,
    ISSUE_KEY,
    JIRA_ACCOUNTS,
    RELEASE_HOLD_LABEL,
    REOPEN_FROM,
    REOPEN_LANES,
    REOPEN_NEVER,
    REOPEN_QUEUED,
    AtlClient,
    AtlError,
    StatusChanged,
)

COLUMNS = ("ticket", "from", "to", "assignee", "reason")


@dataclass(frozen=True)
class Row:
    key: str
    was: str
    to: str
    assignee: str  # a name, "none", or "" to leave it as it is
    why: str


def _lane(name: str) -> str:
    return next((lane for lane in REOPEN_LANES if lane.lower() == name.lower()), "")


def _row(cells: list[str]) -> Row:
    """One table row as a Row, or an AtlError that says what is wrong with it."""
    if len(cells) != len(COLUMNS):
        raise AtlError(f"{len(cells)} cells, not {len(COLUMNS)}")
    key, was, to, assignee, why = cells
    if not ISSUE_KEY.match(key) or key.split("-")[0] not in DFP_LIKE:
        raise AtlError(f"'{key}' is not a {' or '.join(DFP_LIKE)} issue key")
    if _lane(was) not in REOPEN_FROM:
        raise AtlError(f"{key}: From is '{was}', not {' or '.join(REOPEN_FROM)}")
    if not _lane(to) or REOPEN_LANES.index(_lane(to)) >= REOPEN_LANES.index(_lane(was)):
        raise AtlError(f"{key}: '{to}' is not a status before '{was}'")
    if _lane(to) in REOPEN_NEVER.get(key.split("-")[0], ()):
        raise AtlError(f"{key}: a developed ticket never goes back to {_lane(to)} (Ahmed, 16/12/2026)")
    assignee = assignee.lower()
    if assignee not in ("none", "keep", *JIRA_ACCOUNTS):
        raise AtlError(f"{key}: Assignee is '{assignee}', not none, keep or one of {', '.join(JIRA_ACCOUNTS)}")
    if not why:
        raise AtlError(f"{key}: no reason")
    return Row(key, _lane(was), _lane(to), "" if assignee == "keep" else assignee, why)


def parse_list(text: str) -> list[Row]:
    """The rows of every table in the file. Raises one AtlError naming every wrong line."""
    rows: list[Row] = []
    wrong: list[str] = []
    in_table = False
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line.startswith("|"):
            in_table = False
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if not in_table:
            in_table = True
            if tuple(cell.lower() for cell in cells) != COLUMNS:
                wrong.append(f"line {number}: a table starts with | Ticket | From | To | Assignee | Reason |")
            continue
        if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            continue
        try:
            row = _row(cells)
        except AtlError as error:
            wrong.append(f"line {number}: {error}")
            continue
        if any(row.key == other.key for other in rows):
            wrong.append(f"line {number}: {row.key} is on the list twice")
        rows.append(row)
    if wrong:
        raise AtlError("the list is refused, nothing was read or written:\n  " + "\n  ".join(wrong))
    if not rows:
        raise AtlError("the list has no tickets")
    return rows


def describe(key: str, was: str, to: str, assignee: str, agent_hold: bool, notes: list[str]) -> str:
    """What a move does, in one line: `DFP-1: Released -> Refinement, unassigned, +release-hold`."""
    who = {"": "", "none": ", unassigned"}.get(assignee.lower(), f", assigned to {assignee.capitalize()}")
    queued = to in REOPEN_QUEUED
    hold = " +agent-hold" if agent_hold and queued else ""
    note = " (a status the agent queues start work from)" if queued and not hold else ""
    return f"{key}: {was} -> {to}{who}, +{RELEASE_HOLD_LABEL}{hold}{note}" + "".join(f"; note: {n}" for n in notes)


def reopen_list(client: AtlClient, rows: list[Row], dry_run: bool, agent_hold: bool) -> tuple[list[str], bool]:
    """Reopen every row, or only check it with `dry_run`. Refused whole, before any call, when the agent may not
    make one of the changes. After that one ticket's failure never stops or hides the others.
    Returns the lines to print and whether any ticket failed."""
    client.check_reopener(any(row.assignee for row in rows))
    lines: list[str] = []
    done = skipped = failed = 0
    for row in rows:
        notes: list[str] = []
        try:
            was, to = client.jira_reopen(row.key, row.to, row.why, dry_run, row.assignee, agent_hold, row.was, notes)
            done += 1
            line = describe(row.key, was, to, row.assignee, agent_hold, notes)
            lines.append(f"{'would move' if dry_run else 'moved'}  {line}")
        except StatusChanged as changed:
            skipped += 1
            lines.append(f"SKIPPED  {changed} (target: {row.to})")
        except AtlError as error:
            failed += 1
            lines.append(f"FAILED  {error} (target: {row.to})")
        lines.append(f"    reason: {row.why}")
    verb = "would move" if dry_run else "moved"
    tail = " Dry run: nothing was written." if dry_run else ""
    lines.append(f"{len(rows)} tickets: {done} {verb}, {skipped} skipped, {failed} failed.{tail}")
    return lines, failed > 0
