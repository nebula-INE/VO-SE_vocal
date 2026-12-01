import React from 'react';
import {
  Upload, Download, Sparkles, FolderOpen, Save, FileText, CheckCircle2,
  RefreshCw, Music, HardDrive
} from 'lucide-react';
import BottomSheet from './BottomSheet';

interface ProjectSheetProps {
  isOpen?: boolean;
  onClose?: () => void;
  onImportClick?: () => void;
  onImport?: () => void;
  onExportClick?: (fmt: 'vose' | 'ust' | 'vsqx' | 'svp' | 'midi') => void;
  onExportProject?: (fmt: 'vose' | 'ust' | 'vsqx' | 'svp' | 'midi') => void;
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
        <div className="flex items-center justify-between text-[11px] text-[var(--vose-text-secondary)] pt-1">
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

      {/* Export Formats */}
      <div>
        <h4 className="text-xs font-semibold text-[var(--vose-text-secondary)] mb-2 flex items-center space-x-1.5">
          <Download className="w-4 h-4 text-[#86efac]" />
          <span>形式を指定して書き出し (Export)</span>
        </h4>
        <div className="grid grid-cols-2 gap-2">
          <button
            onClick={() => handleExport('vose')}
            className="min-h-10 h-10 bg-[var(--vose-bg-base)] hover:bg-[var(--vose-bg-elevated)] border border-[#86efac]/50 rounded-lg flex items-center justify-center space-x-1.5 text-[var(--vose-text-primary)] transition cursor-pointer font-bold focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vose-bg-base)]"
          >
            <Save className="w-3.5 h-3.5 text-[#86efac]" />
            <span>.VOSE (全トラック)</span>
          </button>
          <button
            onClick={() => handleExport('ust')}
            className="min-h-10 h-10 bg-[var(--vose-bg-base)] hover:bg-[var(--vose-bg-elevated)] border border-[var(--vose-border)] rounded-lg flex items-center justify-center space-x-1.5 text-[var(--vose-text-primary)] transition cursor-pointer font-medium focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vose-bg-base)]"
          >
            <FileText className="w-3.5 h-3.5 text-[#86efac]" />
            <span>.UST (UTAU)</span>
          </button>
          <button
            onClick={() => handleExport('vsqx')}
            className="min-h-10 h-10 bg-[var(--vose-bg-base)] hover:bg-[var(--vose-bg-elevated)] border border-[var(--vose-border)] rounded-lg flex items-center justify-center space-x-1.5 text-[var(--vose-text-primary)] transition cursor-pointer font-medium focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vose-bg-base)]"
          >
            <FileText className="w-3.5 h-3.5 text-[#bf5af2]" />
            <span>.VSQX (VOCALOID)</span>
          </button>
          <button
            onClick={() => handleExport('svp')}
            className="min-h-10 h-10 bg-[var(--vose-bg-base)] hover:bg-[var(--vose-bg-elevated)] border border-[var(--vose-border)] rounded-lg flex items-center justify-center space-x-1.5 text-[var(--vose-text-primary)] transition cursor-pointer font-medium focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vose-bg-base)]"
          >
            <FileText className="w-3.5 h-3.5 text-[#30d158]" />
            <span>.SVP (Synthesizer V)</span>
          </button>
          <button
            onClick={() => handleExport('midi')}
            className="min-h-10 h-10 bg-[var(--vose-bg-base)] hover:bg-[var(--vose-bg-elevated)] border border-[var(--vose-border)] rounded-lg flex items-center justify-center space-x-1.5 text-[var(--vose-text-primary)] transition cursor-pointer font-medium focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vose-bg-base)]"
          >
            <Music className="w-3.5 h-3.5 text-[#ff9f0a]" />
            <span>Standard MIDI (.mid)</span>
          </button>
        </div>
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
