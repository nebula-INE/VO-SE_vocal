import React from 'react';
import { CheckCircle2, Upload, Library, Trash2, Loader2 } from 'lucide-react';
import BottomSheet from './BottomSheet';

interface VoicebankSheetProps {
  isOpen?: boolean;
  onClose?: () => void;
  selectedVoicebank: string;
  onSelectVoicebank: (vbName: string) => void;
  customVoicebanks: { name: string; aliasCount: number; hasVcv: boolean }[];
  onUploadZip: (e: React.ChangeEvent<HTMLInputElement>) => void;
  isUploading: boolean;
  onOpenVoicebankTab?: () => void;
  onDeleteVoicebank: (vbName: string) => void;
  deletingVoicebank?: string | null;
}

export const VoicebankSheet: React.FC<VoicebankSheetProps> = ({
  isOpen = true,
  onClose = () => {},
  selectedVoicebank,
  onSelectVoicebank,
  customVoicebanks,
  onUploadZip,
  isUploading,
  onOpenVoicebankTab,
  onDeleteVoicebank,
  deletingVoicebank = null,
}) => {
  const content = (
    <div className="space-y-4 text-xs">
      {/* Active Voicebank Banner */}
      <div className="p-3 bg-[#86efac]/15 border border-[#86efac]/50 rounded-xl flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center space-x-2.5 min-w-0 flex-1">
          <div className="w-8 h-8 shrink-0 rounded-lg bg-[#86efac]/20 text-[#86efac] flex items-center justify-center border border-[#86efac]/40">
            <CheckCircle2 className="w-5 h-5 text-[#30d158]" />
          </div>
          <div className="min-w-0">
            <span className="text-[10px] text-[var(--vose-text-secondary)] block">選択中の歌声 (Active Voice)</span>
            <span className="text-sm font-bold text-[var(--vose-text-primary)] block truncate">{selectedVoicebank || '未選択'}</span>
          </div>
        </div>

        {onOpenVoicebankTab && (
          <button
            onClick={onOpenVoicebankTab}
            className="min-h-10 px-2.5 py-1.5 rounded-lg bg-[var(--vose-bg-elevated)] hover:bg-[var(--vose-bg-hover)] text-[var(--vose-text-primary)] border border-[var(--vose-border)] font-medium transition cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vose-bg-base)]"
          >
            ライブラリ管理
          </button>
        )}
      </div>

      {/* Voicebank List */}
      <div>
        <h4 className="text-xs font-semibold text-[var(--vose-text-secondary)] mb-2 flex items-center space-x-1.5">
          <Library className="w-4 h-4 text-[#86efac]" />
          <span>インストール済み音源 ({customVoicebanks.length})</span>
        </h4>

        <div className="space-y-1.5 max-h-56 overflow-y-auto pr-1">
          {customVoicebanks.length === 0 ? (
            <div className="rounded-xl border border-dashed border-[var(--vose-border-strong)] bg-[var(--vose-bg-base)] p-4 text-center">
              <div className="w-9 h-9 mx-auto rounded-lg bg-[var(--vose-bg-elevated)] border border-[var(--vose-border)] text-[var(--vose-text-secondary)] flex items-center justify-center mb-2">
                <Upload className="w-4 h-4" />
              </div>
              <p className="text-xs font-semibold text-[var(--vose-text-primary)]">音源がありません</p>
              <p className="mt-1 text-[10px] leading-4 text-[var(--vose-text-muted)]">UTAU音源(.zip)を追加すると、歌声を選択してレンダリングできます。</p>
            </div>
          ) : (
            customVoicebanks.map((vb) => {
              const isSelected = vb.name === selectedVoicebank;
              const isDeleting = deletingVoicebank === vb.name;
              const deletionBusy = isUploading || deletingVoicebank !== null;
              return (
                <div
                  key={vb.name}
                  className={`flex items-center gap-2 p-2 rounded-xl border transition ${
                    isSelected
                      ? 'bg-[#86efac]/20 border-[#86efac] shadow-sm shadow-[#86efac]/20'
                      : 'bg-[var(--vose-bg-base)] border-[var(--vose-border)]'
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => onSelectVoicebank(vb.name)}
                    className="flex min-w-0 flex-1 items-center gap-2.5 text-left p-1 rounded-lg cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                  >
                    <div className={`w-3 h-3 shrink-0 rounded-full ${
                      isSelected ? 'bg-[#86efac] shadow-sm shadow-[#86efac]' : 'bg-[#3a3a40]'
                    }`} />
                    <div className="min-w-0 flex-1">
                      <div className="font-bold text-[var(--vose-text-primary)] text-xs truncate">{vb.name}</div>
                      <div className="text-[10px] text-[var(--vose-text-secondary)]">
                        {vb.aliasCount} 音素エイリアス {vb.hasVcv ? '・連続音 (VCV)' : '・単独音'}
                      </div>
                    </div>
                    {isSelected && (
                      <span className="text-[10px] px-2 py-0.5 rounded-full bg-[#86efac]/20 text-[#86efac] border border-[#86efac]/40 font-medium whitespace-nowrap shrink-0">
                        選択中
                      </span>
                    )}
                  </button>
                  <button
                    type="button"
                    onClick={() => onDeleteVoicebank(vb.name)}
                    disabled={deletionBusy}
                    aria-label={`音源「${vb.name}」を削除`}
                    title={isDeleting ? '削除中...' : 'ライブラリから削除'}
                    className="w-9 h-9 shrink-0 rounded-lg flex items-center justify-center text-[#ff6259] bg-[#ff453a]/10 border border-[#ff453a]/30 hover:bg-[#ff453a]/20 transition disabled:opacity-40 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-[#ff6259]"
                  >
                    {isDeleting ? <Loader2 className="w-4 h-4 animate-spin" /> : <Trash2 className="w-4 h-4" />}
                  </button>
                </div>
              );
            })
          )}
        </div>
        <p className="mt-2 text-[10px] leading-4 text-[var(--vose-text-muted)]">トラックで使用中の音源は削除できません。削除するのはWeb版ライブラリ内のコピーだけです。</p>
      </div>

      {/* Zip Upload Button */}
      <div className="pt-2 border-t border-[var(--vose-border)]">
        <label className="w-full min-h-11 h-11 focus-within:ring-2 focus-within:ring-[#86efac] focus-within:ring-offset-1 focus-within:ring-offset-[#18181a] bg-[var(--vose-bg-elevated)] hover:bg-[var(--vose-bg-hover)] text-[var(--vose-text-primary)] border border-[var(--vose-border)] rounded-xl flex items-center justify-center space-x-2 transition cursor-pointer font-medium">
          <Upload className="w-4 h-4 text-[#86efac]" />
          <span>{isUploading ? '音源ZIP展開中...' : 'UTAU音源(.zip) を追加'}</span>
          <input
            type="file"
            accept=".zip,application/zip,application/x-zip,application/x-zip-compressed,multipart/x-zip,application/octet-stream"
            onChange={onUploadZip}
            disabled={isUploading}
            className="hidden"
          />
        </label>
      </div>
    </div>
  );

  return (
    <BottomSheet
      isOpen={isOpen}
      onClose={onClose}
      title="音源・歌声選択 (Voicebank)"
      subtitle={`現在: ${selectedVoicebank || '未選択'}`}
      icon={<Library className="w-5 h-5" />}
    >
      {content}
    </BottomSheet>
  );
};

export default VoicebankSheet;
