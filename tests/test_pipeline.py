import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import dod_evaluate  # noqa: E402
import dod_prepare  # noqa: E402
import gate  # noqa: E402
import lib  # noqa: E402
import review_evaluate  # noqa: E402
import review_prepare  # noqa: E402
import summary  # noqa: E402


class ParseTickets(unittest.TestCase):
    def test_same_and_cross_repo(self):
        refs, problems, found = lib.parse_tickets("x\nTickets: #340, LearnCraft-Spanish/lcs-ops#2\n", "LearnCraft-Spanish/learncraft-spanish")
        self.assertEqual(refs, [("LearnCraft-Spanish/learncraft-spanish", 340), ("LearnCraft-Spanish/lcs-ops", 2)])
        self.assertEqual(problems, [])
        self.assertTrue(found)

    def test_missing_empty_or_placeholder_is_no_tickets(self):
        for body in (None, "", "no line here", "Tickets: #", "tickets:", "Tickets: none", "Tickets: N/A"):
            self.assertEqual(lib.parse_tickets(body, "o/r"), ([], [], False), body)

    def test_unreadable_token_and_foreign_org(self):
        refs, problems, _ = lib.parse_tickets("Tickets: #1, see the doc, other/repo#3", "o/r")
        self.assertEqual(refs, [("o/r", 1)])
        self.assertEqual(len(problems), 4)  # see, the, doc, other/repo#3

    def test_case_crlf_dedupe(self):
        refs, _, _ = lib.parse_tickets("TICKETS: #4 #4,\r\n#5", "o/r")
        self.assertEqual(refs, [("o/r", 4)])


class Criteria(unittest.TestCase):
    BODY = """## Goal
text
## Acceptance criteria
- [ ] First thing
  continued here
- [x] Second `thing`
## Decisions
- something
## Done when
1. plain bullet
"""

    def test_numbering_across_sections(self):
        items = dod_prepare.extract_criteria(self.BODY)
        self.assertEqual([i["number"] for i in items], [1, 2, 3])
        self.assertEqual(items[0]["text"], "First thing continued here")
        self.assertFalse(items[0]["checked"])
        self.assertTrue(items[1]["checked"])

    def test_no_section(self):
        self.assertEqual(dod_prepare.extract_criteria("## Goal\n- [ ] not criteria"), [])

    def test_decisions_detected(self):
        self.assertTrue(dod_prepare.has_decisions(self.BODY, []))
        self.assertFalse(dod_prepare.has_decisions("## Goal", ["no heading"]))
        self.assertTrue(dod_prepare.has_decisions("## Goal", ["## Decisions (Blake)\nfoo"]))


class ReleaseTests(unittest.TestCase):
    def test_problems_are_grouped(self):
        prs = [{"number": n, "ai_review": "missing"} for n in range(1, 20)] + [
            {"number": 99, "ai_review": "failure"},
            {"number": 100, "ai_review": "success"},
        ]
        problems = dod_prepare.release_problems(prs)
        self.assertEqual(len(problems), 2)
        self.assertIn("19 PR(s)", problems[1])
        self.assertIn("and 4 more", problems[1])
        self.assertIn("`failure`", problems[0])

    def test_all_success_no_problems(self):
        self.assertEqual(dod_prepare.release_problems([{"number": 1, "ai_review": "success"}]), [])

    def test_release_evidence_maps_commits_to_prs_and_checks(self):
        calls = []

        def fake_gh(path, token=None, **kw):
            calls.append(path)
            if "/pulls/7/commits" in path:
                return [{"sha": "c1"}, {"sha": "c2"}]
            if path.startswith("repos/o/r/commits/c1/pulls"):
                return [{"number": 3, "merged_at": "x", "body": "Tickets: #11", "head": {"sha": "h3"}}]
            if path.startswith("repos/o/r/commits/c2/pulls"):
                return [{"number": 3, "merged_at": "x", "body": "", "head": {"sha": "h3"}},
                        {"number": 4, "merged_at": None, "body": "", "head": {"sha": "h4"}},
                        {"number": 7, "merged_at": "x", "body": "", "head": {"sha": "h7"}}]
            if "check-runs" in path:
                return {"check_runs": [{"conclusion": "success"}]} if "/h3/" in path else {"check_runs": []}
            raise AssertionError(path)

        with mock.patch.object(lib, "gh", fake_gh):
            prs, tickets, truncated = dod_prepare.release_evidence("o/r", 7, "t", "staging", [("o/r", 5)])
        self.assertEqual([p["number"] for p in prs], [3])
        self.assertEqual(prs[0]["ai_review"], "success")
        self.assertEqual(tickets, [("o/r", 5), ("o/r", 11)])
        self.assertFalse(truncated)


    def test_release_since_skips_older_prs_and_their_tickets(self):
        def fake_gh(path, token=None, **kw):
            if "/pulls/7/commits" in path:
                return [{"sha": "c1"}, {"sha": "c2"}]
            if path.startswith("repos/o/r/commits/c1/pulls"):
                return [{"number": 3, "merged_at": "2026-12-14T21:29:09Z", "body": "Tickets: #11", "head": {"sha": "h3"}}]
            if path.startswith("repos/o/r/commits/c2/pulls"):
                return [{"number": 4, "merged_at": "2026-12-16T19:21:54Z", "body": "Tickets: #12", "head": {"sha": "h4"}}]
            if "check-runs" in path:
                self.assertNotIn("/h3/", path)
                return {"check_runs": []}
            raise AssertionError(path)

        since = dod_prepare.parse_time("2026-12-16T19:00:00Z")
        with mock.patch.object(lib, "gh", fake_gh):
            prs, tickets, _ = dod_prepare.release_evidence("o/r", 7, "t", "staging", [], since=since)
        self.assertTrue(prs[0]["before_since"])
        self.assertEqual(prs[1]["ai_review"], "missing")
        self.assertEqual(tickets, [("o/r", 12)])
        problems = dod_prepare.release_problems(prs)
        self.assertEqual(len(problems), 1)
        self.assertIn("#4", problems[0])
        self.assertNotIn("#3", problems[0])

    def test_parse_time(self):
        self.assertIsNotNone(dod_prepare.parse_time("2026-12-16T19:00:00Z"))
        self.assertIsNotNone(dod_prepare.parse_time("2026-12-16T13:00:00-06:00"))
        self.assertIsNone(dod_prepare.parse_time("2026-12-16"))
        self.assertIsNone(dod_prepare.parse_time("yesterday"))


    def run_release_main(self, since_text):
        seen = {}

        def fake_evidence(repo, pr_number, token, release_from, refs, since=None):
            seen["since"] = since
            return [], refs, False

        with tempfile.TemporaryDirectory() as out, mock.patch.dict(os.environ, {
            "REPO": "o/r", "PR_NUMBER": "7", "OUT": out, "GH_TOKEN": "t", "TICKET_TOKEN": "t",
            "IS_RELEASE": "true", "RELEASE_FROM": "staging", "RELEASE_SINCE": since_text,
        }), mock.patch.object(lib, "fetch_pr_material", lambda *a, **k: ({"body": ""}, None)), \
                mock.patch.object(lib, "set_output", lambda *a, **k: None), \
                mock.patch.object(dod_prepare, "release_evidence", fake_evidence):
            dod_prepare.main()
            problems = lib.read_json(os.path.join(out, "problems.json"), [])
        return seen["since"], problems

    def test_release_since_env_reaches_release_evidence(self):
        since, problems = self.run_release_main("2026-12-16T19:00:00Z")
        self.assertEqual(since, dod_prepare.parse_time("2026-12-16T19:00:00Z"))
        self.assertEqual(problems, [])

    def test_malformed_release_since_blocks_and_checks_every_pr(self):
        since, problems = self.run_release_main("2026-12-16")
        self.assertIsNone(since)
        self.assertEqual(len(problems), 1)
        self.assertIn("release-since", problems[0])


class Sanitize(unittest.TestCase):
    def test_mentions_html_and_secrets(self):
        out = lib.sanitize("hi @bob <b>x</b> ghp_" + "a" * 30)
        self.assertNotIn("@bob", out)
        self.assertNotIn("<b>", out)
        self.assertIn("redacted secret", out)

    def test_code_spans_are_left_literal(self):
        out = lib.sanitize("use `vi.fn<(v: boolean) => void>()` or <b>x</b> and `@team`", spans=True)
        self.assertIn("`vi.fn<(v: boolean) => void>()`", out)
        self.assertIn("`@team`", out)
        self.assertNotIn("<b>", out)
        self.assertIn("&lt;b&gt;", out)

    def test_unmatched_backtick_does_not_shield_html(self):
        out = lib.sanitize("a ` <script>x</script> @bob", spans=True)
        self.assertNotIn("<script>", out)
        self.assertNotIn("@bob", out)

    def test_double_backtick_span(self):
        out = lib.sanitize("see ``a ` <b> c`` then <i>", spans=True)
        self.assertIn("``a ` <b> c``", out)
        self.assertNotIn("<i>", out)

    def test_escaped_backtick_turns_span_detection_off(self):
        for text in ("\\`<img src=x onerror=1>\\`", "a\\`@bob\\`", "`ok` then \\`<b>\\`"):
            out = lib.sanitize(text, spans=True)
            self.assertNotIn("<img", out, text)
            self.assertNotIn("<b>", out, text)
            self.assertNotIn("@bob", out, text)

    def test_text_the_caller_wraps_in_backticks_is_fully_escaped(self):
        out = lib.sanitize("x` <img src=x> `", spans=False)
        self.assertNotIn("<img", out)
        self.assertEqual(lib.sanitize("`a<b`", spans=False), "'a&lt;b'")

    def test_unmatched_backticks_cannot_pair_with_the_callers_text(self):
        # `ref` then `evidence` on one line (the DoD conflicts list), and a path then a finding.
        ref, evidence = lib.sanitize("see ``", spans=True), lib.sanitize("``x<img src=x>``", spans=True)
        self.assertNotIn("`", ref)
        line = f"- `t`: {ref}. {evidence}"
        self.assertEqual([seg for code, seg in lib.split_code_spans(line) if not code and "<" in seg], [])
        where = f"`{lib.sanitize('x`', 200, spans=False)}` "
        line = where + lib.sanitize("``<img src=x>``", spans=True)
        self.assertEqual([seg for code, seg in lib.split_code_spans(line) if not code and "<" in seg], [])

    def test_default_is_safe_inside_the_callers_backticks(self):
        # A Tickets: token is wrapped in backticks by the caller; its own backticks must not pair.
        for token in ("a`<img/src=x/onerror=1>`b", "a`@bob`b"):
            refs, problems, found = lib.parse_tickets(f"Tickets: {token}\n", "o/r")
            for line in problems + [lib.sanitize(p, 400, spans=True) for p in problems]:
                plain = "".join(seg for code, seg in lib.split_code_spans(line) if not code)
                self.assertNotIn("<img", plain, line)
                self.assertNotIn("@bob", plain, line)
        self.assertNotIn("`", lib.sanitize("use `x`"))

    def test_truncation_cannot_open_a_code_span(self):
        # The closing backtick is cut off, so <b> is no longer inside a code span.
        out = lib.sanitize("`ab <b>cd</b> " + "x" * 30 + "`", 20, spans=True)
        self.assertNotIn("<b>", out)
        self.assertIn("&lt;b&gt;", out)
        self.assertTrue(out.endswith("\u2026"))

    def test_models(self):
        self.assertEqual(lib.resolve_model("sonnet"), "claude-sonnet-5-5")
        self.assertEqual(lib.resolve_model("claude-haiku-5-5"), "claude-haiku-5-5")
        for bad in ("opus", "claude-opus-5-5", "gpt-4", "", "claude-sonnet-5-5 --x"):
            with self.assertRaises(ValueError):
                lib.resolve_model(bad)


class GuardTests(unittest.TestCase):
    TEXT = "The importer must reject files larger than ten megabytes and report the failing row number to the coach."

    def test_quote_is_redacted(self):
        guard = lib.Guard([self.TEXT])
        self.assertIn("redacted", guard.clean("Evidence: the importer must reject files larger than ten megabytes ok"))
        self.assertEqual(guard.redactions, 1)

    def test_code_evidence_passes(self):
        guard = lib.Guard([self.TEXT])
        self.assertEqual(guard.clean("src/importer/validate.ts rejects oversize uploads"), "src/importer/validate.ts rejects oversize uploads")
        self.assertEqual(guard.redactions, 0)

    def test_no_texts_no_guard(self):
        self.assertEqual(lib.Guard([]).clean("anything goes"), "anything goes")


GATE_BASE = dict(EVENT_NAME="pull_request", ACTION="opened", DRAFT="false", BASE_REF="staging", HEAD_REF="feat/x",
                 HEAD_REPO="o/r", BASE_REPO="o/r", BODY="", CHANGES_BODY="false", CHANGES_BASE="false",
                 REQUIRED_BASES="main,staging", REVIEWERS="[]", RELEASE_FROM="staging", RELEASE_TO="main",
                 HAS_OAUTH="true", HAS_DOPPLER="true")


def run_gate(**over):
    env = dict(GATE_BASE, **over)
    outputs = {}
    with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(lib, "set_output", lambda k, v: outputs.__setitem__(k, v)):
        gate.main()
    return outputs


class GateTests(unittest.TestCase):
    def test_required_base_runs_and_ignores_skip_line(self):
        out = run_gate(BODY="AI review skipped: because")
        self.assertEqual((out["run"], out["kind"]), ("true", "run"))

    def test_other_base_runs_by_default(self):
        self.assertEqual(run_gate(BASE_REF="development")["run"], "true")

    def test_other_base_skip_line(self):
        out = run_gate(BASE_REF="development", BODY="text\nAI review skipped: docs only @bob\n")
        self.assertEqual((out["run"], out["kind"]), ("false", "rule"))
        self.assertIn("docs only", out["reason"])
        self.assertNotIn("@bob", out["reason"])

    def test_placeholder_skip_line_does_not_skip(self):
        self.assertEqual(run_gate(BASE_REF="development", BODY="AI review skipped: <reason>")["run"], "true")

    def test_draft(self):
        out = run_gate(DRAFT="true")
        self.assertEqual((out["run"], out["kind"]), ("false", "draft"))

    def test_draft_beats_skip_and_required(self):
        self.assertEqual(run_gate(DRAFT="true", BASE_REF="main")["kind"], "draft")

    def test_title_only_edit_is_noop(self):
        self.assertEqual(run_gate(ACTION="edited")["kind"], "noop")
        self.assertEqual(run_gate(ACTION="edited", CHANGES_BODY="true")["kind"], "run")
        self.assertEqual(run_gate(ACTION="edited", CHANGES_BASE="true")["kind"], "run")

    def test_fork_or_missing_secrets(self):
        self.assertEqual(run_gate(HEAD_REPO="x/r")["kind"], "nosecrets")
        self.assertEqual(run_gate(HAS_DOPPLER="false")["kind"], "nosecrets")

    def test_release_detection(self):
        self.assertEqual(run_gate(BASE_REF="main", HEAD_REF="staging")["is_release"], "true")
        self.assertEqual(run_gate(BASE_REF="main", HEAD_REF="feat")["is_release"], "false")
        self.assertEqual(run_gate(BASE_REF="staging", HEAD_REF="staging")["is_release"], "false")

    def test_not_a_pull_request(self):
        with self.assertRaises(SystemExit):
            run_gate(EVENT_NAME="issues")

    def test_reviewers_validated(self):
        ok = run_gate(REVIEWERS=json.dumps([{"name": "tests", "agent-file": ".claude/agents/r.md", "model": "haiku", "paths": ["src/**"]}]))
        self.assertEqual(json.loads(ok["reviewers"])[0]["model"], "claude-haiku-5-5")
        for bad in ('[{"name":"a","agent-file":"x.md","model":"opus"}]', '[{"name":"A b","agent-file":"x.md"}]',
                    '[{"name":"a","agent-file":"../x.md"}]', '[{"name":"a","agent-file":"/x.md"}]', '{"a":1}', 'nope',
                    '[{"name":"a","agent-file":"x"},{"name":"a","agent-file":"y"}]'):
            with self.assertRaises(SystemExit, msg=bad):
                run_gate(REVIEWERS=bad)

    def test_reviewer_advisory_flag(self):
        base = {"name": "tests", "agent-file": ".claude/agents/r.md"}
        out = json.loads(run_gate(REVIEWERS=json.dumps([base]))["reviewers"])[0]
        self.assertFalse(out["advisory"])
        out = json.loads(run_gate(REVIEWERS=json.dumps([dict(base, advisory=True)]))["reviewers"])[0]
        self.assertTrue(out["advisory"])
        for bad in ("yes", "true", 1):
            with self.assertRaises(SystemExit, msg=repr(bad)):
                run_gate(REVIEWERS=json.dumps([dict(base, advisory=bad)]))


class ReviewEvaluateAdvisory(unittest.TestCase):
    def run_eval(self, advisory, verdict, authority=None):
        reviewer = {"name": "tests", "model": "claude-sonnet-5-5", "advisory": advisory}
        comments = []
        with tempfile.TemporaryDirectory() as out, mock.patch.dict(os.environ, {
            "REVIEWER": json.dumps(reviewer), "OUT": out, "REPO": "o/r", "PR_NUMBER": "7",
            "HEAD_SHA": "abcdef0", "EXEC_FILE": "x", "SKIP_REASON": "",
        }), mock.patch.object(lib, "structured_output_from_execution_file", lambda *_: verdict), \
                mock.patch.object(lib, "upsert_comment", lambda repo, pr, key, body, **k: comments.append(body)), \
                mock.patch.object(lib, "annotate", lambda *a, **k: None), \
                mock.patch.object(lib, "append_step_summary", lambda *a, **k: None):
            if authority is not None:
                lib.write_json(os.path.join(out, "authority.json"), authority)
            try:
                review_evaluate.main()
                exited = False
            except SystemExit:
                exited = True
            result = lib.read_json(os.path.join(out, "result.json"), {})
        return exited, result, comments

    def test_blocking_finding_fails_only_when_not_advisory(self):
        verdict = {"summary": "s", "findings": [{"severity": "blocking", "text": "bad"}]}
        exited, result, comments = self.run_eval(False, verdict)
        self.assertTrue(exited)
        self.assertEqual(result["result"], "fail")
        exited, result, comments = self.run_eval(True, verdict)
        self.assertFalse(exited)
        self.assertEqual(result["result"], "fail")
        self.assertIn("Advisory", comments[0])

    def test_missing_verdict_does_not_fail_advisory(self):
        exited, result, _ = self.run_eval(True, None)
        self.assertFalse(exited)
        self.assertEqual(result["result"], "error")
        exited, _, _ = self.run_eval(False, None)
        self.assertTrue(exited)


def needs(kind="run", reason="", dod_result=None, dod_job="success", gate_result="success", detail="0 blocking"):
    data = {"gate": {"result": gate_result, "outputs": {"kind": kind, "reason": reason}}}
    if dod_result is not None or dod_job != "success":
        data["definition-of-done"] = {"result": dod_job, "outputs": {"result": dod_result or "", "detail": detail}}
    return data


class ReviewAuthority(unittest.TestCase):
    def test_unread_matches_by_suffix_and_keeps_dot_folders(self):
        authority = ["documentation/TESTING_STANDARDS.md", ".claude/skills/write-hexagon-test/SKILL.md", "src/B.md"]
        read = ["/home/runner/work/r/r/documentation/TESTING_STANDARDS.md", "./.claude/skills/write-hexagon-test/SKILL.md"]
        self.assertEqual(review_evaluate.unread_authority(authority, read), ["src/B.md"])

    def test_comment_names_unread_authority(self):
        verdict = {"summary": "s", "findings": [], "read": ["documentation/A.md"]}
        _, _, comments = ReviewEvaluateAdvisory().run_eval(True, verdict, ["documentation/A.md", "documentation/B.md"])
        self.assertIn("did not report reading `documentation/B.md`", comments[0])
        self.assertNotIn("`documentation/A.md`", comments[0])

    def test_no_note_when_all_read(self):
        verdict = {"summary": "s", "findings": [], "read": ["documentation/A.md"]}
        _, _, comments = ReviewEvaluateAdvisory().run_eval(True, verdict, ["documentation/A.md"])
        self.assertNotIn("did not report reading", comments[0])


class PromptLimits(unittest.TestCase):
    """The prompts must state the same limits the scripts cut at."""

    def read(self, name):
        with open(os.path.join(HERE, "..", "prompts", name), encoding="utf-8") as fh:
            return fh.read()

    def test_reviewer_prompt_states_limits(self):
        text = self.read("reviewer.md")
        self.assertIn(f"at most {lib.REVIEW_LIMITS['summary']} characters", text)
        self.assertIn(f"at most {lib.REVIEW_LIMITS['finding']} characters", text)

    def test_dod_prompt_states_limits(self):
        text = self.read("definition-of-done.md")
        for value in lib.DOD_LIMITS.values():
            self.assertIn(f"at most {value}", text)

    def test_schemas_are_shell_safe(self):
        # The workflow passes each schema inside single quotes.
        for name in ("reviewer.json", "definition-of-done.json"):
            with open(os.path.join(HERE, "..", "schemas", name), encoding="utf-8") as fh:
                self.assertNotIn("'", fh.read(), name)


class SummaryTests(unittest.TestCase):
    def test_pass_empty_reviewers(self):
        self.assertEqual(summary.decide(needs(dod_result="pass"), [], {})[0], "success")

    def test_warning_still_passes(self):
        c, _, lines = summary.decide(needs(dod_result="warn"), [], {})
        self.assertEqual(c, "success")
        self.assertIn("Tickets", lines[0])

    def test_dod_fail(self):
        reviewers = [{"name": "tests"}]
        c, _, lines = summary.decide(needs(dod_result="fail", dod_job="failure"), reviewers, {})
        self.assertEqual(c, "failure")
        self.assertIn("not run: definition of done failed", lines[1])

    def test_dod_crashed(self):
        self.assertEqual(summary.decide(needs(dod_result="", dod_job="failure"), [], {})[0], "failure")

    def test_draft_and_rule_are_neutral(self):
        c, _, lines = summary.decide(needs(kind="draft", reason="Draft pull request."), [], {})
        self.assertEqual(c, "neutral")
        c, _, lines = summary.decide(needs(kind="rule", reason="docs only"), [], {})
        self.assertEqual(c, "neutral")
        self.assertIn("docs only", lines[0])

    def test_noop_reports_nothing(self):
        self.assertIsNone(summary.decide(needs(kind="noop"), [], {}))

    def test_gate_failure(self):
        self.assertEqual(summary.decide(needs(gate_result="failure"), [], {})[0], "failure")

    def test_reviews(self):
        reviewers = [{"name": "a"}, {"name": "b"}, {"name": "c"}]
        res = {"a": {"result": "pass", "detail": "x"}, "b": {"result": "skipped", "detail": "not run: no paths"}}
        c, _, lines = summary.decide(needs(dod_result="pass"), reviewers, res)
        self.assertEqual(c, "failure")  # c produced nothing
        self.assertIn("no result", lines[3])
        res["c"] = {"result": "pass", "detail": ""}
        self.assertEqual(summary.decide(needs(dod_result="pass"), reviewers, res)[0], "success")
        res["c"] = {"result": "fail", "detail": "1 blocking"}
        self.assertEqual(summary.decide(needs(dod_result="pass"), reviewers, res)[0], "failure")

    def test_advisory_reviews_never_fail(self):
        reviewers = [{"name": "a"}, {"name": "b", "advisory": True}, {"name": "c", "advisory": True}]
        res = {"a": {"result": "pass", "detail": ""}, "b": {"result": "fail", "detail": "2 blocking, 0 other"}}
        c, _, lines = summary.decide(needs(dod_result="pass"), reviewers, res)
        self.assertEqual(c, "success")  # b failed and c produced nothing, both advisory
        self.assertIn("advisory, does not block", lines[2])
        self.assertIn("advisory, does not block", lines[3])
        reviewers[0]["advisory"] = False
        res["a"] = {"result": "fail", "detail": "1 blocking"}
        self.assertEqual(summary.decide(needs(dod_result="pass"), reviewers, res)[0], "failure")


class Globs(unittest.TestCase):
    def test_globs(self):
        m = review_prepare.matches_any
        self.assertTrue(m("src/hexagon/a/b.ts", ["src/hexagon/**"]))
        self.assertTrue(m("src/a.ts", ["src/**/*.ts"]))
        self.assertFalse(m("src/a/b.js", ["src/**/*.ts"]))
        self.assertFalse(m("lib/a.ts", ["src/**"]))
        self.assertTrue(m("README.md", ["*.md"]))
        self.assertFalse(m("docs/README.md", ["*.md"]))

    def test_frontmatter(self):
        self.assertEqual(review_prepare.strip_frontmatter("---\nname: x\n---\nBody"), "Body")
        self.assertEqual(review_prepare.strip_frontmatter("Body"), "Body")

    def test_authority_docs_resolve_relative_to_the_agent_file(self):
        text = (
            "- [`TESTING_STANDARDS.md`](../../documentation/TESTING_STANDARDS.md): policy\n"
            "- [rules](../../src/hexagon/testing/BOUNDARIES.md#what-test-and-mock-files-may-import)\n"
            "- [skill](../skills/write-hexagon-test/SKILL.md) and [again](../../documentation/TESTING_STANDARDS.md)\n"
            "- [web](https://example.com/x.md), [outside](../../../other/X.md), [code](../../src/a.ts)\n"
            "- ![img](../../docs/pic.md), [gone](../../documentation/DELETED.md)\n"
            "```\n[fenced](../../documentation/FENCED.md)\n```\n"
        )
        with tempfile.TemporaryDirectory() as root:
            for rel in ("documentation/TESTING_STANDARDS.md", "src/hexagon/testing/BOUNDARIES.md",
                        ".claude/skills/write-hexagon-test/SKILL.md", "docs/pic.md", "documentation/FENCED.md"):
                os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
                open(os.path.join(root, rel), "w").close()
            docs = review_prepare.authority_docs(text, ".claude/agents/review-tests.md", root=root)
        self.assertEqual(
            docs,
            [
                "documentation/TESTING_STANDARDS.md",
                "src/hexagon/testing/BOUNDARIES.md",
                ".claude/skills/write-hexagon-test/SKILL.md",
            ],
        )


class GuardGaps(unittest.TestCase):
    def test_five_word_quote_is_caught(self):
        g = lib.Guard(["Coaches can export the weekly report as CSV when needed"])
        self.assertIn("redacted", g.clean("it lets coaches can export the weekly report quickly"))

    def test_short_whole_line_is_caught(self):
        g = lib.Guard(["## Goal\n- [ ] Export weekly report\n- [x] Hide empty rows"])
        self.assertIn("redacted", g.clean("The diff does export weekly report in a new hook"))
        self.assertIn("redacted", g.clean("hide empty rows is done"))

    def test_paths_and_refs_do_not_cause_false_redactions(self):
        g = lib.Guard(["See src/hexagon/application/units/Foo/useFoo.ts and LearnCraft-Spanish/lcs-ops#26 for context here"])
        text = "src/hexagon/application/units/Foo/useFoo.ts changed; LearnCraft-Spanish/lcs-ops#26 is the master"
        self.assertEqual(g.clean(text), text)

    def test_ref_parsing_rejects_dot_segments(self):
        self.assertEqual(lib.parse_tickets("Tickets: ./..#3", "o/r")[0], [])
        self.assertEqual(lib.parse_tickets("Tickets: o/.github#3", "o/r")[0], [("o/.github", 3)])


class Evaluate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(os.path.join(self.out, "tickets"))
        text = "# Ticket\nThe importer must reject files larger than ten megabytes and report the failing row number."
        with open(os.path.join(self.out, "tickets", "t.md"), "w") as fh:
            fh.write(text)
        os.makedirs(os.path.join(self.out, "guard"))
        with open(os.path.join(self.out, "guard", "t.txt"), "w") as fh:
            fh.write(text)
        lib.write_json(os.path.join(self.out, "criteria.json"), [
            {"ticket": "o/lcs-ops#2", "file": "tickets/t.md", "guard_file": "guard/t.txt", "repo_private": True,
             "criteria": [{"number": 1, "checked": False, "text": "a"}, {"number": 2, "checked": False, "text": "b"}]}])
        lib.write_json(os.path.join(self.out, "mode.json"), {"mode": "tickets"})
        lib.write_json(os.path.join(self.out, "problems.json"), [])
        self.posted = []

    def run_eval(self, result, caller_private="false", mode=None):
        exec_file = os.path.join(self.tmp, "exec.json")
        with open(exec_file, "w") as fh:
            json.dump([{"type": "system"}, {"type": "result", "structured_output": result}] if result is not None else [], fh)
        if mode:
            lib.write_json(os.path.join(self.out, "mode.json"), {"mode": mode})
        outputs = {}
        env = dict(REPO="o/r", PR_NUMBER="5", HEAD_SHA="abcdef1234", OUT=self.out, EXEC_FILE=exec_file, MODEL="m", CALLER_PRIVATE=caller_private)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(lib, "set_output", lambda k, v: outputs.__setitem__(k, v)), \
                mock.patch.object(lib, "upsert_comment", lambda repo, pr, marker, body, token=None: self.posted.append(body) or "url"):
            try:
                dod_evaluate.main()
                code = 0
            except SystemExit as exc:
                code = exc.code
        return outputs, code

    def set_ci(self, checks, text="Related tests and validate:ai pass", mode="tickets", checked=False):
        lib.write_json(os.path.join(self.out, "mode.json"), {"mode": mode, "ci_checks": checks})
        lib.write_json(os.path.join(self.out, "criteria.json"), [
            {"ticket": "o/lcs-ops#2", "file": "tickets/t.md", "guard_file": "guard/t.txt", "repo_private": True,
             "criteria": [{"number": 1, "checked": False, "text": "a"}, {"number": 2, "checked": checked, "text": text}]}])

    def ci_result(self, check="test", evidence="n/a"):
        result = self.good()
        result["criteria"][1] = {"ticket": "o/lcs-ops#2", "number": 2, "verdict": "ci", "ci_check": check, "evidence": evidence}
        return result

    def test_ci_verdict_on_a_criterion_that_is_not_about_passing_is_human(self):
        self.set_ci(["test"], text="Add tests for the empty-list case")
        outputs, _ = self.run_eval(self.ci_result())
        self.assertIn("1 for a human, 0 covered by CI", outputs["detail"])

    def test_ci_verdict_drops_model_evidence(self):
        self.set_ci(["test"])
        outputs, _ = self.run_eval(self.ci_result(evidence="@someone see <b>this</b>"))
        self.assertIn("1 covered by CI", outputs["detail"])
        self.assertNotIn("someone", self.posted[-1])

    def test_release_unticked_staging_item_blocks_even_as_ci(self):
        self.set_ci(["test"], text="Verified in staging that tests pass", mode="release")
        outputs, code = self.run_eval(self.ci_result())
        self.assertEqual(outputs["result"], "fail")

    def test_ci_verdict_with_a_named_check_is_covered_not_human(self):
        self.set_ci(["test", "lint"])
        outputs, code = self.run_eval(self.ci_result(check="Test"))
        self.assertEqual(code, 0)
        self.assertEqual(outputs["result"], "pass")
        self.assertIn("0 for a human, 1 covered by CI", outputs["detail"])
        self.assertIn("Covered by a required CI check", self.posted[-1])
        self.assertIn("the required `test` check", self.posted[-1])

    def test_ci_verdict_with_an_unknown_check_falls_back_to_human(self):
        self.set_ci(["test"])
        outputs, code = self.run_eval(self.ci_result(check="deploy"))
        self.assertEqual(outputs["result"], "pass")
        self.assertIn("1 for a human, 0 covered by CI", outputs["detail"])
        self.assertIn("needs a manual check", self.posted[-1])

    def test_ci_verdict_without_ci_checks_falls_back_to_human(self):
        self.set_ci([])
        outputs, _ = self.run_eval(self.ci_result())
        self.assertIn("1 for a human, 0 covered by CI", outputs["detail"])

    def test_parse_ci_checks(self):
        self.assertEqual(dod_prepare.parse_ci_checks(" test, lint ,test,,bad`name, Lockfile guard"),
                         ["test", "lint", "Lockfile guard"])
        self.assertEqual(dod_prepare.parse_ci_checks(""), [])

    def good(self, **kw):
        base = {"decision": "pass", "summary": "ok", "criteria": [
            {"ticket": "o/lcs-ops#2", "number": 1, "verdict": "met", "evidence": "src/a.ts handles it"},
            {"ticket": "o/lcs-ops#2", "number": 2, "verdict": "human", "evidence": "verified after deploy"}],
            "decision_conflicts": [], "blocking_issues": [], "suggestions": [], "out_of_scope": []}
        base.update(kw)
        return base

    def test_human_wording_is_fixed(self):
        r = self.good()
        r["criteria"][1].update(evidence="the importer must reject files larger than whatever", human_reason="after_merge")
        self.run_eval(r, caller_private="true")
        self.assertIn("happens after merge", self.posted[0])
        self.assertNotIn("whatever", self.posted[0])

    def test_judgement_call_is_listed_for_a_human_and_does_not_block(self):
        r = self.good()
        r["criteria"][1].update(verdict="human", evidence="n/a", human_reason="judgement")
        r["suggestions"] = ["`src/a.test.tsx:12` asserts an inline width; a human should decide."]
        self.run_eval(r, caller_private="true")
        self.assertIn("a judgement call for a human", self.posted[0])
        self.assertIn("src/a.test.tsx:12", self.posted[0])
        self.assertNotIn("Failed", self.posted[0])

    def test_pass_lists_human_items(self):
        out, code = self.run_eval(self.good())
        self.assertEqual((out["result"], code), ("pass", 0))
        self.assertIn("criterion 2", self.posted[0])
        self.assertIn("Listed, not blocking", self.posted[0])

    def test_not_met_blocks(self):
        r = self.good()
        r["criteria"][0]["verdict"] = "not_met"
        out, code = self.run_eval(r)
        self.assertEqual((out["result"], code), ("fail", 1))

    def test_missing_criterion_blocks(self):
        r = self.good()
        r["criteria"].pop()
        self.assertEqual(self.run_eval(r)[0]["result"], "fail")

    def test_conflict_and_blocking_issue(self):
        out, _ = self.run_eval(self.good(decision_conflicts=[{"ticket": "o/lcs-ops#2", "ref": "decision about X", "evidence": "changes X"}]))
        self.assertEqual(out["result"], "fail")
        out, _ = self.run_eval(self.good(blocking_issues=["does not touch Y"]))
        self.assertEqual(out["result"], "fail")

    def test_model_fail_without_reason_still_fails(self):
        self.assertEqual(self.run_eval(self.good(decision="fail"))[0]["result"], "fail")

    def test_no_output_is_error(self):
        out, code = self.run_eval(None)
        self.assertEqual((out["result"], code), ("error", 1))

    def test_no_ticket_warns_but_passes(self):
        lib.write_json(os.path.join(self.out, "criteria.json"), [])
        out, code = self.run_eval(self.good(criteria=[]), mode="no-tickets")
        self.assertEqual((out["result"], code), ("warn", 0))
        self.assertIn("No `Tickets:` line", self.posted[0])

    def test_public_repo_redacts_quotes(self):
        r = self.good()
        r["criteria"][0]["evidence"] = "It says the importer must reject files larger than ten megabytes"
        self.run_eval(r, caller_private="false")
        self.assertNotIn("ten megabytes", self.posted[0])
        self.assertIn("redacted", self.posted[0])

    def test_private_repo_not_redacted(self):
        r = self.good()
        r["criteria"][0]["evidence"] = "It says the importer must reject files larger than ten megabytes"
        self.run_eval(r, caller_private="true")
        self.assertIn("ten megabytes", self.posted[0])

    def test_conflict_ticket_name_is_canonical(self):
        out, _ = self.run_eval(self.good(decision_conflicts=[{"ticket": "hello @bob <b>", "ref": "decision about X", "evidence": "e"}]))
        self.assertNotIn("@bob", self.posted[0])
        self.assertIn("unknown ticket", self.posted[0])
        self.run_eval(self.good(decision_conflicts=[{"ticket": "O/LCS-OPS#2", "ref": "r", "evidence": "e"}]))
        self.assertIn("`o/lcs-ops#2`", self.posted[1])

    def test_human_reason_list_does_not_crash(self):
        r = self.good()
        r["criteria"][1]["human_reason"] = ["x"]
        self.assertEqual(self.run_eval(r)[1], 0)

    def test_ticket_without_checklist_gets_a_suggestion(self):
        lib.write_json(os.path.join(self.out, "criteria.json"), [
            {"ticket": "o/lcs-ops#2", "file": "tickets/t.md", "guard_file": "guard/t.txt", "repo_private": True, "criteria": []}])
        out, code = self.run_eval(self.good(criteria=[]), caller_private="true")
        self.assertEqual((out["result"], code), ("pass", 0))
        self.assertIn("no `## Acceptance criteria`", self.posted[0])

    def set_release(self, texts):
        lib.write_json(os.path.join(self.out, "criteria.json"), [
            {"ticket": "o/lcs-ops#2", "file": "tickets/t.md", "guard_file": "guard/t.txt", "repo_private": True,
             "criteria": [{"number": i + 1, "checked": c, "text": t} for i, (c, t) in enumerate(texts)]}])
        lib.write_json(os.path.join(self.out, "mode.json"), {"mode": "release"})

    def crit(self, *verdicts):
        return self.good(criteria=[{"ticket": "o/lcs-ops#2", "number": i + 1, "verdict": v, "evidence": "e"} for i, v in enumerate(verdicts)])

    def test_release_unticked_staging_verification_blocks_even_if_model_says_met(self):
        self.set_release([(False, "Verified in staging with a real account"), (True, "Blake merges it")])
        out, code = self.run_eval(self.crit("met", "human"), caller_private="true")
        self.assertEqual((out["result"], code), ("fail", 1))

    def test_release_ticked_is_met_even_if_model_says_not_met(self):
        self.set_release([(True, "Verified in staging with a real account")])
        self.assertEqual(self.run_eval(self.crit("not_met"), caller_private="true")[0]["result"], "pass")

    def test_release_unticked_other_item_is_not_met_only_if_model_blocks(self):
        self.set_release([(False, "PR to staging open"), (False, "Docs updated")])
        self.assertEqual(self.run_eval(self.crit("met", "human"), caller_private="true")[0]["result"], "pass")
        self.assertEqual(self.run_eval(self.crit("human", "not_met"), caller_private="true")[0]["result"], "fail")

    def test_release_regex(self):
        rx = dod_evaluate.STAGING_VERIFICATION_RE
        for yes in ("Verified in staging", "QA'd in staging", "Manually QA on stage", "confirm it works in production", "Staging smoke test passes"):
            self.assertTrue(rx.search(yes), yes)
        for no in ("latest production config", "alive check", "PR to staging open", "Blake merges it", "Docs updated"):
            self.assertFalse(rx.search(no), no)

    def test_ticket_line_starting_like_a_header_is_still_guarded(self):
        with open(os.path.join(self.out, "guard", "t.txt"), "w") as fh:
            fh.write("State: the nightly importer must reject malformed uploads outright")
        r = self.good()
        r["criteria"][0]["evidence"] = "the nightly importer must reject malformed uploads"
        self.run_eval(r, caller_private="false")
        self.assertIn("redacted", self.posted[0])

    def test_mechanical_problems_block(self):
        lib.write_json(os.path.join(self.out, "problems.json"), ["Ticket `o/x#9` could not be read (404)."])
        self.assertEqual(self.run_eval(self.good())[0]["result"], "fail")


if __name__ == "__main__":
    unittest.main()
