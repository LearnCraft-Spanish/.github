"""Focused reviewer, step 2: verdict, one comment per reviewer, result file.

Only Blocking findings fail a review. The result file written to OUT/result.json
holds no ticket or finding text, only the name, outcome and counts, so it is safe to
upload as an artifact on a public repo.

Environment: GH_TOKEN, REPO, PR_NUMBER, HEAD_SHA, OUT, EXEC_FILE, REVIEWER, SKIP_REASON ("" if it ran).

An advisory reviewer (`"advisory": true`) reports the same way, but its verdict, or a
missing verdict, never fails its job: the summary check ignores it, and its comment says so.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import lib  # noqa: E402

ICON = {"pass": "✅", "fail": "❌", "error": "❌"}
SEVERITY = {"blocking": "❌ Blocking", "suggestion": "💡 Suggestion", "question": "❓ Question"}


def unread_authority(authority, read):
    """Authority documents the reviewer did not report reading. A read path matches by suffix,
    so `/home/runner/work/repo/repo/documentation/X.md` counts for `documentation/X.md`."""
    read = [r.strip()[2:] if r.strip().startswith("./") else r.strip() for r in read if isinstance(r, str)]
    return [doc for doc in authority if not any(r == doc or r.endswith("/" + doc) for r in read)]


def write_result(out, name, outcome, detail):
    lib.write_json(os.path.join(out, "result.json"), {"name": name, "result": outcome, "detail": detail})


def main():
    reviewer = json.loads(os.environ["REVIEWER"])
    name, out = reviewer["name"], os.environ["OUT"]
    advisory = bool(reviewer.get("advisory"))
    repo, pr_number = os.environ["REPO"], int(os.environ["PR_NUMBER"])

    if os.environ.get("SKIP_REASON"):
        write_result(out, name, "skipped", f"not run: {lib.sanitize(os.environ['SKIP_REASON'], 120)}")
        return

    result = lib.structured_output_from_execution_file(os.environ.get("EXEC_FILE"))
    if result is None:
        write_result(out, name, "error", "the reviewer did not return a result")
        lib.annotate("warning" if advisory else "error", f"Reviewer {name} did not return a verdict. Re-run the job.")
        if not advisory:
            sys.exit(1)
        return

    findings = [f for f in result.get("findings", []) if isinstance(f, dict)] if isinstance(result.get("findings"), list) else []
    blocking = [f for f in findings if f.get("severity") == "blocking"]
    outcome = "fail" if blocking else "pass"

    lines = [f"## {ICON[outcome]} Review: {name}", "", f"Commit `{os.environ.get('HEAD_SHA', '')[:7]}` · model: `{reviewer['model']}`", ""]
    if advisory:
        lines += ["Advisory: this review is on trial, so its findings do not block the merge yet.", ""]
    summary = lib.sanitize(result.get("summary", ""), lib.REVIEW_LIMITS["summary"], spans=True)
    if summary:
        lines += [summary, ""]
    authority = lib.read_json(os.path.join(out, "authority.json"), [])
    unread = unread_authority(authority, result.get("read") if isinstance(result.get("read"), list) else [])
    if unread:
        names = ", ".join(f"`{lib.sanitize(doc, 200, spans=False)}`" for doc in unread)
        lines += [f"⚠️ The reviewer did not report reading {names}, which its instructions name as authority.", ""]
        lib.annotate("warning", f"Reviewer {name} did not report reading {len(unread)} authority document(s).")
    for severity in ("blocking", "suggestion", "question"):
        group = [f for f in findings if f.get("severity") == severity][:30]
        if group:
            lines.append(f"### {SEVERITY[severity]}")
            for f in group:
                where = ""
                if f.get("path"):
                    where = f"`{lib.sanitize(f['path'], 200, spans=False)}" + (f":{int(f['line'])}" if isinstance(f.get("line"), int) else "") + "` "
                lines.append(f"- {where}{lib.sanitize(f.get('text', ''), lib.REVIEW_LIMITS['finding'], spans=True)}")
            lines.append("")
    if not findings:
        lines += ["No findings.", ""]
    body = "\n".join(lines)

    try:
        lib.upsert_comment(repo, pr_number, f"ai-review:{name}", body, token=os.environ.get("GH_TOKEN"))
    except lib.GhError as exc:
        lib.annotate("warning", f"Could not post the {name} review comment: {exc}")
    lib.append_step_summary(body)
    write_result(out, name, outcome, f"{len(blocking)} blocking, {len(findings) - len(blocking)} other")
    if blocking:
        lib.annotate("warning" if advisory else "error", f"Review {name}: {len(blocking)} blocking finding(s).")
        if not advisory:
            sys.exit(1)


if __name__ == "__main__":
    main()
