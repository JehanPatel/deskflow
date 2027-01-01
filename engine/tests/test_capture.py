"""Unit tests for deskflow.capture (annotation, secret blur, manual redaction, dHash)."""

from pathlib import Path

from PIL import Image, ImageDraw

from deskflow.capture import compute_dhash, hamming_distance, save_step_capture
from deskflow.schema import Bounds, RedactionBox


def _make_sample_image() -> Image.Image:
    img = Image.new("RGB", (400, 260), color="#f4f4f5")
    draw = ImageDraw.Draw(img)
    # Draw high-contrast "password" stripes inside (80, 90, 240, 130)
    for x in range(80, 240, 8):
        color = "#111111" if (x // 8) % 2 == 0 else "#ffffff"
        draw.rectangle([x, 90, x + 7, 130], fill=color)
    return img


def test_save_step_capture_creates_raw_annotated_thumb_and_phash(tmp_path: Path) -> None:
    img = _make_sample_image()
    bounds = Bounds(x=80, y=90, width=160, height=40)
    artifacts = save_step_capture(
        img,
        tmp_path,
        step_order=1,
        bounds=bounds,
        is_secret=False,
    )
    assert (tmp_path / artifacts.raw_path).is_file()
    assert (tmp_path / artifacts.annotated_path).is_file()
    assert artifacts.thumb_path is not None
    assert (tmp_path / artifacts.thumb_path).is_file()
    assert artifacts.anchor_phash is not None
    assert len(artifacts.anchor_phash) == 16

    # Verify the same image yields 0 Hamming distance
    assert hamming_distance(artifacts.anchor_phash, compute_dhash(Image.open(tmp_path / artifacts.thumb_path))) == 0


def test_secret_region_is_blurred_in_raw_and_annotated(tmp_path: Path) -> None:
    img = _make_sample_image()
    bounds = Bounds(x=80, y=90, width=160, height=40)
    orig_patch = img.crop((90, 100, 230, 120)).tobytes()

    artifacts = save_step_capture(
        img,
        tmp_path,
        step_order=2,
        bounds=bounds,
        is_secret=True,
    )
    raw_after = Image.open(tmp_path / artifacts.raw_path).crop((90, 100, 230, 120)).tobytes()
    ann_after = Image.open(tmp_path / artifacts.annotated_path).crop((90, 100, 230, 120)).tobytes()
    assert raw_after != orig_patch
    assert ann_after != orig_patch


def test_manual_redaction_box_modifies_annotated_image(tmp_path: Path) -> None:
    img = _make_sample_image()
    orig_patch = img.crop((80, 90, 200, 130)).tobytes()

    artifacts = save_step_capture(
        img,
        tmp_path,
        step_order=3,
        manual_redactions=[RedactionBox(x=80, y=90, w=120, h=40)],
    )
    ann_after = Image.open(tmp_path / artifacts.annotated_path).crop((80, 90, 200, 130)).tobytes()
    assert ann_after != orig_patch
