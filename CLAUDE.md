# CLAUDE.md: LearnCraft-Spanish/.github

Shared GitHub Actions workflows for the org. Today: the AI PR review pipeline (`.github/workflows/ai-review.yml`).
How a repo uses it is in [`README.md`](./README.md).

## Rules

- **This repo is public.** Commit no secrets, tokens, board IDs or private ticket text. Secrets are passed in by the calling repo. Never print a token; never put ticket text in a log, comment or workflow input.
- **Nothing repo-specific.** A calling repo's details arrive through inputs. Its reviewer prompts live in that repo.
- **Models: Sonnet or Haiku only. Never Opus.** No Stryker. Model ids are pinned in `scripts/lib.py`.
- **GitHub calls are REST only, through `gh api`.** No `gh issue` / `gh pr`, no GraphQL.
- **PRs target `main`.** An agent may merge one only when every CI check on it has passed and Blake has been told in the conversation, with a link to the PR, that it is being merged. Otherwise Blake merges it.
- **Bugs not to repeat** (from the old `claude-pr-review.yml`): check out the PR head, never the default branch; do not depend on `refs/pull/N/merge`; never trigger on issue events or comments that are not on a PR; re-run on every push; one run per PR at a time (the caller sets `concurrency`).
- The check name `AI Review` is what branch protection requires. Do not rename it.
- The summary job runs on `!cancelled()`, not `skipped`: GitHub treats a skipped required check as passing.

## Layout

- `.github/workflows/ai-review.yml`: thin job wiring. Logic lives in `scripts/`, instructions in `prompts/`, output shapes in `schemas/`. Each job checks these out at `job.workflow_sha`, so a caller pinned to a branch or tag gets matching scripts.
- `.github/workflows/test.yml`: runs `tests/` and checks the rules above.
- Run the tests locally: `python3 -m unittest discover -s tests -v`

## Changing the pipeline

Test it from a real PR in `learncraft-spanish` by pointing that repo's caller at your branch (`@<branch>`), then switch it back to `@main` after the merge.
