---
name: cross-repo-impact
description: >-
  Cross-repo dependency matrix for kokage, kokage-cloud, kokage.cloud,
  kokage_website, and minori. Use when changing shared contracts, auth, Leaves,
  privacy/retention, AI tiers, or store rules.
---

# Cross-Repo Impact Matrix

`kokage-cloud` is the source of truth for accounts, Leaves wallet, AI routing, and
shared ADRs. Whenever a PR changes one of the areas below, inspect the downstream
repos and note required follow-ups in the PR description.

| Change area | Owning repo / docs | Downstream repos to check |
|---|---|---|
| **Sign-in, OAuth/OIDC, sessions, account deletion** | `kokage-cloud` (ADR-0027, ADR-0035, `docs/05`) | `kokage`, `minori` (`docs/02`), `kokage.cloud`, `kokage_website` (privacy/support) |
| **Leaves wallet, pricing, below-zero/recovery, purchases** | `kokage-cloud` (`docs/06`, ADR-0029, ADR-0036) | `kokage`, `minori` (`src/lib/messages.ts`, `docs/02`), `kokage.cloud`, `kokage_website` |
| **Privacy policy, retention, telemetry, logs** | `kokage-cloud` (`docs/18`) & `kokage` release records | `kokage_website` (all 4 locales), `kokage.cloud`, `minori` (`/privacy`) |
| **AI tiers, sampling defaults, model capabilities** | `kokage-cloud` | `kokage`, `minori` (`docs/03`) |
| **App Store / Google Play listings, links, terminology** | `kokage` release records & `minori` `deploy/README.md` | `kokage_website` (`src/i18n/*`), `kokage.cloud` |

## Checklist

1. Identify whether the change alters any wire format, URL, redirect, error code,
   Leaf/billing rule, privacy statement, or user-facing product term.
2. Check sibling repos for hardcoded strings, URLs, or assumptions that would drift.
3. Link sibling PRs (or note "No downstream impact") in the PR summary.
4. Keep each repo's changes in its own PR targeting `main`; coordinate merge order
   when backward compatibility matters (ship additive server changes before client
   changes).
