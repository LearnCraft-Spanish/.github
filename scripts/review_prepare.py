"""Focused reviewer, step 1: path filter, reviewer instructions, PR material.

Environment: GH_TOKEN, REPO, PR_NUMBER, BASE_SHA, OUT, REVIEWER (one JSON object
from the `reviewers` input: name, agent-file, model, paths).
"""

import json
import os
import posixpath
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
import lib  # noqa: E402


def glob_to_regex(pattern):
    out, i = "", 0
    while i < len(pattern):
        ch = pattern[i]
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
            continue
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
            continue
        out += "[^/]*" if ch == "*" else ("[^/]" if ch == "?" else re.escape(ch))
        i += 1
    return re.compile("^" + out + "$")


def matches_any(path, patterns):
    return any(glob_to_regex(p).match(path) for p in patterns)


_LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+\.md)(?:#[^)]*)?\)")
_FENCE_RE = re.compile(r"^(```|~~~).*?^\1", re.MULTILINE | re.DOTALL)


def authority_docs(agent_text, agent_path, root="."):
    """Repository paths of the Markdown files the reviewer instructions link to, in order.

    Image links and links inside fenced code are not instructions to read. A linked file
    that does not exist under `root` (the PR head checkout) is left out.
    """
    base = posixpath.dirname(agent_path)
    docs = []
    for target in _LINK_RE.findall(_FENCE_RE.sub("", agent_text)):
        if "://" in target or target.startswith("/"):
            continue
        path = posixpath.normpath(posixpath.join(base, target))
        if path == ".." or path.startswith("../") or path in docs:
            continue
        if not os.path.isfile(os.path.join(root, path)):
            continue
        docs.append(path)
    return docs


def strip_frontmatter(text):
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4 :].lstrip("\n")
    return text


def main():
    reviewer = json.loads(os.environ["REVIEWER"])
    repo, pr_number, out = os.environ["REPO"], int(os.environ["PR_NUMBER"]), os.environ["OUT"]
    token = os.environ["GH_TOKEN"]

    meta, files = lib.fetch_pr_material(repo, pr_number, out, token=token)
    paths = reviewer.get("paths") or []
    if paths and not any(matches_any(f["filename"], paths) for f in files):
        lib.set_output("run", "false")
        lib.set_output("skip_reason", "no changed file matches this reviewer's paths")
        return

    # The reviewer's instructions come from the BASE branch, so a PR cannot weaken
    # the review of itself. A file that does not exist there yet falls back to the PR head.
    agent_path = reviewer["agent-file"]
    text, source = None, "base"
    for ref, label in ((os.environ["BASE_SHA"], "base"), (meta["head_sha"], "head")):
        try:
            text = lib.gh(
                f"repos/{repo}/contents/{agent_path}?ref={ref}",
                token=token,
                accept="application/vnd.github.raw+json",
                raw=True,
            )
            source = label
            break
        except lib.GhError:
            continue
    if text is None:
        lib.die(f"Reviewer instructions `{agent_path}` were not found in the calling repository.")
    if source == "head":
        lib.annotate("warning", f"`{agent_path}` is not on the base branch yet; using the PR's version.")
    with open(os.path.join(out, "agent.md"), "w", encoding="utf-8") as fh:
        fh.write(strip_frontmatter(text))
    lib.write_json(os.path.join(out, "authority.json"), authority_docs(text, agent_path))
    lib.set_output("run", "true")
    lib.set_output("skip_reason", "")


if __name__ == "__main__":
    main()
