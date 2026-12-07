import React from 'react';
import {
  Upload, Download, Sparkles, FolderOpen, Save, RefreshCw, Cloud, CloudUpload, CloudDownload, LogIn, LogOut, Loader2
} from 'lucide-react';
import BottomSheet from './BottomSheet';

interface ProjectSheetProps {
  driveConfigured?: boolean;
  driveConnected?: boolean;
  driveBusy?: boolean;
  driveAuthReady?: boolean;
  driveAuthError?: string;
  driveProjects?: Array<{
    id: string;
    name: string;
    modifiedTime: string | null;
    size: number | null;
  }>;
  onDriveConnect?: () => void;
  onDriveDisconnect?: () => void;
  onDriveSave?: () => void;
  onDriveRefresh?: () => void;
  onDriveOpen?: (fileId: string) => void;
  isOpen?: boolean;
  onClose?: () => void;
  onImportClick?: () => void;
  onImport?: () => void;
  onExportClick?: (fmt: 'vos' | 'ust' | 'vsqx' | 'svp' | 'midi') => void;
  onExportProject?: (fmt: 'vos' | 'ust' | 'vsqx' | 'svp' | 'midi') => void;
  onRenderWasm?: () => void;
  onExportWav?: () => void;
  isRendering?: boolean;
  isRenderingWav?: boolean;
  renderProgress?: number;
  formatEta?: (ms: number) => string;
  notesCount?: number;
  tempo: number;
  onUpdateTempo?: (tempo: number) => void;
  projectName?: string;
  onUpdateProjectName?: (name: string) => void;
}

export const ProjectSheet: React.FC<ProjectSheetProps> = ({
  isOpen = true,
  onClose = () => {},
  onImportClick,
  onImport,
  onExportClick,
  onExportProject,
  onRenderWasm,
  onExportWav,
  isRendering = false,
  isRenderingWav = false,
  renderProgress,
  formatEta,
  notesCount = 0,
  tempo,
  onUpdateTempo,
  projectName = 'VO-SE Project',
  onUpdateProjectName = () => {},
  driveConfigured = false,
  driveConnected = false,
  driveBusy = false,
  driveAuthReady = false,
  driveAuthError = '',
  driveProjects = [],
  onDriveConnect = () => {},
  onDriveDisconnect = () => {},
  onDriveSave = () => {},
  onDriveRefresh = () => {},
  onDriveOpen = () => {},
}) => {
  const handleImport = onImport || onImportClick || (() => {});
  const handleExport = onExportProject || onExportClick || (() => {});
  const handleRender = onExportWav || onRenderWasm || (() => {});
  const renderingActive = isRendering || isRenderingWav;

  const content = (
    <div className="space-y-4 text-xs">
      {/* Project Meta Info */}
      <div className="p-3 bg-[var(--vose-bg-base)] border border-[var(--vose-border)] rounded-xl space-y-2">
        <label className="text-[10px] text-[var(--vose-text-secondary)] font-medium">プロジェクト名 (Project Name):</label>
        <input
          type="text"
          value={projectName}
          onChange={(e) => onUpdateProjectName(e.target.value)}
          className="w-full h-9 bg-[var(--vose-bg-elevated)] border border-[var(--vose-border)] rounded-lg px-2.5 text-[var(--vose-text-primary)] font-bold focus:border-[#86efac] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vose-bg-base)]"
        />
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--vose-text-secondary)] pt-1">
          <div className="flex items-center space-x-1.5">
            <span>テンポ:</span>
            {onUpdateTempo ? (
              <input
                type="number"
                value={tempo}
                onChange={(e) => onUpdateTempo(Number(e.target.value) || 120)}
                className="w-16 h-7 bg-[var(--vose-bg-elevated)] border border-[var(--vose-border)] rounded px-1.5 text-[#86efac] font-mono text-center font-bold focus:border-[#86efac] focus:outline-none"
              />
            ) : (
              <strong className="text-[#86efac] font-mono">{tempo} BPM</strong>
            )}
          </div>
          {notesCount > 0 && (
            <span>総ノート数: <strong className="text-[#86efac] font-mono">{notesCount}</strong></span>
          )}
        </div>
      </div>

      {/* Render Voice Section */}
      <div className="p-3.5 bg-[#86efac]/10 border border-[#86efac]/40 rounded-xl space-y-2">
        <div className="flex items-center space-x-2">
          <Sparkles className="w-4 h-4 text-[#86efac]" />
          <h4 className="font-bold text-[var(--vose-text-primary)]">WASM 音声レンダリング (Render)</h4>
        </div>
        <p className="text-[11px] text-[var(--vose-text-secondary)]">
          C++ネイティブ合成エンジン（vose_core / WORLD）で全ノートを高音質WAVへ一括書き出しします。
        </p>
        <button
          onClick={handleRender}
          disabled={renderingActive}
          className="w-full h-11 bg-[#86efac] hover:bg-[#6ee7b7] active:bg-[#4ade80] text-[#0f1f17] font-bold rounded-xl flex items-center justify-center space-x-2 transition shadow-lg shadow-[#86efac]/25 cursor-pointer disabled:opacity-40 disabled:cursor-wait disabled:hover:bg-[#86efac]"
        >
          {renderingActive ? (
            <>
              <RefreshCw className="w-4 h-4 animate-spin" />
              <span>
                {renderProgress !== undefined ? `レンダリング中... ${Math.round(renderProgress * 100)}%` : 'レンダリング実行中...'}
              </span>
            </>
          ) : (
            <>
              <Sparkles className="w-4 h-4 text-[#0f1f17]" />
              <span>歌声をWAVレンダリング</span>
            </>
          )}
        </button>
      </div>

      {/* Import Formats */}
      <div>
        <h4 className="text-xs font-semibold text-[var(--vose-text-secondary)] mb-2 flex items-center space-x-1.5">
          <Upload className="w-4 h-4 text-[#86efac]" />
          <span>プロジェクト読み込み (Import)</span>
        </h4>
        <button
          onClick={handleImport}
          className="w-full h-11 bg-[var(--vose-bg-elevated)] hover:bg-[var(--vose-bg-hover)] active:bg-[var(--vose-bg-elevated)]/80 text-[#86efac] border border-[var(--vose-border)] rounded-xl flex items-center justify-center space-x-2 transition cursor-pointer font-medium focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vose-bg-base)]"
        >
          <Upload className="w-4 h-4 text-[#86efac]" />
          <span>VO-SE / UST / VSQX / SVP / MIDI ファイルを開く</span>
        </button>
      </div>

      {/* Portable Project Export */}
      <div>
        <h4 className="text-xs font-semibold text-[var(--vose-text-secondary)] mb-2 flex items-center space-x-1.5">
          <Download className="w-4 h-4 text-[#86efac]" />
          <span>プロジェクトを書き出し (Portable Project)</span>
        </h4>
        <button
          onClick={() => handleExport('vos')}
          className="w-full min-h-11 h-11 bg-[var(--vose-bg-base)] hover:bg-[var(--vose-bg-elevated)] border border-[#86efac]/50 rounded-lg flex items-center justify-center space-x-2 text-[var(--vose-text-primary)] transition cursor-pointer font-bold focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vose-bg-base)]"
        >
          <Save className="w-4 h-4 text-[#86efac]" />
          <span>.VOS (Web / Desktop 共通プロジェクト)</span>
        </button>
        <p className="mt-2 text-[10px] text-[var(--vose-text-secondary)]">
          編集可能なプロジェクトは .vos 形式で保存します。完成した音声は上の WAV レンダリングから書き出せます。
        </p>
      </div>

      {/* Google Drive sign-in */}
      <div className="p-3.5 bg-[var(--vose-bg-base)] border border-[var(--vose-border)] rounded-xl space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <Cloud className="w-4 h-4 text-[#86efac] shrink-0" />
            <h4 className="font-bold text-[var(--vose-text-primary)]">Google Drive</h4>
          </div>
          {driveConnected && (
            <span className="text-[10px] text-[#86efac] font-semibold">接続中</span>
          )}
        </div>
        <p className="text-[10px] leading-relaxed text-[var(--vose-text-secondary)]">
          「Googleでログイン」を押してアカウントを選ぶだけで接続できます。接続後は .vos プロジェクトを「VO-SE Projects」へ保存・読み込みできます。既存ファイルは上書きせず、音源フォルダもアップロードしません。
        </p>
        {!driveConfigured ? (
          <p className="text-[11px] text-amber-400">
            このWeb版ではGoogle Driveログインの準備がまだ完了していません。アプリ提供元による設定が完了すると、ここにログインボタンが表示されます。ローカル保存と .vos 書き出しは引き続き利用できます。
          </p>
        ) : !driveConnected ? (
          <>
            <button
              onClick={onDriveConnect}
              disabled={driveBusy || !driveAuthReady}
              className="w-full h-10 bg-[var(--vose-bg-elevated)] hover:bg-[var(--vose-bg-hover)] border border-[var(--vose-border)] rounded-lg flex items-center justify-center gap-2 text-[var(--vose-text-primary)] font-semibold disabled:opacity-50"
            >
              {driveBusy ? <Loader2 className="w-4 h-4 animate-spin" /> : <LogIn className="w-4 h-4 text-[#86efac]" />}
              <span>{driveBusy ? 'Googleに接続中…' : driveAuthReady ? 'Googleでログイン' : 'ログインを準備中…'}</span>
            </button>
            {driveAuthError && (
              <p className="text-[10px] text-amber-400">{driveAuthError} ページを再読み込みしてもう一度お試しください。</p>
            )}
          </>
        ) : (
          <>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              <button
                onClick={onDriveSave}
                disabled={driveBusy}
                className="h-10 bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] rounded-lg flex items-center justify-center gap-2 font-bold disabled:opacity-50"
              >
                {driveBusy ? <Loader2 className="w-4 h-4 animate-spin" /> : <CloudUpload className="w-4 h-4" />}
                <span>Driveに保存</span>
              </button>
              <button
                onClick={onDriveRefresh}
                disabled={driveBusy}
                className="h-10 bg-[var(--vose-bg-elevated)] hover:bg-[var(--vose-bg-hover)] border border-[var(--vose-border)] rounded-lg flex items-center justify-center gap-2 text-[var(--vose-text-primary)] disabled:opacity-50"
              >
                {driveBusy ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />}
                <span>一覧を更新</span>
              </button>
            </div>
            <div className="space-y-1.5">
              <div className="flex items-center justify-between">
                <span className="text-[10px] font-semibold text-[var(--vose-text-secondary)]">VO-SE Projects</span>
                <button onClick={onDriveDisconnect} disabled={driveBusy} className="text-[10px] text-[var(--vose-text-secondary)] hover:text-[var(--vose-text-primary)] flex items-center gap-1">
                  <LogOut className="w-3 h-3" /> 切断
                </button>
              </div>
              {driveProjects.length === 0 ? (
                <p className="text-[11px] text-[var(--vose-text-secondary)] py-2">Drive内に .vos プロジェクトはありません。</p>
              ) : (
                <div className="max-h-44 overflow-y-auto space-y-1">
                  {driveProjects.map((project) => (
                    <div key={project.id} className="flex items-center gap-2 rounded-lg bg-[var(--vose-bg-elevated)] px-2 py-2">
                      <CloudDownload className="w-4 h-4 text-[#86efac] shrink-0" />
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-[11px] text-[var(--vose-text-primary)] font-medium">{project.name}</div>
                        <div className="text-[9px] text-[var(--vose-text-secondary)]">
                          {project.modifiedTime ? new Date(project.modifiedTime).toLocaleString() : '更新日時不明'}
                          {project.size != null ? ' · ' + (project.size / (1024 * 1024)).toFixed(1) + ' MB' : ''}
                        </div>
                      </div>
                      <button
                        onClick={() => onDriveOpen(project.id)}
                        disabled={driveBusy}
                        className="shrink-0 h-8 px-2.5 rounded-md bg-[var(--vose-bg-base)] border border-[var(--vose-border)] text-[10px] text-[#86efac] font-semibold disabled:opacity-50"
                      >
                        開く
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );

  return (
    <BottomSheet
      isOpen={isOpen}
      onClose={onClose}
      title="プロジェクト・ファイル (Project)"
      subtitle={projectName}
      icon={<FolderOpen className="w-5 h-5" />}
    >
      {content}
    </BottomSheet>
  );
};

export default ProjectSheet;
