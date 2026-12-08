import assert from 'node:assert/strict';
import test from 'node:test';
import { loadGoogleDriveClientId, isGoogleDriveClientConfigured } from '../assets/src/utils/googleDriveAuth.js';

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

test('Web Drive login rejects malformed OAuth client IDs', async () => {
  const result = await loadGoogleDriveClientId({
    fallbackClientId: 'not-a-google-client-id',
    fetchImpl: async () => new Response(JSON.stringify({
      googleDrive: { webClientId: 'also-invalid' },
    }), { status: 200 }),
  });
  assert.equal(result, '');
  assert.equal(isGoogleDriveClientConfigured(''), false);
  assert.equal(isGoogleDriveClientConfigured('123.apps.googleusercontent.com'), true);
});
