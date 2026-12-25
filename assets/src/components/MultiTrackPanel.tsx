import React from 'react';
import { Layers, Plus, Volume2, VolumeX, Eye, EyeOff, Music, Trash2, Copy, Sliders, ChevronDown, ChevronLeft, ChevronRight, Disc, Upload } from 'lucide-react';

interface TrackEffect {
  id: string;
  type: 'compressor' | 'eq' | 'reverb';
  enabled: boolean;
  params: Record<string, number>;
}

export interface Track {
  id: string;
  name: string;
  type: 'vocal' | 'wave';
  voicebank?: string;
  notes: any[];
  volume: number; // 0.0 ~ 1.0
  pan?: number; // -1.0 ~ 1.0
  effects?: TrackEffect[];
  isMuted: boolean;
  isSolo: boolean;
  color?: string;
  audioUrl?: string;
}

export interface MultiTrackPanelProps {
  tracks: Track[];
  currentTrackId: string;
  onSelectTrack: (trackId: string) => void;
  onAddTrack: (type: 'vocal' | 'wave') => void;
  onDuplicateTrack: (trackId: string) => void;
  onDeleteTrack: (trackId: string) => void;
  onUpdateTrack: (trackId: string, patch: Partial<Track>) => void;
  showGhostNotes: boolean;
  setShowGhostNotes: (show: boolean) => void;
  customVoicebanks: { name: string; aliasCount: number; hasVcv: boolean }[];
  onImportProject?: () => void;
  isCollapsed?: boolean;
  onToggleCollapse?: () => void;
  layout?: 'top' | 'sidebar';
}

const TRACK_EFFECT_PRESETS: Record<string, TrackEffect[]> = {
  vocal_clean: [
    {
      id: 'vocal_clean_1',
      type: 'eq',
      enabled: true,
      params: { frequency_hz: 350, gain_db: -1.5, q: 1.0 },
    },
    {
      id: 'vocal_clean_2',
      type: 'compressor',
      enabled: true,
      params: {
        threshold_db: -18,
        ratio: 3,
        attack_ms: 12,
        release_ms: 120,
        makeup_gain_db: 1,
      },
    },
  ],
  warm_room: [
    {
      id: 'warm_room_1',
      type: 'eq',
      enabled: true,
      params: { frequency_hz: 240, gain_db: 1.5, q: 0.8 },
    },
    {
      id: 'warm_room_2',
      type: 'reverb',
      enabled: true,
      params: { room_size: 0.42, damping: 0.55, wet: 0.16, dry: 0.9, width: 0.8 },
    },
  ],
  vocal_presence: [
    {
      id: 'vocal_presence_1',
      type: 'eq',
      enabled: true,
      params: { frequency_hz: 3200, gain_db: 2, q: 1.2 },
    },
    {
      id: 'vocal_presence_2',
      type: 'compressor',
      enabled: true,
      params: {
        threshold_db: -22,
        ratio: 4,
        attack_ms: 8,
        release_ms: 90,
        makeup_gain_db: 1.5,
      },
    },
  ],
};

const TRACK_EFFECT_PARAM_RANGES: Record<string, {
  min: number;
  max: number;
  step: number;
  label: string;
}> = {
  threshold_db: { min: -60, max: 0, step: 0.5, label: 'Threshold (dB)' },
  ratio: { min: 1, max: 20, step: 0.1, label: 'Ratio' },
  attack_ms: { min: 1, max: 200, step: 0.1, label: 'Attack (ms)' },
  release_ms: { min: 10, max: 1000, step: 1, label: 'Release (ms)' },
  makeup_gain_db: { min: -12, max: 12, step: 0.1, label: 'Makeup (dB)' },
  frequency_hz: { min: 20, max: 20000, step: 1, label: 'Frequency (Hz)' },
  gain_db: { min: -18, max: 18, step: 0.1, label: 'Gain (dB)' },
  q: { min: 0.2, max: 10, step: 0.1, label: 'Q' },
  room_size: { min: 0, max: 0.9, step: 0.01, label: 'Room size' },
  damping: { min: 0, max: 0.95, step: 0.01, label: 'Damping' },
  wet: { min: 0, max: 1, step: 0.01, label: 'Wet' },
  dry: { min: 0, max: 1, step: 0.01, label: 'Dry' },
  width: { min: 0, max: 1, step: 0.01, label: 'Width' },
};

const getTrackEffectPreset = (effects?: TrackEffect[]): string => {
  const firstId = effects?.[0]?.id || '';
  if (firstId.startsWith('vocal_clean_')) return 'vocal_clean';
  if (firstId.startsWith('warm_room_')) return 'warm_room';
  if (firstId.startsWith('vocal_presence_')) return 'vocal_presence';
  return effects?.length ? 'custom' : 'none';
};

const createTrackEffectPreset = (preset: string): TrackEffect[] =>
  (TRACK_EFFECT_PRESETS[preset] || []).map((effect) => ({
    ...effect,
    params: { ...effect.params },
  }));

const TRACK_COLORS = [
  '#0a84ff', // Electric Blue (Primary)
  '#ff9f0a', // Vivid Orange
  '#30d158', // Neon Green
  '#bf5af2', // Vivid Purple
  '#ff375f', // Hot Pink
  '#64d2ff', // Cyan Sky
];

export const MultiTrackPanel: React.FC<MultiTrackPanelProps> = ({
  tracks,
  currentTrackId,
  onSelectTrack,
  onAddTrack,
  onDuplicateTrack,
  onDeleteTrack,
  onUpdateTrack,
  showGhostNotes,
  setShowGhostNotes,
  customVoicebanks,
  onImportProject,
  isCollapsed = false,
  onToggleCollapse,
  layout = 'top',
}) => {
  const currentTrack = tracks.find((t) => t.id === currentTrackId) || tracks[0];
  const [expandedFxTrackId, setExpandedFxTrackId] = React.useState<string | null>(null);

  if (layout === 'sidebar') {
    if (isCollapsed) {
      return (
        <aside
          aria-label="Track List"
          className="w-10 shrink-0 h-full bg-[var(--vose-bg-panel)] border-r border-[var(--vose-border)] flex flex-col items-center py-2 gap-2 select-none"
        >
          {onToggleCollapse && (
            <button
              onClick={onToggleCollapse}
              className="w-7 h-7 rounded-md text-[var(--vose-text-secondary)] hover:text-[var(--vose-text-primary)] hover:bg-[var(--vose-bg-elevated)] flex items-center justify-center transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
              title="トラックリストを展開"
              aria-label="トラックリストを展開"
              aria-expanded={false}
            >
              <ChevronRight className="w-4 h-4" />
            </button>
          )}
          <div className="flex flex-col items-center gap-1 pt-0.5">
            <Layers className="w-4 h-4 text-[#86efac]" />
            <span className="text-[10px] font-mono px-1 rounded bg-[#86efac]/20 text-[#86efac] border border-[#86efac]/40 tabular-nums leading-4">
              {tracks.length}
            </span>
          </div>
          <div className="w-5 h-px bg-[var(--vose-border)]" />
          <div className="vose-track-sidebar flex-1 min-h-0 overflow-y-auto overflow-x-hidden flex flex-col items-center gap-1.5 w-full py-1">
            {tracks.map((t, idx) => {
              const isSelected = t.id === currentTrackId;
              const trackColor = t.color || TRACK_COLORS[idx % TRACK_COLORS.length];
              return (
                <button
                  key={t.id}
                  onClick={() => onSelectTrack(t.id)}
                  className={`w-6 h-6 rounded-md flex items-center justify-center border transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] ${
                    isSelected
                      ? 'bg-[var(--vose-bg-elevated)] border-[#86efac] ring-1 ring-[#86efac]/40'
                      : 'bg-[var(--vose-bg-base)] border-[var(--vose-border)] hover:bg-[var(--vose-bg-hover)]'
                  }`}
                  title={`${t.name}${t.isMuted ? ' (Muted)' : ''}${t.isSolo ? ' (Solo)' : ''}`}
                  aria-label={t.name}
                  aria-pressed={isSelected}
                >
                  <span
                    className={`w-2.5 h-2.5 rounded-full ${t.isMuted ? 'opacity-40' : ''}`}
                    style={{ backgroundColor: trackColor }}
                  />
                </button>
              );
            })}
          </div>
          <button
            onClick={() => onAddTrack('vocal')}
            className="w-7 h-7 rounded-md bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] flex items-center justify-center transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
            title="ボーカルトラックを追加"
            aria-label="ボーカルトラックを追加"
          >
            <Plus className="w-4 h-4" />
          </button>
        </aside>
      );
    }

    return (
      <aside
        aria-label="Track List"
        className="w-[240px] shrink-0 h-full bg-[var(--vose-bg-panel)] border-r border-[var(--vose-border)] flex flex-col overflow-hidden select-none"
      >
        {/* Sidebar Header */}
        <div className="h-10 px-2.5 bg-[var(--vose-bg-base)] border-b border-[var(--vose-border)] flex items-center justify-between gap-2 shrink-0">
          <div className="flex min-w-0 items-center gap-1.5">
            <Layers className="w-4 h-4 text-[#86efac] shrink-0" />
            <span className="font-semibold text-xs text-[var(--vose-text-primary)] truncate">Track List</span>
            <span className="text-[10px] font-mono px-1.5 rounded bg-[#86efac]/20 text-[#86efac] border border-[#86efac]/40 tabular-nums shrink-0">
              {tracks.length}
            </span>
          </div>
          {onToggleCollapse && (
            <button
              onClick={onToggleCollapse}
              className="w-7 h-7 rounded-md text-[var(--vose-text-secondary)] hover:text-[var(--vose-text-primary)] hover:bg-[var(--vose-bg-elevated)] flex items-center justify-center transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
              title="トラックリストを折りたたむ"
              aria-label="トラックリストを折りたたむ"
              aria-expanded={true}
            >
              <ChevronLeft className="w-4 h-4" />
            </button>
          )}
        </div>

        {/* Sidebar Actions */}
        <div className="p-2 bg-[var(--vose-bg-base)]/60 border-b border-[var(--vose-border)] flex flex-col gap-1.5 shrink-0">
          <div className="grid grid-cols-2 gap-1.5">
            <button
              onClick={() => onAddTrack('vocal')}
              className="text-[11px] bg-[#86efac] hover:bg-[#6ee7b7] active:bg-[#4ade80] text-[#0f1f17] font-semibold px-2 py-1 rounded-md transition flex items-center justify-center gap-1 border border-[#86efac] shadow-sm cursor-pointer whitespace-nowrap"
            >
              <Plus className="w-3.5 h-3.5 shrink-0" />
              <span>Vocal</span>
            </button>
            <button
              onClick={() => onAddTrack('wave')}
              className="text-[11px] bg-[var(--vose-bg-elevated)] hover:bg-[var(--vose-bg-hover)] text-[var(--vose-text-primary)] font-medium px-2 py-1 rounded-md transition flex items-center justify-center gap-1 border border-[var(--vose-border)] cursor-pointer whitespace-nowrap"
            >
              <Music className="w-3.5 h-3.5 text-[#bf5af2] shrink-0" />
              <span>WAV</span>
            </button>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              onClick={() => setShowGhostNotes(!showGhostNotes)}
              className={`flex-1 text-[10px] px-2 py-1 rounded-md transition flex items-center justify-center gap-1 border whitespace-nowrap cursor-pointer ${
                showGhostNotes
                  ? 'bg-[#86efac]/20 text-[#86efac] border-[#86efac]/60'
                  : 'bg-[var(--vose-bg-elevated)] text-[var(--vose-text-secondary)] hover:text-[var(--vose-text-primary)] border-[var(--vose-border)]'
              }`}
              title="ピアノロール上に別トラックのノート・ピッチを透かし(ゴースト)表示"
            >
              {showGhostNotes ? <Eye className="w-3 h-3 text-[#86efac] shrink-0" /> : <EyeOff className="w-3 h-3 text-[#7d7d86] shrink-0" />}
              <span>Ghost</span>
            </button>
            {onImportProject && (
              <button
                onClick={onImportProject}
                className="flex-1 text-[10px] bg-[var(--vose-bg-elevated)] hover:bg-[var(--vose-bg-hover)] text-[#86efac] hover:text-[#a7f3d0] font-medium px-2 py-1 rounded-md transition flex items-center justify-center gap-1 border border-[var(--vose-border)] whitespace-nowrap cursor-pointer"
                title="UST / VSQX / SVP / MIDI ファイルを選択して読み込み"
              >
                <Upload className="w-3 h-3 text-[#86efac] shrink-0" />
                <span>読込</span>
              </button>
            )}
          </div>
        </div>

        {/* Vertical Track Cards List */}
        <div className="vose-track-sidebar flex-1 min-h-0 overflow-y-auto overflow-x-hidden p-2 flex flex-col gap-1.5">
          {tracks.map((t, idx) => {
            const isSelected = t.id === currentTrackId;
            const trackColor = t.color || TRACK_COLORS[idx % TRACK_COLORS.length];
            const fxPreset = getTrackEffectPreset(t.effects);
            const isFxExpanded = expandedFxTrackId === t.id;
            const updateEffect = (effectId: string, changes: Partial<TrackEffect>) => {
              const updatedEffects = (t.effects || []).map((effect) =>
                effect.id === effectId
                  ? {
                      ...effect,
                      ...changes,
                      params: { ...effect.params, ...(changes.params || {}) },
                    }
                  : effect
              );
              onUpdateTrack(t.id, { effects: updatedEffects });
            };

            return (
              <div
                key={t.id}
                role="button"
                tabIndex={0}
                aria-pressed={isSelected}
                onClick={() => onSelectTrack(t.id)}
                onKeyDown={(e) => {
                  if (e.target !== e.currentTarget) return;
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    onSelectTrack(t.id);
                  }
                }}
                className={`w-full p-2 rounded-lg border transition-[background-color,border-color,box-shadow] duration-150 cursor-pointer flex flex-col gap-1.5 shrink-0 ${
                  isSelected
                    ? 'bg-[var(--vose-bg-elevated)] border-[#86efac] shadow-md shadow-[#86efac]/15 ring-1 ring-[#86efac]/35'
                    : 'bg-[var(--vose-bg-base)] hover:bg-[#232327] border-[var(--vose-border)] text-[var(--vose-text-secondary)]'
                }`}
              >
                {/* Row 1: Color dot, name, type badge & quick actions */}
                <div className="flex items-center justify-between gap-1 min-w-0">
                  <div className="flex items-center gap-1.5 min-w-0 flex-1">
                    <div
                      className="w-2.5 h-2.5 shrink-0 rounded-full ring-1 ring-white/15"
                      style={{ backgroundColor: trackColor }}
                    />
                    <input
                      type="text"
                      value={t.name}
                      onClick={(e) => e.stopPropagation()}
                      onChange={(e) => onUpdateTrack(t.id, { name: e.target.value })}
                      className="bg-transparent font-bold text-[11px] text-[var(--vose-text-primary)] border-b border-transparent hover:border-[var(--vose-border)] focus:border-[#86efac] focus:outline-none w-full min-w-0 truncate"
                    />
                  </div>
                  <div className="flex items-center gap-0.5 shrink-0">
                    <button
                      onClick={(e) => {
                        e.stopPropagation();
                        onDuplicateTrack(t.id);
                      }}
                      className="w-5 h-5 flex items-center justify-center hover:bg-[var(--vose-bg-hover)] rounded text-[var(--vose-text-secondary)] hover:text-[#86efac] transition cursor-pointer"
                      title="トラック複製"
                      aria-label="トラック複製"
                    >
                      <Copy className="w-3 h-3" />
                    </button>
                    {tracks.length > 1 && (
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          onDeleteTrack(t.id);
                        }}
                        className="w-5 h-5 flex items-center justify-center hover:bg-[var(--vose-bg-hover)] rounded text-[var(--vose-text-secondary)] hover:text-[#ff453a] transition cursor-pointer"
                        title="トラック削除"
                        aria-label="トラック削除"
                      >
                        <Trash2 className="w-3 h-3" />
                      </button>
                    )}
                  </div>
                </div>

                {/* Row 2: Type / Note count & compact voicebank */}
                <div className="flex items-center gap-1.5 min-w-0">
                  <span className={`shrink-0 text-[9px] font-mono px-1 py-0.5 rounded border leading-none ${
                    t.type === 'vocal'
                      ? 'bg-[#86efac]/10 text-[#a7f3d0] border-[#86efac]/30'
                      : 'bg-[#bf5af2]/10 text-[#d6a8ff] border-[#bf5af2]/30'
                  }`}>
                    {t.type === 'vocal' ? 'VCL' : 'WAV'}
                  </span>
                  {t.type === 'vocal' ? (
                    <select
                      value={t.voicebank || ''}
                      onClick={(e) => e.stopPropagation()}
                      onChange={(e) => onUpdateTrack(t.id, { voicebank: e.target.value })}
                      className="min-w-0 flex-1 bg-[var(--vose-bg-base)] text-[var(--vose-text-primary)] text-[10px] border border-[var(--vose-border)] rounded px-1 py-0.5 focus:border-[#86efac] focus:outline-none"
                      title="使用音源"
                    >
                      <option value="">(既定音源)</option>
                      {customVoicebanks.map((vb) => (
                        <option key={vb.name} value={vb.name}>
                          {vb.name}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <span className="min-w-0 flex-1 text-[10px] text-[#d6a8ff] truncate flex items-center gap-1">
                      <Disc className="w-3 h-3 text-[#bf5af2] shrink-0" />
                      <span className="truncate">伴奏オーディオ</span>
                    </span>
                  )}
                  {t.type === 'vocal' && (
                    <span className="text-[9px] font-mono text-[#7d7d86] tabular-nums shrink-0">
                      {t.notes.length}音
                    </span>
                  )}
                </div>

                {/* Row 3: M / S & Volume */}
                <div className="flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                  <button
                    onClick={() => onUpdateTrack(t.id, { isMuted: !t.isMuted })}
                    className={`w-6 h-5 text-[9px] font-mono font-bold rounded border transition cursor-pointer shrink-0 ${
                      t.isMuted ? 'bg-[#ff453a]/20 text-[#ff453a] border-[#ff453a]/60' : 'bg-[var(--vose-bg-base)] text-[var(--vose-text-secondary)] border-[var(--vose-border)] hover:text-[var(--vose-text-primary)]'
                    }`}
                    title="ミュート"
                  >
                    M
                  </button>
                  <button
                    onClick={() => onUpdateTrack(t.id, { isSolo: !t.isSolo })}
                    className={`w-6 h-5 text-[9px] font-mono font-bold rounded border transition cursor-pointer shrink-0 ${
                      t.isSolo ? 'bg-[#ff9f0a]/20 text-[#ff9f0a] border-[#ff9f0a]/60' : 'bg-[var(--vose-bg-base)] text-[var(--vose-text-secondary)] border-[var(--vose-border)] hover:text-[var(--vose-text-primary)]'
                    }`}
                    title="ソロ"
                  >
                    S
                  </button>
                  <input
                    type="range"
                    min="0"
                    max="1"
                    step="0.01"
                    value={Math.max(0, Math.min(1, t.volume))}
                    onChange={(e) => onUpdateTrack(t.id, { volume: parseFloat(e.target.value) })}
                    className="flex-1 min-w-0 accent-[#86efac] h-1 bg-[var(--vose-bg-base)] rounded"
                    title={`音量: ${Math.round(t.volume * 100)}%`}
                  />
                  <span className="text-[9px] font-mono text-[var(--vose-text-secondary)] tabular-nums w-7 text-right shrink-0">
                    {Math.round(t.volume * 100)}%
                  </span>
                </div>

                {/* Row 4: Pan & compact FX toggle */}
                <div className="flex items-center gap-1.5 pt-1 border-t border-[var(--vose-border)]/70" onClick={(e) => e.stopPropagation()}>
                  <span className="text-[9px] font-mono text-[#7d7d86] shrink-0">Pan</span>
                  <input
                    type="range"
                    min="-1"
                    max="1"
                    step="0.01"
                    value={Math.max(-1, Math.min(1, t.pan ?? 0))}
                    onChange={(e) => onUpdateTrack(t.id, { pan: parseFloat(e.target.value) })}
                    className="flex-1 min-w-0 accent-[#86efac] h-1 bg-[var(--vose-bg-base)] rounded"
                    title={`Pan: ${Math.round((t.pan ?? 0) * 100)}`}
                  />
                  <button
                    type="button"
                    onClick={() => setExpandedFxTrackId(isFxExpanded ? null : t.id)}
                    aria-expanded={isFxExpanded}
                    className={`shrink-0 text-[9px] font-mono px-1.5 py-0.5 rounded border transition flex items-center gap-1 cursor-pointer ${
                      isFxExpanded || fxPreset !== 'none'
                        ? 'bg-[#86efac]/15 text-[#86efac] border-[#86efac]/50'
                        : 'bg-[var(--vose-bg-base)] text-[var(--vose-text-secondary)] border-[var(--vose-border)] hover:text-[var(--vose-text-primary)]'
                    }`}
                    title="トラックFX設定を開閉"
                  >
                    <Sliders className="w-2.5 h-2.5" />
                    <span>FX</span>
                  </button>
                </div>

                {/* Expandable FX Details (Only visible when toggled open) */}
                {isFxExpanded && (
                  <div
                    className="rounded-md bg-[var(--vose-bg-base)]/90 border border-[var(--vose-border)] p-1.5 space-y-2"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <select
                      value={fxPreset}
                      onChange={(e) => {
                        const preset = e.target.value;
                        if (preset !== 'custom') {
                          onUpdateTrack(t.id, { effects: createTrackEffectPreset(preset) });
                        }
                      }}
                      className="w-full bg-[var(--vose-bg-panel)] text-[var(--vose-text-primary)] text-[10px] border border-[var(--vose-border)] rounded px-1.5 py-1 focus:border-[#86efac] focus:outline-none"
                      title="選択トラックに適用するEQ / Compressor / Reverb"
                    >
                      <option value="none">Off</option>
                      <option value="vocal_clean">Vocal Clean</option>
                      <option value="warm_room">Warm Room</option>
                      <option value="vocal_presence">Vocal Presence</option>
                      {fxPreset === 'custom' && (
                        <option value="custom" disabled>{'Custom (' + (t.effects?.length ?? 0) + ')'}</option>
                      )}
                    </select>
                    {(t.effects?.length ?? 0) > 0 && (
                      <div className="space-y-1.5 border-t border-[var(--vose-border)] pt-1.5">
                        {t.effects?.map((effect) => (
                          <div key={effect.id} className="space-y-1">
                            <label className="flex items-center gap-1.5 text-[9px] font-semibold text-[var(--vose-text-primary)]">
                              <input
                                type="checkbox"
                                checked={effect.enabled}
                                onChange={(e) => updateEffect(effect.id, { enabled: e.target.checked })}
                                className="accent-[#86efac]"
                              />
                              <span>{effect.type.toUpperCase()}</span>
                            </label>
                            {Object.entries(effect.params).map(([parameter, value]) => {
                              const range = TRACK_EFFECT_PARAM_RANGES[parameter] || {
                                min: 0, max: 1, step: 0.01, label: parameter,
                              };
                              const safeValue = Math.min(range.max, Math.max(range.min, value));
                              return (
                                <label key={parameter} className="block space-y-0.5">
                                  <span className="flex items-center justify-between gap-1 text-[8px] text-[var(--vose-text-secondary)]">
                                    <span>{range.label}</span>
                                    <span className="font-mono">{Number(value).toFixed(2)}</span>
                                  </span>
                                  <input
                                    type="range"
                                    min={range.min}
                                    max={range.max}
                                    step={range.step}
                                    value={safeValue}
                                    onChange={(e) => updateEffect(effect.id, {
                                      params: { [parameter]: parseFloat(e.target.value) },
                                    })}
                                    className="w-full h-1 accent-[#86efac]"
                                  />
                                </label>
                              );
                            })}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </aside>
    );
  }

  return (
    <div className="bg-[var(--vose-bg-panel)] border-b border-[var(--vose-border)] flex flex-col shrink-0 select-none transition-all">
      {/* Panel Header */}
      <div className="min-h-10 px-2.5 sm:px-3 py-1 bg-[var(--vose-bg-base)] border-b border-[var(--vose-border)] flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-center space-x-2">
          {onToggleCollapse && (
            <button
              onClick={onToggleCollapse}
              className="min-w-7 h-7 p-1 rounded text-[var(--vose-text-secondary)] hover:text-[var(--vose-text-primary)] hover:bg-[var(--vose-bg-elevated)] transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[#18181a]"
              title={isCollapsed ? 'トラックリストを展開' : 'トラックリストを折りたたむ'}
              aria-label={isCollapsed ? 'トラックリストを展開' : 'トラックリストを折りたたむ'}
              aria-expanded={!isCollapsed}
            >
              {isCollapsed ? <ChevronRight className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
            </button>
          )}
          <Layers className="w-4 h-4 text-[#86efac] shrink-0" />
          <span className="font-semibold text-xs text-[var(--vose-text-primary)] whitespace-nowrap">Track List</span>
          <span className="text-[10px] font-mono px-1.5 py-0.2 rounded bg-[#86efac]/20 text-[#86efac] border border-[#86efac]/40 tabular-nums shrink-0">
            {tracks.length}
          </span>
          {isCollapsed && currentTrack && (
            <span className="text-xs text-[var(--vose-text-secondary)] truncate max-w-[120px] sm:max-w-[180px] font-medium ml-1">
              Active: <span className="text-[#86efac] font-bold">{currentTrack.name}</span>
            </span>
          )}
        </div>

        <div className="flex items-center space-x-1.5 sm:space-x-2 overflow-x-auto max-w-full py-0.5 shrink-0">
          {/* Ghost Notes Toggle */}
          <button
            onClick={() => setShowGhostNotes(!showGhostNotes)}
            className={`text-[11px] px-2 py-1 rounded-md transition flex items-center space-x-1 border whitespace-nowrap shrink-0 ${
              showGhostNotes
                ? 'bg-[#86efac]/20 text-[#86efac] border-[#86efac]/60'
                : 'bg-[var(--vose-bg-elevated)] text-[var(--vose-text-secondary)] hover:text-[var(--vose-text-primary)] border-[var(--vose-border)]'
            }`}
            title="ピアノロール上に別トラックのノート・ピッチを透かし(ゴースト)表示"
          >
            {showGhostNotes ? <Eye className="w-3.5 h-3.5 text-[#86efac] shrink-0" /> : <EyeOff className="w-3.5 h-3.5 text-[#7d7d86] shrink-0" />}
            <span>Ghost</span>
          </button>

          <div className="h-4 w-px bg-[#303034] hidden sm:block shrink-0" />

          {/* Import UST/Project into Track */}
          {onImportProject && (
            <button
              onClick={onImportProject}
              className="text-[11px] bg-[var(--vose-bg-elevated)] hover:bg-[var(--vose-bg-hover)] text-[#86efac] hover:text-[#a7f3d0] font-medium px-2 py-1 rounded-md transition flex items-center space-x-1 border border-[var(--vose-border)] whitespace-nowrap shrink-0"
              title="UST / VSQX / SVP / MIDI ファイルを選択して読み込み"
            >
              <Upload className="w-3.5 h-3.5 text-[#86efac] shrink-0" />
              <span className="hidden md:inline">UST/MIDI読込</span>
            </button>
          )}

          {/* Add Vocal Track */}
          <button
            onClick={() => onAddTrack('vocal')}
            className="text-[11px] bg-[#86efac] hover:bg-[#6ee7b7] active:bg-[#4ade80] text-[#0f1f17] font-semibold px-2 py-1 rounded-md transition flex items-center space-x-1 border border-[#86efac] shadow-sm cursor-pointer whitespace-nowrap shrink-0"
          >
            <Plus className="w-3.5 h-3.5 shrink-0" />
            <span>+ Vocal</span>
          </button>

          {/* Add Audio Track */}
          <button
            onClick={() => onAddTrack('wave')}
            className="text-[11px] bg-[var(--vose-bg-elevated)] hover:bg-[var(--vose-bg-hover)] text-[var(--vose-text-primary)] font-medium px-2 py-1 rounded-md transition flex items-center space-x-1 border border-[var(--vose-border)] cursor-pointer whitespace-nowrap shrink-0"
          >
            <Music className="w-3.5 h-3.5 text-[#bf5af2] shrink-0" />
            <span>+ WAV</span>
          </button>
        </div>
      </div>

      {/* Track List Strip (Hidden when collapsed) */}
      {!isCollapsed && (
      <div className="vose-track-strip px-1.5 py-1.5 sm:p-2 flex gap-1.5 sm:gap-2 overflow-x-auto">
        {tracks.map((t, idx) => {
          const isSelected = t.id === currentTrackId;
          const trackColor = t.color || TRACK_COLORS[idx % TRACK_COLORS.length];
          const updateEffect = (effectId: string, changes: Partial<TrackEffect>) => {
            const updatedEffects = (t.effects || []).map((effect) =>
              effect.id === effectId
                ? {
                    ...effect,
                    ...changes,
                    params: { ...effect.params, ...(changes.params || {}) },
                  }
                : effect
            );
            onUpdateTrack(t.id, { effects: updatedEffects });
          };

          return (
            <div
              key={t.id}
              role="button"
              tabIndex={0}
              aria-pressed={isSelected}
              onClick={() => onSelectTrack(t.id)}
              onKeyDown={(e) => {
                if (e.target !== e.currentTarget) return;
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelectTrack(t.id);
                }
              }}
              className={`min-w-[176px] sm:min-w-[190px] md:min-w-[210px] p-2 sm:p-2.5 rounded-lg border transition-[background-color,border-color,box-shadow] duration-150 cursor-pointer flex flex-col justify-between gap-1.5 sm:gap-2 relative group ${
                isSelected
                  ? 'bg-[var(--vose-bg-elevated)] border-[#86efac] shadow-md shadow-[#86efac]/20 ring-1 ring-[#86efac]/40'
                  : 'bg-[var(--vose-bg-base)] hover:bg-[#232327] border-[var(--vose-border)] text-[var(--vose-text-secondary)]'
              }`}
            >
              {/* Color Stripe Header */}
              <div className="flex items-start justify-between gap-2 min-w-0">
                <div className="flex min-w-0 items-center gap-2">
                  <div
                    className="w-2.5 h-2.5 shrink-0 rounded-full shadow-sm ring-1 ring-white/10"
                    style={{ backgroundColor: trackColor }}
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex min-w-0 items-center gap-1.5">
                  <input
                    type="text"
                    value={t.name}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => onUpdateTrack(t.id, { name: e.target.value })}
                    className="bg-transparent font-bold text-xs text-[var(--vose-text-primary)] border-b border-transparent hover:border-[var(--vose-border)] focus:border-[#86efac] focus:outline-none w-full min-w-0 max-w-[8rem] truncate"
                  />
                  <span className={`shrink-0 text-[9px] font-mono px-1.5 py-0.5 rounded border ${
                    t.type === 'vocal'
                      ? 'bg-[#86efac]/10 text-[#a7f3d0] border-[#86efac]/30'
                      : 'bg-[#bf5af2]/10 text-[#d6a8ff] border-[#bf5af2]/30'
                  }`}>
                    {t.type === 'vocal' ? 'VOCAL' : 'WAV'}
                  </span>
                    </div>
                    <div className="mt-1 text-[9px] text-[#7d7d86] truncate">
                      {t.type === 'vocal' ? `${t.notes.length}音` : 'WAVトラック'}
                    </div>
                  </div>
                </div>

                <div className="flex shrink-0 items-center gap-0.5">
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      onDuplicateTrack(t.id);
                    }}
                    className="min-w-7 h-7 p-1 hover:bg-[var(--vose-bg-elevated)] rounded-md text-[var(--vose-text-secondary)] hover:text-[#86efac] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[#18181a] transition"
                    title="トラック複製"
                  >
                    <Copy className="w-3 h-3" />
                  </button>

                  {tracks.length > 1 && (
                    <button
                      onClick={(e) => {
                        e.stopPropagation();
                        onDeleteTrack(t.id);
                      }}
                      className="min-w-7 h-7 p-1 hover:bg-[var(--vose-bg-elevated)] rounded-md text-[var(--vose-text-secondary)] hover:text-[#ff453a] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-[#18181a] transition"
                      title="トラック削除"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  )}
                </div>
              </div>

              {/* Voicebank / Type details */}
              {t.type === 'vocal' ? (
                <div className="rounded-md bg-[var(--vose-bg-base)]/80 border border-[var(--vose-border)] px-2 py-1.5">
                  <div className="text-[8px] sm:text-[9px] uppercase tracking-wide text-[#6f6f78] mb-1">音源</div>
                  <div className="text-[10px] text-[var(--vose-text-secondary)] flex items-center justify-between gap-2">
                  <select
                    value={t.voicebank || ''}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => onUpdateTrack(t.id, { voicebank: e.target.value })}
                    className="min-w-0 w-full bg-[var(--vose-bg-base)] text-[var(--vose-text-primary)] text-[10px] border border-[var(--vose-border)] rounded px-1.5 py-1 max-w-[150px] focus:border-[#86efac] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[#18181a]"
                  >
                    <option value="">(既定音源)</option>
                    {customVoicebanks.map((vb) => (
                      <option key={vb.name} value={vb.name}>
                        {vb.name}
                      </option>
                    ))}
                  </select>
                </div>
                </div>
              ) : (
                <div className="rounded-md bg-[var(--vose-bg-base)]/80 border border-[var(--vose-border)] px-2 py-2 text-[10px] text-[#bf5af2] flex items-center gap-1.5">
                  <Disc className="w-3 h-3 text-[#bf5af2]" />
                  <span className="truncate">オーディオ伴奏トラック</span>
                </div>
              )}

              {/* Track effect preset uses the same serialized chain as Desktop. */}
              <div
                className="rounded-md bg-[var(--vose-bg-base)]/80 border border-[var(--vose-border)] px-2 py-1.5 space-y-2"
                onClick={(e) => e.stopPropagation()}
              >
                <div className="flex items-center gap-2">
                  <span className="text-[9px] font-semibold tracking-wide text-[var(--vose-text-secondary)] shrink-0">TRACK FX</span>
                  <select
                    value={getTrackEffectPreset(t.effects)}
                    onChange={(e) => {
                      const preset = e.target.value;
                      if (preset !== 'custom') {
                        onUpdateTrack(t.id, { effects: createTrackEffectPreset(preset) });
                      }
                    }}
                    className="min-w-0 flex-1 bg-[var(--vose-bg-base)] text-[var(--vose-text-primary)] text-[10px] border border-[var(--vose-border)] rounded px-1.5 py-1 focus:border-[#86efac] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                    title="選択トラックに適用するEQ / Compressor / Reverb"
                  >
                    <option value="none">Off</option>
                    <option value="vocal_clean">Vocal Clean</option>
                    <option value="warm_room">Warm Room</option>
                    <option value="vocal_presence">Vocal Presence</option>
                    {getTrackEffectPreset(t.effects) === 'custom' && (
                      <option value="custom" disabled>{'Custom (' + (t.effects?.length ?? 0) + ')'}</option>
                    )}
                  </select>
                  <button
                    type="button"
                    disabled={!t.effects?.length}
                    onClick={() => setExpandedFxTrackId(
                      expandedFxTrackId === t.id ? null : t.id
                    )}
                    className="text-[9px] px-1.5 py-1 rounded border border-[var(--vose-border)] text-[var(--vose-text-secondary)] disabled:opacity-40 hover:text-[var(--vose-text-primary)]"
                    aria-expanded={expandedFxTrackId === t.id}
                    title="各エフェクトのパラメータを編集"
                  >
                    {expandedFxTrackId === t.id ? '閉じる' : '調整'}
                  </button>
                </div>
                {expandedFxTrackId === t.id && (t.effects?.length ?? 0) > 0 && (
                  <div className="space-y-2 border-t border-[var(--vose-border)] pt-2">
                    {t.effects?.map((effect) => (
                      <div key={effect.id} className="space-y-1.5">
                        <label className="flex items-center gap-1.5 text-[9px] font-semibold text-[var(--vose-text-primary)]">
                          <input
                            type="checkbox"
                            checked={effect.enabled}
                            onChange={(e) => updateEffect(effect.id, { enabled: e.target.checked })}
                            className="accent-[#86efac]"
                          />
                          <span>{effect.type.toUpperCase()}</span>
                        </label>
                        {Object.entries(effect.params).map(([parameter, value]) => {
                          const range = TRACK_EFFECT_PARAM_RANGES[parameter] || {
                            min: 0, max: 1, step: 0.01, label: parameter,
                          };
                          const safeValue = Math.min(range.max, Math.max(range.min, value));
                          return (
                            <label key={parameter} className="block space-y-0.5">
                              <span className="flex items-center justify-between gap-2 text-[8px] text-[var(--vose-text-secondary)]">
                                <span>{range.label}</span>
                                <span className="font-mono">{Number(value).toFixed(2)}</span>
                              </span>
                              <input
                                type="range"
                                min={range.min}
                                max={range.max}
                                step={range.step}
                                value={safeValue}
                                onChange={(e) => updateEffect(effect.id, {
                                  params: { [parameter]: parseFloat(e.target.value) },
                                })}
                                className="w-full h-1 accent-[#86efac]"
                              />
                            </label>
                          );
                        })}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Volume Slider & Mute / Solo Controls */}
              <div className="flex items-center justify-between pt-1.5 sm:pt-2 border-t border-[var(--vose-border)]" onClick={(e) => e.stopPropagation()}>
                <div className="flex items-center gap-1.5 min-w-0 flex-1 mr-2">
                  <button
                    onClick={() => onUpdateTrack(t.id, { isMuted: !t.isMuted })}
                    className={`min-w-7 h-7 px-1.5 text-[9px] font-mono font-bold rounded border transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[#1f1f22] ${
                      t.isMuted ? 'bg-[#ff453a]/20 text-[#ff453a] border-[#ff453a]/60' : 'bg-[var(--vose-bg-base)] text-[var(--vose-text-secondary)] border-[var(--vose-border)] hover:text-[var(--vose-text-primary)]'
                    }`}
                  >
                    M
                  </button>
                  <button
                    onClick={() => onUpdateTrack(t.id, { isSolo: !t.isSolo })}
                    className={`min-w-7 h-7 px-1.5 text-[9px] font-mono font-bold rounded border transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[#1f1f22] ${
                      t.isSolo ? 'bg-[#ff9f0a]/20 text-[#ff9f0a] border-[#ff9f0a]/60' : 'bg-[var(--vose-bg-base)] text-[var(--vose-text-secondary)] border-[var(--vose-border)] hover:text-[var(--vose-text-primary)]'
                    }`}
                  >
                    S
                  </button>
                  <input
                    type="range"
                    min="-1"
                    max="1"
                    step="0.01"
                    value={Math.max(-1, Math.min(1, t.pan ?? 0))}
                    onChange={(e) => onUpdateTrack(t.id, { pan: parseFloat(e.target.value) })}
                    className="w-14 accent-[#86efac] h-1.5 bg-[var(--vose-bg-base)] rounded"
                    title={`Pan: ${Math.round((t.pan ?? 0) * 100)}`}
                  />
                  <input
                    type="range"
                    min="0"
                    max="1"
                    step="0.01"
                    value={Math.max(0, Math.min(1, t.volume))}
                    onChange={(e) => onUpdateTrack(t.id, { volume: parseFloat(e.target.value) })}
                    className="w-full accent-[#86efac] h-1.5 bg-[var(--vose-bg-base)] rounded"
                    title={`音量: ${Math.round(t.volume * 100)}%`}
                  />
                </div>
                <span className="text-[10px] font-mono text-[var(--vose-text-secondary)] font-semibold w-7 text-right">
                  {Math.round(t.volume * 100)}%
                </span>
              </div>
            </div>
          );
        })}
      </div>
      )}
    </div>
  );
};

export default MultiTrackPanel;
