"""Shared helpers for the AI review pipeline scripts.

Standard library only. Every GitHub call goes through `gh api` (REST).
Nothing in this file is specific to one calling repository.
"""

import json
import os
import re
import subprocess
import sys
import unicodedata

API_VERSION = "2022-11-28"

# Pinned model ids. Only Sonnet and Haiku are allowed anywhere in the pipeline.
MODELS = {"sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}
MODEL_ID_RE = re.compile(r"^claude-(sonnet|haiku)-[0-9][0-9a-z.-]*$")

CHECK_NAME = "AI Review"


class GhError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def resolve_model(value):
    """Map an alias or id to a pinned Sonnet/Haiku model id, or raise ValueError."""
    value = (value or "").strip().lower()
    if value in MODELS:
        return MODELS[value]
    if MODEL_ID_RE.match(value):
        return value
    raise ValueError(f"model {value!r} is not allowed: use sonnet or haiku")


def gh(path, token=None, method="GET", accept=None, body=None, paginate=False, raw=False):
    """Call the GitHub REST API with `gh api`. Returns parsed JSON (or text if raw)."""
    cmd = ["gh", "api", "-X", method, path, "-H", f"X-GitHub-Api-Version: {API_VERSION}"]
    if accept:
        cmd += ["-H", f"Accept: {accept}"]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    stdin = None
    if body is not None:
        cmd += ["--input", "-"]
        stdin = json.dumps(body)
    env = dict(os.environ)
    if token:
        env["GH_TOKEN"] = token
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True, env=env)
    if proc.returncode != 0:
        match = re.search(r"HTTP (\d{3})", proc.stderr or "")
        status = int(match.group(1)) if match else 0
        # Never include stderr verbatim: it can echo response bodies.
        raise GhError(status, f"GitHub API call failed (HTTP {status or 'unknown'}) for {method} {path.split('?')[0]}")
    if raw:
        return proc.stdout
    if not proc.stdout.strip():
        return None
    data = json.loads(proc.stdout)
    if paginate and isinstance(data, list):
        flat = []
        for page in data:
            if isinstance(page, list):
                flat.extend(page)
            else:
                flat.append(page)
        return flat
    return data


# ---------------------------------------------------------------- outputs

def _escape_annotation(text):
    return str(text).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def set_output(key, value):
    value = str(value)
    if "\n" in value:
        raise ValueError(f"output {key} must be a single line")
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{key}={value}\n")
    else:
        print(f"[output] {key}={value}")


def annotate(level, message):
    print(f"::{level}::{_escape_annotation(message)}")


def append_step_summary(markdown):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")


# ----------------------------------------------------------- ticket syntax

TICKETS_LINE_RE = re.compile(r"^[ \t]*tickets?[ \t]*:[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE)
SKIP_LINE_RE = re.compile(r"^[ \t]*ai review skipped[ \t]*:[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE)
REF_RE = re.compile(r"^(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+)$")
NO_TICKET_WORDS = {"", "#", "none", "n/a", "na", "-", "no", "tbd"}
MAX_TICKETS = 15


def parse_tickets(body, default_repo):
    """Parse the `Tickets:` line of a PR body.

    Returns (refs, problems, found). `refs` is a de-duplicated list of
    (owner/repo, number). A bare `#n` means `default_repo`. `found` is True
    when a non-empty line was present.
    """
    body = (body or "").replace("\r", "")
    match = TICKETS_LINE_RE.search(body)
    if not match:
        return [], [], False
    raw = match.group(1).strip()
    if raw.lower() in NO_TICKET_WORDS:
        return [], [], False
    owner = default_repo.split("/")[0].lower()
    refs, problems = [], []
    for token in re.split(r"[,\s]+", raw):
        if not token:
            continue
        found = REF_RE.match(token)
        if not found or any(part in (".", "..") for part in (found.group(1) or "x/x").split("/")):
            problems.append(
                f"Could not read `{sanitize(token, 60)}` in the `Tickets:` line. "
                "Use `#123` or `LearnCraft-Spanish/<repo>#123`, separated by commas."
            )
            continue
        repo = found.group(1) or default_repo
        if repo.split("/")[0].lower() != owner:
            problems.append(f"Ticket `{sanitize(token, 60)}` is outside this organization and is not read.")
            continue
        ref = (repo, int(found.group(2)))
        if ref not in refs:
            refs.append(ref)
    if len(refs) > MAX_TICKETS:
        problems.append(f"The `Tickets:` line names {len(refs)} tickets; only the first {MAX_TICKETS} are checked.")
        refs = refs[:MAX_TICKETS]
    return refs, problems, True


def ref_name(repo, number):
    return f"{repo}#{number}"


def ref_slug(repo, number):
    return re.sub(r"[^A-Za-z0-9]+", "-", f"{repo}-{number}").strip("-")


# ------------------------------------------------------------- sanitizing

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SECRET_RES = [
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"),
    re.compile(r"dp\.(?:st|pt|sa|ct|scim)\.[A-Za-z0-9._-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


# Length limits for model-written text in PR comments. The prompts state the same numbers
# (a test checks), so the model writes to fit instead of being cut off mid-word.
REVIEW_LIMITS = {"summary": 500, "finding": 700}
DOD_LIMITS = {"summary": 500, "evidence": 300, "blocking_issue": 500, "suggestion": 400, "out_of_scope": 300, "ref": 120}

_BACKTICKS_RE = re.compile(r"`+")


def split_code_spans(text):
    """Split one line of Markdown into (is_code, segment) pairs, as CommonMark reads code spans.

    A run of N backticks opens a code span that the next run of exactly N backticks closes;
    the backticks belong to the code segment. A run with no closing match is plain text.
    """
    out, pos, start = [], 0, 0
    while True:
        opening = _BACKTICKS_RE.search(text, pos)
        if not opening:
            break
        run = opening.group(0)
        closing = next(
            (m for m in _BACKTICKS_RE.finditer(text, opening.end()) if len(m.group(0)) == len(run)), None
        )
        if closing is None:
            pos = opening.end()  # unmatched: literal backticks, keep scanning
            continue
        if opening.start() > start:
            out.append((False, text[start : opening.start()]))
        out.append((True, text[opening.start() : closing.end()]))
        start = pos = closing.end()
    if start < len(text):
        out.append((False, text[start:]))
    return out


def sanitize(text, limit=600, spans=False):
    """One-line, comment-safe text: no control chars, mentions, HTML or secrets.

    By default everything is escaped and backticks become `'`, so the output is safe anywhere,
    including inside backticks the caller writes around it. Pass `spans=True` only for free text
    that stands on its own (not inside the caller's backticks): text inside its Markdown code
    spans is then left literal, since GitHub never renders HTML or notifies a mention there.
    That holds only when every backtick run is matched and none is backslash-escaped; otherwise
    the default applies.
    """
    text = unicodedata.normalize("NFKC", str(text if text is not None else ""))
    text = _CONTROL_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    for pattern in _SECRET_RES:
        text = pattern.sub("[redacted secret]", text)
    # Truncate before escaping, so a cut cannot leave an unclosed code span with raw HTML in it.
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "\u2026"
    # Break @mentions and neutralise HTML outside code spans. Inside a code span GitHub
    # shows the text literally and never notifies, so escaping there would only show `&lt;`.
    segments = split_code_spans(text) if spans and "\\`" not in text else None
    if segments is None or sum(seg.count("`") for code, seg in segments if code) != text.count("`"):
        segments = [(False, text.replace("`", "'"))]
    parts = []
    for is_code, segment in segments:
        if not is_code:
            segment = segment.replace("@", "@\u200b").replace("<", "&lt;").replace(">", "&gt;")
        parts.append(segment)
    return "".join(parts)


# ---------------------------------------------------- private text guard

_WORD_RE = re.compile(r"[a-z0-9]+")
_PATHLIKE_RE = re.compile(r"\S*[/#]\S*")
SHINGLE = 5  # consecutive words that count as "quoting" a private ticket
MIN_PHRASE = 3  # a whole ticket line shorter than SHINGLE words still counts when it has this many


def _words(text):
    # Paths, ticket refs and URLs are dropped on both sides: naming a file or ticket is
    # normal evidence, and shared paths would otherwise cause false redactions.
    return _WORD_RE.findall(_PATHLIKE_RE.sub(" ", text).lower())


def _contains(words, phrase):
    n = len(phrase)
    return any(tuple(words[i : i + n]) == phrase for i in range(len(words) - n + 1))


def build_shingles(texts):
    """Return (set of SHINGLE-word windows, set of whole short lines of MIN_PHRASE..SHINGLE-1 words)."""
    shingles, phrases = set(), set()
    for text in texts:
        words = _words(text)
        for i in range(len(words) - SHINGLE + 1):
            shingles.add(tuple(words[i : i + SHINGLE]))
        for line in text.splitlines():
            line_words = _words(re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?", "", line))
            if MIN_PHRASE <= len(line_words) < SHINGLE:
                phrases.add(tuple(line_words))
    return shingles, phrases


def quotes_private_text(text, guard_sets):
    shingles, phrases = guard_sets
    words = _words(text)
    if any(tuple(words[i : i + SHINGLE]) in shingles for i in range(len(words) - SHINGLE + 1)):
        return True
    return any(_contains(words, phrase) for phrase in phrases)


class Guard:
    """Redacts model-written strings that repeat private ticket text."""

    def __init__(self, private_texts):
        self.sets = build_shingles(private_texts)
        self.redactions = 0

    def clean(self, text, limit=600):
        if quotes_private_text(str(text), self.sets):
            self.redactions += 1
            return "[redacted: this text repeated private ticket wording]"
        return sanitize(text, limit, spans=True)


# ----------------------------------------------------------- PR comments

def upsert_comment(repo, pr_number, marker, body, token=None):
    """Create or update the one comment carrying `marker`. Returns its html_url."""
    full = f"<!-- {marker} -->\n{body}"
    comments = gh(f"repos/{repo}/issues/{pr_number}/comments?per_page=100", token=token, paginate=True) or []
    existing = None
    for comment in comments:
        if f"<!-- {marker} -->" in (comment.get("body") or "") and (comment.get("user") or {}).get("type") == "Bot":
            existing = comment
    if existing:
        result = gh(f"repos/{repo}/issues/comments/{existing['id']}", token=token, method="PATCH", body={"body": full})
    else:
        result = gh(f"repos/{repo}/issues/{pr_number}/comments", token=token, method="POST", body={"body": full})
    return (result or {}).get("html_url", "")


# ----------------------------------------------------------------- PR data

DIFF_LIMIT = 400_000


def fetch_pr_material(repo, pr_number, out_dir, token=None):
    """Write pr.json, files.json and pr.diff for the PR into out_dir."""
    os.makedirs(out_dir, exist_ok=True)
    pr = gh(f"repos/{repo}/pulls/{pr_number}", token=token)
    meta = {
        "number": pr["number"],
        "title": pr.get("title") or "",
        "body": pr.get("body") or "",
        "base": pr["base"]["ref"],
        "head": pr["head"]["ref"],
        "head_sha": pr["head"]["sha"],
        "changed_files": pr.get("changed_files"),
        "additions": pr.get("additions"),
        "deletions": pr.get("deletions"),
    }
    files = gh(f"repos/{repo}/pulls/{pr_number}/files?per_page=100", token=token, paginate=True) or []
    slim = [
        {k: f.get(k) for k in ("filename", "status", "additions", "deletions", "previous_filename")}
        for f in files
    ]
    try:
        diff = gh(f"repos/{repo}/pulls/{pr_number}", token=token, accept="application/vnd.github.diff", raw=True)
    except GhError:
        diff = "# The full diff was too large to fetch. Per-file patches follow where GitHub provided them.\n"
        for f in files:
            diff += f"\n--- a/{f.get('filename')}\n+++ b/{f.get('filename')}\n{f.get('patch') or '(no patch available)'}\n"
    if len(diff) > DIFF_LIMIT:
        diff = diff[:DIFF_LIMIT] + "\n# ... diff truncated; read files in the working tree for the rest.\n"
    write_json(os.path.join(out_dir, "pr.json"), meta)
    write_json(os.path.join(out_dir, "files.json"), slim)
    with open(os.path.join(out_dir, "pr.diff"), "w", encoding="utf-8") as fh:
        fh.write(diff)
    return meta, slim


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def structured_output_from_execution_file(path):
    """Return the structured_output of the last result message, or None."""
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            messages = json.load(fh)
    except (OSError, ValueError):
        return None
    if isinstance(messages, dict):
        messages = [messages]
    for message in reversed(messages if isinstance(messages, list) else []):
        if isinstance(message, dict) and message.get("type") == "result":
            out = message.get("structured_output")
            if isinstance(out, str):
                try:
                    out = json.loads(out)
                except ValueError:
                    return None
            return out if isinstance(out, dict) else None
    return None


def str_list(value, limit=30):
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if isinstance(v, (str, int, float))][:limit]


def die(message):
    annotate("error", message)
    sys.exit(1)
