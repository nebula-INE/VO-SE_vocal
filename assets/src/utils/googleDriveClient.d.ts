export interface GoogleDriveProjectFile {
  id: string;
  name: string;
  mimeType: string;
  modifiedTime: string | null;
  version: string | null;
  size: number | null;
  webViewLink: string | null;
  md5Checksum: string | null;
  etag: string | null;
}

export class GoogleDriveError extends Error {
  status: number;
  code: string;
}

export class GoogleDriveConflictError extends GoogleDriveError {}

export class GoogleDriveClient {
  constructor(options: { accessToken: string; fetchImpl?: typeof fetch; folderName?: string });
  listProjects(): Promise<GoogleDriveProjectFile[]>;
  getFileMetadata(fileId: string): Promise<GoogleDriveProjectFile>;
  downloadProject(fileId: string): Promise<{ blob: Blob; metadata: GoogleDriveProjectFile }>;
  saveProject(options: {
    name: string;
    blob: Blob;
    fileId?: string | null;
    expectedVersion?: string | null;
    expectedEtag?: string | null;
  }): Promise<GoogleDriveProjectFile>;
}

export const GOOGLE_DRIVE_PROJECT_MIME_TYPE: string;
export const GOOGLE_DRIVE_FOLDER_NAME: string;
