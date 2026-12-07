export interface GoogleDriveToken {
  accessToken: string;
  expiresAt: number;
  scope: string;
}

export function requestGoogleDriveAccessToken(
  clientId: string,
  options?: { prompt?: string }
): Promise<GoogleDriveToken>;

export function isGoogleDriveClientConfigured(clientId?: string): boolean;
