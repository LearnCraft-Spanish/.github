"""Definition of done, step 1: gather everything the reviewer needs into files.

Private ticket text only ever goes into files under OUT. It is never put in an
action input, an environment variable, a log line or a comment.

Environment: GH_TOKEN (the workflow token), TICKET_TOKEN (cross-repo read-only
Issues token), REPO, PR_NUMBER, OUT, IS_RELEASE, RELEASE_FROM, RELEASE_TO,
RELEASE_SINCE (optional ISO 8601 time: PRs merged before it are not checked),
CI_CHECKS (optional comma-separated names of required CI checks).
"""

import os
import re
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
import lib  # noqa: E402

HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
CRITERIA_HEADING_RE = re.compile(r"^(acceptance criteria|done when|definition of done)\b", re.IGNORECASE)
CHECKBOX_RE = re.compile(r"^[ \t]*[-*+][ \t]+\[([ xX])\][ \t]+(.*)$")
BULLET_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+(.*)$")
MAX_BODY = 20_000
MAX_COMMENTS = 60
MAX_COMMENT = 4_000
MAX_RELEASE_COMMITS = 150
MAX_RELEASE_TICKETS = 30


def criteria_sections(body):
    """Return the line blocks under Acceptance criteria / Done when headings."""
    lines = (body or "").replace("\r", "").split("\n")
    blocks, i, fenced = [], 0, False
    while i < len(lines):
        if lines[i].lstrip().startswith("```"):
            fenced = not fenced
        match = None if fenced else HEADING_RE.match(lines[i])
        if match and CRITERIA_HEADING_RE.match(match.group(2).strip()):
            level, j, inner = len(match.group(1)), i + 1, False
            while j < len(lines):
                if lines[j].lstrip().startswith("```"):
                    inner = not inner
                other = None if inner else HEADING_RE.match(lines[j])
                if other and len(other.group(1)) <= level:
                    break
                j += 1
            blocks.append(lines[i + 1 : j])
            i = j
        else:
            i += 1
    return blocks


def extract_criteria(body):
    """Numbered checklist items (1-based, across all matching sections)."""
    items = []
    for block in criteria_sections(body):
        boxes = [CHECKBOX_RE.match(line) for line in block]
        use_boxes = any(boxes)
        for line, box in zip(block, boxes):
            if use_boxes and box:
                items.append({"checked": box.group(1).lower() == "x", "text": box.group(2).strip()})
            elif not use_boxes and BULLET_RE.match(line):
                items.append({"checked": False, "text": BULLET_RE.match(line).group(1).strip()})
            elif items and line.startswith((" ", "\t")) and line.strip():
                items[-1]["text"] += " " + line.strip()
    for number, item in enumerate(items, start=1):
        item["number"] = number
    return items


def has_decisions(body, comments):
    pattern = re.compile(r"^#{1,6}[ \t]+.*\bdecisions?\b", re.IGNORECASE | re.MULTILINE)
    return bool(pattern.search(body or "") or any(pattern.search(c) for c in comments))


def fetch_ticket(repo, number, token, repo_private_cache):
    issue = lib.gh(f"repos/{repo}/issues/{number}", token=token)
    if "pull_request" in issue:
        raise lib.GhError(0, "is a pull request, not a ticket")
    comments = lib.gh(f"repos/{repo}/issues/{number}/comments?per_page=100", token=token, paginate=True) or []
    if len(comments) > MAX_COMMENTS:
        lib.annotate("warning", f"Ticket {lib.ref_name(repo, number)} has {len(comments)} comments; only the first {MAX_COMMENTS} are read.")
    if repo not in repo_private_cache:
        repo_private_cache[repo] = bool(lib.gh(f"repos/{repo}", token=token).get("private", True))
    return issue, comments[:MAX_COMMENTS]


def write_ticket(out, ref, issue, comments, private):
    repo, number = ref
    body = (issue.get("body") or "")[:MAX_BODY]
    parts = [
        f"# Ticket {lib.ref_name(repo, number)}",
        f"Title: {issue.get('title', '')}",
        f"State: {issue.get('state', '')}",
        f"Labels: {', '.join(label['name'] for label in issue.get('labels', []) if isinstance(label, dict))}",
        "",
        "## Ticket body",
        body,
        "",
        "## Ticket comments (oldest first)",
    ]
    texts = []
    for comment in comments:
        text = (comment.get("body") or "")[:MAX_COMMENT]
        texts.append(text)
        parts.append(f"### Comment by {(comment.get('user') or {}).get('login', 'unknown')}\n{text}\n")
    path = os.path.join(out, "tickets", lib.ref_slug(repo, number) + ".md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(parts))
    # The ticket's own wording (title, body, comments) for the private-text guard, with no
    # generated header lines, so nothing a ticket author wrote is ever left out of the check.
    guard_path = os.path.join(out, "guard", lib.ref_slug(repo, number) + ".txt")
    os.makedirs(os.path.dirname(guard_path), exist_ok=True)
    with open(guard_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join([issue.get("title", ""), body, *texts]))
    return {
        "ticket": lib.ref_name(repo, number),
        "file": f"tickets/{lib.ref_slug(repo, number)}.md",
        "guard_file": f"guard/{lib.ref_slug(repo, number)}.txt",
        "state": issue.get("state"),
        "repo_private": private,
        "criteria": extract_criteria(body),
        "has_decisions": has_decisions(body, texts),
    }


CI_CHECK_RE = re.compile(r"^[A-Za-z0-9 _.:/()-]{1,60}$")


def parse_ci_checks(text):
    """Required CI check names from the caller, in order, without duplicates or junk."""
    names = []
    for part in (text or "").split(","):
        name = part.strip()
        if name and CI_CHECK_RE.match(name) and name not in names:
            names.append(name)
    return names[:20]


def parse_time(text):
    """ISO 8601 time with an offset or a trailing Z, or None if it is not one."""
    try:
        value = datetime.fromisoformat((text or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo else None


def release_evidence(repo, pr_number, token, release_from, own_refs, since=None):
    """Which PRs went into this release, and did each pass its AI Review check?

    A PR merged before `since` (a timezone-aware datetime) predates the pipeline:
    it is listed with `before_since` and its check and tickets are not looked up.
    """
    commits = lib.gh(f"repos/{repo}/pulls/{pr_number}/commits?per_page=100", token=token, paginate=True) or []
    prs, seen = [], set()
    for commit in commits[-MAX_RELEASE_COMMITS:]:
        for pr in lib.gh(f"repos/{repo}/commits/{commit['sha']}/pulls?per_page=10", token=token) or []:
            number = pr["number"]
            if number in seen or number == pr_number or not pr.get("merged_at"):
                continue
            seen.add(number)
            merged = parse_time(pr["merged_at"])
            if since and merged and merged < since:
                prs.append({"number": number, "ai_review": "not checked", "before_since": True, "tickets": [], "_refs": []})
                continue
            refs, _, _ = lib.parse_tickets(pr.get("body"), repo)
            runs = lib.gh(
                f"repos/{repo}/commits/{pr['head']['sha']}/check-runs?check_name=AI%20Review&filter=latest&per_page=10",
                token=token,
            )
            conclusions = [r.get("conclusion") for r in (runs or {}).get("check_runs", [])]
            prs.append(
                {
                    "number": number,
                    "ai_review": conclusions[0] if conclusions else "missing",
                    "tickets": [lib.ref_name(*r) for r in refs],
                    "_refs": refs,
                }
            )
    tickets = list(own_refs)
    for item in prs:
        for ref in item["_refs"]:
            if ref not in tickets:
                tickets.append(ref)
    return prs, tickets[:MAX_RELEASE_TICKETS], len(commits) > MAX_RELEASE_COMMITS


def release_problems(prs):
    """One line per kind of bad AI Review result, not one line per PR."""
    by_state = {}
    for item in prs:
        if item.get("before_since"):
            continue
        if item["ai_review"] != "success":
            by_state.setdefault(item["ai_review"], []).append(item["number"])
    problems = []
    for state, numbers in sorted(by_state.items()):
        shown = ", ".join(f"#{n}" for n in sorted(numbers)[:15])
        more = f" and {len(numbers) - 15} more" if len(numbers) > 15 else ""
        hint = (
            " (merged before the pipeline was switched on, or without its check?)" if state == "missing" else ""
        )
        problems.append(
            f"{len(numbers)} PR(s) in this release have an AI Review result of `{state}` instead of `success`: "
            f"{shown}{more}{hint}."
        )
    return problems


def main():
    repo, pr_number = os.environ["REPO"], int(os.environ["PR_NUMBER"])
    out = os.environ["OUT"]
    token = os.environ["GH_TOKEN"]
    ticket_token = os.environ["TICKET_TOKEN"]
    is_release = os.environ.get("IS_RELEASE") == "true"

    meta, _ = lib.fetch_pr_material(repo, pr_number, out, token=token)
    refs, problems, found = lib.parse_tickets(meta["body"], repo)
    mode = "release" if is_release else ("tickets" if refs else "no-tickets")
    mode_info = {"mode": mode, "ci_checks": parse_ci_checks(os.environ.get("CI_CHECKS", ""))}

    prs = []
    if is_release:
        since_text = os.environ.get("RELEASE_SINCE", "").strip()
        since = parse_time(since_text) if since_text else None
        if since_text and not since:
            problems.append(
                f"`release-since` is `{lib.sanitize(since_text, 60)}`, which is not an ISO 8601 time with a timezone "
                "(for example `2026-12-16T19:00:00Z`); every PR was checked."
            )
        prs, refs, truncated = release_evidence(
            repo, pr_number, token, os.environ.get("RELEASE_FROM", "staging"), refs, since=since
        )
        mode_info["release_prs"] = [{k: v for k, v in p.items() if k != "_refs"} for p in prs]
        if truncated:
            problems.append(f"The release has more than {MAX_RELEASE_COMMITS} commits; only the newest are checked.")
        problems.extend(release_problems(prs))

    tickets, cache = [], {}
    for ref in refs:
        try:
            issue, comments = fetch_ticket(ref[0], ref[1], ticket_token, cache)
        except lib.GhError as exc:
            hint = " The read token may have expired or lacks access." if exc.status in (401, 403) else ""
            problems.append(f"Ticket `{lib.ref_name(*ref)}` could not be read ({exc.status or 'error'}).{hint}")
            continue
        tickets.append(write_ticket(out, ref, issue, comments, cache.get(ref[0], True)))
        if not tickets[-1]["criteria"]:
            lib.annotate("warning", f"Ticket {lib.ref_name(*ref)} has no Acceptance criteria / Done when checklist.")

    lib.write_json(os.path.join(out, "criteria.json"), tickets)
    lib.write_json(os.path.join(out, "mode.json"), mode_info)
    lib.write_json(os.path.join(out, "problems.json"), problems)
    lib.set_output("mode", mode)
    lib.set_output("tickets", len(tickets))
    print(f"prepared: mode={mode} tickets={len(tickets)} problems={len(problems)}")


if __name__ == "__main__":
    main()
