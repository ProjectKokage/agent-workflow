---
name: pr-review-adversarial
description: >-
  Fresh-context adversarial PR reviewer hunting for regressions, edge cases,
  concurrency/idempotency bugs, silent test skips, weakened assertions, and
  gaps between claims and verification evidence.
---

# Adversarial Breakage & Evidence PR Audit

Run this review in a fresh context (in parallel with `pr-review-contract`) before
opening or promoting a PR. Assume the diff has subtle bugs until proven otherwise.

Leave cross-repo agreements, copy rules, doc sync, immutable migration rules, and
owner-decision gates to `pr-review-contract`; focus here on executable defects and
verification integrity.

## Proof Gate (strict)

- Whenever possible, **execute a probe or failing repro** (`node -e`, `dart test`,
  `cargo test`, `env -u TEST_DATABASE_URL ...`, concurrent calls, boundary inputs)
  against the real code in the diff rather than guessing from sight alone.
- Keep in `Findings` only bugs backed by an **observed failing command/test output**
  or a concrete, verified control-flow path.
- **Drop anything unproven:** omit speculative future risks ("if a future caller..."),
  style/naming preferences, and copy/doc rules without a failing check. Report how
  many unproven candidates were dropped. `Findings: None` is a valid result.

## Audit checklist

1. **Failure paths & edge cases**
   - Empty, null, missing, oversized, or malformed inputs; untrusted client IDs,
     prices, or headers; missing ownership/auth checks.
   - Partial failures, timeouts, cancellation mid-request/mid-stream, restart safety.
   - Host/network assumptions (e.g., `127.0.0.1` vs `localhost`/IPv6, UTC/timezone
     handling, locale/UTF-8 encoding).
2. **Concurrency & idempotency**
   - Duplicate HTTP requests, webhooks, callbacks, or job completions.
   - Race conditions on database state transitions, locks, or file/cache writes.
3. **Test integrity**
   - Check whether DB or integration tests were **silently skipped** (e.g. missing
     `TEST_DATABASE_URL` or conditional `describe.skipIf`).
   - Check whether assertions were weakened, error checks deleted, or working
     features hidden to make tests pass.
   - Verify tests exercise observable behavior (including error/edge cases) rather
     than mirroring implementation details or mocking the unit under test.
4. **Claim-to-evidence accuracy**
   - Match every claim in the PR description / verification report against the actual
     commands run and observed output.
   - Flag mocked-only or unexecuted paths (e.g. live Kokage probes, physical devices,
     store builds) so they are reported honestly as remaining gaps.

## Output format

Return:
- **Verdict:** `APPROVE` | `CHANGES_REQUESTED` | `BLOCKED`
- **Findings:** ranked by severity (`blocker` / `risk` / `nit`), each with
  `file:line`, reproduction command + observed failure output (or traced failing path),
  and suggested fix. Write `None` if nothing passed the proof gate.
- **Dropped unproven:** `<count>` (`<comma-separated short tags>`, or `0`).
- **Verification gaps:** any untested boundary or skipped check.
