# LearnCraft-Spanish/.github

Shared GitHub Actions workflows for the LearnCraft-Spanish org, starting with the AI PR review pipeline.

This repo is public. It holds workflow files and prompts only: no secrets, tokens or private data. Each repo that uses a workflow passes its secrets in when the workflow runs.

## AI review pipeline

`.github/workflows/ai-review.yml` is a reusable workflow (`on: workflow_call`).

```
gate ─► definition-of-done (Sonnet) ─► reviews (matrix over `reviewers`, may be empty) ─► ai-review
                                                                                           └ publishes the check "AI Review"
```

- **gate** decides whether the review runs (below). It never calls GitHub or a model.
- **definition-of-done** reads the tickets named in the PR body and checks the PR against them.
- **reviews** runs one focused review per entry of the `reviewers` input, only if definition of done passed. With an empty list the job is skipped and nothing else changes.
- **ai-review** is the one check a repo requires. It always runs (unless the run was cancelled) and decides on its own, because GitHub treats a _skipped_ required check as passing.

### Plug a repo in

Add `.github/workflows/ai-review.yml` to the calling repo:

```yaml
name: AI Review

on:
  pull_request:
    # `edited` because the `Tickets:` and skip lines live in the PR body.
    types: [opened, reopened, synchronize, ready_for_review, edited]

# One run per PR; a new push cancels the old run. A title-only edit never cancels a running review.
concurrency:
  group: ai-review-${{ github.event.pull_request.number }}
  cancel-in-progress: ${{ !(github.event.action == 'edited' && !github.event.changes.body && !github.event.changes.base) }}

permissions:
  contents: read
  pull-requests: write
  checks: write

jobs:
  ai-review:
    uses: LearnCraft-Spanish/.github/.github/workflows/ai-review.yml@main
    with:
      reviewers: '[]'
    secrets:
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
      DOPPLER_TOKEN: ${{ secrets.DOPPLER_TOKEN }}
```

Then, in the repo's settings, require the status check named **`AI Review`** on the protected branches. Use that exact name. It is a check run the pipeline creates itself, so it does not depend on what the calling job is called.

The calling repo needs:

- secrets `CLAUDE_CODE_OAUTH_TOKEN` and `DOPPLER_TOKEN`; the Doppler config behind `DOPPLER_TOKEN` must hold `LCS_ISSUES_READ_TOKEN`;
- the `concurrency` block above (a reusable workflow cannot cancel the run that calls it, so a caller that leaves it out never cancels older runs);
- a PR template that starts with `Tickets: #`.

### Inputs and secrets

| Name                                  | Kind   | Default        | Meaning                                                                                                                                     |
| ------------------------------------- | ------ | -------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `required-bases`                      | input  | `main,staging` | Base branches that are always reviewed. A skip line is ignored there.                                                                       |
| `reviewers`                           | input  | `[]`           | JSON list for the focused reviews: `{"name", "agent-file", "model", "paths"}`. See below.                                                   |
| `release-from` / `release-to`         | input  | `staging` / `main` | Head and base branch of a release PR.                                                                                                   |
| `ci-checks`                           | input  | empty          | Comma-separated names of the CI checks branch protection requires. A criterion one of them fully verifies ("tests pass") is shown as covered by that check, not as needing a human. |
| `release-since`                       | input  | empty          | ISO 8601 time with a timezone. On a release PR, PRs merged before it need no `AI Review` result. Set it to when the repo started calling this pipeline. |
| `CLAUDE_CODE_OAUTH_TOKEN`             | secret |                | Claude Code OAuth token.                                                                                                                    |
| `DOPPLER_TOKEN`                       | secret |                | Doppler service token. The workflow fetches `LCS_ISSUES_READ_TOKEN` (a fine-grained, read-only Issues token) with it at run time and masks it. |

### Gate rules

| PR                                           | Result                                                                                |
| -------------------------------------------- | ------------------------------------------------------------------------------------- |
| Draft                                        | Not run. `AI Review` is **neutral**: "runs when marked ready for review".             |
| Base is in `required-bases`                  | Always runs. An `AI review skipped:` line is ignored.                                 |
| Any other base, body has `AI review skipped: <reason>` | Not run. `AI Review` is **neutral** and quotes the reason.                  |
| Any other base, no skip line                 | Runs.                                                                                 |
| `edited` with only a title change            | Nothing runs and no check is published (the earlier result stands).                   |
| Fork PR, Dependabot PR (no repository secrets) | `AI Review` **fails**: "a maintainer has to review this PR by hand". Not handled further.   |

### Definition of done

- **Tickets** come from the PR body line `Tickets: #340, LearnCraft-Spanish/lcs-ops#2`. A bare `#n` is the PR's own repo; other repos must be in the same org. Branch names are not used. Tickets are read over REST with `LCS_ISSUES_READ_TOKEN`.
- **No `Tickets:` line:** a **warning** (annotation and comment banner). The PR is judged against its own description. This does not block.
- **Criteria:** each item under `## Acceptance criteria` / `## Done when` is numbered 1, 2, 3… across those sections. Criteria that can be checked from the diff are **blocking**. Criteria that need a human or happen after merge ("verified in staging", "Blake merges it") are listed but never block. Criteria that a required CI check fully verifies ("tests pass", "lint is clean") are shown as covered by that check when the caller names it in `ci-checks`; they never block, because branch protection already holds the merge until the check passes, and the review does not wait for it. A judgement criterion ("no test asserts implementation details") blocks only for a clear-cut breach with the files and lines named; an arguable case is listed as a judgement call for a human, with the lines in a suggestion.
- **Decisions:** code that contradicts a ticket's `## Decisions` sections (body or comments) fails.
- **Scope:** changes no ticket asked for are listed as a suggestion.
- **Release PRs** (`release-from` → `release-to`): each PR that went into the release must have a passing `AI Review` check on its head commit, and each ticket's unticked staging-verification items block. This is enforced by the script, not the model: a ticked item is `met`, an unticked item that asks for verification, confirmation or testing in staging, production or a deployed environment is `not_met`, and the model can only add blockers on top. A PR merged before `release-since` is listed as not checked, and its check and tickets are not looked up. With `release-since` empty, a PR merged before the pipeline existed has no `AI Review` result and blocks the release.
- **The verdict is computed in `scripts/dod_evaluate.py`, not trusted from the model.** It fails on any `not_met` criterion, any criterion without a verdict, any decision conflict, any blocking issue, an unreadable ticket, a malformed `Tickets:` line, or a model `fail`.
- **Output:** structured JSON (`schemas/definition-of-done.json`: `decision`, per-criterion `verdict`, `blocking_issues`, …) and **one PR comment, updated in place** on each run.

### The `AI Review` check

Published as a check run named exactly `AI Review`:

| Situation                                  | Conclusion                                                      |
| ------------------------------------------ | --------------------------------------------------------------- |
| Definition of done passed (or warned) and every review that ran passed | success                                 |
| Definition of done failed, or gave no verdict | failure. Each review says `not run: definition of done failed`. |
| A review failed, or did not finish         | failure                                                         |
| A review skipped because no changed file matches its `paths` | counted as not run, reason shown, does not fail |
| An `advisory` review failed, or did not finish | reported, does not fail |
| Draft, or `AI review skipped:` on a non-required base | neutral, with the reason                                  |

The summary job runs on `!cancelled()` rather than `always()`: a run cancelled by a newer push must not publish a stale result over the new one.

### Focused reviewers (`reviewers`)

```json
[{ "name": "boundaries", "agent-file": ".claude/agents/review-boundaries.md", "model": "sonnet", "paths": ["src/hexagon/**"] }]
```

`model` is `sonnet` or `haiku` (pinned in `scripts/lib.py`; anything else, including Opus, fails the gate). `paths` is optional: when it is set and no changed file matches, the review reports `not run: no changed file matches this reviewer's paths`. The agent file is read from the PR's **base** commit, so a PR cannot weaken the review of itself (a file that does not exist there yet falls back to the PR's version, with a warning). Each reviewer returns findings as `blocking`, `suggestion` or `question`; only blocking findings fail it, and a blocking finding names the document and section of its rule. The Markdown files the agent file links to are its authority documents: the reviewer is told to read them and to report which documents it read, and its comment names any linked document it did not report reading. Each reviewer keeps one PR comment, updated in place.

`advisory` is optional (default `false`). Set it to `true` to trial a new reviewer: it runs and comments as usual, and its comment says it is on trial. Its verdict, or a missing verdict, never fails `AI Review` or its own job. A misconfigured reviewer (for example a missing agent file) still fails its own job, but not `AI Review`. Remove the flag to make it blocking.

### Public-repo safety

This repo and `learncraft-spanish` are public; the tickets can be in private repos. So:

- Ticket text only goes into files on the runner. It is never put into an action input, an environment variable, a log line or a comment. The model gets a fixed instruction plus file paths.
- Comments give a verdict per criterion, referred to by ticket and number. Verdicts for human-only criteria show a fixed phrase, never model wording.
- On a public calling repo every model-written string is checked against the text of the private tickets read. A string that repeats 5 or more consecutive words from a private ticket, or a whole short ticket line (3 or 4 words, such as a short criterion), is replaced by a redaction notice. File paths, ticket refs and URLs are ignored in that comparison. This catches quoting, not paraphrase, so the prompt also forbids paraphrase. Every model-written string goes through the check, and ticket names in the comment come from the tickets read, never from the model.
- The step-debug guard: if debug logging is on in a public repo the definition-of-done job refuses to run (see below).
- Artifacts (public repos' artifacts are readable) hold only a reviewer name, outcome and counts.

#### What `anthropics/claude-code-action` writes to run logs

Checked against the source of v1.0.298 (pinned by commit SHA) and confirmed on real runs of `learncraft-spanish`:

- **Default (`show_full_output: false`):** the log shows the prompt _file path_ (not the prompt), the SDK options (model, allowed tools), one `system init` line with the model name, and one `result` summary (duration, turns, cost, number of permission denials, model usage). It prints `Set structured_output with N field(s)` (a count, not the content). It does not print messages, tool calls, tool results (so not what the model read from ticket files), or the model's JSON answer.
- **`show_full_output: true`, or step debug logging on:** prints every message, including tool results, i.e. ticket text. The action turns this on itself when `ACTIONS_STEP_DEBUG` is `true`. This pipeline sets `show_full_output: "false"`, overrides `ACTIONS_STEP_DEBUG` to `"false"` for the action step, and refuses to run on a public repo when `RUNNER_DEBUG` is `1`.
- **`display_report`:** writes the model's report to the job summary. The pipeline sets it to `"false"`; the job summary instead holds the same sanitized comment that is posted to the PR.
- The action also echoes its `claude_args` input into the log (observed on a real run). That is why only fixed instructions, model names, tool rules and the schema are ever passed there, never ticket or PR text.
- In tag mode (`@claude` mentions) the action logs the full prompt. The pipeline never uses tag mode: it always passes `prompt:`.
- The runner prints expanded step `env:` and `with:` values. So the pipeline passes only the model output _file path_ between steps, never the model output itself, and never puts ticket text in an expression.
- With the `github_token` input set the action does not use the Claude GitHub App or OIDC, so the calling workflow does not need `id-token: write`.

### Known limits

- `LCS_ISSUES_READ_TOKEN` expires (2027-01-05 at the time of writing). When it does, every PR that names a ticket fails definition of done with "could not be read (401)". Rotate it in Doppler.
- Dependabot and fork PRs have no repository secrets, so `AI Review` fails for them. This is out of scope and not handled (a skip line on a non-required base does not help there either).
- Skipped matrix legs show with the raw name `Review (${{ matrix.reviewer.name }})` in the checks list. Cosmetic.
- The model's tools are Read, Grep and Glob only, each limited to the runner work directory (so not `/proc`, where the OAuth token lives), with the runner's own file-command and workflow-file folders denied. The work directory includes the PR's own checkout. Claude Code loads project settings from that checkout, but a same-repo PR can already change the workflow itself, so this adds no new access.
- The private-text check only sees ticket lines of 3 or more words and ASCII-style word characters; very short lines and non-Latin scripts are not covered. It over-redacts short common lines, which fails safe.
- Reviews on very large PRs see a truncated diff (400 KB) and read the checked-out files for the rest.

## Development

```bash
python3 -m unittest discover -s tests -v
```

`.github/workflows/test.yml` runs the tests and checks that no pipeline file mentions Opus, Stryker or GraphQL. To test a change, point the caller in `learncraft-spanish` at your branch (`@<branch>`); switch it back to `@main` after the merge. See `CLAUDE.md` for the rules.
