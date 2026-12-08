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

export function isGoogleDriveClientConfigured(clientId?: string): boolean;
