"""App Store Review Guideline 2.3.7 metadata and screenshot checks.

Apple Guideline 2.3.7 forbids references to pricing—including free or
discounted services—in App Store metadata outside the app description
(name, subtitle, keywords, promotional text, and screenshots—both captions
and in-app UI text captured inside screenshots).
"""

from __future__ import annotations

import atexit
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Callable, Sequence
import unicodedata

APP_STORE_PRICE_FORBIDDEN_FIELDS = frozenset(
    {"name", "subtitle", "keywords", "promotionalText"}
)
SCREENSHOT_OCR_MODES = ("auto", "require", "warn", "off")

# Hyphens/en-dashes that join compound adjectives (ad-free, ad–free, hands−free);
# excludes em-dash (U+2014) and horizontal bar (U+2015), which separate clauses.
_COMPOUND_HYPHEN_CHARS = r"\-\u2010-\u2013\u2212"
_DASH_CHARS = r"\-\u2010-\u2015\u2212"
_LINE_END_HYPHEN_RE = re.compile(rf"[A-Za-z][{_COMPOUND_HYPHEN_CHARS}]$")
_LINE_START_LETTER_RE = re.compile(r"^[A-Za-z]")
_POINT_OF_END_RE = re.compile(r"(?<![A-Za-z])point\s+of$", re.IGNORECASE)
_SALE_START_RE = re.compile(r"^sale(?![A-Za-z])", re.IGNORECASE)
# Enclosed/circled numerals (⓪, ①-⑳, ㉑-㉟, ㊱-㊿) fold into bare digits under NFKC.
_CIRCLED_NUMERAL_RE = re.compile(r"[\u2460-\u2473\u24EA\u3251-\u325F\u32B1-\u32BF]")
_WHITESPACE_RE = re.compile(r"\s+")
_AMOUNT = r"\d+(?:,\d{3})*(?:\.\d+)?"
_CURRENCY_CODES = r"(?:USD|JPY|CNY|TWD|HKD|EUR|GBP)"

APP_STORE_PRICE_REFERENCE_RE = re.compile(
    r"(?:"
    # Japanese free / discount / yen references
    r"無料|無償|(?<![ァ-ヶー])タダ(?![ァ-ヶー])|ゼロ円"
    r"|割引|値引き|値下げ|半額|特価|特別価格|限定価格|キャンペーン価格"
    r"|セール(?![ァ-ヶー])"
    rf"|(?<!\d){_AMOUNT}\s*円"
    # Chinese (Simplified & Traditional) free / discount / yuan references
    r"|免费|免費|限免|免付费|免付費"
    r"|折扣|打折|(?<![\d.])(?:0\.\d|[1-9](?:\.\d|[1-9])?)\s*折(?![りれるっ])"
    r"|优惠价|優惠價|限时优惠|限時優惠|特价|特價|特惠|促销价|促銷價|半价|半價"
    rf"|(?<!\d)(?:{_AMOUNT}|零)\s*元(?!(?:年|旦|素|配置|一次|二次|方程))"
    # English free / discount / sale / zero-cost references
    rf"|(?<![A-Za-z])(?:cost|fee|charge)[{_COMPOUND_HYPHEN_CHARS}\s]+free(?![A-Za-z])"
    rf"|(?<![A-Za-z])(?<![A-Za-z][{_COMPOUND_HYPHEN_CHARS}])free(?![A-Za-z])"
    rf"(?![{_COMPOUND_HYPHEN_CHARS}\s]+(?:form|text|response|hand|standing|flowing)(?![A-Za-z]))"
    r"(?!\s+up(?![A-Za-z])(?!\s+to(?![A-Za-z])))"
    r"|(?<![A-Za-z])free(?:mium|ware)(?![A-Za-z])"
    r"|(?<![A-Za-z])discount(?:ed|s)?(?![A-Za-z])"
    rf"|(?<![A-Za-z])(?<!point of )(?<!point[{_COMPOUND_HYPHEN_CHARS}]of[{_COMPOUND_HYPHEN_CHARS}])sale(?![A-Za-z])"
    rf"|(?<![A-Za-z])(?:no|zero)[{_COMPOUND_HYPHEN_CHARS}\s]+(?:costs?|charges?|fees?)(?![A-Za-z])"
    # Percent-off discounts (EN & JA; avoids 100% offline / 100%オフライン)
    rf"|(?<![\d.])\d+(?:\.\d+)?\s*%[{_DASH_CHARS}\s]*(?:off(?![A-Za-z])|オフ(?![ァ-ヶー]))"
    # Explicit currency amounts (leading or trailing symbol / ISO code)
    rf"|[¥$€£]\s*(?:{_AMOUNT}|\.\d+)"
    rf"|(?<!\d){_AMOUNT}\s*[¥$€£]"
    rf"|(?<![A-Za-z]){_CURRENCY_CODES}\s*{_AMOUNT}"
    rf"|(?<!\d){_AMOUNT}\s*{_CURRENCY_CODES}(?![A-Za-z])"
    r")",
    re.IGNORECASE,
)

_TESSERACT_LOCALE_LANGS: dict[str, str] = {
    "en": "eng",
    "ja": "jpn",
    "zhs": "chi_sim",
    "zht": "chi_tra",
}
_TESSERACT_LANG_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

_VISION_OCR_SWIFT_SOURCE = r"""
import Foundation
import Vision
import ImageIO

struct InputItem: Decodable {
    let locale: String
    let path: String
}

struct OutputItem: Encodable {
    let index: Int
    let path: String
    let lines: [String]
    let decodeError: String?
    let ocrError: String?
}

guard CommandLine.arguments.count == 2 else {
    fputs("usage: vision_ocr <input.json>\n", stderr)
    exit(2)
}

let inputURL = URL(fileURLWithPath: CommandLine.arguments[1])
let inputData: Data
let items: [InputItem]
do {
    inputData = try Data(contentsOf: inputURL)
    items = try JSONDecoder().decode([InputItem].self, from: inputData)
} catch {
    fputs("Failed to read OCR input manifest: \(error)\n", stderr)
    exit(2)
}

let langMap: [String: [String]] = [
    "ja": ["ja-JP", "en-US"],
    "en": ["en-US"],
    "zhs": ["zh-Hans", "en-US"],
    "zht": ["zh-Hant", "en-US"],
]

var outputs = Array<OutputItem?>(repeating: nil, count: items.count)
let lock = NSLock()
let semaphore = DispatchSemaphore(value: 4)
let group = DispatchGroup()
let queue = DispatchQueue.global(qos: .userInitiated)

for idx in 0..<items.count {
    semaphore.wait()
    group.enter()
    queue.async {
        defer {
            semaphore.signal()
            group.leave()
        }
        let item = items[idx]
        let url = URL(fileURLWithPath: item.path)
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
              let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
            lock.lock()
            outputs[idx] = OutputItem(
                index: idx,
                path: item.path,
                lines: [],
                decodeError: "Could not decode image",
                ocrError: nil
            )
            lock.unlock()
            return
        }
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.recognitionLanguages = langMap[item.locale] ?? ["en-US"]
        req.usesLanguageCorrection = false
        do {
            try VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
            let lines = (req.results ?? []).compactMap { $0.topCandidates(1).first?.string }
            lock.lock()
            outputs[idx] = OutputItem(
                index: idx,
                path: item.path,
                lines: lines,
                decodeError: nil,
                ocrError: nil
            )
            lock.unlock()
        } catch {
            lock.lock()
            outputs[idx] = OutputItem(
                index: idx,
                path: item.path,
                lines: [],
                decodeError: nil,
                ocrError: "\(error)"
            )
            lock.unlock()
        }
    }
}

group.wait()
do {
    let encoded = try JSONEncoder().encode(outputs.compactMap { $0 })
    FileHandle.standardOutput.write(encoded)
} catch {
    fputs("Failed to encode OCR output: \(error)\n", stderr)
    exit(2)
}
"""

_VISION_HELPER_LOCK = threading.Lock()
_VISION_HELPER_DIR: Path | None = None
_VISION_HELPER_BIN: Path | None = None
_VISION_COMPILE_ERROR: str | None = None


class ScreenshotOcrError(RuntimeError):
    """Raised when screenshot OCR fails unexpectedly (e.g., unreadable image or crash)."""


class ScreenshotOcrUnavailableError(RuntimeError):
    """Raised when no OCR backend can scan all required App Store screenshots."""


@dataclass(frozen=True)
class ScreenshotOcrViolation:
    path: Path
    locale: str
    label: str
    match: str
    line: str


@dataclass(frozen=True)
class ScreenshotOcrScanResult:
    backend: str | None
    scanned_count: int
    violations: tuple[ScreenshotOcrViolation, ...] = ()
    warnings: tuple[str, ...] = ()


ScreenshotOcrExtractor = Callable[[Sequence[tuple[str, Path]]], dict[Path, list[str]]]


def join_caption_lines(lines: list[str]) -> str:
    """Join multi-line screenshot captions while keeping line-wrapped hyphens intact."""
    parts: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if (
            parts
            and _LINE_END_HYPHEN_RE.search(unicodedata.normalize("NFKC", parts[-1]))
            and _LINE_START_LETTER_RE.match(unicodedata.normalize("NFKC", line))
        ):
            parts[-1] += line
        else:
            parts.append(line)
    return " ".join(parts)


def find_app_store_price_reference(text: str) -> str | None:
    """Return the first Guideline 2.3.7 price/free/discount match in text, or None."""
    cleaned = _CIRCLED_NUMERAL_RE.sub(" ", text)
    normalized = _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFKC", cleaned))
    match = APP_STORE_PRICE_REFERENCE_RE.search(normalized)
    return match.group(0) if match else None


def _truncate_snippet(text: str, limit: int = 120) -> str:
    cleaned = _WHITESPACE_RE.sub(" ", text).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


def _fold_hyphen_wrapped_lines(lines: Sequence[str]) -> list[str]:
    logical: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if (
            logical
            and _LINE_END_HYPHEN_RE.search(unicodedata.normalize("NFKC", logical[-1]))
            and _LINE_START_LETTER_RE.match(unicodedata.normalize("NFKC", line))
        ):
            logical[-1] += line
        else:
            logical.append(line)
    return logical


def scan_ocr_lines_for_price_reference(lines: Sequence[str]) -> tuple[str, str] | None:
    """Return (matched_token, snippet) for the first Guideline 2.3.7 match in OCR lines."""
    logical = _fold_hyphen_wrapped_lines(lines)
    for i, line in enumerate(logical):
        match = find_app_store_price_reference(line)
        point_of_exempt = False
        if match is not None:
            # Preserve the multi-word "Point of" + "sale" exemption when line-wrapped,
            # without letting an earlier line's leading "sale" leak into this check.
            if i > 0:
                prev_norm = _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFKC", logical[i - 1])).strip()
                cur_norm = _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFKC", line)).strip()
                if _POINT_OF_END_RE.search(prev_norm) and _SALE_START_RE.match(cur_norm):
                    ctx_match = find_app_store_price_reference(f"Point of {line}")
                    if ctx_match is None:
                        point_of_exempt = True
                    else:
                        return ctx_match, _truncate_snippet(line)
            if not point_of_exempt:
                return match, _truncate_snippet(line)
        if i + 1 < len(logical) and find_app_store_price_reference(logical[i + 1]) is None:
            pair = f"{line} {logical[i + 1]}"
            check_pair = f"Point of {pair}" if point_of_exempt else pair
            pair_match = find_app_store_price_reference(check_pair)
            if pair_match is not None:
                return pair_match, _truncate_snippet(pair)
    return None


def _ensure_vision_helper_binary() -> Path | None:
    """Compile the macOS Vision helper once per process in a private 0700 temp dir."""
    global _VISION_HELPER_DIR, _VISION_HELPER_BIN, _VISION_COMPILE_ERROR
    with _VISION_HELPER_LOCK:
        if _VISION_HELPER_BIN is not None and _VISION_HELPER_BIN.is_file():
            return _VISION_HELPER_BIN
        if _VISION_COMPILE_ERROR is not None:
            return None
        swiftc = shutil.which("swiftc")
        if not swiftc:
            return None
        tmp_dir = Path(tempfile.mkdtemp(prefix="store-listing-vision-ocr-"))
        atexit.register(shutil.rmtree, tmp_dir, True)
        src_path = tmp_dir / "vision_ocr.swift"
        bin_path = tmp_dir / "vision_ocr"
        mod_cache = tmp_dir / "module-cache"
        mod_cache.mkdir(mode=0o700, exist_ok=True)
        src_path.write_text(_VISION_OCR_SWIFT_SOURCE, encoding="utf-8")
        try:
            res = subprocess.run(
                [
                    swiftc,
                    "-O",
                    "-module-cache-path",
                    str(mod_cache),
                    str(src_path),
                    "-o",
                    str(bin_path),
                ],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=60.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            _VISION_COMPILE_ERROR = str(exc)
            return None
        if res.returncode != 0 or not bin_path.is_file():
            detail = (res.stderr or res.stdout).strip().splitlines()[:2]
            _VISION_COMPILE_ERROR = "; ".join(detail) or f"exit {res.returncode}"
            return None
        _VISION_HELPER_DIR = tmp_dir
        _VISION_HELPER_BIN = bin_path
        return bin_path


def _run_apple_vision_ocr(
    targets: Sequence[tuple[str, Path]],
    *,
    labels: dict[tuple[str, Path], str] | None = None,
) -> tuple[dict[tuple[str, Path], list[str]], list[str]]:
    if sys.platform != "darwin":
        raise ScreenshotOcrUnavailableError("Apple Vision OCR is only available on macOS")
    helper_bin = _ensure_vision_helper_binary()
    if helper_bin is None and _VISION_COMPILE_ERROR is not None:
        raise ScreenshotOcrUnavailableError(
            f"macOS Vision OCR compiler failed ({_VISION_COMPILE_ERROR})"
        )
    swift_bin = None if helper_bin is not None else shutil.which("swift")
    if helper_bin is None and swift_bin is None:
        raise ScreenshotOcrUnavailableError("macOS Swift toolchain not available for Vision OCR")

    resolved_pairs = [(loc, path, str(path.resolve())) for loc, path in targets]
    manifest = [{"locale": loc, "path": resolved} for loc, _path, resolved in resolved_pairs]
    timeout_s = min(300.0, max(60.0, 10.0 * len(targets)))

    with tempfile.TemporaryDirectory(prefix="store-listing-ocr-run-") as td:
        td_path = Path(td)
        in_file = td_path / "input.json"
        in_file.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        if helper_bin is not None:
            cmd = [str(helper_bin), str(in_file)]
        else:
            assert swift_bin is not None
            swift_file = td_path / "vision_ocr.swift"
            mod_cache = td_path / "module-cache"
            mod_cache.mkdir(mode=0o700, exist_ok=True)
            swift_file.write_text(_VISION_OCR_SWIFT_SOURCE, encoding="utf-8")
            cmd = [swift_bin, "-module-cache-path", str(mod_cache), str(swift_file), str(in_file)]
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ScreenshotOcrError(
                f"macOS Vision OCR timed out after {timeout_s:.0f}s for {len(targets)} image(s)"
            ) from None
        except OSError as exc:
            raise ScreenshotOcrUnavailableError(f"Could not launch macOS Vision OCR: {exc}") from None

    if res.returncode != 0:
        detail = _truncate_snippet(res.stderr or res.stdout)
        raise ScreenshotOcrUnavailableError(
            f"macOS Vision OCR failed (exit {res.returncode}): {detail or 'no output'}"
        )

    try:
        parsed = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise ScreenshotOcrError(f"Malformed JSON from macOS Vision OCR: {exc}") from None
    if not isinstance(parsed, list):
        raise ScreenshotOcrError("Expected JSON list from macOS Vision OCR")

    by_index: dict[int, dict[str, object]] = {}
    for entry in parsed:
        if isinstance(entry, dict) and type(entry.get("index")) is int:
            by_index[entry["index"]] = entry

    texts: dict[tuple[str, Path], list[str]] = {}
    ocr_failures: list[tuple[tuple[str, Path], str]] = []
    for idx, (loc, orig_path, _resolved) in enumerate(resolved_pairs):
        entry = by_index.get(idx)
        if entry is None:
            raise ScreenshotOcrError(f"macOS Vision OCR omitted result for {orig_path}")
        decode_err = entry.get("decodeError")
        if isinstance(decode_err, str) and decode_err:
            raise ScreenshotOcrError(f"macOS Vision OCR could not decode {orig_path}: {decode_err}")
        ocr_err = entry.get("ocrError")
        if isinstance(ocr_err, str) and ocr_err:
            ocr_failures.append(((loc, orig_path), ocr_err))
            continue
        raw_lines = entry.get("lines")
        if not isinstance(raw_lines, list) or not all(isinstance(line, str) for line in raw_lines):
            raise ScreenshotOcrError(f"Malformed OCR lines from macOS Vision OCR for {orig_path}")
        texts[(loc, orig_path)] = list(raw_lines)

    if ocr_failures and not texts:
        sample = _truncate_snippet(ocr_failures[0][1])
        raise ScreenshotOcrUnavailableError(
            f"macOS Vision OCR unavailable ({sample}); ensure Vision services are accessible"
        )
    warnings: list[str] = []
    for key, err in ocr_failures:
        _loc, path = key
        display = (labels or {}).get(key) or f"{path.parent.name}/{path.name}"
        warnings.append(
            f"WARNING: App Store Guideline 2.3.7 screenshot OCR failed on [{display}] ({_truncate_snippet(err)})"
        )
    return texts, warnings


def _tesseract_installed_langs(tesseract_bin: str) -> set[str]:
    try:
        res = subprocess.run(
            [tesseract_bin, "--list-langs"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ScreenshotOcrUnavailableError(f"Could not query tesseract languages: {exc}") from None
    if res.returncode != 0:
        detail = _truncate_snippet(res.stderr or res.stdout)
        raise ScreenshotOcrUnavailableError(
            f"tesseract --list-langs failed (exit {res.returncode}): {detail}"
        )
    langs: set[str] = set()
    for line in (res.stdout + "\n" + res.stderr).splitlines():
        token = line.strip()
        if not token or token.lower().startswith("list of available languages"):
            continue
        if _TESSERACT_LANG_TOKEN_RE.fullmatch(token):
            langs.add(token)
    return langs


def _run_tesseract_ocr(
    targets: Sequence[tuple[str, Path]],
) -> tuple[dict[tuple[str, Path], list[str]], list[str]]:
    tesseract_bin = shutil.which("tesseract")
    if not tesseract_bin:
        raise ScreenshotOcrUnavailableError("tesseract not found on PATH")
    installed = _tesseract_installed_langs(tesseract_bin)

    scannable: list[tuple[str, Path, str]] = []
    missing_by_locale: dict[str, str] = {}
    for loc, path in targets:
        req_lang = _TESSERACT_LOCALE_LANGS.get(loc, "eng")
        if req_lang not in installed:
            missing_by_locale[loc] = req_lang
            continue
        lang_arg = f"{req_lang}+eng" if req_lang != "eng" and "eng" in installed else req_lang
        scannable.append((loc, path, lang_arg))

    if not scannable:
        needed = ", ".join(f"{loc} ({pack})" for loc, pack in sorted(missing_by_locale.items()))
        raise ScreenshotOcrUnavailableError(
            f"tesseract is missing required language pack(s): {needed}"
        )

    def ocr_one(item: tuple[str, Path, str]) -> tuple[tuple[str, Path], list[str]]:
        loc, path, lang_arg = item
        try:
            res = subprocess.run(
                [tesseract_bin, str(path.resolve()), "stdout", "-l", lang_arg],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=30.0,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ScreenshotOcrError(f"tesseract timed out on {path}") from None
        except OSError as exc:
            raise ScreenshotOcrError(f"Could not run tesseract on {path}: {exc}") from None
        if res.returncode != 0:
            detail = _truncate_snippet(res.stderr or res.stdout)
            raise ScreenshotOcrError(
                f"tesseract failed on {path} (exit {res.returncode}): {detail}"
            )
        return (loc, path), [line.strip() for line in res.stdout.splitlines() if line.strip()]

    texts: dict[tuple[str, Path], list[str]] = {}
    with ThreadPoolExecutor(max_workers=min(4, len(scannable))) as pool:
        for key, lines in pool.map(ocr_one, scannable):
            texts[key] = lines

    warnings: list[str] = []
    if missing_by_locale:
        needed = ", ".join(f"{loc} ({pack})" for loc, pack in sorted(missing_by_locale.items()))
        warnings.append(
            "WARNING: App Store Guideline 2.3.7 screenshot OCR skipped locale(s) "
            f"{needed} because tesseract traineddata is not installed; manually inspect "
            "those screenshots for price, free (無料/Free/免费/免費), or discount text"
        )
    return texts, warnings


def scan_app_store_screenshots(
    targets: Sequence[tuple[str, str, Path]],
    *,
    mode: str = "auto",
    extractor: ScreenshotOcrExtractor | None = None,
) -> ScreenshotOcrScanResult:
    """OCR App Store screenshots and detect Guideline 2.3.7 price/free/discount text.

    Each target is (locale_key, display_label, image_path).
    Modes:
      - 'auto': scan when macOS Vision or tesseract is available; warn if unavailable/partial.
      - 'require': fail closed with ScreenshotOcrUnavailableError if any screenshot cannot be scanned.
      - 'warn': same scan as 'auto', leaving callers to report violations as warnings.
      - 'off': skip screenshot OCR.
    """
    if mode not in SCREENSHOT_OCR_MODES:
        raise ValueError(f"Invalid screenshot OCR mode {mode!r}; expected one of {SCREENSHOT_OCR_MODES}")
    if mode == "off" or not targets:
        return ScreenshotOcrScanResult(backend=None, scanned_count=0)

    # Deduplicate by (locale, path) in order so each locale+image pair is OCR'd at most once.
    ordered_pairs: list[tuple[str, Path]] = []
    seen_pairs: set[tuple[str, Path]] = set()
    labels_by_pair: dict[tuple[str, Path], str] = {}
    for loc, label, path in targets:
        pair = (loc, path)
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            ordered_pairs.append(pair)
            labels_by_pair[pair] = label

    backend: str | None = None
    texts: dict[tuple[str, Path], list[str]] = {}
    warnings: list[str] = []

    if extractor is not None:
        backend = "custom"
        raw_texts = extractor(ordered_pairs)
        for loc, path in ordered_pairs:
            if path not in raw_texts:
                raise ScreenshotOcrError(f"Custom screenshot OCR extractor omitted {path}")
            lines = raw_texts[path]
            if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
                raise ScreenshotOcrError(f"Custom screenshot OCR extractor returned invalid lines for {path}")
            texts[(loc, path)] = lines
    else:
        unavailable_reasons: list[str] = []
        if sys.platform == "darwin":
            try:
                texts, warnings = _run_apple_vision_ocr(ordered_pairs, labels=labels_by_pair)
                backend = "apple-vision"
            except ScreenshotOcrUnavailableError as exc:
                unavailable_reasons.append(str(exc))
        if backend is None:
            try:
                texts, warnings = _run_tesseract_ocr(ordered_pairs)
                backend = "tesseract"
            except ScreenshotOcrUnavailableError as exc:
                unavailable_reasons.append(str(exc))

        if backend is None:
            reason = "; ".join(unavailable_reasons) or "no OCR backend available"
            if mode == "require":
                raise ScreenshotOcrUnavailableError(
                    f"App Store Guideline 2.3.7 screenshot OCR required but unavailable: {reason}"
                )
            return ScreenshotOcrScanResult(
                backend=None,
                scanned_count=0,
                warnings=(
                    "WARNING: App Store Guideline 2.3.7 screenshot OCR skipped "
                    f"({reason}); manually inspect App Store screenshots for price, "
                    "free (無料/Free/免费/免費), or discount text in both captions and in-app UI",
                ),
            )

        if mode == "require" and warnings:
            raise ScreenshotOcrUnavailableError(
                "App Store Guideline 2.3.7 screenshot OCR required full coverage: "
                + "; ".join(warnings)
            )

    violations: list[ScreenshotOcrViolation] = []
    for loc, label, path in targets:
        pair = (loc, path)
        if pair not in texts:
            continue
        hit = scan_ocr_lines_for_price_reference(texts[pair])
        if hit is not None:
            match, snippet = hit
            violations.append(
                ScreenshotOcrViolation(
                    path=path,
                    locale=loc,
                    label=label,
                    match=match,
                    line=snippet,
                )
            )

    return ScreenshotOcrScanResult(
        backend=backend,
        scanned_count=len(texts),
        violations=tuple(violations),
        warnings=tuple(warnings),
    )
