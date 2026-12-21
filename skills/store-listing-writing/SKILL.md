---
name: store-listing-writing
description: >-
  Write or revise App Store and Google Play listing copy, screenshot captions
  and release notes in Japanese, English and Chinese: tone, store-specific
  scope, privacy claims, App Store Guideline 2.3.7 metadata rules, the
  listing_copy.md format and the offline check. Use for any store listing,
  subtitle, keywords, promotional text, screenshot captions (captions.json) or
  "What's New" text.
---

# Store listing writing

A listing is often a reader's first impression of an app. Write it warm,
natural and easy to read, and keep it faithful to what the shipped package
does.

## Before writing

1. Read the app's own listing guide, usually `store/listing_guidance.md`. It
   sets the app's voice, product terms and the per-store feature table. Where
   it differs from this skill, the app's guide wins.
2. Read what the package does now: the app's product-behaviour notes, its
   privacy answers and data inventory, and the release's changes. Describe
   only features compiled into that store's package.
3. Read last release's `listing_copy.md` and keep what still holds.

## Tone

- Lead with what the person experiences, not internal plumbing.
- Choose everyday words over technical or internal names (asset names, model
  IDs, setting keys).
- Write each language natively from the meaning. Never translate English UI
  strings word for word.

### Japanese

- Vary sentence endings. A paragraph of `〜ます。` / `〜できます。`, or release
  notes that all end in `〜ました。`, reads as mechanical.
- When varying endings, avoid stiff kanji noun endings such as `〜可能。`,
  `〜に対応。` and `〜を撤廃`. Prefer soft endings: `〜から。`, `〜のまま。`,
  `〜することも。`, `〜も自由。`.
- Prefer plain verbs to Sino-Japanese compounds: `見返したり、書き換えたり、消したり`
  over `確認・編集・削除`; `最初の設定ではオフ` over `初期状態ではオフ` or
  `デフォルトでオフ`.
- Avoid translationese and tautology (`返事が返ってきます`).
- Use full-width `（…）` and `：` in prose and headings, `■` headings in the
  description and `・` bullets in release notes.

### English

- Vary verbs and sentence shapes across sections; do not repeat a UI phrase
  in every paragraph.
- Use uppercase headings in the description and `•` bullets in release notes.

### Chinese

- Write Simplified and Traditional each as that market writes it, not as a
  character conversion of the other (`设备` / `裝置`, `视频` / `影片`).
- Use `・` bullets in release notes.

## Scope and claims

- **One store, one package.** Google Play copy never names Apple products or
  Apple-only features (iPhone, iPad, Mac, Apple Home, offer codes, Sign in
  with Apple). App Store copy names only sign-in methods that iOS offers.
- **Privacy claims match the privacy answers.** If any build sends crash
  reports, session records or other diagnostics, the listing for that build
  does not say "no analytics", "no usage data" or "sends nothing". Say
  precisely what is and is not sent.
- **Numbers the server decides stay out**, such as free credit amounts and
  prices. Describe the mechanism instead.
- **No pricing, "free", or discount references in App Store metadata or
  screenshots (Guideline 2.3.7).** Never put prices, currency amounts, "free"
  (`無料`, `Free`, `免费`, `免費`), or discount/sale terms (`割引`, `セール`,
  `discount`, `sale`, `半額`, `限免`, `优惠价`) in App Store Name, Subtitle,
  Keywords, Promotional text, screenshot captions (`captions.json`), **or
  in-app UI text visible inside App Store screenshots** (for example, `"Free,
  works offline"` / `"無料、オフライン対応"` on a Settings screen, or IAP pack
  prices). Explain free tiers or pricing strictly in the App Store
  **Description** (`説明` / `Description` / `描述`).
- **Brand and service names stay as the app's guide spells them** in every
  language.
- **AI apps say that replies can be inaccurate or objectionable** and how to
  report them, if the app offers reporting.
- **Privacy policy and support URLs** go in the store's URL fields. The tool
  builds them from `store/metadata/common.json`.

## listing_copy.md

Each locale is a `##` section. Each field is a bold label with a
`(count/limit)` and a fenced block holding exactly the text to paste:

````markdown
## App Store: English (U.S.)

**Name** (0/30)

```
Example: Short Tagline
```

**What's New (1.4.0)** (0/4000)

```
NEW
• ...
```
````

| Section | Labels |
| --- | --- |
| `App Store: Japanese` | `名前`, `サブタイトル`, `キーワード`, `プロモーション用テキスト`, `説明`, `このバージョンの新機能（X.Y.Z）` |
| `App Store: English (U.S.)` | `Name`, `Subtitle`, `Keywords`, `Promotional text`, `Description`, `What's New (X.Y.Z)` |
| `App Store: Chinese (Simplified)` | `名称`, `副标题`, `关键词`, `推广文本`, `描述`, `此版本的新内容（X.Y.Z）` |
| `App Store: Chinese (Traditional)` | `名稱`, `副標題`, `關鍵字`, `宣傳文字`, `描述`, `此版本的新功能（X.Y.Z）` |
| `Google Play: Japanese` | `アプリ名`, `簡単な説明`, `詳しい説明`, `リリースノート…` |
| `Google Play: English (United States)` | `App name`, `Short description`, `Full description`, `Release notes…` |
| `Google Play: Chinese (Simplified, zh-CN)` | `应用名称`, `简短说明`, `完整说明`, `版本说明…` |
| `Google Play: Chinese (Traditional, zh-TW)` | `應用程式名稱`, `簡短說明`, `完整說明`, `版本資訊…` |

Prefer these headings. The check also accepts locale-code forms such as
`App Store: Japanese (ja)` or `Google Play: English (en-US)`, and ignores
backticks in headings.

An app whose `store/listing_rules.json` lists fewer `locales` writes only
those sections. A version in a release-notes label must match the release.

## Limits and the check

Run the offline check after every edit. `--update-counts` rewrites the counts:

```sh
store-listing-sync --bundle-dir BUNDLE --update-counts
```

The check enforces each field's limit (App Store: Name 30, Subtitle 30,
Keywords 100, Promotional text 170, Description 4000, What's New 4000; Google
Play: App name 30, Short description 80, Full description 4000, Release notes
500; supplementary emoji count as 2 UTF-16 code units), the app's retired
terms, phrases and patterns, and the store rules. Some rules are easy to
break:

- **Keywords:** App Store keywords allow 100 characters, commas included.
  Separate them with ASCII commas and no spaces. Don't repeat words already
  in the name or subtitle.
- **Promotional text** can change without a release; put time-bound news
  there rather than in the description, without price, "free" or discount
  references.
- **Screenshots (`captions.json` and in-app UI text):** Guideline 2.3.7 applies
  to everything visible in an App Store screenshot—both the caption banner and
  the captured app UI inside the device frame. Avoid `無料` / `Free` / `免费` /
  `免費` and any price or discount wording in `captions.json` and omit or
  reframe screens whose UI displays `"Free"` / `"無料"` or IAP prices.
  `store-listing-compose` and `store-listing-sync` run local OCR on App Store
  screenshots (macOS Vision or `tesseract`, controlled via
  `--screenshot-ocr auto|require|warn|off`; default `auto` fails on matches and
  warns when local OCR is unavailable or partial, `require` fails closed unless
  every App Store screenshot is scanned, and `warn` reports matches without
  failing when a sample document such as a scanned utility bill legitimately
  shows currency figures). Google Play-only `feature_captions` and Android
  screenshots are exempt from this App Store rule.
- **Release notes** are grouped as new features, improvements and fixes.
  Google Play allows 500 characters.
