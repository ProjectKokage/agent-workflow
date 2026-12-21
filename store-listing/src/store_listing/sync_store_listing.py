#!/usr/bin/env python3
"""Validate and stage store listings, changelogs, and screenshots to
App Store Connect and Google Play Developer API.

Uses the Python 3 standard library, Pillow, the system `openssl` CLI (for
ES256 and RS256 JWT signing), and optional local OCR (macOS Vision or
`tesseract`) for App Store screenshot text checks. Store rules (field limits,
App Store Guideline 2.3.7 metadata, caption, and screenshot text checks, image
sizes, terms Google Play refuses) live here; each app's own rules (retired
terms, phrases its privacy answers rule out, its locales, its copyright holder)
live in the app's `store/listing_rules.json`.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PIL import Image

if __package__:
    from .app_store_policy import (
        APP_STORE_PRICE_FORBIDDEN_FIELDS,
        SCREENSHOT_OCR_MODES,
        ScreenshotOcrError,
        ScreenshotOcrExtractor,
        ScreenshotOcrUnavailableError,
        find_app_store_price_reference,
        join_caption_lines,
        scan_app_store_screenshots,
    )
else:
    from app_store_policy import (  # type: ignore[import-not-found,no-redef]
        APP_STORE_PRICE_FORBIDDEN_FIELDS,
        SCREENSHOT_OCR_MODES,
        ScreenshotOcrError,
        ScreenshotOcrExtractor,
        ScreenshotOcrUnavailableError,
        find_app_store_price_reference,
        join_caption_lines,
        scan_app_store_screenshots,
    )

APP_STORE_MANAGED_DISPLAY_TYPES = ("APP_IPHONE_61", "APP_IPAD_PRO_3GEN_129")
APP_STORE_ALLOWED_DIMENSIONS: dict[str, tuple[tuple[int, int], ...]] = {
    "APP_IPHONE_61": ((1206, 2622), (1179, 2556)),
    "APP_IPAD_PRO_3GEN_129": ((2064, 2752), (2048, 2732)),
}
# Apple lets metadata change while a version is being prepared or after a rejection.
APP_STORE_EDITABLE_STATES = frozenset(
    {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED", "METADATA_REJECTED"}
)
APP_STORE_LIVE_STATES = frozenset({"READY_FOR_SALE", "READY_FOR_DISTRIBUTION"})

MAX_HTTP_RESPONSE_BYTES = 16 * 1024 * 1024  # 16 MiB
MAX_ASC_IMAGE_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_PLAY_PHONE_IMAGE_BYTES = 8 * 1024 * 1024  # 8 MiB
MAX_PLAY_FEATURE_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MiB

IDEMPOTENT_METHODS = frozenset({"GET", "PUT", "PATCH", "DELETE"})
NETWORK_EXCEPTIONS = (
    urllib.error.URLError,
    http.client.HTTPException,
    TimeoutError,
    socket.timeout,
    OSError,
)
ANDROID_PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")

APP_STORE_FIELD_LIMITS = {
    "name": 30,
    "subtitle": 30,
    "keywords": 100,
    "promotionalText": 170,
    "description": 4000,
    "whatsNew": 4000,
}

GOOGLE_PLAY_FIELD_LIMITS = {
    "title": 30,
    "shortDescription": 80,
    "fullDescription": 4000,
    "releaseNotes": 500,
}

GOOGLE_PLAY_FORBIDDEN_ASCII_TERMS = (
    "Apple",
    "iPhone",
    "iPad",
    "iPadOS",
    "iOS",
    "macOS",
    "Mac",
    "HomeKit",
    "offer code",
    "VoiceOver",
)

GOOGLE_PLAY_FORBIDDEN_CJK_TERMS = (
    "オファーコード",
)

# Text an author left for the owner to fill in before the listing ships.
UNRESOLVED_PLACEHOLDER_RE = re.compile(r"<PUBLIC_[A-Z0-9_]+>|PENDING_OWNER_[A-Z0-9_]+")
# A version such as 1.2.3, but not part of a longer dotted number such as 1.2.3.4.
SEMVER_IN_LABEL_RE = re.compile(r"(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])")
UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
KEY_ID_RE = re.compile(r"^[A-Za-z0-9]{10}$")
KEY_ID_FROM_NAME_RE = re.compile(r"_([A-Za-z0-9]{10})\.p8$")

APP_STORE_LOCALE_SPECS = (
    {
        "key": "ja",
        "locale": "ja",
        "section": "App Store: Japanese",
        "aliases": ("App Store: Japanese (ja)",),
        "folder": "Japanese",
        "labels": {
            "name": "名前",
            "subtitle": "サブタイトル",
            "keywords": "キーワード",
            "promotionalText": "プロモーション用テキスト",
            "description": "説明",
        },
        "whats_new_prefix": "このバージョンの新機能",
    },
    {
        "key": "en",
        "locale": "en-US",
        "section": "App Store: English (U.S.)",
        "aliases": ("App Store: English (en-US)", "App Store: English (United States)"),
        "folder": "English",
        "labels": {
            "name": "Name",
            "subtitle": "Subtitle",
            "keywords": "Keywords",
            "promotionalText": "Promotional text",
            "description": "Description",
        },
        "whats_new_prefix": "What's New",
    },
    {
        "key": "zhs",
        "locale": "zh-Hans",
        "section": "App Store: Chinese (Simplified)",
        "aliases": ("App Store: Chinese (Simplified, zh-Hans)",),
        "folder": "Chinese (Simplified)",
        "labels": {
            "name": "名称",
            "subtitle": "副标题",
            "keywords": "关键词",
            "promotionalText": "推广文本",
            "description": "描述",
        },
        "whats_new_prefix": "此版本的新内容",
    },
    {
        "key": "zht",
        "locale": "zh-Hant",
        "section": "App Store: Chinese (Traditional)",
        "aliases": ("App Store: Chinese (Traditional, zh-Hant)",),
        "folder": "Chinese (Traditional)",
        "labels": {
            "name": "名稱",
            "subtitle": "副標題",
            "keywords": "關鍵字",
            "promotionalText": "宣傳文字",
            "description": "描述",
        },
        "whats_new_prefix": "此版本的新功能",
    },
)

GOOGLE_PLAY_LOCALE_SPECS = (
    {
        "key": "ja",
        "locale": "ja-JP",
        "section": "Google Play: Japanese",
        "aliases": ("Google Play: Japanese (ja-JP)",),
        "folder": "Japanese",
        "labels": {
            "title": "アプリ名",
            "shortDescription": "簡単な説明",
            "fullDescription": "詳しい説明",
        },
        "release_notes_prefix": "リリースノート",
    },
    {
        "key": "en",
        "locale": "en-US",
        "section": "Google Play: English (United States)",
        "aliases": ("Google Play: English (en-US)", "Google Play: English (U.S.)"),
        "folder": "English",
        "labels": {
            "title": "App name",
            "shortDescription": "Short description",
            "fullDescription": "Full description",
        },
        "release_notes_prefix": "Release notes",
    },
    {
        "key": "zhs",
        "locale": "zh-CN",
        "section": "Google Play: Chinese (Simplified, zh-CN)",
        "aliases": ("Google Play: Chinese (Simplified)",),
        "folder": "Chinese (Simplified)",
        "labels": {
            "title": "应用名称",
            "shortDescription": "简短说明",
            "fullDescription": "完整说明",
        },
        "release_notes_prefix": "版本说明",
    },
    {
        "key": "zht",
        "locale": "zh-TW",
        "section": "Google Play: Chinese (Traditional, zh-TW)",
        "aliases": ("Google Play: Chinese (Traditional)",),
        "folder": "Chinese (Traditional)",
        "labels": {
            "title": "應用程式名稱",
            "shortDescription": "簡短說明",
            "fullDescription": "完整說明",
        },
        "release_notes_prefix": "版本資訊",
    },
)

LOCALE_KEYS = ("ja", "en", "zhs", "zht")
LISTING_RULES_SCHEMA_VERSION = 1

HttpTransport = Callable[
    [str, str, dict[str, str], bytes | None, float], tuple[int, bytes]
]


class StoreSyncError(RuntimeError):
    """Raised on validation, credential, or remote API failures."""


class StoreHttpError(StoreSyncError):
    def __init__(self, service: str, method: str, path: str, status: int, body: str):
        self.service = service
        self.method = method
        self.path = path
        self.status = status
        self.body = body
        excerpt = body if len(body) <= 800 else body[:800] + "..."
        super().__init__(
            f"{service} {method} {path} failed with HTTP {status}: {excerpt}"
        )


def _safe_url_for_log(url: str) -> str:
    """Scheme, host, port and path only: never a query, fragment or userinfo."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        try:
            port = parts.port
        except ValueError:
            port = None
        if port is not None:
            host = f"{host}:{port}"
        return f"{parts.scheme}://{host}{parts.path}"
    except ValueError:
        return "<invalid-url>"


def _parse_strict_https_url(
    url: Any, *, context: str, allow_query_or_fragment: bool = True
) -> tuple[str, int]:
    """Return the lower-case host and port of a canonical HTTPS URL.

    Refuses whitespace and control characters, userinfo, backslashes, bad ports
    and any netloc that does not read back exactly as host[:port], so the host
    the tool checks is the host the request reaches.
    """
    if not isinstance(url, str) or not url:
        raise StoreSyncError(f"Empty or non-string URL for {context}")
    if any(ord(c) <= 0x20 or 0x7F <= ord(c) <= 0x9F or c.isspace() for c in url):
        raise StoreSyncError(
            f"Refusing URL containing whitespace or control characters for {context}: "
            f"{_safe_url_for_log(url)}"
        )
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        raise StoreSyncError(f"Malformed URL for {context}: {_safe_url_for_log(url)}") from None
    if parts.scheme != "https" or not parts.hostname:
        raise StoreSyncError(
            f"Refusing non-HTTPS URL for {context}: {_safe_url_for_log(url)}"
        )
    if (parts.username is not None or parts.password is not None
            or "@" in parts.netloc or "\\" in parts.netloc):
        raise StoreSyncError(
            f"Refusing URL with userinfo or disallowed netloc characters for {context}: "
            f"{_safe_url_for_log(url)}"
        )
    if not allow_query_or_fragment and (parts.query or parts.fragment):
        raise StoreSyncError(
            f"Refusing URL with query or fragment for {context}: {_safe_url_for_log(url)}"
        )
    try:
        port = parts.port
    except ValueError:
        raise StoreSyncError(f"Invalid port in URL for {context}: {_safe_url_for_log(url)}") from None
    if port is not None and not 1 <= port <= 65535:
        raise StoreSyncError(f"Out-of-range port in URL for {context}: {_safe_url_for_log(url)}")
    host = parts.hostname.lower()
    shown_host = f"[{host}]" if ":" in host else host
    if parts.netloc.lower() != (shown_host if port is None else f"{shown_host}:{port}"):
        raise StoreSyncError(f"Malformed netloc in URL for {context}: {_safe_url_for_log(url)}")
    return host, 443 if port is None else port


def _require_https_url(
    url: str, *, context: str, allow_query_or_fragment: bool = True
) -> None:
    _parse_strict_https_url(
        url, context=context, allow_query_or_fragment=allow_query_or_fragment
    )


def _https_origin(
    url: str, *, context: str, allow_query_or_fragment: bool = True
) -> str:
    """https://host or https://host:port, with the default port left out."""
    host, port = _parse_strict_https_url(
        url, context=context, allow_query_or_fragment=allow_query_or_fragment
    )
    shown_host = f"[{host}]" if ":" in host else host
    return f"https://{shown_host}" if port == 443 else f"https://{shown_host}:{port}"


def _validate_android_package(package_name: Any, *, context: str) -> str:
    if not isinstance(package_name, str):
        raise StoreSyncError(f"Invalid Android package name for {context}")
    cleaned = package_name.strip()
    if not ANDROID_PACKAGE_RE.fullmatch(cleaned):
        raise StoreSyncError(f"Invalid Android package name for {context}: {cleaned!r}")
    return cleaned


def _optional_https_url(raw: Any, *, field: str, source: Path | str) -> str | None:
    """A configured URL, or None when it is absent, empty or a PENDING_* placeholder."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise StoreSyncError(f"Invalid non-string URL for {field} in {source}")
    value = raw.strip()
    if not value or value.startswith("PENDING_"):
        return None
    _parse_strict_https_url(value, context=f"{field} in {source}")
    return value


def _parse_json_object(raw: bytes, *, context: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise StoreSyncError(f"Malformed JSON for {context}: {e}") from None
    if not isinstance(parsed, dict):
        raise StoreSyncError(f"Expected a JSON object for {context}")
    return parsed


def _load_json_object_file(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise StoreSyncError(f"Failed to read {path}: {e}") from None
    return _parse_json_object(raw, context=str(path))


def _normalize_section_heading(raw: str) -> str:
    """`## App Store: Japanese (`ja`)` and `## App Store: Japanese (ja)` read the same."""
    return re.sub(r"\s+", " ", raw.replace("`", "").strip())


@dataclass(frozen=True)
class ForbiddenPattern:
    label: str
    regex: re.Pattern[str]


@dataclass(frozen=True)
class ListingRules:
    """An app's own listing rules, read from `store/listing_rules.json`."""

    locales: tuple[str, ...] = LOCALE_KEYS
    marketing_path_prefixes: dict[str, str] | None = None
    retired_terms: tuple[str, ...] = ()
    prohibited_phrases: tuple[str, ...] = ()
    play_forbidden_terms: tuple[str, ...] = ()
    forbidden_patterns: tuple[ForbiddenPattern, ...] = ()
    copyright_holder: str | None = None

    @classmethod
    def load(cls, repo_root: Path) -> ListingRules:
        path = repo_root / "store" / "listing_rules.json"
        if not path.is_file():
            return cls()
        return cls.from_json(_load_json_object_file(path), source=str(path))

    @classmethod
    def from_json(cls, data: Any, *, source: str = "listing rules") -> ListingRules:
        def fail(detail: str) -> StoreSyncError:
            return StoreSyncError(f"Invalid {source}: {detail}")

        def strings(key: str) -> tuple[str, ...]:
            value = data.get(key, [])
            if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
                raise fail(f"'{key}' must be a list of non-empty strings")
            return tuple(value)

        if not isinstance(data, dict):
            raise fail("expected a JSON object")
        if (type(data.get("schemaVersion")) is not int
                or data["schemaVersion"] != LISTING_RULES_SCHEMA_VERSION):
            raise fail(f"schemaVersion must be {LISTING_RULES_SCHEMA_VERSION}")
        known = {"schemaVersion", "locales", "marketingPathPrefixes", "retiredTerms",
                 "prohibitedPhrases", "playForbiddenTerms", "forbiddenPatterns",
                 "copyrightHolder", "compose"}
        unknown = sorted(set(data) - known)
        if unknown:
            raise fail(f"unknown keys {unknown}")

        locales = strings("locales") if "locales" in data else LOCALE_KEYS
        if not locales or len(set(locales)) != len(locales) or not set(locales) <= set(LOCALE_KEYS):
            raise fail(f"'locales' must be distinct values from {list(LOCALE_KEYS)}")

        prefixes = data.get("marketingPathPrefixes")
        if prefixes is not None:
            if (not isinstance(prefixes, dict)
                    or not set(locales) <= set(prefixes) <= set(LOCALE_KEYS)
                    or not all(isinstance(v, str) and (v == "" or re.fullmatch(r"(/[a-z0-9-]+)+", v))
                               for v in prefixes.values())):
                raise fail("'marketingPathPrefixes' maps every listed locale to '' or a path such as '/ja'")

        patterns: list[ForbiddenPattern] = []
        raw_patterns = data.get("forbiddenPatterns", [])
        if not isinstance(raw_patterns, list):
            raise fail("'forbiddenPatterns' must be a list")
        for entry in raw_patterns:
            if (not isinstance(entry, dict) or set(entry) - {"label", "regex", "ignoreCase"}
                    or not isinstance(entry.get("label"), str) or not entry["label"]
                    or not isinstance(entry.get("regex"), str)
                    or not isinstance(entry.get("ignoreCase", False), bool)):
                raise fail("each forbiddenPatterns entry needs 'label', 'regex' and optional 'ignoreCase'")
            try:
                compiled = re.compile(entry["regex"], re.IGNORECASE if entry.get("ignoreCase") else 0)
            except re.error as exc:
                raise fail(f"bad regex for {entry['label']!r}: {exc}") from None
            patterns.append(ForbiddenPattern(label=entry["label"], regex=compiled))

        holder = data.get("copyrightHolder")
        if holder is not None and (not isinstance(holder, str) or not holder.strip()):
            raise fail("'copyrightHolder' must be a non-empty string")

        return cls(
            locales=tuple(locales),
            marketing_path_prefixes=dict(prefixes) if prefixes is not None else None,
            retired_terms=strings("retiredTerms"),
            prohibited_phrases=strings("prohibitedPhrases"),
            play_forbidden_terms=strings("playForbiddenTerms"),
            forbidden_patterns=tuple(patterns),
            copyright_holder=holder.strip() if holder else None,
        )

    def path_prefix(self, locale_key: str) -> str | None:
        """The locale's marketing path prefix, or None to use common.json URLs as they are."""
        if self.marketing_path_prefixes is None:
            return None
        return self.marketing_path_prefixes[locale_key]



@dataclass(frozen=True)
class StoreMetadataConfig:
    ios_bundle_id: str | None
    android_package: str | None
    marketing_origin: str | None
    marketing_url: str | None = None
    privacy_url: str | None = None
    support_url: str | None = None
    privacy_url_override: str | None = None
    support_url_override: str | None = None
    distributing_entity: str | None = None

    @classmethod
    def load(
        cls,
        repo_root: Path,
        *,
        store: str = "all",
        ios_bundle_id: str | None = None,
        android_package: str | None = None,
        marketing_origin: str | None = None,
        privacy_url: str | None = None,
        support_url: str | None = None,
        require_marketing_origin: bool = True,
    ) -> StoreMetadataConfig:
        common_path = repo_root / "store" / "metadata" / "common.json"
        file_ios: str | None = None
        file_android: str | None = None
        file_marketing: str | None = None
        file_privacy: str | None = None
        file_support: str | None = None
        distributing_entity: str | None = None
        if common_path.is_file():
            data = _load_json_object_file(common_path)

            def optional_string(key: str) -> str | None:
                value = data.get(key)
                if value is None:
                    return None
                if not isinstance(value, str):
                    raise StoreSyncError(f"Invalid {key} in {common_path}: expected a string")
                return value.strip() or None

            file_ios = optional_string("iosBundleIdentifier")
            file_android = optional_string("androidApplicationId")
            distributing_entity = optional_string("distributingEntity")
            urls = data.get("urls")
            if urls is not None and not isinstance(urls, dict):
                raise StoreSyncError(f"Invalid urls in {common_path}: expected an object")
            urls = urls or {}
            file_marketing = _optional_https_url(
                urls.get("marketing"), field="urls.marketing", source=common_path
            )
            file_privacy = _optional_https_url(
                urls.get("privacy"), field="urls.privacy", source=common_path
            )
            file_support = _optional_https_url(
                urls.get("support"), field="urls.support", source=common_path
            )

        cli_marketing = _optional_https_url(
            marketing_origin, field="--marketing-origin", source="the command line"
        )
        resolved_ios = (ios_bundle_id.strip() if ios_bundle_id else None) or file_ios
        resolved_android_raw = (android_package.strip() if android_package else None) or file_android
        resolved_android = (
            _validate_android_package(
                resolved_android_raw,
                context="--android-package" if android_package else f"androidApplicationId in {common_path}",
            )
            if resolved_android_raw
            else None
        )
        resolved_marketing = cli_marketing or file_marketing
        resolved_origin = (
            _https_origin(resolved_marketing, context="marketing URL") if resolved_marketing else None
        )

        if store in ("all", "app-store"):
            if not resolved_ios:
                raise StoreSyncError(
                    "Missing iOS bundle ID; supply --ios-bundle-id or store/metadata/common.json"
                )
            if require_marketing_origin and not resolved_origin:
                raise StoreSyncError(
                    "Missing HTTPS marketing origin; supply --marketing-origin or store/metadata/common.json"
                )
        if store in ("all", "google-play") and not resolved_android:
            raise StoreSyncError(
                "Missing Android package name; supply --android-package or store/metadata/common.json"
            )
        return cls(
            ios_bundle_id=resolved_ios,
            android_package=resolved_android,
            marketing_origin=resolved_origin,
            marketing_url=resolved_marketing,
            privacy_url=file_privacy,
            support_url=file_support,
            privacy_url_override=_optional_https_url(
                privacy_url, field="--privacy-url", source="the command line"
            ),
            support_url_override=_optional_https_url(
                support_url, field="--support-url", source="the command line"
            ),
            distributing_entity=distributing_entity,
        )

    def app_store_urls(self, path_prefix: str | None) -> tuple[str | None, str | None, str | None]:
        """Marketing, privacy and support URLs for one App Store locale.

        With a path prefix (from marketingPathPrefixes) they are derived from the
        marketing origin; without one they are the configured URLs as they are.
        None means the URL is not set yet and is left out of every request.
        """
        if path_prefix is not None:
            if not self.marketing_origin:
                raise StoreSyncError("Missing marketing origin for App Store URLs")
            base = f"{self.marketing_origin}{path_prefix}"
            marketing, privacy, support = f"{base}/", f"{base}/privacy/", f"{base}/support/"
        else:
            marketing, privacy, support = self.marketing_url, self.privacy_url, self.support_url
        return (
            marketing,
            self.privacy_url_override or privacy,
            self.support_url_override or support,
        )


@dataclass(frozen=True)
class StoreImageAsset:
    index: int
    upload_name: str
    path: Path
    content_type: str
    byte_length: int
    width: int
    height: int
    md5_hex: str
    sha256_hex: str

    def read_verified_bytes(self) -> bytes:
        try:
            with self.path.open("rb") as stream:
                data = stream.read(self.byte_length + 1)
        except OSError as e:
            raise StoreSyncError(f"Failed to read verified image {self.path}: {e}") from None
        if len(data) != self.byte_length or hashlib.sha256(data).hexdigest() != self.sha256_hex:
            raise StoreSyncError(f"Image changed since validation: {self.path}")
        return data


@dataclass(frozen=True)
class AppStoreLocaleBundle:
    locale: str
    name: str
    subtitle: str
    keywords: str
    promotional_text: str
    description: str
    whats_new: str
    privacy_policy_url: str | None
    support_url: str | None
    marketing_url: str | None
    screenshots: dict[str, list[StoreImageAsset]]


@dataclass(frozen=True)
class GooglePlayLocaleBundle:
    locale: str
    title: str
    short_description: str
    full_description: str
    release_notes: str
    phone_screenshots: list[StoreImageAsset]
    feature_graphic: StoreImageAsset


@dataclass(frozen=True)
class StoreListingBundle:
    app_store_locales: list[AppStoreLocaleBundle]
    google_play_locales: list[GooglePlayLocaleBundle]
    checked_field_count: int
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppStoreCredentials:
    key_path: Path
    key_id: str
    issuer_id: str


@dataclass(frozen=True)
class GooglePlayCredentials:
    service_account_path: Path
    client_email: str
    private_key_pem: str
    token_uri: str


def default_repo_root() -> Path:
    return Path.cwd()


def read_default_version(repo_root: Path) -> str:
    pubspec = repo_root / "pubspec.yaml"
    if pubspec.is_file():
        for line in pubspec.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\s*version:\s*(\d+\.\d+\.\d+)(?:\+\d+)?\s*$", line)
            if m:
                return m.group(1)
    pkg_json = repo_root / "package.json"
    if pkg_json.is_file():
        data = _load_json_object_file(pkg_json)
        if isinstance(data.get("version"), str):
            m = re.match(r"^(\d+\.\d+\.\d+)", data["version"].strip())
            if m:
                return m.group(1)
    raise StoreSyncError(
        f"Could not detect version from {pubspec} or {pkg_json}; pass --version X.Y.Z"
    )


def _utf16_code_unit_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _check_png_chunks(data: bytes, path: Path) -> None:
    """Chunk checks Pillow skips: Pillow stops reading PNG metadata at the first
    IDAT, so it misses a tRNS chunk after it, and it accepts an IEND with data."""
    offset = 8
    while True:
        if offset + 12 > len(data):
            raise StoreSyncError(f"Truncated PNG chunk header at byte {offset} in {path}")
        length = int.from_bytes(data[offset:offset + 4], "big")
        chunk_type = data[offset + 4:offset + 8]
        if offset + 12 + length > len(data):
            raise StoreSyncError(f"Truncated PNG chunk {chunk_type!r} in {path}")
        if chunk_type == b"tRNS":
            raise StoreSyncError(f"PNG contains tRNS transparency chunk in {path}")
        if chunk_type == b"IEND":
            if length != 0:
                raise StoreSyncError(f"Invalid PNG IEND length {length} in {path}")
            return
        offset += 12 + length


def inspect_store_image(
    path: Path,
    *,
    index: int,
    upload_name: str,
    validate_dimensions: Callable[[int, int], bool],
    dimension_description: str,
    max_bytes: int = MAX_ASC_IMAGE_BYTES,
) -> StoreImageAsset:
    try:
        size = path.stat().st_size
    except OSError as e:
        raise StoreSyncError(f"Failed to stat image {path}: {e}") from None
    if size <= 0 or size > max_bytes:
        raise StoreSyncError(
            f"Image size {size} B out of bounds (1..{max_bytes} B): {path}"
        )
    try:
        with path.open("rb") as stream:
            data = stream.read(size + 1)
    except OSError as e:
        raise StoreSyncError(f"Failed to read image {path}: {e}") from None
    if len(data) != size:
        raise StoreSyncError(f"Image changed during validation: {path}")
    ext = path.suffix.lower()

    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as image:
            width, height = image.size
            if not validate_dimensions(width, height):
                raise StoreSyncError(f"Invalid dimensions {width}x{height} in {path} (expected {dimension_description})")
            is_png = image.format == "PNG"
            if ext not in ((".png",) if is_png else (".jpg", ".jpeg")):
                raise StoreSyncError(f"Extension mismatch for {image.format} in {path}")
            if image.mode != "RGB":
                raise StoreSyncError(f"Non-RGB {image.format} in {path}")
            if "transparency" in image.info:
                raise StoreSyncError(f"PNG contains tRNS transparency chunk in {path}")
            content_type = Image.MIME[image.format]
            image.verify()
        if is_png:
            _check_png_chunks(data, path)
        # verify() checks PNG chunks; decoding also catches incomplete pixel data.
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise StoreSyncError(f"Unreadable image {path}: {exc}") from None

    return StoreImageAsset(
        index=index,
        upload_name=upload_name,
        path=path,
        content_type=content_type,
        byte_length=len(data),
        width=width,
        height=height,
        md5_hex=hashlib.md5(data).hexdigest().lower(),
        sha256_hex=hashlib.sha256(data).hexdigest().lower(),
    )


def load_numbered_images(
    folder: Path,
    *,
    min_count: int,
    max_count: int,
    validate_dimensions: Callable[[int, int], bool],
    dimension_description: str,
    max_bytes: int = MAX_ASC_IMAGE_BYTES,
) -> list[StoreImageAsset]:
    if not folder.is_dir():
        raise StoreSyncError(f"Missing screenshot folder: {folder}")
    numbered: dict[int, Path] = {}
    name_re = re.compile(r"^([1-9][0-9]*)\.(png|jpe?g)$", re.IGNORECASE)
    for entry in folder.iterdir():
        if not entry.is_file() or entry.name.startswith("."):
            continue
        m = name_re.match(entry.name)
        if not m:
            raise StoreSyncError(
                f"Unexpected file '{entry.name}' in {folder} (expected 1.png..N.png)"
            )
        idx = int(m.group(1))
        if idx in numbered:
            raise StoreSyncError(f"Duplicate screenshot index {idx} in {folder}")
        numbered[idx] = entry

    count = len(numbered)
    if count < min_count or count > max_count:
        raise StoreSyncError(
            f"Screenshot count {count} out of bounds [{min_count}..{max_count}] in {folder}"
        )

    assets: list[StoreImageAsset] = []
    for idx in range(1, count + 1):
        img_path = numbered.get(idx)
        if img_path is None:
            raise StoreSyncError(
                f"Missing numbered screenshot {idx} in {folder} (must be contiguous 1..{count})"
            )
        ext = ".png" if img_path.suffix.lower() == ".png" else ".jpg"
        assets.append(
            inspect_store_image(
                img_path,
                index=idx,
                upload_name=f"{idx:02d}{ext}",
                validate_dimensions=validate_dimensions,
                dimension_description=dimension_description,
                max_bytes=max_bytes,
            )
        )
    return assets


def load_and_validate_bundle(
    *,
    bundle_dir: Path,
    config: StoreMetadataConfig,
    expected_version: str,
    store: str = "all",
    update_counts: bool = False,
    rules: ListingRules = ListingRules(),
    screenshot_ocr: str = "auto",
    screenshot_ocr_extractor: ScreenshotOcrExtractor | None = None,
    warn: Callable[[str], None] | None = None,
) -> StoreListingBundle:
    if screenshot_ocr not in SCREENSHOT_OCR_MODES:
        raise StoreSyncError(
            f"Invalid screenshot OCR mode {screenshot_ocr!r}; expected one of {SCREENSHOT_OCR_MODES}"
        )
    listing_path = bundle_dir / "listing_copy.md"
    if not listing_path.is_file():
        raise StoreSyncError(f"Missing listing copy file: {listing_path}")

    lines = listing_path.read_text(encoding="utf-8").splitlines()
    out_lines = list(lines)
    # **Label** (N/LIMIT) or an annotated header such as **Name** (18/30; note).
    header_re = re.compile(r"^(\*\*([^*]+)\*\*\s*\()(\d+)/(\d+)([^)]*\).*)$")

    sections: dict[str, list[tuple[str, int, str]]] = {}
    errors: list[str] = []
    warnings: list[str] = []
    current_section: str | None = None
    i = 0
    total_blocks = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("## "):
            current_section = _normalize_section_heading(line[3:])
            if current_section in sections:
                errors.append(f"DUPLICATE SECTION '## {current_section}'")
            else:
                sections[current_section] = []
            i += 1
            continue
        m = header_re.match(line)
        if m and current_section is not None:
            prefix, label, _old_n, limit_str, suffix = m.groups()
            label = label.strip()
            limit = int(limit_str)
            j = i + 1
            while j < len(lines) and lines[j].strip() == "":
                j += 1
            if j >= len(lines) or lines[j].strip() != "```":
                raise StoreSyncError(
                    f"Expected fenced code block after **{label}** at line {i + 1} in {listing_path}"
                )
            k = j + 1
            block_lines: list[str] = []
            while k < len(lines) and lines[k].strip() != "```":
                block_lines.append(lines[k])
                k += 1
            if k >= len(lines):
                raise StoreSyncError(
                    f"Unterminated code block for **{label}** in {listing_path}"
                )
            content = "\n".join(block_lines)
            total_blocks += 1
            if update_counts:
                count = _utf16_code_unit_len(content)
                out_lines[i] = f"{prefix}{count}/{limit}{suffix}"
            if any(existing == label for existing, _limit, _content in sections[current_section]):
                errors.append(f"DUPLICATE FIELD '**{label}**' in '## {current_section}'")
            sections[current_section].append((label, limit, content))
            i = k + 1
            continue
        i += 1

    def check_policy(
        section: str,
        label: str,
        value: str,
        max_len: int,
        *,
        is_google_play: bool,
        is_keywords: bool,
        forbid_app_store_price: bool = False,
    ) -> None:
        if not value.strip():
            errors.append(f"EMPTY FIELD [{section}] {label}")
            return
        count = _utf16_code_unit_len(value)
        if count > max_len:
            errors.append(
                f"LIMIT EXCEEDED [{section}] {label}: {count}/{max_len}"
            )
        placeholder = UNRESOLVED_PLACEHOLDER_RE.search(value)
        if placeholder:
            errors.append(
                f"UNRESOLVED PLACEHOLDER '{placeholder.group(0)}' in [{section}] {label}"
            )
        lower = value.lower()
        for term in rules.retired_terms:
            if term.lower() in lower:
                errors.append(f"RETIRED TERM '{term}' in [{section}] {label}")
        for phrase in rules.prohibited_phrases:
            if phrase.lower() in lower:
                errors.append(
                    f"PROHIBITED PRIVACY PHRASE '{phrase}' in [{section}] {label}"
                )
        if is_google_play:
            for term in GOOGLE_PLAY_FORBIDDEN_ASCII_TERMS:
                # Letters only bound a term, so "iPhoneで" and "iOS17" still match.
                if re.search(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])", value, re.IGNORECASE):
                    errors.append(f"PLAY-FORBIDDEN '{term}' in [{section}] {label}")
            for term in GOOGLE_PLAY_FORBIDDEN_CJK_TERMS:
                if term in value:
                    errors.append(f"PLAY-FORBIDDEN '{term}' in [{section}] {label}")
            for term in rules.play_forbidden_terms:
                if term.isascii():
                    if re.search(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])", value, re.IGNORECASE):
                        errors.append(f"PLAY-FORBIDDEN '{term}' in [{section}] {label}")
                elif term in value:
                    errors.append(f"PLAY-FORBIDDEN '{term}' in [{section}] {label}")
        if is_keywords:
            if re.search(r",\s", value):
                errors.append(f"SPACE AFTER COMMA in [{section}] {label}")
            if re.search(r"[;；、，\r\n]", value) or "" in value.split(","):
                errors.append(f"INVALID KEYWORD SEPARATOR in [{section}] {label}: use ASCII commas between keywords")
        if forbid_app_store_price:
            price_ref = find_app_store_price_reference(value)
            if price_ref:
                errors.append(
                    f"APP STORE GUIDELINE 2.3.7 PRICE/FREE REFERENCE '{price_ref}' in [{section}] {label}"
                )
        for pattern in rules.forbidden_patterns:
            if pattern.regex.search(value):
                errors.append(f"{pattern.label} in [{section}] {label}")

    def section_items(spec: dict[str, Any]) -> tuple[str, list[tuple[str, int, str]] | None]:
        """The spec's section under its canonical heading or one of its aliases."""
        matched = [
            name
            for name in dict.fromkeys(
                _normalize_section_heading(n) for n in (spec["section"], *spec["aliases"])
            )
            if name in sections
        ]
        if not matched:
            errors.append(f"MISSING SECTION '## {spec['section']}'")
            return spec["section"], None
        if len(matched) > 1:
            errors.append(
                f"DUPLICATE SECTION for {spec['section']} via aliases: {', '.join(matched)}"
            )
        return matched[0], sections[matched[0]]

    def find_exact(
        section: str, items: list[tuple[str, int, str]], exact_label: str
    ) -> tuple[str, str] | None:
        for lbl, _lim, content in items:
            if lbl == exact_label:
                return lbl, content
        errors.append(f"MISSING FIELD '**{exact_label}**' in '## {section}'")
        return None

    def find_prefix(
        section: str, items: list[tuple[str, int, str]], label_prefix: str
    ) -> tuple[str, str] | None:
        matches = [(lbl, content) for lbl, _lim, content in items if lbl.startswith(label_prefix)]
        if not matches:
            errors.append(
                f"MISSING FIELD starting with '**{label_prefix}' in '## {section}'"
            )
            return None
        if len(matches) > 1:
            names = ", ".join(f"'**{lbl}**'" for lbl, _ in matches)
            errors.append(
                f"DUPLICATE FIELD starting with '**{label_prefix}' in '## {section}': {names}"
            )
        lbl, content = matches[0]
        vm = SEMVER_IN_LABEL_RE.search(lbl)
        if vm and vm.group(1) != expected_version:
            errors.append(
                f"VERSION MISMATCH in [{section}] '**{lbl}**': "
                f"found {vm.group(1)}, expected {expected_version}"
            )
        return lbl, content

    upload_dir = bundle_dir / "upload"
    app_store_locales: list[AppStoreLocaleBundle] = []
    google_play_locales: list[GooglePlayLocaleBundle] = []
    app_store_ocr_targets: list[tuple[str, str, Path]] = []

    if store in ("all", "app-store"):
        for spec in APP_STORE_LOCALE_SPECS:
            if spec["key"] not in rules.locales:
                continue
            sec, items = section_items(spec)
            fields: dict[str, str] = {}
            if items is not None:
                for key, lbl in spec["labels"].items():
                    found = find_exact(sec, items, lbl)
                    if found is not None:
                        actual_lbl, val = found
                        check_policy(
                            sec,
                            actual_lbl,
                            val,
                            APP_STORE_FIELD_LIMITS[key],
                            is_google_play=False,
                            is_keywords=(key == "keywords"),
                            forbid_app_store_price=(key in APP_STORE_PRICE_FORBIDDEN_FIELDS),
                        )
                        fields[key] = val
                wn = find_prefix(sec, items, spec["whats_new_prefix"])
                if wn is not None:
                    actual_lbl, val = wn
                    check_policy(
                        sec,
                        actual_lbl,
                        val,
                        APP_STORE_FIELD_LIMITS["whatsNew"],
                        is_google_play=False,
                        is_keywords=False,
                    )
                    fields["whatsNew"] = val

            shots_by_type: dict[str, list[StoreImageAsset]] = {}
            slot_folders = {
                "APP_IPHONE_61": upload_dir
                / "App Store"
                / f"iPhone 6.3 inch - {spec['folder']}",
                "APP_IPAD_PRO_3GEN_129": upload_dir
                / "App Store"
                / f"iPad 13 inch - {spec['folder']}",
            }
            for dt_name, folder in slot_folders.items():
                allowed = APP_STORE_ALLOWED_DIMENSIONS[dt_name]
                desc = " or ".join(f"{w}x{h}" for w, h in allowed)
                try:
                    loaded_shots = load_numbered_images(
                        folder,
                        min_count=1,
                        max_count=10,
                        validate_dimensions=lambda w, h, a=allowed: (w, h) in a,
                        dimension_description=desc,
                        max_bytes=MAX_ASC_IMAGE_BYTES,
                    )
                    shots_by_type[dt_name] = loaded_shots
                    for asset in loaded_shots:
                        app_store_ocr_targets.append(
                            (
                                spec["key"],
                                f"App Store/{folder.name}/{asset.path.name}",
                                asset.path,
                            )
                        )
                except StoreSyncError as e:
                    errors.append(str(e))

            if len(fields) == 6 and len(shots_by_type) == len(
                APP_STORE_MANAGED_DISPLAY_TYPES
            ):
                mkt, priv, sup = config.app_store_urls(rules.path_prefix(spec["key"]))
                app_store_locales.append(
                    AppStoreLocaleBundle(
                        locale=spec["locale"],
                        name=fields["name"],
                        subtitle=fields["subtitle"],
                        keywords=fields["keywords"],
                        promotional_text=fields["promotionalText"],
                        description=fields["description"],
                        whats_new=fields["whatsNew"],
                        privacy_policy_url=priv,
                        support_url=sup,
                        marketing_url=mkt,
                        screenshots=shots_by_type,
                    )
                )

    if store in ("all", "app-store"):
        captions_path = bundle_dir / "captions.json"
        if captions_path.exists() or captions_path.is_symlink():
            try:
                captions_doc = _load_json_object_file(captions_path)
            except StoreSyncError as e:
                errors.append(str(e))
            else:
                raw_captions = captions_doc.get("captions")
                if not isinstance(raw_captions, dict):
                    errors.append(
                        f"INVALID CAPTIONS in {captions_path.name}: expected 'captions' object"
                    )
                else:
                    unknown_locs = sorted(set(raw_captions) - set(LOCALE_KEYS))
                    if unknown_locs:
                        errors.append(
                            f"INVALID CAPTIONS in {captions_path.name}: "
                            f"unknown locale key(s) {unknown_locs} (expected {list(LOCALE_KEYS)})"
                        )
                    matched_locales = [loc for loc in rules.locales if loc in raw_captions]
                    if not matched_locales:
                        errors.append(
                            f"INVALID CAPTIONS in {captions_path.name}: "
                            f"no captions found for configured locales {list(rules.locales)}"
                        )
                    for loc in matched_locales:
                        loc_map = raw_captions[loc]
                        if not isinstance(loc_map, dict) or not loc_map:
                            errors.append(
                                f"INVALID CAPTIONS in {captions_path.name}: "
                                f"captions[{loc}] must be a non-empty object"
                            )
                            continue
                        for slot, slot_lines in loc_map.items():
                            if (
                                not isinstance(slot_lines, list)
                                or not slot_lines
                                or not all(isinstance(line, str) and line.strip() for line in slot_lines)
                            ):
                                errors.append(
                                    f"INVALID CAPTIONS in {captions_path.name}: "
                                    f"captions[{loc}][{slot}] must be a non-empty list of non-empty strings"
                                )
                                continue
                            price_ref = find_app_store_price_reference(join_caption_lines(slot_lines))
                            if price_ref:
                                errors.append(
                                    f"APP STORE GUIDELINE 2.3.7 PRICE/FREE REFERENCE '{price_ref}' "
                                    f"in [{captions_path.name}] captions[{loc}][{slot}]"
                                )

        if app_store_ocr_targets and screenshot_ocr != "off":
            try:
                ocr_result = scan_app_store_screenshots(
                    app_store_ocr_targets,
                    mode=screenshot_ocr,
                    extractor=screenshot_ocr_extractor,
                )
            except (ScreenshotOcrUnavailableError, ScreenshotOcrError) as e:
                errors.append(str(e))
            else:
                warnings.extend(ocr_result.warnings)
                for violation in ocr_result.violations:
                    if screenshot_ocr == "warn":
                        warnings.append(
                            f"WARNING: APP STORE GUIDELINE 2.3.7 PRICE/FREE REFERENCE "
                            f"'{violation.match}' in screenshot [{violation.label}] "
                            f"(OCR: {violation.line!r})"
                        )
                    else:
                        errors.append(
                            f"APP STORE GUIDELINE 2.3.7 PRICE/FREE REFERENCE "
                            f"'{violation.match}' in screenshot [{violation.label}] "
                            f"(OCR: {violation.line!r}; pass --screenshot-ocr warn if this "
                            "is intentional sample document content)"
                        )

    if store in ("all", "google-play"):
        for spec in GOOGLE_PLAY_LOCALE_SPECS:
            if spec["key"] not in rules.locales:
                continue
            sec, items = section_items(spec)
            fields = {}
            if items is not None:
                for key, lbl in spec["labels"].items():
                    found = find_exact(sec, items, lbl)
                    if found is not None:
                        actual_lbl, val = found
                        check_policy(
                            sec,
                            actual_lbl,
                            val,
                            GOOGLE_PLAY_FIELD_LIMITS[key],
                            is_google_play=True,
                            is_keywords=False,
                        )
                        fields[key] = val
                rn = find_prefix(sec, items, spec["release_notes_prefix"])
                if rn is not None:
                    actual_lbl, val = rn
                    check_policy(
                        sec,
                        actual_lbl,
                        val,
                        GOOGLE_PLAY_FIELD_LIMITS["releaseNotes"],
                        is_google_play=True,
                        is_keywords=False,
                    )
                    fields["releaseNotes"] = val

            phone_shots: list[StoreImageAsset] | None = None
            try:
                phone_shots = load_numbered_images(
                    upload_dir / "Google Play" / f"Phone - {spec['folder']}",
                    min_count=2,
                    max_count=8,
                    validate_dimensions=lambda w, h: (w, h) == (1080, 1920),
                    dimension_description="1080x1920",
                    max_bytes=MAX_PLAY_PHONE_IMAGE_BYTES,
                )
            except StoreSyncError as e:
                errors.append(str(e))

            fg_asset: StoreImageAsset | None = None
            fg_path = (
                upload_dir
                / "Google Play"
                / "Feature graphic"
                / f"{spec['folder']}.png"
            )
            if not fg_path.is_file():
                errors.append(f"Missing Google Play feature graphic: {fg_path}")
            else:
                try:
                    fg_asset = inspect_store_image(
                        fg_path,
                        index=1,
                        upload_name="feature_graphic.png",
                        validate_dimensions=lambda w, h: (w, h) == (1024, 500),
                        dimension_description="1024x500",
                        max_bytes=MAX_PLAY_FEATURE_IMAGE_BYTES,
                    )
                except StoreSyncError as e:
                    errors.append(str(e))

            if len(fields) == 4 and phone_shots is not None and fg_asset is not None:
                google_play_locales.append(
                    GooglePlayLocaleBundle(
                        locale=spec["locale"],
                        title=fields["title"],
                        short_description=fields["shortDescription"],
                        full_description=fields["fullDescription"],
                        release_notes=fields["releaseNotes"],
                        phone_screenshots=phone_shots,
                        feature_graphic=fg_asset,
                    )
                )

    if update_counts:
        listing_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    if warn is not None:
        for warning in warnings:
            warn(warning)

    if errors:
        detail = "\n".join(f" - {e}" for e in errors)
        raise StoreSyncError(
            f"Store listing validation failed ({len(errors)} issue(s)):\n{detail}"
        )

    return StoreListingBundle(
        app_store_locales=app_store_locales,
        google_play_locales=google_play_locales,
        checked_field_count=total_blocks,
        warnings=tuple(warnings),
    )


# ---------------------------------------------------------------------------
# Credential discovery (never prints secret bytes)
# ---------------------------------------------------------------------------


def discover_app_store_credentials(
    *,
    secrets_dir: Path | None = None,
    explicit_key: str | None = None,
    explicit_key_id: str | None = None,
    explicit_issuer_id: str | None = None,
) -> AppStoreCredentials:
    if explicit_key:
        key_path = Path(explicit_key)
        if not key_path.is_file():
            raise StoreSyncError(f"App Store Connect key file not found: {key_path}")
    else:
        if secrets_dir is None:
            raise StoreSyncError(
                "Pass --secrets-dir, set STORE_SECRETS_DIR, or pass --asc-key"
            )
        if not secrets_dir.is_dir():
            raise StoreSyncError(
                f"Secrets directory not found: {secrets_dir} (pass --secrets-dir or --asc-key)"
            )
        p8_files = sorted(
            p for p in secrets_dir.iterdir() if p.is_file() and p.suffix.lower() == ".p8"
        )
        agents_keys = [p for p in p8_files if p.name.startswith("Agents_")]
        auth_keys = [p for p in p8_files if p.name.startswith("AuthKey_")]
        if len(agents_keys) == 1:
            key_path = agents_keys[0]
        elif len(agents_keys) > 1:
            names = ", ".join(p.name for p in agents_keys)
            raise StoreSyncError(
                f"Multiple Agents_*.p8 files in {secrets_dir}: {names}; pass --asc-key"
            )
        elif len(auth_keys) == 1:
            key_path = auth_keys[0]
        elif len(auth_keys) > 1:
            names = ", ".join(p.name for p in auth_keys)
            raise StoreSyncError(
                f"Multiple AuthKey_*.p8 files in {secrets_dir}: {names}; pass --asc-key"
            )
        else:
            raise StoreSyncError(
                f"No Agents_<KEY_ID>.p8 or AuthKey_<KEY_ID>.p8 found in {secrets_dir}; pass --asc-key"
            )

    key_id = explicit_key_id.strip() if explicit_key_id else None
    if not key_id:
        m = KEY_ID_FROM_NAME_RE.search(key_path.name)
        if m:
            key_id = m.group(1)
        elif secrets_dir is not None:
            key_id_file = secrets_dir / "asc_key_id.txt"
            if key_id_file.is_file():
                key_id = key_id_file.read_text(encoding="utf-8").strip()
    if not key_id or not KEY_ID_RE.match(key_id):
        raise StoreSyncError(
            f"Could not determine 10-character Key ID from {key_path.name} or asc_key_id.txt; pass --asc-key-id"
        )

    issuer_id: str | None = None
    if explicit_issuer_id and explicit_issuer_id.strip():
        candidate = explicit_issuer_id.strip()
        if UUID_RE.match(candidate):
            issuer_id = candidate
        else:
            issuer_file = Path(candidate)
            if not issuer_file.is_file():
                raise StoreSyncError(
                    f"Invalid --asc-issuer-id (neither UUID nor existing file): {candidate}"
                )
            issuer_id = issuer_file.read_text(encoding="utf-8").strip()
    elif secrets_dir is not None:
        for fname in ("asc_issuer_id.txt", "issuer_id.txt"):
            cand_file = secrets_dir / fname
            if cand_file.is_file():
                issuer_id = cand_file.read_text(encoding="utf-8").strip()
                break
    else:
        raise StoreSyncError(
            "Pass --secrets-dir, set STORE_SECRETS_DIR, or pass --asc-issuer-id"
        )
    if not issuer_id or not UUID_RE.match(issuer_id):
        source_hint = (
            f"{secrets_dir}/asc_issuer_id.txt" if secrets_dir is not None else "--asc-issuer-id"
        )
        raise StoreSyncError(
            f"Could not read valid UUID Issuer ID from {source_hint}; pass --asc-issuer-id"
        )

    return AppStoreCredentials(key_path=key_path, key_id=key_id, issuer_id=issuer_id)


def discover_google_play_credentials(
    *,
    secrets_dir: Path | None = None,
    explicit_path: str | None = None,
) -> GooglePlayCredentials:
    if explicit_path:
        sa_path = Path(explicit_path)
        if not sa_path.is_file():
            raise StoreSyncError(f"Google Play service account not found: {sa_path}")
    else:
        if secrets_dir is None:
            raise StoreSyncError(
                "Pass --secrets-dir, set STORE_SECRETS_DIR, or pass --play-service-account"
            )
        if not secrets_dir.is_dir():
            raise StoreSyncError(
                f"Secrets directory not found: {secrets_dir} (pass --secrets-dir or --play-service-account)"
            )
        matches: list[Path] = []
        for entry in sorted(secrets_dir.iterdir()):
            if not entry.is_file() or entry.suffix.lower() != ".json":
                continue
            try:
                doc = json.loads(entry.read_text(encoding="utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(doc, dict) and doc.get("type") == "service_account":
                matches.append(entry)
        if not matches:
            raise StoreSyncError(
                f"No Google Cloud service account JSON found in {secrets_dir}; pass --play-service-account"
            )
        if len(matches) > 1:
            names = ", ".join(p.name for p in matches)
            raise StoreSyncError(
                f"Multiple service account JSON files in {secrets_dir}: {names}; pass --play-service-account"
            )
        sa_path = matches[0]

    doc = _load_json_object_file(sa_path)
    if doc.get("type") != "service_account":
        raise StoreSyncError(f"File is not a service_account JSON: {sa_path}")
    client_email = doc.get("client_email")
    private_key = doc.get("private_key")
    token_uri = doc.get("token_uri") or "https://oauth2.googleapis.com/token"
    if not isinstance(client_email, str) or not client_email:
        raise StoreSyncError(f"Missing client_email in {sa_path}")
    if not isinstance(private_key, str) or not private_key:
        raise StoreSyncError(f"Missing private_key in {sa_path}")
    if not isinstance(token_uri, str):
        raise StoreSyncError(f"Invalid token_uri in {sa_path}")
    _require_https_url(token_uri, context=f"token_uri in {sa_path}")

    return GooglePlayCredentials(
        service_account_path=sa_path,
        client_email=client_email,
        private_key_pem=private_key,
        token_uri=token_uri,
    )


# ---------------------------------------------------------------------------
# JWT signing via system openssl (ES256 & RS256)
# ---------------------------------------------------------------------------


def _openssl_bin() -> str:
    return shutil.which("openssl") or "/usr/bin/openssl"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def der_to_raw_ecdsa(der: bytes) -> bytes:
    if len(der) < 8 or der[0] != 0x30:
        raise StoreSyncError("Invalid ASN.1 DER ECDSA signature")
    if der[1] < 0x80:
        seq_len = der[1]
        idx = 2
    else:
        num_len = der[1] & 0x7F
        if num_len == 0 or num_len > 2 or 2 + num_len > len(der):
            raise StoreSyncError("Invalid ASN.1 DER length in ECDSA signature")
        seq_len = int.from_bytes(der[2 : 2 + num_len], "big")
        idx = 2 + num_len
    if idx + seq_len != len(der):
        raise StoreSyncError("ASN.1 DER ECDSA SEQUENCE length mismatch")

    parts: list[bytes] = []
    for _ in range(2):
        if idx + 2 > len(der) or der[idx] != 0x02:
            raise StoreSyncError("Expected ASN.1 INTEGER in ECDSA signature")
        length = der[idx + 1]
        if length == 0 or (length & 0x80):
            raise StoreSyncError("Invalid ASN.1 INTEGER length in ECDSA signature")
        end = idx + 2 + length
        if end > len(der):
            raise StoreSyncError("Truncated ASN.1 INTEGER in ECDSA signature")
        int_bytes = der[idx + 2 : end]
        if int_bytes[0] & 0x80:
            raise StoreSyncError("Negative ASN.1 INTEGER in ECDSA signature")
        val = int.from_bytes(int_bytes, "big")
        if val == 0:
            raise StoreSyncError("Zero component in ECDSA signature")
        try:
            parts.append(val.to_bytes(32, "big"))
        except OverflowError:
            raise StoreSyncError(
                "ECDSA signature component exceeds 32 bytes (non-P-256 key)"
            ) from None
        idx = end
    if idx != len(der):
        raise StoreSyncError("Trailing bytes in ASN.1 DER ECDSA signature")
    return b"".join(parts)


def sign_es256_jwt(
    header: dict[str, Any], payload: dict[str, Any], key_path: Path
) -> str:
    hdr = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    pay = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{hdr}.{pay}".encode("ascii")
    res = subprocess.run(
        [_openssl_bin(), "dgst", "-sha256", "-sign", str(key_path)],
        input=signing_input,
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        raise StoreSyncError(
            f"openssl ES256 signing failed (exit {res.returncode}) for {key_path.name}"
        )
    return f"{hdr}.{pay}.{_b64url(der_to_raw_ecdsa(res.stdout))}"


def sign_rs256_jwt(
    header: dict[str, Any], payload: dict[str, Any], private_key_pem: str
) -> str:
    hdr = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    pay = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{hdr}.{pay}".encode("ascii")
    with tempfile.TemporaryDirectory() as tmp_dir:
        key_file = Path(tmp_dir) / "sa.pem"
        fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(private_key_pem.encode("utf-8"))
        res = subprocess.run(
            [_openssl_bin(), "dgst", "-sha256", "-sign", str(key_file)],
            input=signing_input,
            capture_output=True,
            check=False,
        )
    if res.returncode != 0:
        raise StoreSyncError(f"openssl RS256 signing failed (exit {res.returncode})")
    return f"{hdr}.{pay}.{_b64url(res.stdout)}"


# ---------------------------------------------------------------------------
# Default urllib transport (HTTPS-only, no redirects, bounded response reads)
# ---------------------------------------------------------------------------


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def _read_bounded(stream: Any, *, max_bytes: int, context: str) -> bytes:
    data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise StoreSyncError(
            f"HTTP response exceeded {max_bytes} byte limit for {context}"
        )
    return data


def default_http_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, bytes]:
    _require_https_url(url, context=f"{method} request")
    safe = _safe_url_for_log(url)
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirectHandler)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, _read_bounded(
                resp, max_bytes=MAX_HTTP_RESPONSE_BYTES, context=safe
            )
    except urllib.error.HTTPError as e:
        try:
            raw = _read_bounded(e, max_bytes=MAX_HTTP_RESPONSE_BYTES, context=safe)
        finally:
            e.close()
        return e.code, raw


def _is_transient_status(status: int) -> bool:
    return status in (429, 500, 502, 503, 504)


def _should_retry_status(method: str, status: int) -> bool:
    if status == 429:
        return True
    return method in IDEMPOTENT_METHODS and status in (500, 502, 503, 504)


# ---------------------------------------------------------------------------
# App Store Connect API v1 sync
# ---------------------------------------------------------------------------


class AppStoreConnectSync:
    def __init__(
        self,
        *,
        credentials: AppStoreCredentials,
        ios_bundle_id: str,
        transport: HttpTransport = default_http_transport,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] = print,
        base_url: str = "https://api.appstoreconnect.apple.com",
        copyright_holder: str | None = None,
    ) -> None:
        self.credentials = credentials
        self.ios_bundle_id = ios_bundle_id
        self.copyright_holder = copyright_holder
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._log = log
        self._base_url = base_url.rstrip("/")
        self._origin = _https_origin(
            self._base_url, context="ASC base URL", allow_query_or_fragment=False
        )
        self._cached_jwt: str | None = None
        self._cached_jwt_iat: float = 0.0

    def _bearer_token(self) -> str:
        now = self._clock()
        if self._cached_jwt is not None and now - self._cached_jwt_iat < 600:
            return self._cached_jwt
        iat = int(now) - 10
        exp = iat + 900
        self._cached_jwt = sign_es256_jwt(
            header={"alg": "ES256", "kid": self.credentials.key_id, "typ": "JWT"},
            payload={
                "iss": self.credentials.issuer_id,
                "iat": iat,
                "exp": exp,
                "aud": "appstoreconnect-v1",
            },
            key_path=self.credentials.key_path,
        )
        self._cached_jwt_iat = now
        return self._cached_jwt

    def _request(
        self,
        method: str,
        path_or_url: str,
        *,
        payload: dict[str, Any] | None = None,
        allow_statuses: tuple[int, ...] = (),
    ) -> tuple[int, dict[str, Any] | None]:
        if path_or_url.startswith("/") and not path_or_url.startswith("//"):
            url = f"{self._base_url}{path_or_url}"
        else:
            url = path_or_url
        self._require_same_origin(url, context=f"ASC {method} request")
        log_path = _safe_url_for_log(url)
        body = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else None
        )
        max_attempts = 4
        last_err: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            headers = {
                "Authorization": f"Bearer {self._bearer_token()}",
                "Accept": "application/json",
            }
            if body is not None:
                headers["Content-Type"] = "application/json"
            try:
                status, raw = self._transport(method, url, headers, body, 30.0)
            except NETWORK_EXCEPTIONS as e:
                if method in IDEMPOTENT_METHODS and attempt < max_attempts:
                    delay = float(2**attempt)
                    self._log(
                        f"  [retry {attempt}/3] ASC {method} {log_path} -> network error, waiting {delay:.0f}s"
                    )
                    self._sleep(delay)
                    last_err = e
                    continue
                raise StoreSyncError(
                    f"ASC network error on {method} {log_path}: {e}"
                ) from None

            if 200 <= status < 300:
                if not raw:
                    return status, None
                return status, _parse_json_object(raw, context=f"ASC {method} {log_path}")
            if status in allow_statuses:
                return status, None
            err_text = raw.decode("utf-8", errors="replace")
            if _should_retry_status(method, status) and attempt < max_attempts:
                delay = float(2**attempt)
                self._log(
                    f"  [retry {attempt}/3] ASC {method} {log_path} -> HTTP {status}, waiting {delay:.0f}s"
                )
                self._sleep(delay)
                last_err = StoreHttpError("ASC", method, log_path, status, err_text)
                continue
            raise StoreHttpError("ASC", method, log_path, status, err_text)
        raise StoreSyncError(f"ASC request failed after retries: {last_err}")

    def _require_same_origin(self, url: str, *, context: str) -> None:
        """Refuse to send the bearer token anywhere but the API's own origin."""
        try:
            origin = _https_origin(url, context=context)
        except StoreSyncError as e:
            raise StoreSyncError(
                f"Refusing authenticated request outside the ASC API origin: {e}"
            ) from None
        if origin != self._origin:
            raise StoreSyncError(
                f"Refusing authenticated request outside the ASC API origin for {context}: "
                f"{_safe_url_for_log(url)}"
            )

    def _get(self, path: str) -> dict[str, Any]:
        _, data = self._request("GET", path)
        if data is None:
            raise StoreSyncError(f"Empty JSON body for GET {path}")
        return data

    def _get_all_data(self, path: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        next_target: str | None = path
        visited = 0
        while next_target is not None:
            visited += 1
            if visited > 50:
                raise StoreSyncError(f"Pagination limit exceeded for {path}")
            page = self._get(next_target)
            items.extend(page.get("data") or [])
            nxt = (page.get("links") or {}).get("next")
            if isinstance(nxt, str) and nxt:
                self._require_same_origin(nxt, context=f"ASC pagination next link for {path}")
                next_target = nxt
            else:
                next_target = None
        return items

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        _, data = self._request("POST", path, payload=payload)
        if data is None:
            raise StoreSyncError(f"Empty JSON body for POST {path}")
        return data

    def _patch(self, path: str, payload: dict[str, Any]) -> None:
        self._request("PATCH", path, payload=payload)

    def _patch_version_attributes(self, version_id: str, attributes: dict[str, Any]) -> None:
        self._patch(
            f"/v1/appStoreVersions/{version_id}",
            {"data": {"type": "appStoreVersions", "id": version_id, "attributes": attributes}},
        )

    def _delete(self, path: str, *, allow_404: bool = False) -> None:
        self._request("DELETE", path, allow_statuses=(404,) if allow_404 else ())

    def _upload_storage_chunk(
        self, method: str, url: str, headers: dict[str, str], chunk: bytes
    ) -> None:
        _require_https_url(url, context="ASC uploadOperations target")
        safe_url = _safe_url_for_log(url)
        for attempt in range(1, 4):
            try:
                # Never forward App Store Connect Authorization headers to
                # pre-signed storage URLs; pass only Apple's requestHeaders.
                status, raw = self._transport(method, url, dict(headers), chunk, 60.0)
            except NETWORK_EXCEPTIONS as e:
                if attempt < 3:
                    self._sleep(float(2**attempt))
                    continue
                raise StoreSyncError(
                    f"ASC-Storage network error on {safe_url}: {e}"
                ) from None
            if status in (200, 201, 204):
                return
            if _is_transient_status(status) and attempt < 3:
                self._sleep(float(2**attempt))
                continue
            raise StoreHttpError(
                "ASC-Storage",
                method,
                safe_url,
                status,
                raw.decode("utf-8", errors="replace"),
            )

    @staticmethod
    def _version_state(version_obj: dict[str, Any]) -> str | None:
        attrs = version_obj.get("attributes") or {}
        state = attrs.get("appStoreState") or attrs.get("appVersionState")
        return str(state) if state else None

    def _resolve_app_id(self) -> str:
        q = urllib.parse.urlencode({"filter[bundleId]": self.ios_bundle_id, "limit": 5})
        data = self._get(f"/v1/apps?{q}").get("data") or []
        for app in data:
            if (app.get("attributes") or {}).get("bundleId") == self.ios_bundle_id:
                return str(app["id"])
        raise StoreSyncError(
            f"No App Store Connect app found for bundleId {self.ios_bundle_id}"
        )

    def _list_ios_versions(self, app_id: str) -> list[dict[str, Any]]:
        q = urllib.parse.urlencode({"filter[platform]": "IOS", "limit": 50})
        data = self._get_all_data(f"/v1/apps/{app_id}/appStoreVersions?{q}")
        return [v for v in data if (v.get("attributes") or {}).get("platform") == "IOS"]

    def _find_version(
        self, ios_versions: list[dict[str, Any]], version: str
    ) -> dict[str, Any] | None:
        for v in ios_versions:
            if (v.get("attributes") or {}).get("versionString") == version:
                return v
        return None

    def _has_live_ios_version(self, ios_versions: list[dict[str, Any]]) -> bool:
        return any(
            self._version_state(v) in APP_STORE_LIVE_STATES for v in ios_versions
        )

    def _inherit_release_type(self, ios_versions: list[dict[str, Any]]) -> str:
        for v in ios_versions:
            if self._version_state(v) in APP_STORE_LIVE_STATES:
                attrs = v.get("attributes") or {}
                return str(attrs.get("releaseType") or "MANUAL")
        return "MANUAL"

    def _inherit_defaults(self, ios_versions: list[dict[str, Any]]) -> tuple[str, str]:
        year = dt.datetime.fromtimestamp(self._clock(), tz=dt.timezone.utc).year
        for v in ios_versions:
            if self._version_state(v) in APP_STORE_LIVE_STATES:
                attrs = v.get("attributes") or {}
                copyright_str = attrs.get("copyright") or self._default_copyright(year)
                release_type = attrs.get("releaseType") or "MANUAL"
                return str(copyright_str), str(release_type)
        return self._default_copyright(year), "MANUAL"

    def _missing_version_defaults(
        self, ios_versions: list[dict[str, Any]], target: dict[str, Any]
    ) -> dict[str, str]:
        attrs = target.get("attributes") or {}
        if not attrs.get("copyright"):
            copyright_str, release_type = self._inherit_defaults(ios_versions)
            return {"copyright": copyright_str, "releaseType": release_type}
        if not attrs.get("releaseType"):
            return {"releaseType": self._inherit_release_type(ios_versions)}
        return {}

    def _default_copyright(self, year: int) -> str:
        if not self.copyright_holder:
            raise StoreSyncError(
                "No live version to copy the copyright from; set copyrightHolder in "
                "store/listing_rules.json or distributingEntity in store/metadata/common.json"
            )
        return f"{year} {self.copyright_holder}"

    def _select_target_ios_version(
        self,
        ios_versions: list[dict[str, Any]],
        version: str,
        *,
        has_live_version: bool,
        retarget_editable_version: bool = False,
    ) -> tuple[dict[str, Any] | None, str]:
        """Pick the IOS version to write: ("reuse" | "retarget" | "create").

        A version with the same versionString is reused. Before the first
        release Apple keeps one editable placeholder version (often 1.0); it is
        renamed in place ("retarget") because a second one cannot be created.
        After a release, an editable version with another versionString is
        renamed only with retarget_editable_version.
        """
        exact = self._find_version(ios_versions, version)
        if exact is not None:
            state = self._version_state(exact)
            if state not in APP_STORE_EDITABLE_STATES:
                raise StoreSyncError(f"IOS {version} is not editable (state={state})")
            return exact, "reuse"
        editable = [v for v in ios_versions if self._version_state(v) in APP_STORE_EDITABLE_STATES]
        if not editable:
            return None, "create"
        if len(editable) == 1 and (not has_live_version or retarget_editable_version):
            return editable[0], "retarget"
        existing = ", ".join(
            f"{(v.get('attributes') or {}).get('versionString')} ({self._version_state(v)})"
            for v in editable
        )
        raise StoreSyncError(
            f"An editable IOS appStoreVersion already exists ({existing}), so IOS {version} "
            "cannot be created; pass --retarget-editable-version to update its versionString in place"
        )

    def _find_app_info(
        self, app_id: str, *, allow_live_fallback: bool = False
    ) -> tuple[dict[str, Any], bool]:
        infos = self._get_all_data(f"/v1/apps/{app_id}/appInfos?limit=50")
        for info in infos:
            attrs = info.get("attributes") or {}
            if (
                attrs.get("state") in APP_STORE_EDITABLE_STATES
                or attrs.get("appStoreState") in APP_STORE_EDITABLE_STATES
            ):
                return info, True
        if allow_live_fallback:
            for info in infos:
                attrs = info.get("attributes") or {}
                if (
                    attrs.get("state") in APP_STORE_LIVE_STATES
                    or attrs.get("appStoreState") in APP_STORE_LIVE_STATES
                ):
                    return info, False
        raise StoreSyncError(f"No editable appInfo found for app {app_id}")

    def dry_run(
        self,
        bundle: StoreListingBundle,
        version: str,
        *,
        retarget_editable_version: bool = False,
    ) -> None:
        app_id = self._resolve_app_id()
        ios_versions = self._list_ios_versions(app_id)
        has_live_version = self._has_live_ios_version(ios_versions)
        existing, action = self._select_target_ios_version(
            ios_versions,
            version,
            has_live_version=has_live_version,
            retarget_editable_version=retarget_editable_version,
        )

        if existing is None:
            copyright_str, release_type = self._inherit_defaults(ios_versions)
            self._log(
                f"[PLAN] CREATE IOS appStoreVersion {version} on app {app_id} "
                f"(copyright={copyright_str!r}, releaseType={release_type!r})"
            )
        elif action == "retarget":
            old_version = (existing.get("attributes") or {}).get("versionString")
            kind = "editable" if has_live_version else "initial"
            missing = self._missing_version_defaults(ios_versions, existing)
            extra = "".join(f", {k}={v!r}" for k, v in missing.items())
            self._log(
                f"[PLAN] UPDATE {kind} IOS appStoreVersion {old_version} -> {version} "
                f"(id={existing['id']}, state={self._version_state(existing)}{extra})"
            )
        else:
            state = self._version_state(existing)
            missing = (
                {}
                if (existing.get("attributes") or {}).get("copyright")
                else self._missing_version_defaults(ios_versions, existing)
            )
            fill = (
                f", set {', '.join(f'{k}={v!r}' for k, v in missing.items())}"
                if missing
                else ""
            )
            self._log(
                f"[PLAN] REUSE IOS appStoreVersion {version} (id={existing['id']}, state={state}{fill})"
            )

        app_info, is_editable_info = self._find_app_info(
            app_id, allow_live_fallback=(existing is None)
        )
        info_locs = {
            l["attributes"]["locale"]: l
            for l in self._get_all_data(
                f"/v1/appInfos/{app_info['id']}/appInfoLocalizations?limit=50"
            )
        }
        info_kind = "Editable" if is_editable_info else "Live baseline (new editable appInfo created with version)"
        self._log(
            f"[PLAN] {info_kind} appInfo id={app_info['id']} existing_locales={sorted(info_locs)}"
        )
        for loc in bundle.app_store_locales:
            cur = info_locs.get(loc.locale)
            verb = "PATCH" if cur else "POST"
            cur_attrs = cur["attributes"] if cur else {}
            new_privacy = (
                repr(loc.privacy_policy_url)
                if loc.privacy_policy_url is not None
                else "(unchanged; URL not set)"
            )
            self._log(
                f"  appInfoLocalization [{loc.locale:7}] {verb}: "
                f"name {cur_attrs.get('name')!r} -> {loc.name!r} | "
                f"sub {cur_attrs.get('subtitle')!r} -> {loc.subtitle!r} | "
                f"priv {cur_attrs.get('privacyPolicyUrl')!r} -> {new_privacy}"
            )

        src_ver = existing or next(
            (v for v in ios_versions if self._version_state(v) in APP_STORE_LIVE_STATES),
            None,
        )
        src_vlocs: dict[str, dict[str, Any]] = {}
        if src_ver is not None:
            src_vlocs = {
                l["attributes"]["locale"]: l
                for l in self._get_all_data(
                    f"/v1/appStoreVersions/{src_ver['id']}/appStoreVersionLocalizations?limit=50"
                )
            }
        for loc in bundle.app_store_locales:
            cur = src_vlocs.get(loc.locale)
            stale: list[str] = []
            if cur is not None:
                sets = self._get_all_data(
                    f"/v1/appStoreVersionLocalizations/{cur['id']}/appScreenshotSets?limit=50"
                )
                stale = [
                    s["attributes"]["screenshotDisplayType"]
                    for s in sets
                    if s["attributes"]["screenshotDisplayType"]
                    not in APP_STORE_MANAGED_DISPLAY_TYPES
                ]
            verb = "PATCH" if cur else "POST"
            counts = ", ".join(f"{k}:{len(v)}" for k, v in loc.screenshots.items())
            unset = [
                name
                for name, value in (("supportUrl", loc.support_url), ("marketingUrl", loc.marketing_url))
                if value is None
            ]
            notes = [f"unset={unset}"] if unset else []
            if not has_live_version:
                notes.append("whatsNew=omitted (first release)")
            self._log(
                f"  versionLocalization [{loc.locale:7}] {verb} | "
                + "".join(f"{note} | " for note in notes)
                + f"stale_sets_to_clear={stale} | shots=[{counts}]"
            )
        self._log("APP_STORE_DRY_RUN=PASS (no mutations performed)")

    def _sync_screenshot_set(
        self,
        *,
        vloc_id: str,
        locale: str,
        display_type: str,
        existing_set: dict[str, Any] | None,
        assets: list[StoreImageAsset],
    ) -> None:
        if existing_set is None:
            created = self._post(
                "/v1/appScreenshotSets",
                {
                    "data": {
                        "type": "appScreenshotSets",
                        "attributes": {"screenshotDisplayType": display_type},
                        "relationships": {
                            "appStoreVersionLocalization": {
                                "data": {
                                    "type": "appStoreVersionLocalizations",
                                    "id": vloc_id,
                                }
                            }
                        },
                    }
                },
            )
            set_id = str(created["data"]["id"])
            self._log(f"  [{locale}] Created screenshot set {display_type} ({set_id})")
        else:
            set_id = str(existing_set["id"])

        existing_shots = self._get_all_data(
            f"/v1/appScreenshotSets/{set_id}/appScreenshots?limit=50"
        )
        expected_md5s = [a.md5_hex for a in assets]
        existing_md5s = [
            str((s["attributes"].get("sourceFileChecksum") or "")).lower()
            for s in existing_shots
        ]
        existing_states = [
            (s["attributes"].get("assetDeliveryState") or {}).get("state")
            for s in existing_shots
        ]
        if (
            len(existing_shots) == len(assets)
            and existing_md5s == expected_md5s
            and all(st == "COMPLETE" for st in existing_states)
        ):
            self._log(
                f"  [{locale}] {display_type}: already {len(assets)}/{len(assets)} COMPLETE with matching MD5s (skipping)"
            )
            return

        if existing_shots:
            self._log(
                f"  [{locale}] {display_type}: deleting {len(existing_shots)} existing screenshots"
            )
            for s in existing_shots:
                self._delete(f"/v1/appScreenshots/{s['id']}", allow_404=True)

        uploaded_ids: list[str] = []
        for asset in assets:
            raw_bytes = asset.read_verified_bytes()
            reserved = self._post(
                "/v1/appScreenshots",
                {
                    "data": {
                        "type": "appScreenshots",
                        "attributes": {
                            "fileSize": asset.byte_length,
                            "fileName": asset.upload_name,
                        },
                        "relationships": {
                            "appScreenshotSet": {
                                "data": {"type": "appScreenshotSets", "id": set_id}
                            }
                        },
                    }
                },
            )["data"]
            shot_id = str(reserved["id"])
            ops = reserved["attributes"].get("uploadOperations") or []
            if not ops:
                raise StoreSyncError(
                    f"No uploadOperations returned for {locale}/{display_type}/{asset.upload_name}"
                )
            for op in ops:
                offset = int(op["offset"])
                length = int(op["length"])
                if offset < 0 or length <= 0 or offset + length > len(raw_bytes):
                    raise StoreSyncError(
                        f"Invalid uploadOperations range ({offset}+{length} > {len(raw_bytes)}) "
                        f"for {locale}/{display_type}/{asset.upload_name}"
                    )
                chunk = raw_bytes[offset : offset + length]
                req_headers = {
                    str(h["name"]): str(h["value"])
                    for h in op.get("requestHeaders") or []
                }
                self._upload_storage_chunk(
                    str(op["method"]), str(op["url"]), req_headers, chunk
                )

            self._patch(
                f"/v1/appScreenshots/{shot_id}",
                {
                    "data": {
                        "type": "appScreenshots",
                        "id": shot_id,
                        "attributes": {
                            "uploaded": True,
                            "sourceFileChecksum": asset.md5_hex,
                        },
                    }
                },
            )
            uploaded_ids.append(shot_id)
            self._log(
                f"    [{locale}] {display_type} {asset.index:2}/{len(assets)} "
                f"({asset.upload_name}, {asset.byte_length} B) committed"
            )

        self._patch(
            f"/v1/appScreenshotSets/{set_id}/relationships/appScreenshots",
            {"data": [{"type": "appScreenshots", "id": sid} for sid in uploaded_ids]},
        )
        self._log(f"  [{locale}] {display_type}: ordered {len(uploaded_ids)} screenshots")

    def apply(
        self,
        bundle: StoreListingBundle,
        version: str,
        *,
        poll_seconds: float = 180.0,
        retarget_editable_version: bool = False,
    ) -> None:
        app_id = self._resolve_app_id()
        ios_versions = self._list_ios_versions(app_id)
        has_live_version = self._has_live_ios_version(ios_versions)
        target, action = self._select_target_ios_version(
            ios_versions,
            version,
            has_live_version=has_live_version,
            retarget_editable_version=retarget_editable_version,
        )

        if target is None:
            copyright_str, release_type = self._inherit_defaults(ios_versions)
            self._log(f"Creating IOS appStoreVersion {version} on app {app_id}...")
            target = self._post(
                "/v1/appStoreVersions",
                {
                    "data": {
                        "type": "appStoreVersions",
                        "attributes": {
                            "platform": "IOS",
                            "versionString": version,
                            "copyright": copyright_str,
                            "releaseType": release_type,
                        },
                        "relationships": {
                            "app": {"data": {"type": "apps", "id": app_id}}
                        },
                    }
                },
            )["data"]
            self._log(
                f"Created IOS {version} (id={target['id']}); waiting 3s for localization clone..."
            )
            self._sleep(3.0)
        elif action == "retarget":
            old_version = (target.get("attributes") or {}).get("versionString")
            patch_attrs: dict[str, Any] = {"versionString": version}
            patch_attrs.update(self._missing_version_defaults(ios_versions, target))
            extra = "".join(
                f", {k}={v!r}" for k, v in patch_attrs.items() if k != "versionString"
            )
            self._log(
                f"Updating editable IOS appStoreVersion {old_version} -> {version} "
                f"(id={target['id']}{extra})..."
            )
            self._patch_version_attributes(str(target["id"]), patch_attrs)
        else:
            state = self._version_state(target)
            self._log(f"Reusing IOS {version} (id={target['id']}, state={state})")
            # Apple's first editable version starts without a copyright, which review requires.
            if not (target.get("attributes") or {}).get("copyright"):
                patch_attrs = self._missing_version_defaults(ios_versions, target)
                summary = ", ".join(f"{k}={v!r}" for k, v in patch_attrs.items())
                self._log(
                    f"  PATCH IOS {version} ({target['id']}): setting {summary}"
                )
                self._patch_version_attributes(str(target["id"]), patch_attrs)

        version_id = str(target["id"])

        app_info, _ = self._find_app_info(app_id, allow_live_fallback=False)
        app_info_id = str(app_info["id"])
        self._log(f"Syncing appInfoLocalizations on appInfo {app_info_id}...")
        info_locs = {
            l["attributes"]["locale"]: l
            for l in self._get_all_data(
                f"/v1/appInfos/{app_info_id}/appInfoLocalizations?limit=50"
            )
        }
        for loc in bundle.app_store_locales:
            attrs = {"name": loc.name, "subtitle": loc.subtitle}
            # A URL that is not set yet is left as it is in App Store Connect.
            if loc.privacy_policy_url is not None:
                attrs["privacyPolicyUrl"] = loc.privacy_policy_url
            if loc.locale in info_locs:
                loc_id = str(info_locs[loc.locale]["id"])
                self._patch(
                    f"/v1/appInfoLocalizations/{loc_id}",
                    {
                        "data": {
                            "type": "appInfoLocalizations",
                            "id": loc_id,
                            "attributes": attrs,
                        }
                    },
                )
                self._log(f"  PATCH appInfoLocalization [{loc.locale}] ({loc_id})")
            else:
                created = self._post(
                    "/v1/appInfoLocalizations",
                    {
                        "data": {
                            "type": "appInfoLocalizations",
                            "attributes": {"locale": loc.locale, **attrs},
                            "relationships": {
                                "appInfo": {
                                    "data": {"type": "appInfos", "id": app_info_id}
                                }
                            },
                        }
                    },
                )["data"]
                self._log(
                    f"  POST appInfoLocalization [{loc.locale}] ({created['id']})"
                )

        self._log(
            f"Syncing appStoreVersionLocalizations on IOS {version} ({version_id})..."
        )
        vlocs = {
            l["attributes"]["locale"]: l
            for l in self._get_all_data(
                f"/v1/appStoreVersions/{version_id}/appStoreVersionLocalizations?limit=50"
            )
        }
        vloc_ids: dict[str, str] = {}
        for loc in bundle.app_store_locales:
            attrs: dict[str, Any] = {
                "description": loc.description,
                "keywords": loc.keywords,
                "promotionalText": loc.promotional_text,
            }
            if loc.support_url is not None:
                attrs["supportUrl"] = loc.support_url
            if loc.marketing_url is not None:
                attrs["marketingUrl"] = loc.marketing_url
            # Apple only accepts whatsNew on updates to an already-published app.
            if has_live_version:
                attrs["whatsNew"] = loc.whats_new
            if loc.locale in vlocs:
                vloc_id = str(vlocs[loc.locale]["id"])
                self._patch(
                    f"/v1/appStoreVersionLocalizations/{vloc_id}",
                    {
                        "data": {
                            "type": "appStoreVersionLocalizations",
                            "id": vloc_id,
                            "attributes": attrs,
                        }
                    },
                )
                vloc_ids[loc.locale] = vloc_id
                self._log(
                    f"  PATCH appStoreVersionLocalization [{loc.locale}] ({vloc_id})"
                )
            else:
                created = self._post(
                    "/v1/appStoreVersionLocalizations",
                    {
                        "data": {
                            "type": "appStoreVersionLocalizations",
                            "attributes": {"locale": loc.locale, **attrs},
                            "relationships": {
                                "appStoreVersion": {
                                    "data": {
                                        "type": "appStoreVersions",
                                        "id": version_id,
                                    }
                                }
                            },
                        }
                    },
                )["data"]
                vloc_ids[loc.locale] = str(created["id"])
                self._log(
                    f"  POST appStoreVersionLocalization [{loc.locale}] ({created['id']})"
                )

        self._log("Syncing App Store screenshot sets...")
        for loc in bundle.app_store_locales:
            vloc_id = vloc_ids[loc.locale]
            sets = self._get_all_data(
                f"/v1/appStoreVersionLocalizations/{vloc_id}/appScreenshotSets?limit=50"
            )
            sets_by_type = {
                s["attributes"]["screenshotDisplayType"]: s for s in sets
            }
            for dt_name, stale_set in list(sets_by_type.items()):
                if dt_name in APP_STORE_MANAGED_DISPLAY_TYPES:
                    continue
                stale_id = str(stale_set["id"])
                stale_shots = self._get_all_data(
                    f"/v1/appScreenshotSets/{stale_id}/appScreenshots?limit=50"
                )
                self._log(
                    f"  [{loc.locale}] Clearing stale set {dt_name} ({stale_id}, {len(stale_shots)} shots)"
                )
                for s in stale_shots:
                    self._delete(f"/v1/appScreenshots/{s['id']}", allow_404=True)
                self._delete(f"/v1/appScreenshotSets/{stale_id}", allow_404=True)

            for dt_name in APP_STORE_MANAGED_DISPLAY_TYPES:
                self._sync_screenshot_set(
                    vloc_id=vloc_id,
                    locale=loc.locale,
                    display_type=dt_name,
                    existing_set=sets_by_type.get(dt_name),
                    assets=loc.screenshots[dt_name],
                )

        self.verify(bundle, version, poll_seconds=poll_seconds)

    def verify(
        self,
        bundle: StoreListingBundle,
        version: str,
        *,
        poll_seconds: float = 180.0,
    ) -> None:
        self._log(f"\n=== Verifying App Store Connect state for IOS {version} ===")
        app_id = self._resolve_app_id()
        ios_versions = self._list_ios_versions(app_id)
        has_live_version = self._has_live_ios_version(ios_versions)
        target = self._find_version(ios_versions, version)
        if target is None:
            raise StoreSyncError(f"IOS version {version} not found on app {app_id}")
        v_attrs = target["attributes"]
        state = self._version_state(target)
        if state not in APP_STORE_EDITABLE_STATES:
            raise StoreSyncError(f"IOS {version} is not editable (state={state})")
        if not v_attrs.get("copyright"):
            raise StoreSyncError(f"IOS {version} has no copyright")
        self._log(
            f"  IOS {version} ({target['id']}): state={state}, "
            f"releaseType={v_attrs.get('releaseType')}, copyright={v_attrs.get('copyright')!r}"
        )

        app_info, _ = self._find_app_info(app_id, allow_live_fallback=False)
        info_locs = {
            l["attributes"]["locale"]: l["attributes"]
            for l in self._get_all_data(
                f"/v1/appInfos/{app_info['id']}/appInfoLocalizations?limit=50"
            )
        }
        for loc in bundle.app_store_locales:
            attrs = info_locs.get(loc.locale)
            if attrs is None:
                raise StoreSyncError(f"Missing appInfoLocalization for {loc.locale}")
            info_checks = [("name", loc.name), ("subtitle", loc.subtitle)]
            if loc.privacy_policy_url is not None:
                info_checks.append(("privacyPolicyUrl", loc.privacy_policy_url))
            for field_name, expected in info_checks:
                if attrs.get(field_name) != expected:
                    raise StoreSyncError(
                        f"Remote mismatch for {loc.locale}.{field_name}"
                    )
        self._log(
            f"  appInfoLocalizations ({len(bundle.app_store_locales)}/{len(bundle.app_store_locales)} locales): EXACT MATCH"
        )

        vlocs = {
            l["attributes"]["locale"]: l
            for l in self._get_all_data(
                f"/v1/appStoreVersions/{target['id']}/appStoreVersionLocalizations?limit=50"
            )
        }
        for loc in bundle.app_store_locales:
            vloc = vlocs.get(loc.locale)
            if vloc is None:
                raise StoreSyncError(
                    f"Missing appStoreVersionLocalization for {loc.locale}"
                )
            attrs = vloc["attributes"]
            checks: list[tuple[str, str]] = [
                ("description", loc.description),
                ("keywords", loc.keywords),
                ("promotionalText", loc.promotional_text),
            ]
            if loc.support_url is not None:
                checks.append(("supportUrl", loc.support_url))
            if loc.marketing_url is not None:
                checks.append(("marketingUrl", loc.marketing_url))
            if has_live_version:
                checks.append(("whatsNew", loc.whats_new))
            for field_name, expected in checks:
                if attrs.get(field_name) != expected:
                    raise StoreSyncError(
                        f"Remote mismatch for {loc.locale}.{field_name}"
                    )
        self._log(
            f"  appStoreVersionLocalizations ({len(bundle.app_store_locales)}/{len(bundle.app_store_locales)} locales): EXACT MATCH"
        )

        total_expected = sum(
            len(shots)
            for loc in bundle.app_store_locales
            for shots in loc.screenshots.values()
        )
        deadline = self._clock() + poll_seconds
        while True:
            complete = 0
            pending = 0
            failed: list[str] = []
            stale: list[str] = []
            mismatches: list[str] = []

            for loc in bundle.app_store_locales:
                vloc_id = str(vlocs[loc.locale]["id"])
                sets = self._get_all_data(
                    f"/v1/appStoreVersionLocalizations/{vloc_id}/appScreenshotSets?limit=50"
                )
                sets_by_type = {
                    s["attributes"]["screenshotDisplayType"]: s for s in sets
                }
                for dt_name in sets_by_type:
                    if dt_name not in APP_STORE_MANAGED_DISPLAY_TYPES:
                        stale.append(f"{loc.locale}/{dt_name}")
                for dt_name in APP_STORE_MANAGED_DISPLAY_TYPES:
                    expected_assets = loc.screenshots[dt_name]
                    remote_set = sets_by_type.get(dt_name)
                    if remote_set is None:
                        mismatches.append(f"missing set {loc.locale}/{dt_name}")
                        continue
                    shots = self._get_all_data(
                        f"/v1/appScreenshotSets/{remote_set['id']}/appScreenshots?limit=50"
                    )
                    if len(shots) != len(expected_assets):
                        mismatches.append(
                            f"{loc.locale}/{dt_name} count={len(shots)} != {len(expected_assets)}"
                        )
                        continue
                    for shot, exp in zip(shots, expected_assets):
                        a = shot["attributes"]
                        delivery = a.get("assetDeliveryState") or {}
                        d_state = delivery.get("state")
                        checksum = str(a.get("sourceFileChecksum") or "").lower()
                        # Check exact MD5 + position (aligned with _sync_screenshot_set skip rule).
                        if checksum != exp.md5_hex:
                            mismatches.append(
                                f"{loc.locale}/{dt_name}/{exp.upload_name}: md5 mismatch"
                            )
                        if d_state == "COMPLETE":
                            complete += 1
                        elif d_state == "FAILED":
                            failed.append(
                                f"{loc.locale}/{dt_name}/{exp.upload_name}: {delivery.get('errors')}"
                            )
                        else:
                            pending += 1

            if stale:
                raise StoreSyncError(f"Unexpected stale screenshot sets remain: {stale}")
            if mismatches:
                raise StoreSyncError(
                    f"Screenshot ordering/checksum mismatches: {mismatches}"
                )
            if failed:
                raise StoreSyncError(f"Screenshots FAILED processing: {failed}")

            self._log(
                f"  Screenshots processing: {complete}/{total_expected} COMPLETE, {pending} pending"
            )
            if complete == total_expected and pending == 0:
                break
            if self._clock() >= deadline:
                raise StoreSyncError(
                    f"Timed out waiting for screenshots to reach COMPLETE ({complete}/{total_expected})"
                )
            self._sleep(10.0)

        self._log(
            f"APP_STORE_VERIFY=PASS (IOS {version} {state}, "
            f"{len(bundle.app_store_locales)}/{len(bundle.app_store_locales)} locales, "
            f"{total_expected}/{total_expected} COMPLETE)"
        )


# ---------------------------------------------------------------------------
# Google Play Developer API (androidpublisher v3) sync
# ---------------------------------------------------------------------------


class GooglePlaySync:
    def __init__(
        self,
        *,
        credentials: GooglePlayCredentials,
        package_name: str,
        transport: HttpTransport = default_http_transport,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] = print,
        api_base_url: str = "https://androidpublisher.googleapis.com",
    ) -> None:
        _require_https_url(
            api_base_url, context="Google Play API base URL", allow_query_or_fragment=False
        )
        self.credentials = credentials
        self.package_name = _validate_android_package(
            package_name, context="GooglePlaySync package_name"
        )
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._log = log
        self._api_base_url = api_base_url.rstrip("/")
        self._access_token: str | None = None
        self._access_token_exp: float = 0.0

    def _bearer_token(self) -> str:
        now = self._clock()
        if self._access_token is not None and now < self._access_token_exp - 120:
            return self._access_token
        iat = int(now)
        exp = iat + 3600
        assertion = sign_rs256_jwt(
            header={"alg": "RS256", "typ": "JWT"},
            payload={
                "iss": self.credentials.client_email,
                "scope": "https://www.googleapis.com/auth/androidpublisher",
                "aud": self.credentials.token_uri,
                "iat": iat,
                "exp": exp,
            },
            private_key_pem=self.credentials.private_key_pem,
        )
        form_body = urllib.parse.urlencode(
            {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            }
        ).encode("utf-8")
        try:
            status, raw = self._transport(
                "POST",
                self.credentials.token_uri,
                {"Content-Type": "application/x-www-form-urlencoded"},
                form_body,
                30.0,
            )
        except NETWORK_EXCEPTIONS as e:
            raise StoreSyncError(f"GoogleOAuth network error: {e}") from None
        if status != 200:
            raise StoreHttpError(
                "GoogleOAuth",
                "POST",
                urllib.parse.urlsplit(self.credentials.token_uri).path,
                status,
                raw.decode("utf-8", errors="replace"),
            )
        doc = _parse_json_object(raw, context="GoogleOAuth token response")
        token = doc.get("access_token")
        raw_expires_in = doc.get("expires_in", 3600)
        if isinstance(raw_expires_in, bool) or not isinstance(raw_expires_in, (int, str)):
            raise StoreSyncError(f"OAuth token response has invalid expires_in: {raw_expires_in!r}")
        try:
            expires_in = int(raw_expires_in)
        except ValueError:
            raise StoreSyncError(
                f"OAuth token response has invalid expires_in: {raw_expires_in!r}"
            ) from None
        if not isinstance(token, str) or not token:
            raise StoreSyncError("OAuth token response missing access_token")
        self._access_token = token
        self._access_token_exp = now + expires_in
        return token

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 30.0,
        allow_statuses: tuple[int, ...] = (),
    ) -> tuple[int, bytes]:
        url = f"{self._api_base_url}{path}"
        log_path = path.split("?", 1)[0]
        last_err: Exception | None = None
        for attempt in range(1, 5):
            req_headers = {
                "Authorization": f"Bearer {self._bearer_token()}",
                "Accept": "application/json",
                **(headers or {}),
            }
            try:
                status, raw = self._transport(method, url, req_headers, body, timeout)
            except NETWORK_EXCEPTIONS as e:
                if method in IDEMPOTENT_METHODS and attempt < 4:
                    delay = float(2**attempt)
                    self._log(
                        f"  [retry {attempt}/3] GooglePlay {method} {log_path} -> network error, waiting {delay:.0f}s"
                    )
                    self._sleep(delay)
                    last_err = e
                    continue
                raise StoreSyncError(
                    f"GooglePlay network error on {method} {log_path}: {e}"
                ) from None

            if 200 <= status < 300 or status in allow_statuses:
                return status, raw
            err_text = raw.decode("utf-8", errors="replace")
            if _should_retry_status(method, status) and attempt < 4:
                delay = float(2**attempt)
                self._log(
                    f"  [retry {attempt}/3] GooglePlay {method} {log_path} -> HTTP {status}, waiting {delay:.0f}s"
                )
                self._sleep(delay)
                last_err = StoreHttpError("GooglePlay", method, log_path, status, err_text)
                continue
            raise StoreHttpError("GooglePlay", method, log_path, status, err_text)
        raise StoreSyncError(f"GooglePlay request failed after retries: {last_err}")

    def _json_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        allow_statuses: tuple[int, ...] = (),
    ) -> dict[str, Any] | None:
        headers: dict[str, str] = {}
        body: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, raw = self._request_raw(
            method,
            path,
            headers=headers,
            body=body,
            timeout=30.0,
            allow_statuses=allow_statuses,
        )
        if status in allow_statuses or not raw:
            return None
        return _parse_json_object(raw, context=f"GooglePlay {method} {path.split('?', 1)[0]}")

    def _create_edit(self) -> str:
        created = self._json_request(
            "POST",
            f"/androidpublisher/v3/applications/{self.package_name}/edits",
            payload={},
        )
        edit_id = created.get("id") if created is not None else None
        if not isinstance(edit_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", edit_id):
            raise StoreSyncError(
                f"GooglePlay POST /edits returned no usable edit id for {self.package_name}"
            )
        return edit_id

    def _delete_edit_best_effort(self, edit_id: str, *, unwinding: bool) -> None:
        path = f"/androidpublisher/v3/applications/{self.package_name}/edits/{edit_id}"
        try:
            self._json_request("DELETE", path, allow_statuses=(404,))
        except StoreSyncError as e:
            if unwinding:
                self._log(f"  [warn] Failed to clean up Play edit {edit_id}: {e}")
            else:
                raise

    def _draft_release(self, edit_id: str, track: str, version_code: str) -> tuple[str, list, dict]:
        path = (f"/androidpublisher/v3/applications/{self.package_name}/edits/{edit_id}"
                f"/tracks/{urllib.parse.quote(track, safe='')}")
        doc = self._json_request("GET", path) or {}
        releases = doc.get("releases") or []
        matches = [release for release in releases if release.get("status") == "draft"
                   and version_code in (release.get("versionCodes") or [])]
        if len(matches) != 1:
            raise StoreSyncError(f"Expected one draft with version code {version_code} on track {track}")
        return path, releases, matches[0]

    @staticmethod
    def _draft_release_notes(draft: dict[str, Any]) -> list[dict[str, Any]]:
        raw_notes = draft.get("releaseNotes")
        if raw_notes is None:
            return []
        if not isinstance(raw_notes, list) or not all(
            isinstance(entry, dict) and isinstance(entry.get("language"), str)
            for entry in raw_notes
        ):
            raise StoreSyncError("GooglePlay draft release has malformed releaseNotes")
        return raw_notes

    def _upload_image(
        self, edit_id: str, language: str, image_type: str, asset: StoreImageAsset
    ) -> None:
        # Google Play Developer API v3 edits.images.upload uses /listings/{lang}/{imageType}
        path = (
            f"/upload/androidpublisher/v3/applications/{self.package_name}"
            f"/edits/{edit_id}/listings/{language}/{image_type}?uploadType=media"
        )
        self._request_raw(
            "POST",
            path,
            headers={"Content-Type": asset.content_type},
            body=asset.read_verified_bytes(),
            timeout=60.0,
        )

    def _stage_edit(
        self,
        bundle: StoreListingBundle,
        *,
        commit: bool,
        play_track: str | None = None,
        version_code: str | None = None,
        keep_edit: bool = False,
        send_for_review: bool = True,
    ) -> None:
        edit_id = self._create_edit()
        retained = False
        unwinding = False
        try:
            if play_track:
                if not version_code:
                    raise StoreSyncError("A Play track requires its draft version code")
                path, releases, draft = self._draft_release(edit_id, play_track, version_code)
                notes = {entry["language"]: entry for entry in self._draft_release_notes(draft)}
                for loc in bundle.google_play_locales:
                    notes[loc.locale] = {"language": loc.locale, "text": loc.release_notes}
                draft["releaseNotes"] = list(notes.values())
                self._json_request("PUT", path, payload={"track": play_track, "releases": releases})
            for loc in bundle.google_play_locales:
                self._json_request(
                    "PUT",
                    f"/androidpublisher/v3/applications/{self.package_name}"
                    f"/edits/{edit_id}/listings/{loc.locale}",
                    payload={
                        "language": loc.locale,
                        "title": loc.title,
                        "shortDescription": loc.short_description,
                        "fullDescription": loc.full_description,
                    },
                )
                self._json_request(
                    "DELETE",
                    f"/androidpublisher/v3/applications/{self.package_name}"
                    f"/edits/{edit_id}/listings/{loc.locale}/phoneScreenshots",
                )
                for shot in loc.phone_screenshots:
                    self._upload_image(edit_id, loc.locale, "phoneScreenshots", shot)
                self._json_request(
                    "DELETE",
                    f"/androidpublisher/v3/applications/{self.package_name}"
                    f"/edits/{edit_id}/listings/{loc.locale}/featureGraphic",
                )
                self._upload_image(
                    edit_id, loc.locale, "featureGraphic", loc.feature_graphic
                )
                self._log(
                    f"  [{loc.locale}] Staged listing + {len(loc.phone_screenshots)} phoneScreenshots + featureGraphic"
                )

            self._json_request(
                "POST",
                f"/androidpublisher/v3/applications/{self.package_name}/edits/{edit_id}:validate",
            )
            if commit:
                commit_path = (
                    f"/androidpublisher/v3/applications/{self.package_name}/edits/{edit_id}:commit"
                )
                if send_for_review:
                    self._json_request("POST", commit_path + "?changesInReviewBehavior=ERROR_IF_IN_REVIEW")
                    retained = True
                    self._log(f"GOOGLE_PLAY_APPLY=PASS (edit {edit_id} committed)")
                else:
                    # Play Console keeps the changes until someone sends them for review there.
                    self._json_request("POST", commit_path + "?changesNotSentForReview=true")
                    retained = True
                    self._log(
                        f"GOOGLE_PLAY_APPLY=PASS (edit {edit_id} committed, not sent for review)"
                    )
            elif keep_edit:
                self._log(f"GOOGLE_PLAY_APPLY=PASS (validated pending edit {edit_id}; use --play-edit-id to verify)")
                retained = True
            else:
                self._log(
                    f"GOOGLE_PLAY_DRY_RUN=PASS (edit {edit_id} validated and discarded)"
                )
        except BaseException:
            unwinding = True
            raise
        finally:
            if not retained:
                self._delete_edit_best_effort(edit_id, unwinding=unwinding)

    def dry_run(self, bundle: StoreListingBundle, *, play_track: str | None = None,
                version_code: str | None = None) -> None:
        self._stage_edit(bundle, commit=False, play_track=play_track, version_code=version_code)

    def apply(self, bundle: StoreListingBundle, *, play_track: str | None = None,
              version_code: str | None = None, send_for_review: bool = False,
              commit_without_review: bool = False) -> None:
        """Keep a validated edit, or commit it with or without sending it for review."""
        if send_for_review and commit_without_review:
            raise StoreSyncError("Choose either sending the edit for review or committing it without review")
        commit = send_for_review or commit_without_review
        self._stage_edit(bundle, commit=commit, keep_edit=not commit,
                         play_track=play_track, version_code=version_code,
                         send_for_review=send_for_review)

    def verify(self, bundle: StoreListingBundle, *, edit_id: str | None = None,
               play_track: str | None = None, version_code: str | None = None) -> None:
        if edit_id is not None and (
            not isinstance(edit_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", edit_id)
        ):
            raise StoreSyncError(f"Invalid Google Play edit ID: {edit_id!r}")
        created_here = edit_id is None
        if edit_id is None:
            edit_id = self._create_edit()
        unwinding = False
        try:
            if play_track:
                if not version_code:
                    raise StoreSyncError("A Play track requires its draft version code")
                _, _, draft = self._draft_release(edit_id, play_track, version_code)
                notes = {
                    n["language"]: n.get("text")
                    for n in self._draft_release_notes(draft)
                }
                if any(notes.get(loc.locale) != loc.release_notes for loc in bundle.google_play_locales):
                    raise StoreSyncError(f"Release notes mismatch for draft {version_code} on {play_track}")
            for loc in bundle.google_play_locales:
                listing = (
                    self._json_request(
                        "GET",
                        f"/androidpublisher/v3/applications/{self.package_name}"
                        f"/edits/{edit_id}/listings/{loc.locale}",
                    )
                    or {}
                )
                for field_name, expected in (
                    ("title", loc.title),
                    ("shortDescription", loc.short_description),
                    ("fullDescription", loc.full_description),
                ):
                    if listing.get(field_name) != expected:
                        raise StoreSyncError(
                            f"Remote mismatch for {loc.locale}.{field_name}"
                        )
                phone_imgs = (
                    self._json_request(
                        "GET",
                        f"/androidpublisher/v3/applications/{self.package_name}"
                        f"/edits/{edit_id}/listings/{loc.locale}/phoneScreenshots",
                    )
                    or {}
                ).get("images") or []
                if len(phone_imgs) != len(loc.phone_screenshots):
                    raise StoreSyncError(
                        f"{loc.locale} phoneScreenshots count={len(phone_imgs)} != {len(loc.phone_screenshots)}"
                    )
                for img, exp in zip(phone_imgs, loc.phone_screenshots):
                    remote_sha = img.get("sha256")
                    if not isinstance(remote_sha, str) or remote_sha.lower() != exp.sha256_hex:
                        raise StoreSyncError(
                            f"{loc.locale} phoneScreenshots {exp.upload_name} sha256 mismatch"
                        )
                fg_imgs = (
                    self._json_request(
                        "GET",
                        f"/androidpublisher/v3/applications/{self.package_name}"
                        f"/edits/{edit_id}/listings/{loc.locale}/featureGraphic",
                    )
                    or {}
                ).get("images") or []
                if len(fg_imgs) != 1:
                    raise StoreSyncError(
                        f"{loc.locale} featureGraphic count={len(fg_imgs)} != 1"
                    )
                fg_sha = fg_imgs[0].get("sha256")
                if not isinstance(fg_sha, str) or fg_sha.lower() != loc.feature_graphic.sha256_hex:
                    raise StoreSyncError(f"{loc.locale} featureGraphic sha256 mismatch")
            self._log(
                f"GOOGLE_PLAY_VERIFY=PASS ({len(bundle.google_play_locales)}/{len(bundle.google_play_locales)} locales)"
            )
        except BaseException:
            unwinding = True
            raise
        finally:
            if created_here:
                self._delete_edit_best_effort(edit_id, unwinding=unwinding)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Validate and stage store listings, changelogs, and screenshots "
            "to App Store Connect and Google Play Developer API."
        )
    )
    parser.add_argument(
        "--bundle-dir",
        required=True,
        help="Directory containing listing_copy.md and upload/",
    )
    parser.add_argument(
        "--mode",
        choices=("check", "dry-run", "apply", "verify"),
        default="check",
        help="Execution mode (default: check)",
    )
    parser.add_argument(
        "--store",
        choices=("all", "app-store", "google-play"),
        default="all",
        help="Target store(s) (default: all)",
    )
    parser.add_argument(
        "--version",
        help="Release version X.Y.Z (default: parsed from pubspec.yaml or package.json)",
    )
    parser.add_argument(
        "--repo-root",
        help="Repository root containing store/metadata/common.json, store/listing_rules.json "
        "and pubspec.yaml or package.json (default: current directory)",
    )
    parser.add_argument(
        "--secrets-dir",
        help="Directory holding store API keys (default: $STORE_SECRETS_DIR)",
    )
    parser.add_argument("--asc-key", help="Explicit App Store Connect .p8 key path")
    parser.add_argument("--asc-key-id", help="Explicit 10-character ASC Key ID")
    parser.add_argument(
        "--asc-issuer-id", help="Explicit ASC Issuer ID UUID or path to text file"
    )
    parser.add_argument("--ios-bundle-id", help="Override iOS bundle identifier")
    parser.add_argument("--android-package", help="Override Android application ID")
    parser.add_argument("--marketing-origin", help="Override HTTPS marketing origin")
    parser.add_argument(
        "--privacy-url",
        help="HTTPS privacy policy URL for every App Store locale (overrides the configured one)",
    )
    parser.add_argument(
        "--support-url",
        help="HTTPS support URL for every App Store locale (overrides the configured one)",
    )
    parser.add_argument(
        "--retarget-editable-version",
        action="store_true",
        help="Rename an existing editable IOS appStoreVersion to --version even after a release",
    )
    parser.add_argument(
        "--play-service-account",
        help="Explicit Google Cloud service account JSON path",
    )
    parser.add_argument(
        "--play-track",
        help="Optional Google Play track name (e.g. internal, production) for draft releaseNotes",
    )
    parser.add_argument("--play-version-code", help="Draft build number for --play-track")
    parser.add_argument("--play-edit-id", help="Verify a pending Play edit without opening another edit")
    parser.add_argument("--play-send-for-review", action="store_true",
                        help="Commit the edit for publishing; refuses when changes are already in review")
    parser.add_argument("--play-commit", action="store_true",
                        help="Commit the edit with changesNotSentForReview=true; Play Console holds "
                        "the changes until someone sends them for review there")
    parser.add_argument(
        "--update-counts",
        action="store_true",
        help="Rewrite (N/LIMIT) character counts in listing_copy.md during check",
    )
    parser.add_argument(
        "--screenshot-ocr",
        choices=SCREENSHOT_OCR_MODES,
        default="auto",
        help="Scan App Store screenshots for Guideline 2.3.7 price/free text using local OCR: "
        "auto (fail on matches, warn if OCR unavailable; default), require (fail if OCR unavailable "
        "or partial), warn (warn on matches without failing), or off",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if bool(args.play_track) != bool(args.play_version_code):
        parser.error("--play-track and --play-version-code must be supplied together")
    if args.play_edit_id is not None and (
        args.mode != "verify" or not re.fullmatch(r"[A-Za-z0-9_-]+", args.play_edit_id)
    ):
        parser.error("--play-edit-id requires verify mode and a valid edit ID")
    if args.play_send_for_review and args.mode != "apply":
        parser.error("--play-send-for-review requires apply mode")
    if args.play_commit and (args.mode != "apply" or args.play_send_for_review):
        parser.error("--play-commit requires apply mode and excludes --play-send-for-review")
    try:
        repo_root = Path(args.repo_root) if args.repo_root else default_repo_root()
        rules = ListingRules.load(repo_root)
        config = StoreMetadataConfig.load(
            repo_root,
            store=args.store,
            ios_bundle_id=args.ios_bundle_id,
            android_package=args.android_package,
            marketing_origin=args.marketing_origin,
            privacy_url=args.privacy_url,
            support_url=args.support_url,
            require_marketing_origin=rules.marketing_path_prefixes is not None,
        )
        version = args.version or read_default_version(repo_root)
        bundle = load_and_validate_bundle(
            bundle_dir=Path(args.bundle_dir),
            config=config,
            expected_version=version,
            store=args.store,
            update_counts=args.update_counts,
            rules=rules,
            screenshot_ocr=args.screenshot_ocr,
            warn=lambda msg: print(msg, file=sys.stderr, flush=True),
        )
        asc_imgs = sum(
            len(shots)
            for loc in bundle.app_store_locales
            for shots in loc.screenshots.values()
        )
        play_imgs = sum(
            len(loc.phone_screenshots) + 1 for loc in bundle.google_play_locales
        )
        print(
            f"CHECK=PASS (version={version}, fields={bundle.checked_field_count}, "
            f"appStore={len(bundle.app_store_locales)} locales/{asc_imgs} imgs, "
            f"googlePlay={len(bundle.google_play_locales)} locales/{play_imgs} imgs)",
            flush=True,
        )
        if args.mode == "check":
            return 0

        secrets_value = args.secrets_dir or os.environ.get("STORE_SECRETS_DIR")
        secrets_dir = Path(secrets_value).expanduser() if secrets_value else None

        if args.store in ("all", "app-store"):
            assert config.ios_bundle_id is not None
            asc_creds = discover_app_store_credentials(
                secrets_dir=secrets_dir,
                explicit_key=args.asc_key,
                explicit_key_id=args.asc_key_id,
                explicit_issuer_id=args.asc_issuer_id,
            )
            asc = AppStoreConnectSync(
                credentials=asc_creds,
                ios_bundle_id=config.ios_bundle_id,
                log=lambda msg: print(msg, flush=True),
                copyright_holder=rules.copyright_holder or config.distributing_entity,
            )
            if args.mode == "dry-run":
                asc.dry_run(bundle, version, retarget_editable_version=args.retarget_editable_version)
            elif args.mode == "apply":
                asc.apply(bundle, version, retarget_editable_version=args.retarget_editable_version)
            elif args.mode == "verify":
                asc.verify(bundle, version)

        if args.store in ("all", "google-play"):
            assert config.android_package is not None
            play_creds = discover_google_play_credentials(
                secrets_dir=secrets_dir,
                explicit_path=args.play_service_account,
            )
            play = GooglePlaySync(
                credentials=play_creds,
                package_name=config.android_package,
                log=lambda msg: print(msg, flush=True),
            )
            if args.mode == "dry-run":
                play.dry_run(bundle, play_track=args.play_track, version_code=args.play_version_code)
            elif args.mode == "apply":
                play.apply(
                    bundle,
                    play_track=args.play_track,
                    version_code=args.play_version_code,
                    send_for_review=args.play_send_for_review,
                    commit_without_review=args.play_commit,
                )
            elif args.mode == "verify":
                play.verify(bundle, edit_id=args.play_edit_id, play_track=args.play_track,
                            version_code=args.play_version_code)
        return 0
    except StoreSyncError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
