"""Fail the build when the configured OAuth client is not a Google Desktop app client.

The token endpoint is probed with a deliberately invalid authorization code. A valid
Desktop public client reaches the grant validation stage (invalid_grant) without a
client_secret. A Web client instead reports that client_secret is missing.
No user authorization code, access token, or refresh token is requested or stored.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
# VO-SE web OAuth client ID from public_app_config.js; never reuse it for Desktop.
_KNOWN_WEB_CLIENT_IDS = frozenset({
    "332445698015-d71il2mvd2titj98n0vhrtcnhcbe7p36.apps.googleusercontent.com",
})
_CONFIG_RELATIVE_PATH = Path("modules/utils/_google_oauth_client_config.py")
_INVALID_CODE = "VOSE_DESKTOP_OAUTH_CLIENT_TYPE_PREFLIGHT_INVALID_CODE"
_CODE_VERIFIER = "C" * 64


def validate_desktop_oauth_client(
    client_id: str,
    *,
    urlopen: Callable[..., Any] = urllib.request.urlopen,
) -> None:
    """Verify that Google treats client_id as a Desktop public OAuth client."""
    client_id = str(client_id or "").strip()
    if not client_id:
        raise RuntimeError(
            "Set the Actions variable VOSE_GOOGLE_DESKTOP_CLIENT_ID to a Google "
            "OAuth client ID whose application type is Desktop app."
        )
    if client_id in _KNOWN_WEB_CLIENT_IDS:
        raise RuntimeError(
            "VO-SE's Web OAuth client ID cannot be used for Desktop. Desktop and "
            "Web must use separate OAuth clients. Create a new Google OAuth client "
            "with application type 'Desktop app' and replace the GitHub Actions "
            "variable VOSE_GOOGLE_DESKTOP_CLIENT_ID."
        )
    if (
        not client_id.endswith(".apps.googleusercontent.com")
        or not client_id.isascii()
        or not all(character.isalnum() or character in "._-" for character in client_id)
    ):
        raise RuntimeError(
            "VOSE_GOOGLE_DESKTOP_CLIENT_ID is not a valid Google OAuth Client ID. "
            "Copy the ID directly from Google Cloud Console."
        )

    form = {
        "client_id": client_id,
        "code": _INVALID_CODE,
        "code_verifier": _CODE_VERIFIER,
        "redirect_uri": "http://127.0.0.1:8765",
        "grant_type": "authorization_code",
    }
    request = urllib.request.Request(
        TOKEN_ENDPOINT,
        data=urllib.parse.urlencode(form).encode("ascii"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )

    try:
        with urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, OSError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        error = str(payload.get("error") or "")
        description = str(payload.get("error_description") or "")
        detail = f"{error} {description}".casefold()

        if error == "invalid_grant":
            # This is the expected result for the intentionally bogus code.
            # It proves the server accepted the public-client request shape.
            return
        if "client_secret" in detail and ("missing" in detail or "required" in detail):
            raise RuntimeError(
                "Google reports that client_secret is missing. The configured "
                "VOSE_GOOGLE_DESKTOP_CLIENT_ID is being treated as a confidential "
                "OAuth client (commonly a Web application client), not a Desktop app. "
                "Create a new OAuth client with application type 'Desktop app', "
                "replace the GitHub Actions variable VOSE_GOOGLE_DESKTOP_CLIENT_ID, "
                "and rebuild. Do not add a Web client secret to the Desktop app."
            ) from exc
        if error == "invalid_client":
            raise RuntimeError(
                "Google rejected VOSE_GOOGLE_DESKTOP_CLIENT_ID (invalid_client). "
                "Check that the ID exists, is enabled, and was copied completely "
                "from the intended Google Cloud project."
            ) from exc
        raise RuntimeError(
            "Could not verify the Google Desktop OAuth client type. "
            f"Google returned {error or 'HTTP ' + str(exc.code)}. "
            "The release is stopped to avoid shipping a build with broken Drive login."
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "Could not reach Google's OAuth token endpoint to verify the Desktop "
            f"client type: {exc}. The release is stopped rather than shipping an "
            "unverified OAuth configuration."
        ) from exc

    if isinstance(payload, dict) and payload.get("error") == "invalid_grant":
        return
    raise RuntimeError(
        "Google returned an unexpected response to the Desktop OAuth client "
        "preflight. The release is stopped because the client type could not be verified."
    )


def main() -> int:
    client_id = os.environ.get("VOSE_GOOGLE_DESKTOP_CLIENT_ID", "")
    validate_desktop_oauth_client(client_id)

    target = Path(__file__).resolve().parents[1] / _CONFIG_RELATIVE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "DESKTOP_GOOGLE_CLIENT_ID = " + repr(client_id.strip()) + "\n",
        encoding="utf-8",
    )
    print("Google confirmed the configured OAuth client uses the Desktop public-client flow.")
    print(f"Bundled Desktop OAuth Client ID in {_CONFIG_RELATIVE_PATH}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
