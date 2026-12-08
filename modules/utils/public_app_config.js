/**
 * Public runtime configuration for the VO-SE Web client.
 * OAuth client IDs are public identifiers, never secrets.
 */
const GOOGLE_CLIENT_ID_SUFFIX = '.apps.googleusercontent.com';

function normalizeClientId(value) {
  const candidate = typeof value === 'string' ? value.trim() : '';
  return candidate.endsWith(GOOGLE_CLIENT_ID_SUFFIX) ? candidate : '';
}

export function getPublicAppConfig(env = process.env) {
  const webClientId = normalizeClientId(
    env.VOSE_GOOGLE_WEB_CLIENT_ID || env.VITE_GOOGLE_CLIENT_ID || ''
  );
  return { googleDrive: { webClientId } };
}
