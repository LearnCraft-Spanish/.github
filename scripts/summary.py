"""ai-review job: decide the one required check, "AI Review".

GitHub counts a skipped required check as passing, so this job always runs
and decides for itself. The result is published as a check run named exactly
"AI Review" (so branch protection can name it whatever the caller calls its job)
and as the job's own exit status.

Environment: GH_TOKEN, REPO, HEAD_SHA, RUN_URL, NEEDS (toJSON(needs)),
REVIEWERS (validated JSON list or ""), ARTIFACTS (dir of downloaded review results).
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import lib  # noqa: E402

PASSING_DOD = {"pass", "warn"}


def load_results(directory):
    results = {}
    if os.path.isdir(directory):
        for root, _, names in os.walk(directory):
            for name in names:
                if name == "result.json":
                    data = lib.read_json(os.path.join(root, name), {})
                    if isinstance(data, dict) and data.get("name"):
                        results[data["name"]] = data
    return results


def decide(needs, reviewers, results):
    """Return (conclusion, title, bullet lines) or None when nothing should be reported."""
    gate = needs.get("gate", {})
    out = gate.get("outputs", {})
    kind = out.get("kind", "")
    if gate.get("result") != "success":
        return "failure", "Pipeline misconfigured", ["The gate job failed. See its log for the reason."]
    if kind == "noop":
        return None
    if kind in ("draft", "rule"):
        reason = out.get("reason", "")
        title = "Skipped: draft" if kind == "draft" else "Skipped by the PR description"
        return "neutral", title, [reason if kind == "draft" else f"AI review skipped: {reason}"]
    if kind == "nosecrets":
        return "failure", "Cannot run", [out.get("reason", "Secrets are not available.")]

    dod = needs.get("definition-of-done", {})
    dod_result = (dod.get("outputs") or {}).get("result", "")
    detail = (dod.get("outputs") or {}).get("detail", "")
    lines, failed = [], False
    if dod_result in PASSING_DOD and dod.get("result") == "success":
        note = " (warning: no `Tickets:` line)" if dod_result == "warn" else ""
        lines.append(f"Definition of done: passed{note}. {detail}.")
    else:
        failed = True
        why = "failed" if dod_result == "fail" else "did not produce a verdict"
        lines.append(f"Definition of done: {why}. {detail}".strip())

    for reviewer in reviewers:
        name = reviewer["name"]
        advisory = bool(reviewer.get("advisory"))
        note = " (advisory, does not block)" if advisory else ""
        res = results.get(name)
        if res:
            if res["result"] == "pass":
                lines.append(f"Review `{name}`: passed ({res.get('detail', '')}){note}.")
            elif res["result"] == "skipped":
                lines.append(f"Review `{name}`: {res.get('detail', 'not run')}.")
            else:
                failed = failed or not advisory
                lines.append(f"Review `{name}`: failed ({res.get('detail', '')}){note}.")
        elif dod_result not in PASSING_DOD or dod.get("result") != "success":
            lines.append(f"Review `{name}`: not run: definition of done failed.")
        else:
            failed = failed or not advisory
            lines.append(f"Review `{name}`: no result (the review job did not finish){note}.")
    if failed:
        return "failure", "Failed", lines
    return "success", "Passed", lines


def main():
    needs = json.loads(os.environ["NEEDS"])
    reviewers = json.loads(os.environ.get("REVIEWERS") or "[]")
    results = load_results(os.environ.get("ARTIFACTS", ""))
    decision = decide(needs, reviewers, results)
    if decision is None:
        print("Title-only edit: nothing to report.")
        return
    conclusion, title, lines = decision
    summary = "\n".join(f"- {line}" for line in lines)
    run_url = os.environ.get("RUN_URL", "")
    if run_url:
        summary += f"\n\n[Workflow run]({run_url})"
    body = {
        "name": lib.CHECK_NAME,
        "head_sha": os.environ["HEAD_SHA"],
        "status": "completed",
        "conclusion": conclusion,
        "output": {"title": title, "summary": summary},
    }
    if run_url:
        body["details_url"] = run_url
    lib.gh(f"repos/{os.environ['REPO']}/check-runs", token=os.environ.get("GH_TOKEN"), method="POST", body=body)
    lib.append_step_summary(f"## AI Review: {title}\n\n{summary}")
    print(f"AI Review: {conclusion} ({title})")
    if conclusion == "failure":
        lib.annotate("error", f"AI Review failed: {title}")
        sys.exit(1)


if __name__ == "__main__":
    main()
