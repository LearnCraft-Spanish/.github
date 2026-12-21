"""Gate job: decide whether the pipeline runs for this pull request.

Reads the calling workflow's event through environment variables and writes
job outputs. No GitHub calls, no secrets.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
import lib  # noqa: E402

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def env(name, default=""):
    return os.environ.get(name, default)


def validate_reviewers(raw):
    try:
        data = json.loads(raw or "[]")
    except ValueError as exc:
        lib.die(f"Input `reviewers` is not valid JSON: {exc}")
    if not isinstance(data, list):
        lib.die("Input `reviewers` must be a JSON array.")
    seen, out = set(), []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            lib.die(f"reviewers[{index}] must be an object.")
        name = str(item.get("name", ""))
        if not NAME_RE.match(name):
            lib.die(f"reviewers[{index}].name must be lowercase letters, digits and dashes.")
        if name in seen:
            lib.die(f"reviewer name `{name}` is used twice.")
        seen.add(name)
        agent = str(item.get("agent-file", ""))
        if not agent or agent.startswith("/") or ".." in agent.split("/") or "\\" in agent:
            lib.die(f"reviewers[{index}].agent-file must be a relative path inside the calling repo.")
        try:
            model = lib.resolve_model(str(item.get("model", "sonnet")))
        except ValueError as exc:
            lib.die(f"reviewers[{index}]: {exc}")
        paths = item.get("paths", [])
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            lib.die(f"reviewers[{index}].paths must be a list of glob strings.")
        advisory = item.get("advisory", False)
        if not isinstance(advisory, bool):
            lib.die(f"reviewers[{index}].advisory must be true or false.")
        out.append({"name": name, "agent-file": agent, "model": model, "paths": paths, "advisory": advisory})
    return out


def main():
    if env("EVENT_NAME") != "pull_request":
        lib.die("The AI review pipeline must be called from a `pull_request` event.")

    reviewers = validate_reviewers(env("REVIEWERS"))
    required = [b.strip() for b in env("REQUIRED_BASES", "main,staging").split(",") if b.strip()]
    base, head = env("BASE_REF"), env("HEAD_REF")
    same_repo = env("HEAD_REPO") == env("BASE_REPO")
    release = same_repo and base == env("RELEASE_TO", "main") and head == env("RELEASE_FROM", "staging")

    kind, reason, run = "run", "", True
    if env("ACTION") == "edited" and env("CHANGES_BODY") != "true" and env("CHANGES_BASE") != "true":
        kind, run = "noop", False  # title-only edit: nothing to re-check
    elif env("DRAFT") == "true":
        kind, run = "draft", False
        reason = "Draft pull request. The review runs when it is marked ready for review."
    elif not same_repo or env("HAS_OAUTH") != "true" or env("HAS_DOPPLER") != "true":
        kind, run = "nosecrets", False
        reason = (
            "Repository secrets are not available to this run (pull request from a fork, "
            "or a Dependabot run). A maintainer has to review this PR by hand."
        )
    elif base not in required:
        match = lib.SKIP_LINE_RE.search(env("BODY").replace("\r", ""))
        text = match.group(1).strip() if match else ""
        if text and text.lower() not in {"<reason>", "reason"}:
            kind, run = "rule", False
            reason = lib.sanitize(text, 200)

    lib.set_output("run", "true" if run else "false")
    lib.set_output("kind", kind)
    lib.set_output("reason", reason)
    lib.set_output("is_release", "true" if release else "false")
    lib.set_output("reviewers", json.dumps(reviewers, separators=(",", ":")))
    lib.set_output("dod_model", lib.MODELS["sonnet"])
    print(f"gate: kind={kind} run={run} release={release} base={base} reviewers={len(reviewers)}")


if __name__ == "__main__":
    main()
