import assert from 'node:assert/strict';
import test from 'node:test';
import {
  loadGoogleDriveClientId,
  isGoogleDriveClientConfigured,
  preloadGoogleIdentityServices,
  requestGoogleDriveAccessToken,
  revokeGoogleDriveAccessToken,
  DEFAULT_GOOGLE_DRIVE_WEB_CLIENT_ID,
} from '../assets/src/utils/googleDriveAuth.js';

test('Client ID lookup calls browser fetch with the Window receiver', async () => {
  const previousFetch = globalThis.fetch;
  const clientId = '1234567890-window-context.apps.googleusercontent.com';
  let receiver;
  globalThis.fetch = function windowBoundFetch() {
    receiver = this;
    if (this !== globalThis) {
      throw new TypeError('Can only call Window.fetch on instances of Window');
    }
    return Promise.resolve(new Response(JSON.stringify({ googleDrive: { webClientId: clientId } }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }));
  };

  try {
    const result = await loadGoogleDriveClientId({ fallbackClientId: '' });
    assert.equal(result, clientId);
    assert.equal(receiver, globalThis);
  } finally {
    globalThis.fetch = previousFetch;
  }
});

test('Web Drive login loads the centrally configured public OAuth client ID', async () => {
  const clientId = '1234567890-example.apps.googleusercontent.com';
  const result = await loadGoogleDriveClientId({
    fetchImpl: async (url, options) => {
      assert.equal(url, '/api/public-config');
      assert.equal(options.cache, 'no-store');
      assert.equal(options.credentials, 'same-origin');
      return new Response(JSON.stringify({ googleDrive: { webClientId: clientId } }), {
        status: 200, headers: { 'Content-Type': 'application/json' },
      });
    },
  });
  assert.equal(result, clientId);
});

test('Web Drive login falls back to build-time config if the API is unavailable', async () => {
  const clientId = '1234567890-fallback.apps.googleusercontent.com';
  const result = await loadGoogleDriveClientId({
    fallbackClientId: clientId,
    fetchImpl: async () => { throw new Error('API unavailable'); },
  });
  assert.equal(result, clientId);
});

test('Static Web hosting keeps Drive login configured when /api/public-config is unavailable', async () => {
  const result = await loadGoogleDriveClientId({
    fetchImpl: async () => { throw new Error('Netlify static hosting has no Node API route'); },
  });
  assert.equal(result, DEFAULT_GOOGLE_DRIVE_WEB_CLIENT_ID);
  assert.equal(isGoogleDriveClientConfigured(result), true);
});

test('Static Web hosting still uses the publisher client ID when API returns an SPA fallback page', async () => {
  const result = await loadGoogleDriveClientId({
    fetchImpl: async () => new Response('<!doctype html><html></html>', { status: 200 }),
  });
  assert.equal(result, DEFAULT_GOOGLE_DRIVE_WEB_CLIENT_ID);
});

test('Web Drive login rejects malformed OAuth client IDs', async () => {
  const result = await loadGoogleDriveClientId({
    fallbackClientId: '',
    fetchImpl: async () => new Response(JSON.stringify({
      googleDrive: { webClientId: 'also-invalid' },
    }), { status: 200 }),
  });
  assert.equal(result, '');
  assert.equal(isGoogleDriveClientConfigured(''), false);
  assert.equal(isGoogleDriveClientConfigured('123.apps.googleusercontent.com'), true);
});

test('Google Identity Services removes a failed script and allows a clean retry', async () => {
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const previousDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const scripts = [];

  class FakeScript {
    constructor() {
      this.dataset = {};
      this.listeners = new Map();
      this.parentNode = null;
      this.removed = false;
    }
    addEventListener(type, callback) {
      this.listeners.set(type, callback);
    }
    remove() {
      this.removed = true;
      this.parentNode = null;
    }
    dispatch(type) {
      this.listeners.get(type)?.();
    }
  }

  const fakeDocument = {
    querySelector: () => scripts.find((script) => !script.removed) || null,
    createElement: (tag) => {
      assert.equal(tag, 'script');
      return new FakeScript();
    },
    head: {
      appendChild: (script) => {
        script.parentNode = fakeDocument.head;
        scripts.push(script);
      },
      removeChild: (script) => script.remove(),
    },
  };

  globalThis.window = {
    google: undefined,
    setTimeout,
    clearTimeout,
  };
  globalThis.document = fakeDocument;

  try {
    const failedLoad = preloadGoogleIdentityServices();
    const failedScript = scripts[0];
    assert.ok(failedScript);
    failedScript.dispatch('error');
    await assert.rejects(failedLoad, /ネットワーク接続/);
    assert.equal(failedScript.removed, true);

    const retryLoad = preloadGoogleIdentityServices();
    const retryScript = scripts[1];
    assert.ok(retryScript);
    assert.notEqual(retryScript, failedScript);
    globalThis.window.google = { accounts: { oauth2: {} } };
    retryScript.dispatch('load');
    assert.equal(await retryLoad, globalThis.window.google);
  } finally {
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else delete globalThis.window;
    if (previousDocument) Object.defineProperty(globalThis, 'document', previousDocument);
    else delete globalThis.document;
  }
});

test('Google Identity Services rejects a script that never finishes loading', async () => {
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const previousDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  let timeoutCallback;
  let appendedScript;

  const fakeScript = {
    dataset: {},
    parentNode: null,
    listeners: new Map(),
    addEventListener(type, callback) { this.listeners.set(type, callback); },
    remove() { this.parentNode = null; this.removed = true; },
  };
  const fakeDocument = {
    querySelector: () => null,
    createElement: () => fakeScript,
    head: {
      appendChild(script) {
        appendedScript = script;
        script.parentNode = fakeDocument.head;
      },
    },
  };

  globalThis.window = {
    google: undefined,
    setTimeout(callback) { timeoutCallback = callback; return 1; },
    clearTimeout() {},
  };
  globalThis.document = fakeDocument;

  try {
    const pendingLoad = preloadGoogleIdentityServices();
    assert.equal(appendedScript, fakeScript);
    timeoutCallback();
    await assert.rejects(pendingLoad, /ネットワーク接続/);
    assert.equal(fakeScript.removed, true);
  } finally {
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else delete globalThis.window;
    if (previousDocument) Object.defineProperty(globalThis, 'document', previousDocument);
    else delete globalThis.document;
  }
});


async function requestTokenAndCapturePrompt(promptOption) {
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const previousDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  let requestedOptions;
  const google = {
    accounts: {
      oauth2: {
        initTokenClient(config) {
          return {
            requestAccessToken(options) {
              requestedOptions = options;
              config.callback({
                access_token: 'test-access-token',
                expires_in: 3600,
                scope: 'https://www.googleapis.com/auth/drive.file',
              });
            },
          };
        },
      },
    },
  };
  globalThis.window = { google, setTimeout, clearTimeout };
  // The production loader requires a browser document even when GIS is preloaded.
  globalThis.document = {};
  try {
    const token = await requestGoogleDriveAccessToken(
      '1234567890-test.apps.googleusercontent.com',
      promptOption ? { prompt: promptOption } : undefined,
    );
    assert.equal(token.accessToken, 'test-access-token');
    return requestedOptions?.prompt;
  } finally {
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else delete globalThis.window;
    if (previousDocument) Object.defineProperty(globalThis, 'document', previousDocument);
    else delete globalThis.document;
  }
}

test('Web Drive reconnect does not force the Google account chooser', async () => {
  assert.equal(await requestTokenAndCapturePrompt(), '');
});

test('Web Drive account switch explicitly requests the Google account chooser', async () => {
  assert.equal(await requestTokenAndCapturePrompt('select_account'), 'select_account');
});


test('Web Drive logout revokes the current access grant through Google Identity Services', async () => {
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const previousDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  let revokedToken = '';
  const google = {
    accounts: {
      oauth2: {
        revoke(token, callback) {
          revokedToken = token;
          callback();
        },
      },
    },
  };
  globalThis.window = { google };
  globalThis.document = {};
  try {
    assert.equal(await revokeGoogleDriveAccessToken('access-token-to-revoke'), true);
    assert.equal(revokedToken, 'access-token-to-revoke');
    assert.equal(await revokeGoogleDriveAccessToken(''), false);
  } finally {
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else delete globalThis.window;
    if (previousDocument) Object.defineProperty(globalThis, 'document', previousDocument);
    else delete globalThis.document;
  }
});
