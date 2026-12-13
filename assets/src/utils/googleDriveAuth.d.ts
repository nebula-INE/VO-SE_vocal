export const DEFAULT_GOOGLE_DRIVE_WEB_CLIENT_ID: string;

export interface GoogleDriveToken {
  accessToken: string;
  expiresAt: number;
  scope: string;
}

export function loadGoogleDriveClientId(options?: {
  fetchImpl?: typeof fetch;
  fallbackClientId?: string;
}): Promise<string>;

export function preloadGoogleIdentityServices(): Promise<unknown>;

export function requestGoogleDriveAccessToken(
  clientId: string,
  options?: { prompt?: string }
): Promise<GoogleDriveToken>;

export function revokeGoogleDriveAccessToken(accessToken: string): Promise<boolean>;

export function isGoogleDriveClientConfigured(clientId?: string): boolean;
