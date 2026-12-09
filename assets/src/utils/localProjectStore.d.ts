export interface LocalProjectAsset {
  id: string;
  fileName: string;
  mediaType: string;
  blob: Blob;
}

export interface LocalProjectSnapshot {
  id: 'active';
  schemaVersion: 1;
  projectName: string;
  projectUuid?: string;
  driveBaseSnapshotId?: string;
  projectJson: string;
  savedAt: string;
  assets: LocalProjectAsset[];
}

export function isLocalProjectStorageAvailable(): boolean;
export function loadLocalProjectSnapshot(): Promise<LocalProjectSnapshot | null>;
export function saveLocalProjectSnapshot(snapshot: Omit<LocalProjectSnapshot, 'id' | 'schemaVersion' | 'savedAt'> & { savedAt?: string }): Promise<string>;
export function clearLocalProjectSnapshot(): Promise<void>;
