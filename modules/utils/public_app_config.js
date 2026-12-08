/**
 * Public runtime configuration for the VO-SE Web client.
 * OAuth client IDs are public identifiers, never secrets.
 */
const GOOGLE_CLIENT_ID_SUFFIX = '.apps.googleusercontent.com';
const DEFAULT_GOOGLE_WEB_CLIENT_ID = '332445698015-d71il2mvd2titj98n0vhrtcnhcbe7p36.apps.googleusercontent.com';

function normalizeClientId(value) {
  const candidate = typeof value === 'string' ? value.trim() : '';
  return candidate.endsWith(GOOGLE_CLIENT_ID_SUFFIX) ? candidate : '';
}

export function getPublicAppConfig(env = process.env) {
  const configuredClientId = env.VOSE_GOOGLE_WEB_CLIENT_ID || env.VITE_GOOGLE_CLIENT_ID || '';
  // Publisher-provided IDs are safe public configuration. Environment settings
  // remain available for staging or for rotating to a replacement OAuth client.
  const webClientId = configuredClientId
    ? normalizeClientId(configuredClientId)
    : DEFAULT_GOOGLE_WEB_CLIENT_ID;
  return { googleDrive: { webClientId } };
}
