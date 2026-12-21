"""Definition of done, step 2: turn the reviewer's JSON into a verdict and one PR comment.

The final verdict is computed here, not taken on trust from the model. On a public
calling repo every model-written string is checked against private ticket text first.

Environment: GH_TOKEN, REPO, PR_NUMBER, HEAD_SHA, OUT, EXEC_FILE, MODEL,
CALLER_PRIVATE ("true" or "false").
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
import lib  # noqa: E402

MARKER = "ai-review:definition-of-done"
ICON = {"pass": "✅", "warn": "⚠️", "fail": "❌", "error": "❌"}
TITLE = {
    "pass": "Passed",
    "warn": "Passed with a warning",
    "fail": "Failed",
    "error": "No verdict",
}
HUMAN_REASON = {
    "after_merge": "happens after merge",
    "manual_check": "needs a manual check",
    "outside_repo": "needs a change outside the repo",
    "other_pr": "belongs to another PR",
    "judgement": "a judgement call for a human (see the suggestions)",
}
VERDICT_LABEL = {
    "met": "✅ Met",
    "not_met": "❌ Not met",
    "human": "🧑 Needs a human / after merge",
    "ci": "⚙️ Covered by a required CI check",
    "missing": "❌ No verdict",
}


# Release PRs: the checkbox state is the evidence. An unticked item that asks for
# verification in a deployed environment always blocks, whatever the model says.
_VERIFY = r"(?:\b(?:verif|confirm|test|check|observ|smoke|qa|validat)\w*|\bworks?\b)"
_ENV = r"(?:\bstag(?:e|ing)\b|\bproduction\b|\bprod\b|\bdeployed\b|\blive\b)"
STAGING_VERIFICATION_RE = re.compile(rf"{_VERIFY}.{{0,50}}{_ENV}|{_ENV}.{{0,50}}{_VERIFY}", re.IGNORECASE)


def release_verdict(criterion, verdict):
    """Mechanical override of the model's verdict on a release PR."""
    if criterion.get("checked"):
        return "met", "ticked on the ticket"
    if STAGING_VERIFICATION_RE.search(criterion.get("text", "")):
        return "not_met", "staging verification is not ticked on the ticket"
    if verdict == "met":
        return "human", None  # unticked, so nothing proves it
    return verdict, None


# A `ci` verdict is accepted only for a criterion that reads like "X passes": the
# model cannot use it to wave through a criterion that the diff should satisfy.
CI_CRITERION_RE = re.compile(
    r"\b(?:pass(?:es|ing)?|green|succeed\w*|clean|no (?:lint|type|typecheck|format\w*) errors)\b", re.IGNORECASE
)


def cell(text):
    return lib.sanitize(text, lib.DOD_LIMITS["evidence"], spans=True).replace("|", "\\|")


def main():
    repo, pr_number = os.environ["REPO"], int(os.environ["PR_NUMBER"])
    out = os.environ["OUT"]
    caller_private = os.environ.get("CALLER_PRIVATE", "true") == "true"

    tickets = lib.read_json(os.path.join(out, "criteria.json"), [])
    mode_info = lib.read_json(os.path.join(out, "mode.json"), {})
    mode = mode_info.get("mode", "no-tickets")
    ci_checks = {str(c).lower(): str(c) for c in mode_info.get("ci_checks", []) if isinstance(c, str)}
    problems = lib.read_json(os.path.join(out, "problems.json"), [])
    result = lib.structured_output_from_execution_file(os.environ.get("EXEC_FILE"))

    private_texts = []
    if not caller_private:
        for ticket in tickets:
            if ticket.get("repo_private", True):
                with open(os.path.join(out, ticket["guard_file"]), encoding="utf-8") as fh:
                    private_texts.append(fh.read())
    canonical = {t["ticket"].lower(): t["ticket"] for t in tickets}
    guard = lib.Guard(private_texts)
    clean = guard.clean

    blocking = [lib.sanitize(p, 400, spans=True) for p in problems]
    suggestions, humans, rows, conflicts, scope, covered = [], [], [], [], [], []
    summary = ""
    model_decision = "pass"
    error = result is None

    if result is not None:
        summary = clean(result.get("summary", ""), lib.DOD_LIMITS["summary"])
        model_decision = result.get("decision") if result.get("decision") in ("pass", "fail") else "fail"
        verdicts = {}
        for item in result.get("criteria", []) if isinstance(result.get("criteria"), list) else []:
            if isinstance(item, dict) and isinstance(item.get("number"), int):
                verdicts[(str(item.get("ticket", "")).strip().lower(), item["number"])] = item
        for ticket in tickets:
            for criterion in ticket["criteria"]:
                key = (ticket["ticket"].lower(), criterion["number"])
                item = verdicts.get(key)
                verdict = item.get("verdict") if item and item.get("verdict") in ("met", "not_met", "human", "ci") else "missing"
                evidence = clean(item.get("evidence", ""), lib.DOD_LIMITS["evidence"]) if item else "The reviewer returned no verdict for this criterion."
                if verdict == "ci":
                    # Only a check the caller named counts; anything else falls back to a human.
                    check = ci_checks.get(str(item.get("ci_check", "")).strip().lower())
                    if check and CI_CRITERION_RE.search(criterion.get("text", "")):
                        evidence = f"the required `{check}` check (the merge waits for it)"
                    else:
                        verdict, item = "human", dict(item, human_reason="manual_check")
                if mode == "release":
                    verdict, forced = release_verdict(criterion, verdict)
                    if forced:
                        evidence = forced
                if verdict == "human":
                    # Fixed wording only: free text about a criterion that was not checked adds nothing but leak risk.
                    reason = item.get("human_reason") if item else None
                    evidence = HUMAN_REASON.get(reason if isinstance(reason, str) else "", "needs a human or happens after merge")
                rows.append((ticket["ticket"], criterion["number"], verdict, evidence))
                if verdict == "not_met":
                    blocking.append(f"`{ticket['ticket']}` criterion {criterion['number']} is not met.")
                elif verdict == "missing":
                    blocking.append(f"`{ticket['ticket']}` criterion {criterion['number']} was not assessed. Re-run the check.")
                elif verdict == "human":
                    humans.append(f"`{ticket['ticket']}` criterion {criterion['number']}")
                elif verdict == "ci":
                    covered.append(f"`{ticket['ticket']}` criterion {criterion['number']}")
        for item in result.get("decision_conflicts", []) if isinstance(result.get("decision_conflicts"), list) else []:
            if isinstance(item, dict):
                conflicts.append((canonical.get(str(item.get("ticket", "")).strip().lower(), "unknown ticket"), clean(item.get("ref", ""), lib.DOD_LIMITS["ref"]), clean(item.get("evidence", ""), lib.DOD_LIMITS["evidence"])))
        for text in lib.str_list(result.get("blocking_issues")):
            blocking.append(clean(text, lib.DOD_LIMITS["blocking_issue"]))
        suggestions = [clean(t, lib.DOD_LIMITS["suggestion"]) for t in lib.str_list(result.get("suggestions"))]
        scope = [clean(t, lib.DOD_LIMITS["out_of_scope"]) for t in lib.str_list(result.get("out_of_scope"))]
        if conflicts:
            blocking.append(f"{len(conflicts)} change(s) contradict a decision recorded on a ticket.")
        if model_decision == "fail" and not blocking:
            blocking.append("The reviewer reported a failure without naming a blocking issue. Re-run the check, or ask a maintainer.")

    for ticket in tickets:
        if not ticket["criteria"] and mode != "release":
            suggestions.append(
                f"`{ticket['ticket']}` has no `## Acceptance criteria` / `## Done when` checklist, so nothing could be checked against it."
            )

    if error:
        state = "error"
        blocking.append("The definition-of-done reviewer did not return a verdict. Re-run the job.")
    elif blocking:
        state = "fail"
    elif mode == "no-tickets":
        state = "warn"
    else:
        state = "pass"

    lines = [f"## {ICON[state]} Definition of done: {TITLE[state]}", ""]
    lines.append(f"Commit `{os.environ.get('HEAD_SHA', '')[:7]}` · mode: {mode} · model: `{os.environ.get('MODEL', '')}`")
    lines.append("")
    if mode == "no-tickets":
        lines += [
            "> ⚠️ **No `Tickets:` line found in the PR description.** This PR was judged against its own description only.",
            "> Add a line such as `Tickets: #123, LearnCraft-Spanish/lcs-ops#2` listing every ticket this PR closes or advances.",
            "",
        ]
    if tickets:
        lines.append("**Tickets checked:** " + ", ".join(f"`{t['ticket']}`" for t in tickets))
        lines.append("")
    if summary:
        lines += [summary, ""]
    if blocking:
        lines.append("### Blocking")
        lines += [f"- {b}" for b in blocking]
        lines.append("")
    if rows:
        lines += ["### Criteria", "", "| Ticket | # | Verdict | Evidence |", "| --- | --- | --- | --- |"]
        lines += [f"| `{t}` | {n} | {VERDICT_LABEL[v]} | {cell(e)} |" for t, n, v, e in rows]
        lines.append("")
    if humans:
        lines += ["### Listed, not blocking (needs a human or happens after merge)"]
        lines += [f"- {h}" for h in humans]
        lines.append("")
    if conflicts:
        lines.append("### Conflicts with recorded decisions")
        lines += [f"- `{t}`: {r}. {e}" for t, r, e in conflicts]
        lines.append("")
    if scope:
        lines.append("### Possible scope creep (suggestion)")
        lines += [f"- {s}" for s in scope]
        lines.append("")
    if suggestions:
        lines.append("### Suggestions")
        lines += [f"- {s}" for s in suggestions]
        lines.append("")
    if guard.redactions:
        lines.append(f"_{guard.redactions} line(s) were hidden because they repeated private ticket wording._")
        lines.append("")
    lines.append("<sub>Criteria are referred to by ticket and number; ticket text is never quoted here.</sub>")
    body = "\n".join(lines)

    url = ""
    try:
        url = lib.upsert_comment(repo, pr_number, MARKER, body, token=os.environ.get("GH_TOKEN"))
    except lib.GhError as exc:
        lib.annotate("warning", f"Could not post the definition-of-done comment: {exc}")
    lib.append_step_summary(body)

    counts = f"{len(blocking)} blocking, {len(humans)} for a human, {len(covered)} covered by CI, {len(suggestions) + len(scope)} suggestions"
    lib.set_output("result", state)
    lib.set_output("detail", counts)
    lib.set_output("comment_url", url)
    if mode == "no-tickets":
        lib.annotate("warning", "No `Tickets:` line in the PR description. Judged against the PR description only.")
    if state in ("fail", "error"):
        lib.annotate("error", f"Definition of done {TITLE[state].lower()}: {counts}.")
        sys.exit(1)


if __name__ == "__main__":
    main()
