from __future__ import annotations

import io
import json
from email.message import Message
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

import pytest

from modules.utils.google_drive import (
    DRIVE_API,
    DRIVE_UPLOAD_API,
    OAUTH_TOKEN_URL,
    GoogleDriveCredentialStore,
    get_default_desktop_client_id,
    get_default_desktop_client_secret,
    GoogleDriveDesktopClient,
    GoogleDriveError,
)
import modules.utils.google_drive as google_drive_module

pytestmark = pytest.mark.smoke


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
        return False


class _MemoryCredentialStore:
    def __init__(self, record: Optional[dict[str, Any]] = None) -> None:
        self.record: Optional[dict[str, Any]] = record
        self.saved: Optional[dict[str, Any]] = None
        self.deleted = False

    def load(self) -> Optional[dict[str, Any]]:
        return self.record

    def save(self, token_data: dict[str, Any]) -> None:
        self.saved = dict(token_data)
        self.record = {"refresh_token": token_data["refresh_token"]}

    def delete(self) -> None:
        self.deleted = True
        self.record = None


def _json_response(payload: Any):
    return _Response(json.dumps(payload).encode("utf-8"))


def _connected_client(urlopen: Any, *, clock: Any = lambda: 1_800_000_000.0, store: Optional[_MemoryCredentialStore] = None) -> GoogleDriveDesktopClient:
    client = GoogleDriveDesktopClient(
        "desktop-client.apps.googleusercontent.com",
        client_secret="desktop-client-secret",
        credential_store=store or _MemoryCredentialStore(),
        urlopen=urlopen,
        browser_open=lambda _url: True,
        clock=clock,
    )
    client._tokens = {
        "access_token": "access-token",
        "refresh_token": "refresh-token",
        "expires_at": clock() + 3600,
    }
    return client


def test_default_desktop_client_id_uses_the_bundled_release_value(monkeypatch):
    monkeypatch.delenv("VOSE_GOOGLE_DESKTOP_CLIENT_ID", raising=False)
    monkeypatch.setattr(
        google_drive_module,
        "_BUNDLED_DESKTOP_GOOGLE_CLIENT_ID",
        "1234567890-release.apps.googleusercontent.com",
    )
    assert get_default_desktop_client_id() == "1234567890-release.apps.googleusercontent.com"


def test_default_desktop_client_id_prefers_bundled_release_value_over_stale_environment(monkeypatch):
    monkeypatch.setattr(
        google_drive_module,
        "_BUNDLED_DESKTOP_GOOGLE_CLIENT_ID",
        "1234567890-release.apps.googleusercontent.com",
    )
    monkeypatch.setenv("VOSE_GOOGLE_DESKTOP_CLIENT_ID", "9876543210-stale.apps.googleusercontent.com")
    assert get_default_desktop_client_id() == "1234567890-release.apps.googleusercontent.com"


def test_default_desktop_client_secret_uses_bundled_value_over_environment(monkeypatch):
    monkeypatch.setattr(
        google_drive_module,
        "_BUNDLED_DESKTOP_GOOGLE_CLIENT_SECRET",
        "bundled-desktop-secret",
    )
    monkeypatch.setenv("VOSE_GOOGLE_DESKTOP_CLIENT_SECRET", "stale-secret")
    assert get_default_desktop_client_secret() == "bundled-desktop-secret"


def test_post_form_explains_invalid_desktop_client_id():
    def reject_request(_request, timeout=0):
        raise urllib.error.HTTPError(
            OAUTH_TOKEN_URL,
            401,
            "Unauthorized",
            Message(),
            io.BytesIO(b'{"error":"invalid_client","error_description":"The OAuth client was not found."}'),
        )

    client = GoogleDriveDesktopClient(
        "desktop-client.apps.googleusercontent.com",
        urlopen=reject_request,
    )
    with pytest.raises(GoogleDriveError) as error:
        client._post_form(OAUTH_TOKEN_URL, {"client_id": client.client_id})
    assert error.value.code == "invalid_client"
    assert "invalid_client" in str(error.value)
    assert "Client ID" in str(error.value)
    assert "Client Secret" in str(error.value)
    assert "同じ" in str(error.value)
    assert "Web application" in str(error.value)
    assert "削除済み" in str(error.value)


def test_post_form_explains_when_google_requires_desktop_client_secret():
    def reject_request(_request, timeout=0):
        raise urllib.error.HTTPError(
            OAUTH_TOKEN_URL,
            401,
            "Unauthorized",
            Message(),
            io.BytesIO(b'{"error":"invalid_request","error_description":"client_secret is missing"}'),
        )

    client = GoogleDriveDesktopClient(
        "desktop-client.apps.googleusercontent.com",
        client_secret="desktop-client-secret",
        urlopen=reject_request,
    )
    with pytest.raises(GoogleDriveError) as error:
        client._post_form(OAUTH_TOKEN_URL, {"client_id": client.client_id})
    assert error.value.code == "OAUTH_CLIENT_SECRET_REQUIRED"
    assert "client_secret" in str(error.value)
    assert "Desktop app" in str(error.value)


def test_release_workflow_bundles_desktop_client_id_and_secret():
    from pathlib import Path

    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github" / "workflows" / "release.yml"
    ).read_text(encoding="utf-8")
    config_step = workflow.split(
        "- name: Configure Desktop Google Drive OAuth client", 1
    )[1].split(
        "- name: Package with PyInstaller", 1
    )[0]

    assert "VOSE_GOOGLE_DESKTOP_CLIENT_ID" in config_step
    assert "if not client_id:" in config_step
    assert "application type 'Desktop app'" in config_step
    assert "not client_id.isascii()" in config_step
    assert "contains invalid characters" in config_step
    assert "Using the built-in Desktop OAuth client ID" not in config_step
    assert "secrets.VOSE_GOOGLE_DESKTOP_CLIENT_SECRET" in config_step
    assert "if not client_secret:" in config_step
    assert "client_secret.isascii()" not in config_step
    assert "DESKTOP_GOOGLE_CLIENT_SECRET" in config_step


def test_desktop_client_requests_only_drive_file_scope_and_requires_client_id():
    client = GoogleDriveDesktopClient("", credential_store=_MemoryCredentialStore())
    with pytest.raises(GoogleDriveError, match="VOSE_GOOGLE_DESKTOP_CLIENT_ID"):
        client.connect()


def test_desktop_token_exchange_requires_configured_client_secret(monkeypatch):
    monkeypatch.setattr(google_drive_module, "_BUNDLED_DESKTOP_GOOGLE_CLIENT_SECRET", "")
    monkeypatch.delenv("VOSE_GOOGLE_DESKTOP_CLIENT_SECRET", raising=False)
    client = GoogleDriveDesktopClient(
        "desktop-client.apps.googleusercontent.com",
        credential_store=_MemoryCredentialStore(),
    )
    with pytest.raises(GoogleDriveError) as error:
        client._require_client_secret()
    assert error.value.code == "CLIENT_SECRET_MISSING"
    assert "VOSE_GOOGLE_DESKTOP_CLIENT_SECRET" in str(error.value)


def test_keyring_unavailable_never_falls_back_to_plaintext():
    class _Backend:
        priority = 0

    class _FakeKeyring:
        @staticmethod
        def get_keyring():
            return _Backend()

    store = GoogleDriveCredentialStore(keyring_module=_FakeKeyring)
    with pytest.raises(GoogleDriveError) as error:
        store.save({"refresh_token": "sensitive"})
    assert error.value.code == "KEYRING_UNAVAILABLE"


def test_access_token_refresh_uses_session_refresh_token_without_os_keyring():
    calls = []

    def fake_urlopen(request, timeout=0):
        calls.append(request)
        body = urllib.parse.parse_qs(request.data.decode("ascii"))
        assert body["grant_type"] == ["refresh_token"]
        assert body["refresh_token"] == ["session-refresh"]
        return _json_response({"access_token": "refreshed", "expires_in": 3600})

    now = 1_800_000_000.0
    client = _connected_client(fake_urlopen, clock=lambda: now)
    client._tokens = {
        "access_token": "expired",
        "refresh_token": "session-refresh",
        "expires_at": now - 10,
    }
    assert client.get_access_token() == "refreshed"
    assert len(calls) == 1


def test_list_projects_returns_only_vos_files_in_app_folder():
    def fake_urlopen(request, timeout=0):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query).get("q", [""])[0]
        assert "'folder-1' in parents" in query
        return _json_response({
            "files": [
                {"id": "a", "name": "Song.vos", "modifiedTime": "2026-12-06T00:00:00Z"},
                {"id": "b", "name": "notes.txt", "modifiedTime": "2026-12-07T00:00:00Z"},
                {"id": "c", "name": "backup.VOS", "modifiedTime": "2026-12-07T01:00:00Z"},
            ],
        })

    client = _connected_client(fake_urlopen)
    client.folder_id = "folder-1"
    projects = client.list_projects()
    assert [item["id"] for item in projects] == ["c", "a"]


def test_drive_save_creates_a_new_versioned_snapshot_without_overwriting():
    calls = []

    def fake_urlopen(request, timeout=0):
        calls.append(request)
        if request.full_url.startswith(DRIVE_API + "/files?"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query).get("q", [""])[0]
            assert "'folder-1' in parents" in query
            return _json_response({
                "files": [{"id": "old", "name": "Song.vos", "modifiedTime": "2026-12-01T00:00:00Z"}],
            })
        if request.full_url.startswith(DRIVE_UPLOAD_API + "/files?"):
            assert request.get_method() == "POST"
            assert b"Song (" in request.data
            assert b"VO-SE Projects" not in request.data
            return _json_response({"id": "new", "name": "Song (20261207_010203_123456).vos"})
        raise AssertionError(f"Unexpected URL: {request.full_url}")

    client = _connected_client(fake_urlopen)
    client.folder_id = "folder-1"
    saved = client.save_project_bytes("Song.vos", bytes.fromhex("504b0304") + b" project bytes")
    assert saved["id"] == "new"
    assert saved["name"].startswith("Song (")
    assert saved["name"].endswith(".vos")
    assert all(call.get_method() != "PATCH" for call in calls)


def test_download_checks_extension_and_returns_vos_bytes():
    requests = []

    def fake_urlopen(request, timeout=0):
        requests.append(request)
        if "alt=media" in request.full_url:
            return _Response(bytes.fromhex("504b0304") + b"project")
        return _json_response({
            "id": "project-1",
            "name": "Song.vos",
            "mimeType": "application/vnd.vo-se.project+zip",
            "size": "12",
        })

    client = _connected_client(fake_urlopen)
    metadata, payload = client.download_project_bytes("project-1")
    assert metadata["name"] == "Song.vos"
    assert payload.startswith(b"PK")
    assert len(requests) == 2


def test_download_rejects_non_vos_files():
    client = _connected_client(lambda request, timeout=0: _json_response({
        "id": "file-1",
        "name": "notes.txt",
    }))
    with pytest.raises(GoogleDriveError) as error:
        client.download_project_bytes("file-1")
    assert error.value.code == "UNSUPPORTED_FILE"



def test_oauth_loopback_callback_rejects_state_mismatch_and_accepts_valid_state():
    def send_callback(state: str):
        server = google_drive_module._OAuthCallbackServer(
            ("127.0.0.1", 0),
            google_drive_module._OAuthCallbackHandler,
        )
        server.timeout = 2
        server.expected_state = "expected-state"
        server.oauth_result = None
        worker = threading.Thread(target=server.handle_request, daemon=True)
        worker.start()
        try:
            url = (
                f"http://127.0.0.1:{server.server_port}/?"
                + urllib.parse.urlencode({"code": "authorization-code", "state": state})
            )
            with urllib.request.urlopen(url, timeout=3) as response:
                assert response.status == 200
                assert b"VO-SE" in response.read()
            worker.join(timeout=3)
            assert not worker.is_alive()
            return server.oauth_result
        finally:
            server.server_close()

    assert send_callback("wrong-state") == {"error": "state_mismatch"}
    assert send_callback("expected-state") == {"code": "authorization-code"}


@pytest.mark.parametrize(
    ("prompt", "expected_prompt"),
    [(None, None), ("select_account", "select_account")],
)
def test_desktop_oauth_uses_loopback_and_pkce_s256(monkeypatch, prompt, expected_prompt):
    servers = []

    class _FakeServer:
        def __init__(self, address, _handler):
            assert address == ("127.0.0.1", 0)
            self.server_port = 43127
            self.timeout = None
            self.expected_state = ""
            self.oauth_result = None
            servers.append(self)

        def handle_request(self):
            self.oauth_result = {"code": "authorization-code"}

        def server_close(self):
            pass

    browser_urls = []
    token_requests = []

    def fake_browser_open(url):
        browser_urls.append(url)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        assert query["redirect_uri"] == ["http://127.0.0.1:43127"]
        assert query["response_type"] == ["code"]
        assert query["code_challenge_method"] == ["S256"]
        assert query["scope"] == ["https://www.googleapis.com/auth/drive.file"]
        if expected_prompt is None:
            assert "prompt" not in query
        else:
            assert query["prompt"] == [expected_prompt]
        assert len(query["state"][0]) >= 32
        assert len(query["code_challenge"][0]) >= 43
        return True

    def fake_urlopen(request, timeout=0):
        token_requests.append(request)
        assert request.full_url == OAUTH_TOKEN_URL
        form = urllib.parse.parse_qs(request.data.decode("ascii"))
        assert form["grant_type"] == ["authorization_code"]
        assert form["client_secret"] == ["desktop-client-secret"]
        assert form["code"] == ["authorization-code"]
        assert form["redirect_uri"] == ["http://127.0.0.1:43127"]
        assert len(form["code_verifier"][0]) >= 43
        return _json_response({
            "access_token": "access-token",
            "refresh_token": "refresh-token",
            "expires_in": 3600,
        })

    monkeypatch.setattr(google_drive_module, "_OAuthCallbackServer", _FakeServer)
    store = _MemoryCredentialStore()
    client = GoogleDriveDesktopClient(
        "desktop-client.apps.googleusercontent.com",
        client_secret="desktop-client-secret",
        credential_store=store,
        urlopen=fake_urlopen,
        browser_open=fake_browser_open,
        clock=lambda: 1_800_000_000.0,
    )
    assert client.connect(prompt=prompt) is True
    assert len(browser_urls) == 1
    assert len(token_requests) == 1
    assert store.saved is not None
    assert store.saved["refresh_token"] == "refresh-token"


def test_refresh_access_token_includes_desktop_client_secret():
    requests = []

    def fake_urlopen(request, timeout=0):
        requests.append(request)
        form = urllib.parse.parse_qs(request.data.decode("ascii"))
        assert form["grant_type"] == ["refresh_token"]
        assert form["client_secret"] == ["desktop-client-secret-日本"]
        return _json_response({"access_token": "refreshed", "expires_in": 3600})

    client = _connected_client(fake_urlopen)
    client.client_secret = "desktop-client-secret-日本"
    tokens = client._refresh_access_token("refresh-token")
    assert tokens["access_token"] == "refreshed"
    assert len(requests) == 1


def test_disconnect_revokes_refresh_token_before_clearing_local_state():
    store = _MemoryCredentialStore({"refresh_token": "refresh-token"})
    client = _connected_client(
        lambda request, timeout=0: _json_response({}),
        store=store,
    )
    observed = []

    def revoke(url, form):
        observed.append((url, form, client._tokens is not None))
        return {}

    client._post_form = revoke
    client.disconnect()

    assert observed[0][1] == {"token": "refresh-token"}
    assert observed[0][2] is True
    assert client._tokens is None
    assert store.deleted is True


def test_disconnect_clears_keyring_and_session_tokens():
    store = _MemoryCredentialStore({"refresh_token": "refresh-token"})
    client = _connected_client(
        lambda request, timeout=0: _json_response({}),
        store=store,
    )
    client.disconnect()
    assert client._tokens is None
    assert store.deleted is True

def test_default_desktop_client_id_does_not_fall_back_to_an_unverified_default(monkeypatch):
    monkeypatch.delenv("VOSE_GOOGLE_DESKTOP_CLIENT_ID", raising=False)
    monkeypatch.setattr(google_drive_module, "_BUNDLED_DESKTOP_GOOGLE_CLIENT_ID", "")
    assert get_default_desktop_client_id() == ""


def test_desktop_drive_snapshot_save_rejects_a_stale_base_without_uploading():
    calls = []

    def fake_urlopen(request, timeout=0):
        calls.append(request)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query).get("q", [""])[0]
        if "appProperties has" in query:
            return _json_response({
                "files": [{
                    "id": "newer-snapshot",
                    "name": "Song.vos",
                    "createdTime": "2026-12-09T00:00:00Z",
                    "appProperties": {
                        "voseProjectId": "stable-project-uuid",
                        "voseGeneration": "3",
                    },
                }],
            })
        if request.full_url.startswith(DRIVE_UPLOAD_API + "/files?"):
            raise AssertionError("A stale project must not be uploaded")
        return _json_response({"files": []})

    client = _connected_client(fake_urlopen)
    client.folder_id = "folder-1"

    with pytest.raises(GoogleDriveError) as error:
        client.save_project_bytes(
            "Song.vos",
            bytes.fromhex("504b0304") + b"project",
            project_uuid="stable-project-uuid",
            base_snapshot_id="older-snapshot",
        )

    assert error.value.code == "PROJECT_CONFLICT"
    assert not any(call.full_url.startswith(DRIVE_UPLOAD_API + "/files?") for call in calls)


def test_desktop_drive_snapshot_save_advances_generation_for_current_base():
    requests = []

    def fake_urlopen(request, timeout=0):
        requests.append(request)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query).get("q", [""])[0]
        if "appProperties has" in query:
            return _json_response({
                "files": [{
                    "id": "base-snapshot",
                    "name": "Song.vos",
                    "createdTime": "2026-12-08T00:00:00Z",
                    "appProperties": {
                        "voseProjectId": "stable-project-uuid",
                        "voseGeneration": "3",
                    },
                }],
            })
        if request.full_url.startswith(DRIVE_UPLOAD_API + "/files?"):
            body = request.data
            crlf = bytes((13, 10))
            metadata_json = body.split(crlf + crlf, 1)[1].split(crlf + b"--", 1)[0]
            metadata = json.loads(metadata_json.decode("utf-8"))
            assert metadata["appProperties"] == {
                "voseProjectId": "stable-project-uuid",
                "voseGeneration": "4",
            }
            return _json_response({
                "id": "next-snapshot",
                "name": "Song (next).vos",
                "appProperties": metadata["appProperties"],
            })
        return _json_response({"files": []})

    client = _connected_client(fake_urlopen)
    client.folder_id = "folder-1"
    saved = client.save_project_bytes(
        "Song.vos",
        bytes.fromhex("504b0304") + b"project",
        project_uuid="stable-project-uuid",
        base_snapshot_id="base-snapshot",
    )
    assert saved["id"] == "next-snapshot"
    assert saved["appProperties"]["voseGeneration"] == "4"


def test_integrated_engine_builder_embeds_desktop_google_oauth_credentials():
    from pathlib import Path

    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github" / "workflows" / "build-engine.yml"
    ).read_text(encoding="utf-8")
    config_step = workflow.split(
        "- name: Configure Desktop Google Drive OAuth client", 1
    )[1].split(
        '- name: "📦 [Step 8] Package Integrated Executable (PyInstaller)"', 1
    )[0]

    assert "VOSE_GOOGLE_DESKTOP_CLIENT_ID" in config_step
    assert "if not client_id:" in config_step
    assert "application type 'Desktop app'" in config_step
    assert "not client_id.isascii()" in config_step
    assert "contains invalid characters" in config_step
    assert "secrets.VOSE_GOOGLE_DESKTOP_CLIENT_SECRET" in config_step
    assert "if not client_secret:" in config_step
    assert "client_secret.isascii()" not in config_step
    assert "DESKTOP_GOOGLE_CLIENT_SECRET" in config_step

