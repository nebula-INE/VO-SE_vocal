#!/usr/bin/env python3
"""Generate valid, square, platform-native desktop icons from the legacy artwork.

The checked-in assets/icon.ico and assets/icon.icns are currently PNG data with
incorrect file extensions. Keep those source bytes untouched and write the
normalized artifacts under assets/generated instead.
"""

from __future__ import annotations

import io
import struct
from pathlib import Path

from PIL import Image, ImageOps


ICON_CANVAS_SIZE = 1024
ARTWORK_MAX_SIZE = 900
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
ICNS_ENTRIES = (
    ("icp4", 16),
    ("icp5", 32),
    ("icp6", 64),
    ("ic07", 128),
    ("ic08", 256),
    ("ic09", 512),
    ("ic10", 1024),
)


def _png_bytes(image: Image.Image, size: int) -> bytes:
    frame = image.resize((size, size), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    frame.save(output, format="PNG", optimize=True)
    return output.getvalue()


def _write_icns(image: Image.Image, path: Path) -> None:
    """Write an ICNS container with the standard PNG-backed icon sizes."""
    chunks = []
    for chunk_type, size in ICNS_ENTRIES:
        payload = _png_bytes(image, size)
        chunks.append(
            chunk_type.encode("ascii") + struct.pack(">I", len(payload) + 8) + payload
        )

    body = b"".join(chunks)
    path.write_bytes(b"icns" + struct.pack(">I", len(body) + 8) + body)


def prepare_icon_assets(source_path: Path, output_dir: Path) -> tuple[Path, Path, Path]:
    """Create a square PNG, multi-size Windows ICO, and macOS ICNS."""
    source_path = Path(source_path)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    with Image.open(source_path) as source:
        source.load()
        if source.width < 1 or source.height < 1:
            raise ValueError(f"Invalid desktop icon dimensions: {source.size}")
        artwork = source.convert("RGBA")

    # Source artwork may be embedded in a wide transparent canvas. OS launchers
    # scale the full image bounds, so those margins make the actual logo look
    # smaller than neighboring app icons. Crop only transparent padding while
    # preserving the artwork's original aspect ratio and rounded silhouette.
    visible_alpha = artwork.getchannel("A").point(
        lambda alpha: 255 if alpha > 8 else 0
    )
    artwork_bounds = visible_alpha.getbbox()
    if artwork_bounds is None:
        raise ValueError(f"Desktop icon artwork is fully transparent: {source_path}")
    artwork = artwork.crop(artwork_bounds)

    # Leave a consistent, modest safety margin around the visible mark.
    fitted = ImageOps.contain(
        artwork,
        (ARTWORK_MAX_SIZE, ARTWORK_MAX_SIZE),
        method=Image.Resampling.LANCZOS,
    )
    canvas = Image.new("RGBA", (ICON_CANVAS_SIZE, ICON_CANVAS_SIZE), (0, 0, 0, 0))
    offset = (
        (ICON_CANVAS_SIZE - fitted.width) // 2,
        (ICON_CANVAS_SIZE - fitted.height) // 2,
    )
    canvas.alpha_composite(fitted, dest=offset)

    png_path = output_dir / "icon.png"
    ico_path = output_dir / "icon.ico"
    icns_path = output_dir / "icon.icns"

    canvas.save(png_path, format="PNG", optimize=True)
    canvas.save(
        ico_path,
        format="ICO",
        sizes=[(size, size) for size in ICO_SIZES],
    )
    _write_icns(canvas, icns_path)

    # Fail the release build early if an output is mislabeled or incomplete.
    with Image.open(png_path) as generated_png:
        if generated_png.format != "PNG" or generated_png.size != (
            ICON_CANVAS_SIZE,
            ICON_CANVAS_SIZE,
        ):
            raise RuntimeError("Generated desktop PNG is not a 1024x1024 PNG")
    ico_data = ico_path.read_bytes()
    if len(ico_data) < 6 or ico_data[:4] != b"\x00\x00\x01\x00":
        raise RuntimeError("Generated Windows icon is not a valid ICO container")
    image_count = struct.unpack_from("<H", ico_data, 4)[0]
    available_sizes = {
        (width or 256, height or 256)
        for index in range(image_count)
        for width, height in [struct.unpack_from("<BB", ico_data, 6 + index * 16)]
    }
    if (256, 256) not in available_sizes:
        raise RuntimeError("Generated Windows icon is missing its 256x256 image")

    icns_data = icns_path.read_bytes()
    if not icns_data.startswith(b"icns"):
        raise RuntimeError("Generated macOS icon is not a valid ICNS container")
    if len(icns_data) < 8 or struct.unpack(">I", icns_data[4:8])[0] != len(icns_data):
        raise RuntimeError("Generated macOS ICNS container has an invalid length")

    print(
        "Prepared desktop icons from "
        f"{source_path} (trimmed artwork {artwork.width}x{artwork.height}) -> "
        f"{png_path}, {ico_path}, {icns_path}"
    )
    return png_path, ico_path, icns_path


def main() -> int:
    repository_root = Path(__file__).resolve().parents[1]
    source_path = repository_root / "assets" / "icon.ico"
    output_dir = repository_root / "assets" / "generated"

    if not source_path.is_file():
        raise SystemExit(f"Desktop icon source artwork was not found: {source_path}")

    prepare_icon_assets(source_path, output_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
