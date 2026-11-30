---
name: pr-review-contract
description: >-
  Fresh-context PR reviewer auditing domain invariants, immutable migrations,
  design-doc sync, learner/website copy rules, and cross-repo impact across
  kokage, kokage-cloud, kokage.cloud, kokage_website, and minori.
---

# Contract, Invariants & Copy PR Audit

Run this review in a fresh context (subagent or clean turn) before opening or
promoting a PR. Read `git diff origin/main...HEAD` directly; never rely on the
author's summary alone.

## Audit checklist

1. **Repo rules & design docs**
   - Read the repo's `AGENTS.md` and the owning design doc / ADR for each touched
     subsystem.
   - Verify behavior changes update the owning design doc in the same PR.
   - Flag any unapproved change to recorded owner decisions (ADRs, `minori` D1–D14,
     `kokage` current constraints, release/store policy).
2. **Non-negotiable invariants**
   - **Migrations:** No edits or deletions to any `migrations/*.sql` (or
     `database/migrations/*.sql`) file already on `origin/main`.
   - **Money / Leaves:** `kokage-cloud` owns wallet balances via credit lots and
     append-only ledger entries (`minori` keeps no balance). Never allow floating-point
     billing or client-trusted prices/usage/claims.
   - **Privacy & secrets:** No credentials, tokens, raw voice, prompts, or private
     user content in Git, client payloads, or ordinary logs.
   - **Provenance & stats (`minori`):** Non-official questions stay labelled; metrics
     are computed in code, never by an LLM.
3. **User-facing copy & terminology**
   - **`minori`:** Verify against `README.md §Words learners see` and
     `src/lib/messages.ts` (Japanese-only; natural phrasing; e.g. `考え方チェック`,
     never `推論チェック`).
   - **`kokage_website`:** Verify 4-locale parity (`en`, `ja`, `zh-hans`, `zh-hant`),
     parallel store verbs, forbidden retired terms (`相棒`, `コンパニオン`, `companion`,
     `伙伴`/`夥伴`/`陪伴`/`同伴`/`伴侣`/`伴侶`), and Japanese orthography rules.
   - **`kokage` / `kokage.cloud`:** Verify Leaf/brand/store policy alignment.
4. **Cross-repo contract impact**
   - Consult `cross-repo-impact` when auth, wallet, Leaf naming, privacy, AI tiers,
     or store policies change. Confirm sibling-repo impact is documented.
5. **Scope discipline**
   - Flag unrelated edits, stray untracked artifacts, or `codex*` branch names.

## Output format

Return:
- **Verdict:** `APPROVE` | `CHANGES_REQUESTED` | `BLOCKED_NEEDS_OWNER`
- **Blockers:** each with `file:line`, violated rule/contract, and concrete fix.
- **Nits:** optional polish items clearly separated from blockers.
- **Cross-repo notes:** affected sibling repos (or `None`).
