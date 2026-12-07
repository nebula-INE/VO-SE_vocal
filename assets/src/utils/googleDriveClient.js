const DRIVE_API = 'https://www.googleapis.com/drive/v3';
const DRIVE_UPLOAD_API = 'https://www.googleapis.com/upload/drive/v3';
const PROJECT_FOLDER_NAME = 'VO-SE Projects';
const PROJECT_MIME_TYPE = 'application/vnd.vo-se.project+zip';
const FOLDER_MIME_TYPE = 'application/vnd.google-apps.folder';
const MAX_PROJECT_BYTES = 512 * 1024 * 1024;

export class GoogleDriveError extends Error {
  constructor(message, { status = 0, code = 'DRIVE_ERROR' } = {}) {
    super(message);
    this.name = 'GoogleDriveError';
    this.status = status;
    this.code = code;
  }
}

export class GoogleDriveConflictError extends GoogleDriveError {
  constructor(message = 'Google Drive上のプロジェクトが別の端末で更新されています。最新ファイルを開き直してください。') {
    super(message, { status: 412, code: 'DRIVE_CONFLICT' });
    this.name = 'GoogleDriveConflictError';
  }
}

function escapeDriveQuery(value) {
  return String(value).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
}

function normalizeFile(data, etag = null) {
  return {
    id: String(data.id || ''),
    name: String(data.name || ''),
    mimeType: String(data.mimeType || ''),
    modifiedTime: data.modifiedTime || null,
    version: data.version == null ? null : String(data.version),
    size: data.size == null ? null : Number(data.size),
    webViewLink: data.webViewLink || null,
    md5Checksum: data.md5Checksum || null,
    etag: etag || null,
  };
}

export class GoogleDriveClient {
  constructor({ accessToken, fetchImpl = globalThis.fetch, folderName = PROJECT_FOLDER_NAME } = {}) {
    if (typeof accessToken !== 'string' || !accessToken.trim()) {
      throw new GoogleDriveError('Google Driveのアクセストークンがありません。再接続してください。', { code: 'NO_TOKEN' });
    }
    if (typeof fetchImpl !== 'function') {
      throw new GoogleDriveError('この環境ではGoogle Drive APIを利用できません。', { code: 'NO_FETCH' });
    }
    this.accessToken = accessToken;
    this.fetchImpl = fetchImpl;
    this.folderName = folderName;
    this.folderId = null;
  }

  async request(url, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set('Authorization', 'Bearer ' + this.accessToken);
    const response = await this.fetchImpl(url, { ...options, headers });
    if (!response.ok) {
      let detail = '';
      try {
        const payload = await response.json();
        detail = payload?.error?.message || payload?.message || '';
      } catch {
        // Keep the HTTP status as the actionable fallback.
      }
      if (response.status === 412) throw new GoogleDriveConflictError();
      const code = response.status === 401 ? 'AUTH_EXPIRED'
        : response.status === 403 ? 'PERMISSION_DENIED'
          : response.status === 404 ? 'FILE_NOT_FOUND' : 'DRIVE_HTTP_ERROR';
      const message = response.status === 401
        ? 'Google Driveの接続期限が切れました。再接続してください。'
        : response.status === 403
          ? 'Google Driveへのアクセスが拒否されました。Googleアカウントの権限を確認してください。'
          : response.status === 404
            ? 'Google Drive上のファイルまたはフォルダが見つかりません。'
            : detail || 'Google Drive APIでエラーが発生しました (' + response.status + ')。';
      throw new GoogleDriveError(message, { status: response.status, code });
    }
    return response;
  }

  async listFiles(query, fields = 'files(id,name,mimeType,modifiedTime,version,size,webViewLink,md5Checksum),nextPageToken') {
    const files = [];
    let pageToken = '';
    for (let page = 0; page < 10; page += 1) {
      const params = new URLSearchParams({
        q: query,
        pageSize: '100',
        orderBy: 'modifiedTime desc',
        fields,
        spaces: 'drive',
      });
      if (pageToken) params.set('pageToken', pageToken);
      const response = await this.request(DRIVE_API + '/files?' + params.toString());
      const payload = await response.json();
      if (!Array.isArray(payload.files)) {
        throw new GoogleDriveError('Google Driveからファイル一覧を読み取れませんでした。', { code: 'INVALID_RESPONSE' });
      }
      files.push(...payload.files);
      pageToken = payload.nextPageToken || '';
      if (!pageToken) break;
    }
    return files;
  }

  async ensureProjectFolder() {
    if (this.folderId) return this.folderId;
    const query = [
      "name = '" + escapeDriveQuery(this.folderName) + "'",
      "mimeType = '" + FOLDER_MIME_TYPE + "'",
      'trashed = false',
    ].join(' and ');
    const existing = await this.listFiles(query, 'files(id,name,mimeType),nextPageToken');
    if (existing.length > 0) {
      this.folderId = String(existing[0].id);
      return this.folderId;
    }

    const response = await this.request(DRIVE_API + '/files?fields=id,name,mimeType', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: this.folderName, mimeType: FOLDER_MIME_TYPE }),
    });
    const created = await response.json();
    if (!created.id) throw new GoogleDriveError('VO-SE Projectsフォルダを作成できませんでした。', { code: 'FOLDER_CREATE_FAILED' });
    this.folderId = String(created.id);
    return this.folderId;
  }

  async listProjects() {
    const folderId = await this.ensureProjectFolder();
    const query = [
      "'" + escapeDriveQuery(folderId) + "' in parents",
      'trashed = false',
      "name contains '.vos'",
    ].join(' and ');
    const files = await this.listFiles(query);
    return files
      .filter((file) => typeof file.name === 'string' && file.name.toLowerCase().endsWith('.vos'))
      .map((file) => normalizeFile(file))
      .sort((a, b) => String(b.modifiedTime || '').localeCompare(String(a.modifiedTime || '')));
  }

  async getFileMetadata(fileId) {
    if (typeof fileId !== 'string' || !fileId.trim()) {
      throw new GoogleDriveError('DriveファイルIDが不正です。', { code: 'INVALID_FILE_ID' });
    }
    const params = new URLSearchParams({
      fields: 'id,name,mimeType,modifiedTime,version,size,webViewLink,md5Checksum',
    });
    const response = await this.request(DRIVE_API + '/files/' + encodeURIComponent(fileId) + '?' + params.toString());
    return normalizeFile(await response.json(), response.headers.get('etag'));
  }

  async downloadProject(fileId) {
    const metadata = await this.getFileMetadata(fileId);
    if (!metadata.name.toLowerCase().endsWith('.vos')) {
      throw new GoogleDriveError('VO-SEプロジェクト（.vos）以外は開けません。', { code: 'UNSUPPORTED_FILE' });
    }
    const response = await this.request(
      DRIVE_API + '/files/' + encodeURIComponent(fileId) + '?alt=media'
    );
    const blob = await response.blob();
    if (blob.size > MAX_PROJECT_BYTES) {
      throw new GoogleDriveError('Drive上のプロジェクトがサイズ上限を超えています。', { code: 'PROJECT_TOO_LARGE' });
    }
    if (blob.size === 0) {
      throw new GoogleDriveError('Drive上のプロジェクトファイルが空です。', { code: 'EMPTY_PROJECT' });
    }
    return { blob, metadata };
  }

  async saveProject({ name, blob, fileId = null, expectedVersion = null, expectedEtag = null } = {}) {
    const safeName = String(name || '').trim();
    if (!safeName || !safeName.toLowerCase().endsWith('.vos') || /[\\/\\u0000-\\u001f]/.test(safeName)) {
      throw new GoogleDriveError('保存ファイル名は安全な .vos ファイル名にしてください。', { code: 'INVALID_FILE_NAME' });
    }
    if (!(blob instanceof Blob) || blob.size === 0 || blob.size > MAX_PROJECT_BYTES) {
      throw new GoogleDriveError('保存する .vos ファイルが空、またはサイズ上限を超えています。', { code: 'INVALID_PROJECT_BLOB' });
    }

    const folderId = await this.ensureProjectFolder();
    let method = 'POST';
    let endpoint = DRIVE_UPLOAD_API + '/files?uploadType=multipart';
    const metadata = { name: safeName, mimeType: PROJECT_MIME_TYPE };
    const headers = {};
    if (fileId) {
      const current = await this.getFileMetadata(fileId);
      if (expectedVersion == null || String(current.version) !== String(expectedVersion)) {
        throw new GoogleDriveConflictError();
      }
      if (!expectedEtag || !current.etag || current.etag !== expectedEtag) {
        throw new GoogleDriveConflictError('Driveの更新検知情報を確認できません。上書きせず、最新のプロジェクトを開いてください。');
      }
      method = 'PATCH';
      endpoint = DRIVE_UPLOAD_API + '/files/' + encodeURIComponent(fileId) + '?uploadType=multipart';
      headers['If-Match'] = expectedEtag;
    } else {
      metadata.parents = [folderId];
    }

    const boundary = 'vose_' + Math.random().toString(16).slice(2) + Date.now().toString(16);
    const body = new Blob([
      '--' + boundary + '\r\n',
      'Content-Type: application/json; charset=UTF-8\r\n\r\n',
      JSON.stringify(metadata) + '\r\n',
      '--' + boundary + '\r\n',
      'Content-Type: ' + PROJECT_MIME_TYPE + '\r\n\r\n',
      blob,
      '\r\n--' + boundary + '--',
    ], { type: 'multipart/related; boundary=' + boundary });
    headers['Content-Type'] = 'multipart/related; boundary=' + boundary;
    const response = await this.request(
      endpoint + '&fields=id,name,mimeType,modifiedTime,version,size,webViewLink,md5Checksum',
      { method, headers, body }
    );
    const saved = await response.json();
    if (!saved.id || saved.name !== safeName) {
      throw new GoogleDriveError('Google Driveの保存結果を確認できませんでした。', { code: 'SAVE_UNCONFIRMED' });
    }
    return normalizeFile(saved, response.headers.get('etag'));
  }
}

export const GOOGLE_DRIVE_PROJECT_MIME_TYPE = PROJECT_MIME_TYPE;
export const GOOGLE_DRIVE_FOLDER_NAME = PROJECT_FOLDER_NAME;
