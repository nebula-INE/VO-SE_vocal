from __future__ import annotations

from pathlib import Path

import pytest

from scripts.write_google_drive_build_config import render_config, write_config

pytestmark = pytest.mark.smoke


def test_build_config_embeds_only_a_valid_public_google_client_id(tmp_path: Path) -> None:
    output = tmp_path / "modules" / "google_drive_app_config.py"
    write_config(output, "desktop.apps.googleusercontent.com")
    source = output.read_text(encoding="utf-8")
    assert 'DESKTOP_OAUTH_CLIENT_ID = "desktop.apps.googleusercontent.com"' in source


def test_build_config_can_be_generated_without_google_login_enabled() -> None:
    assert 'DESKTOP_OAUTH_CLIENT_ID = ""' in render_config("")


def test_build_config_rejects_non_google_client_ids() -> None:
    with pytest.raises(ValueError):
        render_config("not-a-google-oauth-id")
