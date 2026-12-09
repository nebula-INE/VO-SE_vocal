const DATABASE_NAME = 'vo-se-local-projects';
const DATABASE_VERSION = 1;
const STORE_NAME = 'snapshots';
const ACTIVE_SNAPSHOT_ID = 'active';
const MAX_ASSET_BYTES = 256 * 1024 * 1024;
const MAX_TOTAL_BYTES = 512 * 1024 * 1024;
let databasePromise = null;

function openDatabase() {
  if (typeof globalThis.indexedDB === 'undefined') {
    return Promise.reject(new Error('このブラウザはローカル自動保存に対応していません。.vosファイルへ定期的にバックアップしてください。'));
  }
  if (databasePromise) return databasePromise;

  databasePromise = new Promise((resolve, reject) => {
    let request;
    try {
      request = globalThis.indexedDB.open(DATABASE_NAME, DATABASE_VERSION);
    } catch (error) {
      databasePromise = null;
      reject(error);
      return;
    }
    request.onupgradeneeded = () => {
      const database = request.result;
      if (!database.objectStoreNames.contains(STORE_NAME)) {
        database.createObjectStore(STORE_NAME, { keyPath: 'id' });
      }
    };
    request.onsuccess = () => {
      const database = request.result;
      database.onversionchange = () => {
        database.close();
        databasePromise = null;
      };
      resolve(database);
    };
    request.onerror = () => {
      databasePromise = null;
      reject(request.error || new Error('ローカル保存データベースを開けません。'));
    };
    request.onblocked = () => {
      databasePromise = null;
      reject(new Error('ローカル保存データベースが別のタブで使用中です。ほかのVO-SEタブを閉じて再読み込みしてください。'));
    };
  });
  return databasePromise;
}

function validateSnapshot(snapshot) {
  if (!snapshot || typeof snapshot !== 'object'
    || snapshot.id !== ACTIVE_SNAPSHOT_ID
    || snapshot.schemaVersion !== 1
    || typeof snapshot.projectJson !== 'string'
    || typeof snapshot.projectName !== 'string'
    || (snapshot.projectUuid != null && (typeof snapshot.projectUuid !== 'string' || !/^[A-Za-z0-9-]{1,80}$/.test(snapshot.projectUuid)))
    || (snapshot.driveBaseSnapshotId != null && typeof snapshot.driveBaseSnapshotId !== 'string')
    || typeof snapshot.savedAt !== 'string'
    || !Array.isArray(snapshot.assets)
    || snapshot.assets.length > 2046) {
    throw new Error('ローカル自動保存データの形式が不正です。');
  }
  let totalSize = 0;
  const assetIds = new Set();
  for (const asset of snapshot.assets) {
    if (!asset || typeof asset !== 'object'
      || typeof asset.id !== 'string'
      || !/^[A-Za-z0-9_-]{1,96}$/.test(asset.id)
      || assetIds.has(asset.id)
      || typeof asset.fileName !== 'string'
      || typeof asset.mediaType !== 'string'
      || typeof Blob === 'undefined'
      || !(asset.blob instanceof Blob)) {
      throw new Error('ローカル保存データ内の音声素材が不正です。');
    }
    if (asset.blob.size > MAX_ASSET_BYTES) {
      throw new Error('ローカル保存する音声素材が大きすぎます。');
    }
    totalSize += asset.blob.size;
    if (totalSize > MAX_TOTAL_BYTES) {
      throw new Error('ローカル自動保存データの合計サイズが上限を超えています。');
    }
    assetIds.add(asset.id);
  }
  const project = JSON.parse(snapshot.projectJson);
  if (!project || typeof project !== 'object' || Array.isArray(project)
    || !Array.isArray(project.tracks)) {
    throw new Error('ローカル自動保存されたプロジェクト本体が不正です。');
  }
  for (const track of project.tracks) {
    if (!track || typeof track !== 'object' || Array.isArray(track)) {
      throw new Error('ローカル自動保存されたトラックデータが不正です。');
    }
    for (const key of ['audio_path', 'audio_url', 'sourcePath', 'audioUrl']) {
      if (typeof track[key] === 'string' && track[key].trim()) {
        throw new Error('ローカル自動保存データに端末固有のファイルパスが含まれています。');
      }
    }
    if (track.asset_id && !assetIds.has(track.asset_id)) {
      throw new Error('ローカル自動保存データが存在しない音声素材を参照しています。');
    }
  }
  if (!Number.isFinite(Date.parse(snapshot.savedAt))) {
    throw new Error('ローカル自動保存時刻が不正です。');
  }
  return snapshot;
}

export function isLocalProjectStorageAvailable() {
  return typeof globalThis.indexedDB !== 'undefined';
}

export async function loadLocalProjectSnapshot() {
  const database = await openDatabase();
  return new Promise((resolve, reject) => {
    let snapshot = null;
    let transaction;
    try {
      transaction = database.transaction(STORE_NAME, 'readonly');
      const request = transaction.objectStore(STORE_NAME).get(ACTIVE_SNAPSHOT_ID);
      request.onsuccess = () => {
        snapshot = request.result || null;
      };
      request.onerror = () => reject(request.error || new Error('ローカル自動保存データを読み込めません。'));
      transaction.oncomplete = () => {
        if (!snapshot) {
          resolve(null);
          return;
        }
        try {
          resolve(validateSnapshot(snapshot));
        } catch (error) {
          reject(error);
        }
      };
      transaction.onerror = () => reject(transaction.error || new Error('ローカル自動保存データの読み込みに失敗しました。'));
      transaction.onabort = () => reject(transaction.error || new Error('ローカル自動保存データの読み込みが中断されました。'));
    } catch (error) {
      reject(error);
    }
  });
}

export async function saveLocalProjectSnapshot(snapshot) {
  const record = validateSnapshot({
    ...snapshot,
    id: ACTIVE_SNAPSHOT_ID,
    schemaVersion: 1,
    savedAt: snapshot?.savedAt || new Date().toISOString(),
  });
  const database = await openDatabase();
  return new Promise((resolve, reject) => {
    let transaction;
    try {
      transaction = database.transaction(STORE_NAME, 'readwrite');
      transaction.objectStore(STORE_NAME).put(record);
      transaction.oncomplete = () => resolve(record.savedAt);
      transaction.onerror = () => reject(transaction.error || new Error('ローカル自動保存に失敗しました。'));
      transaction.onabort = () => reject(transaction.error || new Error('ローカル自動保存が中断されました。'));
    } catch (error) {
      reject(error);
    }
  });
}

export async function clearLocalProjectSnapshot() {
  const database = await openDatabase();
  return new Promise((resolve, reject) => {
    let transaction;
    try {
      transaction = database.transaction(STORE_NAME, 'readwrite');
      transaction.objectStore(STORE_NAME).delete(ACTIVE_SNAPSHOT_ID);
      transaction.oncomplete = () => resolve();
      transaction.onerror = () => reject(transaction.error || new Error('ローカル自動保存データを削除できません。'));
      transaction.onabort = () => reject(transaction.error || new Error('ローカル自動保存データの削除が中断されました。'));
    } catch (error) {
      reject(error);
    }
  });
}
