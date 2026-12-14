export const DEFAULT_GOOGLE_DRIVE_WEB_CLIENT_ID = '332445698015-d71il2mvd2titj98n0vhrtcnhcbe7p36.apps.googleusercontent.com';
const GIS_SCRIPT_URL = 'https://accounts.google.com/gsi/client';
const DRIVE_FILE_SCOPE = 'https://www.googleapis.com/auth/drive.file';
const GIS_LOAD_TIMEOUT_MS = 15000;
let gisLoadPromise = null;

function removeGoogleIdentityScript(script) {
  if (!script) return;
  if (script.dataset) script.dataset.voseGoogleIdentityState = 'failed';
  if (typeof script.remove === 'function') {
    script.remove();
  } else if (script.parentNode) {
    script.parentNode.removeChild(script);
  }
}

function loadGoogleIdentityServices() {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return Promise.reject(new Error('Google Drive認証はブラウザ環境でのみ利用できます。'));
  }
  if (window.google?.accounts?.oauth2) return Promise.resolve(window.google);
  if (gisLoadPromise) return gisLoadPromise;

  // A previous load may have failed while leaving its script element behind.
  // Reusing that failed/finished element would wait for an event that can never
  // fire again, leaving the Drive button in its busy state forever.
  let script = document.querySelector('script[data-vose-google-identity]');
  if (script && script.dataset?.voseGoogleIdentityState !== 'loading') {
    removeGoogleIdentityScript(script);
    script = null;
  }

  let pendingPromise;
  pendingPromise = new Promise((resolve, reject) => {
    let settled = false;
    let timeoutId = null;

    const cleanup = () => {
      if (timeoutId !== null) window.clearTimeout(timeoutId);
    };

    const fail = () => {
      if (settled) return;
      settled = true;
      cleanup();
      removeGoogleIdentityScript(script);
      if (gisLoadPromise === pendingPromise) gisLoadPromise = null;
      reject(new Error('Google認証ライブラリを読み込めませんでした。ネットワーク接続を確認して、もう一度お試しください。'));
    };

    const onLoad = () => {
      if (!window.google?.accounts?.oauth2) {
        fail();
        return;
      }
      if (settled) return;
      settled = true;
      cleanup();
      if (script?.dataset) script.dataset.voseGoogleIdentityState = 'loaded';
      // The global GIS client is now the source of truth; only cache in-flight loads.
      if (gisLoadPromise === pendingPromise) gisLoadPromise = null;
      resolve(window.google);
    };

    try {
      script = script || document.createElement('script');
      script.async = true;
      script.defer = true;
      script.src = GIS_SCRIPT_URL;
      script.dataset.voseGoogleIdentity = 'true';
      script.dataset.voseGoogleIdentityState = 'loading';
      script.addEventListener('load', onLoad, { once: true });
      script.addEventListener('error', fail, { once: true });
      timeoutId = window.setTimeout(fail, GIS_LOAD_TIMEOUT_MS);
      if (!script.parentNode) document.head.appendChild(script);
    } catch (error) {
      fail();
    }
  });

  gisLoadPromise = pendingPromise;
  return pendingPromise;
}

export async function loadGoogleDriveClientId({
  fetchImpl = globalThis.fetch,
  fallbackClientId = DEFAULT_GOOGLE_DRIVE_WEB_CLIENT_ID,
} = {}) {
  if (typeof fetchImpl === 'function') {
    try {
      const response = await Reflect.apply(fetchImpl, globalThis, ['/api/public-config', {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { Accept: 'application/json' },
      }]);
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

// Do not force the account chooser for every reconnect. Google still prompts on the first grant;
// explicit account switching passes "select_account".
export async function requestGoogleDriveAccessToken(clientId, { prompt = '' } = {}) {
  if (typeof clientId !== 'string' || !clientId.trim()) {
    throw new Error('このVO-SE環境ではGoogle Driveログインの準備ができていません。アプリの運営者にお問い合わせください。');
  }
  const google = await loadGoogleIdentityServices();
  return new Promise((resolve, reject) => {
    let settled = false;
    const timeoutId = window.setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error('Google認証の応答がありません。ポップアップを許可して、もう一度接続してください。'));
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

// Revoke the browser-issued access grant when the user explicitly logs out.
// No access or refresh token is written to browser storage.
export async function revokeGoogleDriveAccessToken(accessToken) {
  if (typeof accessToken !== 'string' || !accessToken.trim()) return false;
  try {
    const google = await loadGoogleIdentityServices();
    if (typeof google.accounts?.oauth2?.revoke !== 'function') return false;
    await new Promise((resolve) => {
      google.accounts.oauth2.revoke(accessToken, () => resolve(true));
    });
    return true;
  } catch {
    // Local logout must still complete when Google is offline or GIS cannot load.
    return false;
  }
}

export function isGoogleDriveClientConfigured(clientId) {
  return typeof clientId === 'string' && clientId.trim().endsWith('.apps.googleusercontent.com');
}
