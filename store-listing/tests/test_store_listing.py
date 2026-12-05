"""Offline unit tests for store_listing.sync_store_listing and store_listing.compose_screenshots."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import functools
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image

from store_listing import compose_screenshots as cs
from store_listing import sync_store_listing as ssl

# The rules an app keeps in store/listing_rules.json, as one app writes them.
TEST_RULES_JSON: dict[str, Any] = {
    "schemaVersion": 1,
    "copyrightHolder": "Example LLC",
    "retiredTerms": ["companion", "相棒"],
    "prohibitedPhrases": ["no analytics"],
    "forbiddenPatterns": [
        {"label": "NUMERIC LEAF AMOUNT", "regex": r"\b\d+(?:\.\d+)?\s*Leaf\b", "ignoreCase": True}
    ],
}
TEST_RULES = ssl.ListingRules.from_json(TEST_RULES_JSON)


def find_test_font() -> str:
    """A font file on this machine: Hiragino on macOS, fontconfig's sans elsewhere."""
    hiragino = Path("/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc")
    if hiragino.is_file():
        return str(hiragino)
    if shutil.which("fc-match"):
        found = subprocess.run(["fc-match", "-f", "%{file}", "sans"], capture_output=True, text=True)
        if found.returncode == 0 and Path(found.stdout).is_file():
            return found.stdout
    raise AssertionError("No font for the compose tests: install fontconfig and a sans font")


@functools.lru_cache
def make_minimal_png(width: int, height: int, *, color_type: int = 2, include_trns: bool = False) -> bytes:
    buffer = io.BytesIO()
    image = Image.new("RGBA" if color_type == 6 else "RGB", (width, height))
    image.save(buffer, format="PNG", transparency=(0, 0, 0) if include_trns else None)
    return buffer.getvalue()


def make_minimal_jpeg(width: int, height: int, *, with_standalone_markers: bool = False) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height)).save(
        buffer, format="JPEG", restart_marker_rows=1 if with_standalone_markers else 0
    )
    return buffer.getvalue()


def raw_ecdsa_to_der(raw: bytes) -> bytes:
    assert len(raw) == 64

    def encode_int(val_bytes: bytes) -> bytes:
        stripped = val_bytes.lstrip(b"\x00") or b"\x00"
        if stripped[0] & 0x80:
            stripped = b"\x00" + stripped
        return bytes([0x02, len(stripped)]) + stripped

    body = encode_int(raw[:32]) + encode_int(raw[32:])
    return bytes([0x30, len(body)]) + body


def build_synthetic_listing_md(
    version: str = "1.4.0", *, bad_counts: bool = False
) -> str:
    n = "0" if bad_counts else "10"
    return f"""# Store listing copy for {version}

## App Store: Japanese

**名前** ({n}/30)

```
こかげ - テスト
```

**サブタイトル** ({n}/30)

```
端末内でもクラウドでも
```

**キーワード** ({n}/100)

```
AI,VRM,3D,チャット
```

**プロモーション用テキスト** ({n}/170)

```
テスト用のプロモーション文です。
```

**説明** ({n}/4000)

```
こかげは3DのAIキャラクターと会話できるアプリです。
```

**このバージョンの新機能（{version}）** ({n}/4000)

```
【新機能】
・新しい機能を追加しました
```

## App Store: English (U.S.)

**Name** ({n}/30)

```
Kokage: 3D AI Character Chat
```

**Subtitle** ({n}/30)

```
On-device or cloud, with voice
```

**Keywords** ({n}/100)

```
avatar,VRM,anime,offline
```

**Promotional text** ({n}/170)

```
Talk with a 3D AI character offline or on Kokage Cloud.
```

**Description** ({n}/4000)

```
Kokage lets you talk with a 3D AI character on your device or on Kokage Cloud.
```

**What's New in {version}** ({n}/4000)

```
[New Features]
• Fresh update for {version}.
```

## App Store: Chinese (Simplified)

**名称** ({n}/30)

```
Kokage - 测试标题
```

**副标题** ({n}/30)

```
本地或云端语音聊天
```

**关键词** ({n}/100)

```
虚拟形象,VRM,离线
```

**推广文本** ({n}/170)

```
在设备上离线免费，或使用 Kokage Cloud 即刻开聊。
```

**描述** ({n}/4000)

```
Kokage 支持本地与 Kokage Cloud 语音聊天。
```

**此版本的新内容（{version}）** ({n}/4000)

```
【全新内容】
・更新说明
```

## App Store: Chinese (Traditional)

**名稱** ({n}/30)

```
Kokage - 測試標題
```

**副標題** ({n}/30)

```
本機或雲端語音聊天
```

**關鍵字** ({n}/100)

```
虛擬形象,VRM,離線
```

**宣傳文字** ({n}/170)

```
在裝置上離線免費，或使用 Kokage Cloud 即刻開聊。
```

**描述** ({n}/4000)

```
Kokage 支援本機與 Kokage Cloud 語音聊天。
```

**此版本的新功能（{version}）** ({n}/4000)

```
【全新內容】
・更新說明
```

## Google Play: Japanese

**アプリ名** ({n}/30)

```
こかげ - テスト
```

**簡単な説明** ({n}/80)

```
端末内でもクラウドでも声で話せる3DのAIキャラクター。
```

**詳しい説明** ({n}/4000)

```
こかげはスマートフォンで3DのAIキャラクターと話せるアプリです。
```

**リリースノート（{version}）** ({n}/500)

```
【新機能】
・新しい機能を追加
```

## Google Play: English (United States)

**App name** ({n}/30)

```
Kokage: 3D AI Character Chat
```

**Short description** ({n}/80)

```
A 3D AI character with voice and memory, offline or in the cloud.
```

**Full description** ({n}/4000)

```
Kokage lets you talk with a 3D AI character on your phone using on-device machine learning or Kokage Cloud.
```

**Release notes for {version}** ({n}/500)

```
[New Features]
• Fresh update for {version}.
```

## Google Play: Chinese (Simplified, zh-CN)

**应用名称** ({n}/30)

```
Kokage - 测试标题
```

**简短说明** ({n}/80)

```
支持手机本地离线或云端聊天的 3D AI 角色。
```

**完整说明** ({n}/4000)

```
Kokage 支持在手机上离线聊天或使用 Kokage Cloud。
```

**版本说明（{version}）** ({n}/500)

```
【全新内容】
・更新说明
```

## Google Play: Chinese (Traditional, zh-TW)

**應用程式名稱** ({n}/30)

```
Kokage - 測試標題
```

**簡短說明** ({n}/80)

```
支援手機本機離線或雲端聊天的 3D AI 角色。
```

**完整說明** ({n}/4000)

```
Kokage 支援在手機上離線聊天或使用 Kokage Cloud。
```

**版本資訊（{version}）** ({n}/500)

```
【全新內容】
・更新說明
```
"""


def populate_synthetic_bundle(
    root: Path,
    *,
    version: str = "1.4.0",
    asc_count: int = 2,
    play_count: int = 2,
    bad_counts: bool = False,
) -> Path:
    bundle = root / "bundle"
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / "listing_copy.md").write_text(
        build_synthetic_listing_md(version, bad_counts=bad_counts), encoding="utf-8"
    )
    upload = bundle / "upload"
    langs = ("Japanese", "English", "Chinese (Simplified)", "Chinese (Traditional)")
    for lang in langs:
        d_iphone = upload / "App Store" / f"iPhone 6.3 inch - {lang}"
        d_ipad = upload / "App Store" / f"iPad 13 inch - {lang}"
        d_play = upload / "Google Play" / f"Phone - {lang}"
        d_fg = upload / "Google Play" / "Feature graphic"
        for d in (d_iphone, d_ipad, d_play, d_fg):
            d.mkdir(parents=True, exist_ok=True)
        for i in range(1, asc_count + 1):
            (d_iphone / f"{i}.png").write_bytes(
                make_minimal_png(1206, 2622) + f"ip-{lang}-{i}".encode()
            )
            (d_ipad / f"{i}.png").write_bytes(
                make_minimal_png(2064, 2752) + f"pd-{lang}-{i}".encode()
            )
        for i in range(1, play_count + 1):
            (d_play / f"{i}.png").write_bytes(
                make_minimal_png(1080, 1920) + f"gp-{lang}-{i}".encode()
            )
        (d_fg / f"{lang}.png").write_bytes(
            make_minimal_png(1024, 500) + f"fg-{lang}".encode()
        )
    return bundle


def make_test_config() -> ssl.StoreMetadataConfig:
    return ssl.StoreMetadataConfig(
        ios_bundle_id="com.example.kokage",
        android_package="com.example.kokage",
        marketing_origin="https://example.test",
    )


class StoreListingUnitTests(unittest.TestCase):
    def test_es256_rs256_and_der_edge_cases(self) -> None:
        openssl = ssl._openssl_bin()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ec_raw = tmp / "ec_raw.pem"
            ec_p8 = tmp / "Agents_ABCD123456.p8"
            ec_pub = tmp / "ec_pub.pem"
            subprocess.run(
                [openssl, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ec_raw)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [openssl, "pkcs8", "-topk8", "-nocrypt", "-in", str(ec_raw), "-out", str(ec_p8)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [openssl, "pkey", "-in", str(ec_p8), "-pubout", "-out", str(ec_pub)],
                check=True,
                capture_output=True,
            )

            jwt = ssl.sign_es256_jwt(
                {"alg": "ES256", "kid": "ABCD123456", "typ": "JWT"},
                {"iss": "11111111-2222-3333-4444-555555555555", "iat": 100, "exp": 900, "aud": "appstoreconnect-v1"},
                ec_p8,
            )
            hdr_b64, pay_b64, sig_b64 = jwt.split(".")
            sig_raw = base64.urlsafe_b64decode(sig_b64 + "=" * (-len(sig_b64) % 4))
            self.assertEqual(len(sig_raw), 64)
            sig_der_file = tmp / "ec.sig"
            sig_der_file.write_bytes(raw_ecdsa_to_der(sig_raw))
            verify = subprocess.run(
                [openssl, "dgst", "-sha256", "-verify", str(ec_pub), "-signature", str(sig_der_file)],
                input=f"{hdr_b64}.{pay_b64}".encode("ascii"),
                capture_output=True,
                check=False,
            )
            self.assertEqual(verify.returncode, 0, verify.stderr.decode())

            # Deterministic DER edge cases: high-bit 33-byte r, short 31-byte s, oversized, trailing
            r_hi = b"\x00" + b"\x80" + b"\x11" * 31
            s_short = b"\x22" * 31
            valid_der = bytes([0x30, 2 + len(r_hi) + 2 + len(s_short), 0x02, len(r_hi)]) + r_hi + bytes([0x02, len(s_short)]) + s_short
            raw = ssl.der_to_raw_ecdsa(valid_der)
            self.assertEqual(raw[:32], b"\x80" + b"\x11" * 31)
            self.assertEqual(raw[32:], b"\x00" + b"\x22" * 31)

            with self.assertRaises(ssl.StoreSyncError):
                ssl.der_to_raw_ecdsa(valid_der + b"\x00")
            # Oversized (33-byte value without leading 0x00) -> StoreSyncError (not OverflowError)
            big = b"\x01" * 33
            bad_big_der = bytes([0x30, 2 + len(big) + 3, 0x02, len(big)]) + big + b"\x02\x01\x01"
            with self.assertRaises(ssl.StoreSyncError):
                ssl.der_to_raw_ecdsa(bad_big_der)

            rsa_p8 = tmp / "rsa.p8"
            rsa_pub = tmp / "rsa_pub.pem"
            subprocess.run(
                [openssl, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(rsa_p8)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [openssl, "pkey", "-in", str(rsa_p8), "-pubout", "-out", str(rsa_pub)],
                check=True,
                capture_output=True,
            )
            rs_jwt = ssl.sign_rs256_jwt(
                {"alg": "RS256", "typ": "JWT"},
                {"iss": "bot@example.iam.gserviceaccount.com", "iat": 100, "exp": 3700},
                rsa_p8.read_text(encoding="utf-8"),
            )
            rh, rp, rs = rs_jwt.split(".")
            rs_sig = tmp / "rsa.sig"
            rs_sig.write_bytes(base64.urlsafe_b64decode(rs + "=" * (-len(rs) % 4)))
            verify_rsa = subprocess.run(
                [openssl, "dgst", "-sha256", "-verify", str(rsa_pub), "-signature", str(rs_sig)],
                input=f"{rh}.{rp}".encode("ascii"),
                capture_output=True,
                check=False,
            )
            self.assertEqual(verify_rsa.returncode, 0, verify_rsa.stderr.decode())

    def test_parse_validate_update_counts_and_policy_checks(self) -> None:
        cfg = make_test_config()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Note: synthetic Play description intentionally contains "machine learning"
            # to verify "Mac" word-boundary check does not false-positive.
            bundle_dir = populate_synthetic_bundle(tmp, version="2.0.0", bad_counts=True)
            bundle = ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir,
                config=cfg,
                expected_version="2.0.0",
                update_counts=True,
                rules=TEST_RULES,
            )
            self.assertEqual(len(bundle.app_store_locales), 4)
            self.assertEqual(len(bundle.google_play_locales), 4)
            self.assertEqual(bundle.checked_field_count, 40)
            rewritten = (bundle_dir / "listing_copy.md").read_text(encoding="utf-8")
            self.assertIn("**Name** (28/30)", rewritten)

            with self.assertRaises(ssl.StoreSyncError) as ctx:
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir, config=cfg, expected_version="2.0.1"
                )
            self.assertIn("VERSION MISMATCH", str(ctx.exception))

            phone = bundle_dir / "upload/Google Play/Phone - English/1.png"
            original = phone.read_bytes()
            phone.write_bytes(make_minimal_png(320, 320))
            with self.assertRaisesRegex(ssl.StoreSyncError, "1080x1920"):
                ssl.load_and_validate_bundle(bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0")
            phone.write_bytes(original)

            bad_md = rewritten.replace("avatar,VRM", "avatar,VRM," + "猫" * 34)
            (bundle_dir / "listing_copy.md").write_text(bad_md, encoding="utf-8")
            with self.assertRaisesRegex(ssl.StoreSyncError, "LIMIT EXCEEDED"):
                ssl.load_and_validate_bundle(bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0")

            bad_md = rewritten
            bad_md = bad_md.replace("avatar,VRM", "avatar,\tVRM")
            bad_md = bad_md.replace("AI,VRM,3D,チャット", "AI、VRM,3D,チャット")
            bad_md = bad_md.replace("虚拟形象,VRM,离线", "虚拟形象，VRM,离线")
            bad_md = bad_md.replace("虛擬形象,VRM,離線", "虛擬形象;VRM,離線")
            bad_md = bad_md.replace(
                "Fresh update for 2.0.0.",
                "Your AI companion with no analytics and 0.4 Leaf.",
            )
            bad_md = bad_md.replace("on your phone", "on your Mac")
            (bundle_dir / "listing_copy.md").write_text(bad_md, encoding="utf-8")
            with self.assertRaises(ssl.StoreSyncError) as ctx2:
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0", rules=TEST_RULES
                )
            msg = str(ctx2.exception)
            self.assertIn("SPACE AFTER COMMA", msg)
            for locale in ("Japanese", "Chinese (Simplified)", "Chinese (Traditional)"):
                self.assertIn(f"INVALID KEYWORD SEPARATOR in [App Store: {locale}]", msg)
            self.assertIn("RETIRED TERM", msg)
            self.assertIn("PROHIBITED PRIVACY PHRASE", msg)
            self.assertIn("NUMERIC LEAF AMOUNT", msg)
            self.assertIn("PLAY-FORBIDDEN 'Mac'", msg)

            # Without the app's rules, only the store rules apply.
            with self.assertRaises(ssl.StoreSyncError) as ctx3:
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0"
                )
            msg3 = str(ctx3.exception)
            self.assertIn("PLAY-FORBIDDEN 'Mac'", msg3)
            for app_rule in ("RETIRED TERM", "PROHIBITED PRIVACY PHRASE", "NUMERIC LEAF AMOUNT"):
                self.assertNotIn(app_rule, msg3)

    def test_listing_rules_file_locales_and_urls(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(ssl.ListingRules.load(root), ssl.ListingRules())
            (root / "store").mkdir()
            (root / "store" / "listing_rules.json").write_text(
                json.dumps(TEST_RULES_JSON), encoding="utf-8"
            )
            loaded = ssl.ListingRules.load(root)
            self.assertEqual(loaded.retired_terms, ("companion", "相棒"))
            self.assertEqual(loaded.copyright_holder, "Example LLC")
            self.assertEqual(loaded.locales, ssl.LOCALE_KEYS)

        for bad in (
            {},
            {"schemaVersion": 2},
            {"schemaVersion": 1, "retiredTerm": ["typo"]},
            {"schemaVersion": 1, "locales": ["fr"]},
            {"schemaVersion": 1, "locales": ["ja", "ja"]},
            {"schemaVersion": 1, "locales": []},
            {"schemaVersion": 1, "retiredTerms": [""]},
            {"schemaVersion": 1, "forbiddenPatterns": [{"label": "X", "regex": "("}]},
            {"schemaVersion": 1, "forbiddenPatterns": [{"label": "X", "regex": "a", "extra": 1}]},
            {"schemaVersion": 1, "marketingPathPrefixes": {"ja": "ja/"}},
            {"schemaVersion": 1, "copyrightHolder": " "},
        ):
            with self.subTest(bad=bad), self.assertRaises(ssl.StoreSyncError):
                ssl.ListingRules.from_json(bad)

        # A Japanese-only app checks only its Japanese sections, at its own URLs.
        ja_only = ssl.ListingRules.from_json(
            {"schemaVersion": 1, "locales": ["ja"], "marketingPathPrefixes": {"ja": ""}}
        )
        with tempfile.TemporaryDirectory() as td:
            bundle_dir = populate_synthetic_bundle(Path(td), version="2.0.0")
            listing = bundle_dir / "listing_copy.md"
            text = listing.read_text(encoding="utf-8")
            listing.write_text(text[: text.index("## App Store: English")] +
                               text[text.index("## Google Play: Japanese"): text.index("## Google Play: English")],
                               encoding="utf-8")
            for lang in ("English", "Chinese (Simplified)", "Chinese (Traditional)"):
                shutil.rmtree(bundle_dir / "upload" / "App Store" / f"iPhone 6.3 inch - {lang}")
                shutil.rmtree(bundle_dir / "upload" / "Google Play" / f"Phone - {lang}")
            bundle = ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir, config=make_test_config(), expected_version="2.0.0", rules=ja_only
            )
            self.assertEqual([loc.locale for loc in bundle.app_store_locales], ["ja"])
            self.assertEqual([loc.locale for loc in bundle.google_play_locales], ["ja-JP"])
            self.assertEqual(bundle.app_store_locales[0].privacy_policy_url, "https://example.test/privacy/")
            with self.assertRaisesRegex(ssl.StoreSyncError, "MISSING SECTION"):
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir, config=make_test_config(), expected_version="2.0.0"
                )

    def test_default_copyright_comes_from_the_rules(self) -> None:
        creds = ssl.AppStoreCredentials(key_path=Path("k.p8"), key_id="1111111111",
                                        issuer_id="11111111-2222-3333-4444-555555555555")
        clock = lambda: 1_800_000_000.0  # 2027
        live = [{"attributes": {"appStoreState": "READY_FOR_SALE", "copyright": "2026 Live LLC"}}]
        with_holder = ssl.AppStoreConnectSync(credentials=creds, ios_bundle_id="com.example.app",
                                              clock=clock, copyright_holder="Example LLC")
        self.assertEqual(with_holder._inherit_defaults([])[0], "2027 Example LLC")
        without = ssl.AppStoreConnectSync(credentials=creds, ios_bundle_id="com.example.app", clock=clock)
        with self.assertRaisesRegex(ssl.StoreSyncError, "copyrightHolder"):
            without._inherit_defaults([])
        self.assertEqual(without._inherit_defaults(live)[0], "2026 Live LLC")

    def test_secrets_dir_is_required_outside_check_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle_dir = populate_synthetic_bundle(root, version="2.0.0")
            (root / "store" / "metadata").mkdir(parents=True)
            (root / "store" / "metadata" / "common.json").write_text(json.dumps({
                "iosBundleIdentifier": "com.example.app",
                "androidApplicationId": "com.example.app",
                "urls": {"marketing": "https://example.test/"},
            }), encoding="utf-8")
            argv = ["--bundle-dir", str(bundle_dir), "--repo-root", str(root), "--version", "2.0.0"]
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("STORE_SECRETS_DIR", None)
                with mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                        mock.patch("sys.stdout", new_callable=io.StringIO):
                    self.assertEqual(ssl.main(argv + ["--mode", "check"]), 0)
                    self.assertEqual(ssl.main(argv + ["--mode", "dry-run"]), 1)
                self.assertIn("STORE_SECRETS_DIR", err.getvalue())

    def test_image_validation_and_numeric_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for idx in range(1, 11):
                (d / f"{idx}.png").write_bytes(make_minimal_png(1206, 2622))
            assets = ssl.load_numbered_images(
                d,
                min_count=1,
                max_count=10,
                validate_dimensions=lambda w, h: (w, h) == (1206, 2622),
                dimension_description="1206x2622",
            )
            self.assertEqual(
                [a.upload_name for a in assets], [f"{i:02d}.png" for i in range(1, 11)]
            )

            # Gap fails
            (d / "5.png").unlink()
            with self.assertRaises(ssl.StoreSyncError) as ctx:
                ssl.load_numbered_images(
                    d,
                    min_count=1,
                    max_count=10,
                    validate_dimensions=lambda w, h: (w, h) == (1206, 2622),
                    dimension_description="1206x2622",
                )
            self.assertIn("Missing numbered screenshot 5", str(ctx.exception))

            broken = d / "incomplete.png"
            broken.write_bytes(make_minimal_png(1206, 2622)[:64])
            with self.assertRaisesRegex(ssl.StoreSyncError, "Unreadable image"):
                ssl.inspect_store_image(broken, index=1, upload_name="01.png",
                                        validate_dimensions=lambda w, h: True, dimension_description="any")

            # RGBA PNG and tRNS RGB PNG fail
            alpha_png = d / "alpha.png"
            alpha_png.write_bytes(make_minimal_png(1206, 2622, color_type=6))
            with self.assertRaises(ssl.StoreSyncError) as ctx2:
                ssl.inspect_store_image(
                    alpha_png,
                    index=1,
                    upload_name="01.png",
                    validate_dimensions=lambda w, h: (w, h) == (1206, 2622),
                    dimension_description="1206x2622",
                )
            self.assertIn("Non-RGB PNG", str(ctx2.exception))

            trns_png = d / "trns.png"
            trns_png.write_bytes(make_minimal_png(1206, 2622, include_trns=True))
            with self.assertRaises(ssl.StoreSyncError) as ctx3:
                ssl.inspect_store_image(
                    trns_png,
                    index=1,
                    upload_name="01.png",
                    validate_dimensions=lambda w, h: (w, h) == (1206, 2622),
                    dimension_description="1206x2622",
                )
            self.assertIn("tRNS", str(ctx3.exception))

            # Valid RGB JPEG with restart markers in its scan succeeds
            jpg = d / "ok.jpg"
            jpg.write_bytes(make_minimal_jpeg(1206, 2622, with_standalone_markers=True))
            asset = ssl.inspect_store_image(
                jpg,
                index=1,
                upload_name="01.jpg",
                validate_dimensions=lambda w, h: (w, h) == (1206, 2622),
                dimension_description="1206x2622",
            )
            self.assertEqual(asset.content_type, "image/jpeg")

            # Mismatched extension (.png holding JPEG bytes) fails
            misnamed = d / "bad.png"
            misnamed.write_bytes(make_minimal_jpeg(1206, 2622))
            with self.assertRaises(ssl.StoreSyncError) as ctx4:
                ssl.inspect_store_image(
                    misnamed,
                    index=1,
                    upload_name="01.png",
                    validate_dimensions=lambda w, h: (w, h) == (1206, 2622),
                    dimension_description="1206x2622",
                )
            self.assertIn("Extension mismatch", str(ctx4.exception))

    def test_transport_security_guards(self) -> None:
        # Non-HTTPS URL rejected before opening any socket/file
        with self.assertRaises(ssl.StoreSyncError):
            ssl.default_http_transport("GET", "http://example.test/api", {}, None, 5.0)
        with self.assertRaises(ssl.StoreSyncError):
            ssl.default_http_transport("GET", "file:///etc/passwd", {}, None, 5.0)
        # Redirect handler disables automatic redirects
        handler = ssl._NoRedirectHandler()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://evil.test"))
        # Bounded response reader rejects oversized streams
        with self.assertRaises(ssl.StoreSyncError):
            ssl._read_bounded(io.BytesIO(b"x" * 11), max_bytes=10, context="test")

    def test_credential_discovery_and_single_store_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sec = Path(td)
            (sec / "AuthKey_1111111111.p8").write_text("dummy", encoding="utf-8")
            (sec / "Agents_2222222222.p8").write_text("dummy", encoding="utf-8")
            (sec / "asc_issuer_id.txt").write_text(
                "11111111-2222-3333-4444-555555555555\n", encoding="utf-8"
            )
            creds = ssl.discover_app_store_credentials(secrets_dir=sec)
            self.assertEqual(creds.key_id, "2222222222")
            self.assertEqual(creds.key_path.name, "Agents_2222222222.p8")

            (sec / "Agents_2222222222.p8").unlink()
            creds2 = ssl.discover_app_store_credentials(secrets_dir=sec)
            self.assertEqual(creds2.key_id, "1111111111")

            (sec / "AuthKey_3333333333.p8").write_text("dummy", encoding="utf-8")
            with self.assertRaises(ssl.StoreSyncError) as ctx:
                ssl.discover_app_store_credentials(secrets_dir=sec)
            self.assertIn("Multiple AuthKey_*.p8", str(ctx.exception))

            (sec / "other.json").write_text('{"foo": "bar"}', encoding="utf-8")
            (sec / "play-sa.json").write_text(
                json.dumps(
                    {
                        "type": "service_account",
                        "client_email": "play@example.iam.gserviceaccount.com",
                        "private_key": "-----BEGIN PRIVATE KEY-----\nABC\n-----END PRIVATE KEY-----\n",
                    }
                ),
                encoding="utf-8",
            )
            gp = ssl.discover_google_play_credentials(secrets_dir=sec)
            self.assertEqual(gp.client_email, "play@example.iam.gserviceaccount.com")

            # Single-store config loads without requiring the other store's ID
            play_only = ssl.StoreMetadataConfig.load(
                sec, store="google-play", android_package="com.example.only"
            )
            self.assertEqual(play_only.android_package, "com.example.only")
            self.assertIsNone(play_only.ios_bundle_id)

    def test_app_store_dry_run_apply_idempotency_and_safety(self) -> None:
        openssl = ssl._openssl_bin()
        cfg = make_test_config()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bundle_dir = populate_synthetic_bundle(tmp, version="1.4.0", asc_count=2)
            bundle = ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir,
                config=cfg,
                expected_version="1.4.0",
                store="app-store",
            )
            ec_raw = tmp / "ec_raw.pem"
            ec_p8 = tmp / "Agents_TEST123456.p8"
            subprocess.run(
                [openssl, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ec_raw)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [openssl, "pkcs8", "-topk8", "-nocrypt", "-in", str(ec_raw), "-out", str(ec_p8)],
                check=True,
                capture_output=True,
            )
            creds = ssl.AppStoreCredentials(
                key_path=ec_p8,
                key_id="TEST123456",
                issuer_id="11111111-2222-3333-4444-555555555555",
            )

            # Start with ONLY live READY_FOR_DISTRIBUTION appInfo (no editable appInfo yet)
            # to prove pre-creation dry_run works without crashing.
            state: dict[str, Any] = {
                "next_id": 1,
                "versions": [
                    {
                        "id": "ver-mac-10",
                        "attributes": {
                            "platform": "MAC_OS",
                            "versionString": "1.0",
                            "appStoreState": "PREPARE_FOR_SUBMISSION",
                        },
                    },
                    {
                        "id": "ver-ios-130",
                        "attributes": {
                            "platform": "IOS",
                            "versionString": "1.3.0",
                            "appStoreState": "READY_FOR_SALE",
                            "copyright": "2026 Example LLC",
                            "releaseType": "MANUAL",
                        },
                    },
                ],
                "app_infos": [
                    {
                        "id": "ai-live",
                        "attributes": {"state": "READY_FOR_DISTRIBUTION"},
                    }
                ],
                "app_info_locs": {
                    "ai-live": {
                        "ja": {
                            "id": "ail-live-ja",
                            "attributes": {
                                "locale": "ja",
                                "name": "こかげ",
                                "subtitle": None,
                                "privacyPolicyUrl": "https://example.test/ja/privacy/",
                            },
                        }
                    }
                },
                "vlocs": {
                    "ver-ios-130": {
                        "ja": {"id": "vloc-130-ja", "attributes": {"locale": "ja"}}
                    }
                },
                "sets": {
                    "vloc-130-ja": {
                        "set-stale-65": {
                            "id": "set-stale-65",
                            "attributes": {"screenshotDisplayType": "APP_IPHONE_65"},
                        }
                    }
                },
                "shots": {
                    "set-stale-65": [
                        {
                            "id": "shot-old-1",
                            "attributes": {
                                "fileName": "old.png",
                                "sourceFileChecksum": "deadbeef",
                                "assetDeliveryState": {"state": "COMPLETE"},
                            },
                        }
                    ]
                },
                "storage_puts": 0,
                "poll_checks": 0,
                "mac_touched": False,
                "post_version_attempts": 0,
                "fail_post_500": False,
                "inject_http_upload_url": False,
            }

            def alloc(prefix: str) -> str:
                state["next_id"] += 1
                return f"{prefix}-{state['next_id']}"

            def fake_transport(
                method: str,
                url: str,
                headers: dict[str, str],
                body: bytes | None,
                timeout: float,
            ) -> tuple[int, bytes]:
                if url.startswith("https://storage.example.test/"):
                    self.assertNotIn("Authorization", headers)
                    self.assertEqual(headers.get("X-Upload-Token"), "tok")
                    state["storage_puts"] += 1
                    return 200, b""

                self.assertTrue(headers.get("Authorization", "").startswith("Bearer "))
                parsed = urllib.parse.urlsplit(url)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)
                req_json = json.loads(body.decode("utf-8")) if body else {}

                if "ver-mac-10" in path and method != "GET":
                    state["mac_touched"] = True

                if method == "GET" and path == "/v1/apps":
                    return 200, json.dumps(
                        {"data": [{"id": "app-1", "attributes": {"bundleId": "com.example.kokage"}}]}
                    ).encode()

                if method == "GET" and path == "/v1/apps/app-1/appStoreVersions":
                    plat = query.get("filter[platform]", [None])[0]
                    vs = [
                        v
                        for v in state["versions"]
                        if plat is None or v["attributes"]["platform"] == plat
                    ]
                    return 200, json.dumps({"data": vs}).encode()

                if method == "POST" and path == "/v1/appStoreVersions":
                    state["post_version_attempts"] += 1
                    if state["fail_post_500"]:
                        return 500, b'{"errors":[{"status":"500"}]}'
                    attrs = req_json["data"]["attributes"]
                    vid = alloc("ver-ios")
                    ver = {
                        "id": vid,
                        "attributes": {**attrs, "appStoreState": "PREPARE_FOR_SUBMISSION"},
                    }
                    state["versions"].append(ver)
                    # Creating a new version creates an editable PREPARE_FOR_SUBMISSION appInfo
                    state["app_infos"].append(
                        {"id": "ai-edit", "attributes": {"state": "PREPARE_FOR_SUBMISSION"}}
                    )
                    state["app_info_locs"]["ai-edit"] = {
                        "ja": {
                            "id": "ail-edit-ja",
                            "attributes": {
                                "locale": "ja",
                                "name": "こかげ",
                                "subtitle": None,
                                "privacyPolicyUrl": "https://example.test/ja/privacy/",
                            },
                        }
                    }
                    cloned_vloc_id = alloc("vloc")
                    state["vlocs"][vid] = {
                        "ja": {"id": cloned_vloc_id, "attributes": {"locale": "ja"}}
                    }
                    cloned_set_id = alloc("set-stale")
                    state["sets"][cloned_vloc_id] = {
                        cloned_set_id: {
                            "id": cloned_set_id,
                            "attributes": {"screenshotDisplayType": "APP_IPHONE_65"},
                        }
                    }
                    state["shots"][cloned_set_id] = [
                        {
                            "id": alloc("shot-old"),
                            "attributes": {
                                "fileName": "old.png",
                                "sourceFileChecksum": "deadbeef",
                                "assetDeliveryState": {"state": "COMPLETE"},
                            },
                        }
                    ]
                    return 201, json.dumps({"data": ver}).encode()

                if method == "GET" and path == "/v1/apps/app-1/appInfos":
                    return 200, json.dumps({"data": state["app_infos"]}).encode()

                if method == "GET" and path.endswith("/appInfoLocalizations"):
                    ai_id = path.split("/")[3]
                    return 200, json.dumps(
                        {"data": list(state["app_info_locs"].get(ai_id, {}).values())}
                    ).encode()

                if method == "PATCH" and path.startswith("/v1/appInfoLocalizations/"):
                    lid = path.rsplit("/", 1)[1]
                    for by_loc in state["app_info_locs"].values():
                        for loc_obj in by_loc.values():
                            if loc_obj["id"] == lid:
                                loc_obj["attributes"].update(req_json["data"]["attributes"])
                                return 200, json.dumps({"data": loc_obj}).encode()
                    return 404, b"{}"

                if method == "POST" and path == "/v1/appInfoLocalizations":
                    attrs = req_json["data"]["attributes"]
                    ai_id = req_json["data"]["relationships"]["appInfo"]["data"]["id"]
                    loc_obj = {"id": alloc("ail"), "attributes": dict(attrs)}
                    state["app_info_locs"].setdefault(ai_id, {})[attrs["locale"]] = loc_obj
                    return 201, json.dumps({"data": loc_obj}).encode()

                if method == "GET" and path.endswith("/appStoreVersionLocalizations"):
                    vid = path.split("/")[3]
                    return 200, json.dumps(
                        {"data": list(state["vlocs"].get(vid, {}).values())}
                    ).encode()

                if method == "PATCH" and path.startswith("/v1/appStoreVersionLocalizations/"):
                    lid = path.rsplit("/", 1)[1]
                    for by_loc in state["vlocs"].values():
                        for vloc_obj in by_loc.values():
                            if vloc_obj["id"] == lid:
                                vloc_obj["attributes"].update(req_json["data"]["attributes"])
                                return 200, json.dumps({"data": vloc_obj}).encode()
                    return 404, b"{}"

                if method == "POST" and path == "/v1/appStoreVersionLocalizations":
                    attrs = req_json["data"]["attributes"]
                    vid = req_json["data"]["relationships"]["appStoreVersion"]["data"]["id"]
                    lid = alloc("vloc")
                    obj = {"id": lid, "attributes": dict(attrs)}
                    state["vlocs"].setdefault(vid, {})[attrs["locale"]] = obj
                    state["sets"].setdefault(lid, {})
                    return 201, json.dumps({"data": obj}).encode()

                if method == "GET" and path.endswith("/appScreenshotSets"):
                    lid = path.split("/")[3]
                    return 200, json.dumps(
                        {"data": list(state["sets"].get(lid, {}).values())}
                    ).encode()

                if method == "POST" and path == "/v1/appScreenshotSets":
                    lid = req_json["data"]["relationships"]["appStoreVersionLocalization"]["data"]["id"]
                    sid = alloc("set")
                    obj = {"id": sid, "attributes": dict(req_json["data"]["attributes"])}
                    state["sets"].setdefault(lid, {})[sid] = obj
                    state["shots"][sid] = []
                    return 201, json.dumps({"data": obj}).encode()

                if method == "DELETE" and path.startswith("/v1/appScreenshotSets/"):
                    sid = path.rsplit("/", 1)[1]
                    for sets_map in state["sets"].values():
                        sets_map.pop(sid, None)
                    state["shots"].pop(sid, None)
                    return 204, b""

                if method == "GET" and path.endswith("/appScreenshots"):
                    sid = path.split("/")[3]
                    shots = state["shots"].get(sid, [])
                    if shots and shots[0]["attributes"]["assetDeliveryState"]["state"] == "UPLOAD_COMPLETE":
                        state["poll_checks"] += 1
                        if state["poll_checks"] > 8:
                            for s in shots:
                                s["attributes"]["assetDeliveryState"] = {"state": "COMPLETE"}
                    return 200, json.dumps({"data": shots}).encode()

                if method == "POST" and path == "/v1/appScreenshots":
                    sid = req_json["data"]["relationships"]["appScreenshotSet"]["data"]["id"]
                    attrs = req_json["data"]["attributes"]
                    shot_id = alloc("shot")
                    upload_scheme = "http" if state["inject_http_upload_url"] else "https"
                    obj = {
                        "id": shot_id,
                        "attributes": {
                            "fileName": attrs["fileName"],
                            "fileSize": attrs["fileSize"],
                            "sourceFileChecksum": None,
                            "assetDeliveryState": {"state": "AWAITING_UPLOAD"},
                            "uploadOperations": [
                                {
                                    "method": "PUT",
                                    "url": f"{upload_scheme}://storage.example.test/{shot_id}?sig=secret",
                                    "offset": 0,
                                    "length": attrs["fileSize"],
                                    "requestHeaders": [
                                        {"name": "X-Upload-Token", "value": "tok"}
                                    ],
                                }
                            ],
                        },
                    }
                    state["shots"].setdefault(sid, []).append(obj)
                    return 201, json.dumps({"data": obj}).encode()

                if method == "PATCH" and path.startswith("/v1/appScreenshots/"):
                    shot_id = path.rsplit("/", 1)[1]
                    for shot_list in state["shots"].values():
                        for shot in shot_list:
                            if shot["id"] == shot_id:
                                shot["attributes"]["sourceFileChecksum"] = req_json["data"]["attributes"]["sourceFileChecksum"]
                                shot["attributes"]["assetDeliveryState"] = {"state": "UPLOAD_COMPLETE"}
                                return 200, json.dumps({"data": shot}).encode()
                    return 404, b"{}"

                if method == "DELETE" and path.startswith("/v1/appScreenshots/"):
                    shot_id = path.rsplit("/", 1)[1]
                    for sid, shot_list in state["shots"].items():
                        state["shots"][sid] = [s for s in shot_list if s["id"] != shot_id]
                    return 204, b""

                if method == "PATCH" and path.endswith("/relationships/appScreenshots"):
                    sid = path.split("/")[3]
                    order = [item["id"] for item in req_json["data"]]
                    by_id = {s["id"]: s for s in state["shots"][sid]}
                    state["shots"][sid] = [by_id[i] for i in order]
                    return 204, b""

                raise AssertionError(f"Unhandled request: {method} {url}")

            logs: list[str] = []
            now_t = [1_700_000_000.0]

            def fake_sleep(sec: float) -> None:
                now_t[0] += sec

            asc = ssl.AppStoreConnectSync(
                credentials=creds,
                ios_bundle_id="com.example.kokage",
                transport=fake_transport,
                clock=lambda: now_t[0],
                sleep=fake_sleep,
                log=logs.append,
            )

            for foreign in ("https://storage.example.test/page", "https://api.appstoreconnect.apple.com:444/page",
                            "https://user@api.appstoreconnect.apple.com/page"):
                with self.assertRaisesRegex(ssl.StoreSyncError, "ASC API origin"):
                    asc._get(foreign)

            # 1. Pre-creation dry_run succeeds even before any editable appInfo exists
            asc.dry_run(bundle, "1.4.0")
            self.assertEqual(state["storage_puts"], 0)
            self.assertFalse(state["mac_touched"])

            # 2. Non-idempotent POST must NOT retry on HTTP 500
            state["fail_post_500"] = True
            with self.assertRaises(ssl.StoreHttpError):
                asc.apply(bundle, "1.4.0", poll_seconds=60.0)
            self.assertEqual(state["post_version_attempts"], 1)
            state["fail_post_500"] = False

            # 3. Non-HTTPS uploadOperations URL rejected before transport call
            state["inject_http_upload_url"] = True
            with self.assertRaises(ssl.StoreSyncError) as ctx_http:
                asc.apply(bundle, "1.4.0", poll_seconds=60.0)
            self.assertIn("non-HTTPS", str(ctx_http.exception))
            self.assertEqual(state["storage_puts"], 0)
            state["inject_http_upload_url"] = False

            # 4. Full apply succeeds (clears stale APP_IPHONE_65 + uploads 16 shots)
            asc.apply(bundle, "1.4.0", poll_seconds=60.0)
            self.assertEqual(state["storage_puts"], 16)
            self.assertFalse(state["mac_touched"])
            ios_140 = next(
                v for v in state["versions"] if v["attributes"]["versionString"] == "1.4.0"
            )
            ja_vloc_id = state["vlocs"][ios_140["id"]]["ja"]["id"]
            self.assertEqual(
                {s["attributes"]["screenshotDisplayType"] for s in state["sets"][ja_vloc_id].values()},
                {"APP_IPHONE_61", "APP_IPAD_PRO_3GEN_129"},
            )

            # 5. Even if an existing COMPLETE screenshot has a different fileName with
            # matching MD5, rerun skips upload AND verify() passes cleanly.
            any_set = next(iter(state["sets"][ja_vloc_id]))
            state["shots"][any_set][0]["attributes"]["fileName"] = "legacy_name.png"
            asc.apply(bundle, "1.4.0", poll_seconds=60.0)
            self.assertEqual(state["storage_puts"], 16)

            # 6. Non-editable version state refuses apply
            ios_140["attributes"]["appStoreState"] = "WAITING_FOR_REVIEW"
            with self.assertRaises(ssl.StoreSyncError) as ctx_state:
                asc.apply(bundle, "1.4.0", poll_seconds=60.0)
            self.assertIn("not editable", str(ctx_state.exception))

    def test_google_play_dry_run_apply_verify_and_error_cleanup(self) -> None:
        openssl = ssl._openssl_bin()
        cfg = make_test_config()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bundle_dir = populate_synthetic_bundle(tmp, version="1.4.0", play_count=2)
            bundle = ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir,
                config=cfg,
                expected_version="1.4.0",
                store="google-play",
            )
            rsa_p8 = tmp / "rsa.p8"
            subprocess.run(
                [openssl, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(rsa_p8)],
                check=True,
                capture_output=True,
            )
            creds = ssl.GooglePlayCredentials(
                service_account_path=tmp / "sa.json",
                client_email="bot@example.iam.gserviceaccount.com",
                private_key_pem=rsa_p8.read_text(encoding="utf-8"),
                token_uri="https://oauth2.googleapis.com/token",
            )

            calls: list[tuple[str, str, str]] = []
            stored_listings: dict[str, dict[str, Any]] = {}
            stored_images: dict[tuple[str, str], list[dict[str, Any]]] = {}
            track_releases: list[dict[str, Any]] = [
                {"name": "1.4.0", "status": "draft", "versionCodes": ["15"],
                 "releaseNotes": [{"language": "fr-FR", "text": "Brouillon"}]},
                {"name": "rolling", "status": "inProgress", "versionCodes": ["14"]}
            ]
            fail_validate = [False]
            fail_delete = [False]

            def fake_transport(
                method: str,
                url: str,
                headers: dict[str, str],
                body: bytes | None,
                timeout: float,
            ) -> tuple[int, bytes]:
                if url == "https://oauth2.googleapis.com/token":
                    return 200, json.dumps({"access_token": "gp-tok", "expires_in": 3600}).encode()
                self.assertEqual(headers.get("Authorization"), "Bearer gp-tok")
                parsed = urllib.parse.urlsplit(url)
                path = parsed.path
                query = parsed.query
                calls.append((method, path, query))

                if method == "POST" and path.endswith("/edits"):
                    return 200, json.dumps({"id": "edit-1"}).encode()
                if "/edits/edit-1/listings/" in path:
                    tail = path.split("/edits/edit-1/listings/", 1)[1].split("/")
                    if len(tail) == 1:
                        lang = tail[0]
                        if method == "PUT":
                            stored_listings[lang] = json.loads(body.decode("utf-8"))
                            return 200, body or b"{}"
                        if method == "GET":
                            return 200, json.dumps(stored_listings[lang]).encode()
                    elif len(tail) == 2:
                        lang, img_type = tail
                        if method == "DELETE":
                            stored_images[(lang, img_type)] = []
                            return 200, b"{}"
                        if method == "POST":
                            self.assertTrue(path.startswith("/upload/androidpublisher/v3/"))
                            self.assertEqual(query, "uploadType=media")
                            sha = hashlib.sha256(body or b"").hexdigest()
                            stored_images.setdefault((lang, img_type), []).append({"sha256": sha})
                            return 200, json.dumps({"image": {"sha256": sha}}).encode()
                        if method == "GET":
                            return 200, json.dumps(
                                {"images": stored_images.get((lang, img_type), [])}
                            ).encode()
                if method == "GET" and path.endswith("/tracks/internal"):
                    return 200, json.dumps({"track": "internal", "releases": track_releases}).encode()
                if method == "PUT" and path.endswith("/tracks/internal"):
                    doc = json.loads(body.decode("utf-8"))
                    track_releases[:] = doc["releases"]
                    return 200, body or b"{}"
                if method == "POST" and path.endswith(":validate"):
                    if fail_validate[0]:
                        return 400, b'{"error":{"message":"bad edit"}}'
                    return 200, json.dumps({"id": "edit-1"}).encode()
                if method == "POST" and path.endswith(":commit"):
                    return 200, json.dumps({"id": "edit-1"}).encode()
                if method == "DELETE" and path.endswith("/edits/edit-1"):
                    if fail_delete[0]:
                        return 400, b'{"error":{"message":"expired"}}'
                    return 204, b""
                raise AssertionError(f"Unhandled Play request: {method} {url}")

            gp = ssl.GooglePlaySync(
                credentials=creds,
                package_name="com.example.kokage",
                transport=fake_transport,
                sleep=lambda _s: None,
                log=lambda _m: None,
            )
            gp.dry_run(bundle, play_track="internal", version_code="15")
            self.assertIn(
                ("POST", "/androidpublisher/v3/applications/com.example.kokage/edits/edit-1:validate", ""),
                calls,
            )
            self.assertFalse(any(p.endswith(":commit") for _, p, _ in calls))
            self.assertIn(
                ("DELETE", "/androidpublisher/v3/applications/com.example.kokage/edits/edit-1", ""),
                calls,
            )

            calls.clear()
            gp.apply(bundle, play_track="internal", version_code="15")
            self.assertFalse(any(path.endswith(":commit") for _, path, _ in calls))
            self.assertFalse(any(m == "DELETE" and path.endswith("/edit-1") for m, path, _ in calls))
            self.assertEqual(len(track_releases[0]["releaseNotes"]), 5)
            self.assertIn({"language": "fr-FR", "text": "Brouillon"}, track_releases[0]["releaseNotes"])
            self.assertNotIn("releaseNotes", track_releases[1])
            calls.clear()
            gp.verify(bundle, edit_id="edit-1", play_track="internal", version_code="15")
            self.assertFalse(any(path.endswith("/edits") or path.endswith("/edit-1") for _, path, _ in calls))
            with self.assertRaisesRegex(ssl.StoreSyncError, "Expected one draft"):
                gp.dry_run(bundle, play_track="internal", version_code="14")
            gp.apply(bundle, send_for_review=True)
            self.assertTrue(any(path.endswith(":commit") and query == "changesInReviewBehavior=ERROR_IF_IN_REVIEW"
                                for _, path, query in calls))
            for image_type in ("phoneScreenshots", "featureGraphic"):
                image = stored_images[(bundle.google_play_locales[0].locale, image_type)][0]
                digest = image.pop("sha256")
                with self.assertRaisesRegex(ssl.StoreSyncError, "sha256 mismatch"):
                    gp.verify(bundle, edit_id="edit-1")
                image["sha256"] = digest

            with mock.patch.object(gp, "_upload_image", side_effect=KeyboardInterrupt):
                calls.clear()
                with self.assertRaises(KeyboardInterrupt):
                    gp.apply(bundle)
                self.assertTrue(any(m == "DELETE" and path.endswith("/edit-1") for m, path, _ in calls))

            # Cleanup failure in finally: must NOT mask the original validate error
            fail_validate[0] = True
            fail_delete[0] = True
            with self.assertRaises(ssl.StoreHttpError) as ctx_err:
                gp.dry_run(bundle)
            self.assertIn("bad edit", str(ctx_err.exception))

    def test_compose_screenshots_end_to_end_and_missing_fail_closed(self) -> None:
        style = cs.ComposeStyle(archive_prefix="example", fonts={"fallback": find_test_font()})
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as repo:
            repo_root = Path(repo)
            bundle = Path(td)
            for dev, size in (
                ("iphone", (1206, 2622)),
                ("ipad", (2064, 2752)),
                ("android", (1080, 1920)),
            ):
                (bundle / "raw" / dev).mkdir(parents=True, exist_ok=True)
                for loc in ("ja", "en"):
                    img = Image.new("RGB", (size[0] // 4, size[1] // 4), (40, 80, 70))
                    img.save(bundle / "raw" / dev / f"{loc}_01_chat.png")
            icon = bundle / "icon.png"
            Image.new("RGB", (256, 256), (90, 160, 130)).save(icon)
            captions = bundle / "captions.json"
            captions.write_text(
                json.dumps(
                    {
                        "slots": ["01_chat"],
                        "wordmarks": {"ja": "サンプル", "en": "Example"},
                        "captions": {
                            "ja": {"01_chat": ["テスト1行目", "テスト2行目"]},
                            "en": {"01_chat": ["Line one", "Line two"]},
                        },
                    }
                ),
                encoding="utf-8",
            )
            res = cs.build_bundle(
                bundle_dir=bundle,
                captions_path=captions,
                icon_path=icon,
                repo_root=repo_root,
                style=style,
            )
            self.assertEqual(res["composed_screenshots"], 6)
            self.assertEqual(res["feature_graphics"], 2)
            self.assertEqual(res["app_store_zip_entries"], 4)
            self.assertEqual(res["google_play_zip_entries"], 4)
            self.assertTrue((bundle / "overview.png").is_file())
            with Image.open(bundle / "upload/App Store/iPhone 6.3 inch - English/1.png") as im:
                self.assertEqual((im.size, im.mode), ((1206, 2622), "RGB"))
            with Image.open(bundle / "upload/Google Play/Feature graphic/English.png") as im:
                self.assertEqual((im.size, im.mode), ((1024, 500), "RGB"))
            with zipfile.ZipFile(bundle / "example-app-store-screenshots.zip") as zf:
                self.assertEqual(len(zf.namelist()), 4)

            products = ("final", "upload", "overview.png", "example-app-store-screenshots.zip",
                        "example-google-play-screenshots.zip")
            previous = {name: (bundle / name).stat().st_ino for name in products}
            rename = Path.rename
            interrupted = False
            def interrupt_install(src, dst):
                nonlocal interrupted
                if not interrupted and src.name == "upload" and dst == bundle / "upload":
                    interrupted = True
                    raise KeyboardInterrupt
                return rename(src, dst)
            with mock.patch.object(Path, "rename", interrupt_install), self.assertRaises(KeyboardInterrupt):
                cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon, repo_root=repo_root, style=style)
            self.assertEqual(previous, {name: (bundle / name).stat().st_ino for name in products})

            original_spec = captions.read_text()
            for slots in (["01_chat", "01_chat"], ["../out"]):
                spec = json.loads(original_spec)
                spec["slots"] = slots
                captions.write_text(json.dumps(spec))
                with self.assertRaisesRegex(ValueError, "unique filename"):
                    cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon, repo_root=repo_root, style=style)
            captions.write_text(original_spec)
            old_zip = (bundle / "example-app-store-screenshots.zip").read_bytes()
            (bundle / "raw/android/ja_01_chat.png").write_bytes(b"broken")
            with self.assertRaises(OSError):
                cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon, repo_root=repo_root, style=style)
            self.assertEqual(old_zip, (bundle / "example-app-store-screenshots.zip").read_bytes())

            # Missing raw capture fails closed and does NOT delete prior upload/ output
            (bundle / "raw/android/ja_01_chat.png").unlink()
            with self.assertRaises(FileNotFoundError):
                cs.build_bundle(
                    bundle_dir=bundle,
                    captions_path=captions,
                    icon_path=icon,
                    repo_root=repo_root,
                    style=style,
                )
            self.assertTrue((bundle / "upload/App Store/iPhone 6.3 inch - English/1.png").is_file())


    def test_compose_style_from_rules_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(cs.ComposeStyle.load(root), cs.ComposeStyle())
            (root / "store").mkdir()
            (root / "store" / "listing_rules.json").write_text(json.dumps({
                "schemaVersion": 1,
                "compose": {
                    "colors": {"top": "#182E28", "text": "#ecf6f1"},
                    "fonts": {"wordmark": "fonts/Wordmark.ttf"},
                    "icon": "icon.png",
                    "archivePrefix": "my-app",
                    "defaultWordmark": "My App",
                    "featureSceneBox": [0, 0, 1000, 800],
                },
            }), encoding="utf-8")
            style = cs.ComposeStyle.load(root)
            self.assertEqual(style.colors["top"], (24, 46, 40))
            self.assertEqual(style.colors["text"], (236, 246, 241))
            self.assertEqual(style.colors["bottom"], cs.DEFAULT_COLORS["bottom"])
            self.assertEqual((style.icon, style.archive_prefix, style.default_wordmark),
                             ("icon.png", "my-app", "My App"))
            self.assertEqual(style.feature_scene_box, (0, 0, 1000, 800))
            # The sync rules accept the same file.
            ssl.ListingRules.load(root)

        for bad in (
            {"colour": {}},
            {"colors": {"top": "green"}},
            {"colors": {"shadow": "#000000"}},
            {"fonts": {"ko": "a.ttf"}},
            {"archivePrefix": "My App"},
            {"featureSceneBox": [10, 10, 5, 20]},
            {"featureSceneBox": [0, 0, 3000, 100]},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cs.ComposeStyle.from_json(bad)

    def test_compose_needs_a_wordmark_for_feature_graphics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bundle = Path(td)
            for dev, size in (("iphone", (1206, 2622)), ("ipad", (2064, 2752)), ("android", (1080, 1920))):
                (bundle / "raw" / dev).mkdir(parents=True)
                Image.new("RGB", (size[0] // 4, size[1] // 4)).save(bundle / "raw" / dev / "en_01.png")
            icon = bundle / "icon.png"
            Image.new("RGB", (64, 64)).save(icon)
            captions = bundle / "captions.json"
            captions.write_text(json.dumps({"slots": ["01"], "captions": {"en": {"01": ["Line"]}}}))
            style = cs.ComposeStyle(fonts={"fallback": find_test_font()})
            with self.assertRaisesRegex(ValueError, "No wordmark"):
                cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon,
                                repo_root=bundle, style=style)
            named = cs.ComposeStyle(fonts={"fallback": find_test_font()}, default_wordmark="Example")
            res = cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon,
                                  repo_root=bundle, style=named)
            self.assertEqual(res["feature_graphics"], 1)
            self.assertTrue((bundle / "store-app-store-screenshots.zip").is_file())


if __name__ == "__main__":
    unittest.main()
