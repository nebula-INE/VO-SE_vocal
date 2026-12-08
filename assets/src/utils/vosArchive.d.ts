export interface VosAssetInput {
  id: string;
  fileName: string;
  mediaType?: string;
  data: Uint8Array | ArrayBuffer;
}

export interface VosAssetData {
  id: string;
  fileName: string;
  mediaType: string;
  data: Uint8Array;
}

export interface ParsedVosArchive {
  projectJson: string;
  project: Record<string, unknown>;
  manifest: {
    format: 'vo-se-project';
    format_version: 1;
    project_uuid: string;
    created_at?: string;
    assets: Array<{
      id: string;
      path: string;
      media_type: string;
      size: number;
      sha256: string;
      file_name: string;
    }>;
  };
  assets: Map<string, VosAssetData>;
}

export function createVosArchive(projectJson: string, assets?: VosAssetInput[], options?: { projectUuid?: string }): Promise<Uint8Array>;
export function parseVosArchive(input: ArrayBuffer | Uint8Array): Promise<ParsedVosArchive>;
