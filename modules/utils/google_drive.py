"""Optional, local-first Google Drive storage for desktop VO-SE.

OAuth is a public-client installed-app flow using a loopback redirect and PKCE.
Refresh tokens are stored only through the operating system keyring backend.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Optional, Protocol, cast

try:
    from modules.utils._google_oauth_client_config import (
        DESKTOP_GOOGLE_CLIENT_ID as _BUNDLED_DESKTOP_GOOGLE_CLIENT_ID,
    )
except (ImportError, AttributeError):
    _BUNDLED_DESKTOP_GOOGLE_CLIENT_ID = ""

try:
    from modules.utils._google_oauth_client_config import (
        DESKTOP_GOOGLE_CLIENT_SECRET as _BUNDLED_DESKTOP_GOOGLE_CLIENT_SECRET,
    )
except (ImportError, AttributeError):
    _BUNDLED_DESKTOP_GOOGLE_CLIENT_SECRET = ""

DRIVE_API = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
OAUTH_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
PROJECT_FOLDER_NAME = "VO-SE Projects"
PROJECT_MIME_TYPE = "application/vnd.vo-se.project+zip"
FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"
MAX_PROJECT_BYTES = 512 * 1024 * 1024
TOKEN_SERVICE_NAME = "VO-SE Google Drive"
TOKEN_ACCOUNT_NAME = "desktop-oauth-refresh-token"


def get_default_desktop_client_id() -> str:
    """Return the official bundled client ID, with an environment fallback for source builds."""
    candidate = (
        str(_BUNDLED_DESKTOP_GOOGLE_CLIENT_ID or "").strip()
        or os.environ.get("VOSE_GOOGLE_DESKTOP_CLIENT_ID", "").strip()
    )
    return candidate if candidate.endswith(".apps.googleusercontent.com") else ""


def get_default_desktop_client_secret() -> str:
    """Return the optional Desktop public-client secret for Google's compatibility path."""
    return (
        str(_BUNDLED_DESKTOP_GOOGLE_CLIENT_SECRET or "").strip()
        or os.environ.get("VOSE_GOOGLE_DESKTOP_CLIENT_SECRET", "").strip()
    )


class GoogleDriveError(RuntimeError):
    """A user-actionable Google Drive or OAuth error."""

    def __init__(self, message: str, code: str = "DRIVE_ERROR", status: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class _CredentialStoreProtocol(Protocol):
    """Minimal interface for secure or session-only credential storage."""

    def load(self) -> Optional[dict[str, Any]]:
        ...

    def save(self, token_data: dict[str, Any]) -> None:
        ...

    def delete(self) -> None:
        ...


class GoogleDriveCredentialStore:
    """Access refresh tokens via the platform's configured OS credential backend."""

    def __init__(self, keyring_module: Any = None) -> None:
        self._keyring = keyring_module

    def _backend(self) -> Any:
        if self._keyring is None:
            try:
                import keyring
            except ImportError as exc:
                raise GoogleDriveError(
                    "OS資格情報ストアが利用できません。keyring依存関係をインストールしてください。",
                    code="KEYRING_UNAVAILABLE",
                ) from exc
            self._keyring = keyring
        try:
            backend = self._keyring.get_keyring()
            if float(getattr(backend, "priority", 0) or 0) <= 0:
                raise GoogleDriveError(
                    "OSの資格情報ストアが利用できません。平文ファイルには保存せず、今回の接続中だけ利用します。",
                    code="KEYRING_UNAVAILABLE",
                )
            return backend
        except GoogleDriveError:
            raise
        except Exception as exc:
            raise GoogleDriveError(
                "OSの資格情報ストアを初期化できません。平文ファイルには保存しません。",
                code="KEYRING_UNAVAILABLE",
            ) from exc

    def load(self) -> Optional[dict[str, Any]]:
        self._backend()
        try:
            raw = self._keyring.get_password(TOKEN_SERVICE_NAME, TOKEN_ACCOUNT_NAME)
        except Exception as exc:
            raise GoogleDriveError(
                "OSの資格情報ストアからGoogle Drive認証情報を読み込めません。",
                code="KEYRING_READ_FAILED",
            ) from exc
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, json.JSONDecodeError) as exc:
            raise GoogleDriveError(
                "保存済みのGoogle Drive認証情報が破損しています。再接続してください。",
                code="KEYRING_DATA_INVALID",
            ) from exc
        if not isinstance(value, dict):
            raise GoogleDriveError(
                "保存済みのGoogle Drive認証情報が不正です。再接続してください。",
                code="KEYRING_DATA_INVALID",
            )
        return value

    def save(self, token_data: dict[str, Any]) -> None:
        self._backend()
        refresh_token = token_data.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            raise GoogleDriveError(
                "Googleから長期接続用トークンが返されませんでした。再接続時にアクセス権を確認してください。",
                code="NO_REFRESH_TOKEN",
            )
        payload = json.dumps({
            "refresh_token": refresh_token,
            "saved_at": datetime.now(timezone.utc).isoformat(),
        }, ensure_ascii=False)
        try:
            self._keyring.set_password(TOKEN_SERVICE_NAME, TOKEN_ACCOUNT_NAME, payload)
        except Exception as exc:
            raise GoogleDriveError(
                "OSの資格情報ストアに保存できませんでした。今回はアプリ終了までの接続になります。",
                code="KEYRING_WRITE_FAILED",
            ) from exc

    def delete(self) -> None:
        self._backend()
        try:
            self._keyring.delete_password(TOKEN_SERVICE_NAME, TOKEN_ACCOUNT_NAME)
        except Exception as exc:
            # A missing password is already disconnected; other backend errors
            # must not cause a fallback to plaintext storage.
            error_type = getattr(getattr(self._keyring, "errors", None), "PasswordDeleteError", ())
            if error_type and isinstance(exc, error_type):
                return
            if "password not found" in str(exc).lower() or "no such password" in str(exc).lower():
                return
            raise GoogleDriveError(
                "OSの資格情報ストアから認証情報を削除できませんでした。",
                code="KEYRING_DELETE_FAILED",
            ) from exc


class _OAuthCallbackServer(HTTPServer):
    """Loopback OAuth receiver with explicitly typed request state."""

    expected_state: str
    oauth_result: Optional[dict[str, str]]


class _OAuthCallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        server = cast(_OAuthCallbackServer, self.server)
        remote = self.client_address[0]
        if remote not in {"127.0.0.1", "::1"} or self.path.split("?", 1)[0] != "/":
            self.send_error(404)
            return
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        state = query.get("state", [""])[0]
        expected = getattr(server, "expected_state", "")
        if not secrets.compare_digest(state, expected):
            server.oauth_result = {"error": "state_mismatch"}
        elif query.get("error"):
            server.oauth_result = {"error": query["error"][0]}
        else:
            code = query.get("code", [""])[0]
            server.oauth_result = {"code": code} if code else {"error": "missing_code"}

        body = (
            "<!doctype html><meta charset=utf-8><title>VO-SE</title>"
            "<main style='font:16px system-ui;max-width:36rem;margin:12vh auto;padding:1rem'>"
            "<h2>VO-SEへの接続を確認しました</h2>"
            "<p>このブラウザ画面を閉じて、VO-SEへ戻ってください。</p></main>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *args: Any) -> None:
        # OAuth authorization codes and state must never enter application logs.
        return


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


class GoogleDriveDesktopClient:
    """User-visible .vos snapshots in My Drive/VO-SE Projects."""

    def __init__(
        self,
        client_id: Optional[str] = None,
        *,
        client_secret: Optional[str] = None,
        credential_store: Optional[_CredentialStoreProtocol] = None,
        urlopen: Callable[..., Any] = urllib.request.urlopen,
        browser_open: Callable[[str], bool] = webbrowser.open,
        clock: Callable[[], float] = time.time,
        auth_timeout: int = 180,
    ) -> None:
        self.client_id = (
            str(client_id).strip()
            if client_id is not None
            else get_default_desktop_client_id()
        )
        self.client_secret = (
            str(client_secret).strip()
            if client_secret is not None
            else get_default_desktop_client_secret()
        )
        self.credential_store = credential_store or GoogleDriveCredentialStore()
        self._urlopen = urlopen
        self._browser_open = browser_open
        self._clock = clock
        self.auth_timeout = max(30, int(auth_timeout))
        self._tokens: Optional[dict[str, Any]] = None
        self.folder_id: Optional[str] = None
        self.credential_storage_available = False
        self.credential_storage_warning = ""

    def _require_client_id(self) -> str:
        if not self.client_id:
            raise GoogleDriveError(
                "このDesktop版にはGoogle Drive用のOAuthクライアントIDが設定されていません。運営者はGoogle Cloudで「Desktop app」型クライアントを作成し、GitHub Actions VariablesのVOSE_GOOGLE_DESKTOP_CLIENT_IDに登録してから再ビルドしてください。",
                code="CLIENT_ID_MISSING",
            )
        return self.client_id

    def _post_form(self, url: str, form: dict[str, str]) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            data=urllib.parse.urlencode(form).encode("ascii"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with self._urlopen(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read().decode("utf-8"))
            except Exception:
                body = {}
            message = body.get("error_description") or body.get("error") or f"HTTP {exc.code}"
            error_code = str(body.get("error") or "OAUTH_HTTP_ERROR")
            if error_code == "invalid_client":
                message = (
                    "GoogleがDesktop OAuthのClient IDを拒否しました（invalid_client）。"
                    "Google Cloudで有効な「Desktop app」型OAuthクライアントが存在し、"
                    "Actions VariablesのVOSE_GOOGLE_DESKTOP_CLIENT_IDと完全一致しているか確認してください。"
                    "Web application用ID、削除済みクライアント、入力ミスのあるIDでは認証できません。"
                    "Client IDとDesktop app用Client Secretは、同じOAuthクライアントから取得した組み合わせを使用してください。"
                    "Client IDを修正した場合はActions VariablesとSecretsを更新して再ビルドしてください。"
                )
            elif "client_secret is missing" in str(message).casefold():
                message = (
                    "GoogleのトークンエンドポイントがClient Secretを要求しました。"
                    "Google公式仕様ではDesktop appのClient Secretは任意ですが、"
                    "この環境では互換性のため同じDesktop appから取得したSecretで再試行します。"
                )
                error_code = "OAUTH_CLIENT_SECRET_REQUIRED"
            raise GoogleDriveError(
                f"Google認証サーバーが要求を拒否しました: {message}",
                code=error_code,
                status=exc.code,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise GoogleDriveError(
                f"Google認証サーバーへ接続できません: {exc}",
                code="OAUTH_NETWORK_ERROR",
            ) from exc
        if not isinstance(payload, dict):
            raise GoogleDriveError("Google認証サーバーの応答形式が不正です。", code="OAUTH_RESPONSE_INVALID")
        if payload.get("error"):
            raise GoogleDriveError(
                str(payload.get("error_description") or payload["error"]),
                code=str(payload["error"]),
            )
        return payload

    def _post_token_form_with_secret_fallback(self, form: dict[str, str]) -> dict[str, Any]:
        """Try the documented public-client request first, then the optional Desktop secret."""
        try:
            return self._post_form(OAUTH_TOKEN_URL, form)
        except GoogleDriveError as exc:
            if exc.code != "OAUTH_CLIENT_SECRET_REQUIRED" or not self.client_secret:
                raise
            compatible_form = dict(form)
            compatible_form["client_secret"] = self.client_secret
            return self._post_form(OAUTH_TOKEN_URL, compatible_form)

    def _authorize_interactively(self, prompt: Optional[str] = None) -> dict[str, Any]:
        client_id = self._require_client_id()
        code_verifier = _b64url(secrets.token_bytes(48))
        code_challenge = _b64url(hashlib.sha256(code_verifier.encode("ascii")).digest())
        state = secrets.token_urlsafe(32)
        server = _OAuthCallbackServer(("127.0.0.1", 0), _OAuthCallbackHandler)
        server.timeout = 0.5
        server.expected_state = state
        server.oauth_result = None
        redirect_uri = f"http://127.0.0.1:{server.server_port}"
        authorization_params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": DRIVE_FILE_SCOPE,
            "access_type": "offline",
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        # Normal login relies on Google's existing grant and does not force a
        # consent screen. Account switching explicitly requests select_account.
        if prompt:
            if prompt != "select_account":
                raise GoogleDriveError("OAuth promptの指定が不正です。", code="INVALID_OAUTH_PROMPT")
            authorization_params["prompt"] = prompt
        query = urllib.parse.urlencode(authorization_params)
        authorization_url = OAUTH_AUTH_URL + "?" + query
        try:
            if not self._browser_open(authorization_url):
                raise GoogleDriveError(
                    "既定のブラウザを開けませんでした。ブラウザ設定を確認してください。",
                    code="BROWSER_OPEN_FAILED",
                )
            deadline = self._clock() + self.auth_timeout
            while self._clock() < deadline and server.oauth_result is None:
                server.handle_request()
            result = server.oauth_result
        finally:
            server.server_close()

        if not isinstance(result, dict):
            raise GoogleDriveError(
                "Google認証がタイムアウトしました。もう一度接続してください。",
                code="OAUTH_TIMEOUT",
            )
        if result.get("error"):
            error_code = str(result["error"])
            message = (
                "Google Driveへのアクセスがキャンセルされました。"
                if error_code == "access_denied"
                else "Google認証の応答を検証できませんでした。"
            )
            raise GoogleDriveError(message, code=error_code)
        code = str(result.get("code") or "")
        if not code:
            raise GoogleDriveError("Google認証コードを取得できませんでした。", code="OAUTH_CODE_MISSING")

        token_data = self._post_token_form_with_secret_fallback({
            "client_id": client_id,
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        })
        access_token = token_data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise GoogleDriveError("Googleからアクセストークンが返されませんでした。", code="OAUTH_TOKEN_MISSING")
        tokens = {
            "access_token": access_token,
            "refresh_token": token_data.get("refresh_token"),
            "expires_at": self._clock() + max(60, int(token_data.get("expires_in") or 3600)),
            "scope": token_data.get("scope") or DRIVE_FILE_SCOPE,
        }
        self._tokens = tokens
        try:
            self.credential_store.save(tokens)
            self.credential_storage_available = True
            self.credential_storage_warning = ""
        except GoogleDriveError as exc:
            self.credential_storage_available = False
            self.credential_storage_warning = str(exc)
        return tokens

    def _refresh_access_token(self, refresh_token: str) -> dict[str, Any]:
        token_data = self._post_token_form_with_secret_fallback({
            "client_id": self._require_client_id(),
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        })
        access_token = token_data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise GoogleDriveError("Googleから更新用アクセストークンが返されませんでした。", code="OAUTH_REFRESH_INVALID")
        tokens = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": self._clock() + max(60, int(token_data.get("expires_in") or 3600)),
            "scope": token_data.get("scope") or DRIVE_FILE_SCOPE,
        }
        self._tokens = tokens
        return tokens

    def get_access_token(
        self,
        *,
        interactive: bool = False,
        prompt: Optional[str] = None,
    ) -> str:
        if self._tokens:
            if float(self._tokens.get("expires_at", 0)) > self._clock() + 60:
                return str(self._tokens["access_token"])
            in_memory_refresh = self._tokens.get("refresh_token")
            if isinstance(in_memory_refresh, str) and in_memory_refresh:
                try:
                    tokens = self._refresh_access_token(in_memory_refresh)
                    return str(tokens["access_token"])
                except GoogleDriveError as exc:
                    if exc.code != "invalid_grant":
                        raise
                    self._tokens = None

        stored: Optional[dict[str, Any]] = None
        try:
            stored = self.credential_store.load()
            self.credential_storage_available = True
            self.credential_storage_warning = ""
        except GoogleDriveError as exc:
            self.credential_storage_available = False
            self.credential_storage_warning = str(exc)

        if stored and isinstance(stored.get("refresh_token"), str):
            try:
                tokens = self._refresh_access_token(stored["refresh_token"])
                return str(tokens["access_token"])
            except GoogleDriveError as exc:
                if exc.code not in {"invalid_grant", "KEYRING_READ_FAILED"}:
                    raise
                try:
                    self.credential_store.delete()
                except GoogleDriveError:
                    pass
                if not interactive:
                    raise GoogleDriveError(
                        "Google Driveの接続期限が切れました。再接続してください。",
                        code="AUTH_EXPIRED",
                    ) from exc

        if not interactive:
            raise GoogleDriveError(
                "Google Driveに接続されていません。先に「Google Driveに接続」を実行してください。",
                code="NOT_CONNECTED",
            )
        tokens = self._authorize_interactively(prompt=prompt)
        return str(tokens["access_token"])

    def connect(self, *, prompt: Optional[str] = None) -> bool:
        self.get_access_token(interactive=True, prompt=prompt)
        return self.credential_storage_available

    def disconnect(self) -> None:
        tokens = self._tokens
        if tokens is None:
            try:
                tokens = self.credential_store.load()
            except GoogleDriveError:
                tokens = None
        token_to_revoke = None
        if tokens:
            token_to_revoke = tokens.get("refresh_token") or tokens.get("access_token")

        # Revoke while credentials are still available. The revoke endpoint
        # uses its own form token parameter and does not need an API bearer token.
        if token_to_revoke:
            try:
                self._post_form(OAUTH_REVOKE_URL, {"token": str(token_to_revoke)})
            except GoogleDriveError:
                # Clear local credentials even if the network is unavailable.
                pass

        self._tokens = None
        self.folder_id = None
        try:
            self.credential_store.delete()
        except GoogleDriveError:
            # Do not retain a plaintext fallback or a local copy of the refresh token.
            pass

    def _api_request(
        self,
        url: str,
        *,
        method: str = "GET",
        data: Optional[bytes] = None,
        headers: Optional[dict[str, str]] = None,
        max_bytes: int = MAX_PROJECT_BYTES,
    ) -> bytes:
        access_token = self.get_access_token(interactive=False)
        request_headers = {"Authorization": "Bearer " + access_token}
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
        try:
            with self._urlopen(request, timeout=90) as response:
                raw = response.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read().decode("utf-8"))
                detail = body.get("error", {}).get("message") or body.get("error_description") or ""
            except Exception:
                detail = ""
            code = "AUTH_EXPIRED" if exc.code == 401 else (
                "PERMISSION_DENIED" if exc.code == 403 else "DRIVE_HTTP_ERROR"
            )
            message = (
                "Google Driveの接続期限が切れました。再接続してください。"
                if exc.code == 401
                else "Google Driveへのアクセスが拒否されました。Drive APIの設定と権限を確認してください。"
                if exc.code == 403
                else detail or f"Google Drive APIエラー (HTTP {exc.code})"
            )
            raise GoogleDriveError(message, code=code, status=exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GoogleDriveError(f"Google Driveへ接続できません: {exc}", code="DRIVE_NETWORK_ERROR") from exc
        if len(raw) > max_bytes:
            raise GoogleDriveError("Google Driveのデータがサイズ上限を超えています。", code="PROJECT_TOO_LARGE")
        return raw

    @staticmethod
    def _escape_query(value: str) -> str:
        return value.replace("\\", "\\\\").replace("'", "\\'")

    def _list_files(self, query: str, fields: str = "files(id,name,mimeType,modifiedTime,createdTime,size,version,appProperties),nextPageToken") -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        page_token = ""
        for _ in range(10):
            params = {
                "q": query,
                "pageSize": "100",
                "orderBy": "modifiedTime desc",
                "fields": fields,
                "spaces": "drive",
            }
            if page_token:
                params["pageToken"] = page_token
            url = DRIVE_API + "/files?" + urllib.parse.urlencode(params)
            payload = json.loads(self._api_request(url, max_bytes=10 * 1024 * 1024).decode("utf-8"))
            batch = payload.get("files")
            if not isinstance(batch, list):
                raise GoogleDriveError("Google Driveの一覧応答が不正です。", code="DRIVE_RESPONSE_INVALID")
            files.extend(item for item in batch if isinstance(item, dict))
            page_token = str(payload.get("nextPageToken") or "")
            if not page_token:
                break
        return files

    def _ensure_project_folder(self) -> str:
        if self.folder_id:
            return self.folder_id
        query = (
            "name = '" + self._escape_query(PROJECT_FOLDER_NAME) + "' and "
            "mimeType = '" + FOLDER_MIME_TYPE + "' and trashed = false"
        )
        matches = self._list_files(query, "files(id,name,mimeType),nextPageToken")
        if matches:
            self.folder_id = str(matches[0].get("id") or "")
            if self.folder_id:
                return self.folder_id
        body = json.dumps({
            "name": PROJECT_FOLDER_NAME,
            "mimeType": FOLDER_MIME_TYPE,
        }).encode("utf-8")
        raw = self._api_request(
            DRIVE_API + "/files?fields=id,name,mimeType",
            method="POST",
            data=body,
            headers={"Content-Type": "application/json; charset=UTF-8"},
        )
        payload = json.loads(raw.decode("utf-8"))
        folder_id = payload.get("id")
        if not isinstance(folder_id, str) or not folder_id:
            raise GoogleDriveError("VO-SE Projectsフォルダを作成できませんでした。", code="FOLDER_CREATE_FAILED")
        self.folder_id = folder_id
        return folder_id

    def list_projects(self) -> list[dict[str, Any]]:
        folder_id = self._ensure_project_folder()
        query = "'" + self._escape_query(folder_id) + "' in parents and trashed = false"
        results = self._list_files(query)
        projects = [
            item for item in results
            if isinstance(item.get("name"), str) and item["name"].lower().endswith(".vos")
        ]
        projects.sort(key=lambda item: str(item.get("modifiedTime") or ""), reverse=True)
        return projects

    def list_project_versions(self, project_uuid: str) -> list[dict[str, Any]]:
        """Return immutable Drive snapshots belonging to one stable VO-SE project."""
        if not isinstance(project_uuid, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,80}", project_uuid):
            raise GoogleDriveError("DriveプロジェクトIDが不正です。", code="INVALID_PROJECT_ID")
        folder_id = self._ensure_project_folder()
        query = (
            "'" + self._escape_query(folder_id) + "' in parents and "
            "appProperties has { key='voseProjectId' and value='"
            + self._escape_query(project_uuid) + "' } and trashed = false"
        )
        versions = self._list_files(query)
        projects = [
            item for item in versions
            if isinstance(item.get("name"), str) and item["name"].lower().endswith(".vos")
        ]
        projects.sort(
            key=lambda item: (
                int((item.get("appProperties") or {}).get("voseGeneration") or 0),
                str(item.get("createdTime") or item.get("modifiedTime") or ""),
            ),
            reverse=True,
        )
        return projects

    def save_project_bytes(
        self,
        name: str,
        project_bytes: bytes,
        *,
        project_uuid: str | None = None,
        base_snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        safe_name = str(name or "").strip()
        if not safe_name.lower().endswith(".vos") or "/" in safe_name or "\\" in safe_name or any(ord(c) < 32 for c in safe_name):
            raise GoogleDriveError("保存ファイル名は安全な .vos ファイル名にしてください。", code="INVALID_FILE_NAME")
        if not isinstance(project_bytes, bytes) or not project_bytes or len(project_bytes) > MAX_PROJECT_BYTES:
            raise GoogleDriveError("保存する .vos ファイルが空、またはサイズ上限を超えています。", code="INVALID_PROJECT")
        folder_id = self._ensure_project_folder()
        existing = self.list_projects()
        if any(str(item.get("name", "")).lower() == safe_name.lower() for item in existing):
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
            safe_name = safe_name[:-4] + " (" + timestamp + ").vos"

        safe_project_uuid = (
            project_uuid
            if isinstance(project_uuid, str) and re.fullmatch(r"[A-Za-z0-9-]{1,80}", project_uuid)
            else ""
        )
        app_properties: dict[str, str] = {}
        if safe_project_uuid:
            versions = self.list_project_versions(safe_project_uuid)
            latest = versions[0] if versions else None
            if latest and (not base_snapshot_id or str(latest.get("id") or "") != base_snapshot_id):
                raise GoogleDriveError(
                    "別の端末またはタブで新しいプロジェクト版が保存されています。Drive一覧を更新し、最新の版を開いてから保存してください。現在の編集内容は変更されていません。",
                    code="PROJECT_CONFLICT",
                )
            generation = int((latest or {}).get("appProperties", {}).get("voseGeneration") or 1) + 1 if latest else 1
            app_properties = {
                "voseProjectId": safe_project_uuid,
                "voseGeneration": str(generation),
            }

        boundary = "vose_" + secrets.token_hex(16)
        metadata_payload: dict[str, Any] = {
            "name": safe_name,
            "mimeType": PROJECT_MIME_TYPE,
            "parents": [folder_id],
        }
        if app_properties:
            metadata_payload["appProperties"] = app_properties
        metadata = json.dumps(metadata_payload, ensure_ascii=False).encode("utf-8")
        multipart = (
            b"--" + boundary.encode("ascii") + b"\r\n"
            b"Content-Type: application/json; charset=UTF-8\r\n\r\n"
            + metadata + b"\r\n"
            b"--" + boundary.encode("ascii") + b"\r\n"
            b"Content-Type: " + PROJECT_MIME_TYPE.encode("ascii") + b"\r\n\r\n"
            + project_bytes + b"\r\n"
            b"--" + boundary.encode("ascii") + b"--"
        )
        url = DRIVE_UPLOAD_API + "/files?" + urllib.parse.urlencode({
            "uploadType": "multipart",
            "fields": "id,name,mimeType,modifiedTime,createdTime,size,version,appProperties",
        })
        raw = self._api_request(
            url,
            method="POST",
            data=multipart,
            headers={"Content-Type": "multipart/related; boundary=" + boundary},
            max_bytes=2 * 1024 * 1024,
        )
        result = json.loads(raw.decode("utf-8"))
        if not result.get("id"):
            raise GoogleDriveError("Google Driveの保存結果を確認できませんでした。", code="SAVE_UNCONFIRMED")
        return result

    def download_project_bytes(self, file_id: str) -> tuple[dict[str, Any], bytes]:
        if not file_id or not isinstance(file_id, str):
            raise GoogleDriveError("DriveファイルIDが不正です。", code="INVALID_FILE_ID")
        metadata_params = urllib.parse.urlencode({
            "fields": "id,name,mimeType,modifiedTime,createdTime,size,version,appProperties",
        })
        metadata = json.loads(self._api_request(
            DRIVE_API + "/files/" + urllib.parse.quote(file_id, safe="") + "?" + metadata_params,
            max_bytes=1024 * 1024,
        ).decode("utf-8"))
        name = str(metadata.get("name") or "")
        if not name.lower().endswith(".vos"):
            raise GoogleDriveError("VO-SEプロジェクト（.vos）以外は開けません。", code="UNSUPPORTED_FILE")
        size = metadata.get("size")
        if size is not None and int(size) > MAX_PROJECT_BYTES:
            raise GoogleDriveError("Drive上のプロジェクトがサイズ上限を超えています。", code="PROJECT_TOO_LARGE")
        payload = self._api_request(
            DRIVE_API + "/files/" + urllib.parse.quote(file_id, safe="") + "?alt=media",
            max_bytes=MAX_PROJECT_BYTES,
        )
        if not payload:
            raise GoogleDriveError("Drive上のプロジェクトファイルが空です。", code="EMPTY_PROJECT")
        return metadata, payload
