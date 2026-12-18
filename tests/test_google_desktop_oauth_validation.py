from __future__ import annotations

import io
import json
import urllib.parse
from email.message import Message
from urllib.error import HTTPError

import pytest

from scripts.validate_google_desktop_oauth import (
    TOKEN_ENDPOINT,
    validate_desktop_oauth_client,
)


def _http_error(payload: dict[str, str]) -> HTTPError:
    return HTTPError(
        TOKEN_ENDPOINT,
        400,
        "Bad Request",
        Message(),
        io.BytesIO(json.dumps(payload).encode("utf-8")),
    )


def test_desktop_public_client_passes_preflight_without_client_secret():
    captured = []

    def fake_urlopen(request, timeout=0):
        captured.append(request)
        form = urllib.parse.parse_qs(request.data.decode("ascii"))
        assert form["grant_type"] == ["authorization_code"]
        assert form["code"] == ["VOSE_DESKTOP_OAUTH_CLIENT_TYPE_PREFLIGHT_INVALID_CODE"]
        assert "client_secret" not in form
        raise _http_error({
            "error": "invalid_grant",
            "error_description": "Bad Request",
        })

    validate_desktop_oauth_client(
        "desktop-client.apps.googleusercontent.com",
        urlopen=fake_urlopen,
    )
    assert len(captured) == 1


def test_missing_desktop_secret_uses_clear_compatibility_error():
    def fake_urlopen(_request, timeout=0):
        raise _http_error({
            "error": "invalid_request",
            "error_description": "client_secret is missing",
        })

    with pytest.raises(RuntimeError, match="VOSE_GOOGLE_DESKTOP_CLIENT_SECRET"):
        validate_desktop_oauth_client(
            "desktop-client.apps.googleusercontent.com",
            urlopen=fake_urlopen,
        )


def test_desktop_secret_fallback_is_used_only_when_google_requires_it():
    captured = []

    def fake_urlopen(request, timeout=0):
        form = urllib.parse.parse_qs(request.data.decode("ascii"))
        captured.append(form)
        if "client_secret" not in form:
            raise _http_error({
                "error": "invalid_request",
                "error_description": "client_secret is missing",
            })
        assert form["client_secret"] == ["desktop-client-secret-日本"]
        raise _http_error({
            "error": "invalid_grant",
            "error_description": "Bad Request",
        })

    assert validate_desktop_oauth_client(
        "desktop-client.apps.googleusercontent.com",
        client_secret="desktop-client-secret-日本",
        urlopen=fake_urlopen,
    ) is True
    assert len(captured) == 2
    assert "client_secret" not in captured[0]
    assert captured[1]["client_secret"] == ["desktop-client-secret-日本"]


def test_unknown_or_deleted_client_is_rejected():
    def fake_urlopen(_request, timeout=0):
        raise _http_error({
            "error": "invalid_client",
            "error_description": "The OAuth client was not found.",
        })

    with pytest.raises(RuntimeError, match="invalid_client"):
        validate_desktop_oauth_client(
            "deleted-client.apps.googleusercontent.com",
            urlopen=fake_urlopen,
        )


def test_malformed_client_id_is_rejected_without_network_call():
    def unexpected_urlopen(_request, timeout=0):
        raise AssertionError("Malformed IDs must be rejected locally.")

    with pytest.raises(RuntimeError, match="not a valid Google OAuth Client ID"):
        validate_desktop_oauth_client(
            "not-an-oauth-client-id",
            urlopen=unexpected_urlopen,
        )


def test_vo_se_web_client_id_is_never_accepted_for_desktop():
    def unexpected_urlopen(_request, timeout=0):
        raise AssertionError("The known Web client ID must be rejected before network access.")

    with pytest.raises(RuntimeError, match="Web OAuth client ID"):
        validate_desktop_oauth_client(
            "332445698015-d71il2mvd2titj98n0vhrtcnhcbe7p36.apps.googleusercontent.com",
            urlopen=unexpected_urlopen,
        )
