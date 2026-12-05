#!/usr/bin/env python3
"""Compose framed, captioned store screenshots, Google Play feature graphics,
an overview contact sheet, and store upload ZIP bundles for any release.

Inputs inside --bundle-dir:
  - captions.json: {"slots": [...], "wordmarks": {...}, "captions": {...}}
  - raw/{iphone,ipad,android}/{ja,en,zhs,zht}_<slot>.png

Outputs inside --bundle-dir:
  - final/{iphone63,ipad,android}-{ja,en,zhs,zht}/<slot>.png
  - final/feature-graphic/{ja,en,zhs,zht}.png
  - upload/App Store/... and upload/Google Play/...
  - overview.png
  - <archivePrefix>-app-store-screenshots.zip
  - <archivePrefix>-google-play-screenshots.zip

The app's look comes from the "compose" object in its
store/listing_rules.json: colours, fonts, the icon, the wordmark used when
captions.json names none, the archive prefix, and the box of the iPad capture
the feature graphic shows. Paths there are relative to the repository root.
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
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

Color = tuple[int, int, int]

COLOR_KEYS = ("top", "bottom", "text", "frame", "accent")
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


@dataclass(frozen=True)
class ComposeStyle:
    colors: dict[str, Color] = field(default_factory=lambda: dict(DEFAULT_COLORS))
    fonts: dict[str, str] = field(default_factory=dict)
    icon: str | None = None
    archive_prefix: str = "store"
    default_wordmark: str = ""
    feature_scene_box: tuple[int, int, int, int] = FEATURE_SCENE_BOX

    @classmethod
    def load(cls, repo_root: Path) -> ComposeStyle:
        path = repo_root / "store" / "listing_rules.json"
        if not path.is_file():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Invalid {path}: expected a JSON object")
        return cls.from_json(data.get("compose", {}), source=str(path))

    @classmethod
    def from_json(cls, data: Any, *, source: str = "compose style") -> ComposeStyle:
        def fail(detail: str) -> ValueError:
            return ValueError(f"Invalid compose in {source}: {detail}")

        if not isinstance(data, dict):
            raise fail("expected a JSON object")
        unknown = sorted(set(data) - {"colors", "fonts", "icon", "archivePrefix",
                                      "defaultWordmark", "featureSceneBox"})
        if unknown:
            raise fail(f"unknown keys {unknown}")
        colors = dict(DEFAULT_COLORS)
        for key, value in (data.get("colors") or {}).items():
            if key not in COLOR_KEYS or not (isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)):
                raise fail(f"colors take {list(COLOR_KEYS)} as #rrggbb")
            colors[key] = tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))  # type: ignore[assignment]
        fonts = data.get("fonts") or {}
        if not isinstance(fonts, dict) or not all(
                k in FONT_KEYS and isinstance(v, str) and v for k, v in fonts.items()):
            raise fail(f"fonts map {list(FONT_KEYS)} to paths")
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
                or not all(isinstance(v, int) and v >= 0 for v in box)
                or box[0] >= box[2] or box[1] >= box[3] or box[2] > 2064 or box[3] > 2752):
            raise fail("featureSceneBox is [left, top, right, bottom] inside 2064x2752")
        return cls(colors=colors, fonts=dict(fonts), icon=icon, archive_prefix=prefix,
                   default_wordmark=wordmark, feature_scene_box=tuple(box))  # type: ignore[arg-type]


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


def _app_font(style: ComposeStyle, key: str, repo_root: Path) -> str | None:
    rel = style.fonts.get(key)
    if rel and (repo_root / rel).is_file():
        return str(repo_root / rel)
    return None


def resolve_caption_font(locale: str, repo_root: Path, style: ComposeStyle = ComposeStyle()) -> tuple[str, int]:
    """Environment override, then the system font, then the app's fonts."""
    env_font = os.environ.get(f"CAPTION_FONT_{locale.upper()}") or os.environ.get(
        "CAPTION_FONT"
    )
    env_index = os.environ.get(
        f"CAPTION_FONT_INDEX_{locale.upper()}"
    ) or os.environ.get("CAPTION_FONT_INDEX")
    if env_font:
        return env_font, int(env_index or "0")

    if locale in ("zhs", "zht"):
        pingfang = _find_pingfang_ttc()
        if pingfang:
            idx = 11 if locale == "zhs" else 10
            try:
                ImageFont.truetype(pingfang, 24, index=idx)
                return pingfang, idx
            except OSError:
                pass
        app_font = _app_font(style, locale, repo_root)
        if app_font:
            return app_font, 0

    hiragino = Path("/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc")
    if hiragino.is_file():
        return str(hiragino), 0

    for key in (locale, "fallback"):
        app_font = _app_font(style, key, repo_root)
        if app_font:
            return app_font, 0

    raise FileNotFoundError(
        f"No suitable caption font found for locale '{locale}'; set CAPTION_FONT_{locale.upper()} "
        "or compose.fonts in store/listing_rules.json."
    )


def resolve_wordmark_font(repo_root: Path, style: ComposeStyle = ComposeStyle()) -> str:
    env_font = os.environ.get("WORDMARK_FONT")
    if env_font:
        return env_font
    app_font = _app_font(style, "wordmark", repo_root)
    if app_font:
        return app_font
    path, _ = resolve_caption_font("ja", repo_root, style)
    return path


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
    font_path: str,
    font_index: int = 0,
    clean_ipad_handle: bool = False,
    style: ComposeStyle = ComposeStyle(),
) -> None:
    w, h = canvas_size
    colors = style.colors
    canvas = _vertical_gradient(w, h, colors["top"], colors["bottom"]).convert("RGBA")
    draw = ImageDraw.Draw(canvas)

    is_phone = w < h * 0.6
    font_px = round(w * (0.068 if is_phone else 0.052))
    font = ImageFont.truetype(font_path, font_px, index=font_index)
    while (
        font_px > 12
        and lines
        and max(draw.textlength(line, font=font) for line in lines) > w * 0.9
    ):
        font_px -= 2
        font = ImageFont.truetype(font_path, font_px, index=font_index)

    line_gap = round(font_px * 0.32)
    y = round(h * 0.05)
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

    margin_top = caption_bottom + round(h * 0.035)
    avail_h = max(1, h - margin_top)
    scale = min(w * 0.82 / raw.width, avail_h / raw.height)
    shot = raw.resize(
        (max(1, round(raw.width * scale)), max(1, round(raw.height * scale))),
        Image.LANCZOS,
    )
    radius = round(shot.width * (0.075 if is_phone else 0.038))
    border = max(4, round(w * 0.006))
    x = (w - shot.width) // 2

    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (
            x - border,
            margin_top - border,
            x + shot.width + border,
            margin_top + shot.height + border,
        ),
        radius + border,
        fill=(0, 0, 0, 140),
    )
    canvas = Image.alpha_composite(
        canvas, shadow.filter(ImageFilter.GaussianBlur(w * 0.02))
    )
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        (
            x - border,
            margin_top - border,
            x + shot.width + border,
            margin_top + shot.height + border,
        ),
        radius + border,
        fill=colors["frame"],
    )
    canvas.alpha_composite(_rounded_rgba(shot, radius), (x, margin_top))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(out_path, optimize=True)


def compose_feature_graphic(
    *,
    raw_ipad_path: Path,
    icon_path: Path,
    out_path: Path,
    wordmark: str,
    lines: list[str],
    caption_font_path: str,
    caption_font_index: int,
    wordmark_font_path: str,
    style: ComposeStyle = ComposeStyle(),
) -> None:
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
    name_font = ImageFont.truetype(wordmark_font_path, name_px)
    cap_px = round(h * 0.084)
    cap_font = ImageFont.truetype(
        caption_font_path, cap_px, index=caption_font_index
    )
    while (
        cap_px > 12
        and lines
        and max(draw.textlength(s, font=cap_font) for s in lines) > text_w
    ):
        cap_px -= 2
        cap_font = ImageFont.truetype(
            caption_font_path, cap_px, index=caption_font_index
        )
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


def _write_overview_contact_sheet(images: list[Path], out_path: Path, background: Color) -> None:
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


def build_bundle(
    *,
    bundle_dir: Path,
    captions_path: Path,
    icon_path: Path,
    repo_root: Path,
    allow_partial: bool = False,
    style: ComposeStyle = ComposeStyle(),
) -> dict[str, Any]:
    if not captions_path.is_file():
        raise FileNotFoundError(f"Missing captions file: {captions_path}")
    spec = json.loads(captions_path.read_text(encoding="utf-8"))
    slots = spec.get("slots")
    if (not isinstance(slots, list) or not slots
            or any(not isinstance(slot, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", slot)
                   for slot in slots)
            or len({slot.casefold() for slot in slots}) != len(slots)):
        raise ValueError("Expected unique filename stems in captions.json slots")
    wordmarks: dict[str, str] = dict(spec.get("wordmarks") or {})
    captions: dict[str, dict[str, list[str]]] = spec.get("captions") or {}
    locales = [loc for loc in ("ja", "en", "zhs", "zht") if loc in captions]
    if not locales:
        raise ValueError(f"captions.json has no supported locales: {captions_path}")

    # Validate caption keys and inputs before deleting existing outputs.
    missing: list[str] = []
    for loc in locales:
        for slot in slots:
            if slot not in captions[loc] or not captions[loc][slot]:
                raise ValueError(f"Missing caption lines for locale={loc}, slot={slot}")
    for dev in DEVICE_CONFIG:
        for loc in locales:
            for slot in slots:
                raw_path = bundle_dir / "raw" / dev / f"{loc}_{slot}.png"
                if not raw_path.is_file():
                    missing.append(str(raw_path.relative_to(bundle_dir)))

    first_slot = slots[0]
    fg_source = bundle_dir / "raw" / "ipad" / f"en_{first_slot}.png"
    if not fg_source.is_file():
        for loc in locales:
            candidate = bundle_dir / "raw" / "ipad" / f"{loc}_{first_slot}.png"
            if candidate.is_file():
                fg_source = candidate
                break

    if not allow_partial:
        if missing:
            raise FileNotFoundError(
                f"Missing {len(missing)} raw capture(s) (pass --allow-partial to compose incomplete sets): "
                + ", ".join(missing[:8])
            )
        if not icon_path.is_file():
            raise FileNotFoundError(f"Missing feature graphic icon: {icon_path}")
        if not fg_source.is_file():
            raise FileNotFoundError(
                f"Missing iPad raw capture for feature graphic: {fg_source}"
            )

    missing_wordmarks = [loc for loc in locales if not (wordmarks.get(loc) or style.default_wordmark)]
    if missing_wordmarks and icon_path.is_file() and fg_source.is_file():
        raise ValueError(
            f"No wordmark for {missing_wordmarks}: add them to captions.json wordmarks "
            "or set compose.defaultWordmark"
        )

    fonts = {loc: resolve_caption_font(loc, repo_root, style) for loc in locales}
    wordmark_font = resolve_wordmark_font(repo_root, style)

    with tempfile.TemporaryDirectory(dir=bundle_dir) as temp:
        staging = Path(temp)
        final_dir = staging / "final"
        upload_dir = staging / "upload"
        composed_count = 0
        for dev, (canvas_size, out_prefix, slot_prefix) in DEVICE_CONFIG.items():
            for loc in locales:
                out_dir = final_dir / f"{out_prefix}-{loc}"
                upload_slot_dir = upload_dir / f"{slot_prefix} - {LOCALE_FOLDER_NAMES[loc]}"
                font_path, font_index = fonts[loc]
                shot_num = 1
                for slot in slots:
                    raw_path = bundle_dir / "raw" / dev / f"{loc}_{slot}.png"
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
                    shot_num += 1
                    composed_count += 1

        fg_count = 0
        if fg_source.is_file() and icon_path.is_file():
            for loc in locales:
                font_path, font_index = fonts[loc]
                out_fg = final_dir / "feature-graphic" / f"{loc}.png"
                compose_feature_graphic(
                    raw_ipad_path=fg_source,
                    icon_path=icon_path,
                    out_path=out_fg,
                    wordmark=wordmarks.get(loc) or style.default_wordmark,
                    lines=captions[loc][first_slot],
                    caption_font_path=font_path,
                    caption_font_index=font_index,
                    wordmark_font_path=wordmark_font,
                    style=style,
                )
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

        overview_src = [
            final_dir / "iphone63-en" / f"{slot}.png"
            for slot in slots
            if (final_dir / "iphone63-en" / f"{slot}.png").is_file()
        ]
        if overview_src:
            _write_overview_contact_sheet(overview_src, staging / "overview.png", style.colors["bottom"])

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
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compose captioned store screenshots, feature graphics, overview, and ZIP bundles."
    )
    parser.add_argument(
        "--bundle-dir",
        required=True,
        help="Bundle directory containing captions.json and raw/{iphone,ipad,android}/",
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
        )
    except (FileNotFoundError, ValueError) as e:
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
