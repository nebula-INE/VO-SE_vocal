import assert from 'node:assert/strict';
import test from 'node:test';
import { getPublicAppConfig } from '../modules/utils/public_app_config.js';

test('public config exposes the Web OAuth client ID without exposing secrets', () => {
  const config = getPublicAppConfig({
    VOSE_GOOGLE_WEB_CLIENT_ID: '1234567890-web.apps.googleusercontent.com',
    GOOGLE_CLIENT_SECRET: 'must-not-be-exposed',
  });
  assert.deepEqual(config, {
    googleDrive: { webClientId: '1234567890-web.apps.googleusercontent.com' },
  });
  assert.equal(JSON.stringify(config).includes('must-not-be-exposed'), false);
});

test('public config supports the legacy Vite client ID variable', () => {
  const config = getPublicAppConfig({
    VITE_GOOGLE_CLIENT_ID: '1234567890-legacy.apps.googleusercontent.com',
  });
  assert.equal(config.googleDrive.webClientId, '1234567890-legacy.apps.googleusercontent.com');
});

test('public config rejects malformed client IDs', () => {
  const config = getPublicAppConfig({
    VOSE_GOOGLE_WEB_CLIENT_ID: 'not-a-client-id',
    VITE_GOOGLE_CLIENT_ID: 'also-invalid',
  });
  assert.equal(config.googleDrive.webClientId, '');
});

test('public config uses the publisher Web OAuth client ID by default', () => {
  const config = getPublicAppConfig({});
  assert.equal(
    config.googleDrive.webClientId,
    '332445698015-d71il2mvd2titj98n0vhrtcnhcbe7p36.apps.googleusercontent.com',
  );
});
