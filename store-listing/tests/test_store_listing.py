"""Offline unit tests for store_listing.sync_store_listing and store_listing.compose_screenshots."""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import functools
import os
import shutil
import subprocess
import struct
import sys
import tempfile
import unittest
from unittest import mock
import urllib.parse
import zipfile
import zlib
from pathlib import Path
from typing import Any

from PIL import Image

from store_listing import app_store_policy as asp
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
# An app whose website has one path per language.
PREFIXED_RULES = ssl.ListingRules.from_json({
    "schemaVersion": 1,
    "marketingPathPrefixes": {"ja": "/ja", "en": "", "zhs": "/zh-hans", "zht": "/zh-hant"},
})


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
在设备上本地离线运行，或使用 Kokage Cloud 即刻开聊。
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
在裝置上本機離線執行，或使用 Kokage Cloud 即刻開聊。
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


def png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    chunks, offset = [], 8
    while offset < len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        chunks.append((data[offset + 4:offset + 8], data[offset + 8:offset + 8 + length]))
        offset += 12 + length
    return chunks


def png_from_chunks(chunks: list[tuple[bytes, bytes]]) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)

    return b"\x89PNG\r\n\x1a\n" + b"".join(chunk(kind, payload) for kind, payload in chunks)


def generate_ec_p8(tmp: Path, name: str = "Agents_TEST123456.p8") -> Path:
    openssl = ssl._openssl_bin()
    ec_raw = tmp / f"{name}.raw.pem"
    ec_p8 = tmp / name
    subprocess.run([openssl, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ec_raw)],
                   check=True, capture_output=True)
    subprocess.run([openssl, "pkcs8", "-topk8", "-nocrypt", "-in", str(ec_raw), "-out", str(ec_p8)],
                   check=True, capture_output=True)
    return ec_p8


def generate_rsa_pem(tmp: Path) -> str:
    rsa_p8 = tmp / "rsa.p8"
    subprocess.run([ssl._openssl_bin(), "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                    "-out", str(rsa_p8)], check=True, capture_output=True)
    return rsa_p8.read_text(encoding="utf-8")


def write_compose_raws(bundle: Path, iphone_dir: str, locales: tuple[str, ...], slots: tuple[str, ...]) -> None:
    for dev, size in ((iphone_dir, (1206, 2622)), ("ipad", (2064, 2752)), ("android", (1080, 1920))):
        (bundle / "raw" / dev).mkdir(parents=True, exist_ok=True)
        for loc in locales:
            for slot in slots:
                Image.new("RGB", (size[0] // 4, size[1] // 4), (30, 55, 85)).save(
                    bundle / "raw" / dev / f"{loc}_{slot}.png")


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

            bad_md = rewritten.replace("avatar,VRM", "avatar,VRM," + "猫" * 100)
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
                rules=PREFIXED_RULES,
            )
            self.assertEqual(
                (bundle.app_store_locales[0].marketing_url, bundle.app_store_locales[0].privacy_policy_url,
                 bundle.app_store_locales[0].support_url),
                ("https://example.test/ja/", "https://example.test/ja/privacy/",
                 "https://example.test/ja/support/"),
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


    # ----- Ported from the second fork of the tool -----

    def test_listing_aliases_annotated_counts_and_placeholders(self) -> None:
        cfg = make_test_config()
        with tempfile.TemporaryDirectory() as td:
            bundle_dir = populate_synthetic_bundle(Path(td), version="2.0.0", bad_counts=True)
            listing = bundle_dir / "listing_copy.md"
            text = listing.read_text(encoding="utf-8")
            text = text.replace("## App Store: Japanese\n", "## App Store: Japanese (`ja`)\n")
            text = text.replace("## App Store: English (U.S.)\n", "## App Store:   English (`en-US`)\n")
            text = text.replace("## Google Play: Chinese (Traditional, zh-TW)\n",
                                "## Google Play: Chinese (Traditional)\n")
            text = text.replace("**Name** (0/30)", "**Name** (0/30; bare `Kokage` is 6/30 if available)")
            listing.write_text(text, encoding="utf-8")
            bundle = ssl.load_and_validate_bundle(bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0",
                                                  update_counts=True, rules=TEST_RULES)
            self.assertEqual(len(bundle.app_store_locales), 4)
            self.assertEqual(len(bundle.google_play_locales), 4)
            rewritten = listing.read_text(encoding="utf-8")
            self.assertIn("**Name** (28/30; bare `Kokage` is 6/30 if available)", rewritten)
            # Keywords count characters, as App Store Connect does, not UTF-8 bytes (22).
            self.assertIn("**キーワード** (14/100)", rewritten)

            def problems(edit: Any) -> str:
                listing.write_text(edit(rewritten), encoding="utf-8")
                with self.assertRaises(ssl.StoreSyncError) as ctx:
                    ssl.load_and_validate_bundle(bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0",
                                                 rules=TEST_RULES)
                return str(ctx.exception)

            # 100 Japanese characters (300 UTF-8 bytes) fit; 101 do not.
            fits = ",".join(["スキャン"] * 20) + "ン"
            self.assertEqual((len(fits), len(fits.encode("utf-8"))), (100, 262))
            listing.write_text(rewritten.replace("AI,VRM,3D,チャット", fits), encoding="utf-8")
            ssl.load_and_validate_bundle(bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0",
                                         rules=TEST_RULES)
            msg = problems(lambda t: t.replace("AI,VRM,3D,チャット", fits + "ン"))
            self.assertIn("LIMIT EXCEEDED [App Store: Japanese (ja)] キーワード: 101/100", msg)

            msg = problems(lambda t: t.replace("本地或云端语音聊天", "<PUBLIC_SUPPORT_URL>").replace(
                "Talk with a 3D AI character", "PENDING_OWNER_PRICE Talk"))
            self.assertIn("UNRESOLVED PLACEHOLDER '<PUBLIC_SUPPORT_URL>' in [App Store: Chinese (Simplified)]", msg)
            self.assertIn("UNRESOLVED PLACEHOLDER 'PENDING_OWNER_PRICE'", msg)

            msg = problems(lambda t: t.replace("端末内でもクラウドでも\n", "   \n", 1))
            self.assertIn("EMPTY FIELD [App Store: Japanese (ja)] サブタイトル", msg)

            msg = problems(lambda t: t.replace(
                "こかげはスマートフォンで3DのAIキャラクターと話せるアプリです。",
                "iPhoneでもiOSとiPadOS、macOSでも使えます。"))
            for term in ("iPhone", "iOS", "iPadOS", "macOS"):
                self.assertIn(f"PLAY-FORBIDDEN '{term}' in [Google Play: Japanese]", msg)
            self.assertNotIn("PLAY-FORBIDDEN 'Mac'", msg)  # "machine learning" in English

            msg = problems(lambda t: t + "\n## App Store: Japanese\n\n**名前** (6/30)\n\n```\nこかげ\n```\n")
            self.assertIn("DUPLICATE SECTION for App Store: Japanese via aliases", msg)

            msg = problems(lambda t: t + "\n## Google Play: Japanese\n\n**アプリ名** (3/30)\n\n```\nこかげ\n```\n")
            self.assertIn("DUPLICATE SECTION '## Google Play: Japanese'", msg)
            self.assertIn("DUPLICATE FIELD '**アプリ名**' in '## Google Play: Japanese'", msg)

            msg = problems(lambda t: t.replace(
                "**What's New in 2.0.0**",
                "**What's New in 2.0.1** (1/4000)\n\n```\nOld.\n```\n\n**What's New in 2.0.0**"))
            self.assertIn("DUPLICATE FIELD starting with '**What's New' in '## App Store: English (en-US)'", msg)
            self.assertIn("VERSION MISMATCH", msg)

        self.assertEqual(ssl.SEMVER_IN_LABEL_RE.search("このバージョンの新機能（1.4.0）").group(1), "1.4.0")
        self.assertEqual(ssl.SEMVER_IN_LABEL_RE.search("What's New in 10.4.0").group(1), "10.4.0")
        self.assertIsNone(ssl.SEMVER_IN_LABEL_RE.search("Build 1.4.0.2"))
        self.assertIsNone(ssl.SEMVER_IN_LABEL_RE.search("Build 2.1.4.0"))

    def test_png_chunks_that_pillow_does_not_check(self) -> None:
        def inspect(path: Path) -> ssl.StoreImageAsset:
            return ssl.inspect_store_image(path, index=1, upload_name="01.png",
                                           validate_dimensions=lambda w, h: True, dimension_description="any")

        chunks = png_chunks(make_minimal_png(64, 128))
        trns = (b"tRNS", b"\x00\x00\x00\x00\x00\x00")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cases = {
                "trns_after_idat.png": (png_from_chunks(chunks[:-1] + [trns, chunks[-1]]), "tRNS"),
                "iend_with_data.png": (png_from_chunks(chunks[:-1] + [(b"IEND", b"x")]), "IEND length"),
                "no_iend.png": (png_from_chunks(chunks[:-1]), "truncated"),
                "gray.jpg": (None, "Non-RGB JPEG"),
                "no_eoi.jpg": (make_minimal_jpeg(64, 128)[:-2], "truncated"),
                "empty.png": (b"", "out of bounds"),
            }
            gray = io.BytesIO()
            Image.new("L", (64, 128)).save(gray, format="JPEG")
            for name, (data, expected) in cases.items():
                path = tmp / name
                path.write_bytes(gray.getvalue() if data is None else data)
                with self.subTest(name=name), self.assertRaisesRegex(ssl.StoreSyncError, expected):
                    inspect(path)
            ok = tmp / "ok.png"
            ok.write_bytes(png_from_chunks(chunks) + b"trailing bytes after IEND")
            self.assertEqual(inspect(ok).content_type, "image/png")

    def test_metadata_urls_pending_values_and_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            meta = repo / "store" / "metadata"
            meta.mkdir(parents=True)
            common = meta / "common.json"

            def write(urls: dict[str, Any], **extra: Any) -> None:
                common.write_text(json.dumps({"iosBundleIdentifier": "com.example.app",
                                              "androidApplicationId": "com.example.app",
                                              "urls": urls, **extra}), encoding="utf-8")

            pending = {"marketing": "PENDING_OWNER_PUBLIC_URL", "privacy": "PENDING_OWNER_PRIVACY_URL",
                       "support": "PENDING_OWNER_SUPPORT_URL"}
            write(pending, distributingEntity="Example LLC")
            cfg = ssl.StoreMetadataConfig.load(repo, require_marketing_origin=False)
            self.assertEqual(cfg.app_store_urls(None), (None, None, None))
            self.assertEqual(cfg.distributing_entity, "Example LLC")
            with self.assertRaisesRegex(ssl.StoreSyncError, "Missing HTTPS marketing origin"):
                ssl.StoreMetadataConfig.load(repo, store="app-store")
            # Google Play needs no URLs.
            ssl.StoreMetadataConfig.load(repo, store="google-play")

            cli = ssl.StoreMetadataConfig.load(repo, privacy_url="https://example.test/p",
                                               support_url="https://example.test/s",
                                               require_marketing_origin=False)
            self.assertEqual(cli.app_store_urls(None), (None, "https://example.test/p", "https://example.test/s"))

            write({**pending, "marketing": "https://example.test/app/", "support": "https://help.example.test/"})
            cfg = ssl.StoreMetadataConfig.load(repo, require_marketing_origin=False)
            # Without path prefixes the configured URLs go out as they are, for every locale.
            self.assertEqual(cfg.app_store_urls(None),
                             ("https://example.test/app/", None, "https://help.example.test/"))
            # With path prefixes they are derived from the marketing origin.
            self.assertEqual(cfg.app_store_urls("/zh-hans"),
                             ("https://example.test/zh-hans/", "https://example.test/zh-hans/privacy/",
                              "https://example.test/zh-hans/support/"))
            moved = ssl.StoreMetadataConfig.load(repo, marketing_origin="https://other.example.test:8443")
            self.assertEqual(moved.app_store_urls("/ja")[0], "https://other.example.test:8443/ja/")

            for bad in ({"marketing": "http://example.test/"}, {"privacy": "https://user@example.test/"},
                        {"support": 5}):
                write(bad)
                with self.subTest(bad=bad), self.assertRaises(ssl.StoreSyncError):
                    ssl.StoreMetadataConfig.load(repo, require_marketing_origin=False)
            write({}, iosBundleIdentifier=["com.example.app"])
            with self.assertRaisesRegex(ssl.StoreSyncError, "iosBundleIdentifier"):
                ssl.StoreMetadataConfig.load(repo, require_marketing_origin=False)
            common.write_text("{not json", encoding="utf-8")
            with self.assertRaisesRegex(ssl.StoreSyncError, "Malformed JSON"):
                ssl.StoreMetadataConfig.load(repo, require_marketing_origin=False)
            common.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(ssl.StoreSyncError, "JSON object"):
                ssl.StoreMetadataConfig.load(repo, require_marketing_origin=False)

        # Path prefixes must name every listed locale; there are no built-in prefixes.
        with self.assertRaises(ssl.StoreSyncError):
            ssl.ListingRules.from_json({"schemaVersion": 1, "marketingPathPrefixes": {"ja": "/ja"}})
        self.assertIsNone(ssl.ListingRules().path_prefix("ja"))
        self.assertEqual(PREFIXED_RULES.path_prefix("zht"), "/zh-hant")

        # End to end: pending URLs pass the check and stay unset in the bundle.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle_dir = populate_synthetic_bundle(root, version="2.0.0")
            (root / "store" / "metadata").mkdir(parents=True)
            (root / "store" / "metadata" / "common.json").write_text(json.dumps({
                "iosBundleIdentifier": "com.example.app", "androidApplicationId": "com.example.app",
                "urls": pending}), encoding="utf-8")
            argv = ["--bundle-dir", str(bundle_dir), "--repo-root", str(root), "--version", "2.0.0"]
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(ssl.main(argv), 0)
            self.assertIn("CHECK=PASS", out.getvalue())
            (root / "store" / "listing_rules.json").write_text(json.dumps(
                {"schemaVersion": 1, "marketingPathPrefixes": {"ja": "/ja", "en": "", "zhs": "/zh-hans",
                                                               "zht": "/zh-hant"}}), encoding="utf-8")
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                    mock.patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(ssl.main(argv), 1)
            self.assertIn("Missing HTTPS marketing origin", err.getvalue())

    def test_strict_https_urls_and_same_origin_pagination(self) -> None:
        for bad in ("http://example.test/", "https://user@example.test/", "https://a.test\\@b.test/",
                    "https://example.test/a b", "https://example.test:0/", "https://example.test:99999/",
                    "https://example.test:bad/", "https://example.test:/", "https://[::1/",
                    "https://[::1]evil/", "//example.test/", "", None):
            with self.subTest(bad=bad), self.assertRaises(ssl.StoreSyncError):
                ssl._parse_strict_https_url(bad, context="test")
        self.assertEqual(ssl._parse_strict_https_url("https://[::1]:8443/v1", context="t"), ("::1", 8443))
        self.assertEqual(ssl._https_origin("https://API.example.test:443/v1", context="t"),
                         "https://api.example.test")
        self.assertEqual(ssl._https_origin("https://[::1]:443/v1", context="t"), "https://[::1]")
        self.assertEqual(ssl._safe_url_for_log("https://u:p@example.test:8443/a?token=x#f"),
                         "https://example.test:8443/a")
        self.assertEqual(ssl._safe_url_for_log("https://[::1"), "<invalid-url>")

        creds = ssl.AppStoreCredentials(key_path=Path("k.p8"), key_id="1111111111",
                                        issuer_id="11111111-2222-3333-4444-555555555555")
        with self.assertRaises(ssl.StoreSyncError):
            ssl.AppStoreConnectSync(credentials=creds, ios_bundle_id="com.example.app",
                                    base_url="http://api.example.test")
        play_creds = ssl.GooglePlayCredentials(service_account_path=Path("sa.json"), client_email="bot@example.test",
                                               private_key_pem="", token_uri="https://oauth2.example.test/token")
        with self.assertRaises(ssl.StoreSyncError):
            ssl.GooglePlaySync(credentials=play_creds, package_name="com.example.app",
                               api_base_url="http://androidpublisher.example.test")

        with tempfile.TemporaryDirectory() as td:
            creds = ssl.AppStoreCredentials(key_path=generate_ec_p8(Path(td)), key_id="TEST123456",
                                            issuer_id="11111111-2222-3333-4444-555555555555")
            seen: list[str] = []
            pages = {
                "first": {"data": [{"id": "1"}],
                          "links": {"next": "https://api.appstoreconnect.apple.com:443/v1/apps?cursor=2"}},
                "second": {"data": [{"id": "2"}], "links": {}},
            }

            def transport(method: str, url: str, headers: dict[str, str], body: bytes | None,
                          timeout: float) -> tuple[int, bytes]:
                seen.append(url)
                if "attacker" in url:
                    raise AssertionError("token sent to another origin")
                if "steal" in seen[0]:
                    return 200, json.dumps({"data": [], "links": {"next": "https://attacker.example/v1"}}).encode()
                return 200, json.dumps(pages["second" if "cursor=2" in url else "first"]).encode()

            asc = ssl.AppStoreConnectSync(credentials=creds, ios_bundle_id="com.example.app",
                                          transport=transport, sleep=lambda _s: None, log=lambda _m: None)
            self.assertEqual([item["id"] for item in asc._get_all_data("/v1/apps?limit=1")], ["1", "2"])
            self.assertEqual(len(seen), 2)
            seen.clear()
            with self.assertRaisesRegex(ssl.StoreSyncError, "ASC API origin"):
                asc._get_all_data("/v1/apps?steal=1")
            self.assertEqual(len(seen), 1)
            for bad in ("//attacker.example/v1/apps", "https://api.appstoreconnect.apple.com/v1\r\nX: 1",
                        "https://api.appstoreconnect.apple.com:0/v1/apps"):
                with self.subTest(bad=bad), self.assertRaisesRegex(ssl.StoreSyncError, "ASC API origin"):
                    asc._request("GET", bad)

            def not_an_object(method: str, url: str, headers: dict[str, str], body: bytes | None,
                              timeout: float) -> tuple[int, bytes]:
                return 200, b"[1, 2]"

            asc_list = ssl.AppStoreConnectSync(credentials=creds, ios_bundle_id="com.example.app",
                                               transport=not_an_object, log=lambda _m: None)
            with self.assertRaisesRegex(ssl.StoreSyncError, "JSON object"):
                asc_list._get("/v1/apps")

    def test_app_store_first_release_rejected_states_and_retarget(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bundle_dir = populate_synthetic_bundle(tmp, version="0.1.0", asc_count=2)
            # No path prefixes and no configured URLs: none are sent.
            cfg = ssl.StoreMetadataConfig(ios_bundle_id="com.example.app", android_package="com.example.app",
                                          marketing_origin=None)
            bundle = ssl.load_and_validate_bundle(bundle_dir=bundle_dir, config=cfg, expected_version="0.1.0",
                                                  store="app-store")
            self.assertIsNone(bundle.app_store_locales[0].privacy_policy_url)
            creds = ssl.AppStoreCredentials(key_path=generate_ec_p8(tmp), key_id="TEST123456",
                                            issuer_id="11111111-2222-3333-4444-555555555555")
            state: dict[str, Any] = {
                "next_id": 1,
                "versions": [
                    {"id": "ver-mac-10", "attributes": {"platform": "MAC_OS", "versionString": "1.0",
                                                        "appStoreState": "PREPARE_FOR_SUBMISSION"}},
                    {"id": "ver-ios-10", "attributes": {"platform": "IOS", "versionString": "1.0",
                                                        "appStoreState": "PREPARE_FOR_SUBMISSION",
                                                        "copyright": None, "releaseType": "AFTER_APPROVAL"}},
                ],
                "app_info_locs": {"ja": {"id": "ail-ja", "attributes": {"locale": "ja", "name": "Placeholder",
                                                                        "subtitle": None,
                                                                        "privacyPolicyUrl": None}}},
                "vlocs": {"ja": {"id": "vloc-ja", "attributes": {"locale": "ja"}}},
                "sets": {"vloc-ja": {}},
                "shots": {},
                "mac_touched": False,
                "version_posts": 0,
                "storage_puts": 0,
                "sent": set(),
            }

            def alloc(prefix: str) -> str:
                state["next_id"] += 1
                return f"{prefix}-{state['next_id']}"

            def note_sent(attrs: dict[str, Any]) -> None:
                state["sent"].update(k for k in ("whatsNew", "supportUrl", "marketingUrl", "privacyPolicyUrl")
                                     if k in attrs)

            def transport(method: str, url: str, headers: dict[str, str], body: bytes | None,
                          timeout: float) -> tuple[int, bytes]:
                if url.startswith("https://storage.example.test/"):
                    self.assertNotIn("Authorization", headers)
                    state["storage_puts"] += 1
                    return 200, b""
                parsed = urllib.parse.urlsplit(url)
                path, query = parsed.path, urllib.parse.parse_qs(parsed.query)
                req = json.loads(body.decode("utf-8")) if body else {}
                if "ver-mac-10" in path:
                    state["mac_touched"] = True
                if method == "GET" and path == "/v1/apps":
                    return 200, json.dumps({"data": [{"id": "app-1",
                                                      "attributes": {"bundleId": "com.example.app"}}]}).encode()
                if method == "GET" and path == "/v1/apps/app-1/appStoreVersions":
                    platform = query.get("filter[platform]", [None])[0]
                    return 200, json.dumps({"data": [v for v in state["versions"]
                                                     if platform is None
                                                     or v["attributes"]["platform"] == platform]}).encode()
                if method == "POST" and path == "/v1/appStoreVersions":
                    state["version_posts"] += 1
                    return 409, b'{"errors":[{"status":"409"}]}'
                if method == "PATCH" and path.startswith("/v1/appStoreVersions/"):
                    version = next(v for v in state["versions"] if v["id"] == path.rsplit("/", 1)[1])
                    version["attributes"].update(req["data"]["attributes"])
                    return 200, json.dumps({"data": version}).encode()
                if method == "GET" and path == "/v1/apps/app-1/appInfos":
                    return 200, json.dumps({"data": [{"id": "ai-1", "attributes": {
                        "state": "PREPARE_FOR_SUBMISSION"}}]}).encode()
                if method == "GET" and path.endswith("/appInfoLocalizations"):
                    return 200, json.dumps({"data": list(state["app_info_locs"].values())}).encode()
                if path.startswith("/v1/appInfoLocalizations"):
                    attrs = req["data"]["attributes"]
                    note_sent(attrs)
                    if method == "PATCH":
                        obj = next(o for o in state["app_info_locs"].values()
                                   if o["id"] == path.rsplit("/", 1)[1])
                        obj["attributes"].update(attrs)
                        return 200, json.dumps({"data": obj}).encode()
                    obj = {"id": alloc("ail"), "attributes": dict(attrs)}
                    state["app_info_locs"][attrs["locale"]] = obj
                    return 201, json.dumps({"data": obj}).encode()
                if method == "GET" and path.endswith("/appStoreVersionLocalizations"):
                    return 200, json.dumps({"data": list(state["vlocs"].values())}).encode()
                if path.startswith("/v1/appStoreVersionLocalizations") and method in ("PATCH", "POST"):
                    attrs = req["data"]["attributes"]
                    note_sent(attrs)
                    if method == "PATCH":
                        obj = next(o for o in state["vlocs"].values() if o["id"] == path.rsplit("/", 1)[1])
                        obj["attributes"].update(attrs)
                        return 200, json.dumps({"data": obj}).encode()
                    obj = {"id": alloc("vloc"), "attributes": dict(attrs)}
                    state["vlocs"][attrs["locale"]] = obj
                    state["sets"][obj["id"]] = {}
                    return 201, json.dumps({"data": obj}).encode()
                if method == "GET" and path.endswith("/appScreenshotSets"):
                    return 200, json.dumps({"data": list(state["sets"].get(path.split("/")[3], {}).values())}).encode()
                if method == "POST" and path == "/v1/appScreenshotSets":
                    vloc_id = req["data"]["relationships"]["appStoreVersionLocalization"]["data"]["id"]
                    obj = {"id": alloc("set"), "attributes": dict(req["data"]["attributes"])}
                    state["sets"].setdefault(vloc_id, {})[obj["id"]] = obj
                    state["shots"][obj["id"]] = []
                    return 201, json.dumps({"data": obj}).encode()
                if method == "GET" and path.endswith("/appScreenshots"):
                    return 200, json.dumps({"data": state["shots"].get(path.split("/")[3], [])}).encode()
                if method == "POST" and path == "/v1/appScreenshots":
                    set_id = req["data"]["relationships"]["appScreenshotSet"]["data"]["id"]
                    attrs = req["data"]["attributes"]
                    shot_id = alloc("shot")
                    obj = {"id": shot_id, "attributes": {
                        "fileName": attrs["fileName"], "fileSize": attrs["fileSize"], "sourceFileChecksum": None,
                        "assetDeliveryState": {"state": "AWAITING_UPLOAD"},
                        "uploadOperations": [{"method": "PUT", "url": f"https://storage.example.test/{shot_id}",
                                              "offset": 0, "length": attrs["fileSize"], "requestHeaders": []}]}}
                    state["shots"][set_id].append(obj)
                    return 201, json.dumps({"data": obj}).encode()
                if method == "PATCH" and path.startswith("/v1/appScreenshots/"):
                    for shots in state["shots"].values():
                        for shot in shots:
                            if shot["id"] == path.rsplit("/", 1)[1]:
                                shot["attributes"]["sourceFileChecksum"] = \
                                    req["data"]["attributes"]["sourceFileChecksum"]
                                shot["attributes"]["assetDeliveryState"] = {"state": "COMPLETE"}
                                return 200, json.dumps({"data": shot}).encode()
                if method == "PATCH" and path.endswith("/relationships/appScreenshots"):
                    return 204, b""
                raise AssertionError(f"Unhandled request: {method} {url}")

            logs: list[str] = []
            asc = ssl.AppStoreConnectSync(credentials=creds, ios_bundle_id="com.example.app", transport=transport,
                                          clock=lambda: 1_796_400_000.0, sleep=lambda _s: None,
                                          log=logs.append, copyright_holder="Example LLC")
            asc.dry_run(bundle, "0.1.0")
            self.assertTrue(any("UPDATE initial IOS appStoreVersion 1.0 -> 0.1.0" in line for line in logs))
            self.assertTrue(any("whatsNew=omitted (first release)" in line for line in logs))
            self.assertEqual(state["storage_puts"], 0)

            asc.apply(bundle, "0.1.0", poll_seconds=30.0)
            ios = state["versions"][1]["attributes"]
            self.assertEqual((ios["versionString"], ios["copyright"], ios["releaseType"]),
                             ("0.1.0", "2026 Example LLC", "MANUAL"))
            self.assertEqual(state["version_posts"], 0)
            self.assertFalse(state["mac_touched"])
            self.assertEqual(state["sent"], set())  # no whatsNew on a first release, no unset URLs
            self.assertEqual(state["storage_puts"], 16)

            # Reusing a version without a copyright fills it in; verify refuses one without.
            ios["copyright"] = None
            logs.clear()
            asc.apply(bundle, "0.1.0", poll_seconds=30.0)
            self.assertEqual(ios["copyright"], "2026 Example LLC")
            ios["copyright"] = None
            with self.assertRaisesRegex(ssl.StoreSyncError, "no copyright"):
                asc.verify(bundle, "0.1.0", poll_seconds=0.0)
            ios["copyright"] = "2026 Example LLC"

            # A rejected version stays editable.
            for rejected in ("DEVELOPER_REJECTED", "REJECTED", "METADATA_REJECTED"):
                ios["appStoreState"] = rejected
                target, action = asc._select_target_ios_version(state["versions"][1:], "0.1.0",
                                                                has_live_version=False)
                self.assertEqual((target["id"], action), ("ver-ios-10", "reuse"))
            ios["appStoreState"] = "WAITING_FOR_REVIEW"
            with self.assertRaisesRegex(ssl.StoreSyncError, "not editable"):
                asc._select_target_ios_version(state["versions"][1:], "0.1.0", has_live_version=False)

            # After a release, another editable version is renamed only on request.
            versions = [{"id": "live", "attributes": {"platform": "IOS", "versionString": "0.1.0",
                                                      "appStoreState": "READY_FOR_SALE"}},
                        {"id": "edit", "attributes": {"platform": "IOS", "versionString": "0.1.1",
                                                      "appStoreState": "PREPARE_FOR_SUBMISSION"}}]
            with self.assertRaisesRegex(ssl.StoreSyncError, "--retarget-editable-version"):
                asc._select_target_ios_version(versions, "0.2.0", has_live_version=True)
            self.assertEqual(asc._select_target_ios_version(versions, "0.2.0", has_live_version=True,
                                                            retarget_editable_version=True)[1], "retarget")
            self.assertEqual(asc._select_target_ios_version(versions[:1], "0.2.0", has_live_version=True),
                             (None, "create"))

    def test_copyright_falls_back_to_the_distributing_entity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle_dir = populate_synthetic_bundle(root, version="2.0.0")
            (root / "store" / "metadata").mkdir(parents=True)
            (root / "store" / "metadata" / "common.json").write_text(json.dumps({
                "iosBundleIdentifier": "com.example.app", "androidApplicationId": "com.example.app",
                "distributingEntity": "Example LLC"}), encoding="utf-8")
            holders: list[str | None] = []

            class Recorder:
                def __init__(self, **kwargs: Any) -> None:
                    holders.append(kwargs["copyright_holder"])

                def dry_run(self, *args: Any, **kwargs: Any) -> None:
                    pass

            argv = ["--bundle-dir", str(bundle_dir), "--repo-root", str(root), "--version", "2.0.0",
                    "--store", "app-store", "--mode", "dry-run", "--secrets-dir", str(root)]
            fake_creds = ssl.AppStoreCredentials(key_path=root / "k.p8", key_id="1111111111",
                                                 issuer_id="11111111-2222-3333-4444-555555555555")
            with mock.patch.object(ssl, "AppStoreConnectSync", Recorder), \
                    mock.patch.object(ssl, "discover_app_store_credentials", return_value=fake_creds), \
                    mock.patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(ssl.main(argv), 0)
                (root / "store" / "listing_rules.json").write_text(json.dumps(
                    {"schemaVersion": 1, "copyrightHolder": "Rules LLC"}), encoding="utf-8")
                self.assertEqual(ssl.main(argv), 0)
            self.assertEqual(holders, ["Example LLC", "Rules LLC"])

    def test_google_play_edit_ids_commit_modes_and_strict_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            creds = ssl.GooglePlayCredentials(service_account_path=tmp / "sa.json",
                                              client_email="bot@example.iam.gserviceaccount.com",
                                              private_key_pem=generate_rsa_pem(tmp),
                                              token_uri="https://oauth2.googleapis.com/token")
            bundle = ssl.load_and_validate_bundle(bundle_dir=populate_synthetic_bundle(tmp, version="1.4.0"),
                                                  config=make_test_config(), expected_version="1.4.0",
                                                  store="google-play")

            def play(respond: Any, calls: list[str] | None = None) -> ssl.GooglePlaySync:
                def transport(method: str, url: str, headers: dict[str, str], body: bytes | None,
                              timeout: float) -> tuple[int, bytes]:
                    if url == "https://oauth2.googleapis.com/token":
                        return 200, json.dumps({"access_token": "tok", "expires_in": 3600}).encode()
                    if calls is not None:
                        calls.append(f"{method} {url}")
                    return respond(method, urllib.parse.urlsplit(url).path)
                return ssl.GooglePlaySync(credentials=creds, package_name="com.example.app", transport=transport,
                                          sleep=lambda _s: None, log=lambda _m: None)

            for edit_body in (b"", b"{}", b'{"id": ""}', b'{"id": "../x"}', b"[]"):
                with self.subTest(edit_body=edit_body), self.assertRaises(ssl.StoreSyncError):
                    play(lambda m, p, b=edit_body: (200, b)).dry_run(bundle)

            def validate_fails(method: str, path: str) -> tuple[int, bytes]:
                if method == "POST" and path.endswith("/edits"):
                    return 200, b'{"id": "e1"}'
                if method == "DELETE" and path.endswith("/edits/e1"):
                    return 200, b"<html>proxy error</html>"
                if path.endswith(":validate"):
                    return 400, b'{"error":{"message":"original validate failure"}}'
                return 200, b"{}"

            with self.assertRaisesRegex(ssl.StoreHttpError, "original validate failure"):
                play(validate_fails).dry_run(bundle)

            def accepts(method: str, path: str) -> tuple[int, bytes]:
                if method == "POST" and path.endswith("/edits"):
                    return 200, b'{"id": "e1"}'
                return 200, b"{}"

            calls: list[str] = []
            play(accepts, calls).apply(bundle, commit_without_review=True)
            commits = [c for c in calls if ":commit" in c]
            self.assertEqual(len(commits), 1)
            self.assertTrue(commits[0].endswith(":commit?changesNotSentForReview=true"))
            self.assertFalse(any(c.startswith("DELETE") and c.endswith("/edits/e1") for c in calls))
            with self.assertRaises(ssl.StoreSyncError):
                play(accepts).apply(bundle, send_for_review=True, commit_without_review=True)

            def missing_sha(method: str, path: str) -> tuple[int, bytes]:
                if method == "POST" and path.endswith("/edits"):
                    return 200, b'{"id": "e1"}'
                if "/listings/" in path:
                    tail = path.split("/listings/", 1)[1].split("/")
                    loc = next(l for l in bundle.google_play_locales if l.locale == tail[0])
                    if len(tail) == 1:
                        return 200, json.dumps({"title": loc.title, "shortDescription": loc.short_description,
                                                "fullDescription": loc.full_description}).encode()
                    return 200, json.dumps({"images": [{} for _ in loc.phone_screenshots]}).encode()
                return 200, b""

            with self.assertRaisesRegex(ssl.StoreSyncError, "sha256 mismatch"):
                play(missing_sha).verify(bundle)

        for expires_in in ("soon", None, True, [1]):
            def token(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float,
                      e: Any = expires_in) -> tuple[int, bytes]:
                return 200, json.dumps({"access_token": "tok", "expires_in": e}).encode()
            gp = ssl.GooglePlaySync(credentials=creds, package_name="com.example.app", transport=token)
            with self.subTest(expires_in=expires_in), \
                    mock.patch.object(ssl, "sign_rs256_jwt", return_value="jwt"), \
                    self.assertRaisesRegex(ssl.StoreSyncError, "expires_in"):
                gp._bearer_token()

        for argv in (["--play-commit"], ["--play-commit", "--mode", "apply", "--play-send-for-review"]):
            with self.subTest(argv=argv), mock.patch("sys.stderr", new_callable=io.StringIO), \
                    self.assertRaises(SystemExit):
                ssl.main(["--bundle-dir", "unused", *argv])

    def test_compose_cards_rows_iphone63_and_fallback_font(self) -> None:
        style = cs.ComposeStyle.from_json({
            "archivePrefix": "example",
            "defaultWordmark": "Example",
            "featureGraphicLayout": "cards",
            "overviewLayout": "rows",
            "colors": {"overviewBackground": "#12161e", "overviewLabel": "#e6ecf5"},
            "screenshot": {"captionSize": {"phone": 0.064, "tablet": 0.048}, "bottomMargin": 0.028,
                           "cornerRadius": {"phone": 0.062, "tablet": 0.062}, "shadowAlpha": 150,
                           "centerShot": True},
        })
        with tempfile.TemporaryDirectory() as td:
            bundle = Path(td)
            slots = ("01_library", "02_corners")
            write_compose_raws(bundle, "iphone63", ("ja", "en"), slots)
            icon = bundle / "icon.png"
            Image.new("RGB", (256, 256), (22, 45, 77)).save(icon)
            captions = bundle / "captions.json"
            spec = {
                "slug": "example",
                "slots": list(slots),
                "feature_cards": ["02_corners", "01_library"],
                "feature_captions": {"ja": ["機能1行目", "機能2行目"], "en": ["Feature one", "Feature two"]},
                "captions": {loc: {slot: [f"{loc} {slot} one", f"{loc} {slot} two"] for slot in slots}
                             for loc in ("ja", "en")},
            }
            captions.write_text(json.dumps(spec), encoding="utf-8")
            empty_root = bundle / "repo"
            empty_root.mkdir()
            with mock.patch.dict(os.environ, {"CAPTION_FONT": find_test_font()}):
                res = cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon,
                                      repo_root=empty_root, style=style)
            self.assertEqual((res["composed_screenshots"], res["feature_graphics"], res["app_store_zip_entries"],
                              res["google_play_zip_entries"]), (12, 2, 8, 6))
            with Image.open(bundle / "upload/Google Play/Feature graphic/English.png") as im:
                self.assertEqual((im.size, im.mode), ((1024, 500), "RGB"))
            with Image.open(bundle / "overview.png") as im:
                # One row per device and locale.
                self.assertEqual(im.height, 6 * (260 + 14) + 14)
                self.assertEqual(im.getpixel((2, 2)), (18, 22, 30))
            with zipfile.ZipFile(bundle / "example-app-store-screenshots.zip") as zf:
                self.assertIn("App Store/iPhone 6.3 inch - Japanese/2.png", zf.namelist())

            # A missing card capture stops a full compose; --allow-partial composes the rest.
            (bundle / "raw/iphone63/ja_02_corners.png").unlink()
            with self.assertRaisesRegex(FileNotFoundError, "raw capture"):
                cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon,
                                repo_root=empty_root, style=style)
            with mock.patch.dict(os.environ, {"CAPTION_FONT": find_test_font()}):
                res = cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon,
                                      repo_root=empty_root, style=style, allow_partial=True)
            self.assertIn("raw/iphone63/ja_02_corners.png", res["missing"])
            self.assertEqual(res["feature_graphics"], 2)

            # Without any configured or system font, --allow-fallback-font still composes.
            write_compose_raws(bundle, "iphone63", ("ja",), ("02_corners",))
            with mock.patch.object(cs, "resolve_caption_font", wraps=cs.resolve_caption_font) as resolve, \
                    mock.patch.object(cs, "_find_pingfang_ttc", return_value=None), \
                    mock.patch.object(cs, "_try_truetype", return_value=None), \
                    mock.patch.object(cs.Path, "is_file", autospec=True,
                                      side_effect=lambda p: "Fonts" not in str(p) and os.path.isfile(p)):
                with self.assertRaisesRegex(FileNotFoundError, "allow-fallback-font"):
                    cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon,
                                    repo_root=empty_root, style=style)
                res = cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon,
                                      repo_root=empty_root, style=style, allow_fallback_font=True)
                self.assertEqual(resolve.call_args.kwargs["allow_fallback_font"], True)
            self.assertEqual(res["composed_screenshots"], 12)

        # The default screenshot layout is unchanged when the rules name none.
        self.assertEqual(cs.ComposeStyle.from_json({}).screenshot, cs.ScreenshotLayout())
        self.assertEqual(style.screenshot.caption_size, (0.064, 0.048))
        self.assertTrue(style.screenshot.center_shot)
        for bad in (
            {"screenshot": {"captionsize": {"phone": 0.1, "tablet": 0.1}}},
            {"screenshot": {"captionWidth": 1.5}},
            {"screenshot": {"captionWidth": 0}},
            {"screenshot": {"border": True}},
            {"screenshot": {"cornerRadius": {"phone": 0.06}}},
            {"screenshot": {"shadowAlpha": 300}},
            {"screenshot": {"centerShot": "yes"}},
            {"featureGraphicLayout": "tilted"},
            {"overviewLayout": "list"},
            {"fonts": {"en": {"path": "a.ttc", "index": -1}}},
            {"fonts": {"en": {"path": "a.ttc", "face": 1}}},
            {"preferredFonts": {"fallback": "a.ttf"}},
            {"colors": {"overview": "#000000"}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cs.ComposeStyle.from_json(bad)
        fonts = cs.ComposeStyle.from_json({"fonts": {"wordmark": {"path": "/fonts/a.ttc", "index": 1}},
                                           "preferredFonts": {"en": "fonts/b.ttf"}})
        self.assertEqual((fonts.fonts["wordmark"], fonts.preferred_fonts["en"]), (("/fonts/a.ttc", 1), "fonts/b.ttf"))

    def test_compose_preferred_fonts_and_env_font_checks(self) -> None:
        font = find_test_font()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "fonts").mkdir()
            shutil.copy(font, root / "fonts" / "pref.ttc")
            style = cs.ComposeStyle(preferred_fonts={"en": ("fonts/pref.ttc", 0)},
                                    fonts={"wordmark": "fonts/pref.ttc"})
            with mock.patch.dict(os.environ, {}, clear=False):
                for name in ("CAPTION_FONT", "CAPTION_FONT_EN", "CAPTION_FONT_JA", "WORDMARK_FONT"):
                    os.environ.pop(name, None)
                self.assertEqual(cs.resolve_caption_font("en", root, style), (str(root / "fonts/pref.ttc"), 0))
                self.assertEqual(cs.resolve_wordmark_font(root, style), (str(root / "fonts/pref.ttc"), 0))
                os.environ["CAPTION_FONT_EN"] = "/nonexistent/font.ttf"
                with self.assertRaisesRegex(FileNotFoundError, "CAPTION_FONT_EN"):
                    cs.resolve_caption_font("en", root, style)
                os.environ["CAPTION_FONT_EN"] = font
                os.environ["CAPTION_FONT_INDEX_EN"] = "-1"
                with self.assertRaisesRegex(ValueError, "Negative font index"):
                    cs.resolve_caption_font("en", root, style)
                os.environ["CAPTION_FONT_INDEX_EN"] = "x"
                with self.assertRaisesRegex(ValueError, "Invalid font index"):
                    cs.resolve_caption_font("en", root, style)
                os.environ.pop("CAPTION_FONT_INDEX_EN")
                os.environ["WORDMARK_FONT"] = font
                os.environ["WORDMARK_FONT_INDEX"] = "0"
                self.assertEqual(cs.resolve_wordmark_font(root, style), (font, 0))

        ipad = Image.new("RGB", (2064, 2752), (247, 243, 234))
        ipad.paste((0, 0, 0), (2000, 2688, 2064, 2752))
        self.assertEqual(cs._clean_ipad_resize_handle(ipad).getpixel((2030, 2720)), (247, 243, 234))

    def test_compose_captions_schema(self) -> None:
        style = cs.ComposeStyle(archive_prefix="example", default_wordmark="Example",
                                fonts={"fallback": find_test_font()})
        with tempfile.TemporaryDirectory() as td:
            bundle = Path(td)
            write_compose_raws(bundle, "iphone", ("en",), ("01_home",))
            icon = bundle / "icon.png"
            Image.new("RGB", (128, 128)).save(icon)
            good = {"slug": "example", "slots": ["01_home"], "wordmarks": {"en": "Example"},
                    "captions": {"en": {"01_home": ["Line 1", "Line 2"]}}}
            captions = bundle / "captions.json"
            captions.write_text(json.dumps(good), encoding="utf-8")
            cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon, repo_root=bundle,
                            style=style)
            sentinel = bundle / "upload/App Store/iPhone 6.3 inch - English/1.png"
            before = sentinel.read_bytes()
            for patch in (
                {"slug": "other"},
                {"slug": "../escape"},
                {"theme": "dark"},
                {"captions": {"en": {"01_home": "Not a list"}}},
                {"captions": {"en": {"01_home": ["ok", " "]}}},
                {"captions": {"fr": {"01_home": ["Ligne"]}}},
                {"captions": []},
                {"wordmarks": {"en": None}},
                {"wordmarks": []},
                {"feature_captions": {"en": []}},
                {"feature_cards": "01_home"},
                {"feature_cards": []},
                {"feature_cards": ["01_home", "01_home", "01_home"]},
                {"feature_cards": ["02_missing"]},
            ):
                captions.write_text(json.dumps({**good, **patch}), encoding="utf-8")
                with self.subTest(patch=patch), self.assertRaises(ValueError):
                    cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon,
                                    repo_root=bundle, style=style)
            captions.write_text("{not json", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Malformed JSON"):
                cs.build_bundle(bundle_dir=bundle, captions_path=captions, icon_path=icon, repo_root=bundle,
                                style=style)
            self.assertEqual(sentinel.read_bytes(), before)
            with self.assertRaises(FileNotFoundError):
                cs.load_captions(bundle / "missing.json", style)
            # Card slots default to the second and fifth slots.
            captions.write_text(json.dumps({**good, "slug": "example", "slots": [f"0{i}" for i in range(1, 7)],
                                            "captions": {"en": {f"0{i}": ["x"] for i in range(1, 7)}}}))
            self.assertEqual(cs.load_captions(captions, style).feature_cards, ["02", "05"])

    def test_review_hardening_sync_and_credentials(self) -> None:
        # Strict schemaVersion (bool/float rejected) and app-owned playForbiddenTerms.
        for bad_ver in (True, False, 1.0, "1", 2):
            with self.subTest(schemaVersion=bad_ver), self.assertRaises(ssl.StoreSyncError):
                ssl.ListingRules.from_json({"schemaVersion": bad_ver})

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle_dir = populate_synthetic_bundle(root, version="2.0.0")
            listing = bundle_dir / "listing_copy.md"
            text = listing.read_text(encoding="utf-8")
            # Non-Apple Play text like "Silent mode" / "スマートホーム" is allowed by default.
            target_line = "Kokage lets you talk with a 3D AI character on your phone using on-device machine learning or Kokage Cloud."
            self.assertIn(target_line, text)
            listing.write_text(
                text.replace(target_line, f"{target_line} Includes Silent mode and スマートホーム."),
                encoding="utf-8",
            )
            config = ssl.StoreMetadataConfig(
                ios_bundle_id="com.example.app",
                android_package="com.example.app",
                marketing_origin="https://example.test",
            )
            ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir,
                config=config,
                expected_version="2.0.0",
                store="google-play",
                rules=ssl.ListingRules(),
            )
            custom_rules = ssl.ListingRules.from_json({
                "schemaVersion": 1,
                "playForbiddenTerms": ["Silent mode", "スマートホーム"],
            })
            with self.assertRaisesRegex(ssl.StoreSyncError, "PLAY-FORBIDDEN 'Silent mode'"):
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir,
                    config=config,
                    expected_version="2.0.0",
                    store="google-play",
                    rules=custom_rules,
                )

            # Explicit credential flags succeed with secrets_dir=None.
            key_path = root / "AuthKey_ABCDE12345.p8"
            key_path.write_text("dummy-p8", encoding="utf-8")
            issuer_uuid = "11111111-2222-3333-4444-555555555555"
            asc_creds = ssl.discover_app_store_credentials(
                secrets_dir=None,
                explicit_key=str(key_path),
                explicit_issuer_id=issuer_uuid,
            )
            self.assertEqual((asc_creds.key_id, asc_creds.issuer_id), ("ABCDE12345", issuer_uuid))

            sa_path = root / "sa.json"
            sa_path.write_text(json.dumps({
                "type": "service_account",
                "client_email": "bot@example.iam.gserviceaccount.com",
                "private_key": "-----BEGIN PRIVATE KEY-----\nTEST\n-----END PRIVATE KEY-----\n",
                "token_uri": "https://oauth2.googleapis.com/token",
            }), encoding="utf-8")
            gp_creds = ssl.discover_google_play_credentials(
                secrets_dir=None, explicit_path=str(sa_path)
            )
            self.assertEqual(gp_creds.client_email, "bot@example.iam.gserviceaccount.com")

            # Missing image raises StoreSyncError (not raw FileNotFoundError) in both helpers.
            img_path = root / "gone.png"
            img_path.write_bytes(make_minimal_png(1024, 500))
            asset = ssl.inspect_store_image(
                img_path,
                index=1,
                upload_name="feature_graphic.png",
                validate_dimensions=lambda w, h: (w, h) == (1024, 500),
                dimension_description="1024x500",
            )
            img_path.unlink()
            with self.assertRaises(ssl.StoreSyncError):
                asset.read_verified_bytes()
            with self.assertRaises(ssl.StoreSyncError):
                ssl.inspect_store_image(
                    img_path,
                    index=1,
                    upload_name="feature_graphic.png",
                    validate_dimensions=lambda w, h: (w, h) == (1024, 500),
                    dimension_description="1024x500",
                )

        # URL hardening: C1/Unicode whitespace and query/fragment on API base URLs.
        for bad_url in (
            "https://example.test\x85/v1",
            "https://example.test\xa0/v1",
            "https://example.test\u2000/v1",
        ):
            with self.subTest(bad_url=bad_url), self.assertRaises(ssl.StoreSyncError):
                ssl._parse_strict_https_url(bad_url, context="test")

        dummy_asc_creds = ssl.AppStoreCredentials(
            key_path=Path("/nonexistent.p8"),
            key_id="ABCDE12345",
            issuer_id="11111111-2222-3333-4444-555555555555",
        )
        dummy_gp_creds = ssl.GooglePlayCredentials(
            service_account_path=Path("/nonexistent.json"),
            client_email="bot@example.iam.gserviceaccount.com",
            private_key_pem="dummy",
            token_uri="https://oauth2.googleapis.com/token",
        )
        with self.assertRaises(ssl.StoreSyncError):
            ssl.AppStoreConnectSync(
                credentials=dummy_asc_creds,
                ios_bundle_id="com.example.app",
                base_url="https://api.example.test?foo=bar",
            )
        with self.assertRaises(ssl.StoreSyncError):
            ssl.GooglePlaySync(
                credentials=dummy_gp_creds,
                package_name="com.example.app",
                api_base_url="https://api.example.test#frag",
            )
        # Invalid Android package names (including path traversal) are refused.
        for bad_pkg in ("", "singleword", "com.example/../../evil", "com.example?x=1", "1com.bad"):
            with self.subTest(bad_pkg=bad_pkg), self.assertRaises(ssl.StoreSyncError):
                ssl.GooglePlaySync(credentials=dummy_gp_creds, package_name=bad_pkg)

        # CLI validation: empty --play-edit-id and --play-send-for-review outside apply.
        for bad_cli in (
            ["--bundle-dir", "b", "--mode", "verify", "--play-edit-id", ""],
            ["--bundle-dir", "b", "--mode", "dry-run", "--play-send-for-review"],
            ["--bundle-dir", "b", "--mode", "check", "--play-send-for-review"],
        ):
            with self.subTest(bad_cli=bad_cli), mock.patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as ctx:
                    ssl.main(bad_cli)
                self.assertEqual(ctx.exception.code, 2)

        # Direct verify() refuses empty/malformed edit_id.
        gp = ssl.GooglePlaySync(credentials=dummy_gp_creds, package_name="com.example.app")
        with self.assertRaises(ssl.StoreSyncError):
            gp.verify(
                ssl.StoreListingBundle(app_store_locales=[], google_play_locales=[], checked_field_count=0),
                edit_id="",
            )

    def test_review_hardening_asc_first_release_and_play_null_notes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle_dir = populate_synthetic_bundle(root, version="0.1.0")
            config = ssl.StoreMetadataConfig(
                ios_bundle_id="com.example.app",
                android_package="com.example.app",
                marketing_origin="https://example.test",
            )
            bundle = ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir,
                config=config,
                expected_version="0.1.0",
                store="all",
                rules=ssl.ListingRules(locales=("en",)),
            )

            # First-release ASC reuse & retarget preserve existing copyright and releaseType
            # without needing copyright_holder.
            key_path = root / "AuthKey_ABCDE12345.p8"
            gen_p8 = subprocess.run(
                [ssl._openssl_bin(), "ecparam", "-name", "prime256v1", "-genkey", "-noout"],
                capture_output=True,
                check=True,
            )
            key_path.write_bytes(gen_p8.stdout)
            creds = ssl.AppStoreCredentials(
                key_path=key_path,
                key_id="ABCDE12345",
                issuer_id="11111111-2222-3333-4444-555555555555",
            )
            version_attrs: dict[str, Any] = {
                "platform": "IOS",
                "versionString": "1.0",
                "appStoreState": "PREPARE_FOR_SUBMISSION",
                "copyright": "2026 Existing Corp",
                "releaseType": "AFTER_APPROVAL",
            }
            patched_attrs: list[dict[str, Any]] = []
            incomplete_once = {"fired": False}
            asc_state: dict[str, Any] = {
                "next_id": 1,
                "info_locs": [],
                "vlocs": [],
                "sets": [],
                "shots": {},
            }

            def alloc(prefix: str) -> str:
                asc_state["next_id"] += 1
                return f"{prefix}-{asc_state['next_id']}"

            def asc_transport(
                method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
            ) -> tuple[int, bytes]:
                if url.startswith("https://storage.example.test/"):
                    return 200, b""
                path = urllib.parse.urlsplit(url).path
                req = json.loads(body.decode("utf-8")) if body else {}
                if method == "GET" and path == "/v1/apps":
                    if not incomplete_once["fired"]:
                        incomplete_once["fired"] = True
                        raise http.client.IncompleteRead(b"partial")
                    return 200, json.dumps({
                        "data": [{"id": "app-1", "attributes": {"bundleId": "com.example.app"}}]
                    }).encode()
                if method == "GET" and path == "/v1/apps/app-1/appStoreVersions":
                    return 200, json.dumps({
                        "data": [{"id": "ver-1", "attributes": dict(version_attrs)}]
                    }).encode()
                if method == "PATCH" and path == "/v1/appStoreVersions/ver-1":
                    attrs = req["data"]["attributes"]
                    patched_attrs.append(attrs)
                    version_attrs.update(attrs)
                    return 200, json.dumps({"data": {"id": "ver-1", "attributes": dict(version_attrs)}}).encode()
                if method == "GET" and path == "/v1/apps/app-1/appInfos":
                    return 200, json.dumps({
                        "data": [{"id": "info-1", "attributes": {"state": "PREPARE_FOR_SUBMISSION"}}]
                    }).encode()
                if method == "GET" and path.endswith("/appInfoLocalizations"):
                    return 200, json.dumps({"data": asc_state["info_locs"]}).encode()
                if method == "POST" and path == "/v1/appInfoLocalizations":
                    rec = {"id": alloc("il"), "attributes": dict(req["data"]["attributes"])}
                    asc_state["info_locs"].append(rec)
                    return 201, json.dumps({"data": rec}).encode()
                if method == "GET" and path.endswith("/appStoreVersionLocalizations"):
                    return 200, json.dumps({"data": asc_state["vlocs"]}).encode()
                if method == "POST" and path == "/v1/appStoreVersionLocalizations":
                    rec = {"id": alloc("vl"), "attributes": dict(req["data"]["attributes"])}
                    asc_state["vlocs"].append(rec)
                    return 201, json.dumps({"data": rec}).encode()
                if method == "GET" and path.endswith("/appScreenshotSets"):
                    return 200, json.dumps({"data": asc_state["sets"]}).encode()
                if method == "POST" and path == "/v1/appScreenshotSets":
                    rec = {"id": alloc("set"), "attributes": dict(req["data"]["attributes"])}
                    asc_state["sets"].append(rec)
                    asc_state["shots"][rec["id"]] = []
                    return 201, json.dumps({"data": rec}).encode()
                if method == "GET" and path.endswith("/appScreenshots"):
                    set_id = path.split("/")[-2]
                    return 200, json.dumps({"data": asc_state["shots"].get(set_id, [])}).encode()
                if method == "POST" and path == "/v1/appScreenshots":
                    set_id = req["data"]["relationships"]["appScreenshotSet"]["data"]["id"]
                    req_attrs = req["data"]["attributes"]
                    shot_id = alloc("shot")
                    rec = {
                        "id": shot_id,
                        "attributes": {
                            "fileName": req_attrs["fileName"],
                            "fileSize": req_attrs["fileSize"],
                            "sourceFileChecksum": None,
                            "assetDeliveryState": {"state": "AWAITING_UPLOAD"},
                            "uploadOperations": [{
                                "method": "PUT",
                                "url": f"https://storage.example.test/{shot_id}",
                                "offset": 0,
                                "length": req_attrs["fileSize"],
                                "requestHeaders": [],
                            }],
                        },
                    }
                    asc_state["shots"].setdefault(set_id, []).append(rec)
                    return 201, json.dumps({"data": rec}).encode()
                if method == "PATCH" and path.startswith("/v1/appScreenshots/"):
                    shot_id = path.rsplit("/", 1)[1]
                    for shots in asc_state["shots"].values():
                        for shot in shots:
                            if shot["id"] == shot_id:
                                shot["attributes"]["sourceFileChecksum"] = req["data"]["attributes"]["sourceFileChecksum"]
                                shot["attributes"]["assetDeliveryState"] = {"state": "COMPLETE"}
                                return 200, json.dumps({"data": shot}).encode()
                if method == "PATCH" and path.endswith("/relationships/appScreenshots"):
                    return 204, b""
                raise AssertionError(f"Unhandled ASC request: {method} {url}")

            asc = ssl.AppStoreConnectSync(
                credentials=creds,
                ios_bundle_id="com.example.app",
                transport=asc_transport,
                clock=lambda: 1_796_400_000.0,
                sleep=lambda _s: None,
                log=lambda _m: None,
                copyright_holder=None,
            )
            # Retarget 1.0 -> 0.1.0 succeeds (also retrying the transient IncompleteRead) and keeps
            # existing copyright & releaseType untouched.
            asc.dry_run(bundle, "0.1.0")
            self.assertTrue(incomplete_once["fired"])
            asc.apply(bundle, "0.1.0", poll_seconds=10.0)
            self.assertEqual(patched_attrs, [{"versionString": "0.1.0"}])
            self.assertEqual(version_attrs["copyright"], "2026 Existing Corp")
            self.assertEqual(version_attrs["releaseType"], "AFTER_APPROVAL")
            # Subsequent reuse on 0.1.0 with copyright_holder=None also succeeds.
            asc.dry_run(bundle, "0.1.0")

            # Google Play dry_run and verify tolerate "releaseNotes": null without TypeError.
            gen_rsa = subprocess.run(
                [ssl._openssl_bin(), "genrsa", "2048"],
                capture_output=True,
                check=True,
            )
            gp_creds = ssl.GooglePlayCredentials(
                service_account_path=root / "sa.json",
                client_email="bot@example.iam.gserviceaccount.com",
                private_key_pem=gen_rsa.stdout.decode("utf-8"),
                token_uri="https://oauth2.googleapis.com/token",
            )
            saved_track_notes: list[dict[str, Any]] = []

            def gp_transport(
                method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
            ) -> tuple[int, bytes]:
                if url == "https://oauth2.googleapis.com/token":
                    return 200, json.dumps({"access_token": "tok", "expires_in": 3600}).encode()
                path = urllib.parse.urlsplit(url).path
                if method == "POST" and path.endswith("/edits"):
                    return 200, json.dumps({"id": "edit-1"}).encode()
                if method == "GET" and path.endswith("/tracks/internal"):
                    return 200, json.dumps({
                        "track": "internal",
                        "releases": [{"status": "draft", "versionCodes": ["42"], "releaseNotes": None}],
                    }).encode()
                if method == "PUT" and path.endswith("/tracks/internal"):
                    payload = json.loads(body.decode("utf-8"))
                    saved_track_notes[:] = payload["releases"][0]["releaseNotes"]
                    return 200, body
                if method in ("PUT", "DELETE", "POST"):
                    return 200, b"{}"
                raise AssertionError(f"Unhandled Play request: {method} {url}")

            gp = ssl.GooglePlaySync(
                credentials=gp_creds,
                package_name="com.example.app",
                transport=gp_transport,
                sleep=lambda _s: None,
                log=lambda _m: None,
            )
            gp.dry_run(bundle, play_track="internal", version_code="42")
            self.assertEqual(len(saved_track_notes), 1)
            self.assertEqual(saved_track_notes[0]["language"], "en-US")
            with self.assertRaisesRegex(ssl.StoreSyncError, "Release notes mismatch"):
                gp.verify(bundle, edit_id="edit-1", play_track="internal", version_code="42")

    def test_review_hardening_compose_validation_and_env_pairing(self) -> None:
        # ComposeStyle.from_json rejects non-dict colors/fonts and bool featureSceneBox.
        for bad in (
            {"colors": 123},
            {"colors": ["#112233"]},
            {"colors": []},
            {"colors": False},
            {"fonts": []},
            {"preferredFonts": False},
            {"featureSceneBox": [False, False, True, True]},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cs.ComposeStyle.from_json(bad)

        # ComposeStyle.load validates schemaVersion and top-level keys.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "store").mkdir()
            rules_path = root / "store" / "listing_rules.json"
            for bad_top in (
                {"compose": {}},
                {"schemaVersion": True, "compose": {}},
                {"schemaVersion": 2, "compose": {}},
                {"schemaVersion": 1, "composed": {}},
            ):
                rules_path.write_text(json.dumps(bad_top), encoding="utf-8")
                with self.subTest(bad_top=bad_top), self.assertRaises(ValueError):
                    cs.ComposeStyle.load(root)

            # _font_file validates the font loads (unreadable file falls through).
            broken_font = root / "broken.ttf"
            broken_font.write_bytes(b"not a truetype font")
            self.assertIsNone(cs._font_file("broken.ttf", root))

            # CAPTION_FONT_<LOCALE> does not inherit global CAPTION_FONT_INDEX,
            # and global CAPTION_FONT does not inherit CAPTION_FONT_INDEX_<LOCALE>.
            real_font = find_test_font()
            style = cs.ComposeStyle(fonts={"fallback": real_font})
            with mock.patch.dict(os.environ, {}, clear=False):
                for key in ("CAPTION_FONT", "CAPTION_FONT_INDEX", "CAPTION_FONT_EN", "CAPTION_FONT_INDEX_EN"):
                    os.environ.pop(key, None)
                os.environ["CAPTION_FONT"] = real_font
                os.environ["CAPTION_FONT_INDEX"] = "999"
                os.environ["CAPTION_FONT_EN"] = real_font
                self.assertEqual(cs.resolve_caption_font("en", root, style), (real_font, 0))
                os.environ.pop("CAPTION_FONT_EN")
                os.environ["CAPTION_FONT_INDEX"] = "0"
                os.environ["CAPTION_FONT_INDEX_EN"] = "999"
                self.assertEqual(cs.resolve_caption_font("en", root, style), (real_font, 0))

    def test_app_store_guideline_237_price_and_free_reference_checks(self) -> None:
        # Must flag price, free, and discount terms across JA, EN, ZH-Hans, ZH-Hant,
        # fullwidth variants, and currencies, returning the full matched token.
        for bad, expected in (
            ("無料の過去問演習・解説とAI記述採点", "無料"),
            ("すべて無料・ログイン不要", "無料"),
            ("無償で利用できます", "無償"),
            ("タダで使える学習アプリ", "タダ"),
            ("ゼロ円ではじめる", "ゼロ円"),
            ("期間限定割引", "割引"),
            ("大幅値下げ実施中", "値下げ"),
            ("特別価格でご提供", "特別価格"),
            ("特価セール", "特価"),
            ("半額キャンペーン", "半額"),
            ("サマーセール", "セール"),
            ("500円から", "500円"),
            ("1,500円", "1,500円"),
            ("０円スタート", "0円"),
            ("30%オフ", "30%オフ"),
            ("Free offline AI on your device", "Free"),
            ("Ｆｒｅｅ offline AI", "Free"),
            ("Chat free offline", "free"),
            ("Start your free-trial today", "free"),
            ("Free up to 100 scans", "Free"),
            ("Local AI—free on your device", "free"),
            ("Try it free—form your habits", "free"),
            ("-Free offline AI", "Free"),
            ("Cost-free local AI", "Cost-free"),
            ("Fee-free study", "Fee-free"),
            ("Freemium study plan", "Freemium"),
            ("Freeware utility", "Freeware"),
            ("Discounted study packs", "Discounted"),
            ("Now on sale", "sale"),
            ("Summer sale event", "sale"),
            ("study,sale,notes", "sale"),
            ("50% off this week", "50% off"),
            ("12.5% off launch week", "12.5% off"),
            ("50%-off launch offer", "50%-off"),
            ("５０％ＯＦＦ", "50%OFF"),
            ("Included at no cost", "no cost"),
            ("Zero-cost local mode", "Zero-cost"),
            ("No-cost flashcards", "No-cost"),
            ("Available at no charge", "no charge"),
            ("No fees, no account needed", "No fees"),
            ("Zero fees forever", "Zero fees"),
            ("No charges or hidden costs", "No charges"),
            ("No costs to start", "No costs"),
            ("Only $4.99", "$4.99"),
            ("Only ＄4.99", "$4.99"),
            ("Just $.99 today", "$.99"),
            ("Pack 4.99€", "4.99€"),
            ("Pack 500¥", "500¥"),
            ("Pack 5$", "5$"),
            ("￥1,500", "¥1,500"),
            ("USD 49.99 pack", "USD 49.99"),
            ("５００ ＪＰＹ", "500 JPY"),
            ("本地 AI 免费离线运行", "免费"),
            ("本機 AI 免費離線執行", "免費"),
            ("今日限免", "限免"),
            ("限时折扣", "折扣"),
            ("限时8折", "8折"),
            ("全场7.5折", "7.5折"),
            ("限时0.5折", "0.5折"),
            ("85折入手", "85折"),
            ("限时优惠开启", "限时优惠"),
            ("限時優惠進行中", "限時優惠"),
            ("特惠活动", "特惠"),
            ("优惠价体验", "优惠价"),
            ("優惠價體驗", "優惠價"),
            ("0元体验", "0元"),
            ("零元開始", "零元"),
            ("仅需6元", "6元"),
            ("9.9元解锁", "9.9元"),
            ("新台幣 199 元", "199 元"),
        ):
            with self.subTest(bad=bad):
                self.assertEqual(asp.find_app_store_price_reference(bad), expected)

        # Must not false-positive on compound adjectives, dates, math terms, or unrelated substrings.
        for ok in (
            "過去問演習・AI解説と午後記述採点",
            "データダウンロード対応",
            "セールスエンジニア試験対策",
            "100%オフライン動作",
            "100% offline on your device",
            "Ad-free and hands-free voice chat",
            "Ad–free and Hands−free voice chat",
            "Distraction-free reading mode",
            "Free-form AI chat",
            "Free-text meal logging",
            "Free-response exam grading",
            "Free up storage space",
            "Freedom to choose local or cloud",
            "Sales report and wholesale tracker",
            "Point of sale terminal guide",
            "Point-of-sale terminal guide",
            "Point–of–sale terminal guide",
            "Point‐of‐sale terminal guide",
            "Point of\nsale terminal guide",
            "①円グラフで栄養を確認",
            "②元のページをすぐ開ける",
            "①元気な毎日を記録",
            "③折線圖追蹤趨勢",
            "2020元旦アップデート",
            "2020元年記念",
            "10元素一覧",
            "3次元グラフィックと1元配置・10元配置",
            "3折りパンフレット読み取り",
        ):
            with self.subTest(ok=ok):
                self.assertIsNone(asp.find_app_store_price_reference(ok))

        # Line-wrapped hyphenated -free compounds stay intact when joined,
        # while spaced dashes and em-dashes before "free" are never collapsed into an exemption.
        self.assertIsNone(
            asp.find_app_store_price_reference(asp.join_caption_lines(["Ad-", "free reading"]))
        )
        self.assertIsNone(
            asp.find_app_store_price_reference(asp.join_caption_lines(["Hands-", "free voice chat"]))
        )
        for bad_lines in (
            ["Kokage - Free AI chat"],
            ["Offline AI — free to use"],
            ["Offline AI -", "free to use"],
            ["Offline AI —", "free forever"],
            ["Local AI –", "free on your device"],
            ["- Free offline AI"],
        ):
            with self.subTest(bad_lines=bad_lines):
                self.assertEqual(
                    asp.find_app_store_price_reference(asp.join_caption_lines(bad_lines)).lower(),  # type: ignore[union-attr]
                    "free",
                )

        cfg = make_test_config()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle_dir = populate_synthetic_bundle(root, version="2.0.0")
            listing = bundle_dir / "listing_copy.md"
            base_text = listing.read_text(encoding="utf-8")

            # Free/price wording is allowed in App Store Description, What's New, and Google Play fields.
            allowed_text = (
                base_text
                .replace(
                    "こかげは3DのAIキャラクターと会話できるアプリです。",
                    "問題演習とAI解説はすべて無料。アプリ内課金は500円からです。",
                )
                .replace(
                    "Fresh update for 2.0.0.",
                    "Free offline study mode and $0 starter notes.",
                )
                .replace(
                    "端末内でもクラウドでも声で話せる3DのAIキャラクター。",
                    "無料解説つき。端末内でもクラウドでも声で話せる。",
                )
            )
            listing.write_text(allowed_text, encoding="utf-8")
            ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0"
            )

            # Rejects price/free wording in App Store name, subtitle, keywords, and promotional text.
            for old, new, field_label in (
                ("こかげ - テスト", "無料のテストアプリ", "名前"),
                ("端末内でもクラウドでも", "無料の過去問演習・解説とAI記述採点", "サブタイトル"),
                ("avatar,VRM,anime,offline", "avatar,free,anime,offline", "Keywords"),
                (
                    "Talk with a 3D AI character offline or on Kokage Cloud.",
                    "Chat free offline or on Kokage Cloud.",
                    "Promotional text",
                ),
            ):
                listing.write_text(base_text.replace(old, new, 1), encoding="utf-8")
                with self.subTest(field=field_label), self.assertRaises(ssl.StoreSyncError) as ctx:
                    ssl.load_and_validate_bundle(
                        bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0"
                    )
                self.assertIn("APP STORE GUIDELINE 2.3.7 PRICE/FREE REFERENCE", str(ctx.exception))
                self.assertIn(field_label, str(ctx.exception))

            # Restore clean listing_copy.md and test bundle captions.json enforcement in sync & compose.
            listing.write_text(base_text, encoding="utf-8")
            captions_path = bundle_dir / "captions.json"
            clean_captions = {
                "slots": ["01_home"],
                "wordmarks": {"ja": "テスト", "en": "Test"},
                "feature_captions": {"ja": ["無料解説つき機能カード"], "en": ["Free Play feature graphic"]},
                "captions": {
                    "ja": {"01_home": ["データダウンロード対応", "100%オフライン演習"]},
                    "en": {"01_home": ["Hands-", "free and ad-free study"]},
                },
            }
            captions_path.write_text(json.dumps(clean_captions, ensure_ascii=False), encoding="utf-8")
            # Play-only feature_captions may mention 無料/Free; clean screenshot captions pass both tools.
            ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0"
            )
            cs.load_captions(captions_path)

            # Violating screenshot captions fail both store-listing-sync (app-store/all) and compose.
            bad_captions = {
                **clean_captions,
                "captions": {
                    "ja": {"01_home": ["選択肢ごとの詳しいAI解説が", "すべて無料・ログイン不要"]},
                    "en": {"01_home": ["Study pack now on", "sale today"]},
                },
            }
            captions_path.write_text(json.dumps(bad_captions, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ssl.StoreSyncError) as sync_ctx:
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0", store="app-store"
                )
            self.assertIn("captions[ja][01_home]", str(sync_ctx.exception))
            self.assertIn("captions[en][01_home]", str(sync_ctx.exception))

            # Google Play-only sync does not enforce App Store Guideline 2.3.7 on captions.json.
            ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0", store="google-play"
            )

            with self.assertRaises(ValueError) as comp_ctx:
                cs.load_captions(captions_path)
            self.assertIn("Guideline 2.3.7", str(comp_ctx.exception))
            self.assertIn("captions[ja][01_home]", str(comp_ctx.exception))
            self.assertIn("captions[en][01_home]", str(comp_ctx.exception))

            # Fail-closed captions.json structure, unknown locales, locale mismatch, and symlink/dir checks.
            for bad_doc, expected_err in (
                ({"captions": "not-a-dict"}, "expected 'captions' object"),
                ({"captions": {}}, "no captions found for configured locales"),
                ({"captions": {"ja-JP": {"01_home": ["すべて無料"]}}}, "unknown locale key"),
                ({"captions": {"ja": {}}}, "must be a non-empty object"),
                ({"captions": {"ja": {"01_home": []}}}, "must be a non-empty list"),
                ({"captions": {"ja": {"01_home": ["   "]}}}, "must be a non-empty list"),
                ({"captions": {"ja": {"01_home": [123]}}}, "must be a non-empty list"),
            ):
                captions_path.write_text(json.dumps(bad_doc, ensure_ascii=False), encoding="utf-8")
                with self.subTest(bad_doc=bad_doc), self.assertRaisesRegex(ssl.StoreSyncError, expected_err):
                    ssl.load_and_validate_bundle(
                        bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0", store="app-store"
                    )

            # Complete locale mismatch against rules.locales fails closed.
            captions_path.write_text(
                json.dumps({"captions": {"en": {"01_home": ["Clean caption"]}}}), encoding="utf-8"
            )
            with self.assertRaisesRegex(ssl.StoreSyncError, "no captions found for configured locales"):
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir,
                    config=cfg,
                    expected_version="2.0.0",
                    store="app-store",
                    rules=ssl.ListingRules(locales=("ja",)),
                )

            # Malformed JSON, dangling symlink, and directory at captions.json all fail closed.
            captions_path.write_text("{broken json", encoding="utf-8")
            with self.assertRaisesRegex(ssl.StoreSyncError, "Malformed JSON"):
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0", store="app-store"
                )
            captions_path.unlink()
            captions_path.symlink_to(root / "does-not-exist.json")
            with self.assertRaisesRegex(ssl.StoreSyncError, "Failed to read"):
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0", store="app-store"
                )
            captions_path.unlink()
            captions_path.mkdir()
            with self.assertRaisesRegex(ssl.StoreSyncError, "Failed to read"):
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir, config=cfg, expected_version="2.0.0", store="app-store"
                )

            # build_bundle rejects violating captions atomically without overwriting existing outputs.
            comp_bundle = root / "compose_atomic"
            write_compose_raws(comp_bundle, "iphone", ("ja",), ("01_home",))
            icon = comp_bundle / "icon.png"
            Image.new("RGB", (128, 128)).save(icon)
            comp_caps = comp_bundle / "captions.json"
            style = cs.ComposeStyle(archive_prefix="example", default_wordmark="Example",
                                    fonts={"fallback": find_test_font()})
            comp_caps.write_text(json.dumps({
                "slots": ["01_home"],
                "wordmarks": {"ja": "テスト"},
                "captions": {"ja": {"01_home": ["過去問を", "毎日演習"]}},
            }, ensure_ascii=False), encoding="utf-8")
            cs.build_bundle(
                bundle_dir=comp_bundle, captions_path=comp_caps, icon_path=icon,
                repo_root=comp_bundle, style=style,
            )
            sentinel = comp_bundle / "upload/App Store/iPhone 6.3 inch - Japanese/1.png"
            before = sentinel.read_bytes()
            comp_caps.write_text(json.dumps({
                "slots": ["01_home"],
                "wordmarks": {"ja": "テスト"},
                "captions": {"ja": {"01_home": ["すべて無料"]}},
            }, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Guideline 2.3.7"):
                cs.build_bundle(
                    bundle_dir=comp_bundle, captions_path=comp_caps, icon_path=icon,
                    repo_root=comp_bundle, style=style,
                )
            self.assertEqual(sentinel.read_bytes(), before)

    def test_app_store_guideline_237_screenshot_ocr_checks(self) -> None:
        # Line-level and line-pair OCR scanning (including hyphen-wrap and Point-of-sale guards).
        for lines, expected_match in (
            (["PP-OCRv6", "Free, works offline"], "Free"),
            (["PP-OCRv6", "無料、オフライン対応"], "無料"),
            (["PP-OCRv6", "免费，可离线运行"], "免费"),
            (["PP-OCRv6", "免費，可離線執行"], "免費"),
            (["Upgrade", "Only $4.99 / mo"], "$4.99"),
            (["Special offer", "50%", "off this week"], "50% off"),
            (["Available at", "no", "cost today"], "no cost"),
            (["Cost-", "free local AI"], "Cost-free"),
            (["Offline AI —", "free forever"], "free"),
            # Next line starting with "Text" must NOT cancel a real "Free" on the prior line.
            (["Try for Free", "Text recognition"], "Free"),
            # "Point of" + "sale, Free today" skips exempt "sale" but still catches "Free".
            (["Point of", "sale, Free today"], "Free"),
            # "Point of" + "sale ..." must still scan the adjacent wrapped line pair.
            (["Point of", "sale 50%", "off today"], "50% off"),
            (["Point of", "sale — no", "cost"], "no cost"),
            (["Point of", "sale $", "4.99"], "$ 4.99"),
            (["Point of", "sale 500", "円"], "500 円"),
        ):
            with self.subTest(lines=lines):
                hit = asp.scan_ocr_lines_for_price_reference(lines)
                self.assertIsNotNone(hit)
                assert hit is not None
                self.assertEqual(hit[0].lower(), expected_match.lower())

        for ok_lines in (
            ["Now", "Salmon fillets", "Use one"],
            ["Ad-", "free reading"],
            ["Hands-", "free voice chat"],
            ["Point of", "sale terminal"],
            ["Point of", "sale and Point of", "sale"],
            ["100%", "offline on your device"],
            [],
        ):
            with self.subTest(ok_lines=ok_lines):
                self.assertIsNone(asp.scan_ocr_lines_for_price_reference(ok_lines))

        # Long OCR snippets are normalized and truncated cleanly.
        long_hit = asp.scan_ocr_lines_for_price_reference(["Free " + ("word " * 40)])
        self.assertIsNotNone(long_hit)
        assert long_hit is not None
        self.assertLessEqual(len(long_hit[1]), 120)
        self.assertTrue(long_hit[1].endswith("..."))

        # Invalid mode is rejected.
        with self.assertRaises(ValueError):
            asp.scan_app_store_screenshots([], mode="bogus")

        # Fallback and require-mode behavior when backends are unavailable or partial.
        p_en = Path("/tmp/en_shot.png")
        p_ja = Path("/tmp/ja_shot.png")
        targets = [("en", "en_1.png", p_en), ("ja", "ja_1.png", p_ja)]
        with (
            mock.patch.object(asp.sys, "platform", "darwin"),
            mock.patch.object(
                asp,
                "_run_apple_vision_ocr",
                side_effect=asp.ScreenshotOcrUnavailableError("vision blocked"),
            ),
            mock.patch.object(
                asp,
                "_run_tesseract_ocr",
                return_value=(
                    {("en", p_en): ["PP-OCRv6", "Free, works offline"]},
                    ["WARNING: skipped ja (jpn)"],
                ),
            ),
        ):
            res_auto = asp.scan_app_store_screenshots(targets, mode="auto")
            self.assertEqual(res_auto.backend, "tesseract")
            self.assertEqual(res_auto.scanned_count, 1)
            self.assertEqual(len(res_auto.violations), 1)
            self.assertEqual(res_auto.violations[0].match, "Free")
            self.assertEqual(len(res_auto.warnings), 1)

            with self.assertRaises(asp.ScreenshotOcrUnavailableError):
                asp.scan_app_store_screenshots(targets, mode="require")

        with (
            mock.patch.object(asp.sys, "platform", "linux"),
            mock.patch.object(
                asp,
                "_run_tesseract_ocr",
                side_effect=asp.ScreenshotOcrUnavailableError("tesseract not found"),
            ),
        ):
            res_missing = asp.scan_app_store_screenshots(targets, mode="auto")
            self.assertIsNone(res_missing.backend)
            self.assertEqual(res_missing.scanned_count, 0)
            self.assertEqual(len(res_missing.warnings), 1)
            self.assertIn("Guideline 2.3.7", res_missing.warnings[0])

            with self.assertRaises(asp.ScreenshotOcrUnavailableError):
                asp.scan_app_store_screenshots(targets, mode="require")

        # Custom extractor missing a path fails closed.
        with self.assertRaises(asp.ScreenshotOcrError):
            asp.scan_app_store_screenshots(
                targets,
                mode="auto",
                extractor=lambda _pairs: {p_en: ["clean"]},
            )

        # Cached swiftc compile failure must NOT repeatedly invoke swift on PATH,
        # and partial Vision failures must report the caller's full screenshot label.
        with (
            mock.patch.object(asp.sys, "platform", "darwin"),
            mock.patch.object(asp, "_ensure_vision_helper_binary", return_value=None),
            mock.patch.object(asp, "_VISION_COMPILE_ERROR", "xcode license required"),
            mock.patch.object(asp.shutil, "which", return_value="/usr/bin/swift") as which_mock,
            mock.patch.object(
                asp,
                "_run_tesseract_ocr",
                return_value=({("en", p_en): ["Clean"], ("ja", p_ja): ["Clean"]}, []),
            ),
        ):
            fallback_res = asp.scan_app_store_screenshots(targets, mode="auto")
            self.assertEqual(fallback_res.backend, "tesseract")
            which_mock.assert_not_called()

        with tempfile.TemporaryDirectory() as td_vision:
            r_vis = Path(td_vision)
            shot_a = r_vis / "a.png"
            shot_b = r_vis / "b.png"
            shot_a.write_bytes(b"a")
            shot_b.write_bytes(b"b")
            partial_json = json.dumps(
                [
                    {"index": 0, "path": str(shot_a.resolve()), "lines": ["無料、オフライン対応"]},
                    {"index": 1, "path": str(shot_b.resolve()), "lines": [], "ocrError": "vision err"},
                ],
                ensure_ascii=False,
            )
            fake_bin = r_vis / "fake_vision"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            with (
                mock.patch.object(asp.sys, "platform", "darwin"),
                mock.patch.object(asp, "_ensure_vision_helper_binary", return_value=fake_bin),
                mock.patch.object(
                    asp.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(
                        args=[str(fake_bin)], returncode=0, stdout=partial_json, stderr=""
                    ),
                ) as run_mock,
            ):
                partial_res = asp.scan_app_store_screenshots(
                    [
                        ("ja", "App Store/iPhone 6.3 inch - Japanese/1.png", shot_a),
                        ("en", "App Store/iPad 13 inch - English/1.png", shot_b),
                    ],
                    mode="auto",
                )
                self.assertEqual(partial_res.backend, "apple-vision")
                self.assertEqual(len(partial_res.violations), 1)
                self.assertEqual(partial_res.violations[0].match, "無料")
                self.assertEqual(len(partial_res.warnings), 1)
                self.assertIn("App Store/iPad 13 inch - English/1.png", partial_res.warnings[0])
                # Verify UTF-8 decoding is explicitly requested (safe under LC_ALL=C).
                self.assertEqual(run_mock.call_args.kwargs.get("encoding"), "utf-8")
                self.assertEqual(run_mock.call_args.kwargs.get("errors"), "replace")

        # Sync and compose integration with injected deterministic OCR extractor.
        cfg = make_test_config()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle_dir = populate_synthetic_bundle(root, version="2.0.0")
            ja_shot = bundle_dir / "upload/App Store/iPad 13 inch - Japanese/1.png"
            en_shot = bundle_dir / "upload/App Store/iPhone 6.3 inch - English/1.png"

            def fake_sync_ocr(pairs: Any) -> dict[Path, list[str]]:
                out: dict[Path, list[str]] = {}
                for _loc, path in pairs:
                    if path == ja_shot:
                        out[path] = ["PP-OCRv6", "無料、オフライン対応"]
                    elif path == en_shot:
                        out[path] = ["Qwen3.5 2B", "Free, works offline"]
                    else:
                        out[path] = ["Now", "Salmon fillets"]
                return out

            # auto & require fail closed on in-app UI price/free matches.
            for mode in ("auto", "require"):
                with self.subTest(sync_mode=mode), self.assertRaises(ssl.StoreSyncError) as ctx:
                    ssl.load_and_validate_bundle(
                        bundle_dir=bundle_dir,
                        config=cfg,
                        expected_version="2.0.0",
                        store="app-store",
                        screenshot_ocr=mode,
                        screenshot_ocr_extractor=fake_sync_ocr,
                    )
                msg = str(ctx.exception)
                self.assertIn("APP STORE GUIDELINE 2.3.7 PRICE/FREE REFERENCE", msg)
                self.assertIn("無料、オフライン対応", msg)
                self.assertIn("Free, works offline", msg)

            # warn emits warnings via callback and bundle.warnings without failing.
            seen_warnings: list[str] = []
            warn_bundle = ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir,
                config=cfg,
                expected_version="2.0.0",
                store="app-store",
                screenshot_ocr="warn",
                screenshot_ocr_extractor=fake_sync_ocr,
                warn=seen_warnings.append,
            )
            self.assertEqual(len(warn_bundle.warnings), 2)
            self.assertEqual(seen_warnings, list(warn_bundle.warnings))

            # off skips OCR completely.
            called = False

            def should_not_run(pairs: Any) -> dict[Path, list[str]]:
                nonlocal called
                called = True
                return {path: ["Free"] for _loc, path in pairs}

            ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir,
                config=cfg,
                expected_version="2.0.0",
                store="app-store",
                screenshot_ocr="off",
                screenshot_ocr_extractor=should_not_run,
            )
            self.assertFalse(called)

            # Google Play-only sync skips App Store screenshot OCR.
            ssl.load_and_validate_bundle(
                bundle_dir=bundle_dir,
                config=cfg,
                expected_version="2.0.0",
                store="google-play",
                screenshot_ocr="require",
                screenshot_ocr_extractor=should_not_run,
            )
            self.assertFalse(called)

            # Invalid mode in load_and_validate_bundle fails closed.
            with self.assertRaises(ssl.StoreSyncError):
                ssl.load_and_validate_bundle(
                    bundle_dir=bundle_dir,
                    config=cfg,
                    expected_version="2.0.0",
                    screenshot_ocr="invalid",
                )

            # Compose scans iphone/ipad raw captures atomically before touching outputs,
            # and leaves android raw captures exempt.
            comp_bundle = root / "compose_ocr"
            write_compose_raws(comp_bundle, "iphone", ("en",), ("01_home",))
            write_compose_raws(comp_bundle, "ipad", ("en",), ("01_home",))
            write_compose_raws(comp_bundle, "android", ("en",), ("01_home",))
            icon = comp_bundle / "icon.png"
            Image.new("RGB", (128, 128)).save(icon)
            comp_caps = comp_bundle / "captions.json"
            comp_caps.write_text(
                json.dumps(
                    {
                        "slots": ["01_home"],
                        "wordmarks": {"en": "Example"},
                        "captions": {"en": {"01_home": ["Organize your", "everyday items"]}},
                    }
                ),
                encoding="utf-8",
            )
            style = cs.ComposeStyle(
                archive_prefix="example",
                default_wordmark="Example",
                fonts={"fallback": find_test_font()},
            )

            seen_compose_paths: list[Path] = []

            def clean_compose_ocr(pairs: Any) -> dict[Path, list[str]]:
                seen_compose_paths.extend(p for _loc, p in pairs)
                # Android should never be passed to App Store OCR.
                return {p: ["Now", "Ready"] for _loc, p in pairs}

            cs.build_bundle(
                bundle_dir=comp_bundle,
                captions_path=comp_caps,
                icon_path=icon,
                repo_root=comp_bundle,
                style=style,
                screenshot_ocr="require",
                screenshot_ocr_extractor=clean_compose_ocr,
            )
            self.assertEqual(len(seen_compose_paths), 2)
            self.assertTrue(all("android" not in str(p) for p in seen_compose_paths))

            sentinel = comp_bundle / "upload/App Store/iPhone 6.3 inch - English/1.png"
            before = sentinel.read_bytes()

            def dirty_compose_ocr(pairs: Any) -> dict[Path, list[str]]:
                return {
                    p: (["Free, works offline"] if "ipad" in str(p) else ["Clean"])
                    for _loc, p in pairs
                }

            with self.assertRaisesRegex(ValueError, "Guideline 2.3.7"):
                cs.build_bundle(
                    bundle_dir=comp_bundle,
                    captions_path=comp_caps,
                    icon_path=icon,
                    repo_root=comp_bundle,
                    style=style,
                    screenshot_ocr="auto",
                    screenshot_ocr_extractor=dirty_compose_ocr,
                )
            self.assertEqual(sentinel.read_bytes(), before)

            comp_warnings: list[str] = []
            comp_res = cs.build_bundle(
                bundle_dir=comp_bundle,
                captions_path=comp_caps,
                icon_path=icon,
                repo_root=comp_bundle,
                style=style,
                screenshot_ocr="warn",
                screenshot_ocr_extractor=dirty_compose_ocr,
                warn=comp_warnings.append,
            )
            self.assertEqual(len(comp_res["warnings"]), 1)
            self.assertEqual(comp_warnings, comp_res["warnings"])

            # Real end-to-end OCR smoke test on a rendered PNG with no mocked extractor:
            # if macOS Vision or tesseract is active, it must catch "Free, works offline";
            # otherwise it must emit a non-empty skip warning (never silent pass).
            from PIL import ImageDraw, ImageFont

            real_png = root / "real_ocr_shot.png"
            img = Image.new("RGB", (800, 260), (248, 246, 240))
            draw = ImageDraw.Draw(img)
            font = ImageFont.truetype(find_test_font(), 48)
            draw.text((40, 40), "PP-OCRv6", fill=(20, 20, 20), font=font)
            draw.text((40, 130), "Free, works offline", fill=(20, 20, 20), font=font)
            img.save(real_png)
            real_res = asp.scan_app_store_screenshots(
                [("en", "real_ocr_shot.png", real_png)], mode="auto"
            )
            if real_res.backend is not None:
                self.assertEqual(len(real_res.violations), 1)
                self.assertEqual(real_res.violations[0].match.lower(), "free")
            else:
                self.assertTrue(real_res.warnings)

        # Direct script invocation works even when the store_listing package is absent from sys.path
        # (exercises the non-package sibling import branch under uv run).
        src_dir = Path(ssl.__file__).resolve().parent
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        runner = (
            "import runpy, sys\n"
            "src_dir, script = sys.argv[1], sys.argv[2]\n"
            "class BlockPkg:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'store_listing' or name.startswith('store_listing.'):\n"
            "            raise ModuleNotFoundError(name, name=name)\n"
            "        return None\n"
            "sys.meta_path.insert(0, BlockPkg())\n"
            "sys.path = [src_dir] + [p for p in sys.path if p != src_dir and not p.endswith('/src')]\n"
            "sys.argv = [script, '--help']\n"
            "runpy.run_path(script, run_name='__main__')\n"
        )
        for script_name in ("sync_store_listing.py", "compose_screenshots.py"):
            res = subprocess.run(
                [sys.executable, "-c", runner, str(src_dir), str(src_dir / script_name)],
                cwd=str(src_dir.parent.parent),
                env=clean_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
