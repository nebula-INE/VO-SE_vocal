from __future__ import annotations

import io
import json
import socket
import urllib.parse
from email.message import Message
from urllib.error import HTTPError, URLError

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


def test_transient_dns_failure_is_retried_then_validation_continues():
    attempts = []
    delays = []

    def fake_urlopen(request, timeout=0):
        attempts.append(request)
        if len(attempts) == 1:
            raise URLError(socket.gaierror(8, "nodename nor servname provided, or not known"))
        raise _http_error({
            "error": "invalid_grant",
            "error_description": "Bad Request",
        })

    validate_desktop_oauth_client(
        "desktop-client.apps.googleusercontent.com",
        urlopen=fake_urlopen,
        sleep=delays.append,
    )

    assert len(attempts) == 2
    assert delays == [2]


def test_repeated_network_failure_stops_release_after_bounded_retries():
    attempts = []
    delays = []

    def fake_urlopen(_request, timeout=0):
        attempts.append(timeout)
        raise URLError(socket.gaierror(8, "nodename nor servname provided, or not known"))

    with pytest.raises(RuntimeError, match="after 4 attempts") as error:
        validate_desktop_oauth_client(
            "desktop-client.apps.googleusercontent.com",
            urlopen=fake_urlopen,
            sleep=delays.append,
        )

    assert attempts == [20, 20, 20, 20]
    assert delays == [2, 5, 10]
    assert "no OAuth credential verdict was received" in str(error.value)
    assert "release is stopped" in str(error.value)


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


def test_invalid_client_without_secret_retries_with_configured_desktop_secret():
    attempts = []

    def fake_urlopen(request, timeout=0):
        form = urllib.parse.parse_qs(request.data.decode("ascii"))
        attempts.append(form)
        if "client_secret" not in form:
            raise _http_error({
                "error": "invalid_client",
                "error_description": "Unauthorized",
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
    assert len(attempts) == 2
    assert "client_secret" not in attempts[0]
    assert attempts[1]["client_secret"] == ["desktop-client-secret-日本"]


def test_invalid_client_pair_reports_both_safe_google_responses():
    secret = "desktop-client-secret-日本"

    def fake_urlopen(request, timeout=0):
        form = urllib.parse.parse_qs(request.data.decode("ascii"))
        if "client_secret" not in form:
            raise _http_error({
                "error": "invalid_client",
                "error_description": "Unauthorized",
            })
        assert form["client_secret"] == [secret]
        raise _http_error({
            "error": "invalid_client",
            "error_description": "The OAuth client was not found.",
        })

    with pytest.raises(RuntimeError) as error:
        validate_desktop_oauth_client(
            "desktop-client.apps.googleusercontent.com",
            client_secret=secret,
            urlopen=fake_urlopen,
        )

    message = str(error.value)
    assert "both the Desktop client-secret-free request" in message
    assert "Initial response: invalid_client: Unauthorized" in message
    assert "Retry response: invalid_client: The OAuth client was not found." in message
    assert "Configured Desktop Client ID: desktop-client.apps.googleusercontent.com" in message
    assert secret not in message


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
