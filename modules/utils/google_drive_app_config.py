"""Public OAuth application configuration bundled with VO-SE builds.

Google OAuth client IDs are public identifiers, not client secrets. Release builds
populate this value from the VOSE_GOOGLE_DESKTOP_CLIENT_ID Actions variable.
"""
from __future__ import annotations

import os

DESKTOP_OAUTH_CLIENT_ID = ""


def get_desktop_oauth_client_id() -> str:
    """Return the bundled public client id, with an optional developer override."""
    return (
        os.environ.get("VOSE_GOOGLE_DESKTOP_CLIENT_ID", "").strip()
        or DESKTOP_OAUTH_CLIENT_ID.strip()
    )
