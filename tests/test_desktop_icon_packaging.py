from __future__ import annotations

import struct

import pytest

pytestmark = pytest.mark.smoke
from pathlib import Path

from PIL import Image

from scripts.prepare_app_icons import ARTWORK_MAX_SIZE, prepare_icon_assets


def test_prepare_app_icons_creates_square_native_formats(tmp_path: Path) -> None:
    source = tmp_path / "legacy-artwork.png"
    artwork = Image.new("RGBA", (120, 80), (0, 0, 0, 0))
    # An opaque mark with transparent margins makes aspect preservation testable.
    for x in range(20, 100):
        for y in range(20, 60):
            artwork.putpixel((x, y), (40, 120, 220, 255))
    artwork.save(source)

    output_dir = tmp_path / "generated"
    png_path, ico_path, icns_path = prepare_icon_assets(source, output_dir)

    with Image.open(png_path) as png:
        assert png.format == "PNG"
        assert png.size == (1024, 1024)
        assert png.mode == "RGBA"
        visible_bounds = png.getchannel("A").getbbox()
        assert visible_bounds is not None
        visible_width = visible_bounds[2] - visible_bounds[0]
        visible_height = visible_bounds[3] - visible_bounds[1]
        # Lanczos resampling leaves a faint alpha fringe around the mark.
        assert abs((visible_width / visible_height) - 2.0) < 0.12
        # Transparent source padding must be cropped before scaling; otherwise
        # desktop launchers display the logo noticeably smaller than other apps.
        assert visible_width >= ARTWORK_MAX_SIZE - 4
        # The packaged icon now fills 1000px of the 1024px canvas so launchers
        # do not display the VO-SE mark noticeably smaller than neighboring apps.
        assert ARTWORK_MAX_SIZE == 1000

    with Image.open(ico_path) as ico:
        assert ico.format == "ICO"

    ico_data = ico_path.read_bytes()
    assert ico_data[:4] == b"\x00\x00\x01\x00"
    image_count = struct.unpack_from("<H", ico_data, 4)[0]
    available_sizes = {
        (width or 256, height or 256)
        for index in range(image_count)
        for width, height in [struct.unpack_from("<BB", ico_data, 6 + index * 16)]
    }
    assert (256, 256) in available_sizes

    icns_data = icns_path.read_bytes()
    assert icns_data[:4] == b"icns"
    assert struct.unpack(">I", icns_data[4:8])[0] == len(icns_data)
    assert b"icp4" in icns_data
    assert b"ic10" in icns_data
