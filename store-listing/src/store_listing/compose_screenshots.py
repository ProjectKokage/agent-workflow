#!/usr/bin/env python3
"""Compose framed, captioned store screenshots, Google Play feature graphics,
an overview contact sheet, and store upload ZIP bundles for any release.

Inputs inside --bundle-dir:
  - captions.json: {"slots": [...], "captions": {...}, and optionally
    "wordmarks", "feature_captions" and "feature_cards"}
  - raw/{iphone (or iphone63),ipad,android}/{ja,en,zhs,zht}_<slot>.png

Outputs inside --bundle-dir:
  - final/{iphone63,ipad,android}-{ja,en,zhs,zht}/<slot>.png
  - final/feature-graphic/{ja,en,zhs,zht}.png
  - upload/App Store/... and upload/Google Play/...
  - overview.png
  - <archivePrefix>-app-store-screenshots.zip
  - <archivePrefix>-google-play-screenshots.zip

The app's look comes from the "compose" object in its
store/listing_rules.json: colours, fonts, the icon, the wordmark used when
captions.json names none, the archive prefix, the screenshot proportions, and
the feature graphic and overview layouts. Relative paths there are resolved
from the repository root; absolute paths are used as given.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import tempfile
import shutil
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageFilter, ImageFont

if __package__:
    from .app_store_policy import (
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
        SCREENSHOT_OCR_MODES,
        ScreenshotOcrError,
        ScreenshotOcrExtractor,
        ScreenshotOcrUnavailableError,
        find_app_store_price_reference,
        join_caption_lines,
        scan_app_store_screenshots,
    )

Color = tuple[int, int, int]
# A font file, or a font file and its face index inside a collection (.ttc).
FontRef = str | tuple[str, int]

COLOR_KEYS = ("top", "bottom", "text", "frame", "accent", "overviewBackground", "overviewLabel")
DEFAULT_COLORS: dict[str, Color] = {
    "top": (40, 40, 44),
    "bottom": (18, 18, 20),
    "text": (240, 240, 240),
    "frame": (170, 170, 176),
    "accent": (200, 200, 206),
}

DEVICE_CONFIG: dict[str, tuple[tuple[int, int], str, str]] = {
    "iphone": ((1206, 2622), "iphone63", "App Store/iPhone 6.3 inch"),
    "ipad": ((2064, 2752), "ipad", "App Store/iPad 13 inch"),
    "android": ((1080, 1920), "android", "Google Play/Phone"),
}
# Raw capture folders that may stand in for raw/<device>/ when it is absent.
RAW_DEVICE_ALIASES = {"iphone": ("iphone63",)}

LOCALE_KEYS = ("ja", "en", "zhs", "zht")
LOCALE_FOLDER_NAMES = {
    "ja": "Japanese",
    "en": "English",
    "zhs": "Chinese (Simplified)",
    "zht": "Chinese (Traditional)",
}

# Default scene crop on a 2064x2752 iPad capture; apps set featureSceneBox.
FEATURE_SCENE_BOX = (120, 420, 1300, 1440)
FEATURE_SIZE = (1024, 500)
FONT_KEYS = ("ja", "en", "zhs", "zht", "fallback", "wordmark")
FEATURE_GRAPHIC_LAYOUTS = ("scene", "cards")
OVERVIEW_LAYOUTS = ("grid", "rows")
SLOT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
CAPTIONS_KEYS = {"slots", "captions", "wordmarks", "feature_captions", "feature_cards", "slug"}
LISTING_RULES_SCHEMA_VERSION = 1
LISTING_RULES_TOP_KEYS = {
    "schemaVersion",
    "locales",
    "marketingPathPrefixes",
    "retiredTerms",
    "prohibitedPhrases",
    "playForbiddenTerms",
    "forbiddenPatterns",
    "copyrightHolder",
    "compose",
}

# Fonts tried after the app's own fonts, mainly for Linux machines.
LINUX_FONTS: dict[str, tuple[tuple[str, tuple[int, ...]], ...]] = {
    "latin": (
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", (0,)),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", (0,)),
        ("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", (0,)),
    ),
    "cjk": (
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", ()),
        ("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc", ()),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", ()),
    ),
}
# Noto Sans CJK collection faces: 0 JP, 2 SC, 3 TC.
NOTO_CJK_FACE = {"ja": 0, "zhs": 2, "zht": 3}
LAST_RESORT_FONTS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


@dataclass(frozen=True)
class ScreenshotLayout:
    """Proportions of a framed screenshot, as fractions of the canvas.

    caption_size and corner_radius hold (phone, tablet) values; corner_radius
    is a fraction of the capture's width and line_spacing of the caption size.
    """

    caption_size: tuple[float, float] = (0.068, 0.052)
    caption_width: float = 0.9
    caption_top: float = 0.05
    line_spacing: float = 0.32
    shot_gap: float = 0.035
    bottom_margin: float = 0.0
    shot_width: float = 0.82
    corner_radius: tuple[float, float] = (0.075, 0.038)
    border: float = 0.006
    shadow_alpha: int = 140
    center_shot: bool = False

    @classmethod
    def from_json(cls, data: Any, fail: Any) -> ScreenshotLayout:
        fractions = {
            "captionWidth": "caption_width",
            "captionTop": "caption_top",
            "lineSpacing": "line_spacing",
            "shotGap": "shot_gap",
            "bottomMargin": "bottom_margin",
            "shotWidth": "shot_width",
            "border": "border",
        }
        pairs = {"captionSize": "caption_size", "cornerRadius": "corner_radius"}
        if not isinstance(data, dict):
            raise fail("screenshot must be an object")
        unknown = sorted(set(data) - set(fractions) - set(pairs) - {"shadowAlpha", "centerShot"})
        if unknown:
            raise fail(f"unknown screenshot keys {unknown}")

        def fraction(key: str, value: Any) -> float:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                raise fail(f"screenshot.{key} must be a number from 0 to 1")
            return value

        values: dict[str, Any] = {}
        for key, attr in fractions.items():
            if key in data:
                values[attr] = fraction(key, data[key])
        for key, attr in pairs.items():
            if key in data:
                pair = data[key]
                if not isinstance(pair, dict) or set(pair) != {"phone", "tablet"}:
                    raise fail(f"screenshot.{key} takes 'phone' and 'tablet'")
                values[attr] = (fraction(key, pair["phone"]), fraction(key, pair["tablet"]))
        if "shadowAlpha" in data:
            alpha = data["shadowAlpha"]
            if isinstance(alpha, bool) or not isinstance(alpha, int) or not 0 <= alpha <= 255:
                raise fail("screenshot.shadowAlpha must be an integer from 0 to 255")
            values["shadow_alpha"] = alpha
        if "centerShot" in data:
            if not isinstance(data["centerShot"], bool):
                raise fail("screenshot.centerShot must be true or false")
            values["center_shot"] = data["centerShot"]
        layout = cls(**values)
        if not (layout.caption_size[0] > 0 and layout.caption_size[1] > 0
                and layout.caption_width > 0 and layout.shot_width > 0):
            raise fail("screenshot captionSize, captionWidth and shotWidth must be above 0")
        return layout


def _parse_font_ref(value: Any) -> FontRef | None:
    if isinstance(value, str) and value:
        return value
    if (isinstance(value, dict) and set(value) <= {"path", "index"}
            and isinstance(value.get("path"), str) and value["path"]
            and not isinstance(value.get("index", 0), bool)
            and isinstance(value.get("index", 0), int) and value.get("index", 0) >= 0):
        return (value["path"], value.get("index", 0))
    return None


@dataclass(frozen=True)
class ComposeStyle:
    colors: dict[str, Color] = field(default_factory=lambda: dict(DEFAULT_COLORS))
    fonts: dict[str, FontRef] = field(default_factory=dict)
    preferred_fonts: dict[str, FontRef] = field(default_factory=dict)
    icon: str | None = None
    archive_prefix: str = "store"
    default_wordmark: str = ""
    feature_scene_box: tuple[int, int, int, int] = FEATURE_SCENE_BOX
    screenshot: ScreenshotLayout = ScreenshotLayout()
    feature_graphic_layout: str = "scene"
    overview_layout: str = "grid"

    @classmethod
    def load(cls, repo_root: Path) -> ComposeStyle:
        path = repo_root / "store" / "listing_rules.json"
        if not path.is_file():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ValueError(f"Malformed JSON in {path}: {e}") from None
        if not isinstance(data, dict):
            raise ValueError(f"Invalid {path}: expected a JSON object")
        if (type(data.get("schemaVersion")) is not int
                or data["schemaVersion"] != LISTING_RULES_SCHEMA_VERSION):
            raise ValueError(
                f"Invalid {path}: schemaVersion must be {LISTING_RULES_SCHEMA_VERSION}"
            )
        unknown_top = sorted(set(data) - LISTING_RULES_TOP_KEYS)
        if unknown_top:
            raise ValueError(f"Invalid {path}: unknown keys {unknown_top}")
        return cls.from_json(data.get("compose", {}), source=str(path))

    @classmethod
    def from_json(cls, data: Any, *, source: str = "compose style") -> ComposeStyle:
        def fail(detail: str) -> ValueError:
            return ValueError(f"Invalid compose in {source}: {detail}")

        if not isinstance(data, dict):
            raise fail("expected a JSON object")
        unknown = sorted(set(data) - {"colors", "fonts", "preferredFonts", "icon", "archivePrefix",
                                      "defaultWordmark", "featureSceneBox", "screenshot",
                                      "featureGraphicLayout", "overviewLayout"})
        if unknown:
            raise fail(f"unknown keys {unknown}")
        colors = dict(DEFAULT_COLORS)
        raw_colors = data.get("colors", {})
        if not isinstance(raw_colors, dict):
            raise fail("colors must be a JSON object")
        for key, value in raw_colors.items():
            if key not in COLOR_KEYS or not (isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)):
                raise fail(f"colors take {list(COLOR_KEYS)} as #rrggbb")
            colors[key] = tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))  # type: ignore[assignment]

        def font_map(key: str, allowed: tuple[str, ...]) -> dict[str, FontRef]:
            raw = data.get(key, {})
            if not isinstance(raw, dict) or not all(k in allowed for k in raw):
                raise fail(f"{key} map {list(allowed)} to fonts")
            parsed = {k: _parse_font_ref(v) for k, v in raw.items()}
            if not all(parsed.values()):
                raise fail(f"{key} values are paths or {{\"path\": ..., \"index\": N}}")
            return parsed  # type: ignore[return-value]

        fonts = font_map("fonts", FONT_KEYS)
        preferred_fonts = font_map("preferredFonts", LOCALE_KEYS)
        icon = data.get("icon")
        if icon is not None and (not isinstance(icon, str) or not icon):
            raise fail("icon must be a path")
        prefix = data.get("archivePrefix", "store")
        if not isinstance(prefix, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", prefix):
            raise fail("archivePrefix must be lowercase letters, digits and hyphens")
        wordmark = data.get("defaultWordmark", "")
        if not isinstance(wordmark, str):
            raise fail("defaultWordmark must be a string")
        box = data.get("featureSceneBox", list(FEATURE_SCENE_BOX))
        if (not isinstance(box, list) or len(box) != 4
                or not all(not isinstance(v, bool) and isinstance(v, int) and v >= 0 for v in box)
                or box[0] >= box[2] or box[1] >= box[3] or box[2] > 2064 or box[3] > 2752):
            raise fail("featureSceneBox is [left, top, right, bottom] inside 2064x2752")
        screenshot = ScreenshotLayout.from_json(data.get("screenshot", {}), fail)
        feature_layout = data.get("featureGraphicLayout", "scene")
        if feature_layout not in FEATURE_GRAPHIC_LAYOUTS:
            raise fail(f"featureGraphicLayout is one of {list(FEATURE_GRAPHIC_LAYOUTS)}")
        overview_layout = data.get("overviewLayout", "grid")
        if overview_layout not in OVERVIEW_LAYOUTS:
            raise fail(f"overviewLayout is one of {list(OVERVIEW_LAYOUTS)}")
        return cls(colors=colors, fonts=fonts, preferred_fonts=preferred_fonts, icon=icon,
                   archive_prefix=prefix, default_wordmark=wordmark,
                   feature_scene_box=tuple(box),  # type: ignore[arg-type]
                   screenshot=screenshot, feature_graphic_layout=feature_layout,
                   overview_layout=overview_layout)


def default_repo_root() -> Path:
    return Path.cwd()


def _find_pingfang_ttc() -> str | None:
    matches = sorted(
        glob.glob(
            "/System/Library/AssetsV2/com_apple_MobileAsset_Font*/**/PingFang.ttc",
            recursive=True,
        )
    )
    return matches[-1] if matches else None


def _try_truetype(path: str, index: int = 0) -> tuple[str, int] | None:
    if not Path(path).is_file():
        return None
    try:
        ImageFont.truetype(path, 24, index=index)
        return path, index
    except OSError:
        return None


def _validate_env_font(env_font: str, env_index: str | None, var_name: str) -> tuple[str, int]:
    """A font named in the environment must load, or composing stops."""
    try:
        index = int(env_index or "0")
    except ValueError:
        raise ValueError(f"Invalid font index for {var_name}: {env_index!r}") from None
    if index < 0:
        raise ValueError(f"Negative font index for {var_name}: {index}")
    found = _try_truetype(env_font, index)
    if found is None:
        raise FileNotFoundError(f"Configured {var_name} cannot be loaded: {env_font!r} (index={index})")
    return found


def _font_file(ref: FontRef | None, repo_root: Path) -> tuple[str, int] | None:
    """A configured font (relative to repo_root, or absolute) that loads on this machine."""
    if ref is None:
        return None
    rel, index = (ref, 0) if isinstance(ref, str) else ref
    return _try_truetype(str(repo_root / rel), index)


def _load_font(font_path: str | None, size: int, index: int = 0) -> ImageFont.FreeTypeFont:
    """The font at size px; None is Pillow's built-in font (--allow-fallback-font)."""
    if font_path is None:
        return ImageFont.load_default(size=size)  # type: ignore[return-value]
    return ImageFont.truetype(font_path, size, index=index)


def _linux_font(locale: str) -> tuple[str, int] | None:
    if locale == "en":
        candidates = LINUX_FONTS["latin"]
    else:
        face = NOTO_CJK_FACE[locale]
        candidates = tuple((path, tuple(dict.fromkeys((face, 0)))) for path, _ in LINUX_FONTS["cjk"])
    for path, indexes in candidates:
        for index in indexes:
            found = _try_truetype(path, index)
            if found:
                return found
    return None


def resolve_caption_font(
    locale: str,
    repo_root: Path,
    style: ComposeStyle = ComposeStyle(),
    *,
    allow_fallback_font: bool = False,
) -> tuple[str | None, int]:
    """Environment override, the app's preferred font, the system font, then the app's fonts.

    With allow_fallback_font a missing font falls back to DejaVu Sans or
    Pillow's built-in font (returned as None) instead of stopping.
    """
    locale_var = f"CAPTION_FONT_{locale.upper()}"
    if os.environ.get(locale_var):
        return _validate_env_font(
            os.environ[locale_var],
            os.environ.get(f"CAPTION_FONT_INDEX_{locale.upper()}"),
            locale_var,
        )
    if os.environ.get("CAPTION_FONT"):
        return _validate_env_font(
            os.environ["CAPTION_FONT"],
            os.environ.get("CAPTION_FONT_INDEX"),
            "CAPTION_FONT",
        )

    preferred = _font_file(style.preferred_fonts.get(locale), repo_root)
    if preferred:
        return preferred

    if locale in ("zhs", "zht"):
        pingfang = _find_pingfang_ttc()
        if pingfang:
            idx = 11 if locale == "zhs" else 10
            try:
                ImageFont.truetype(pingfang, 24, index=idx)
                return pingfang, idx
            except OSError:
                pass
        app_font = _font_file(style.fonts.get(locale), repo_root)
        if app_font:
            return app_font

    hiragino = _try_truetype("/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc", 0)
    if hiragino:
        return hiragino

    for key in (locale, "fallback"):
        app_font = _font_file(style.fonts.get(key), repo_root)
        if app_font:
            return app_font

    system_font = _linux_font(locale)
    if system_font:
        return system_font

    if allow_fallback_font:
        for candidate in LAST_RESORT_FONTS:
            found = _try_truetype(candidate)
            if found:
                return found
        return None, 0

    raise FileNotFoundError(
        f"No suitable caption font found for locale '{locale}'; set CAPTION_FONT_{locale.upper()}, "
        "compose.fonts in store/listing_rules.json, or pass --allow-fallback-font."
    )


def resolve_wordmark_font(
    repo_root: Path,
    style: ComposeStyle = ComposeStyle(),
    *,
    allow_fallback_font: bool = False,
) -> tuple[str | None, int]:
    env_font = os.environ.get("WORDMARK_FONT")
    if env_font:
        return _validate_env_font(env_font, os.environ.get("WORDMARK_FONT_INDEX"), "WORDMARK_FONT")
    app_font = _font_file(style.fonts.get("wordmark"), repo_root)
    if app_font:
        return app_font
    return resolve_caption_font("ja", repo_root, style, allow_fallback_font=allow_fallback_font)


def _vertical_gradient(w: int, h: int, top: Color, bottom: Color) -> Image.Image:
    strip = Image.new("RGB", (1, h))
    px = strip.load()
    denom = max(1, h - 1)
    for y in range(h):
        t = y / denom
        px[0, y] = tuple(
            round(a + (b - a) * t) for a, b in zip(top, bottom)
        )
    return strip.resize((w, h), Image.BILINEAR)


def _rounded_rgba(img: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, img.width - 1, img.height - 1), radius, fill=255
    )
    out = img.convert("RGBA")
    out.putalpha(mask)
    return out


def _clean_ipad_resize_handle(raw: Image.Image) -> Image.Image:
    """Paint over the iPadOS window-resize corner handle when present on 2064x2752 captures."""
    if raw.size != (2064, 2752):
        return raw
    cleaned = raw.copy()
    bg = cleaned.getpixel((1995, 2748))
    ImageDraw.Draw(cleaned).rectangle((2000, 2688, 2063, 2751), fill=bg)
    return cleaned


def compose_screenshot(
    *,
    raw_path: Path,
    out_path: Path,
    canvas_size: tuple[int, int],
    lines: list[str],
    font_path: str | None,
    font_index: int = 0,
    clean_ipad_handle: bool = False,
    style: ComposeStyle = ComposeStyle(),
) -> None:
    w, h = canvas_size
    colors = style.colors
    layout = style.screenshot
    canvas = _vertical_gradient(w, h, colors["top"], colors["bottom"]).convert("RGBA")
    draw = ImageDraw.Draw(canvas)

    is_phone = w < h * 0.6
    device = 0 if is_phone else 1
    font_px = round(w * layout.caption_size[device])
    font = _load_font(font_path, font_px, index=font_index)
    while (
        font_px > 12
        and lines
        and max(draw.textlength(line, font=font) for line in lines) > w * layout.caption_width
    ):
        font_px -= 2
        font = _load_font(font_path, font_px, index=font_index)

    line_gap = round(font_px * layout.line_spacing)
    y = round(h * layout.caption_top)
    for line in lines:
        box = draw.textbbox((0, 0), line, font=font)
        draw.text(
            ((w - (box[2] - box[0])) / 2 - box[0], y - box[1]),
            line,
            font=font,
            fill=colors["text"],
        )
        y += (box[3] - box[1]) + line_gap
    caption_bottom = y

    with Image.open(raw_path) as opened:
        raw = opened.convert("RGB")
    if clean_ipad_handle:
        raw = _clean_ipad_resize_handle(raw)

    margin_top = caption_bottom + round(h * layout.shot_gap)
    avail_h = max(1, h - margin_top - round(h * layout.bottom_margin))
    scale = min(w * layout.shot_width / raw.width, avail_h / raw.height)
    shot = raw.resize(
        (max(1, round(raw.width * scale)), max(1, round(raw.height * scale))),
        Image.LANCZOS,
    )
    radius = round(shot.width * layout.corner_radius[device])
    border = max(4, round(w * layout.border))
    x = (w - shot.width) // 2
    top = margin_top + ((avail_h - shot.height) // 2 if layout.center_shot else 0)

    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (
            x - border,
            top - border,
            x + shot.width + border,
            top + shot.height + border,
        ),
        radius + border,
        fill=(0, 0, 0, layout.shadow_alpha),
    )
    canvas = Image.alpha_composite(
        canvas, shadow.filter(ImageFilter.GaussianBlur(w * 0.02))
    )
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        (
            x - border,
            top - border,
            x + shot.width + border,
            top + shot.height + border,
        ),
        radius + border,
        fill=colors["frame"],
    )
    canvas.alpha_composite(_rounded_rgba(shot, radius), (x, top))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(out_path, optimize=True)


def compose_feature_graphic(
    *,
    raw_ipad_path: Path,
    icon_path: Path,
    out_path: Path,
    wordmark: str,
    lines: list[str],
    caption_font_path: str | None,
    caption_font_index: int,
    wordmark_font_path: str | None,
    wordmark_font_index: int = 0,
    style: ComposeStyle = ComposeStyle(),
) -> None:
    """The "scene" layout: icon, wordmark and caption beside a crop of an iPad capture."""
    ss = 2
    w, h = FEATURE_SIZE[0] * ss, FEATURE_SIZE[1] * ss
    colors = style.colors
    scene_box = style.feature_scene_box
    canvas = _vertical_gradient(w, h, colors["top"], colors["bottom"])

    with Image.open(raw_ipad_path) as opened_raw:
        raw_img = opened_raw.convert("RGB")
    if raw_img.size == (2064, 2752):
        crop_box = scene_box
    else:
        sx_ratio = raw_img.width / 2064
        sy_ratio = raw_img.height / 2752
        crop_box = (
            round(scene_box[0] * sx_ratio),
            round(scene_box[1] * sy_ratio),
            round(scene_box[2] * sx_ratio),
            round(scene_box[3] * sy_ratio),
        )
    scene = raw_img.crop(crop_box)
    scale = h / max(1, scene.height)
    scene = scene.resize((max(1, round(scene.width * scale)), h), Image.LANCZOS)
    sx = w - scene.width
    fade_w = max(1, round(scene.width * 0.3))
    mask = Image.new("L", scene.size, 255)
    mpx = mask.load()
    for x in range(fade_w):
        t = x / fade_w
        alpha = round(255 * (t * t * (3 - 2 * t)) ** 1.5)
        for y in range(h):
            mpx[x, y] = alpha
    canvas.paste(scene, (sx, 0), mask)

    draw = ImageDraw.Draw(canvas)
    left = round(w * 0.066)
    text_w = max(1, sx + round(fade_w * 0.55) - left)

    icon_px = round(h * 0.2)
    name_px = round(h * 0.18)
    name_font = _load_font(wordmark_font_path, name_px, index=wordmark_font_index)
    cap_px = round(h * 0.084)
    cap_font = _load_font(caption_font_path, cap_px, index=caption_font_index)
    while (
        cap_px > 12
        and lines
        and max(draw.textlength(s, font=cap_font) for s in lines) > text_w
    ):
        cap_px -= 2
        cap_font = _load_font(caption_font_path, cap_px, index=caption_font_index)
    cap_gap = round(cap_px * 0.42)

    name_box = draw.textbbox((0, 0), wordmark, font=name_font, stroke_width=ss)
    name_h = name_box[3] - name_box[1]
    row_h = max(icon_px, name_h)
    gap = round(h * 0.075)
    cap_h = len(lines) * cap_px + max(0, len(lines) - 1) * cap_gap
    y = (h - (row_h + gap + cap_h)) // 2

    with Image.open(icon_path) as opened_icon:
        icon = opened_icon.convert("RGB").resize((icon_px, icon_px), Image.LANCZOS)
    imask = Image.new("L", icon.size, 0)
    ImageDraw.Draw(imask).rounded_rectangle(
        (0, 0, icon_px - 1, icon_px - 1), round(icon_px * 0.24), fill=255
    )
    canvas.paste(icon, (left, y + (row_h - icon_px) // 2), imask)
    draw.text(
        (
            left + icon_px + round(h * 0.045) - name_box[0],
            y + (row_h - name_h) // 2 - name_box[1],
        ),
        wordmark,
        font=name_font,
        fill=colors["text"],
        stroke_width=ss,
        stroke_fill=colors["text"],
    )

    y += row_h + gap
    for line in lines:
        draw.text((left, y), line, font=cap_font, fill=colors["accent"], anchor="lt")
        y += cap_px + cap_gap

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.resize(FEATURE_SIZE, Image.LANCZOS).save(out_path, optimize=True)


def _rounded_card(shot: Image.Image, radius: int, border: int, border_color: Color) -> Image.Image:
    cw, ch = shot.width + 2 * border, shot.height + 2 * border
    card = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(card).rounded_rectangle(
        (0, 0, cw - 1, ch - 1), radius + border, fill=border_color
    )
    card.alpha_composite(_rounded_rgba(shot, radius), (border, border))
    return card


def _place_tilted(
    canvas: Image.Image, card: Image.Image, center: tuple[int, int], angle: float
) -> Image.Image:
    shadow_pad = 60
    padded = Image.new(
        "RGBA",
        (card.width + 2 * shadow_pad, card.height + 2 * shadow_pad),
        (0, 0, 0, 0),
    )
    shadow = Image.new("RGBA", padded.size, (0, 0, 0, 0))
    black = Image.new("RGBA", card.size, (0, 0, 0, 145))
    black.putalpha(card.getchannel("A").point(lambda a: round(a * 0.58)))
    shadow.alpha_composite(black, (shadow_pad, shadow_pad + 14))
    shadow = shadow.filter(ImageFilter.GaussianBlur(24))
    padded = Image.alpha_composite(shadow, padded)
    padded.alpha_composite(card, (shadow_pad, shadow_pad))
    rotated = padded.rotate(angle, resample=Image.BICUBIC, expand=True)
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    layer.alpha_composite(rotated, (center[0] - rotated.width // 2, center[1] - rotated.height // 2))
    return Image.alpha_composite(canvas, layer)


def compose_card_feature_graphic(
    *,
    card_paths: list[Path],
    icon_path: Path,
    out_path: Path,
    wordmark: str,
    lines: list[str],
    caption_font_path: str | None,
    caption_font_index: int,
    wordmark_font_path: str | None,
    wordmark_font_index: int = 0,
    style: ComposeStyle = ComposeStyle(),
) -> None:
    """The "cards" layout: icon, wordmark and caption beside one or two tilted phone captures."""
    ss = 2
    w, h = FEATURE_SIZE[0] * ss, FEATURE_SIZE[1] * ss
    colors = style.colors
    canvas = _vertical_gradient(w, h, colors["top"], colors["bottom"]).convert("RGBA")

    # The first card sits behind the second.
    placements: list[tuple[Path, int, tuple[int, int], float]] = []
    if len(card_paths) >= 2:
        placements = [
            (card_paths[0], round(w * 0.235), (round(w * 0.83), round(h * 0.56)), -7.5),
            (card_paths[1], round(w * 0.255), (round(w * 0.69), round(h * 0.54)), 4.0),
        ]
    elif len(card_paths) == 1:
        placements = [
            (card_paths[0], round(w * 0.255), (round(w * 0.75), round(h * 0.54)), 3.0),
        ]
    for path, target_w, center, angle in placements:
        with Image.open(path) as opened_card:
            src = opened_card.convert("RGB")
        scale = target_w / max(1, src.width)
        resized = src.resize((target_w, max(1, round(src.height * scale))), Image.LANCZOS)
        card = _rounded_card(resized, radius=round(target_w * 0.068), border=6,
                             border_color=colors["accent"])
        canvas = _place_tilted(canvas, card, center, angle)

    draw = ImageDraw.Draw(canvas)
    left = round(w * 0.062)
    text_max_w = round(w * 0.49)

    icon_px = round(h * 0.21)
    name_px = round(h * 0.165)
    name_font = _load_font(wordmark_font_path, name_px, index=wordmark_font_index)
    cap_px = round(h * 0.076)
    cap_font = _load_font(caption_font_path, cap_px, index=caption_font_index)
    while (
        cap_px > 16
        and lines
        and max(draw.textlength(s, font=cap_font) for s in lines) > text_max_w
    ):
        cap_px -= 2
        cap_font = _load_font(caption_font_path, cap_px, index=caption_font_index)
    cap_gap = round(cap_px * 0.38)

    name_box = draw.textbbox((0, 0), wordmark, font=name_font)
    name_h = name_box[3] - name_box[1]
    row_h = max(icon_px, name_h)
    gap = round(h * 0.072)
    cap_h = len(lines) * cap_px + max(0, len(lines) - 1) * cap_gap
    y = (h - (row_h + gap + cap_h)) // 2

    with Image.open(icon_path) as opened_icon:
        icon = opened_icon.convert("RGB").resize((icon_px, icon_px), Image.LANCZOS)
    icon_radius = round(icon_px * 0.22)
    imask = Image.new("L", (icon_px, icon_px), 0)
    ImageDraw.Draw(imask).rounded_rectangle(
        (0, 0, icon_px - 1, icon_px - 1), icon_radius, fill=255
    )
    icon_top = y + (row_h - icon_px) // 2
    outline = 3
    ImageDraw.Draw(canvas).rounded_rectangle(
        (left - outline, icon_top - outline, left + icon_px + outline - 1, icon_top + icon_px + outline - 1),
        icon_radius + outline,
        outline=(*colors["accent"], 130),
        width=outline,
    )
    canvas.paste(icon, (left, icon_top), imask)

    draw.text(
        (
            left + icon_px + round(h * 0.042) - name_box[0],
            y + (row_h - name_h) // 2 - name_box[1],
        ),
        wordmark,
        font=name_font,
        fill=colors["text"],
    )

    y += row_h + gap
    for line in lines:
        box = draw.textbbox((0, 0), line, font=cap_font)
        draw.text((left - box[0], y - box[1]), line, font=cap_font, fill=colors["accent"])
        y += (box[3] - box[1]) + cap_gap

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").resize(FEATURE_SIZE, Image.LANCZOS).save(out_path, optimize=True)


def _write_overview_contact_sheet(images: list[Path], out_path: Path, background: Color) -> None:
    """The "grid" overview: the English iPhone screenshots, five to a row."""
    if not images:
        return
    cols = min(5, len(images))
    rows = math.ceil(len(images) / cols)
    tile_w, tile_h = 241, 524
    pad = 12
    sheet_w = cols * tile_w + (cols + 1) * pad
    sheet_h = rows * tile_h + (rows + 1) * pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), background)
    for idx, img_path in enumerate(images):
        r, c = divmod(idx, cols)
        with Image.open(img_path) as opened:
            thumb = opened.convert("RGB").resize((tile_w, tile_h), Image.LANCZOS)
        sheet.paste(thumb, (pad + c * (tile_w + pad), pad + r * (tile_h + pad)))
    sheet.save(out_path, optimize=True)


def _write_overview_rows(
    rows: list[tuple[str, list[Path]]], out_path: Path, background: Color, label_color: Color
) -> None:
    """The "rows" overview: one labelled row per device and locale."""
    if not rows:
        return
    thumb_h = 260
    pad = 14
    label_w = 136
    row_widths: list[int] = []
    thumbs_by_row: list[tuple[str, list[Image.Image]]] = []
    for label, files in rows:
        row_images: list[Image.Image] = []
        width = label_w
        for f in files:
            with Image.open(f) as opened:
                im = opened.convert("RGB")
                thumb_w = max(1, round(im.width * (thumb_h / max(1, im.height))))
                row_images.append(im.resize((thumb_w, thumb_h), Image.LANCZOS))
                width += thumb_w + pad
        thumbs_by_row.append((label, row_images))
        row_widths.append(width)

    sheet = Image.new("RGB", (max(row_widths) + pad, len(thumbs_by_row) * (thumb_h + pad) + pad), background)
    draw = ImageDraw.Draw(sheet)
    y = pad
    for label, images in thumbs_by_row:
        draw.text((12, y + thumb_h // 2 - 8), label, fill=label_color)
        x = label_w
        for thumb in images:
            sheet.paste(thumb, (x, y))
            x += thumb.width + pad
        y += thumb_h + pad
    sheet.save(out_path, optimize=True)


def _zip_folders(upload_dir: Path, rel_folders: list[str], zip_path: Path) -> int:
    count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_folder in rel_folders:
            folder = upload_dir / rel_folder
            if not folder.is_dir():
                continue
            for file_path in sorted(folder.rglob("*.png")):
                arcname = file_path.relative_to(upload_dir).as_posix()
                zf.write(file_path, arcname)
                count += 1
    return count


def _resolve_raw_device_dir(bundle_dir: Path, dev: str) -> Path:
    """raw/<device>/, or an alias such as raw/iphone63/ when only that exists."""
    direct = bundle_dir / "raw" / dev
    if direct.is_dir():
        return direct
    for alias in RAW_DEVICE_ALIASES.get(dev, ()):
        if (bundle_dir / "raw" / alias).is_dir():
            return bundle_dir / "raw" / alias
    return direct


def _caption_lines(value: Any, *, context: str) -> list[str]:
    if (not isinstance(value, list) or not value
            or not all(isinstance(line, str) and line.strip() for line in value)):
        raise ValueError(f"Expected a non-empty list of non-empty strings for {context}")
    return value


@dataclass(frozen=True)
class CaptionsSpec:
    slots: list[str]
    locales: list[str]
    captions: dict[str, dict[str, list[str]]]
    wordmarks: dict[str, str]
    feature_captions: dict[str, list[str]]
    feature_cards: list[str]


def load_captions(captions_path: Path, style: ComposeStyle = ComposeStyle()) -> CaptionsSpec:
    """Read captions.json and refuse anything outside its schema."""
    if not captions_path.is_file():
        raise FileNotFoundError(f"Missing captions file: {captions_path}")
    try:
        spec = json.loads(captions_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"Malformed JSON in {captions_path}: {e}") from None
    if not isinstance(spec, dict):
        raise ValueError(f"Expected a JSON object in {captions_path}")
    unknown = sorted(set(spec) - CAPTIONS_KEYS)
    if unknown:
        raise ValueError(f"Unknown keys {unknown} in {captions_path}; expected {sorted(CAPTIONS_KEYS)}")

    slots = spec.get("slots")
    if (not isinstance(slots, list) or not slots
            or any(not isinstance(slot, str) or not SLOT_RE.fullmatch(slot) for slot in slots)
            or len({slot.casefold() for slot in slots}) != len(slots)):
        raise ValueError("Expected unique filename stems in captions.json slots")

    # An older form of compose.archivePrefix; it may stay only while the two agree.
    if "slug" in spec and spec["slug"] != style.archive_prefix:
        raise ValueError(
            f"captions.json slug {spec['slug']!r} differs from compose.archivePrefix "
            f"{style.archive_prefix!r} in store/listing_rules.json; remove slug"
        )

    raw_captions = spec.get("captions")
    if not isinstance(raw_captions, dict) or not set(raw_captions) <= set(LOCALE_KEYS):
        raise ValueError(f"captions in {captions_path} maps locales {list(LOCALE_KEYS)} to slots")
    locales = [loc for loc in LOCALE_KEYS if loc in raw_captions]
    if not locales:
        raise ValueError(f"captions.json has no supported locales: {captions_path}")
    captions: dict[str, dict[str, list[str]]] = {}
    price_violations: list[str] = []
    for loc in locales:
        loc_map = raw_captions[loc]
        if not isinstance(loc_map, dict):
            raise ValueError(f"Invalid captions map for locale={loc}")
        captions[loc] = {}
        for slot in slots:
            if slot not in loc_map:
                raise ValueError(f"Missing caption lines for locale={loc}, slot={slot}")
            lines = _caption_lines(loc_map[slot], context=f"captions[{loc}][{slot}]")
            captions[loc][slot] = lines
            price_ref = find_app_store_price_reference(join_caption_lines(lines))
            if price_ref:
                price_violations.append(f"captions[{loc}][{slot}] ({price_ref!r})")
    if price_violations:
        joined = ", ".join(price_violations)
        raise ValueError(
            "App Store Guideline 2.3.7 forbids price/free references in screenshot captions "
            f"in {captions_path}: {joined}; describe pricing or free features in the app description instead"
        )

    def locale_map(key: str) -> dict[str, Any]:
        value = spec.get(key, {})
        if not isinstance(value, dict) or not set(value) <= set(LOCALE_KEYS):
            raise ValueError(f"{key} in {captions_path} maps locales {list(LOCALE_KEYS)}")
        return value

    wordmarks = locale_map("wordmarks")
    if not all(isinstance(v, str) and v.strip() for v in wordmarks.values()):
        raise ValueError(f"wordmarks in {captions_path} must be non-empty strings")
    feature_captions = {
        loc: _caption_lines(lines, context=f"feature_captions[{loc}]")
        for loc, lines in locale_map("feature_captions").items()
    }

    if "feature_cards" in spec:
        cards = spec["feature_cards"]
        if (not isinstance(cards, list) or not 1 <= len(cards) <= 2
                or not all(isinstance(card, str) and card in slots for card in cards)):
            raise ValueError(f"feature_cards in {captions_path} lists one or two slots")
        feature_cards = list(cards)
    elif len(slots) >= 2:
        feature_cards = [slots[1], slots[min(4, len(slots) - 1)]]
    else:
        feature_cards = [slots[0]]

    return CaptionsSpec(
        slots=list(slots),
        locales=locales,
        captions=captions,
        wordmarks=dict(wordmarks),
        feature_captions=feature_captions,
        feature_cards=feature_cards,
    )


def build_bundle(
    *,
    bundle_dir: Path,
    captions_path: Path,
    icon_path: Path,
    repo_root: Path,
    allow_partial: bool = False,
    style: ComposeStyle = ComposeStyle(),
    allow_fallback_font: bool = False,
    screenshot_ocr: str = "auto",
    screenshot_ocr_extractor: ScreenshotOcrExtractor | None = None,
    warn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    if screenshot_ocr not in SCREENSHOT_OCR_MODES:
        raise ValueError(
            f"Invalid screenshot OCR mode {screenshot_ocr!r}; expected one of {SCREENSHOT_OCR_MODES}"
        )
    spec = load_captions(captions_path, style)
    slots, locales, captions, wordmarks = spec.slots, spec.locales, spec.captions, spec.wordmarks

    # Validate caption keys and inputs before deleting existing outputs.
    missing: list[str] = []
    raw_dirs = {dev: _resolve_raw_device_dir(bundle_dir, dev) for dev in DEVICE_CONFIG}
    for dev in DEVICE_CONFIG:
        for loc in locales:
            for slot in slots:
                raw_path = raw_dirs[dev] / f"{loc}_{slot}.png"
                if not raw_path.is_file():
                    missing.append(str(raw_path.relative_to(bundle_dir)))

    first_slot = slots[0]
    # The sources of each locale's feature graphic: one iPad capture ("scene")
    # or the locale's own iPhone captures of the feature_cards slots ("cards").
    fg_sources: dict[str, list[Path]] = {}
    if style.feature_graphic_layout == "cards":
        for loc in locales:
            cards = [raw_dirs["iphone"] / f"{loc}_{slot}.png" for slot in spec.feature_cards]
            fg_sources[loc] = [card for card in cards if card.is_file()]
    else:
        fg_source = raw_dirs["ipad"] / f"en_{first_slot}.png"
        if not fg_source.is_file():
            for loc in locales:
                candidate = raw_dirs["ipad"] / f"{loc}_{first_slot}.png"
                if candidate.is_file():
                    fg_source = candidate
                    break
        fg_sources = {loc: [fg_source] if fg_source.is_file() else [] for loc in locales}

    if not allow_partial:
        if missing:
            raise FileNotFoundError(
                f"Missing {len(missing)} raw capture(s) (pass --allow-partial to compose incomplete sets): "
                + ", ".join(missing[:8])
            )
        if not icon_path.is_file():
            raise FileNotFoundError(f"Missing feature graphic icon: {icon_path}")
        if style.feature_graphic_layout == "cards":
            for loc in locales:
                if len(fg_sources[loc]) != len(spec.feature_cards):
                    raise FileNotFoundError(
                        f"Missing feature graphic card capture(s) for locale={loc} in {raw_dirs['iphone']}"
                    )
        elif not fg_sources[locales[0]]:
            raise FileNotFoundError(
                f"Missing iPad raw capture for feature graphic: {fg_source}"
            )

    fg_locales = [loc for loc in locales if fg_sources[loc]] if icon_path.is_file() else []
    missing_wordmarks = [loc for loc in fg_locales if not (wordmarks.get(loc) or style.default_wordmark)]
    if missing_wordmarks:
        raise ValueError(
            f"No wordmark for {missing_wordmarks}: add them to captions.json wordmarks "
            "or set compose.defaultWordmark"
        )

    warnings: list[str] = []
    if screenshot_ocr != "off":
        app_store_ocr_targets: list[tuple[str, str, Path]] = []
        for dev in ("iphone", "ipad"):
            for loc in locales:
                for slot in slots:
                    raw_path = raw_dirs[dev] / f"{loc}_{slot}.png"
                    if raw_path.is_file():
                        app_store_ocr_targets.append(
                            (loc, str(raw_path.relative_to(bundle_dir)), raw_path)
                        )
        if app_store_ocr_targets:
            try:
                ocr_result = scan_app_store_screenshots(
                    app_store_ocr_targets,
                    mode=screenshot_ocr,
                    extractor=screenshot_ocr_extractor,
                )
            except (ScreenshotOcrUnavailableError, ScreenshotOcrError) as exc:
                raise ValueError(str(exc)) from None
            warnings.extend(ocr_result.warnings)
            if ocr_result.violations:
                if screenshot_ocr == "warn":
                    for v in ocr_result.violations:
                        warnings.append(
                            f"WARNING: APP STORE GUIDELINE 2.3.7 PRICE/FREE REFERENCE "
                            f"'{v.match}' in screenshot [{v.label}] (OCR: {v.line!r})"
                        )
                else:
                    if warn is not None:
                        for warning in warnings:
                            warn(warning)
                    joined = ", ".join(
                        f"{v.label} ({v.match!r}; OCR: {v.line!r})"
                        for v in ocr_result.violations
                    )
                    raise ValueError(
                        "App Store Guideline 2.3.7 forbids price/free references in App Store "
                        f"screenshots: {joined}; remove or hide those UI strings in App Store "
                        "captures, or pass --screenshot-ocr warn if they are intentional sample "
                        "document content"
                    )
    if warn is not None:
        for warning in warnings:
            warn(warning)

    fonts = {
        loc: resolve_caption_font(loc, repo_root, style, allow_fallback_font=allow_fallback_font)
        for loc in locales
    }
    wordmark_font, wordmark_index = resolve_wordmark_font(
        repo_root, style, allow_fallback_font=allow_fallback_font
    )

    with tempfile.TemporaryDirectory(dir=bundle_dir) as temp:
        staging = Path(temp)
        final_dir = staging / "final"
        upload_dir = staging / "upload"
        composed_count = 0
        overview_rows: list[tuple[str, list[Path]]] = []
        for dev, (canvas_size, out_prefix, slot_prefix) in DEVICE_CONFIG.items():
            for loc in locales:
                out_dir = final_dir / f"{out_prefix}-{loc}"
                upload_slot_dir = upload_dir / f"{slot_prefix} - {LOCALE_FOLDER_NAMES[loc]}"
                font_path, font_index = fonts[loc]
                shot_num = 1
                row: list[Path] = []
                for slot in slots:
                    raw_path = raw_dirs[dev] / f"{loc}_{slot}.png"
                    if not raw_path.is_file():
                        continue
                    lines = captions[loc][slot]
                    out_png = out_dir / f"{slot}.png"
                    compose_screenshot(
                        raw_path=raw_path,
                        out_path=out_png,
                        canvas_size=canvas_size,
                        lines=lines,
                        font_path=font_path,
                        font_index=font_index,
                        clean_ipad_handle=(dev == "ipad"),
                        style=style,
                    )
                    upload_slot_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(out_png, upload_slot_dir / f"{shot_num}.png")
                    row.append(out_png)
                    shot_num += 1
                    composed_count += 1
                if row:
                    overview_rows.append((f"{out_prefix}-{loc}", row))

        fg_count = 0
        for loc in fg_locales:
            font_path, font_index = fonts[loc]
            out_fg = final_dir / "feature-graphic" / f"{loc}.png"
            common = dict(
                icon_path=icon_path,
                out_path=out_fg,
                wordmark=wordmarks.get(loc) or style.default_wordmark,
                lines=spec.feature_captions.get(loc) or captions[loc][first_slot],
                caption_font_path=font_path,
                caption_font_index=font_index,
                wordmark_font_path=wordmark_font,
                wordmark_font_index=wordmark_index,
                style=style,
            )
            if style.feature_graphic_layout == "cards":
                compose_card_feature_graphic(card_paths=fg_sources[loc], **common)  # type: ignore[arg-type]
            else:
                compose_feature_graphic(raw_ipad_path=fg_sources[loc][0], **common)  # type: ignore[arg-type]
            upload_fg = (
                upload_dir
                / "Google Play"
                / "Feature graphic"
                / f"{LOCALE_FOLDER_NAMES[loc]}.png"
            )
            upload_fg.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(out_fg, upload_fg)
            fg_count += 1

        app_store_zip = staging / f"{style.archive_prefix}-app-store-screenshots.zip"
        play_zip = staging / f"{style.archive_prefix}-google-play-screenshots.zip"
        asc_zip_count = _zip_folders(upload_dir, ["App Store"], app_store_zip)
        play_zip_count = _zip_folders(
            upload_dir,
            ["Google Play"],
            play_zip,
        )

        background = style.colors.get("overviewBackground", style.colors["bottom"])
        if style.overview_layout == "rows":
            _write_overview_rows(overview_rows, staging / "overview.png", background,
                                 style.colors.get("overviewLabel", style.colors["text"]))
        else:
            overview_src = [
                final_dir / "iphone63-en" / f"{slot}.png"
                for slot in slots
                if (final_dir / "iphone63-en" / f"{slot}.png").is_file()
            ]
            if overview_src:
                _write_overview_contact_sheet(overview_src, staging / "overview.png", background)

        # Keep all previous products until every capture and archive succeeds.
        # Keep backups outside automatic cleanup so interrupted recovery is reversible.
        backups = Path(tempfile.mkdtemp(prefix=".previous-store-bundle-", dir=bundle_dir))
        installing = []
        try:
            for name in ("final", "upload", "overview.png", app_store_zip.name, play_zip.name):
                destination = bundle_dir / name
                if destination.exists() or destination.is_symlink():
                    destination.rename(backups / name)
                if (staging / name).exists():
                    installing.append(name)
                    (staging / name).rename(destination)
        except BaseException:
            for name in reversed(installing):
                destination = bundle_dir / name
                if not (staging / name).exists() and destination.exists():
                    destination.rename(staging / name)
            for previous in backups.iterdir():
                previous.rename(bundle_dir / previous.name)
            backups.rmdir()
            raise
        shutil.rmtree(backups)

    return {
        "composed_screenshots": composed_count,
        "feature_graphics": fg_count,
        "app_store_zip_entries": asc_zip_count,
        "google_play_zip_entries": play_zip_count,
        "missing": missing,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compose captioned store screenshots, feature graphics, overview, and ZIP bundles."
    )
    parser.add_argument(
        "--bundle-dir",
        required=True,
        help="Bundle directory containing captions.json and raw/{iphone (or iphone63),ipad,android}/",
    )
    parser.add_argument(
        "--captions",
        help="Optional path to captions.json (default: <bundle-dir>/captions.json)",
    )
    parser.add_argument(
        "--icon",
        help="Optional 1024x1024 app icon PNG path for Google Play feature graphics "
        "(default: compose.icon in store/listing_rules.json)",
    )
    parser.add_argument(
        "--repo-root",
        help="Repository root holding store/listing_rules.json (default: current directory)",
    )
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="Allow composing even if some raw captures or feature graphic inputs are missing",
    )
    parser.add_argument(
        "--allow-fallback-font",
        action="store_true",
        help="Use DejaVu Sans or Pillow's built-in font when no caption font is found "
        "(for offline CI tests, not for store uploads)",
    )
    parser.add_argument(
        "--screenshot-ocr",
        choices=SCREENSHOT_OCR_MODES,
        default="auto",
        help="Scan App Store raw captures (iphone/ipad) for Guideline 2.3.7 price/free text using "
        "local OCR: auto (fail on matches, warn if OCR unavailable; default), require (fail if OCR "
        "unavailable or partial), warn (warn on matches without failing), or off",
    )
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root) if args.repo_root else default_repo_root()
    bundle_dir = Path(args.bundle_dir)
    captions_path = Path(args.captions) if args.captions else bundle_dir / "captions.json"

    try:
        style = ComposeStyle.load(repo_root)
        if args.icon:
            icon_path = Path(args.icon)
        elif style.icon:
            icon_path = repo_root / style.icon
        else:
            raise ValueError("Pass --icon or set compose.icon in store/listing_rules.json")
        result = build_bundle(
            bundle_dir=bundle_dir,
            captions_path=captions_path,
            icon_path=icon_path,
            repo_root=repo_root,
            allow_partial=args.allow_partial,
            style=style,
            allow_fallback_font=args.allow_fallback_font,
            screenshot_ocr=args.screenshot_ocr,
            warn=lambda msg: print(msg, file=sys.stderr, flush=True),
        )
    except (FileNotFoundError, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    print(
        f"COMPOSE=PASS (screenshots={result['composed_screenshots']}, "
        f"feature_graphics={result['feature_graphics']}, "
        f"asc_zip={result['app_store_zip_entries']}, "
        f"play_zip={result['google_play_zip_entries']}, "
        f"missing={len(result['missing'])})"
    )
    for m in result["missing"]:
        print(f"missing: {m}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
