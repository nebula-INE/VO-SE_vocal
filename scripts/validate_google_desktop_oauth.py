"""Validate and bundle the optional Google Desktop OAuth client secret.

Google documents client_secret as optional for Desktop public clients. VO-SE first
probes the endpoint without it. Some current token-endpoint responses nevertheless
return "client_secret is missing"; when that happens, retry with the optional secret
generated for the same Desktop app client. PKCE remains mandatory in both paths.

Transient DNS, TLS, and network failures are retried with bounded backoff. A release
is still blocked when the endpoint cannot be reached and the client cannot be verified.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
# Three bounded retries after the initial attempt (total: at most four requests).
_NETWORK_RETRY_DELAYS_SECONDS = (2, 5, 10)
_KNOWN_WEB_CLIENT_IDS = frozenset({
    "332445698015-d71il2mvd2titj98n0vhrtcnhcbe7p36.apps.googleusercontent.com",
})
_CONFIG_RELATIVE_PATH = Path("modules/utils/_google_oauth_client_config.py")
_INVALID_CODE = "VOSE_DESKTOP_OAUTH_CLIENT_TYPE_PREFLIGHT_INVALID_CODE"
_CODE_VERIFIER = "C" * 64


def _post_probe(
    client_id: str,
    client_secret: str,
    *,
    urlopen: Callable[..., Any],
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[str, str]:
    def build_request() -> urllib.request.Request:
        form = {
            "client_id": client_id,
            "code": _INVALID_CODE,
            "code_verifier": _CODE_VERIFIER,
            "redirect_uri": "http://127.0.0.1:8765",
            "grant_type": "authorization_code",
        }
        if client_secret:
            # urlencode percent-encodes UTF-8 to ASCII-safe form data; OAuth secrets
            # must be treated as opaque strings and may contain non-ASCII characters.
            form["client_secret"] = client_secret
        return urllib.request.Request(
            TOKEN_ENDPOINT,
            data=urllib.parse.urlencode(form).encode("ascii"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )

    total_attempts = len(_NETWORK_RETRY_DELAYS_SECONDS) + 1
    for attempt in range(total_attempts):
        try:
            # urllib may mutate Request while establishing an HTTPS proxy tunnel.
            # Rebuild it for each attempt so retries use an unmodified request target.
            request = build_request()
            with urlopen(request, timeout=20) as response:
                raw_response = response.read()
            try:
                payload = json.loads(raw_response.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuntimeError(
                    "Google returned an unreadable response from its OAuth token "
                    "endpoint. The release is stopped."
                ) from exc
            if isinstance(payload, dict):
                return str(payload.get("error") or ""), str(
                    payload.get("error_description") or ""
                )
            return "invalid_response", "Google returned a non-object token response."
        except urllib.error.HTTPError as exc:
            # An HTTP response (including OAuth errors such as invalid_client) is
            # definitive and must not be retried as a transport failure.
            try:
                payload = json.loads(exc.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, OSError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            return str(payload.get("error") or ""), str(
                payload.get("error_description") or payload.get("error") or f"HTTP {exc.code}"
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt < len(_NETWORK_RETRY_DELAYS_SECONDS):
                delay = _NETWORK_RETRY_DELAYS_SECONDS[attempt]
                print(
                    "Temporary network failure while contacting Google's OAuth token "
                    f"endpoint (attempt {attempt + 1}/{total_attempts}): {exc}. "
                    f"Retrying in {delay} seconds.",
                    file=sys.stderr,
                )
                sleep(delay)
                continue
            raise RuntimeError(
                "Could not reach Google's OAuth token endpoint after "
                f"{total_attempts} attempts. This indicates a DNS, TLS, timeout, or "
                "network connectivity problem; no OAuth credential verdict was "
                f"received. Last error: {exc}. The release is stopped."
            ) from exc

    # The loop always returns or raises; this guard keeps the function's contract
    # explicit if the retry policy is changed in the future.
    raise RuntimeError(
        "Could not verify the Google Desktop OAuth client because the token "
        "endpoint was unreachable. The release is stopped."
    )


def validate_desktop_oauth_client(
    client_id: str,
    *,
    client_secret: str = "",
    urlopen: Callable[..., Any] = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Return True when the optional Desktop secret was needed by Google's endpoint."""
    client_id = str(client_id or "").strip()
    client_secret = str(client_secret or "").strip()
    if not client_id:
        raise RuntimeError(
            "Set the Actions variable VOSE_GOOGLE_DESKTOP_CLIENT_ID to a Google "
            "OAuth client ID created with application type 'Desktop app'."
        )
    if client_id in _KNOWN_WEB_CLIENT_IDS:
        raise RuntimeError(
            "VO-SE's Web OAuth client ID cannot be used for Desktop. Desktop and "
            "Web must use separate OAuth clients."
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
    # Client secrets are opaque values. Do not impose an ASCII or whitespace
    # character policy; urlencode below safely encodes the UTF-8 form value.

    error, description = _post_probe(
        client_id, "", urlopen=urlopen, sleep=sleep
    )
    if error == "invalid_grant":
        return False

    detail = f"{error} {description}".casefold()
    secret_missing = "client_secret" in detail and (
        "missing" in detail or "required" in detail
    )
    # Some Google token-endpoint responses report invalid_client rather than
    # explicitly saying that the optional Desktop secret is missing. When a
    # same-client secret is configured, retry once with it before diagnosing
    # the Client ID itself as invalid.
    if secret_missing or error == "invalid_client":
        if not client_secret:
            safe_description = str(description or "")[:300]
            if secret_missing:
                raise RuntimeError(
                    "Google's token endpoint requested client_secret even though the "
                    "Desktop OAuth specification marks it optional. Add the Client Secret "
                    "generated for this same Desktop app client as the GitHub Actions secret "
                    "VOSE_GOOGLE_DESKTOP_CLIENT_SECRET. Do not use a Web application's secret. "
                    f"Google response: {safe_description}. Configured Desktop Client ID: {client_id}"
                )
            raise RuntimeError(
                "Google returned invalid_client when validating the Desktop Client ID "
                "without a Client Secret, and no Client Secret was available for a "
                "compatibility retry. Verify that VOSE_GOOGLE_DESKTOP_CLIENT_ID is the "
                "exact ID of an enabled Desktop app OAuth client. If that same client "
                "has a Client Secret, configure VOSE_GOOGLE_DESKTOP_CLIENT_SECRET. "
                f"Google response: {safe_description}. "
                f"Configured Desktop Client ID: {client_id}"
            )

        first_error = error
        first_description = description
        error, description = _post_probe(
            client_id, client_secret, urlopen=urlopen, sleep=sleep
        )
        if error == "invalid_grant":
            return True

        detail = f"{error} {description}".casefold()
        detail_secret_missing = "client_secret" in detail and (
            "missing" in detail or "required" in detail
        )
        safe_description = str(description or "").replace(
            client_secret, "[redacted]"
        )[:300]
        safe_first_description = str(first_description or "").replace(
            client_secret, "[redacted]"
        )[:300]
        if detail_secret_missing:
            raise RuntimeError(
                "Google still reports client_secret is missing after the configured "
                "Desktop client secret was supplied. Verify that the Actions variable "
                "and secret belong to the same enabled Desktop app OAuth client. "
                f"Initial response: {first_error}: {safe_first_description}. "
                f"Retry response: {error}: {safe_description}. "
                f"Configured Desktop Client ID: {client_id}"
            )
        if error == "invalid_client":
            raise RuntimeError(
                "Google rejected both the Desktop client-secret-free request and the "
                "request authenticated with the configured Client Secret "
                "(invalid_client). The Client ID may be deleted/disabled, or the "
                "Client Secret may belong to a different OAuth client. Verify the pair "
                "in Google Cloud Console; do not use a Web application's credentials. "
                f"Initial response: {first_error}: {safe_first_description}. "
                f"Retry response: {error}: {safe_description}. "
                f"Configured Desktop Client ID: {client_id}"
            )

    if error == "invalid_client":
        safe_description = str(description or "")[:300]
        raise RuntimeError(
            "Google rejected the Desktop OAuth Client ID (invalid_client). Verify "
            "that it is an enabled Desktop app OAuth client. "
            f"Google response: {safe_description}. "
            f"Configured Desktop Client ID: {client_id}"
        )
    raise RuntimeError(
        "Could not verify the Google Desktop OAuth credential pair. "
        f"Google returned {error or 'an unexpected response'}: {description}. "
        "The release is stopped to avoid shipping an unverified configuration."
    )


def main() -> int:
    client_id = os.environ.get("VOSE_GOOGLE_DESKTOP_CLIENT_ID", "").strip()
    client_secret = os.environ.get("VOSE_GOOGLE_DESKTOP_CLIENT_SECRET", "").strip()
    used_secret = validate_desktop_oauth_client(
        client_id,
        client_secret=client_secret,
    )

    target = Path(__file__).resolve().parents[1] / _CONFIG_RELATIVE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    config = "DESKTOP_GOOGLE_CLIENT_ID = " + repr(client_id) + "\n"
    if used_secret and client_secret:
        config += "DESKTOP_GOOGLE_CLIENT_SECRET = " + repr(client_secret) + "\n"
    target.write_text(config, encoding="utf-8")
    if used_secret:
        print("Google required the optional Desktop OAuth client secret; compatibility fallback verified.")
    else:
        print("Google accepted the Desktop public-client OAuth request without a client secret.")
    print(f"Bundled Desktop OAuth config in {_CONFIG_RELATIVE_PATH}; credential values are hidden.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
