const GIS_SCRIPT_URL = 'https://accounts.google.com/gsi/client';
const DRIVE_FILE_SCOPE = 'https://www.googleapis.com/auth/drive.file';
let gisLoadPromise = null;

function loadGoogleIdentityServices() {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return Promise.reject(new Error('Google Drive認証はブラウザ環境でのみ利用できます。'));
  }
  if (window.google?.accounts?.oauth2) return Promise.resolve(window.google);
  if (gisLoadPromise) return gisLoadPromise;

  gisLoadPromise = new Promise((resolve, reject) => {
    const existing = document.querySelector('script[data-vose-google-identity]');
    const script = existing || document.createElement('script');
    const fail = () => {
      gisLoadPromise = null;
      reject(new Error('Google認証ライブラリを読み込めませんでした。ネットワーク接続を確認してください。'));
    };
    script.async = true;
    script.defer = true;
    script.src = GIS_SCRIPT_URL;
    script.dataset.voseGoogleIdentity = 'true';
    script.addEventListener('load', () => {
      if (window.google?.accounts?.oauth2) resolve(window.google);
      else fail();
    }, { once: true });
    script.addEventListener('error', fail, { once: true });
    if (!existing) document.head.appendChild(script);
  });
  return gisLoadPromise;
}

export async function loadGoogleDriveClientId({
  fetchImpl = globalThis.fetch,
  fallbackClientId = '',
} = {}) {
  if (typeof fetchImpl === 'function') {
    try {
      const response = await fetchImpl('/api/public-config', {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { Accept: 'application/json' },
      });
      if (response?.ok) {
        const config = await response.json();
        const runtimeClientId = config?.googleDrive?.webClientId;
        if (isGoogleDriveClientConfigured(runtimeClientId)) return runtimeClientId.trim();
      }
    } catch {
      // Older deployments and standalone dev servers may not expose this endpoint.
    }
  }
  return isGoogleDriveClientConfigured(fallbackClientId) ? fallbackClientId.trim() : '';
}

export function preloadGoogleIdentityServices() {
  return loadGoogleIdentityServices();
}

export async function requestGoogleDriveAccessToken(clientId, { prompt = 'select_account' } = {}) {
  if (typeof clientId !== 'string' || !clientId.trim()) {
    throw new Error('このVO-SE環境ではGoogle Driveログインの準備ができていません。アプリの運営者にお問い合わせください。');
  }
  const google = await loadGoogleIdentityServices();
  return new Promise((resolve, reject) => {
    let settled = false;
    const timeoutId = window.setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error('Google認証の応答がありません。もう一度接続してください。'));
    }, 120000);

    const finish = (callback, value) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timeoutId);
      callback(value);
    };

    try {
      const tokenClient = google.accounts.oauth2.initTokenClient({
        client_id: clientId.trim(),
        scope: DRIVE_FILE_SCOPE,
        callback: (response) => {
          if (response?.error || !response?.access_token) {
            finish(reject, new Error(response?.error_description || response?.error || 'Google Driveの認証に失敗しました。'));
            return;
          }
          const expiresIn = Math.max(60, Number(response.expires_in) || 3600);
          finish(resolve, {
            accessToken: response.access_token,
            expiresAt: Date.now() + expiresIn * 1000,
            scope: response.scope || DRIVE_FILE_SCOPE,
          });
        },
        error_callback: (error) => {
          finish(reject, new Error(error?.message || 'Google認証ウィンドウを開けませんでした。ポップアップ設定を確認してください。'));
        },
      });
      tokenClient.requestAccessToken({ prompt });
    } catch (error) {
      finish(reject, error instanceof Error ? error : new Error(String(error)));
    }
  });
}

export function isGoogleDriveClientConfigured(clientId) {
  return typeof clientId === 'string' && clientId.trim().endsWith('.apps.googleusercontent.com');
}
