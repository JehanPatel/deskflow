"""Screenshot capture, bounding-box annotation, thumbnail anchors, and PII redaction.

Uses `mss` + `Pillow` (100% deterministic, zero paid APIs).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from deskflow.schema import Bounds, RedactionBox


@dataclass
class CaptureArtifacts:
    """Paths and visual anchor hash produced for a captured step screenshot."""

    raw_path: str
    annotated_path: str
    thumb_path: Optional[str] = None
    anchor_phash: Optional[str] = None


def compute_dhash(img: Image.Image, hash_size: int = 8) -> str:
    """Compute a deterministic 64-bit difference hash (dHash) hex string using Pillow."""
    small = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = list(small.get_flattened_data() if hasattr(small, "get_flattened_data") else small.getdata())
    bits = 0
    for row in range(hash_size):
        row_start = row * (hash_size + 1)
        for col in range(hash_size):
            left = pixels[row_start + col]
            right = pixels[row_start + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    hex_len = (hash_size * hash_size) // 4
    return f"{bits:0{hex_len}x}"


def hamming_distance(hash_a: str, hash_b: str) -> int:
    """Return Hamming distance between two hex dHash strings."""
    return bin(int(hash_a, 16) ^ int(hash_b, 16)).count("1")


def capture_fullscreen() -> tuple[Image.Image, tuple[int, int]]:
    """Capture the virtual desktop using `mss`.

    Returns `(PIL.Image, (offset_x, offset_y))` where offsets align physical
    screen coordinates (which can be negative on multi-monitor setups) with
    image pixel coordinates.
    """
    import mss  # Lazy import so unit tests using synthetic images never require a display.

    with mss.mss() as sct:
        monitor = sct.monitors[0]
        raw = sct.grab(monitor)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        return img, (int(monitor["left"]), int(monitor["top"]))


def _load_badge_font(size: int = 16) -> ImageFont.ImageFont:
    for font_name in ("segoeui.ttf", "consola.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(font_name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _apply_blur_box(img: Image.Image, x1: int, y1: int, x2: int, y2: int, label: str = "REDACTED") -> None:
    w, h = img.size
    cx1 = max(0, min(w, x1))
    cy1 = max(0, min(h, y1))
    cx2 = max(0, min(w, x2))
    cy2 = max(0, min(h, y2))
    if cx2 <= cx1 or cy2 <= cy1:
        return

    region = img.crop((cx1, cy1, cx2, cy2))
    blurred = region.filter(ImageFilter.GaussianBlur(radius=16))
    img.paste(blurred, (cx1, cy1))
    region.close()
    blurred.close()

    draw = ImageDraw.Draw(img)
    draw.rectangle([cx1, cy1, cx2, cy2], outline="#ef4444", width=2)
    if (cx2 - cx1) >= 64 and (cy2 - cy1) >= 18:
        font = _load_badge_font(12)
        draw.rectangle([cx1 + 2, cy1 + 2, min(cx2 - 2, cx1 + 78), min(cy2 - 2, cy1 + 18)], fill="#0a0a0a")
        draw.text((cx1 + 6, cy1 + 3), label, fill="#ef4444", font=font)


def annotate_image(
    raw_img: Image.Image,
    *,
    step_order: int,
    bounds: Optional[Bounds] = None,
    origin: tuple[int, int] = (0, 0),
    is_secret: bool = False,
    manual_redactions: Optional[list[RedactionBox]] = None,
    highlight_color: str = "#22c55e",
) -> Image.Image:
    """Return an annotated copy with highlight box, step badge, and redactions."""
    img = raw_img.convert("RGB").copy()
    ox, oy = origin
    w, h = img.size

    # Apply manual redaction boxes first (coordinates relative to image).
    for box in manual_redactions or []:
        _apply_blur_box(img, box.x, box.y, box.x + box.w, box.y + box.h, label="REDACTED")

    if bounds and bounds.width > 0 and bounds.height > 0:
        x1 = max(0, min(w - 1, bounds.x - ox))
        y1 = max(0, min(h - 1, bounds.y - oy))
        x2 = max(x1 + 1, min(w, x1 + bounds.width))
        y2 = max(y1 + 1, min(h, y1 + bounds.height))

        if is_secret:
            _apply_blur_box(img, x1, y1, x2, y2, label="SECRET")
        else:
            draw = ImageDraw.Draw(img)
            # Outer crisp dark halo for visibility on light backgrounds (flat, no shadow/gradient)
            draw.rectangle([max(0, x1 - 1), max(0, y1 - 1), min(w - 1, x2 + 1), min(h - 1, y2 + 1)], outline="#0a0a0a", width=4)
            draw.rectangle([x1, y1, x2, y2], outline=highlight_color, width=2)

        # Flat numbered step badge anchored at top-left of the bounding box
        draw = ImageDraw.Draw(img)
        badge_text = str(step_order)
        badge_size = 24
        bx1 = max(0, min(w - badge_size, x1 - 2))
        by1 = max(0, y1 - badge_size - 2) if y1 >= badge_size + 4 else y1 + 2
        draw.rectangle([bx1, by1, bx1 + badge_size, by1 + badge_size], fill="#0a0a0a", outline=highlight_color, width=2)
        font = _load_badge_font(14)
        draw.text((bx1 + 7, by1 + 3), badge_text, fill="#fafafa", font=font)

    return img


def crop_thumbnail(
    raw_img: Image.Image,
    bounds: Bounds,
    *,
    origin: tuple[int, int] = (0, 0),
    padding: int = 24,
    is_secret: bool = False,
) -> Optional[Image.Image]:
    """Crop a padded element anchor thumbnail (blurred if secret)."""
    if bounds.width <= 0 or bounds.height <= 0:
        return None
    w, h = raw_img.size
    ox, oy = origin
    x1 = max(0, bounds.x - ox - padding)
    y1 = max(0, bounds.y - oy - padding)
    x2 = min(w, bounds.x - ox + bounds.width + padding)
    y2 = min(h, bounds.y - oy + bounds.height + padding)
    if x2 <= x1 or y2 <= y1:
        return None
    crop = raw_img.convert("RGB").crop((x1, y1, x2, y2))
    if is_secret:
        crop = crop.filter(ImageFilter.GaussianBlur(radius=16))
    return crop


def save_step_capture(
    raw_img: Image.Image,
    workflow_dir: Path | str,
    *,
    step_order: int,
    bounds: Optional[Bounds] = None,
    origin: tuple[int, int] = (0, 0),
    is_secret: bool = False,
    manual_redactions: Optional[list[RedactionBox]] = None,
) -> CaptureArtifacts:
    """Save raw, annotated, and optional thumbnail + perceptual hash for a step."""
    wf_path = Path(workflow_dir)
    shots_dir = wf_path / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    stem = f"step_{step_order:03d}"
    raw_file = shots_dir / f"{stem}_raw.png"
    annotated_file = shots_dir / f"{stem}_annotated.png"
    thumb_file = shots_dir / f"{stem}_thumb.png"

    # Never leak unblurred secret pixels into raw screenshots if a secret bounds box is known.
    needs_copy = raw_img.mode != "RGB" or (is_secret and bounds and bounds.width > 0 and bounds.height > 0)
    raw_to_save = raw_img.convert("RGB").copy() if needs_copy else raw_img
    try:
        if is_secret and bounds and bounds.width > 0 and bounds.height > 0:
            ox, oy = origin
            _apply_blur_box(
                raw_to_save,
                bounds.x - ox,
                bounds.y - oy,
                bounds.x - ox + bounds.width,
                bounds.y - oy + bounds.height,
                label="SECRET",
            )
        raw_to_save.save(raw_file, format="PNG", compress_level=6)

        annotated = annotate_image(
            raw_to_save,
            step_order=step_order,
            bounds=bounds,
            origin=origin,
            is_secret=is_secret,
            manual_redactions=manual_redactions,
        )
        try:
            annotated.save(annotated_file, format="PNG", compress_level=6)
        finally:
            annotated.close()

        thumb_rel: Optional[str] = None
        phash: Optional[str] = None
        if bounds and bounds.width > 0 and bounds.height > 0:
            thumb = crop_thumbnail(raw_to_save, bounds, origin=origin, is_secret=is_secret)
            if thumb is not None:
                try:
                    thumb.save(thumb_file, format="PNG", compress_level=6)
                    thumb_rel = f"screenshots/{thumb_file.name}"
                    phash = compute_dhash(thumb)
                finally:
                    thumb.close()
    finally:
        if needs_copy:
            raw_to_save.close()

    return CaptureArtifacts(
        raw_path=f"screenshots/{raw_file.name}",
        annotated_path=f"screenshots/{annotated_file.name}",
        thumb_path=thumb_rel,
        anchor_phash=phash,
    )
