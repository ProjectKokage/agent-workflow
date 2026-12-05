# store-listing

Two commands for App Store and Google Play listings:

- `store-listing-compose` frames raw captures with captions and makes Google
  Play feature graphics, an `overview.png` contact sheet and upload ZIPs.
- `store-listing-sync` checks `listing_copy.md` and every upload image
  offline, then dry-runs, stages or verifies them through the App Store
  Connect and Google Play Developer APIs.

Both run from an app repository's root and read that app's files. Writing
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
| `store/metadata/common.json` | `iosBundleIdentifier`, `androidApplicationId`, `urls.marketing` |
| `store/listing_rules.json` | The app's own rules (below); optional |
| `BUNDLE/captions.json`, `BUNDLE/raw/{iphone,ipad,android}/{ja,en,zhs,zht}_<slot>.png` | Composition |
| `BUNDLE/listing_copy.md`, `BUNDLE/upload/` | Check and sync |
| `--secrets-dir` or `$STORE_SECRETS_DIR` | App Store Connect `.p8` key with `asc_issuer_id.txt`; Google Play service account `.json` |

The tool keeps the store rules: field limits, App Store keyword separators and
byte counts, image sizes and counts, and Apple names that Google Play listings
must not use. Each app keeps its own rules in `store/listing_rules.json`:

```json
{
  "schemaVersion": 1,
  "locales": ["ja", "en", "zhs", "zht"],
  "marketingPathPrefixes": {"ja": "/ja", "en": "", "zhs": "/zh-hans", "zht": "/zh-hant"},
  "copyrightHolder": "Example LLC",
  "retiredTerms": ["old product name"],
  "prohibitedPhrases": ["no analytics"],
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
- **URLs.** The App Store privacy, support and marketing URLs are the
  marketing origin, the locale's path prefix, and `privacy/`, `support/` or
  `/`.
- **Copyright.** `copyrightHolder` is used only when no live App Store
  version has a copyright to copy.
- **Fonts.** Font paths are relative to the repository root. On macOS,
  PingFang (Chinese) and Hiragino (others) come before the app's fonts.
  `CAPTION_FONT`, `CAPTION_FONT_<LOCALE>` and `WORDMARK_FONT` override both.

## Live runs

`--mode dry-run|apply|verify` contacts the stores. Run these yourself, or let
an agent run them only when you ask and supply a scoped key. Compose and check
work offline.

- **App Store Connect:** `apply` writes only to an editable
  `PREPARE_FOR_SUBMISSION` iOS version and never submits for review.
- **Google Play:** `apply` keeps a validated edit and prints its ID. Run
  `--mode verify --play-edit-id ID` to inspect it before it expires. Opening
  another edit for the same app and account invalidates the earlier one.
- **Release notes:** to stage them, give both `--play-track TRACK` and
  `--play-version-code BUILD`.
- **Publishing:** `--play-send-for-review` with `apply` sends the edit for
  publishing. The tool refuses while changes are already in review.

## Test

```sh
mise run test:store-listing
```

The compose tests need a font: Hiragino on macOS, or fontconfig with a sans
font elsewhere.
