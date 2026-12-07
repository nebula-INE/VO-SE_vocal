import assert from 'node:assert/strict';
import test from 'node:test';
import { requestGoogleDriveAccessToken } from '../assets/src/utils/googleDriveAuth.js';

test('preloaded Google Identity Services opens the popup synchronously from the click', async () => {
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  let tokenRequestStarted = false;
  let requestOptions = null;
  let clientConfig = null;

  globalThis.window = {
    setTimeout,
    clearTimeout,
    google: {
      accounts: {
        oauth2: {
          initTokenClient(config) {
            clientConfig = config;
            return {
              requestAccessToken(options) {
                tokenRequestStarted = true;
                requestOptions = options;
                config.callback({
                  access_token: 'short-lived-access-token',
                  expires_in: 3600,
                  scope: 'https://www.googleapis.com/auth/drive.file',
                });
              },
            };
          },
        },
      },
    },
  };

  try {
    const pending = requestGoogleDriveAccessToken('web.apps.googleusercontent.com');
    assert.equal(tokenRequestStarted, true, 'the GIS popup request must start before the caller yields');
    assert.deepEqual(requestOptions, {});
    assert.equal(clientConfig.client_id, 'web.apps.googleusercontent.com');
    assert.equal(clientConfig.scope, 'https://www.googleapis.com/auth/drive.file');
    const token = await pending;
    assert.equal(token.accessToken, 'short-lived-access-token');
    assert.ok(token.expiresAt > Date.now());
  } finally {
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else delete globalThis.window;
  }
});

test('Google sign-in does not require an explicit account chooser prompt', async () => {
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  let requestOptions = null;
  globalThis.window = {
    setTimeout,
    clearTimeout,
    google: {
      accounts: {
        oauth2: {
          initTokenClient(config) {
            return {
              requestAccessToken(options) {
                requestOptions = options;
                config.callback({ access_token: 'token', expires_in: 1800 });
              },
            };
          },
        },
      },
    },
  };

  try {
    const token = await requestGoogleDriveAccessToken('web.apps.googleusercontent.com');
    assert.deepEqual(requestOptions, {});
    assert.equal(token.scope, 'https://www.googleapis.com/auth/drive.file');
  } finally {
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else delete globalThis.window;
  }
});

test('blank OAuth client ids produce an app-setup message', () => {
  assert.throws(
    () => requestGoogleDriveAccessToken(''),
    /アプリ提供元/
  );
});
