# store-listing

Five commands for App Store and Google Play listings, in-app purchases, maintenance, and release preflight:

- `store-listing-compose` frames raw captures with captions and makes Google
  Play feature graphics, an `overview.png` contact sheet and upload ZIPs.
- `store-listing-sync` checks `listing_copy.md` and every upload image
  offline, then dry-runs, stages or verifies them through the App Store
  Connect and Google Play Developer APIs.
- `store-iap-sync` checks `store/metadata/common.json` consumable in-app
  purchases offline, then dry-runs, applies or verifies them (localizations,
  territory availability, JPY base price schedules / regional prices, and
  Google Play purchase-option activation) through the App Store Connect and
  Google Play Developer APIs.
- `store-play-maintenance` validates and runs targeted Google Play Console
  maintenance (`details.contactEmail` sync from `store/metadata/common.json`
  and pruning empty shell draft releases from tracks).
- `store-release-preflight` fails closed unless a store release build is run
  from the primary repository checkout (not a linked git worktree) on clean
  `main` matching `origin/main` with no forbidden dev-override env vars set.

All five run from an app repository's root and read that app's files. Writing
guidance for the copy itself is the
[`store-listing-writing`](../skills/store-listing-writing/SKILL.md) skill.

## Run it from an app

Pin a commit so each app upgrades when it chooses to:

```sh
uvx --from 'git+https://github.com/ProjectKokage/agent-workflow@<commit>#subdirectory=store-listing' \
  store-listing-sync --bundle-dir output/store-listing-YYYY-MM-DD
```

Keep each release's raw captures, `captions.json` and `listing_copy.md` in a
Git-ignored bundle directory such as `output/store-listing-YYYY-MM-DD/`:

```sh
# Compose framed screenshots, feature graphics, overview.png and upload ZIPs
store-listing-compose --bundle-dir BUNDLE

# Check listing_copy.md and every upload/ image offline (the default mode)
store-listing-sync --bundle-dir BUNDLE

# Dry-run, stage or verify through the store APIs
store-listing-sync --bundle-dir BUNDLE --store app-store --mode dry-run
store-listing-sync --bundle-dir BUNDLE --store app-store --mode apply
```

## What it reads

| Input | Used for |
| --- | --- |
| `pubspec.yaml` or `package.json` | Default `--version` |
| `store/metadata/common.json` | `iosBundleIdentifier`, `androidApplicationId`, `urls.{marketing,privacy,support}`, `distributingEntity` |
| `store/listing_rules.json` | The app's own rules (below); optional |
| `BUNDLE/captions.json`, `BUNDLE/raw/{iphone,ipad,android}/{ja,en,zhs,zht}_<slot>.png` | Composition (`raw/iphone63/` is read when `raw/iphone/` is absent) |
| `BUNDLE/listing_copy.md`, `BUNDLE/upload/` | Check and sync |
| `--secrets-dir`, `$STORE_SECRETS_DIR`, or explicit `--asc-key` / `--play-service-account` | App Store Connect `.p8` key with `asc_issuer_id.txt` (or `--asc-key-id` / `--asc-issuer-id`); Google Play service account `.json` |

The tool keeps the store rules: field limits, App Store keyword separators, image sizes and counts, and Apple names that Google Play listings
must not use. Each app keeps its own rules in `store/listing_rules.json`:

```json
{
  "schemaVersion": 1,
  "locales": ["ja", "en", "zhs", "zht"],
  "marketingPathPrefixes": {"ja": "/ja", "en": "", "zhs": "/zh-hans", "zht": "/zh-hant"},
  "copyrightHolder": "Example LLC",
  "retiredTerms": ["old product name"],
  "prohibitedPhrases": ["no analytics"],
  "playForbiddenTerms": ["Silent mode"],
  "forbiddenPatterns": [
    {"label": "NUMERIC CREDIT AMOUNT", "regex": "\\b\\d+\\s*credits?\\b", "ignoreCase": true}
  ],
  "compose": {
    "icon": "ios/Runner/Assets.xcassets/AppIcon.appiconset/Icon-1024.png",
    "archivePrefix": "example",
    "defaultWordmark": "Example",
    "colors": {"top": "#182e28", "bottom": "#0c1815", "text": "#ecf6f1", "frame": "#78c4aa", "accent": "#a8d6c4"},
    "fonts": {"zhs": "assets/fonts/CN.otf", "zht": "assets/fonts/TW.otf", "fallback": "assets/fonts/Sans.ttf", "wordmark": "assets/fonts/Wordmark.ttf"},
    "featureSceneBox": [120, 420, 1300, 1440]
  }
}
```

Every key except `schemaVersion` is optional, and unknown keys are refused.

- **Locales.** `locales` defaults to all four. A Japanese-only app lists
  `["ja"]`, and only its Japanese sections and folders are checked.
- **Play-only exclusions.** The tool refuses Apple names (`Apple`, `iPhone`,
  `iPad`, `iPadOS`, `iOS`, `macOS`, `Mac`, `HomeKit`, `offer code`,
  `オファーコード`, `VoiceOver`) in Google Play text. Put any app-specific
  iOS-only terms (such as `"Silent mode"` or `"スマートホーム"`) in
  `playForbiddenTerms`.
- **URLs.** With `marketingPathPrefixes`, which must name every listed
  locale, each locale's App Store marketing, privacy and support URLs are
  derived from the marketing origin, its path prefix, and `/`, `/privacy/` or
  `/support/` (`urls.privacy` and `urls.support` in `common.json` are not
  used). Without `marketingPathPrefixes`, `urls.marketing`, `urls.privacy`
  and `urls.support` in `common.json` are sent as they are for every locale,
  and any missing value or value starting with `PENDING_` is left unset.
  `--privacy-url` and `--support-url` replace the privacy and support URLs in
  both cases. Every URL must be plain HTTPS without user information.
- **Copyright.** A new App Store version copies the live version's
  copyright. Without one, the tool writes `YEAR HOLDER`, where the holder is
  `copyrightHolder`, else `distributingEntity` in `common.json`; with
  neither it stops (unless reusing or retargeting a version that already has
  a copyright).
- **Fonts.** Relative font paths are resolved from the repository root;
  absolute paths are used as given. A font entry is a path, or
  `{"path": "...", "index": 1}` for one face of a collection.
  `preferredFonts` (`ja`, `en`, `zhs`, `zht`) come before every other caption
  font. Then, on macOS, PingFang (Chinese) and Hiragino (others) come before
  the app's `fonts` (`ja`, `en`, `zhs`, `zht`, `fallback`, `wordmark`); on
  Linux, DejaVu, Liberation and Noto CJK come after them. `CAPTION_FONT`,
  `CAPTION_FONT_<LOCALE>` and `WORDMARK_FONT`, paired with optional
  `CAPTION_FONT_INDEX`, `CAPTION_FONT_INDEX_<LOCALE>` and
  `WORDMARK_FONT_INDEX`, override all of these, and composing stops if one
  does not load. When no font is found,
  `store-listing-compose --allow-fallback-font` uses DejaVu Sans or Pillow's
  built-in font instead of stopping.
- **Layout.** `compose.screenshot` adjusts the framed screenshot:
  `captionSize` (`phone`, `tablet`), `captionWidth`, `captionTop`, `shotGap`,
  `bottomMargin`, `shotWidth` and `border` are fractions of the canvas;
  `lineSpacing` is a fraction of the caption font size; `cornerRadius`
  (`phone`, `tablet`) is a fraction of the resized capture width; plus
  `shadowAlpha` (0–255) and `centerShot` (centre the shot in the space below
  the caption). `featureGraphicLayout` is `scene` (default: the icon and
  wordmark beside the `featureSceneBox` crop of the first slot's iPad
  capture) or `cards` (one or two tilted phone captures). `overviewLayout` is
  `grid` (default: 4 columns of English iPhone captures from `iphone63-en`) or
  `rows` (one row per device and locale; use `rows` when `en` is omitted).
  `colors` may also set `overviewBackground` and `overviewLabel`.

`captions.json` holds `slots` (unique file-name stems, in upload order) and
`captions` (`{locale: {slot: [line, ...]}}`), and may hold `wordmarks`
(`{locale: text}`), `feature_captions` (`{locale: [line, ...]}`, used on the
feature graphic instead of the first slot's caption), `feature_cards` (one or
two slots for the `cards` layout; by default the second and the fifth
slot, or the last one when there are fewer) and
`slug` (must equal `archivePrefix`). Unknown keys are refused.

`listing_copy.md` uses the headings in the writing skill. Each section also
accepts the locale-code forms, such as `App Store: Japanese (ja)` or
`Google Play: English (en-US)`; backticks and extra spaces in headings are
ignored. A count header may carry a note after the count, such as
`**Name** (6/30; shorter name)`. Text such as `<PUBLIC_URL>` or
`PENDING_OWNER_PRICE` fails the check as an unresolved placeholder.

## CLI options

- **`store-listing-compose`:** `--bundle-dir DIR` (required),
  `--captions PATH` (default `BUNDLE/captions.json`), `--icon PATH`
  (overrides `compose.icon`), `--repo-root DIR` (default current directory),
  `--allow-partial` (continue when some raw captures are missing),
  `--allow-fallback-font`.
- **`store-listing-sync`:** `--bundle-dir DIR` (required),
  `--mode check|dry-run|apply|verify` (default `check`),
  `--store all|app-store|google-play` (default `all`),
  `--version X.Y.Z`, `--repo-root DIR`, `--update-counts` (rewrite `(N/LIMIT)`
  counts in `listing_copy.md`),
  `--secrets-dir DIR`, `--asc-key PATH`, `--asc-key-id ID`,
  `--asc-issuer-id UUID|PATH`, `--play-service-account PATH`,
  `--ios-bundle-id ID`, `--android-package ID`, `--marketing-origin URL`,
  `--privacy-url URL`, `--support-url URL`, `--retarget-editable-version`,
  `--play-track TRACK`, `--play-version-code BUILD`, `--play-edit-id ID`,
  `--play-send-for-review`, `--play-commit`.

- **`store-iap-sync`:** `--repo-root DIR` (default `.`),
  `--mode check|dry-run|apply|verify` (default `check`),
  `--store all|app-store|google-play` (default `all`),
  `--secrets-dir DIR`, `--asc-key PATH`, `--asc-key-id ID`,
  `--asc-issuer-id UUID|PATH`, `--asc-app-id ID`, `--play-service-account PATH`,
  `--play-pricing-source-package PKG`, `--exclude-territory CODE` (repeatable).
- **`store-play-maintenance`:** `--repo-root DIR` (default `.`),
  `--mode check|dry-run|apply|verify` (default `check`),
  `--android-package ID`, `--sync-contact-email` or `--contact-email EMAIL`,
  `--prune-empty-drafts TRACK` (repeatable), `--secrets-dir DIR`,
  `--play-service-account PATH`, `--play-send-for-review`,
  `--play-supersede-in-review`, `--play-commit`.
- **`store-release-preflight`:** `--repo-dir DIR` (default `.`),
  `--branch NAME` (default `main`), `--remote-ref REF` (default `origin/main`),
  `--no-fetch`, `--forbid-env VAR` (repeatable).

## Release build preflight

Run before building `.xcarchive`, `.ipa`, or `.aab` release artifacts so builds
never run inside a disposable linked worktree or from an unmerged/dirty branch:

```sh
store-release-preflight --forbid-env MINORI_APP_URL
```

## Live runs

`--mode dry-run|apply|verify` contacts the stores. Run these yourself, or let
an agent run them only when you ask and supply a scoped key. Compose and check
work offline.

- **App Store Connect:** `apply` writes only to an editable iOS version
  (`PREPARE_FOR_SUBMISSION`, `DEVELOPER_REJECTED`, `REJECTED` or
  `METADATA_REJECTED`) and never submits for review. Other platforms'
  versions are left alone. Before the first release, it renames the version
  Apple created with the app to `--version` and leaves out What's New. After
  a release, renaming another editable version needs
  `--retarget-editable-version`.
- **Google Play:** `apply` keeps a validated edit and prints its ID. Run
  `--mode verify --play-edit-id ID` to inspect it before it expires. Opening
  another edit for the same app and account invalidates the earlier one.
- **Release notes:** to stage them, give both `--play-track TRACK` and
  `--play-version-code BUILD`.
- **Publishing:** `--play-send-for-review` with `apply` sends the edit for
  publishing. The tool refuses while changes are already in review.
  `--play-commit` with `apply` instead commits the edit with
  `changesNotSentForReview=true`, leaving the send for review to the Play
  Console.

## Test

```sh
mise run test:store-listing
```

The compose tests need a font: Hiragino on macOS, or fontconfig with a sans
font elsewhere.
