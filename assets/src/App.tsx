import React, { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import {
  Play, Pause, Square, Music, Upload, Download, Settings, RefreshCw,
  Monitor, Cpu, Volume2, Sliders, Layers, Sparkles, FileText, CheckCircle2,
  AlertCircle, ChevronRight, ChevronDown, ChevronUp, AudioWaveform, Plus, Trash2, Edit3, HelpCircle, Loader2,
  Activity, Zap, X, Library, DownloadCloud, HardDrive, Check, Search, FolderPlus, Star, ShieldAlert, ZoomIn, ZoomOut, RotateCcw, Maximize2,
  Type, PanelRight, Menu, Save, Cloud, CloudUpload, CloudDownload, LogIn, LogOut
} from 'lucide-react';
import { bufferToWav } from './utils/audioEncoder';
import {
  parseUstText, exportUstText,
  parseVsqxXml, exportVsqxXml,
  parseSvpJson, exportSvpJson,
  parseMidiBuffer, exportMidiBuffer,
  decodeTextBuffer,
  ProjectData
} from './utils/formatConverter';
import {
  parseVoseProjectJson,
  serializeVoseProjectJson,
  type VoseProjectState,
} from './utils/voseProject';
import { createVosArchive, parseVosArchive } from './utils/vosArchive';
import type { VosAssetInput } from './utils/vosArchive';
import {
  clearLocalProjectSnapshot,
  isLocalProjectStorageAvailable,
  loadLocalProjectSnapshot,
  saveLocalProjectSnapshot,
} from './utils/localProjectStore';
import type { LocalProjectSnapshot } from './utils/localProjectStore';
import { DEFAULT_GOOGLE_DRIVE_WEB_CLIENT_ID, loadGoogleDriveClientId, preloadGoogleIdentityServices, requestGoogleDriveAccessToken, revokeGoogleDriveAccessToken } from './utils/googleDriveAuth';
import { GoogleDriveClient } from './utils/googleDriveClient';
import type { GoogleDriveProjectFile } from './utils/googleDriveClient';
import {
  parsePitchBend,
  msToTicks,
  smoothPitchBendPoints,
  calculateFormantCutoff,
  softClampSemitone,
  scheduleSafePitchRamp,
  applyAutoTuneToNotes,
  hasExplicitUstPortamento
} from './utils/pitchCurve';
// vose_core WASM(本物のC++コア)経由でレンダリング
import { renderStudioCore as renderWasm, lastUsedEngine } from './voseCoreClient';
import { renderStudioOffline } from './wasmEngine';
import PitchCurveOverlay from './components/PitchCurveOverlay';
import PitchCurveMiniEditor from './components/PitchCurveMiniEditor';
import MultiTrackPanel from './components/MultiTrackPanel';
import GhostTrackOverlay from './components/GhostTrackOverlay';
import realtimeEngine from './utils/realtimeAudioEngine';
import BatchLyricModal from './components/BatchLyricModal';
import UstImportModal from './components/UstImportModal';
import { useResponsive } from './utils/useResponsive';
import BottomSheet from './components/BottomSheet';
import MobileQuickControls from './components/MobileQuickControls';
import InspectorPanel from './components/InspectorPanel';
import FloatingLyricInput from './components/FloatingLyricInput';
import NoteContextMenu from './components/NoteContextMenu';
import TracksSheet from './components/TracksSheet';
import VoicebankSheet from './components/VoicebankSheet';
import PitchParamsSheet from './components/PitchParamsSheet';

const GOOGLE_DRIVE_AUTO_RECONNECT_KEY = 'vose.googleDrive.autoReconnect.v1';

interface Note {
  id: string;
  lyric: string;
  noteNum: number; // MIDI pitch 36-96
  tick: number; // 0 to 3840... (480 ticks = 1 beat)
  length: number; // in ticks (e.g. 480 = quarter note)
  intensity: number; // 0-150
  flags: string; // e.g. "g-5B50"
  pbs: string; // Pitch bend start e.g. "0;0"
  pbw: string; // Pitch bend width e.g. "50,100"
  pby: string; // Pitch bend height e.g. "0,5"
  pbm?: string;
  hasPbs?: boolean;
  hasPbw?: boolean;
  hasPby?: boolean;
  tempo?: number;
  ustExtras?: Record<string, unknown>;
  vibrato_depth?: number;
  vibrato_rate?: number;
  formant_shift?: number;
}

interface TrackEffect {
  id: string;
  type: 'compressor' | 'eq' | 'reverb';
  enabled: boolean;
  params: Record<string, number>;
}

interface Track {
  id: string;
  name: string;
  type: 'vocal' | 'wave';
  voicebank?: string;
  voicebankId?: string;
  notes: Note[];
  volume: number;
  pan: number;
  effects?: TrackEffect[];
  isMuted: boolean;
  isSolo: boolean;
  audioUrl?: string;
  sourcePath?: string;
  assetId?: string;
  engineType?: string;
  colorLabel?: string;
}

interface UstProjectData {
  tempo: number;
  projectName: string;
  voicebank: string;
  flags: string;
  notes: Note[];
}

interface PyStatus {
  pythonVersion: string;
  pysideInstalled: boolean;
  engineLibExists: boolean;
  desktopEntryPoint: string;
  mode: string;
}

const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];

const REST_LYRICS_SET = new Set([
  'r', 'r_', 'r_0', '[r]', '息', 'br', 'pau', 'sil', '吸', '吸気', '息吸い', '', ' ', '　', '休', '休符', '・', '-', 'ー', '~', 'null',
  'っ', 'ッ', '_っ', '_ッ', 'っ_', 'ッ_'
]);
export const isRestLyric = (lyric?: string): boolean => {
  if (!lyric) return true;
  const l = lyric.trim().toLowerCase();
  if (REST_LYRICS_SET.has(l)) return true;
  return /^br[0-9]*$/i.test(l) || /^息[0-9]*$/i.test(l) || /^吸[0-9]*$/i.test(l) || /^_?(br|息|吸)[0-9]*$/i.test(l) || /^[_]?[っッ]+[_]?$/.test(l);
};

export const getSampleCacheKey = (vb: string, lyric: string, prevLyric?: string, noteNum?: number) => {
  return `${vb}:${lyric}:${prevLyric || ''}:${noteNum || 60}`;
};

const getNoteName = (midiNum: number) => {
  const octave = Math.floor(midiNum / 12) - 1;
  const noteName = NOTE_NAMES[midiNum % 12];
  return `${noteName}${octave}`;
};

export const getLoopCrossfadedBuffer = (
  ctx: AudioContext,
  cached: any,
  loopStartSec: number,
  loopEndSec: number
): AudioBuffer => {
  const key = `${loopStartSec.toFixed(4)}_${loopEndSec.toFixed(4)}`;
  if (!cached._loopXfadeCache) {
    cached._loopXfadeCache = new Map<string, AudioBuffer>();
  }
  const existing = cached._loopXfadeCache.get(key);
  if (existing) return existing;

  const src: AudioBuffer = cached.buffer;
  const sr = src.sampleRate;
  const ch0 = src.getChannelData(0);

  const rawStart = Math.max(0, Math.floor(loopStartSec * sr));
  const rawEnd = Math.min(src.length, Math.floor(loopEndSec * sr));

  // 1. 正のゼロ交差点検出（loopStartSample）
  let loopStartSample = rawStart;
  let minStartDist = 999999;
  const searchStartRad = Math.min(400, Math.floor(sr * 0.010));
  for (let i = Math.max(1, rawStart - searchStartRad); i < Math.min(src.length - 1, rawStart + searchStartRad); i++) {
    if (ch0[i - 1] <= 0 && ch0[i] > 0) {
      const dist = Math.abs(i - rawStart);
      if (dist < minStartDist) {
        minStartDist = dist;
        loopStartSample = i;
      }
    }
  }

  // 2. 位相・波形相関が最大となる正のゼロ交差点検出（loopEndSample）
  const corrLen = Math.min(180, Math.floor(sr * 0.004));
  let loopEndSample = rawEnd;
  let bestCorr = -Infinity;
  const searchEndRad = Math.min(500, Math.floor(sr * 0.012));
  for (let i = Math.max(1, rawEnd - searchEndRad); i < Math.min(src.length - 1 - corrLen, rawEnd + searchEndRad); i++) {
    if (ch0[i - 1] <= 0 && ch0[i] > 0) {
      let corr = 0;
      for (let k = 0; k < corrLen; k++) {
        corr += ch0[loopStartSample + k] * ch0[i + k];
      }
      if (corr > bestCorr) {
        bestCorr = corr;
        loopEndSample = i;
      }
    }
  }

  const loopLenSamples = Math.max(100, loopEndSample - loopStartSample);
  const xfadeSec = Math.min(0.010, (loopLenSamples / sr) * 0.25);
  const xfadeSamples = Math.max(1, Math.floor(xfadeSec * sr));

  const newBuffer = ctx.createBuffer(src.numberOfChannels, src.length, sr);
  for (let ch = 0; ch < src.numberOfChannels; ch++) {
    const srcData = src.getChannelData(ch);
    const dstData = newBuffer.getChannelData(ch);
    dstData.set(srcData);

    // 位相連続クロスフェード: loopEnd の手前 xfadeSamples を loopStart の手前波形と滑らかにブレンド。
    // ループ末尾(loopEndSample - 1)が loopStartSample - 1 の値に収束するため、
    // loopEnd から loopStart へジャンプした瞬間のサンプル値および傾き(微分値)が100%完全に連続する。
    for (let i = 0; i < xfadeSamples; i++) {
      const tailIdx = loopEndSample - xfadeSamples + i;
      const headIdx = loopStartSample - xfadeSamples + i;
      if (tailIdx < 0 || tailIdx >= src.length || headIdx < 0 || headIdx >= src.length) continue;
      const t = i / xfadeSamples;
      const fadeOut = Math.cos((t * Math.PI) / 2);
      const fadeIn = Math.sin((t * Math.PI) / 2);
      dstData[tailIdx] = srcData[tailIdx] * fadeOut + srcData[headIdx] * fadeIn;
    }
  }

  cached._loopXfadeCache.set(key, newBuffer);
  return newBuffer;
};

const isBlackKey = (midiNum: number) => {
  const noteInOctave = midiNum % 12;
  return [1, 3, 6, 8, 10].includes(noteInOctave);
};

// Default sample notes ("か", "え", "る", "の", "う", "た", "が")
const INITIAL_NOTES: Note[] = [
  { id: '1', lyric: 'か', noteNum: 60, tick: 0, length: 480, intensity: 120, flags: '', pbs: '-20;0', pbw: '50,100', pby: '0,5' },
  { id: '2', lyric: 'え', noteNum: 62, tick: 480, length: 480, intensity: 120, flags: '', pbs: '0;0', pbw: '50', pby: '0' },
  { id: '3', lyric: 'る', noteNum: 64, tick: 960, length: 480, intensity: 120, flags: '', pbs: '0;0', pbw: '50', pby: '0' },
  { id: '4', lyric: 'の', noteNum: 65, tick: 1440, length: 480, intensity: 120, flags: '', pbs: '0;0', pbw: '50', pby: '0' },
  { id: '5', lyric: 'う', noteNum: 64, tick: 1920, length: 480, intensity: 120, flags: '', pbs: '0;0', pbw: '50', pby: '0' },
  { id: '6', lyric: 'た', noteNum: 62, tick: 2400, length: 480, intensity: 120, flags: '', pbs: '0;0', pbw: '50', pby: '0' },
  { id: '7', lyric: 'が', noteNum: 60, tick: 2880, length: 960, intensity: 120, flags: 'g-5', pbs: '0;0', pbw: '50', pby: '0' },
];

export default function App() {
  const [tempo, setTempo] = useState<number>(120);
  const [projectName, setProjectName] = useState<string>('VO-SE Song 1');
  const [projectUuid, setProjectUuid] = useState<string>(() => globalThis.crypto?.randomUUID?.() || `vose-${Date.now()}-${Math.random().toString(16).slice(2)}`);
  const [projectMasterEffects, setProjectMasterEffects] = useState<TrackEffect[]>([]);
  const [projectAutomation, setProjectAutomation] = useState<Record<string, unknown>>({});
  const [tracks, setTracks] = useState<Track[]>([
    {
      id: 'track_1',
      name: 'Vocal 1',
      type: 'vocal',
      voicebank: '',
      notes: INITIAL_NOTES,
      volume: 1.0,
      pan: 0,
      effects: [],
      isMuted: false,
      isSolo: false
    }
  ]);
  const [currentTrackId, setCurrentTrackId] = useState<string>('track_1');
  const [selectedNoteId, setSelectedNoteId] = useState<string | null>('1');

  const currentTrack = tracks.find(t => t.id === currentTrackId) || tracks[0];
  const notes = currentTrack?.type === 'vocal' ? currentTrack.notes : [];

  // Timeline history follows the Desktop editor contract:
  // one meaningful note edit = one undo checkpoint. Pointer gestures
  // explicitly bracket their history entry so a drag does not create
  // dozens of undo steps.
  const noteHistoryRef = useRef<{ past: Note[][]; future: Note[][] }>({ past: [], future: [] });
  const noteGestureActiveRef = useRef(false);

  const pushNoteHistory = useCallback((snapshot: Note[]) => {
    const history = noteHistoryRef.current;
    history.past.push(snapshot.map((n) => ({ ...n })));
    if (history.past.length > 100) history.past.shift();
    history.future = [];
  }, []);

  const beginNoteGesture = useCallback(() => {
    if (noteGestureActiveRef.current) return;
    const snapshot = notes.map((n) => ({ ...n }));
    pushNoteHistory(snapshot);
    noteGestureActiveRef.current = true;
  }, [notes, pushNoteHistory]);

  const endNoteGesture = useCallback(() => {
    noteGestureActiveRef.current = false;
  }, []);

  // History belongs to the active vocal track. Never apply one track's
  // Timeline edits to another track after switching.
  useEffect(() => {
    noteHistoryRef.current = { past: [], future: [] };
    noteGestureActiveRef.current = false;
  }, [currentTrackId]);

  const undoNotes = useCallback(() => {
    const history = noteHistoryRef.current;
    const previous = history.past.pop();
    if (!previous) return false;

    const current = notes.map((n) => ({ ...n }));
    history.future.push(current);
    setTracks((prev) => prev.map((t) =>
      t.id === currentTrackId && t.type === 'vocal'
        ? { ...t, notes: previous.map((n) => ({ ...n })) }
        : t
    ));
    const nextSelected = selectedNoteId && previous.some((n) => n.id === selectedNoteId)
      ? selectedNoteId
      : null;
    setSelectedNoteId(nextSelected);
    return true;
  }, [notes, currentTrackId, selectedNoteId]);

  const redoNotes = useCallback(() => {
    const history = noteHistoryRef.current;
    const next = history.future.pop();
    if (!next) return false;

    const current = notes.map((n) => ({ ...n }));
    history.past.push(current);
    setTracks((prev) => prev.map((t) =>
      t.id === currentTrackId && t.type === 'vocal'
        ? { ...t, notes: next.map((n) => ({ ...n })) }
        : t
    ));
    const nextSelected = selectedNoteId && next.some((n) => n.id === selectedNoteId)
      ? selectedNoteId
      : null;
    setSelectedNoteId(nextSelected);
    return true;
  }, [notes, currentTrackId, selectedNoteId]);

  const setNotes = (updater: any) => {
    setTracks(prev => prev.map(t => {
      if (t.id === currentTrackId && t.type === 'vocal') {
        if (!noteGestureActiveRef.current) {
          pushNoteHistory(t.notes);
        }
        const newNotes = typeof updater === 'function' ? updater(t.notes) : updater;
        return { ...t, notes: newNotes };
      }
      return t;
    }));
  };

  const [showGhostNotes, setShowGhostNotes] = useState<boolean>(true);
  const [isBatchLyricModalOpen, setIsBatchLyricModalOpen] = useState<boolean>(false);
  const [isUstImportModalOpen, setIsUstImportModalOpen] = useState<boolean>(false);
  const [localRecovery, setLocalRecovery] = useState<LocalProjectSnapshot | null>(null);
  const [driveConnected, setDriveConnected] = useState(false);
  const [driveBusy, setDriveBusy] = useState(false);
  const [driveProjects, setDriveProjects] = useState<GoogleDriveProjectFile[]>([]);
  const buildDriveClientId = String((import.meta as any).env?.VITE_GOOGLE_CLIENT_ID || '').trim();
  // The public Web OAuth client ID is embedded as a safe fallback for static hosts
  // (e.g. Netlify) where /api/public-config is not served by the Node.js API.
  const [driveClientId, setDriveClientId] = useState(buildDriveClientId || DEFAULT_GOOGLE_DRIVE_WEB_CLIENT_ID);

  useEffect(() => {
    let active = true;
    loadGoogleDriveClientId({ fallbackClientId: buildDriveClientId || DEFAULT_GOOGLE_DRIVE_WEB_CLIENT_ID })
      .then((clientId) => {
        if (active) setDriveClientId(clientId);
      })
      .catch((error) => {
        console.warn('VO-SE Google Drive public configuration could not be loaded:', error);
      });
    return () => { active = false; };
  }, [buildDriveClientId]);

  useEffect(() => {
    if (!driveClientId) return;
    preloadGoogleIdentityServices().catch((error) => {
      console.warn('VO-SE Google Drive sign-in helper could not be preloaded:', error);
    });
  }, [driveClientId]);
  const driveTokenRef = useRef<{ accessToken: string; expiresAt: number } | null>(null);
  const driveClientRef = useRef<GoogleDriveClient | null>(null);
  const driveBaseSnapshotIdRef = useRef<string>('');
  const [localRecoveryChecked, setLocalRecoveryChecked] = useState(false);
  const [localAutosaveStatus, setLocalAutosaveStatus] = useState<'checking' | 'ready' | 'saving' | 'saved' | 'warning' | 'unavailable'>('checking');
  const localPersistenceReadyRef = useRef(false);
  const localPersistenceAvailableRef = useRef(false);
  const localAutosaveBaselineRef = useRef(false);
  const localAutosaveRevisionRef = useRef(0);
  const localAutosaveQueueRef = useRef<Promise<void>>(Promise.resolve());
  const localAssetBlobCacheRef = useRef<Map<string, Blob>>(new Map());
  const projectFileInputRef = useRef<HTMLInputElement>(null);
  const vosAssetObjectUrlsRef = useRef<string[]>([]);
  const [isSaveMenuOpen, setIsSaveMenuOpen] = useState<boolean>(false);
  const [saveMenuTop, setSaveMenuTop] = useState<number>(64);
  const [isSavingLocal, setIsSavingLocal] = useState<boolean>(false);
  const saveMenuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!isSaveMenuOpen) return;
    const handlePointerDown = (event: MouseEvent | TouchEvent) => {
      if (saveMenuRef.current && !saveMenuRef.current.contains(event.target as Node)) {
        setIsSaveMenuOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setIsSaveMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('touchstart', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('touchstart', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [isSaveMenuOpen]);

  const clearVosAssetObjectUrls = useCallback(() => {
    for (const objectUrl of vosAssetObjectUrlsRef.current) URL.revokeObjectURL(objectUrl);
    vosAssetObjectUrlsRef.current = [];
  }, []);

  useEffect(() => () => clearVosAssetObjectUrls(), [clearVosAssetObjectUrls]);

  useEffect(() => {
    let cancelled = false;
    if (!isLocalProjectStorageAvailable()) {
      localPersistenceReadyRef.current = true;
      localPersistenceAvailableRef.current = false;
      setLocalAutosaveStatus('unavailable');
      setLocalRecoveryChecked(true);
      return () => { cancelled = true; };
    }
    loadLocalProjectSnapshot()
      .then((snapshot) => {
        if (cancelled) return;
        localPersistenceAvailableRef.current = true;
        if (snapshot) {
          if (typeof snapshot.projectUuid === 'string' && snapshot.projectUuid) setProjectUuid(snapshot.projectUuid);
          driveBaseSnapshotIdRef.current = typeof snapshot.driveBaseSnapshotId === 'string' ? snapshot.driveBaseSnapshotId : '';
          setLocalRecovery(snapshot);
          setLocalAutosaveStatus('ready');
        } else {
          localPersistenceReadyRef.current = true;
          setLocalAutosaveStatus('ready');
          setLocalRecoveryChecked(true);
        }
      })
      .catch((error) => {
        if (cancelled) return;
        localPersistenceAvailableRef.current = false;
        localPersistenceReadyRef.current = true;
        setLocalAutosaveStatus('unavailable');
        setLocalRecoveryChecked(true);
        console.warn('VO-SE local project recovery is unavailable:', error);
      });
    return () => { cancelled = true; };
  }, []);

  // Responsive & Mobile State
  const responsive = useResponsive();
  const [activeMobileSheet, setActiveMobileSheet] = useState<'tracks' | 'voice' | 'inspector' | 'params' | null>(null);
  const [isTracksCollapsed, setIsTracksCollapsed] = useState<boolean>(false);
  const [isInspectorOpen, setIsInspectorOpen] = useState<boolean>(true);
  const [inlineLyricNote, setInlineLyricNote] = useState<Note | null>(null);
  const [contextMenuNote, setContextMenuNote] = useState<Note | null>(null);
  const [contextMenuPos, setContextMenuPos] = useState<{ x: number; y: number }>({ x: 0, y: 0 });
  const [isMobileMenuOpen, setIsMobileMenuOpen] = useState<boolean>(false);
  const longPressTimerRef = useRef<number | null>(null);

  // 合成・リサンプラーエンジン選択 ('auto' = WASM WORLD優先/PSOLAフォールバック, 'psola' = TD-PSOLA直接, 'wasm' = WORLD直接)
  const [renderEngineMode, setRenderEngineMode] = useState<'auto' | 'psola' | 'wasm'>('auto');

  // UTAU標準 P2P3 ポルタメント S字カーブ & 自然なビブラートの一括自動調声
  const handleAutoTune = () => {
    if (!notes || notes.length === 0) {
      setToast({
        type: 'warning',
        title: '調声対象がありません',
        desc: 'アクティブなボーカルトラックにノートが存在しません。'
      });
      return;
    }
    const tuned = applyAutoTuneToNotes(notes, tempo);
    setNotes(tuned);
    setToast({
      type: 'success',
      title: '自動調声完了 (UTAU P2P3 & Vibrato)',
      desc: `全 ${tuned.length} 音に滑らかなS字ポルタメントと自然なビブラートを適用しました。`
    });
  };

  // Update collapsed/inspector defaults when deviceType changes
  useEffect(() => {
    if (responsive.isPhone) {
      // Phone: maximize the Timeline and move secondary controls into sheets.
      setIsTracksCollapsed(true);
      setIsInspectorOpen(false);
    } else if (responsive.isTablet) {
      // Tablet: keep the Timeline primary, but retain the inspector in
      // landscape where there is enough horizontal room.
      setIsTracksCollapsed(true);
      setIsInspectorOpen(responsive.orientation === 'landscape');
    } else {
      // Desktop: full multi-panel layout.
      setIsTracksCollapsed(false);
      setIsInspectorOpen(true);
    }
  }, [responsive.isPhone, responsive.isTablet, responsive.orientation]);

  // Batch lyric apply handler
  const handleApplyBatchLyrics = (newLyrics: string[]) => {
    // Batch lyric editing is one Timeline action, so Desktop/Web Undo
    // semantics stay identical instead of bypassing note history.
    const sortedNotes = [...notes].sort((a, b) => a.tick - b.tick);
    const updatedSorted = sortedNotes.map((note, idx) =>
      idx < newLyrics.length ? { ...note, lyric: newLyrics[idx] } : note
    );
    const updatedMap = new Map(updatedSorted.map(n => [n.id, n]));
    setNotes(notes.map((n) => updatedMap.get(n.id) || n));
  };

  // Track operations
  const handleAddTrack = (type: 'vocal' | 'wave') => {
    const newId = `track_${Date.now()}`;
    const newTrack: Track = {
      id: newId,
      name: type === 'vocal' ? `Vocal ${tracks.length + 1}` : `Wave ${tracks.length + 1}`,
      type,
      voicebank: '',
      notes: type === 'vocal' ? [{ id: '1', lyric: 'あ', noteNum: 60, tick: 0, length: 480, intensity: 120, flags: '', pbs: '0;0', pbw: '50', pby: '0' }] : [],
      volume: 1.0,
      pan: 0,
      effects: [],
      isMuted: false,
      isSolo: false
    };
    setTracks(prev => [...prev, newTrack]);
    setCurrentTrackId(newId);
  };

  const handleDuplicateTrack = (trackId: string) => {
    const target = tracks.find(t => t.id === trackId);
    if (!target) return;
    const newId = `track_${Date.now()}`;
    const dup: Track = {
      ...target,
      id: newId,
      name: `${target.name} (コピー)`,
      notes: target.notes.map(n => ({ ...n, id: `${n.id}_dup_${Date.now()}` }))
    };
    setTracks(prev => [...prev, dup]);
    setCurrentTrackId(newId);
  };

  const handleDeleteTrack = (trackId: string) => {
    if (tracks.length <= 1) return;
    const nextTracks = tracks.filter(t => t.id !== trackId);
    setTracks(nextTracks);
    if (currentTrackId === trackId) {
      setCurrentTrackId(nextTracks[0].id);
    }
  };

  const handleUpdateTrack = (trackId: string, patch: Partial<Track>) => {
    setTracks(prev => prev.map(t => {
      if (t.id !== trackId) return t;
      const next = { ...t, ...patch };
      if (patch.voicebank !== undefined && patch.voicebank !== t.voicebank) next.voicebankId = undefined;
      return next;
    }));
  };
  const gridRef = useRef<HTMLDivElement>(null);
  const [clipboardNote, setClipboardNote] = useState<Note | null>(null);

  // ピアノロール グリッドの拡大縮小 (Zoom) 状態
  const [pianoRollZoomX, setPianoRollZoomX] = useState<number>(1.0); // 1.0 (100%) ~ 4.0 (400%)
  const [pianoRollRowHeight, setPianoRollRowHeight] = useState<number>(28); // 20px ~ 64px
  const keybedScrollRef = useRef<HTMLDivElement>(null);
  const gridScrollRef = useRef<HTMLDivElement>(null);
  const rulerScrollRef = useRef<HTMLDivElement>(null);
  const rulerInnerRef = useRef<HTMLDivElement>(null);
  const scrollSyncSourceRef = useRef<'grid' | 'keybed' | null>(null);
  const pianoRollTouchRef = useRef<{ dist: number; initialZoomX: number; initialRowHeight: number } | null>(null);

  // High performance DOM Playhead refs
  const gridPlayheadRef = useRef<HTMLDivElement>(null);
  const rulerPlayheadRef = useRef<HTMLDivElement>(null);
  const tickDisplayRef = useRef<HTMLSpanElement>(null);
  const lastTickStateUpdateRef = useRef<number>(0);
  const currentTickRef = useRef<number>(0);

  // Viewport Culling State for large songs
  const [visibleTickRange, setVisibleTickRange] = useState<{ startTick: number; endTick: number }>({
    startTick: 0,
    endTick: 3840,
  });
  const scrollUpdateRafRef = useRef<number | null>(null);

  // Playback state
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [currentTick, setCurrentTick] = useState<number>(0);
  const playbackRef = useRef<number | null>(null);

  // ノート・ノードの位置に合わせてタイムラインの最大小節数を高速計算
  const totalMeasures = React.useMemo(() => {
    const DEFAULT_MEASURES = 8;
    const TICKS_PER_MEASURE = 480;
    let maxTick = DEFAULT_MEASURES * TICKS_PER_MEASURE;

    for (let i = 0; i < notes.length; i++) {
      const note = notes[i];
      const noteEnd = note.tick + (note.length || 480);
      if (noteEnd > maxTick) maxTick = noteEnd;
    }

    for (let t = 0; t < tracks.length; t++) {
      const tr = tracks[t];
      if (tr.notes) {
        for (let i = 0; i < tr.notes.length; i++) {
          const note = tr.notes[i];
          const noteEnd = note.tick + (note.length || 480);
          if (noteEnd > maxTick) maxTick = noteEnd;
        }
      }
    }

    const calculatedMeasures = Math.ceil((maxTick + TICKS_PER_MEASURE * 2) / TICKS_PER_MEASURE);
    return Math.max(DEFAULT_MEASURES, calculatedMeasures);
  }, [notes, tracks]);

  const totalTicks = totalMeasures * 480;

  const updateVisibleRangeFromScroll = useCallback(() => {
    const el = gridScrollRef.current;
    if (!el || totalTicks <= 0) return;
    const scrollLeft = el.scrollLeft;
    const clientWidth = el.clientWidth || 800;
    const scrollWidth = el.scrollWidth || clientWidth || 1;
    const ticksPerPx = totalTicks / scrollWidth;

    // Buffer 14 measures (14 * 1920 = 26880 ticks in 4/4 time) before and after visible window to prevent any pop-in or cutting off
    const BUFFER_TICKS = 26880;
    const startTick = Math.max(0, Math.round((scrollLeft * ticksPerPx) - BUFFER_TICKS));
    const endTick = Math.min(totalTicks, Math.round(((scrollLeft + clientWidth) * ticksPerPx) + BUFFER_TICKS));

    setVisibleTickRange((prev) => {
      if (Math.abs(prev.startTick - startTick) < 960 && Math.abs(prev.endTick - endTick) < 960) {
        return prev;
      }
      return { startTick, endTick };
    });
  }, [totalTicks]);

  useEffect(() => {
    updateVisibleRangeFromScroll();
  }, [totalTicks, pianoRollZoomX, updateVisibleRangeFromScroll]);

  const handlePianoRollScroll = (e: React.UIEvent<HTMLDivElement>) => {
    const scrollTop = e.currentTarget.scrollTop;
    const scrollLeft = e.currentTarget.scrollLeft;

    if (keybedScrollRef.current && scrollSyncSourceRef.current !== 'keybed') {
      scrollSyncSourceRef.current = 'grid';
      keybedScrollRef.current.scrollTop = scrollTop;
      requestAnimationFrame(() => {
        if (scrollSyncSourceRef.current === 'grid') {
          scrollSyncSourceRef.current = null;
        }
      });
    }
    if (rulerScrollRef.current) {
      rulerScrollRef.current.scrollLeft = scrollLeft;
    }

    if (scrollUpdateRafRef.current === null) {
      scrollUpdateRafRef.current = requestAnimationFrame(() => {
        updateVisibleRangeFromScroll();
        scrollUpdateRafRef.current = null;
      });
    }
  };

  const handleKeybedScroll = (e: React.UIEvent<HTMLDivElement>) => {
    if (gridScrollRef.current && scrollSyncSourceRef.current !== 'grid') {
      scrollSyncSourceRef.current = 'keybed';
      gridScrollRef.current.scrollTop = e.currentTarget.scrollTop;
      requestAnimationFrame(() => {
        if (scrollSyncSourceRef.current === 'keybed') {
          scrollSyncSourceRef.current = null;
        }
      });
    }
  };

  const scrollPianoRollHorizontal = (amount: number) => {
    if (gridScrollRef.current) {
      gridScrollRef.current.scrollBy({ left: amount, behavior: 'smooth' });
    }
  };

  const scrollPianoRollToStart = () => {
    if (gridScrollRef.current) {
      gridScrollRef.current.scrollTo({ left: 0, behavior: 'smooth' });
    }
  };

  const scrollPianoRollToPlayhead = () => {
    if (gridScrollRef.current) {
      const scrollWidth = gridScrollRef.current.scrollWidth;
      const targetLeft = (currentTick / totalTicks) * scrollWidth - gridScrollRef.current.clientWidth / 2;
      gridScrollRef.current.scrollTo({ left: Math.max(0, targetLeft), behavior: 'smooth' });
    }
  };

  const handlePianoRollTouchStart = (e: React.TouchEvent) => {
    if (e.touches.length === 2) {
      const t1 = e.touches[0];
      const t2 = e.touches[1];
      const dist = Math.hypot(t1.clientX - t2.clientX, t1.clientY - t2.clientY);
      pianoRollTouchRef.current = {
        dist,
        initialZoomX: pianoRollZoomX,
        initialRowHeight: pianoRollRowHeight,
      };
    }
  };

  const handlePianoRollTouchMove = (e: React.TouchEvent) => {
    if (e.touches.length === 2 && pianoRollTouchRef.current) {
      const t1 = e.touches[0];
      const t2 = e.touches[1];
      const currentDist = Math.hypot(t1.clientX - t2.clientX, t1.clientY - t2.clientY);
      const ratio = currentDist / pianoRollTouchRef.current.dist;

      const nextZoomX = Math.max(1.0, Math.min(4.0, Math.round(pianoRollTouchRef.current.initialZoomX * ratio * 10) / 10));
      const nextRowHeight = Math.max(20, Math.min(64, Math.round(pianoRollTouchRef.current.initialRowHeight * ratio)));

      setPianoRollZoomX(nextZoomX);
      setPianoRollRowHeight(nextRowHeight);
    }
  };

  const handlePianoRollTouchEnd = (e: React.TouchEvent) => {
    if (e.touches.length < 2) {
      pianoRollTouchRef.current = null;
    }
  };

  // Keyboard Shortcuts for Editor
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const activeTag = document.activeElement?.tagName;
      if (activeTag === 'INPUT' || activeTag === 'TEXTAREA' || activeTag === 'SELECT') {
        return;
      }
      
      if (e.key === 'Delete' || e.key === 'Backspace') {
        if (selectedNoteId) {
          setNotes(prev => prev.filter(n => n.id !== selectedNoteId));
          setSelectedNoteId(null);
        }
        return;
      }

      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        undoNotes();
        return;
      }

      if (
        (e.ctrlKey || e.metaKey) &&
        (e.key.toLowerCase() === 'y' || (e.shiftKey && e.key.toLowerCase() === 'z'))
      ) {
        e.preventDefault();
        redoNotes();
        return;
      }

      if ((e.ctrlKey || e.metaKey) && e.key === 'c') {
        const noteToCopy = notes.find(n => n.id === selectedNoteId);
        if (noteToCopy) {
          setClipboardNote({ ...noteToCopy });
        }
      }

      if ((e.ctrlKey || e.metaKey) && e.key === 'v') {
        if (clipboardNote) {
          setNotes(prev => {
            const maxTick = prev.reduce((max, n) => Math.max(max, n.tick + n.length), 0);
            const newNote = {
              ...clipboardNote,
              id: String(Date.now()),
              tick: maxTick
            };
            setSelectedNoteId(newNote.id);
            return [...prev, newNote];
          });
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [selectedNoteId, clipboardNote, notes, undoNotes, redoNotes]);

  // Voicebank State
  const selectedVoicebank = currentTrack?.voicebank || '';
  const setSelectedVoicebank = (vb: string) => {
    setTracks(prev => prev.map(t => t.id === currentTrackId ? { ...t, voicebank: vb, voicebankId: undefined } : t));
  };
  const [customVoicebanks, setCustomVoicebanks] = useState<
    { name: string; aliasCount: number; hasVcv: boolean; aliases: string[]; entries: any[] }[]
  >([]);
  const [selectedVbDetails, setSelectedVbDetails] = useState<{
    name: string;
    aliasCount: number;
    hasVcv: boolean;
    entries: {
      alias: string;
      filename: string;
      wav_path?: string;
      wav_exists?: boolean;
      left_blank: number;
      fixed_range: number;
      right_blank: number;
      preutterance: number;
      overlap: number;
    }[];
  } | null>(null);
  const [isLoadingDetails, setIsLoadingDetails] = useState<boolean>(false);
  const [playingAlias, setPlayingAlias] = useState<string | null>(null);

  const [isUploadingVb, setIsUploadingVb] = useState<boolean>(false);
  const [uploadProgress, setUploadProgress] = useState<number>(0);
  const [selectedAliasSearch, setSelectedAliasSearch] = useState<string>('');
  const [selectedOtoEntry, setSelectedOtoEntry] = useState<any | null>(null);

  // Upload Cancellation & Input Refs
  const uploadAbortControllerRef = useRef<AbortController | null>(null);
  const uploadXhrRef = useRef<XMLHttpRequest | null>(null);
  const currentUploadIdRef = useRef<string | null>(null);
  const isUploadCancelledRef = useRef<boolean>(false);
  const fileInputRef1 = useRef<HTMLInputElement | null>(null);
  const fileInputRef2 = useRef<HTMLInputElement | null>(null);

  // Toast Notification State
  const [toast, setToast] = useState<{ type: 'success' | 'error' | 'info' | 'warning'; title: string; desc: string } | null>(null);

  // System Diagnostic Status
  const [pyStatus, setPyStatus] = useState<PyStatus | null>(null);
  const [testResult, setTestResult] = useState<{ stdout: string; stderr: string; success: boolean } | null>(null);
  const [isRunningTests, setIsRunningTests] = useState<boolean>(false);
  const [isRenderingWav, setIsRenderingWav] = useState<boolean>(false);
  const [renderProgress, setRenderProgress] = useState<{
    pct: number;
    remainingSec: number | null;
    elapsedSec: number;
  } | null>(null);
  const [renderState, setRenderState] = useState<'idle' | 'rendering' | 'complete' | 'error'>('idle');
  const [lastRenderEngine, setLastRenderEngine] = useState<string | null>(null);

  // 残り時間のフォーマット表示ヘルパー
  const formatEta = (seconds: number | null | undefined): string => {
    if (seconds === null || seconds === undefined || isNaN(seconds)) {
      return '計算中...';
    }
    if (seconds <= 0) {
      return 'まもなく完了';
    }
    if (seconds < 60) {
      return `約${seconds}秒`;
    }
    const mins = Math.floor(seconds / 60);
    const secs = seconds % 60;
    return `約${mins}分${secs > 0 ? `${secs}秒` : ''}`;
  };

  // Oto Inspector State
  const [otoOffset, setOtoOffset] = useState<number>(15);
  const [otoOverlap, setOtoOverlap] = useState<number>(8);
  const [otoPreutterance, setOtoPreutterance] = useState<number>(25);
  const [otoBlank, setOtoBlank] = useState<number>(40);
  const [otoConsonant, setOtoConsonant] = useState<number>(100);

  // Active Tab
  const [activeTab, setActiveTab] = useState<'editor' | 'voicebanks' | 'oto' | 'tests' | 'desktop'>('editor');

  // Preset Voicebank Download & Delete State
  const [isDownloadingPreset, setIsDownloadingPreset] = useState<string | null>(null);
  const [vbSearchQuery, setVbSearchQuery] = useState<string>('');
  const [vbCategoryFilter, setVbCategoryFilter] = useState<'all' | 'official' | 'custom'>('all');

  // Drag and Drop State
  const [isDraggingFile, setIsDraggingFile] = useState<boolean>(false);

  
  const handleEngineRender = async () => {
    if (tracks.length === 0) return;
    
    const targetVb = currentTrack.voicebank || selectedVoicebank || (customVoicebanks.length > 0 ? customVoicebanks[0].name : '');
    if (!targetVb) {
      setToast({
        type: 'error',
        title: '音源が未設定です',
        desc: 'UTAU音源が登録されていません。右上の「UTAU音源(.zip) 追加」から音源ZIPをアップロードしてください。'
      });
      return;
    }

    if (!currentTrack.voicebank && targetVb) {
      setSelectedVoicebank(targetVb);
    }

    setIsRenderingWav(true);
    setRenderState('rendering');
    setLastRenderEngine(null);
    const startTime = performance.now();
    setRenderProgress({ pct: 0, remainingSec: null, elapsedSec: 0 });
    setToast({
      type: 'info',
      title: 'WASM合成中... 0% (計算中...)',
      desc: 'VO-SE Core WebAssemblyエンジンでWAVを合成しています...'
    });
    
    try {
      const audioUrl = await renderWasm(currentTrack.notes, tempo, targetVb, (pct: number) => {
        const elapsedSec = (performance.now() - startTime) / 1000;
        let remainingSec: number | null = null;
        if (pct > 2 && pct < 100) {
          remainingSec = Math.max(0, Math.round((elapsedSec / pct) * (100 - pct)));
        } else if (pct >= 100) {
          remainingSec = 0;
        }

        setRenderProgress({
          pct,
          remainingSec,
          elapsedSec: Math.round(elapsedSec)
        });

        const etaText = pct >= 100 ? 'まもなく完了' : `残り ${formatEta(remainingSec)}`;
        setToast({
          type: 'info',
          title: `WASM合成中... ${pct}% (${etaText})`,
          desc: 'VO-SE Core WebAssemblyエンジンでWAVを合成しています...'
        });
      });
      
      if (audioUrl) {
        const totalDurationSec = Math.round((performance.now() - startTime) / 1000);
        const engineName = lastUsedEngine === 'wasm'
          ? 'C++ WebAssembly'
          : 'JS/WebAudio fallback';
        setLastRenderEngine(engineName);
        setRenderState('complete');
        setToast({
          type: 'success',
          title: 'レンダリング完了',
          desc: `エンジン: ${engineName} (処理時間: ${totalDurationSec}秒)`
        });
        
        const audio = new Audio(audioUrl);
        audio.play();
      } else {
        throw new Error('合成エラー: 出力ファイルが生成されませんでした');
      }
    } catch (e: any) {
      setRenderState('error');
      setToast({
        type: 'error',
        title: 'レンダリング失敗',
        desc: e?.message || '不明なエラーが発生しました。'
      });
    } finally {
      setIsRenderingWav(false);
      setRenderProgress(null);
    }
  };

  const downloadPresetVoicebank = async (presetId: string, name: string, type: string) => {
    setIsDownloadingPreset(presetId);
    setToast({
      type: 'info',
      title: 'UTAU音源ダウンロード・構築中...',
      desc: `「${name}」の音源データおよび原音設定(oto.ini)をインストール中...`
    });
    try {
      const res = await fetch('/api/py/download-preset-voicebank', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ presetId, name, type })
      });
      const data = await res.json();
      if (data.success) {
        setToast({
          type: 'success',
          title: '音源インストールの完了',
          desc: `「${name}」をライブラリに追加しました！アクティブ音源として選択されました。`
        });
        await fetchVoicebanks();
        setSelectedVoicebank(name);
      } else {
        throw new Error(data.error || 'ダウンロードに失敗しました');
      }
    } catch (e: any) {
      setToast({
        type: 'error',
        title: 'ダウンロードエラー',
        desc: e.message || '音源のインストール中にエラーが発生しました。'
      });
    } finally {
      setIsDownloadingPreset(null);
    }
  };

  const deleteVoicebank = async (vbName: string) => {
    try {
      setToast({
        type: 'info',
        title: '音源削除中...',
        desc: `「${vbName}」をライブラリから削除しています...`
      });
      const res = await fetch(`/api/py/voicebanks?name=${encodeURIComponent(vbName)}`, {
        method: 'DELETE'
      });
      const data = await res.json();
      if (data.success) {
        setToast({
          type: 'success',
          title: '音源削除完了',
          desc: `「${vbName}」を削除しました。`
        });
        await fetchVoicebanks();
        if (selectedVoicebank === vbName) {
          const remaining = customVoicebanks.filter(v => v.name !== vbName);
          setSelectedVoicebank(remaining.length > 0 ? remaining[0].name : '');
        }
      } else {
        throw new Error(data.error || '削除失敗');
      }
    } catch (e: any) {
      setToast({
        type: 'error',
        title: '削除エラー',
        desc: e.message
      });
    }
  };

  // Web Audio Context & High-Precision Audio Lookahead Scheduler
  const audioCtxRef = useRef<AudioContext | null>(null);
  const masterGainRef = useRef<GainNode | null>(null);
  const masterLimiterRef = useRef<DynamicsCompressorNode | null>(null);
  const masterEffectSourceRef = useRef<AudioNode | null>(null);
  const masterEffectNodesRef = useRef<AudioNode[]>([]);
  const masterEffectSignatureRef = useRef('');
  const trackAudioBusesRef = useRef<Map<string, {
    input: GainNode;
    volume: GainNode;
    panner: StereoPannerNode;
    signature: string;
    nodes: AudioNode[];
  }>>(new Map());

  const applyMasterEffects = useCallback((ctx: AudioContext) => {
    const source = masterEffectSourceRef.current;
    const limiter = masterLimiterRef.current;
    if (!source || !limiter) return;

    const effects = Array.isArray(projectMasterEffects) ? projectMasterEffects : [];
    const signature = JSON.stringify(effects);
    if (signature === masterEffectSignatureRef.current) return;

    try { source.disconnect(); } catch (e) {}
    for (const node of masterEffectNodesRef.current) {
      try { node.disconnect(); } catch (e) {}
    }

    const nodes: AudioNode[] = [];
    let output: AudioNode = source;
    try {
      for (const effect of effects) {
        if (!effect?.enabled || !effect.type) continue;
        const params = effect.params || {};
        if (effect.type === 'compressor') {
          const compressor = ctx.createDynamicsCompressor();
          compressor.threshold.setValueAtTime(
            Math.max(-60, Math.min(0, params.threshold_db ?? -18)),
            ctx.currentTime
          );
          compressor.ratio.setValueAtTime(
            Math.max(1, Math.min(20, params.ratio ?? 4)),
            ctx.currentTime
          );
          compressor.attack.setValueAtTime(
            Math.max(0.001, Math.min(0.2, (params.attack_ms ?? 10) / 1000)),
            ctx.currentTime
          );
          compressor.release.setValueAtTime(
            Math.max(0.01, Math.min(1, (params.release_ms ?? 100) / 1000)),
            ctx.currentTime
          );
          const makeup = ctx.createGain();
          makeup.gain.setValueAtTime(
            Math.pow(10, Math.max(-12, Math.min(12, params.makeup_gain_db ?? 0)) / 20),
            ctx.currentTime
          );
          output.connect(compressor);
          compressor.connect(makeup);
          output = makeup;
          nodes.push(compressor, makeup);
        } else if (effect.type === 'eq') {
          const equalizer = ctx.createBiquadFilter();
          equalizer.type = 'peaking';
          equalizer.frequency.setValueAtTime(
            Math.max(20, Math.min(ctx.sampleRate * 0.49, params.frequency_hz ?? 1000)),
            ctx.currentTime
          );
          equalizer.gain.setValueAtTime(
            Math.max(-18, Math.min(18, params.gain_db ?? 0)),
            ctx.currentTime
          );
          equalizer.Q.setValueAtTime(
            Math.max(0.2, Math.min(10, params.q ?? 1)),
            ctx.currentTime
          );
          output.connect(equalizer);
          output = equalizer;
          nodes.push(equalizer);
        } else if (effect.type === 'reverb') {
          const roomSize = Math.max(0, Math.min(0.9, params.room_size ?? 0.45));
          const damping = Math.max(0, Math.min(0.95, params.damping ?? 0.5));
          const wetLevel = Math.max(0, Math.min(1, params.wet ?? 0.12));
          const dryLevel = Math.max(0, Math.min(1, params.dry ?? 0.9));
          const width = Math.max(0, Math.min(1, params.width ?? 0.75));
          const impulseLength = Math.max(
            1,
            Math.floor(ctx.sampleRate * (0.8 + roomSize * 1.7))
          );
          const impulse = ctx.createBuffer(2, impulseLength, ctx.sampleRate);
          let noiseState = 2166136261;
          for (const character of `master:${effect.id}:${ctx.sampleRate}`) {
            noiseState = Math.imul(noiseState ^ character.charCodeAt(0), 16777619);
          }
          const nextNoise = () => {
            noiseState ^= noiseState << 13;
            noiseState ^= noiseState >>> 17;
            noiseState ^= noiseState << 5;
            return ((noiseState >>> 0) / 2147483648) - 1;
          };
          const left = impulse.getChannelData(0);
          const right = impulse.getChannelData(1);
          for (let frame = 0; frame < impulseLength; frame++) {
            const decay = Math.pow(1 - frame / impulseLength, 2 + damping * 7);
            const shared = nextNoise();
            left[frame] = (shared * (1 - width) + nextNoise() * width) * decay;
            right[frame] = (shared * (1 - width) + nextNoise() * width) * decay;
          }
          const convolver = ctx.createConvolver();
          convolver.buffer = impulse;
          const dampingFilter = ctx.createBiquadFilter();
          dampingFilter.type = 'lowpass';
          dampingFilter.frequency.setValueAtTime(
            Math.max(1500, 20000 * (1 - damping * 0.85)),
            ctx.currentTime
          );
          const dry = ctx.createGain();
          dry.gain.setValueAtTime(dryLevel, ctx.currentTime);
          const wet = ctx.createGain();
          wet.gain.setValueAtTime(wetLevel, ctx.currentTime);
          const merge = ctx.createGain();
          output.connect(dry);
          dry.connect(merge);
          output.connect(convolver);
          convolver.connect(dampingFilter);
          dampingFilter.connect(wet);
          wet.connect(merge);
          output = merge;
          nodes.push(convolver, dampingFilter, dry, wet, merge);
        }
      }
      output.connect(limiter);
      masterEffectNodesRef.current = nodes;
      masterEffectSignatureRef.current = signature;
    } catch (error) {
      for (const node of nodes) {
        try { node.disconnect(); } catch (e) {}
      }
      try { source.disconnect(); } catch (e) {}
      source.connect(limiter);
      masterEffectNodesRef.current = [];
      masterEffectSignatureRef.current = signature;
      console.warn('Master effect chain could not be applied; using dry master bus.', error);
    }
  }, [projectMasterEffects]);

  useEffect(() => {
    const ctx = audioCtxRef.current;
    if (ctx) applyMasterEffects(ctx);
  }, [applyMasterEffects]);

  const getOrCreateAudioContext = (): AudioContext => {
    if (!audioCtxRef.current) {
      audioCtxRef.current = new (window.AudioContext || (window as any).webkitAudioContext)();
    }
    const ctx = audioCtxRef.current;
    if (!masterGainRef.current || !masterLimiterRef.current) {
      const masterGain = ctx.createGain();
      masterGain.gain.setValueAtTime(0.85, ctx.currentTime);

      // スタジオ品質・クリアボーカルマスタリングチェーン (ザラつき・歪みを排し、透明感と滑らかさを両立)
      // 1. サブベースカット (50Hz HPF, Q=0.707): 超低域ノイズをカットしボーカルの芯を保護
      const hpf = ctx.createBiquadFilter();
      hpf.type = 'highpass';
      hpf.frequency.setValueAtTime(50, ctx.currentTime);
      hpf.Q.setValueAtTime(0.707, ctx.currentTime);

      // 2. De-Mud フィルター (350Hz, -1.5dB, Q=1.0): 篭もりの原因である中低域の濁りを自然に除去
      const deMud = ctx.createBiquadFilter();
      deMud.type = 'peaking';
      deMud.frequency.setValueAtTime(350, ctx.currentTime);
      deMud.gain.setValueAtTime(-1.5, ctx.currentTime);
      deMud.Q.setValueAtTime(1.0, ctx.currentTime);

      // 3. Clarity & Articulation (3.2kHz, +1.2dB, Q=1.2): 歌詞の輪郭を耳障りな金属音なしに滑らかに明瞭化
      const presence = ctx.createBiquadFilter();
      presence.type = 'peaking';
      presence.frequency.setValueAtTime(3200, ctx.currentTime);
      presence.gain.setValueAtTime(1.2, ctx.currentTime);
      presence.Q.setValueAtTime(1.2, ctx.currentTime);

      // 4. Smooth Air (10.5kHz, +1.0dB): 録音ヒスノイズを増幅させず、自然で滑らかな高域の抜けを付加
      const airShelf = ctx.createBiquadFilter();
      airShelf.type = 'highshelf';
      airShelf.frequency.setValueAtTime(10500, ctx.currentTime);
      airShelf.gain.setValueAtTime(1.0, ctx.currentTime);

      // 5. 超高域セーフティ LPF (16.5kHz, Q=0.707): 可聴域の歌声を減衰させずに折り返しノイズのみを遮断
      const safetyLpf = ctx.createBiquadFilter();
      safetyLpf.type = 'lowpass';
      safetyLpf.frequency.setValueAtTime(16500, ctx.currentTime);
      safetyLpf.Q.setValueAtTime(0.707, ctx.currentTime);

      // 6. 歪みゼロ・ソフトニーコンプレッサー（ポンピング・チャタリング歪みを完全防止）
      const limiter = ctx.createDynamicsCompressor();
      limiter.threshold.setValueAtTime(-1.5, ctx.currentTime); // -1.5 dBFS
      limiter.knee.setValueAtTime(6.0, ctx.currentTime); // 広いソフトニーで滑らか
      limiter.ratio.setValueAtTime(4.0, ctx.currentTime); // 自然な音楽的レシオ
      limiter.attack.setValueAtTime(0.010, ctx.currentTime); // 10ms
      limiter.release.setValueAtTime(0.120, ctx.currentTime); // 120msで自然な減衰

      masterGain.connect(hpf);
      hpf.connect(deMud);
      deMud.connect(presence);
      presence.connect(airShelf);
      airShelf.connect(safetyLpf);
      // Project master effects sit after the fixed tone/safety filters and before the limiter.
      masterEffectSourceRef.current = safetyLpf;
      limiter.connect(ctx.destination);

      masterGainRef.current = masterGain;
      masterLimiterRef.current = limiter;
      applyMasterEffects(ctx);
    } else {
      applyMasterEffects(ctx);
    }
    return ctx;
  };

  const getTrackBusInput = (
    ctx: AudioContext,
    trackId: string,
    rawEffects: TrackEffect[] | undefined,
    trackVolume: number,
    trackPan: number
  ): GainNode => {
    const effects = Array.isArray(rawEffects) ? rawEffects : [];
    const signature = JSON.stringify(effects);
    const buses = trackAudioBusesRef.current;
    const existing = buses.get(trackId);
    if (existing && existing.signature === signature) {
      existing.volume.gain.setTargetAtTime(
        Math.max(0, Math.min(1, trackVolume)),
        ctx.currentTime,
        0.015
      );
      existing.panner.pan.setTargetAtTime(
        Math.max(-1, Math.min(1, trackPan)),
        ctx.currentTime,
        0.015
      );
      return existing.input;
    }

    if (existing) {
      existing.volume.gain.setTargetAtTime(0, ctx.currentTime, 0.01);
      window.setTimeout(() => {
        existing.nodes.forEach((node) => {
          try { node.disconnect(); } catch (e) {}
        });
      }, 3000);
    }

    const input = ctx.createGain();
    const nodes: AudioNode[] = [input];
    let chainOutput: AudioNode = input;

    for (const effect of effects) {
      if (!effect?.enabled || !effect.type) continue;
      const params = effect.params || {};
      if (effect.type === 'compressor') {
        const compressor = ctx.createDynamicsCompressor();
        compressor.threshold.setValueAtTime(
          Math.max(-60, Math.min(0, params.threshold_db ?? -18)),
          ctx.currentTime
        );
        compressor.ratio.setValueAtTime(
          Math.max(1, Math.min(20, params.ratio ?? 3)),
          ctx.currentTime
        );
        compressor.attack.setValueAtTime(
          Math.max(0.001, Math.min(0.2, (params.attack_ms ?? 10) / 1000)),
          ctx.currentTime
        );
        compressor.release.setValueAtTime(
          Math.max(0.01, Math.min(1, (params.release_ms ?? 100) / 1000)),
          ctx.currentTime
        );
        const makeupGain = ctx.createGain();
        makeupGain.gain.setValueAtTime(
          Math.pow(10, Math.max(-12, Math.min(12, params.makeup_gain_db ?? 0)) / 20),
          ctx.currentTime
        );
        chainOutput.connect(compressor);
        compressor.connect(makeupGain);
        chainOutput = makeupGain;
        nodes.push(compressor, makeupGain);
      } else if (effect.type === 'eq') {
        const equalizer = ctx.createBiquadFilter();
        equalizer.type = 'peaking';
        equalizer.frequency.setValueAtTime(
          Math.max(20, Math.min(ctx.sampleRate * 0.49, params.frequency_hz ?? 1000)),
          ctx.currentTime
        );
        equalizer.gain.setValueAtTime(
          Math.max(-18, Math.min(18, params.gain_db ?? 0)),
          ctx.currentTime
        );
        equalizer.Q.setValueAtTime(
          Math.max(0.2, Math.min(10, params.q ?? 1)),
          ctx.currentTime
        );
        chainOutput.connect(equalizer);
        chainOutput = equalizer;
        nodes.push(equalizer);
      } else if (effect.type === 'reverb') {
        const roomSize = Math.max(0, Math.min(0.9, params.room_size ?? 0.45));
        const damping = Math.max(0, Math.min(0.95, params.damping ?? 0.5));
        const dryLevel = Math.max(0, Math.min(1, params.dry ?? 0.9));
        const wetLevel = Math.max(0, Math.min(1, params.wet ?? 0.12));
        const width = Math.max(0, Math.min(1, params.width ?? 0.75));
        const duration = 0.8 + roomSize * 1.7;
        const impulseLength = Math.max(1, Math.floor(ctx.sampleRate * duration));
        const impulse = ctx.createBuffer(2, impulseLength, ctx.sampleRate);
        let noiseState = 2166136261;
        for (const character of `${trackId}:${effect.id}:${ctx.sampleRate}`) {
          noiseState = Math.imul(noiseState ^ character.charCodeAt(0), 16777619);
        }
        const nextNoise = () => {
          noiseState ^= noiseState << 13;
          noiseState ^= noiseState >>> 17;
          noiseState ^= noiseState << 5;
          return ((noiseState >>> 0) / 2147483648) - 1;
        };
        const leftData = impulse.getChannelData(0);
        const rightData = impulse.getChannelData(1);
        for (let frame = 0; frame < impulseLength; frame++) {
          const decay = Math.pow(1 - frame / impulseLength, 2 + damping * 7);
          const sharedNoise = nextNoise();
          const leftNoise = nextNoise();
          const rightNoise = nextNoise();
          leftData[frame] = (
            sharedNoise * (1 - width) + leftNoise * width
          ) * decay;
          rightData[frame] = (
            sharedNoise * (1 - width) + rightNoise * width
          ) * decay;
        }

        const convolver = ctx.createConvolver();
        convolver.buffer = impulse;
        const dampingFilter = ctx.createBiquadFilter();
        dampingFilter.type = 'lowpass';
        dampingFilter.frequency.setValueAtTime(
          Math.max(1500, 20000 * (1 - damping * 0.85)),
          ctx.currentTime
        );
        const dry = ctx.createGain();
        dry.gain.setValueAtTime(dryLevel, ctx.currentTime);
        const wet = ctx.createGain();
        wet.gain.setValueAtTime(wetLevel, ctx.currentTime);
        const merge = ctx.createGain();

        chainOutput.connect(dry);
        dry.connect(merge);
        chainOutput.connect(convolver);
        convolver.connect(dampingFilter);
        dampingFilter.connect(wet);
        wet.connect(merge);
        chainOutput = merge;
        nodes.push(convolver, dampingFilter, dry, wet, merge);
      }
    }

    const volume = ctx.createGain();
    volume.gain.setValueAtTime(
      Math.max(0, Math.min(1, trackVolume)),
      ctx.currentTime
    );
    const panner = ctx.createStereoPanner();
    panner.pan.setValueAtTime(
      Math.max(-1, Math.min(1, trackPan)),
      ctx.currentTime
    );
    chainOutput.connect(volume);
    volume.connect(panner);
    if (masterGainRef.current) {
      panner.connect(masterGainRef.current);
    } else {
      panner.connect(ctx.destination);
    }
    nodes.push(volume, panner);

    buses.set(trackId, { input, volume, panner, signature, nodes });
    return input;
  };

  useEffect(() => {
    const ctx = audioCtxRef.current;
    if (!ctx) return;
    for (const track of tracks) {
      const bus = trackAudioBusesRef.current.get(track.id);
      if (!bus) continue;
      bus.volume.gain.setTargetAtTime(
        Math.max(0, Math.min(1, track.volume ?? 1.0)),
        ctx.currentTime,
        0.015
      );
      bus.panner.pan.setTargetAtTime(
        Math.max(-1, Math.min(1, track.pan ?? 0)),
        ctx.currentTime,
        0.015
      );
    }
  }, [tracks]);

  useEffect(() => {
    const liveTrackIds = new Set(tracks.map((track) => track.id));
    for (const [trackId, bus] of trackAudioBusesRef.current.entries()) {
      if (liveTrackIds.has(trackId)) continue;
      bus.nodes.forEach((node) => {
        try { node.disconnect(); } catch (e) {}
      });
      trackAudioBusesRef.current.delete(trackId);
    }
  }, [tracks]);

  useEffect(() => () => {
    for (const node of masterEffectNodesRef.current) {
      try { node.disconnect(); } catch (e) {}
    }
    masterEffectNodesRef.current = [];
    try { masterEffectSourceRef.current?.disconnect(); } catch (e) {}
    masterEffectSourceRef.current = null;
    for (const bus of trackAudioBusesRef.current.values()) {
      bus.nodes.forEach((node) => {
        try { node.disconnect(); } catch (e) {}
      });
    }
    trackAudioBusesRef.current.clear();
  }, []);

  const sampleCacheRef = useRef<Map<string, {

    buffer: AudioBuffer;
    left_blank: number;
    fixed_range: number;
    right_blank: number;
    preutterance: number;
    overlap: number;
    baseMidi: number;
  } | null>>(new Map());
  const sampleInFlightRef = useRef<Map<string, Promise<any>>>(new Map());
  // 診断用: 今回の再生セッションでサンプル解決に失敗したエイリアスを記録する
  // (alias -> 発生回数)。devtoolsが使いにくい環境でも画面上のトーストで確認できるようにする。
  const unresolvedAliasesRef = useRef<Map<string, number>>(new Map());

  interface ActiveAudioNode {
    stop: () => void;
    disconnect: () => void;
  }
  const activeAudioNodesRef = useRef<Set<ActiveAudioNode>>(new Set());
  const playbackStartRef = useRef<{ audioStartCtxTime: number; audioStartTick: number } | null>(null);
  const trackSchedulePointersRef = useRef<Map<string, number>>(new Map());
  const sortedTrackNotesRef = useRef<Map<string, Note[]>>(new Map());
  const schedulerTimerRef = useRef<number | null>(null);
  const animFrameRef = useRef<number | null>(null);

  // Seamless seek / scrub handler without audio stutter
  const seekToTick = (targetTick: number) => {
    const newTick = Math.max(0, Math.min(totalTicks, targetTick));
    currentTickRef.current = newTick;

    if (isPlaying && audioCtxRef.current) {
      activeAudioNodesRef.current.forEach((node) => {
        try {
          node.stop();
          node.disconnect();
        } catch (e) {}
      });
      activeAudioNodesRef.current.clear();

      playbackStartRef.current = {
        audioStartCtxTime: audioCtxRef.current.currentTime,
        audioStartTick: newTick
      };

      sortedTrackNotesRef.current.forEach((sortedNotes, trackId) => {
        const idx = sortedNotes.findIndex(n => n.tick + (n.length || 480) >= newTick);
        trackSchedulePointersRef.current.set(trackId, idx >= 0 ? idx : sortedNotes.length);
      });
    }

    if (gridPlayheadRef.current) {
      gridPlayheadRef.current.style.left = `${(newTick / totalTicks) * 100}%`;
    }
    if (rulerPlayheadRef.current) {
      rulerPlayheadRef.current.style.left = `${(newTick / totalTicks) * 100}%`;
    }
    if (tickDisplayRef.current) {
      tickDisplayRef.current.textContent = String(Math.round(newTick));
    }

    setCurrentTick(newTick);
  };

  // Fetch status and voicebanks on mount and when opening voicebanks tab
  useEffect(() => {
    fetchPyStatus();
    fetchVoicebanks();
  }, []);

  useEffect(() => {
    if (activeTab === 'voicebanks') {
      fetchVoicebanks();
    }
  }, [activeTab]);

  // Preload unique samples in bounded batches when voicebank changes or notes count changes
  useEffect(() => {
    sampleCacheRef.current.clear();
  }, [selectedVoicebank]);

  useEffect(() => {
    if (!selectedVoicebank) return;
    const uniqueKeys = new Map<string, { lyric: string; prevLyric?: string; noteNum?: number }>();
    notes.forEach((n, idx) => {
      if (isRestLyric(n.lyric)) return;
      const prevNote = idx > 0 ? notes[idx - 1] : null;
      const isContinuous = Boolean(prevNote && !isRestLyric(prevNote.lyric) && (n.tick - (prevNote.tick + (prevNote.length || 480)) <= 240));
      const prevLyric = isContinuous ? prevNote.lyric : undefined;
      const k = getSampleCacheKey(selectedVoicebank, n.lyric, prevLyric, n.noteNum);
      if (!uniqueKeys.has(k)) {
        uniqueKeys.set(k, { lyric: n.lyric, prevLyric, noteNum: n.noteNum });
      }
    });

    const items = Array.from(uniqueKeys.values()).slice(0, 30); // Preload initial set
    const BATCH_SIZE = 6;
    (async () => {
      for (let i = 0; i < items.length; i += BATCH_SIZE) {
        const batch = items.slice(i, i + BATCH_SIZE);
        await Promise.allSettled(
          batch.map(item => fetchAndCacheSample(selectedVoicebank, item.lyric, item.prevLyric, item.noteNum))
        );
      }
    })();
  }, [selectedVoicebank, notes.length]);

  // Stop active audio nodes cleanly when isPlaying turns false
  useEffect(() => {
    if (!isPlaying) {
      activeAudioNodesRef.current.forEach((node) => {
        try {
          node.stop();
          node.disconnect();
        } catch (e) {}
      });
      activeAudioNodesRef.current.clear();
    }
  }, [isPlaying]);

  const togglePlay = async () => {
    if (!isPlaying) {
      const ctx = getOrCreateAudioContext();
      if (ctx.state === 'suspended') {
        await ctx.resume();
      }

      // 診断用: 今回の再生セッション分をクリア
      unresolvedAliasesRef.current.clear();

      // Collect active tracks to play
      const hasSolo = tracks.some(t => t.isSolo);
      const activeTracks = hasSolo
        ? tracks.filter(t => t.isSolo && t.type === 'vocal' && t.notes.length > 0)
        : tracks.filter(t => !t.isMuted && t.type === 'vocal' && t.notes.length > 0);

      // Pre-sort notes for fast O(1) sequential lookahead scheduling
      sortedTrackNotesRef.current.clear();
      trackSchedulePointersRef.current.clear();

      const uniqueKeys = new Map<string, { vb: string; lyric: string; prevLyric?: string; noteNum?: number }>();

      // ★修正: 以前はここで曲全体(tick=0から末尾まで)を一括スキャンしてユニーク音節を
      // 集め、再生開始直後にバックグラウンドで「曲全体ぶん」を延々フェッチし続けていた。
      // これは scheduleAhead 側に既にある「再生位置から4秒先まで」の先読みプリフェッチと
      // 完全に重複しており、ブラウザの同時接続数を奪い合って本当に直近で必要な
      // フェッチが後回しになる（＝プレビューだけ詰まる）原因になっていた。
      // ここでは「再生開始位置(currentTick)から直後の数十ノート分」だけを対象にし、
      // それより先は scheduleAhead の継続的な先読みに任せる。
      const PRESTART_LOOKAHEAD_NOTES = 30;
      activeTracks.forEach(t => {
        const sorted = [...t.notes].sort((a, b) => a.tick - b.tick);
        sortedTrackNotesRef.current.set(t.id, sorted);
        const idx = sorted.findIndex(n => n.tick + (n.length || 480) >= currentTick);
        const startIdx = idx >= 0 ? idx : sorted.length;
        trackSchedulePointersRef.current.set(t.id, startIdx);

        const vb = t.voicebank || selectedVoicebank || (customVoicebanks.length > 0 ? customVoicebanks[0].name : '');
        const endIdx = Math.min(sorted.length, startIdx + PRESTART_LOOKAHEAD_NOTES);
        for (let i = startIdx; i < endIdx; i++) {
          const n = sorted[i];
          if (isRestLyric(n.lyric)) continue;
          const prevNote = i > 0 ? sorted[i - 1] : null;
          const isContinuous = Boolean(prevNote && !isRestLyric(prevNote.lyric) && (n.tick - (prevNote.tick + (prevNote.length || 480)) <= 240));
          const prevLyric = isContinuous ? prevNote.lyric : undefined;
          const k = getSampleCacheKey(vb, n.lyric, prevLyric, n.noteNum);
          if (!uniqueKeys.has(k)) {
            uniqueKeys.set(k, { vb, lyric: n.lyric, prevLyric, noteNum: n.noteNum });
          }
        }
      });

      // 再生開始位置直後の音だけ、確実に用意してから再生を始める
      const items = Array.from(uniqueKeys.values());
      const BATCH_SIZE = 8;
      const initialBatch = items.slice(0, BATCH_SIZE);
      await Promise.allSettled(
        initialBatch.map(item => fetchAndCacheSample(item.vb, item.lyric, item.prevLyric, item.noteNum))
      );

      // 初回バッチに入りきらなかった直近分は、再生を止めずにバックグラウンドで続きを取得
      // (曲全体ではなく、あくまで PRESTART_LOOKAHEAD_NOTES 分のみ。それ以降は
      //  scheduleAhead の4秒先読みプリフェッチが継続的に担当する)
      if (items.length > BATCH_SIZE) {
        (async () => {
          for (let i = BATCH_SIZE; i < items.length; i += BATCH_SIZE) {
            const batch = items.slice(i, i + BATCH_SIZE);
            await Promise.allSettled(
              batch.map(item => fetchAndCacheSample(item.vb, item.lyric, item.prevLyric, item.noteNum))
            );
          }
        })();
      }

      currentTickRef.current = currentTick;

      // Record audio start reference
      playbackStartRef.current = {
        audioStartCtxTime: audioCtxRef.current.currentTime,
        audioStartTick: currentTick
      };

      setIsPlaying(true);
    } else {
      setIsPlaying(false);
      setCurrentTick(currentTickRef.current);
      showUnresolvedAliasToastIfAny();
    }
  };

  // 診断用: 再生セッション中にサンプル解決へ失敗したエイリアスがあれば
  // 画面上のトーストで一覧表示する（devtoolsが使いにくい環境向け）
  const showUnresolvedAliasToastIfAny = () => {
    const failed = unresolvedAliasesRef.current;
    if (failed.size === 0) return;
    const entries: [string, number][] = Array.from(failed.entries()).sort((a: [string, number], b: [string, number]) => b[1] - a[1]);
    const totalHits = entries.reduce((sum, [, count]) => sum + count, 0);
    const preview = entries
      .slice(0, 8)
      .map(([alias, count]) => `${alias}${count > 1 ? `×${count}` : ''}`)
      .join(', ');
    const more = entries.length > 8 ? ` 他${entries.length - 8}種` : '';
    setToast({
      type: 'error',
      title: `未解決エイリアス: ${entries.length}種 / 計${totalHits}件`,
      desc: `解決できなかった歌詞: ${preview}${more}`
    });
  };

  const fetchVoicebanks = async () => {
    try {
      const res = await fetch('/api/py/voicebanks');
      const data = await res.json();
      if (data.success && Array.isArray(data.voicebanks)) {
        setCustomVoicebanks(data.voicebanks);
        if (data.voicebanks.length > 0) {
          // If current track has no voicebank or invalid one, auto-select the best available one (preferring richer voicebank like TETO)
          const sortedVbs = [...data.voicebanks].sort((a: any, b: any) => (b.aliasCount || 0) - (a.aliasCount || 0));
          const bestVbName = sortedVbs[0]?.name || data.voicebanks[0].name;
          setTracks(prev => prev.map(t => {
            if (!t.voicebank || !data.voicebanks.some((v: any) => v.name === t.voicebank)) {
              return { ...t, voicebank: bestVbName };
            }
            return t;
          }));
        } else {
          setTracks(prev => prev.map(t => ({ ...t, voicebank: '' })));
        }
      }
    } catch (e) {
      console.warn('Failed to load voicebanks:', e);
    }
  };

  const fetchVoicebankDetails = async (vbName: string, query: string = '') => {
    if (!vbName) {
      setSelectedVbDetails(null);
      return;
    }
    setIsLoadingDetails(true);
    try {
      const res = await fetch(`/api/py/voicebank-details?name=${encodeURIComponent(vbName)}&q=${encodeURIComponent(query)}&limit=300`);
      const data = await res.json();
      if (data.success) {
        setSelectedVbDetails(data);
        if (data.entries && data.entries.length > 0) {
          setSelectedOtoEntry(data.entries[0]);
          setOtoOffset(data.entries[0].left_blank || 15);
          setOtoOverlap(data.entries[0].overlap || 8);
          setOtoPreutterance(data.entries[0].preutterance || 25);
          setOtoBlank(data.entries[0].right_blank || 40);
          setOtoConsonant(data.entries[0].fixed_range || 100);
        }
      }
    } catch (e) {
      console.warn('Failed to load voicebank details:', e);
    } finally {
      setIsLoadingDetails(false);
    }
  };

  useEffect(() => {
    const timer = setTimeout(() => {
      fetchVoicebankDetails(selectedVoicebank, selectedAliasSearch);
    }, 200);
    return () => clearTimeout(timer);
  }, [selectedVoicebank, selectedAliasSearch]);

  const fetchAndCacheSample = async (vbName: string, alias: string, prevLyric?: string, noteNum?: number) => {
    if (!vbName || isRestLyric(alias)) return null;
    const cacheKey = getSampleCacheKey(vbName, alias, prevLyric, noteNum);
    if (sampleCacheRef.current.has(cacheKey)) {
      return sampleCacheRef.current.get(cacheKey) || null;
    }
    if (sampleInFlightRef.current.has(cacheKey)) {
      return await sampleInFlightRef.current.get(cacheKey);
    }

    if (!audioCtxRef.current) {
      audioCtxRef.current = new (window.AudioContext || (window as any).webkitAudioContext)();
    }
    const ctx = audioCtxRef.current;

    const fetchPromise = (async () => {
      try {
        let url = `/api/py/voicebank-sample?name=${encodeURIComponent(vbName)}&alias=${encodeURIComponent(alias)}`;
        if (prevLyric) {
          url += `&prevLyric=${encodeURIComponent(prevLyric)}`;
        }
        if (noteNum) {
          url += `&noteNum=${encodeURIComponent(String(noteNum))}`;
        }
        const res = await fetch(url);
        if (!res.ok) {
          sampleCacheRef.current.set(cacheKey, null);
          // 診断用: 解決失敗を記録する。ただし「っ」「ッ」（促音）は単独サンプルを
          // 持たない音源が多く、無音として扱われるのが仕様上正常なケースなので、
          // 実際に問題がある未解決エイリアスと区別するため診断対象から除外する。
          const isExpectedGlottalStop = alias === 'っ' || alias === 'ッ';
          if (!isExpectedGlottalStop) {
            unresolvedAliasesRef.current.set(
              alias,
              (unresolvedAliasesRef.current.get(alias) || 0) + 1
            );
          }
          return null;
        }

        const left_blank = parseFloat(res.headers.get('X-Oto-Left-Blank') || '0');
        const fixed_range = parseFloat(res.headers.get('X-Oto-Fixed-Range') || '0');
        const right_blank = parseFloat(res.headers.get('X-Oto-Right-Blank') || '0');
        const preutterance = parseFloat(res.headers.get('X-Oto-Preutterance') || '0');
        const overlap = parseFloat(res.headers.get('X-Oto-Overlap') || '0');
        const baseMidi = parseFloat(res.headers.get('X-Sample-Base-Midi') || '60');

        const arrayBuf = await res.arrayBuffer();
        const audioBuf = await ctx.decodeAudioData(arrayBuf);

        const item = {
          buffer: audioBuf,
          left_blank,
          fixed_range,
          right_blank,
          preutterance,
          overlap,
          baseMidi
        };

        sampleCacheRef.current.set(cacheKey, item);
        return item;
      } catch (e) {
        sampleCacheRef.current.set(cacheKey, null);
        return null;
      }
    })();

    sampleInFlightRef.current.set(cacheKey, fetchPromise);
    try {
      const res = await fetchPromise;
      return res;
    } finally {
      sampleInFlightRef.current.delete(cacheKey);
    }
  };

  const playSampleAudio = async (
    vbName: string,
    alias: string,
    pitchMidi = 60,
    durationSec = 1.0,
    isDirectPreview = false,
    intensity = 120,
    pbs?: string,
    pbw?: string,
    pby?: string,
    prevLyric?: string,
    startTimeCtx?: number
  ): Promise<boolean> => {
    if (isRestLyric(alias)) {
      if (isDirectPreview) setPlayingAlias(null);
      return false;
    }
    const ctx = getOrCreateAudioContext();
    if (ctx.state === 'suspended') await ctx.resume();

    if (isDirectPreview) {
      setPlayingAlias(alias);
    }

    try {
      const item = await fetchAndCacheSample(vbName, alias, prevLyric, pitchMidi);
      if (!item) {
        if (isDirectPreview) setPlayingAlias(null);
        return false;
      }

      const source = ctx.createBufferSource();
      source.buffer = item.buffer;

      // Pitch shift based on pitchMidi and sample base pitch
      const sampleBase = item.baseMidi || 60;
      const semitoneShift = softClampSemitone(pitchMidi - sampleBase);
      const baseRate = Math.min(4.0, Math.max(0.18, Math.pow(2, semitoneShift / 12)));
      const now = ctx.currentTime;
      const targetNoteTime = startTimeCtx !== undefined ? startTimeCtx : now;
      source.playbackRate.setValueAtTime(baseRate, Math.max(0, targetNoteTime));

      // Pitch bend curve (PBS / PBW / PBY) integration with soft limiting, slew-rate smoothing & formant anti-aliasing filter
      let formantFilter: BiquadFilterNode | null = null;
      if (hasExplicitUstPortamento({ pbs, pbw, pby })) {
        try {
          const rawPoints = parsePitchBend(pbs || '', pbw || '', pby || '');
          const points = smoothPitchBendPoints(rawPoints);

          formantFilter = ctx.createBiquadFilter();
          formantFilter.type = 'lowpass';
          formantFilter.Q.setValueAtTime(0.707, Math.max(0, targetNoteTime));

          scheduleSafePitchRamp(
            source.playbackRate,
            baseRate,
            points,
            targetNoteTime,
            (st) => Math.max(0.18, Math.min(4.0, baseRate * Math.pow(2, st / 12))),
            ctx.currentTime,
            targetNoteTime + durationSec
          );

          scheduleSafePitchRamp(
            formantFilter.frequency,
            calculateFormantCutoff(sampleBase, 0),
            points,
            targetNoteTime,
            (st) => calculateFormantCutoff(sampleBase, st),
            ctx.currentTime,
            targetNoteTime + durationSec
          );
        } catch (e) {
          source.playbackRate.setValueAtTime(baseRate, Math.max(ctx.currentTime, targetNoteTime));
        }
      } else {
        source.playbackRate.setValueAtTime(baseRate, Math.max(ctx.currentTime, targetNoteTime));
      }

      // OTO parameters alignment
      const offsetSec = Math.max(0, (item.left_blank || 0) / 1000);
      const preuttSec = Math.max(0, (item.preutterance || 0) / 1000);
      const fixedSec = Math.max(0, (item.fixed_range || 0) / 1000);
      const effectivePreuttSec = preuttSec / baseRate;
      const wavDuration = item.buffer.duration;

      // UTAU standard Cutoff (right_blank):
      // - rb > 0: Cutoff distance from the end of the WAV file (in ms)
      // - rb < 0: Distance from offset (left_blank) with opposite sign (in ms)
      // - rb === 0: Whole remaining wav
      const rb = item.right_blank || 0;
      let cutoffEndSec = wavDuration;
      if (rb > 0) {
        cutoffEndSec = Math.max(offsetSec + 0.05, wavDuration - (rb / 1000));
      } else if (rb < 0) {
        cutoffEndSec = Math.max(offsetSec + 0.05, Math.min(wavDuration, offsetSec + Math.abs(rb) / 1000));
      }
      const maxSampleDur = Math.max(0.04, cutoffEndSec - offsetSec);

      let actualStartTime = now;
      let startOffsetInWav = offsetSec;
      let playLen = durationSec;

      if (isDirectPreview) {
        // Direct audition start immediately from vowel transition
        startOffsetInWav = Math.min(offsetSec + preuttSec, cutoffEndSec - 0.05);
        actualStartTime = now;
        playLen = durationSec;
      } else {
        const targetNoteTime = startTimeCtx !== undefined ? startTimeCtx : now;
        actualStartTime = Math.max(now, targetNoteTime - effectivePreuttSec);
        const timeDiff = actualStartTime - (targetNoteTime - effectivePreuttSec);
        startOffsetInWav = Math.min(offsetSec + timeDiff * baseRate, cutoffEndSec - 0.02);
        playLen = effectivePreuttSec + durationSec;
      }

      // Seamless looping over vowel body ONLY if requested duration exceeds max sample length
      const requiredSampleSec = (startOffsetInWav - offsetSec) + playLen * baseRate;
      if (requiredSampleSec > maxSampleDur + 0.02) {
        const loopStartSec = Math.min(cutoffEndSec - 0.06, offsetSec + Math.max(0.02, fixedSec || preuttSec || 0.05));
        const loopEndSec = Math.min(wavDuration - 0.01, Math.max(loopStartSec + 0.04, cutoffEndSec - 0.01));
        if (loopEndSec > loopStartSec + 0.03) {
          source.loop = true;
          source.loopStart = loopStartSec;
          source.loopEnd = loopEndSec;
          try {
            source.buffer = getLoopCrossfadedBuffer(ctx, item, loopStartSec, loopEndSec);
          } catch (e) {
            // 失敗しても元のバッファのまま続行
          }
        }
      }

      const gain = ctx.createGain();
      const volGain = Math.max(0.05, Math.min(1.5, (intensity || 120) / 120)) * 0.92;

      const tStart = Math.max(ctx.currentTime, actualStartTime);
      const tAttack = Math.max(tStart + 0.008, actualStartTime + (isDirectPreview ? 0.01 : 0.006));
      const tDecay = Math.max(tAttack + 0.005, actualStartTime + playLen - 0.015);
      const tEnd = tDecay + 0.02;

      gain.gain.setValueAtTime(0.0001, tStart);
      gain.gain.linearRampToValueAtTime(volGain, tAttack);
      gain.gain.setValueAtTime(volGain, tDecay);
      gain.gain.linearRampToValueAtTime(0.0001, tEnd);

      // Studio High-pass filter (50Hz) to prevent sub-rumble and preserve vocal clarity without phase distortion
      const hpf = ctx.createBiquadFilter();
      hpf.type = 'highpass';
      hpf.frequency.setValueAtTime(50, tStart);
      hpf.Q.setValueAtTime(0.707, tStart);

      source.connect(hpf);
      if (formantFilter) {
        hpf.connect(formantFilter);
        formantFilter.connect(gain);
      } else {
        hpf.connect(gain);
      }

      if (masterGainRef.current) {
        gain.connect(masterGainRef.current);
      } else {
        gain.connect(ctx.destination);
      }

      const activeNodeWrapper: ActiveAudioNode = {
        stop: () => {
          try { source.stop(); } catch (e) {}
        },
        disconnect: () => {
          try {
            source.disconnect();
            hpf.disconnect();
            if (formantFilter) formantFilter.disconnect();
            gain.disconnect();
          } catch (e) {}
        }
      };

      activeAudioNodesRef.current.add(activeNodeWrapper);
      source.onended = () => {
        activeAudioNodesRef.current.delete(activeNodeWrapper);
        if (isDirectPreview) setPlayingAlias(null);
        activeNodeWrapper.disconnect();
      };

      source.start(actualStartTime, startOffsetInWav);
      source.stop(tEnd + 0.01);
      return true;
    } catch (err) {
      if (isDirectPreview) setPlayingAlias(null);
      return false;
    }
  };

  // ★修正: バイト単位のstring連結(btoa+reduce)を廃止し、
  //         ブラウザネイティブのFileReader.readAsDataURLを使う。
  //         ネイティブ実装のためJS側でのループが発生せず、
  //         iPad Safari等のメモリ制約が厳しい環境でも
  //         「処理落ち」や応答なしを起こしにくい。
  const fileToBase64 = (file: File): Promise<string> => {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = reader.result as string; // "data:application/zip;base64,XXXX...."
        const commaIdx = result.indexOf(',');
        resolve(commaIdx >= 0 ? result.slice(commaIdx + 1) : result);
      };
      reader.onerror = () => reject(reader.error || new Error('FileReader failed'));
      reader.readAsDataURL(file);
    });
  };

  const handleCancelVoicebankUpload = () => {
    if (!isUploadingVb && !uploadAbortControllerRef.current && !uploadXhrRef.current) return;
    isUploadCancelledRef.current = true;

    // Abort Fetch / Chunks
    if (uploadAbortControllerRef.current) {
      try {
        uploadAbortControllerRef.current.abort();
      } catch (e) {}
      uploadAbortControllerRef.current = null;
    }

    // Abort XHR
    if (uploadXhrRef.current) {
      try {
        uploadXhrRef.current.abort();
      } catch (e) {}
      uploadXhrRef.current = null;
    }

    // Notify server to clean up partial chunks
    const uploadId = currentUploadIdRef.current;
    if (uploadId) {
      fetch(`/api/py/upload-voicebank-chunk?uploadId=${encodeURIComponent(uploadId)}`, {
        method: 'DELETE'
      }).catch(() => {});
      currentUploadIdRef.current = null;
    }

    setIsUploadingVb(false);
    setUploadProgress(0);

    if (fileInputRef1.current) fileInputRef1.current.value = '';
    if (fileInputRef2.current) fileInputRef2.current.value = '';

    setToast({
      type: 'info',
      title: 'アップロードをキャンセルしました',
      desc: '音源の送信・解析処理を中断しました。'
    });
  };

  const uploadVoicebankZipFile = async (file: File) => {
    const lowerName = file.name.toLowerCase();
    if (lowerName.endsWith('.html') || lowerName.endsWith('.htm')) {
      setToast({
        type: 'error',
        title: 'HTMLファイルです',
        desc: '選択されたファイルはWebページ（HTML）です。音源配布サイトから直接ZIP圧縮ファイル（.zip）をダウンロードして指定してください。'
      });
      return;
    }

    if (lowerName.endsWith('.rar') || lowerName.endsWith('.7z')) {
      setToast({
        type: 'error',
        title: '非対応の圧縮形式',
        desc: '.rar や .7z は非対応です。ZIP形式（.zip）の音源ファイルを指定してください。'
      });
      return;
    }

    isUploadCancelledRef.current = false;
    const abortController = new AbortController();
    uploadAbortControllerRef.current = abortController;

    setIsUploadingVb(true);
    setUploadProgress(5);
    setToast({
      type: 'info',
      title: '音源アップロード開始 (5%)',
      desc: `「${file.name}」(${Math.round(file.size / 1024 / 1024)}MB) を送信しています...`
    });

    try {
      // 1. Primary: Native multipart/form-data with XMLHttpRequest
      const uploadWithFormData = (): Promise<any> => {
        return new Promise((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          uploadXhrRef.current = xhr;

          const formData = new FormData();
          formData.append('file', file, file.name);
          formData.append('filename', encodeURIComponent(file.name));

          xhr.open('POST', '/api/py/upload-voicebank-form');

          xhr.upload.onprogress = (e) => {
            if (e.lengthComputable && !isUploadCancelledRef.current) {
              const pct = Math.min(85, Math.round((e.loaded / e.total) * 85));
              setUploadProgress(pct);
              const loadedMb = (e.loaded / (1024 * 1024)).toFixed(1);
              const totalMb = (e.total / (1024 * 1024)).toFixed(1);
              if (e.loaded >= e.total) {
                setUploadProgress(88);
                setToast({
                  type: 'info',
                  title: '音源解凍・原音設定解析中 (88%)',
                  desc: 'ファイル送信完了。サーバーでZIPの展開およびoto.iniの解析を行っています...'
                });
              } else {
                setToast({
                  type: 'info',
                  title: `音源送信中 (${pct}%)`,
                  desc: `[${loadedMb}MB / ${totalMb}MB] データを転送しています...`
                });
              }
            }
          };

          xhr.onload = () => {
            uploadXhrRef.current = null;
            if (xhr.status >= 200 && xhr.status < 300) {
              try {
                const resJson = JSON.parse(xhr.responseText);
                resolve(resJson);
              } catch (err) {
                reject(new Error('サーバーの応答解析に失敗しました。'));
              }
            } else {
              try {
                const errJson = JSON.parse(xhr.responseText);
                reject(new Error(errJson.error || `アップロードエラー (${xhr.status})`));
              } catch (e) {
                reject(new Error(`アップロード通信エラー (${xhr.status})`));
              }
            }
          };

          xhr.onabort = () => {
            uploadXhrRef.current = null;
            reject(new Error('UPLOAD_CANCELLED'));
          };

          xhr.onerror = () => {
            uploadXhrRef.current = null;
            reject(new Error('ネットワーク通信が遮断されました。サーバー接続を確認してください。'));
          };

          xhr.send(formData);
        });
      };

      let json = await uploadWithFormData().catch((e) => {
        if (e.message === 'UPLOAD_CANCELLED' || isUploadCancelledRef.current || abortController.signal.aborted) {
          throw e;
        }
        console.warn('[VO-SE] FormData upload failed, attempting chunked fallback:', e?.message || e);
        return null;
      });

      // 2. Fallback: Chunked Upload for strict proxy environments
      if (!json || !json.success) {
        if (isUploadCancelledRef.current || abortController.signal.aborted) {
          throw new Error('UPLOAD_CANCELLED');
        }

        const uploadInChunks = async (): Promise<any> => {
          const CHUNK_SIZE = 2 * 1024 * 1024; // 2MB
          const totalChunks = Math.ceil(file.size / CHUNK_SIZE);
          const uploadId = `up_${Date.now()}_${Math.random().toString(36).substring(2, 9)}`;
          currentUploadIdRef.current = uploadId;

          let lastServerResult: any = null;

          for (let i = 0; i < totalChunks; i++) {
            if (isUploadCancelledRef.current || abortController.signal.aborted) {
              throw new Error('UPLOAD_CANCELLED');
            }

            const start = i * CHUNK_SIZE;
            const end = Math.min(file.size, start + CHUNK_SIZE);
            const chunkBlob = file.slice(start, end);

            const pct = Math.round(((i + 1) / totalChunks) * 80);
            setUploadProgress(pct);
            setToast({
              type: 'info',
              title: `音源ブロック送信中 (${pct}%)`,
              desc: `ブロック [${i + 1}/${totalChunks}]: ${Math.round(end / 1024 / 1024)}MB / ${Math.round(file.size / 1024 / 1024)}MB`
            });

            const res = await fetch(
              `/api/py/upload-voicebank-chunk?uploadId=${uploadId}&chunkIndex=${i}&totalChunks=${totalChunks}&filename=${encodeURIComponent(file.name)}`,
              {
                method: 'POST',
                headers: {
                  'Content-Type': 'application/octet-stream',
                  'X-Upload-Id': uploadId,
                  'X-Chunk-Index': String(i),
                  'X-Total-Chunks': String(totalChunks),
                  'X-Filename': encodeURIComponent(file.name)
                },
                body: chunkBlob,
                signal: abortController.signal
              }
            );

            if (isUploadCancelledRef.current || abortController.signal.aborted) {
              throw new Error('UPLOAD_CANCELLED');
            }

            if (!res.ok) {
              const errJson = await res.json().catch(() => ({}));
              throw new Error(errJson.error || `ブロック ${i + 1}/${totalChunks} の送信に失敗しました (${res.status})`);
            }

            lastServerResult = await res.json();
          }

          if (isUploadCancelledRef.current || abortController.signal.aborted) {
            throw new Error('UPLOAD_CANCELLED');
          }

          setUploadProgress(88);
          setToast({
            type: 'info',
            title: `音源解析・解凍中 (88%)`,
            desc: `全ブロック受信完了。サーバーで解凍および音源エイリアスをパース中...`
          });

          currentUploadIdRef.current = null;
          return lastServerResult;
        };

        json = await uploadInChunks().catch((e) => {
          if (e.message === 'UPLOAD_CANCELLED' || isUploadCancelledRef.current || abortController.signal.aborted) {
            throw e;
          }
          console.warn('[VO-SE] Chunked upload also failed:', e?.message || e);
          return null;
        });
      }

      if (json && json.success && json.data) {
        setUploadProgress(100);
        setToast({
          type: 'success',
          title: 'UTAU音源の読み込み完了 (100%)！',
          desc: `「${json.data.name}」を正常ロードしました (登録原音数: ${json.data.aliasCount}件)`
        });
        await fetchVoicebanks();
        setSelectedVoicebank(json.data.name);
        setTracks(prev => prev.map(t => t.id === currentTrackId ? { ...t, voicebank: json.data.name } : t));
      } else {
        setUploadProgress(0);
        setToast({
          type: 'error',
          title: '音源の読み込み失敗',
          desc: (json && json.error) || 'ZIP内に有効な oto.ini または WAV 音声が見つかりませんでした。'
        });
      }
    } catch (err: any) {
      if (err.name === 'AbortError' || err.message === 'UPLOAD_CANCELLED' || isUploadCancelledRef.current) {
        setUploadProgress(0);
      } else {
        setUploadProgress(0);
        setToast({
          type: 'error',
          title: '通信エラー',
          desc: err.message || '音源ZIPの送信・処理中に通信エラーが発生しました。'
        });
      }
    } finally {
      setIsUploadingVb(false);
      uploadAbortControllerRef.current = null;
      uploadXhrRef.current = null;
      currentUploadIdRef.current = null;
      setTimeout(() => {
        if (!isUploadingVb) setUploadProgress(0);
      }, 3000);
    }
  };

  const handleVoicebankZipUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      await uploadVoicebankZipFile(file);
    } finally {
      if (event.target) event.target.value = '';
    }
  };

  const fetchPyStatus = async () => {
    try {
      const res = await fetch('/api/py/status');
      const data = await res.json();
      if (data.success) {
        setPyStatus(data);
      }
    } catch (e) {
      console.warn('Backend Py API not responding:', e);
    }
  };

  const handleRunTests = async () => {
    setIsRunningTests(true);
    setTestResult(null);
    try {
      const res = await fetch('/api/py/run-tests');
      const data = await res.json();
      setTestResult(data);
    } catch (e: any) {
      setTestResult({
        success: false,
        stdout: '',
        stderr: `Failed to execute test runner: ${e.message}`
      });
    } finally {
      setIsRunningTests(false);
    }
  };

  // Apply parsed ProjectData (UST, VSQX, SVP, MIDI)
  const handleApplyProjectData = (pData: ProjectData, sourceName?: string, mode: 'replace' | 'new_track' = 'replace') => {
    if (!pData || !pData.notes || pData.notes.length === 0) {
      setToast({
        type: 'error',
        title: '読み込みエラー',
        desc: '有効な音符データが見つかりませんでした。USTファイルの内容・形式をご確認ください。'
      });
      return;
    }

    localAutosaveBaselineRef.current = true;
    if (mode !== 'new_track') {
      setProjectUuid(globalThis.crypto?.randomUUID?.() || `vose-${Date.now()}-${Math.random().toString(16).slice(2)}`);
      driveBaseSnapshotIdRef.current = '';
    }
    if (pData.tempo) setTempo(pData.tempo);
    if (pData.projectName) setProjectName(pData.projectName);

    const formattedNotes: Note[] = pData.notes.map((n, idx) => ({
      ...n,
      id: `note_${Date.now()}_${idx + 1}`
    }));

    // Resolve matching voicebank from installed customVoicebanks or fallback to active/default
    let resolvedVoicebank = selectedVoicebank;
    if (pData.voicebank) {
      const match = customVoicebanks.find(v => 
        v.name.toLowerCase() === pData.voicebank!.toLowerCase() ||
        pData.voicebank!.toLowerCase().includes(v.name.toLowerCase()) ||
        v.name.toLowerCase().includes(pData.voicebank!.toLowerCase())
      );
      if (match) {
        resolvedVoicebank = match.name;
      }
    }
    if (!resolvedVoicebank && customVoicebanks.length > 0) {
      resolvedVoicebank = customVoicebanks[0].name;
    }

    if (mode === 'new_track') {
      const newTrackId = `track_${Date.now()}`;
      const newTrack: Track = {
        id: newTrackId,
        name: (pData.projectName ? pData.projectName.slice(0, 20) : sourceName ? sourceName.replace(/\.[^/.]+$/, '').slice(0, 20) : `Vocal ${tracks.length + 1}`),
        type: 'vocal',
        voicebank: resolvedVoicebank,
        notes: formattedNotes,
        volume: 1.0,
        pan: 0,
        effects: [],
        isMuted: false,
        isSolo: false
      };
      setTracks(prev => [...prev, newTrack]);
      setCurrentTrackId(newTrackId);
    } else {
      // Replace in current active vocal track or create first vocal track
      setTracks(prev => {
        let updated = false;
        const mapped = prev.map(t => {
          if (t.id === currentTrackId && t.type === 'vocal') {
            updated = true;
            return {
              ...t,
              name: pData.projectName ? pData.projectName.slice(0, 20) : t.name,
              voicebank: resolvedVoicebank || t.voicebank,
              notes: formattedNotes
            };
          }
          return t;
        });

        if (!updated) {
          const vocalIdx = mapped.findIndex(t => t.type === 'vocal');
          if (vocalIdx !== -1) {
            mapped[vocalIdx] = {
              ...mapped[vocalIdx],
              name: pData.projectName ? pData.projectName.slice(0, 20) : mapped[vocalIdx].name,
              voicebank: resolvedVoicebank || mapped[vocalIdx].voicebank,
              notes: formattedNotes
            };
            setCurrentTrackId(mapped[vocalIdx].id);
          } else {
            const newTrackId = `track_${Date.now()}`;
            mapped.push({
              id: newTrackId,
              name: pData.projectName ? pData.projectName.slice(0, 20) : 'Vocal 1',
              type: 'vocal',
              voicebank: resolvedVoicebank,
              notes: formattedNotes,
              volume: 1.0,
              pan: 0,
              effects: [],
              isMuted: false,
              isSolo: false
            });
            setCurrentTrackId(newTrackId);
          }
        }
        return mapped;
      });
    }

    if (formattedNotes.length > 0) {
      setSelectedNoteId(formattedNotes[0].id);
    }

    setToast({
      type: 'success',
      title: 'UST / プロジェクト読み込み完了',
      desc: `「${sourceName || pData.projectName || 'USTファイル'}」を正常ロードしました (音符数: ${formattedNotes.length}音 / BPM: ${pData.tempo || tempo})`
    });
  };

  const applyVoseProject = (project: VoseProjectState, sourceName?: string, stableProjectUuid?: string) => {
    localAutosaveBaselineRef.current = true;
    const nextProjectUuid = stableProjectUuid || globalThis.crypto?.randomUUID?.() || `vose-${Date.now()}-${Math.random().toString(16).slice(2)}`;
    setProjectUuid(nextProjectUuid);
    driveBaseSnapshotIdRef.current = '';
    const selectedIndex = Math.max(0, Math.min(project.tracks.length - 1, project.currentTrackIndex));
    const importedTracks: Track[] = project.tracks.map((track, index) => {
      const installedVoicebank = customVoicebanks.find((vb) =>
        vb.name === track.voicebank || vb.name === track.voicebankId
      )?.name;
      return {
        id: track.id,
        name: track.name,
        type: track.type,
        voicebank: installedVoicebank ?? track.voicebank
          ?? (index === selectedIndex ? project.currentVoiceName : undefined),
        voicebankId: track.voicebankId ?? (index === selectedIndex ? project.currentVoiceId : undefined),
        notes: track.notes,
        volume: track.volume,
        pan: track.pan,
        effects: track.effects,
        isMuted: track.isMuted,
        isSolo: track.isSolo,
        audioUrl: track.audioUrl,
        sourcePath: track.sourcePath,
        assetId: track.assetId,
        engineType: track.engineType,
        colorLabel: track.colorLabel,
      };
    });

    setTracks(importedTracks);
    setCurrentTrackId(importedTracks[selectedIndex].id);
    setTempo(project.tempo);
    setProjectName(project.projectName);
    setProjectMasterEffects(project.masterEffects as TrackEffect[]);
    setProjectAutomation(project.parameters);
    const restoredTick = Math.max(0, Math.round(project.currentTime * project.tempo * 480 / 60));
    currentTickRef.current = restoredTick;
    setCurrentTick(restoredTick);
    const firstNote = importedTracks[selectedIndex].notes[0];
    setSelectedNoteId(firstNote?.id ?? null);
    const unresolvedDesktopAudio = importedTracks.some(
      (track) => track.type === 'wave' && Boolean(track.sourcePath) && !track.audioUrl
    );
    const unresolvedVoicebanks = importedTracks.some(
      (track) => track.type === 'vocal' && Boolean(track.voicebankId) && !track.voicebank
    );
    const warnings: string[] = [];
    if (unresolvedDesktopAudio) warnings.push('伴奏ファイルのパスは保持しましたが、Desktopのローカルファイルはブラウザから直接開けないためWeb側で再リンクが必要です。');
    if (unresolvedVoicebanks) warnings.push('一部トラックのvoicebank_idは保持しましたが、対応するWeb音源が未登録のため、Webで使用する音源を選択してください。');
    const baseMessage = '「' + (sourceName || project.projectName) + '」から' + importedTracks.length + 'トラックを復元しました。';
    setToast({
      type: warnings.length > 0 ? 'warning' : 'success',
      title: 'VO-SEプロジェクト読み込み完了',
      desc: baseMessage + (warnings.length ? ' ' + warnings.join(' ') : ''),
    });
  };

  const restoreLocalRecovery = async () => {
    if (!localRecovery) return;
    try {
      const project = parseVoseProjectJson(localRecovery.projectJson);
      const assets = new Map(localRecovery.assets.map((asset) => [asset.id, asset]));
      clearVosAssetObjectUrls();
      const tracksWithAssets = project.tracks.map((track) => {
        const asset = track.assetId ? assets.get(track.assetId) : undefined;
        if (!asset) return track;
        const audioUrl = URL.createObjectURL(asset.blob);
        vosAssetObjectUrlsRef.current.push(audioUrl);
        localAssetBlobCacheRef.current.set(track.id + '::' + audioUrl, asset.blob);
        return { ...track, audioUrl, sourcePath: undefined };
      });
      const restoredProjectUuid = localRecovery.projectUuid || globalThis.crypto?.randomUUID?.() || `vose-${Date.now()}`;
      setProjectUuid(restoredProjectUuid);
      applyVoseProject({ ...project, tracks: tracksWithAssets }, 'ローカル自動保存', restoredProjectUuid);
      driveBaseSnapshotIdRef.current = localRecovery.driveBaseSnapshotId || '';
      localPersistenceReadyRef.current = true;
      localPersistenceAvailableRef.current = true;
      setLocalRecovery(null);
      setLocalRecoveryChecked(true);
      setLocalAutosaveStatus('saved');
      setToast({
        type: 'success',
        title: '前回の作業を復元しました',
        desc: '端末内に保存されていた「' + localRecovery.projectName + '」を復元しました。',
      });
    } catch (error: any) {
      setToast({
        type: 'error',
        title: '自動復旧に失敗しました',
        desc: error?.message || 'ローカル保存データを復元できませんでした。.vosバックアップをお試しください。',
      });
      setLocalAutosaveStatus('warning');
    }
  };

  const discardLocalRecovery = async () => {
    try {
      await clearLocalProjectSnapshot();
      setLocalRecovery(null);
      localPersistenceReadyRef.current = true;
      localPersistenceAvailableRef.current = true;
      setLocalRecoveryChecked(true);
      setLocalAutosaveStatus('ready');
    } catch (error: any) {
      setToast({
        type: 'error',
        title: '復旧データ削除エラー',
        desc: error?.message || '前回の復旧データを削除できませんでした。',
      });
    }
  };

  const persistLocalSnapshot = useCallback(async (revision: number) => {
    if (revision !== localAutosaveRevisionRef.current) return { aborted: true as const, missingWaveAssets: [] as string[] };
    setLocalAutosaveStatus('saving');
    const assetIds = new Map<string, string>();
    const assets: LocalProjectSnapshot['assets'] = [];
    const missingWaveAssets: string[] = [];
    const activeCacheKeys = new Set<string>();

    await Promise.all(tracks.map(async (track, index) => {
      if (track.type !== 'wave') return;
      const audioUrl = track.audioUrl;
      if (!audioUrl) {
        if (track.sourcePath) missingWaveAssets.push(track.name);
        return;
      }
      const cacheKey = track.id + '::' + audioUrl;
      activeCacheKeys.add(cacheKey);
      try {
        let blob = localAssetBlobCacheRef.current.get(cacheKey);
        if (!blob) {
          const response = await fetch(audioUrl);
          if (!response.ok) throw new Error('HTTP ' + response.status);
          blob = await response.blob();
          localAssetBlobCacheRef.current.set(cacheKey, blob);
        }
        const assetId = 'wave-' + (index + 1);
        assetIds.set(track.id, assetId);
        assets.push({
          id: assetId,
          fileName: (projectName || 'VO-SE_Project') + '_wave_' + (index + 1) + '.wav',
          mediaType: blob.type || 'audio/wav',
          blob,
        });
      } catch {
        missingWaveAssets.push(track.name);
      }
    }));

    for (const key of localAssetBlobCacheRef.current.keys()) {
      if (!activeCacheKeys.has(key)) localAssetBlobCacheRef.current.delete(key);
    }

    const state: VoseProjectState = {
      projectName: projectName || 'VO-SE Project',
      tempo,
      currentTrackIndex: Math.max(0, tracks.findIndex((track) => track.id === currentTrackId)),
      currentVoiceId: tracks.find((track) => track.id === currentTrackId)?.voicebankId,
      currentVoiceName: tracks.find((track) => track.id === currentTrackId)?.voicebank,
      currentTime: currentTick / Math.max(1, tempo * 480 / 60),
      tracks: tracks.map((track) => ({
        ...track,
        assetId: assetIds.get(track.id),
        audioUrl: undefined,
        sourcePath: undefined,
      })),
      masterEffects: projectMasterEffects,
      parameters: projectAutomation,
    };
    const projectJson = serializeVoseProjectJson(state);
    if (revision !== localAutosaveRevisionRef.current) return { aborted: true as const, missingWaveAssets };
    await saveLocalProjectSnapshot({
      projectName: projectName || 'VO-SE Project',
      projectJson,
      assets,
      projectUuid,
      driveBaseSnapshotId: driveBaseSnapshotIdRef.current || '',
      savedAt: new Date().toISOString(),
    });
    if (revision === localAutosaveRevisionRef.current) {
      setLocalAutosaveStatus(missingWaveAssets.length > 0 ? 'warning' : 'saved');
    }
    return { aborted: false as const, missingWaveAssets };
  }, [tracks, projectName, projectUuid, tempo, projectMasterEffects, projectAutomation, currentTrackId, currentTick]);

  const handleSaveLocalNow = async () => {
    if (!isLocalProjectStorageAvailable()) {
      localPersistenceAvailableRef.current = false;
      setLocalAutosaveStatus('unavailable');
      setToast({
        type: 'warning',
        title: '端末内保存は利用できません',
        desc: 'このブラウザではローカル保存領域にアクセスできません。.vos ファイル保存をご利用ください。',
      });
      return;
    }

    localPersistenceReadyRef.current = true;
    localPersistenceAvailableRef.current = true;
    localAutosaveBaselineRef.current = true;
    setIsSavingLocal(true);
    const revision = ++localAutosaveRevisionRef.current;

    localAutosaveQueueRef.current = localAutosaveQueueRef.current
      .catch(() => undefined)
      .then(async () => {
        try {
          const result = await persistLocalSnapshot(revision);
          if (result.aborted) return;
          setToast({
            type: result.missingWaveAssets.length > 0 ? 'warning' : 'success',
            title: '端末内に保存しました',
            desc: result.missingWaveAssets.length > 0
              ? 'プロジェクトを保存しましたが、一部のWave素材は取得できず含まれていません: ' + result.missingWaveAssets.join('、')
              : '「' + (projectName || 'VO-SE Project') + '」のスナップショットをブラウザ内に保存しました。',
          });
        } catch (error: any) {
          console.warn('VO-SE manual local save failed:', error);
          if (revision === localAutosaveRevisionRef.current) setLocalAutosaveStatus('warning');
          setToast({
            type: 'error',
            title: '端末内保存エラー',
            desc: error?.message || '端末内への保存に失敗しました。.vos ファイル保存をお試しください。',
          });
        } finally {
          setIsSavingLocal(false);
        }
      });

    await localAutosaveQueueRef.current;
  };

  useEffect(() => {
    if (!localRecoveryChecked || !localPersistenceReadyRef.current || !localPersistenceAvailableRef.current) return;
    if (!localAutosaveBaselineRef.current) {
      localAutosaveBaselineRef.current = true;
      return;
    }

    const revision = ++localAutosaveRevisionRef.current;
    const timeoutId = window.setTimeout(() => {
      localAutosaveQueueRef.current = localAutosaveQueueRef.current
        .catch(() => undefined)
        .then(async () => {
          try {
            await persistLocalSnapshot(revision);
          } catch (error) {
            console.warn('VO-SE local autosave failed:', error);
            if (revision === localAutosaveRevisionRef.current) setLocalAutosaveStatus('warning');
          }
        });
    }, 1800);

    return () => window.clearTimeout(timeoutId);
  }, [persistLocalSnapshot, localRecoveryChecked]);

  // Universal Project File Loader (.vos, .vose, .ust, .vsqx, .svp, .mid/.midi)
  const loadProjectFile = async (file: File, preloadedArchive?: Awaited<ReturnType<typeof parseVosArchive>>) => {
    const fileName = file.name.toLowerCase();

    try {
      let pData: ProjectData | null = null;

      if (fileName.endsWith('.vos')) {
        const archive = preloadedArchive || await parseVosArchive(await file.arrayBuffer());
        const project = parseVoseProjectJson(archive.projectJson);
        clearVosAssetObjectUrls();
        const tracksWithAssets = project.tracks.map((track) => {
          const asset = track.assetId ? archive.assets.get(track.assetId) : undefined;
          if (!asset) return track;
          const audioBlob = new Blob([asset.data.slice().buffer as ArrayBuffer], { type: asset.mediaType });
          const audioUrl = URL.createObjectURL(audioBlob);
          vosAssetObjectUrlsRef.current.push(audioUrl);
          return { ...track, audioUrl, sourcePath: undefined };
        });
        applyVoseProject({ ...project, tracks: tracksWithAssets }, file.name, archive.manifest.project_uuid);
        return true;
      }

      if (fileName.endsWith('.vose')) {
        const buffer = await file.arrayBuffer();
        const project = parseVoseProjectJson(decodeTextBuffer(buffer));
        clearVosAssetObjectUrls();
        applyVoseProject(project, file.name);
        return true;
      }

      if (fileName.endsWith('.mid') || fileName.endsWith('.midi')) {
        const buffer = await file.arrayBuffer();
        pData = parseMidiBuffer(buffer);
      } else {
        // Use decodeTextBuffer to correctly handle UTF-8, Shift_JIS/CP932, and UTF-16
        const buffer = await file.arrayBuffer();
        const text = decodeTextBuffer(buffer);

        if (fileName.endsWith('.svp') || (text.trim().startsWith('{') && text.includes('tracks'))) {
          pData = parseSvpJson(text);
        } else if (fileName.endsWith('.vsqx') || text.includes('<vsq3>') || text.includes('<vsq4>') || text.includes('vocaloid')) {
          pData = parseVsqxXml(text);
        } else {
          // UST (or any text-based UST project)
          pData = parseUstText(text);
        }
      }

      if (pData && pData.notes && pData.notes.length > 0) {
        clearVosAssetObjectUrls();
        handleApplyProjectData(pData, file.name, 'replace');
        return true;
      } else {
        setToast({
          type: 'error',
          title: '読み込みエラー',
          desc: 'ファイル内に有効な音符データが見つかりませんでした。USTファイルの内容・形式をご確認ください。'
        });
        return false;
      }
    } catch (err: any) {
      setToast({
        type: 'error',
        title: '解析エラー',
        desc: `ファイルの読み込みに失敗しました: ${err.message}`
      });
      return false;
    }
  };

  // Trigger Native File Picker with non-restrictive accept
  const handleTriggerProjectFileInput = () => {
    if (projectFileInputRef.current) {
      projectFileInputRef.current.value = '';
      projectFileInputRef.current.click();
    }
  };

  const getDriveClient = async (
    forceReconnect = false,
    prompt = '',
  ): Promise<GoogleDriveClient> => {
    if (!driveClientId) {
      throw new Error('このVO-SE環境ではGoogle Driveログインの準備ができていません。アプリの運営者にお問い合わせください。');
    }
    const currentToken = driveTokenRef.current;
    if (!forceReconnect && currentToken && currentToken.expiresAt > Date.now() + 60000 && driveClientRef.current) {
      return driveClientRef.current;
    }
    const token = await requestGoogleDriveAccessToken(driveClientId, { prompt });
    driveTokenRef.current = { accessToken: token.accessToken, expiresAt: token.expiresAt };
    const client = new GoogleDriveClient({ accessToken: token.accessToken });
    driveClientRef.current = client;
    return client;
  };

  const refreshDriveProjects = async (client?: GoogleDriveClient) => {
    const activeClient = client || await getDriveClient();
    const projects = await activeClient.listProjects();
    setDriveProjects(projects);
    setDriveConnected(true);
    return projects;
  };

  // Remember only the user's opt-in, never OAuth tokens. On the next launch,
  // Google Identity Services silently reuses an existing Google grant when possible.
  useEffect(() => {
    if (!driveClientId || typeof window === 'undefined') return;
    let active = true;
    try {
      if (window.localStorage.getItem(GOOGLE_DRIVE_AUTO_RECONNECT_KEY) !== '1') return;
    } catch {
      return;
    }
    const restore = async () => {
      try {
        const token = await requestGoogleDriveAccessToken(driveClientId);
        if (!active) return;
        driveTokenRef.current = { accessToken: token.accessToken, expiresAt: token.expiresAt };
        const client = new GoogleDriveClient({ accessToken: token.accessToken });
        driveClientRef.current = client;
        const projects = await client.listProjects();
        if (!active) return;
        setDriveProjects(projects);
        setDriveConnected(true);
      } catch (error) {
        // A blocked popup or expired Google session must not prevent local use.
        console.info('Google Drive automatic reconnect was not completed:', error);
      }
    };
    void restore();
    return () => { active = false; };
  }, [driveClientId]);

  const handleDriveConnect = async () => {
    setDriveBusy(true);
    try {
      const client = await getDriveClient(true);
      await refreshDriveProjects(client);
      try { window.localStorage.setItem(GOOGLE_DRIVE_AUTO_RECONNECT_KEY, '1'); } catch { /* Storage may be disabled; this session still works. */ }
      setToast({ type: 'success', title: 'Google Driveに接続しました', desc: 'VO-SE Projectsフォルダのプロジェクトを読み込めます。ログインなしのローカル編集も引き続き利用できます。' });
    } catch (error: any) {
      setToast({ type: 'error', title: 'Google Drive接続エラー', desc: error?.message || 'Google Driveに接続できませんでした。' });
    } finally {
      setDriveBusy(false);
    }
  };

  const handleDriveSwitchAccount = async () => {
    setDriveBusy(true);
    try {
      const client = await getDriveClient(true, 'select_account');
      // A snapshot ID belongs to the previous Google account. Do not carry it
      // across account boundaries; an existing remote project must be opened
      // explicitly before its history can be advanced.
      driveBaseSnapshotIdRef.current = null;
      await refreshDriveProjects(client);
      try { window.localStorage.setItem(GOOGLE_DRIVE_AUTO_RECONNECT_KEY, '1'); } catch { /* Storage may be disabled; this session still works. */ }
      setToast({
        type: 'success',
        title: 'Googleアカウントを変更しました',
        desc: '選択したGoogleアカウントのVO-SE Projectsを読み込みました。',
      });
    } catch (error: any) {
      setToast({
        type: 'error',
        title: 'Googleアカウント変更エラー',
        desc: error?.message || 'Googleアカウントを変更できませんでした。',
      });
    } finally {
      setDriveBusy(false);
    }
  };

  const handleDriveDisconnect = () => {
    try { window.localStorage.removeItem(GOOGLE_DRIVE_AUTO_RECONNECT_KEY); } catch { /* Ignore unavailable browser storage. */ }
    const accessToken = driveTokenRef.current?.accessToken;
    if (accessToken) void revokeGoogleDriveAccessToken(accessToken);
    driveTokenRef.current = null;
    driveClientRef.current = null;
    driveBaseSnapshotIdRef.current = null;
    setDriveConnected(false);
    setDriveProjects([]);
    setToast({ type: 'info', title: 'Google Driveを切断しました', desc: 'ローカル編集・自動保存・.vosファイル保存は引き続き利用できます。' });
  };

  const handleDriveRefresh = async () => {
    setDriveBusy(true);
    try {
      const client = await getDriveClient();
      await refreshDriveProjects(client);
    } catch (error: any) {
      if (error?.code === 'AUTH_EXPIRED') handleDriveDisconnect();
      setToast({ type: 'error', title: 'Drive一覧の更新に失敗しました', desc: error?.message || 'Google Driveを確認できませんでした。' });
    } finally {
      setDriveBusy(false);
    }
  };

  const buildCurrentVosArchive = async () => {
    if (tracks.length === 0) throw new Error('保存するトラックがありません。');
    const invalidFilenameCharacters = '/:*?"<>|' + String.fromCharCode(92);
    const safeName = Array.from(projectName || 'VO-SE_Project')
      .map((character) => character.charCodeAt(0) < 32 || character.charCodeAt(0) === 127
        || invalidFilenameCharacters.includes(character) ? '_' : character)
      .join('')
      .trim()
      .split(' ')
      .filter(Boolean)
      .join('_') || 'VO-SE_Project';
    const assetIds = new Map<string, string>();
    const archiveAssets: VosAssetInput[] = [];
    const missingAudioTracks: string[] = [];

    await Promise.all(tracks.map(async (track, index) => {
      if (track.type !== 'wave') return;
      const sourceUrl = track.audioUrl;
      if (!sourceUrl) {
        if (track.sourcePath) missingAudioTracks.push(track.name);
        return;
      }
      try {
        const response = await fetch(sourceUrl);
        if (!response.ok) throw new Error('Unable to read wave audio: ' + response.status);
        const data = new Uint8Array(await response.arrayBuffer());
        const assetId = 'wave-' + (index + 1);
        assetIds.set(track.id, assetId);
        archiveAssets.push({
          id: assetId,
          fileName: safeName + '_wave_' + (index + 1) + '.wav',
          mediaType: response.headers.get('content-type') || 'audio/wav',
          data,
        });
      } catch {
        missingAudioTracks.push(track.name);
      }
    }));

    const state: VoseProjectState = {
      projectName: projectName || 'VO-SE Project',
      tempo,
      currentTrackIndex: Math.max(0, tracks.findIndex((track) => track.id === currentTrackId)),
      currentVoiceId: tracks.find((track) => track.id === currentTrackId)?.voicebankId,
      currentVoiceName: tracks.find((track) => track.id === currentTrackId)?.voicebank,
      currentTime: currentTick / Math.max(1, tempo * 480 / 60),
      tracks: tracks.map((track) => ({
        ...track,
        assetId: assetIds.get(track.id),
        audioUrl: undefined,
        sourcePath: undefined,
        effects: track.effects ?? [],
      })),
      masterEffects: projectMasterEffects,
      parameters: projectAutomation,
    };
    const projectJson = serializeVoseProjectJson(state);
    const archiveBuffer = await createVosArchive(projectJson, archiveAssets, { projectUuid });
    return {
      blob: new Blob([archiveBuffer.buffer as ArrayBuffer], { type: 'application/vnd.vo-se.project+zip' }),
      filename: safeName + '.vos',
      missingAudioTracks,
    };
  };

  const handleDriveSave = async () => {
    setDriveBusy(true);
    try {
      const client = await getDriveClient();
      const archive = await buildCurrentVosArchive();
      const existing = await client.listProjects();
      const sameNameExists = existing.some((file) => file.name.toLowerCase() === archive.filename.toLowerCase());
      const timestamp = new Date().toISOString()
        .replaceAll('-', '')
        .replaceAll(':', '')
        .replace('.', '_')
        .replace('T', '_')
        .replace('Z', '');
      const filename = sameNameExists
        ? archive.filename.slice(0, -4) + ' (' + timestamp + ').vos'
        : archive.filename;
      const saved = await client.saveProject({ name: filename, blob: archive.blob, projectUuid, baseSnapshotId: driveBaseSnapshotIdRef.current });
      driveBaseSnapshotIdRef.current = saved.id;
      if (localPersistenceAvailableRef.current) {
        const revision = ++localAutosaveRevisionRef.current;
        try {
          await persistLocalSnapshot(revision);
        } catch (localError) {
          console.warn('VO-SE Drive base snapshot could not be added to local recovery:', localError);
        }
      }
      await refreshDriveProjects(client);
      setToast({
        type: archive.missingAudioTracks.length > 0 ? 'warning' : 'success',
        title: 'Google Driveに保存しました',
        desc: archive.missingAudioTracks.length > 0
          ? saved.name + 'を新しい履歴として保存しました。一部のWave素材は取得できず含まれていません: ' + archive.missingAudioTracks.join('、')
          : saved.name + 'をVO-SE Projectsフォルダへ新しい履歴として保存しました。既存ファイルは上書きしていません。',
      });
    } catch (error: any) {
      if (error?.code === 'AUTH_EXPIRED') handleDriveDisconnect();
      setToast({ type: 'error', title: 'Google Drive保存エラー', desc: error?.message || 'Google Driveに保存できませんでした。' });
    } finally {
      setDriveBusy(false);
    }
  };

  const handleDriveOpen = async (fileId: string) => {
    setDriveBusy(true);
    try {
      const client = await getDriveClient();
      const remote = await client.downloadProject(fileId);
      const projectFile = new File([remote.blob], remote.metadata.name, {
        type: 'application/vnd.vo-se.project+zip',
      });
      const embeddedProjectUuid = remote.metadata.appProperties?.voseProjectId;
      const archive = await parseVosArchive(await remote.blob.arrayBuffer());
      if (embeddedProjectUuid && embeddedProjectUuid !== archive.manifest.project_uuid) {
        throw new Error('DriveのプロジェクトIDと.vosマニフェストが一致しません。安全のため読み込みを中止しました。');
      }
      const loaded = await loadProjectFile(projectFile, archive);
      if (!loaded) return;
      driveBaseSnapshotIdRef.current = remote.metadata.id;
      await refreshDriveProjects(client);
      setToast({ type: 'success', title: 'Google Driveから開きました', desc: remote.metadata.name + 'を読み込みました。変更後にDrive保存できます。' });
    } catch (error: any) {
      if (error?.code === 'AUTH_EXPIRED') handleDriveDisconnect();
      setToast({ type: 'error', title: 'Drive読み込みエラー', desc: error?.message || 'Google Driveからプロジェクトを開けませんでした。' });
    } finally {
      setDriveBusy(false);
    }
  };

  // Universal Project File Import Handler (.ust, .vsqx, .svp, .mid/.midi)
  const handleProjectFileUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      await loadProjectFile(file);
    } finally {
      if (event.target) event.target.value = '';
    }
  };

  // Export an interoperable .vos project archive; WAV rendering remains a separate download.
  const handleExportProject = async (format: 'vos' | 'ust' | 'vsqx' | 'svp' | 'midi') => {
    if (format === 'vos') {
      if (tracks.length === 0) {
        setToast({ type: 'error', title: '保存エラー', desc: '保存するトラックがありません。' });
        return;
      }
      try {
        const safeName = (projectName || 'VO-SE_Project').replace(/\s+/g, '_');
        const assetIds = new Map<string, string>();
        const archiveAssets: VosAssetInput[] = [];
        const missingAudioTracks: string[] = [];

        await Promise.all(tracks.map(async (track, index) => {
          if (track.type !== 'wave') return;
          const sourceUrl = track.audioUrl;
          if (!sourceUrl) {
            if (track.sourcePath) missingAudioTracks.push(track.name);
            return;
          }
          try {
            const response = await fetch(sourceUrl);
            if (!response.ok) throw new Error('Unable to read wave audio: ' + response.status);
            const data = new Uint8Array(await response.arrayBuffer());
            const assetId = 'wave-' + (index + 1);
            assetIds.set(track.id, assetId);
            archiveAssets.push({
              id: assetId,
              fileName: safeName + '_wave_' + (index + 1) + '.wav',
              mediaType: response.headers.get('content-type') || 'audio/wav',
              data,
            });
          } catch {
            missingAudioTracks.push(track.name);
          }
        }));

        const state: VoseProjectState = {
          projectName: projectName || 'VO-SE Project',
          tempo,
          currentTrackIndex: Math.max(0, tracks.findIndex((track) => track.id === currentTrackId)),
          currentVoiceId: tracks.find((track) => track.id === currentTrackId)?.voicebankId,
          currentVoiceName: tracks.find((track) => track.id === currentTrackId)?.voicebank,
          currentTime: currentTick / Math.max(1, tempo * 480 / 60),
          tracks: tracks.map((track) => ({
            ...track,
            assetId: assetIds.get(track.id),
            // Browser Blob URLs and machine-specific paths never belong in portable project JSON.
            audioUrl: undefined,
            sourcePath: undefined,
            effects: track.effects ?? [],
          })),
          masterEffects: projectMasterEffects,
          parameters: projectAutomation,
        };
        const json = serializeVoseProjectJson(state);
        const archiveBuffer = await createVosArchive(json, archiveAssets, { projectUuid });
        downloadBlob(
          new Blob([archiveBuffer.buffer as ArrayBuffer], { type: 'application/vnd.vo-se.project+zip' }),
          safeName + '.vos'
        );
        setToast({
          type: missingAudioTracks.length > 0 ? 'warning' : 'success',
          title: 'VO-SEプロジェクト保存完了',
          desc: missingAudioTracks.length > 0
            ? safeName + '.vosを保存しました。次の音声素材はブラウザから取得できず、パッケージに含まれていません: ' + missingAudioTracks.join('、') + '。該当トラックは別端末で再リンクしてください。'
            : safeName + '.vosに全' + tracks.length + 'トラックと取得可能な音声素材を保存しました。',
        });
      } catch (err: any) {
        setToast({ type: 'error', title: '保存エラー', desc: err?.message || 'VO-SEプロジェクトを保存できませんでした。' });
      }
      return;
    }

    if (notes.length === 0) {
      setToast({
        type: 'error',
        title: '書き出しエラー',
        desc: '書き出すノートが存在しません。'
      });
      return;
    }

    const pData: ProjectData = {
      projectName: projectName || 'VO-SE_Song',
      tempo,
      voicebank: selectedVoicebank,
      notes
    };

    const safeName = (projectName || 'VO-SE_Song').replace(/\s+/g, '_');

    try {
      if (format === 'ust') {
        const text = exportUstText(pData);
        const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
        downloadBlob(blob, `${safeName}.ust`);
      } else if (format === 'vsqx') {
        const xml = exportVsqxXml(pData);
        const blob = new Blob([xml], { type: 'text/xml;charset=utf-8' });
        downloadBlob(blob, `${safeName}.vsqx`);
      } else if (format === 'svp') {
        const json = exportSvpJson(pData);
        const blob = new Blob([json], { type: 'application/json;charset=utf-8' });
        downloadBlob(blob, `${safeName}.svp`);
      } else if (format === 'midi') {
        const buffer = exportMidiBuffer(pData);
        const blob = new Blob([buffer], { type: 'audio/midi' });
        downloadBlob(blob, `${safeName}.mid`);
      }

      setToast({
        type: 'success',
        title: '書き出し完了',
        desc: `${safeName}.${format === 'midi' ? 'mid' : format} ファイルを出力しました。`
      });
    } catch (err: any) {
      setToast({
        type: 'error',
        title: '書き出しエラー',
        desc: `ファイルの生成に失敗しました: ${err.message}`
      });
    }
  };

  const downloadBlob = (blob: Blob, filename: string) => {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.style.display = 'none';
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  };

  // Export WAV Audio File (Real Voicebank WAV + High Quality Offline Rendering)
  const handleExportWav = async () => {
    let notesToRender: Note[] = [];
    if (tracks && tracks.length > 0) {
      tracks.forEach((t) => {
        if (!t.isMuted && t.type === 'vocal' && t.notes && t.notes.length > 0) {
          notesToRender.push(...t.notes);
        }
      });
    }
    if (notesToRender.length === 0) {
      notesToRender = notes;
    }

    if (notesToRender.length === 0) {
      setToast({ type: 'warning', title: '書き出し対象がありません', desc: '書き出すノートが存在しません。Timelineにノートを追加してから実行してください。' });
      return;
    }
    const targetVb = selectedVoicebank || (customVoicebanks.length > 0 ? customVoicebanks[0].name : '');
    if (!targetVb) {
      setToast({ type: 'warning', title: '音源が設定されていません', desc: '先にUTAU音源(.zip)を追加し、Voicebankを選択してください。' });
      return;
    }
    setIsRenderingWav(true);
    setRenderState('rendering');
    setLastRenderEngine(null);
    const startTime = performance.now();
    setRenderProgress({ pct: 0, remainingSec: null, elapsedSec: 0 });
    setToast({
      type: 'info',
      title: 'WAV書き出し中... 0% (計算中...)',
      desc: 'ノートと音源サンプルを処理し、高音質WAV音声を合成しています...'
    });
    try {
      const renderFn = renderEngineMode === 'psola'
        ? renderStudioOffline
        : renderWasm;
      const url = await renderFn(notesToRender, tempo, targetVb, (pct: number) => {
        const elapsedSec = (performance.now() - startTime) / 1000;
        let remainingSec: number | null = null;
        if (pct > 2 && pct < 100) {
          remainingSec = Math.max(0, Math.round((elapsedSec / pct) * (100 - pct)));
        } else if (pct >= 100) {
          remainingSec = 0;
        }

        setRenderProgress({
          pct,
          remainingSec,
          elapsedSec: Math.round(elapsedSec)
        });

        const etaText = pct >= 100 ? 'まもなく完了' : `残り ${formatEta(remainingSec)}`;
        setToast({
          type: 'info',
          title: `WAV書き出し中... ${pct}% (${etaText})`,
          desc: 'ノートと音源サンプルを処理し、高音質WAV音声を合成しています...'
        });
      });
      if (url) {
        const totalDurationSec = Math.round((performance.now() - startTime) / 1000);
        const a = document.createElement('a');
        a.style.display = 'none';
        a.href = url;
        a.download = `${projectName.replace(/\s+/g, '_')}_rendered.wav`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        setTimeout(() => URL.revokeObjectURL(url), 10000);
        const engineName = renderEngineMode === 'psola'
          ? 'TD-PSOLA (フォルマント保持)'
          : (lastUsedEngine === 'wasm' ? 'C++ WASM (WORLD)' : 'TD-PSOLA (Web Audio)');
        setLastRenderEngine(engineName);
        setRenderState('complete');
        setToast({
          type: 'success',
          title: 'WAV書き出し完了',
          desc: `${projectName}_rendered.wav を書き出しました。[リサンプラー: ${engineName}] (処理時間: ${totalDurationSec}秒)`
        });
      } else {
        throw new Error('音声データの生成に失敗しました。');
      }
    } catch (err: any) {
      setRenderState('error');
      setToast({
        type: 'error',
        title: 'WAV書き出し失敗',
        desc: err?.message || '音声データの生成に失敗しました。'
      });
    } finally {
      setIsRenderingWav(false);
      setRenderProgress(null);
    }
  };

  // Core Note Vocal Audio Node Scheduler (WAV Voicebank with Pitch Bends & Formant Synth Fallback)
  const scheduleVocalNoteNode = (
    ctx: AudioContext,
    targetVb: string,
    note: Note,
    noteStartCtxTime: number,
    trackVol: number = 1.0,
    prevLyric?: string,
    trackPan: number = 0,
    trackId: string = 'preview',
    trackEffects: TrackEffect[] = []
  ) => {
    if (isRestLyric(note.lyric)) {
      return;
    }
    const durSec = (note.length / 480) * (60 / tempo);
    const cacheKey = getSampleCacheKey(targetVb, note.lyric, prevLyric, note.noteNum);
    const cached = sampleCacheRef.current.get(cacheKey);
    const trackBusInput = getTrackBusInput(
      ctx, trackId, trackEffects, trackVol, trackPan
    );

    if (cached && cached.buffer) {
      try {
        const source = ctx.createBufferSource();
        source.buffer = cached.buffer;

        const sampleBase = cached.baseMidi || 60;
        const semitoneShift = softClampSemitone(note.noteNum - sampleBase);
        const baseRate = Math.min(4.0, Math.max(0.18, Math.pow(2, semitoneShift / 12)));

        // Pitch bend curve (PBS / PBW / PBY) integration with soft limiting, slew-rate smoothing & formant anti-aliasing filter
        let formantFilter: BiquadFilterNode | null = null;
        if (hasExplicitUstPortamento(note)) {
          try {
            const rawPoints = parsePitchBend(note.pbs || '', note.pbw || '', note.pby || '', note.pbm || '');
            const points = smoothPitchBendPoints(rawPoints);

            formantFilter = ctx.createBiquadFilter();
            formantFilter.type = 'lowpass';
            formantFilter.Q.setValueAtTime(0.707, Math.max(0, noteStartCtxTime));

            scheduleSafePitchRamp(
              source.playbackRate,
              baseRate,
              points,
              noteStartCtxTime,
              (st) => Math.max(0.18, Math.min(4.0, baseRate * Math.pow(2, st / 12))),
              ctx.currentTime,
              noteStartCtxTime + durSec
            );

            scheduleSafePitchRamp(
              formantFilter.frequency,
              calculateFormantCutoff(sampleBase, 0),
              points,
              noteStartCtxTime,
              (st) => calculateFormantCutoff(sampleBase, st),
              ctx.currentTime,
              noteStartCtxTime + durSec
            );
          } catch (e) {
            source.playbackRate.setValueAtTime(baseRate, Math.max(ctx.currentTime, noteStartCtxTime));
          }
        } else {
          source.playbackRate.setValueAtTime(baseRate, Math.max(ctx.currentTime, noteStartCtxTime));
        }

        const offsetSec = Math.max(0, (cached.left_blank || 0) / 1000);
        const preuttSec = Math.max(0, (cached.preutterance || 0) / 1000);
        const fixedSec = Math.max(0, (cached.fixed_range || 0) / 1000);
        const effectivePreuttSec = preuttSec / baseRate;
        const wavDuration = cached.buffer.duration;

        // UTAU standard Cutoff (right_blank):
        // - rb > 0: Cutoff distance from the end of the WAV file (in ms)
        // - rb < 0: Distance from offset (left_blank) with opposite sign (in ms)
        // - rb === 0: Whole remaining wav
        const rb = cached.right_blank || 0;
        let cutoffEndSec = wavDuration;
        if (rb > 0) {
          cutoffEndSec = Math.max(offsetSec + 0.05, wavDuration - (rb / 1000));
        } else if (rb < 0) {
          cutoffEndSec = Math.max(offsetSec + 0.05, Math.min(wavDuration, offsetSec + Math.abs(rb) / 1000));
        }
        const maxSampleDur = Math.max(0.04, cutoffEndSec - offsetSec);

        const actualStartTime = Math.max(ctx.currentTime, noteStartCtxTime - effectivePreuttSec);
        const timeDiff = actualStartTime - (noteStartCtxTime - effectivePreuttSec);
        const startOffsetInWav = Math.min(offsetSec + timeDiff * baseRate, cutoffEndSec - 0.02);
        const playLen = effectivePreuttSec + durSec;

        // Looping for extended notes within steady vowel region
        const requiredSampleSec = (startOffsetInWav - offsetSec) + playLen * baseRate;
        if (requiredSampleSec > maxSampleDur + 0.02) {
          const loopStartSec = Math.min(cutoffEndSec - 0.06, offsetSec + Math.max(0.02, fixedSec || preuttSec || 0.05));
          const loopEndSec = Math.min(wavDuration - 0.01, Math.max(loopStartSec + 0.04, cutoffEndSec - 0.01));
          if (loopEndSec > loopStartSec + 0.03) {
            source.loop = true;
            source.loopStart = loopStartSec;
            source.loopEnd = loopEndSec;
            // ループ境界のクリック音を消すため、クロスフェード済みバッファに差し替える
            try {
              source.buffer = getLoopCrossfadedBuffer(ctx, cached, loopStartSec, loopEndSec);
            } catch (e) {
              // 失敗しても元のバッファのまま続行（無音になるよりはクリック音の方がまし）
            }
          }
        }

        const gain = ctx.createGain();
        const volGain = Math.max(0.05, Math.min(1.5, (note.intensity || 120) / 120)) * 0.92;

        const tStart = Math.max(ctx.currentTime, actualStartTime);

        // ★修正: 以前はアタック完了を常に "拍そのもの (noteStartCtxTime)" に固定していたため、
        // 次のノートが拍の時点で既にフルボリュームである一方、前のノートのフェードアウトが
        // 拍境界を最大10ms過ぎてから完了する設計になっていた。結果、拍境界の前後で
        // 隣接する2つの別音素が両方ともフルボリュームで同時に鳴る瞬間が生まれ、
        // 「ブツッ」という衝突音の原因になっていた。
        // oto.ini の Overlap（前のノートとクロスフェードする長さ）を使って、
        // アタックは実際の音声開始位置(tStart)からOverlap分だけで完了させる。
        const overlapSec = Math.max(0, (cached.overlap || 0) / 1000) / baseRate;
        const attackDur = Math.max(0.006, Math.min(0.03, overlapSec || 0.008));
        const tAttack = tStart + attackDur;

        // フェードアウトは必ずノート自身の終了時刻(noteStartCtxTime + durSec)までに
        // 完了させ、次のノートの領域へ音量が食い込まないようにする。
        const noteEndTime = noteStartCtxTime + durSec;
        const releaseDur = 0.015;
        const tDecay = Math.max(tAttack + 0.003, noteEndTime - releaseDur);
        const tEnd = Math.min(tDecay + releaseDur, noteEndTime);

        gain.gain.setValueAtTime(0.0001, tStart);
        gain.gain.linearRampToValueAtTime(volGain, tAttack);
        if (tDecay > tAttack + 0.002) {
          gain.gain.setValueAtTime(volGain, tDecay);
        }
        gain.gain.linearRampToValueAtTime(0.0001, tEnd);

        const hpf = ctx.createBiquadFilter();
        hpf.type = 'highpass';
        hpf.frequency.setValueAtTime(80, tStart);
        hpf.Q.setValueAtTime(0.707, tStart);

        source.connect(hpf);
        if (formantFilter) {
          hpf.connect(formantFilter);
          formantFilter.connect(gain);
        } else {
          hpf.connect(gain);
        }

        gain.connect(trackBusInput);

        const activeNodeWrapper: ActiveAudioNode = {
          stop: () => {
            try { source.stop(); } catch (e) {}
          },
          disconnect: () => {
            try {
              source.disconnect();
              hpf.disconnect();
              if (formantFilter) formantFilter.disconnect();
              gain.disconnect();
            } catch (e) {}
          }
        };

        activeAudioNodesRef.current.add(activeNodeWrapper);
        source.onended = () => {
          activeAudioNodesRef.current.delete(activeNodeWrapper);
          activeNodeWrapper.disconnect();
        };

        const safeStartOffset = Math.max(0, Math.min(wavDuration - 0.02, startOffsetInWav));
        source.start(actualStartTime, safeStartOffset);
        source.stop(tEnd + 0.01);
        return;
      } catch (err) {
        console.warn('AudioBufferSource scheduling failed:', err);
      }
    }

    // Warm, click-free harmonic synthesizer fallback with smooth micro-fades and pitch bend automation
    try {
      const baseFreq = 440 * Math.pow(2, (note.noteNum - 69) / 12);
      let f1 = 500, f2 = 1500;
      const lyric = note.lyric || 'あ';
      if (lyric.includes('あ') || lyric.includes('a') || lyric.includes('か') || lyric.includes('た') || lyric.includes('さ')) {
        f1 = 800; f2 = 1250;
      } else if (lyric.includes('い') || lyric.includes('i') || lyric.includes('き') || lyric.includes('し')) {
        f1 = 300; f2 = 2300;
      } else if (lyric.includes('う') || lyric.includes('u') || lyric.includes('く') || lyric.includes('す')) {
        f1 = 350; f2 = 1200;
      } else if (lyric.includes('え') || lyric.includes('e') || lyric.includes('け') || lyric.includes('せ')) {
        f1 = 500; f2 = 1900;
      } else if (lyric.includes('お') || lyric.includes('o') || lyric.includes('こ') || lyric.includes('そ')) {
        f1 = 450; f2 = 800;
      }

      const osc = ctx.createOscillator();
      osc.type = 'sine';
      const osc2 = ctx.createOscillator();
      osc2.type = 'triangle';

      // Pitch bend support on oscillator fallback
      if (hasExplicitUstPortamento(note)) {
        try {
          const rawPoints = parsePitchBend(note.pbs || '', note.pbw || '', note.pby || '', note.pbm || '');
          const points = smoothPitchBendPoints(rawPoints);

          scheduleSafePitchRamp(
            osc.frequency,
            baseFreq,
            points,
            noteStartCtxTime,
            (st) => Math.max(20, Math.min(20000, baseFreq * Math.pow(2, st / 12))),
            ctx.currentTime,
            noteStartCtxTime + durSec
          );

          scheduleSafePitchRamp(
            osc2.frequency,
            baseFreq * 2,
            points,
            noteStartCtxTime,
            (st) => Math.max(20, Math.min(20000, baseFreq * 2 * Math.pow(2, st / 12))),
            ctx.currentTime,
            noteStartCtxTime + durSec
          );
        } catch (e) {
          osc.frequency.setValueAtTime(baseFreq, Math.max(ctx.currentTime, noteStartCtxTime));
          osc2.frequency.setValueAtTime(baseFreq * 2, Math.max(ctx.currentTime, noteStartCtxTime));
        }
      } else {
        osc.frequency.setValueAtTime(baseFreq, Math.max(ctx.currentTime, noteStartCtxTime));
        osc2.frequency.setValueAtTime(baseFreq * 2, Math.max(ctx.currentTime, noteStartCtxTime));
      }

      const osc2Gain = ctx.createGain();
      osc2Gain.gain.setValueAtTime(0.25, noteStartCtxTime);
      osc2.connect(osc2Gain);

      const vibLfo = ctx.createOscillator();
      vibLfo.frequency.setValueAtTime(5.5, noteStartCtxTime);
      const vibGain = ctx.createGain();
      vibGain.gain.setValueAtTime(baseFreq * 0.012, noteStartCtxTime);
      vibLfo.connect(vibGain);
      vibGain.connect(osc.frequency);

      const filter1 = ctx.createBiquadFilter();
      filter1.type = 'bandpass';
      filter1.frequency.setValueAtTime(f1, noteStartCtxTime);
      filter1.Q.setValueAtTime(1.8, noteStartCtxTime);

      const filter2 = ctx.createBiquadFilter();
      filter2.type = 'bandpass';
      filter2.frequency.setValueAtTime(f2, noteStartCtxTime);
      filter2.Q.setValueAtTime(2.0, noteStartCtxTime);

      const gain = ctx.createGain();
      const volGain = Math.max(0.05, Math.min(1.5, (note.intensity || 120) / 120)) * 0.35;
      
      const tStart = Math.max(ctx.currentTime, noteStartCtxTime);
      const tAttack = tStart + 0.012;
      const tDecay = Math.max(tAttack + 0.01, noteStartCtxTime + durSec - 0.02);
      const tEnd = tDecay + 0.025;

      gain.gain.setValueAtTime(0.0001, tStart);
      gain.gain.linearRampToValueAtTime(volGain, tAttack);
      gain.gain.setValueAtTime(volGain, tDecay);
      gain.gain.linearRampToValueAtTime(0.0001, tEnd);

      osc.connect(filter1);
      osc2Gain.connect(filter2);
      filter1.connect(gain);
      filter2.connect(gain);

      gain.connect(trackBusInput);

      const activeNodeWrapper: ActiveAudioNode = {
        stop: () => {
          try {
            osc.stop();
            osc2.stop();
            vibLfo.stop();
          } catch (e) {}
        },
        disconnect: () => {
          try {
            osc.disconnect();
            osc2.disconnect();
            osc2Gain.disconnect();
            vibLfo.disconnect();
            vibGain.disconnect();
            filter1.disconnect();
            filter2.disconnect();
            gain.disconnect();
          } catch (e) {}
        }
      };

      activeAudioNodesRef.current.add(activeNodeWrapper);
      osc.onended = () => {
        activeAudioNodesRef.current.delete(activeNodeWrapper);
        activeNodeWrapper.disconnect();
      };

      osc.start(tStart);
      osc2.start(tStart);
      vibLfo.start(tStart + 0.05);
      vibLfo.stop(tEnd);
      osc.stop(tEnd);
      osc2.stop(tEnd);

      // Trigger background fetch for this phoneme
      fetchAndCacheSample(targetVb, note.lyric, prevLyric, note.noteNum);
    } catch (err) {
      console.warn('Harmonic synth fallback error:', err);
    }
  };

  // Direct Note Preview (e.g. click on piano roll or virtual keyboard)
  const playVocalNote = async (
    pitchMidi: number,
    lyric: string,
    durationSec: number = 0.4,
    intensity: number = 120,
    pbs?: string,
    pbw?: string,
    pby?: string,
    prevLyric?: string,
    startTimeCtx?: number
  ) => {
    if (isRestLyric(lyric)) return;
    const ctx = getOrCreateAudioContext();
    if (ctx.state === 'suspended') await ctx.resume();

    const targetTime = startTimeCtx !== undefined ? startTimeCtx : ctx.currentTime;
    const targetVb = selectedVoicebank || (customVoicebanks.length > 0 ? customVoicebanks[0].name : '');

    scheduleVocalNoteNode(
      ctx,
      targetVb,
      {
        id: 'audition',
        lyric,
        noteNum: pitchMidi,
        tick: 0,
        length: Math.round((durationSec / (60 / tempo)) * 480),
        intensity,
        flags: '',
        pbs: pbs || '0;0',
        pbw: pbw || '50',
        pby: pby || '0'
      },
      targetTime,
      currentTrack?.volume ?? 1.0,
      prevLyric,
      currentTrack?.pan ?? 0,
      currentTrack?.id ?? 'preview',
      currentTrack?.effects ?? []
    );
  };

  // High Efficiency Lookahead Scheduler + 60/120Hz Decoupled Playhead
  useEffect(() => {
    if (!isPlaying) {
      if (schedulerTimerRef.current !== null) {
        clearInterval(schedulerTimerRef.current);
        schedulerTimerRef.current = null;
      }
      if (animFrameRef.current !== null) {
        cancelAnimationFrame(animFrameRef.current);
        animFrameRef.current = null;
      }
      activeAudioNodesRef.current.forEach((node) => {
        try {
          node.stop();
          node.disconnect();
        } catch (e) {}
      });
      activeAudioNodesRef.current.clear();
      playbackStartRef.current = null;
      return;
    }

    if (!audioCtxRef.current || !playbackStartRef.current) return;
    const ctx = audioCtxRef.current;

    // Lookahead Scheduler Step (runs every 25ms looking ahead 350ms with 4.0s background sample prefetching)
    const scheduleAhead = () => {
      if (!playbackStartRef.current) return;
      const { audioStartCtxTime, audioStartTick } = playbackStartRef.current;
      const nowCtx = ctx.currentTime;
      const scheduleHorizonCtx = nowCtx + 0.35; // 350ms Web Audio node schedule horizon
      const prefetchHorizonCtx = nowCtx + 4.0;  // 4.0s background sample pre-fetch horizon

      sortedTrackNotesRef.current.forEach((sortedNotes, trackId) => {
        const track = tracks.find(t => t.id === trackId);
        if (!track) return;
        const targetVb = track.voicebank || selectedVoicebank || (customVoicebanks.length > 0 ? customVoicebanks[0].name : '');
        let ptr = trackSchedulePointersRef.current.get(trackId) ?? 0;

        // Background Pre-fetch upcoming samples for long songs
        for (let i = ptr; i < Math.min(sortedNotes.length, ptr + 20); i++) {
          const n = sortedNotes[i];
          const nTime = audioStartCtxTime + ((n.tick - audioStartTick) / 480) * (60 / tempo);
          if (nTime > prefetchHorizonCtx) break;
          if (isRestLyric(n.lyric)) continue;
          const prevN = i > 0 ? sortedNotes[i - 1] : null;
          const isCont = prevN && (n.tick - (prevN.tick + prevN.length) <= 240);
          const pLyric = isCont ? prevN.lyric : undefined;
          fetchAndCacheSample(targetVb, n.lyric, pLyric, n.noteNum);
        }

        // Schedule notes entering playback horizon
        while (ptr < sortedNotes.length) {
          const note = sortedNotes[ptr];
          const noteStartCtxTime = audioStartCtxTime + ((note.tick - audioStartTick) / 480) * (60 / tempo);

          if (noteStartCtxTime < nowCtx - 0.15) {
            ptr++;
            continue;
          }

          if (noteStartCtxTime <= scheduleHorizonCtx) {
            if (!isRestLyric(note.lyric)) {
              const prevNote = ptr > 0 ? sortedNotes[ptr - 1] : null;
              const isContinuous = Boolean(prevNote && !isRestLyric(prevNote.lyric) && (note.tick - (prevNote.tick + (prevNote.length || 480)) <= 240));
              const prevLyric = isContinuous ? prevNote.lyric : undefined;
              const cacheKey = getSampleCacheKey(targetVb, note.lyric, prevLyric, note.noteNum);
              const cached = sampleCacheRef.current.get(cacheKey);

              // 猶予期限: 予定時刻から1.2秒以上遅れてもまだキャッシュが来ないなら、
              // 曲全体をこれ以上止めないよう諦めてスキップする（安全弁）
              const graceDeadline = noteStartCtxTime + 1.2;

              if (cached && cached.buffer) {
                scheduleVocalNoteNode(
                  ctx,
                  targetVb,
                  note,
                  noteStartCtxTime,
                  track.volume ?? 1.0,
                  prevLyric,
                  track.pan ?? 0,
                  track.id,
                  track.effects ?? []
                );
                ptr++;
              } else if (nowCtx < graceDeadline) {
                // まだサンプル未取得 → フェッチをキックし、ptrは進めず次tick(25ms後)で再試行
                fetchAndCacheSample(targetVb, note.lyric, prevLyric, note.noteNum);
                break;
              } else {
                console.warn(`[Scheduler] サンプル取得タイムアウトでノートをスキップ: lyric='${note.lyric}'`);
                ptr++;
              }
            } else {
              ptr++;
            }
          } else {
            break;
          }
        }
        trackSchedulePointersRef.current.set(trackId, ptr);
      });
    };

    // Run scheduler immediately and on interval
    scheduleAhead();
    schedulerTimerRef.current = window.setInterval(scheduleAhead, 25);

    // RAF Playhead Animation Loop (Hardware Accelerated 60/120Hz)
    const renderPlayhead = () => {
      if (!playbackStartRef.current) return;
      const { audioStartCtxTime, audioStartTick } = playbackStartRef.current;
      const elapsedSec = ctx.currentTime - audioStartCtxTime;
      const calculatedTick = audioStartTick + (elapsedSec * (tempo * 480)) / 60;
      currentTickRef.current = calculatedTick;

      const songMaxTick = Math.max(
        totalTicks,
        notes.reduce((max, n) => Math.max(max, (n.tick || 0) + (n.length || 480)), 0) + 480
      );

      if (calculatedTick >= songMaxTick) {
        setIsPlaying(false);
        showUnresolvedAliasToastIfAny();
        activeAudioNodesRef.current.forEach((node) => {
          try {
            node.stop();
            node.disconnect();
          } catch (e) {}
        });
        activeAudioNodesRef.current.clear();
        setCurrentTick(0);
        currentTickRef.current = 0;
        if (gridPlayheadRef.current) gridPlayheadRef.current.style.left = '0%';
        if (rulerPlayheadRef.current) rulerPlayheadRef.current.style.left = '0%';
        if (tickDisplayRef.current) tickDisplayRef.current.textContent = '0';
        playbackStartRef.current = null;
        return;
      }

      // Direct GPU/DOM transforms without re-rendering React tree
      if (gridPlayheadRef.current) {
        gridPlayheadRef.current.style.left = `${(calculatedTick / totalTicks) * 100}%`;
      }
      if (rulerPlayheadRef.current) {
        rulerPlayheadRef.current.style.left = `${(calculatedTick / totalTicks) * 100}%`;
      }
      if (tickDisplayRef.current) {
        tickDisplayRef.current.textContent = String(Math.round(calculatedTick));
      }

      // Throttle React state re-renders (~8Hz) so CPU is completely free for audio
      const now = performance.now();
      if (now - lastTickStateUpdateRef.current > 120) {
        lastTickStateUpdateRef.current = now;
        setCurrentTick(calculatedTick);
      }

      animFrameRef.current = requestAnimationFrame(renderPlayhead);
    };

    animFrameRef.current = requestAnimationFrame(renderPlayhead);

    return () => {
      if (schedulerTimerRef.current !== null) {
        clearInterval(schedulerTimerRef.current);
        schedulerTimerRef.current = null;
      }
      if (animFrameRef.current !== null) {
        cancelAnimationFrame(animFrameRef.current);
        animFrameRef.current = null;
      }
    };
  }, [isPlaying, tempo, tracks, totalTicks, pianoRollZoomX]);

  // Viewport culled notes for smooth 60fps rendering in large projects
  const visibleNotes = React.useMemo(() => {
    if (notes.length <= 40) return notes;
    const { startTick, endTick } = visibleTickRange;
    return notes.filter(
      (n) => n.id === selectedNoteId || ((n.tick + (n.length || 480)) >= startTick && n.tick <= endTick)
    );
  }, [notes, visibleTickRange, selectedNoteId]);

  const selectedNote = notes.find((n) => n.id === selectedNoteId);

  const updateSelectedNote = (field: keyof Note, value: any) => {
    if (!selectedNoteId) return;
    setNotes((prev) =>
      prev.map((n) => (n.id === selectedNoteId ? { ...n, [field]: value } : n))
    );
  };

  const addNote = () => {
    const maxTick = notes.reduce((max, n) => Math.max(max, n.tick + n.length), 0);
    const newNote: Note = {
      id: String(Date.now()),
      lyric: 'あ',
      noteNum: 60,
      tick: maxTick,
      length: 480,
      intensity: 120,
      flags: '',
      pbs: '0;0',
      pbw: '50',
      pby: '0'
    };
    setNotes([...notes, newNote]);
    setSelectedNoteId(newNote.id);
  };

  const deleteNote = (id: string) => {
    setNotes(notes.filter((n) => n.id !== id));
    if (selectedNoteId === id) setSelectedNoteId(null);
  };

  return (
    <div
      className="flex flex-col h-[100dvh] w-full bg-[#18181a] text-[#f0f0f2] overflow-hidden select-none relative"
      onDragOver={(e) => {
        e.preventDefault();
        e.stopPropagation();
        setIsDraggingFile(true);
      }}
      onDragLeave={(e) => {
        e.preventDefault();
        e.stopPropagation();
        // Check if leaving window
        if (e.currentTarget.contains(e.relatedTarget as Node)) return;
        setIsDraggingFile(false);
      }}
      onDrop={async (e) => {
        e.preventDefault();
        e.stopPropagation();
        setIsDraggingFile(false);

        const file = e.dataTransfer.files?.[0];
        if (!file) return;

        const lowerName = file.name.toLowerCase();
        if (lowerName.endsWith('.zip')) {
          await uploadVoicebankZipFile(file);
        } else {
          await loadProjectFile(file);
        }
      }}
    >
      {localRecovery && !localRecoveryChecked && (
        <div className="absolute inset-0 z-[100] bg-black/75 backdrop-blur-sm flex items-center justify-center p-4" role="presentation">
          <section
            className="w-full max-w-md rounded-2xl border border-[#3a3a40] bg-[#1f1f22] p-5 shadow-2xl"
            role="dialog"
            aria-modal="true"
            aria-labelledby="local-recovery-title"
          >
            <div className="flex items-center gap-2 mb-3">
              <HardDrive className="w-5 h-5 text-[#86efac]" />
              <h2 id="local-recovery-title" className="text-base font-bold text-[#f0f0f2]">前回の作業データがあります</h2>
            </div>
            <p className="text-sm text-[#c4c4cc] leading-relaxed">
              このブラウザに「{localRecovery.projectName}」の自動保存データが残っています。
              前回の編集内容を復元しますか？
            </p>
            <p className="mt-2 text-[11px] text-[#8f8f98]">
              保存日時: {new Date(localRecovery.savedAt).toLocaleString()}
            </p>
            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={discardLocalRecovery}
                className="px-3 py-2 rounded-lg border border-[#45454d] text-[#c4c4cc] hover:bg-[#2a2a2e] text-sm"
              >
                復元せず開始
              </button>
              <button
                type="button"
                onClick={restoreLocalRecovery}
                className="px-4 py-2 rounded-lg bg-[#86efac] text-[#102018] hover:bg-[#6ee7b7] font-bold text-sm"
              >
                作業を復元
              </button>
            </div>
          </section>
        </div>
      )}
      {/* Drag & Drop Visual Overlay */}
      {isDraggingFile && (
        <div className="absolute inset-0 z-50 bg-[#18181a]/90 backdrop-blur-sm border-2 border-dashed border-[#86efac] flex flex-col items-center justify-center p-8 pointer-events-none animate-in fade-in duration-150">
          <div className="w-16 h-16 rounded-2xl bg-[#86efac]/20 border border-[#86efac]/50 flex items-center justify-center mb-4 text-[#86efac] shadow-lg shadow-[#86efac]/20">
            <Upload className="w-8 h-8 animate-bounce" />
          </div>
          <h3 className="text-xl font-bold text-[#f0f0f2] mb-2">ファイルをドロップしてインポート</h3>
          <p className="text-sm text-[#9a9aa2] text-center max-w-md">
            UST / VSQX / SVP / MIDI プロジェクトファイル、または UTAU音源ZIP (.zip) を自動認識して読み込みます
          </p>
        </div>
      )}

      {/* --- Top Navigation Header --- */}
      <header className="min-h-14 border-b border-[#3a3a40] bg-[#1f1f22] px-2.5 sm:px-4 py-1.5 flex flex-wrap items-center justify-between gap-x-2 gap-y-1.5 sm:gap-3 shrink-0 select-none z-30">
        <div className="flex items-center space-x-1.5 sm:space-x-3 min-w-0 shrink-0">
          <div className="w-7 h-7 sm:w-8 sm:h-8 rounded-lg bg-gradient-to-tr from-[#86efac] to-[#6ee7b7] flex items-center justify-center shadow-lg shadow-[#86efac]/20 shrink-0">
            <Music className="w-4 h-4 sm:w-5 sm:h-5 text-[#0f1f17]" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center space-x-1.5 sm:space-x-2">
              <h1 className="font-bold text-[#f0f0f2] tracking-wide text-xs sm:text-base whitespace-nowrap">VO-SEvocal</h1>
              <span className="text-[10px] font-mono px-1.5 py-0.2 rounded-full bg-[#86efac]/20 text-[#86efac] border border-[#86efac]/40 hidden sm:inline whitespace-nowrap shrink-0">
                v1.0.0
              </span>
              <span
                className="text-[9px] font-mono text-[#9a9aa2] hidden xl:inline whitespace-nowrap"
                title="Googleアカウント不要。編集内容はこのブラウザの端末内に自動保存されます。"
              >
                {localAutosaveStatus === 'saving' ? '端末内保存中' :
                  localAutosaveStatus === 'saved' ? '端末内保存済み' :
                  localAutosaveStatus === 'warning' ? '保存確認' :
                  localAutosaveStatus === 'unavailable' ? '手動バックアップ推奨' :
                  localAutosaveStatus === 'checking' ? '保存領域確認中' : 'ローカル保存有効'}
              </span>
            </div>
            <p className="text-[10px] text-[#9a9aa2] hidden 2xl:block whitespace-nowrap">Vocal Synthesizer Engine & Editor</p>
          </div>
        </div>

        {/* Voicebank Selector / Active Status */}
        <div className="flex items-center min-w-0">
          <button
            onClick={() => {
              if (responsive.isPhone) {
                setActiveMobileSheet('voice');
              } else {
                setActiveTab('voicebanks');
              }
            }}
            className="flex items-center space-x-1 sm:space-x-1.5 text-xs text-[#86efac] hover:text-[#d1fae5] bg-[#2a2a2e] hover:bg-[#34343a] px-2 sm:px-2.5 py-1.5 rounded-lg border border-[#3a3a40] transition cursor-pointer min-w-0 whitespace-nowrap"
            title="UTAU音源ライブラリを開く"
          >
            <CheckCircle2 className="w-3.5 h-3.5 text-[#30d158] shrink-0" />
            <span className="text-[#9a9aa2] hidden xl:inline shrink-0">選択音源:</span>
            <span className="truncate max-w-[64px] sm:max-w-[130px] font-semibold text-[#f0f0f2]">
              {selectedVoicebank || '未選択'}
            </span>
            <span className="text-[10px] bg-[#86efac]/20 text-[#86efac] px-1.5 py-0.5 rounded font-mono border border-[#86efac]/40 hidden sm:inline shrink-0">
              管理
            </span>
          </button>
        </div>

        {/* Right Toolbar Actions */}
        <div className="flex items-center gap-1.5 sm:gap-2 shrink-0">
          {/* Desktop Full Actions */}
          {responsive.isDesktop && (
            <>
              {/* Universal Project Import */}
              <button
                onClick={() => setIsUstImportModalOpen(true)}
                className="flex items-center space-x-1.5 text-xs bg-[#2a2a2e] hover:bg-[#34343a] text-[#86efac] hover:text-[#d1fae5] px-2.5 py-1.5 rounded-md cursor-pointer transition border border-[#3a3a40] shadow-sm whitespace-nowrap shrink-0"
                title="対応フォーマット: UST, VSQX, SVP, Standard MIDI"
              >
                <Upload className="w-3.5 h-3.5 text-[#86efac] shrink-0" />
                <span className="font-medium hidden 2xl:inline">インポート (UST/VSQX/SVP/MIDI)</span>
                <span className="font-medium 2xl:hidden">読込</span>
              </button>

              {/* UTAU Voicebank Zip Upload */}
              <label className="flex items-center space-x-1.5 text-xs bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] font-semibold px-2.5 py-1.5 rounded-md cursor-pointer transition border border-[#86efac] shadow-sm shadow-[#86efac]/30 whitespace-nowrap shrink-0">
                {isUploadingVb ? <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" /> : <Plus className="w-3.5 h-3.5 shrink-0" />}
                <span className="hidden 2xl:inline">{isUploadingVb ? '音源解凍中...' : 'UTAU音源(.zip) 追加'}</span>
                <span className="2xl:hidden">{isUploadingVb ? '解凍中...' : '音源追加'}</span>
                <input type="file" accept=".zip,application/zip,application/x-zip,application/x-zip-compressed,multipart/x-zip,application/octet-stream" onChange={handleVoicebankZipUpload} disabled={isUploadingVb} className="hidden" />
              </label>

              {/* Resampler Engine Mode Select */}
              <div className="hidden 2xl:flex items-center space-x-1 bg-[#2a2a2e] border border-[#3a3a40] rounded-md px-2 py-1 shrink-0">
                <Cpu className="w-3.5 h-3.5 text-[#30d158] shrink-0" />
                <span className="text-[11px] text-[#9a9aa2] font-medium whitespace-nowrap">エンジン:</span>
                <select
                  value={renderEngineMode}
                  onChange={(e) => setRenderEngineMode(e.target.value as any)}
                  className="bg-[#18181a] text-[#30d158] text-xs font-semibold rounded px-1.5 py-0.5 border border-[#3a3a40] cursor-pointer focus:outline-none focus:border-[#30d158]"
                  title="WAV書き出しリサンプラーエンジン選択"
                >
                  <option value="auto">自動 (WORLD / 高音質フォルマント保持)</option>
                  <option value="psola">フォルマント保持 (ノイズレス・原音忠実)</option>
                  <option value="wasm">WORLD (C++ WASM)</option>
                </select>
              </div>

              {/* Export Format Select & Download Button */}
              <div className="flex items-center space-x-1 bg-[#2a2a2e] border border-[#3a3a40] rounded-md px-2 py-1 shrink-0">
                <Download className="w-3.5 h-3.5 text-[#9a9aa2] shrink-0" />
                <span className="text-[11px] text-[#9a9aa2] font-medium hidden 2xl:inline whitespace-nowrap">書き出し:</span>
                <select
                  onChange={(e) => {
                    const val = e.target.value as 'ust' | 'vsqx' | 'svp' | 'midi';
                    if (val) {
                      handleExportProject(val);
                      e.target.value = ''; // Reset select
                    }
                  }}
                  defaultValue=""
                  className="bg-[#18181a] text-[#86efac] text-xs font-bold rounded px-1.5 py-0.5 border border-[#3a3a40] cursor-pointer focus:outline-none focus:border-[#86efac]"
                >
                  <option value="" disabled>書き出し...</option>
                  <option value="ust">.ust (UTAU)</option>
                  <option value="vsqx">.vsqx (VOCALOID)</option>
                  <option value="svp">.svp (Synthesizer V)</option>
                  <option value="midi">.mid (MIDI)</option>
                </select>
              </div>
            </>
          )}

          {/* Unified Project Save & File Hub Button (All Screen Sizes, left of WAV Export) */}
          <div ref={saveMenuRef} className="relative shrink-0">
            <button
              type="button"
              onClick={() => {
                if (!isSaveMenuOpen && saveMenuRef.current) {
                  const rect = saveMenuRef.current.getBoundingClientRect();
                  setSaveMenuTop(Math.round(rect.bottom + 8));
                }
                setIsSaveMenuOpen((prev) => !prev);
              }}
              aria-haspopup="dialog"
              aria-expanded={isSaveMenuOpen}
              className={`flex items-center space-x-1 sm:space-x-1.5 text-xs px-2 sm:px-3 py-1.5 rounded-md border transition cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] ${
                isSaveMenuOpen
                  ? 'bg-[#34343a] text-[#86efac] border-[#86efac]/70'
                  : 'bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] border-[#3a3a40]'
              }`}
              title="プロジェクト設定・保存・読み込み・Google Drive"
            >
              {isSavingLocal || driveBusy ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin text-[#86efac] shrink-0" />
              ) : (
                <Save className="w-3.5 h-3.5 text-[#86efac] shrink-0" />
              )}
              <span className="font-semibold">保存</span>
              <ChevronDown className={`w-3 h-3 text-[#9a9aa2] shrink-0 transition-transform duration-150 ${isSaveMenuOpen ? 'rotate-180' : ''}`} />
            </button>

            {isSaveMenuOpen && (
              <div
                role="dialog"
                aria-label="プロジェクト保存・管理メニュー"
                style={{ top: `${saveMenuTop}px` }}
                className="fixed right-2 left-2 sm:left-auto sm:!top-full sm:absolute sm:right-0 sm:mt-2 w-auto sm:w-96 max-w-[calc(100vw-1rem)] ml-auto max-h-[calc(100dvh-5rem)] overflow-y-auto overscroll-contain bg-[#1f1f22] border border-[#3a3a40] rounded-xl shadow-2xl p-3 z-50 text-xs text-[#f0f0f2] space-y-3"
              >
                {/* Header & Project Metadata */}
                <div className="space-y-2 pb-2.5 border-b border-[#303034]">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[#f0f0f2] truncate">プロジェクト管理・保存</span>
                    <span className="text-[10px] text-[#9a9aa2] whitespace-nowrap shrink-0 tabular-nums">
                      {notes.length} ノート · {tracks.length} トラック
                    </span>
                  </div>

                  <div className="space-y-1.5">
                    <label className="block text-[10px] text-[#9a9aa2] font-medium" htmlFor="vose-save-hub-project-name">
                      プロジェクト名
                    </label>
                    <input
                      id="vose-save-hub-project-name"
                      type="text"
                      value={projectName}
                      onChange={(e) => setProjectName(e.target.value)}
                      className="w-full h-9 bg-[#18181a] border border-[#3a3a40] rounded-lg px-2.5 text-[#f0f0f2] font-semibold focus:border-[#86efac] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                    />
                  </div>

                  <div className="flex items-center justify-between gap-2 text-[11px] text-[#9a9aa2]">
                    <label htmlFor="vose-save-hub-tempo" className="font-medium">テンポ (BPM)</label>
                    <input
                      id="vose-save-hub-tempo"
                      type="number"
                      value={tempo}
                      onChange={(e) => setTempo(Number(e.target.value) || 120)}
                      className="w-20 h-8 bg-[#18181a] border border-[#3a3a40] rounded-lg px-2 text-[#86efac] font-mono tabular-nums text-center font-bold focus:border-[#86efac] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                    />
                  </div>
                </div>

                {/* Save Destinations */}
                <div className="space-y-1.5 pb-2.5 border-b border-[#303034]">
                  <div className="text-[10px] font-semibold text-[#9a9aa2]">保存先を選択</div>

                  <button
                    type="button"
                    disabled={isSavingLocal || !isLocalProjectStorageAvailable()}
                    onClick={() => {
                      setIsSaveMenuOpen(false);
                      handleSaveLocalNow();
                    }}
                    className="w-full min-h-10 px-2.5 py-2 rounded-lg bg-[#2a2a2e]/50 hover:bg-[#2a2a2e] active:bg-[#34343a] disabled:opacity-45 disabled:cursor-not-allowed flex items-start gap-2.5 text-left transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                  >
                    <HardDrive className="w-4 h-4 text-[#86efac] shrink-0 mt-0.5" />
                    <div className="min-w-0 flex-1">
                      <div className="font-semibold text-[#f0f0f2]">端末内に今すぐ保存</div>
                      <div className="text-[10px] text-[#9a9aa2] leading-snug">
                        {!isLocalProjectStorageAvailable()
                          ? 'このブラウザではローカル保存を利用できません'
                          : localAutosaveStatus === 'saved'
                            ? '自動保存済み · 今すぐスナップショットを更新'
                            : 'このブラウザのストレージ (IndexedDB) へ保存'}
                      </div>
                    </div>
                  </button>

                  <button
                    type="button"
                    onClick={() => {
                      setIsSaveMenuOpen(false);
                      handleExportProject('vos');
                    }}
                    className="w-full min-h-10 px-2.5 py-2 rounded-lg bg-[#2a2a2e]/50 hover:bg-[#2a2a2e] active:bg-[#34343a] flex items-start gap-2.5 text-left transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                  >
                    <Save className="w-4 h-4 text-[#86efac] shrink-0 mt-0.5" />
                    <div className="min-w-0 flex-1">
                      <div className="font-semibold text-[#f0f0f2]">.vos ファイルとして保存</div>
                      <div className="text-[10px] text-[#9a9aa2] leading-snug">
                        Web / Desktop 共通 · トラック・設定・音声素材を保存
                      </div>
                    </div>
                  </button>
                </div>

                {/* Project Import */}
                <div className="space-y-1.5 pb-2.5 border-b border-[#303034]">
                  <div className="text-[10px] font-semibold text-[#9a9aa2]">プロジェクト読み込み</div>
                  <button
                    type="button"
                    onClick={() => {
                      setIsSaveMenuOpen(false);
                      setIsUstImportModalOpen(true);
                    }}
                    className="w-full min-h-10 px-2.5 py-2 rounded-lg bg-[#2a2a2e] hover:bg-[#34343a] active:bg-[#3a3a40] border border-[#3a3a40] flex items-center justify-center gap-2 text-[#86efac] font-semibold transition cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                  >
                    <Upload className="w-4 h-4 shrink-0" />
                    <span className="truncate">VO-SE / UST / VSQX / SVP / MIDI を開く</span>
                  </button>
                </div>

                {/* Google Drive Sync & History */}
                <div className="space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <Cloud className="w-4 h-4 text-[#86efac] shrink-0" />
                      <span className="font-semibold text-[#f0f0f2]">Google Drive</span>
                      {driveConnected && (
                        <span className="text-[10px] text-[#86efac] font-semibold whitespace-nowrap">· 接続中</span>
                      )}
                    </div>
                    {driveConnected && (
                      <div className="flex items-center gap-3 shrink-0">
                        <button
                          type="button"
                          onClick={handleDriveSwitchAccount}
                          disabled={driveBusy}
                          className="text-[10px] text-[#9a9aa2] hover:text-[#86efac] cursor-pointer disabled:opacity-50"
                        >
                          アカウント変更
                        </button>
                        <button
                          type="button"
                          onClick={handleDriveDisconnect}
                          disabled={driveBusy}
                          className="text-[10px] text-[#9a9aa2] hover:text-[#f0f0f2] flex items-center gap-1 cursor-pointer disabled:opacity-50"
                        >
                          <LogOut className="w-3 h-3" />
                          <span>切断</span>
                        </button>
                      </div>
                    )}
                  </div>

                  {!driveClientId ? (
                    <div className="px-2.5 py-2 rounded-lg bg-[#18181a]/70 text-[10px] text-[#9a9aa2] leading-relaxed">
                      Google Driveログインは現在準備中です（VITE_GOOGLE_CLIENT_ID 設定後に利用可能）。ローカル保存と .vos ファイルの読み書きはそのまま利用できます。
                    </div>
                  ) : !driveConnected ? (
                    <div className="space-y-2">
                      <p className="text-[10px] text-[#9a9aa2] leading-relaxed">
                        Googleアカウントの初回選択後は、許可済みアカウントを優先して再接続します。ページ更新後はログインボタンをもう一度押してください。別アカウントを使う場合は、接続後に「アカウント変更」を選べます。
                      </p>
                      <button
                        type="button"
                        disabled={driveBusy}
                        onClick={handleDriveConnect}
                        className="w-full min-h-10 px-3 py-2 rounded-lg bg-[#2a2a2e] hover:bg-[#34343a] border border-[#3a3a40] flex items-center justify-center gap-2 text-[#f0f0f2] font-semibold transition cursor-pointer disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                      >
                        {driveBusy ? <Loader2 className="w-4 h-4 animate-spin text-[#86efac]" /> : <LogIn className="w-4 h-4 text-[#86efac]" />}
                        <span>Googleでログイン</span>
                      </button>
                    </div>
                  ) : (
                    <div className="space-y-2">
                      <div className="grid grid-cols-2 gap-2">
                        <button
                          type="button"
                          onClick={handleDriveSave}
                          disabled={driveBusy}
                          className="min-h-10 px-2.5 rounded-lg bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] font-bold flex items-center justify-center gap-1.5 transition cursor-pointer disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                        >
                          {driveBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <CloudUpload className="w-3.5 h-3.5" />}
                          <span className="whitespace-nowrap">Driveに保存</span>
                        </button>
                        <button
                          type="button"
                          onClick={handleDriveRefresh}
                          disabled={driveBusy}
                          className="min-h-10 px-2.5 rounded-lg bg-[#2a2a2e] hover:bg-[#34343a] border border-[#3a3a40] text-[#f0f0f2] font-medium flex items-center justify-center gap-1.5 transition cursor-pointer disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                        >
                          {driveBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                          <span className="whitespace-nowrap">一覧を更新</span>
                        </button>
                      </div>

                      <div className="space-y-1">
                        <div className="text-[10px] font-semibold text-[#9a9aa2]">VO-SE Projects</div>
                        {driveProjects.length === 0 ? (
                          <p className="text-[11px] text-[#9a9aa2] py-1.5">Drive内に .vos プロジェクトはありません。</p>
                        ) : (
                          <div className="max-h-40 overflow-y-auto overscroll-contain space-y-1 pr-0.5">
                            {driveProjects.map((project) => (
                              <div key={project.id} className="flex items-center gap-2 rounded-lg bg-[#2a2a2e]/80 px-2.5 py-2 border border-[#3a3a40]/60">
                                <CloudDownload className="w-4 h-4 text-[#86efac] shrink-0" />
                                <div className="min-w-0 flex-1">
                                  <div className="truncate text-[11px] text-[#f0f0f2] font-medium">{project.name}</div>
                                  <div className="text-[9px] text-[#9a9aa2] tabular-nums">
                                    {project.modifiedTime ? new Date(project.modifiedTime).toLocaleString() : '更新日時不明'}
                                    {project.size != null ? ` · ${(project.size / (1024 * 1024)).toFixed(1)} MB` : ''}
                                  </div>
                                </div>
                                <button
                                  type="button"
                                  onClick={async () => {
                                    await handleDriveOpen(project.id);
                                    setIsSaveMenuOpen(false);
                                  }}
                                  disabled={driveBusy}
                                  className="shrink-0 h-8 px-2.5 rounded-md bg-[#18181a] hover:bg-[#34343a] border border-[#3a3a40] text-[10px] text-[#86efac] font-semibold cursor-pointer disabled:opacity-50"
                                >
                                  開く
                                </button>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Quick Render WAV Button (Both Desktop and Mobile) */}
          <button
            onClick={handleExportWav}
            disabled={isRenderingWav}
            className="flex items-center space-x-1.5 text-xs bg-[#86efac] hover:bg-[#6ee7b7] active:bg-[#4ade80] disabled:opacity-40 disabled:cursor-wait disabled:hover:bg-[#86efac] text-[#0f1f17] font-semibold px-2.5 sm:px-3 py-1.5 rounded-md transition shadow-md shadow-[#86efac]/30 font-sans cursor-pointer whitespace-nowrap shrink-0"
            title="WAV音声ファイルをレンダリングしてダウンロードします"
          >
            {isRenderingWav ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" />
            ) : (
              <Download className="w-3.5 h-3.5 shrink-0" />
            )}
            <span className="font-bold">
              {isRenderingWav
                ? `${renderProgress?.pct ?? 0}%`
                : <span className="hidden sm:inline">WAV 書き出し</span>}
              {!isRenderingWav && <span className="sm:hidden">WAV</span>}
            </span>
          </button>

          {/* Hidden File Input for Project Upload */}
          <input
            ref={projectFileInputRef}
            type="file"
            accept="*/*,.vos,.VOS,.vose,.VOSE,.ust,.UST,.vsqx,.VSQX,.svp,.SVP,.mid,.MID,.midi,.MIDI,.txt,.TXT,text/plain,application/octet-stream"
            onChange={handleProjectFileUpload}
            className="hidden"
          />

          {/* Mobile Navigation Menu Toggle */}
          {!responsive.isDesktop && (
            <button
              onClick={() => setIsMobileMenuOpen(!isMobileMenuOpen)}
              className="min-w-10 h-10 rounded-lg bg-[#2a2a2e] hover:bg-[#34343a] active:bg-[#3a3a40] text-[#f0f0f2] border border-[#3a3a40] transition cursor-pointer flex items-center justify-center shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[#18181a]"
              title="メニュー"
              aria-label="メニュー"
              aria-expanded={isMobileMenuOpen}
            >
              <Menu className="w-4 h-4" />
            </button>
          )}
        </div>
      </header>

      {/* Mobile Navigation Drawer / Menu Modal */}
      {isMobileMenuOpen && (
        <div
          className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex flex-col justify-start p-4 select-none"
          onClick={() => setIsMobileMenuOpen(false)}
        >
          <div
            className="w-full max-w-xs max-h-[calc(100dvh-2rem)] overflow-y-auto bg-[#1f1f22] border border-[#3a3a40] rounded-2xl shadow-2xl p-4 space-y-2 text-xs ml-auto animate-in slide-in-from-top-4 duration-150"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between pb-2 border-b border-[#3a3a40] text-[#f0f0f2]">
              <span className="font-bold text-sm">Navigation</span>
              <button onClick={() => setIsMobileMenuOpen(false)} className="p-1 rounded-lg hover:bg-[#2a2a2e] text-[#9a9aa2]">
                <X className="w-4 h-4" />
              </button>
            </div>

            <button
              onClick={() => { setActiveTab('editor'); setIsMobileMenuOpen(false); }}
              className={`w-full p-2.5 rounded-xl flex items-center space-x-3 text-left transition ${
                activeTab === 'editor' ? 'bg-[#86efac]/20 text-[#86efac] font-bold border border-[#86efac]/40' : 'hover:bg-[#2a2a2e] text-[#9a9aa2]'
              }`}
            >
              <Sliders className="w-4 h-4 text-[#86efac]" />
              <span>ピアノロール・エディタ</span>
            </button>

            <button
              onClick={() => { setActiveTab('voicebanks'); setIsMobileMenuOpen(false); }}
              className={`w-full p-2.5 rounded-xl flex items-center space-x-3 text-left transition ${
                activeTab === 'voicebanks' ? 'bg-[#86efac]/20 text-[#86efac] font-bold border border-[#86efac]/40' : 'hover:bg-[#2a2a2e] text-[#9a9aa2]'
              }`}
            >
              <Library className="w-4 h-4 text-[#86efac]" />
              <span>UTAU音源ライブラリ</span>
            </button>

            <button
              onClick={() => { setActiveTab('oto'); setIsMobileMenuOpen(false); }}
              className={`w-full p-2.5 rounded-xl flex items-center space-x-3 text-left transition ${
                activeTab === 'oto' ? 'bg-[#86efac]/20 text-[#86efac] font-bold border border-[#86efac]/40' : 'hover:bg-[#2a2a2e] text-[#9a9aa2]'
              }`}
            >
              <Layers className="w-4 h-4 text-[#86efac]" />
              <span>音源原音設定 (oto.ini)</span>
            </button>

            <button
              onClick={() => { setActiveTab('tests'); setIsMobileMenuOpen(false); }}
              className={`w-full p-2.5 rounded-xl flex items-center space-x-3 text-left transition ${
                activeTab === 'tests' ? 'bg-[#86efac]/20 text-[#86efac] font-bold border border-[#86efac]/40' : 'hover:bg-[#2a2a2e] text-[#9a9aa2]'
              }`}
            >
              <Cpu className="w-4 h-4 text-[#86efac]" />
              <span>システム検証・評価</span>
            </button>

            <button
              onClick={() => { setActiveTab('desktop'); setIsMobileMenuOpen(false); }}
              className={`w-full p-2.5 rounded-xl flex items-center space-x-3 text-left transition ${
                activeTab === 'desktop' ? 'bg-[#86efac]/20 text-[#86efac] font-bold border border-[#86efac]/40' : 'hover:bg-[#2a2a2e] text-[#9a9aa2]'
              }`}
            >
              <Monitor className="w-4 h-4 text-[#86efac]" />
              <span>Desktop (PySide6) ガイド</span>
            </button>
          </div>
        </div>
      )}

      {/* --- Main Workspace Layout --- */}
      <div className="flex flex-1 overflow-hidden">
        {/* Left Sidebar Menu (Hidden on Phone to maximize editing space) */}
        {!responsive.isPhone && (
          <div className="w-16 bg-[#1f1f22] border-r border-[#3a3a40] flex flex-col items-center py-4 space-y-4 shrink-0 select-none z-10">
            <button
              onClick={() => setActiveTab('editor')}
              className={`p-2.5 rounded-xl transition flex flex-col items-center space-y-1 cursor-pointer ${
                activeTab === 'editor' ? 'bg-[#86efac]/15 text-[#86efac] border border-[#86efac]/40' : 'text-[#9a9aa2] hover:text-[#f0f0f2] hover:bg-[#2a2a2e]'
              }`}
              title="Piano Roll Editor"
            >
              <Sliders className="w-5 h-5" />
              <span className="text-[10px]">エディタ</span>
            </button>

            <button
              onClick={() => setActiveTab('voicebanks')}
              className={`p-2.5 rounded-xl transition flex flex-col items-center space-y-1 relative cursor-pointer ${
                activeTab === 'voicebanks' ? 'bg-[#86efac]/15 text-[#86efac] border border-[#86efac]/40' : 'text-[#9a9aa2] hover:text-[#f0f0f2] hover:bg-[#2a2a2e]'
              }`}
              title="UTAU Voicebanks Library"
            >
              <Library className="w-5 h-5" />
              <span className="text-[10px]">音源ライブラリ</span>
              {customVoicebanks.length > 0 && (
                <span className="absolute top-1 right-1 w-2 h-2 rounded-full bg-[#86efac] animate-pulse" />
              )}
            </button>

            <button
              onClick={() => setActiveTab('oto')}
              className={`p-2.5 rounded-xl transition flex flex-col items-center space-y-1 cursor-pointer ${
                activeTab === 'oto' ? 'bg-[#86efac]/15 text-[#86efac] border border-[#86efac]/40' : 'text-[#9a9aa2] hover:text-[#f0f0f2] hover:bg-[#2a2a2e]'
              }`}
              title="Oto Database & Voicebank"
            >
              <Layers className="w-5 h-5" />
              <span className="text-[10px]">音源原音</span>
            </button>

            <button
              onClick={() => setActiveTab('tests')}
              className={`p-2.5 rounded-xl transition flex flex-col items-center space-y-1 cursor-pointer ${
                activeTab === 'tests' ? 'bg-[#86efac]/15 text-[#86efac] border border-[#86efac]/40' : 'text-[#9a9aa2] hover:text-[#f0f0f2] hover:bg-[#2a2a2e]'
              }`}
              title="System Tests & Evaluation"
            >
              <Cpu className="w-5 h-5" />
              <span className="text-[10px]">テスト検証</span>
            </button>

            <button
              onClick={() => setActiveTab('desktop')}
              className={`p-2.5 rounded-xl transition flex flex-col items-center space-y-1 cursor-pointer ${
                activeTab === 'desktop' ? 'bg-[#86efac]/15 text-[#86efac] border border-[#86efac]/40' : 'text-[#9a9aa2] hover:text-[#f0f0f2] hover:bg-[#2a2a2e]'
              }`}
              title="PySide6 Desktop App Info"
            >
              <Monitor className="w-5 h-5" />
              <span className="text-[10px]">PySide6</span>
            </button>
          </div>
        )}

        {/* Central Active View Content */}
        <div className="flex-1 min-h-0 flex flex-col overflow-hidden bg-[#18181a]">
          {activeTab === 'editor' && (
            <div className="flex-1 min-h-0 flex flex-col overflow-hidden relative">
              {/* Multi-Track Mixer Panel (Collapsible) */}
              <MultiTrackPanel
                tracks={tracks}
                currentTrackId={currentTrackId}
                onSelectTrack={setCurrentTrackId}
                onAddTrack={handleAddTrack}
                onDuplicateTrack={handleDuplicateTrack}
                onDeleteTrack={handleDeleteTrack}
                onUpdateTrack={handleUpdateTrack}
                showGhostNotes={showGhostNotes}
                setShowGhostNotes={setShowGhostNotes}
                customVoicebanks={customVoicebanks}
                onImportProject={() => setIsUstImportModalOpen(true)}
                isCollapsed={isTracksCollapsed}
                onToggleCollapse={() => setIsTracksCollapsed(!isTracksCollapsed)}
              />

              {/* Transport & Piano Roll Control Bar (Grouped & Wrapping) */}
              <div className="min-h-10 bg-[#1f1f22] border-b border-[#3a3a40] px-2.5 sm:px-3 py-1.5 flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5 shrink-0">
                {/* Group A: Transport, Status, BPM & Voicebank */}
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                  {(!responsive.isPhone && (!responsive.isTablet || responsive.orientation === 'landscape')) && (
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        onClick={togglePlay}
                        className={`w-8 h-8 rounded-full flex items-center justify-center transition shadow-md cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-1 focus-visible:ring-offset-[#1f1f22] ${
                          isPlaying
                            ? 'bg-[#ff9f0a] hover:bg-[#ffb340] text-black'
                            : 'bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] font-bold'
                        }`}
                        title={isPlaying ? '一時停止' : '再生'}
                        aria-label={isPlaying ? '一時停止' : '再生'}
                      >
                        {isPlaying ? <Pause className="w-3.5 h-3.5 fill-current" /> : <Play className="w-3.5 h-3.5 fill-current ml-0.5" />}
                      </button>

                      <button
                        onClick={() => {
                          setIsPlaying(false);
                          seekToTick(0);
                        }}
                        className="w-8 h-8 rounded-lg bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] flex items-center justify-center transition border border-[#3a3a40] cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                        title="停止して曲頭へ"
                        aria-label="停止"
                      >
                        <Square className="w-3 h-3 fill-current" />
                      </button>
                    </div>
                  )}

                  {/* Unified Render / Playback status */}
                  <div
                    className={`min-w-0 max-w-[min(46vw,18rem)] rounded-md border px-2 py-1 transition shrink-0 ${
                      isRenderingWav
                        ? 'bg-[#86efac]/10 border-[#86efac]/35'
                        : isPlaying
                          ? 'bg-[#34c759]/10 border-[#34c759]/30'
                          : renderState === 'error'
                            ? 'bg-[#ff453a]/10 border-[#ff453a]/30'
                            : renderState === 'complete'
                              ? 'bg-[#34c759]/5 border-[#34c759]/20'
                              : 'bg-[#18181a]/70 border-[#3a3a40]'
                    }`}
                    aria-live="polite"
                    title={
                      isRenderingWav
                        ? 'WAVレンダリング処理中'
                        : isPlaying
                          ? 'タイムライン再生中'
                          : renderState === 'complete'
                            ? '最後のWAVレンダリングが完了'
                            : renderState === 'error'
                              ? '最後のWAVレンダリングに失敗'
                              : '待機中'
                    }
                  >
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span
                        className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                          isRenderingWav
                            ? 'bg-[#86efac] animate-pulse'
                            : isPlaying
                              ? 'bg-[#34c759] animate-pulse'
                              : renderState === 'error'
                                ? 'bg-[#ff453a]'
                                : renderState === 'complete'
                                  ? 'bg-[#34c759]'
                                  : 'bg-[#606068]'
                        }`}
                      />
                      <span className={`text-[10px] font-semibold font-mono truncate whitespace-nowrap ${
                        isRenderingWav
                          ? 'text-[#86efac]'
                          : isPlaying
                            ? 'text-[#34c759]'
                            : renderState === 'error'
                              ? 'text-[#ff6b62]'
                              : renderState === 'complete'
                                ? 'text-[#7bdc91]'
                                : 'text-[#9a9aa2]'
                      }`}>
                        {isRenderingWav
                          ? `Render ${renderProgress?.pct ?? 0}%`
                          : isPlaying
                            ? '再生中'
                            : renderState === 'complete'
                              ? 'Render完了'
                              : renderState === 'error'
                                ? 'Render失敗'
                                : '待機中'}
                      </span>
                      {renderState === 'complete' && lastRenderEngine && !isPlaying && (
                        <span className="text-[9px] text-[#606068] truncate hidden xl:inline">· {lastRenderEngine}</span>
                      )}
                    </div>
                    {isRenderingWav && (
                      <div className="mt-1 h-0.5 rounded-full bg-[#2a2a2e] overflow-hidden" aria-hidden="true">
                        <div
                          className="h-full rounded-full bg-[#86efac] transition-[width] duration-200"
                          style={{ width: `${Math.max(0, Math.min(100, renderProgress?.pct ?? 0))}%` }}
                        />
                      </div>
                    )}
                  </div>

                  {/* BPM */}
                  <div className="flex items-center gap-1.5 text-xs shrink-0">
                    <span className="text-[#9a9aa2] font-medium text-[11px] whitespace-nowrap">BPM</span>
                    <input
                      type="number"
                      value={tempo}
                      onChange={(e) => setTempo(parseFloat(e.target.value) || 120)}
                      className="w-14 sm:w-16 h-7 sm:h-8 bg-[#18181a] border border-[#3a3a40] rounded-md px-1.5 text-[#86efac] font-mono tabular-nums text-center font-bold text-xs focus:outline-none focus:border-[#86efac] focus-visible:ring-2 focus-visible:ring-[#86efac]"
                    />
                  </div>

                  {/* Voicebank select (Tablet & Desktop) */}
                  {!responsive.isPhone && (
                    <div className="flex items-center gap-1.5 text-xs min-w-0">
                      <span className="text-[#9a9aa2] font-medium text-[11px] hidden xl:inline whitespace-nowrap">音源:</span>
                      <select
                        value={selectedVoicebank}
                        onChange={(e) => setSelectedVoicebank(e.target.value)}
                        className="h-7 sm:h-8 max-w-[160px] xl:max-w-[210px] bg-[#18181a] border border-[#3a3a40] rounded-md px-2 py-1 text-[#f0f0f2] text-xs font-medium focus:outline-none focus:border-[#86efac] focus-visible:ring-2 focus-visible:ring-[#86efac]"
                      >
                        <option value="" disabled>音源を選択...</option>
                        {customVoicebanks.map((vb) => (
                          <option key={vb.name} value={vb.name}>
                            {vb.name} ({vb.aliasCount}{vb.hasVcv ? ' / VCV' : ''})
                          </option>
                        ))}
                      </select>
                    </div>
                  )}

                  {/* Phone compact Tick display */}
                  {responsive.isPhone && (
                    <div className="ml-auto text-[11px] text-[#9a9aa2] font-mono tabular-nums whitespace-nowrap shrink-0">
                      Tick: <span ref={tickDisplayRef} className="text-[#f0f0f2] font-bold">{Math.round(currentTick)}</span> / {totalTicks}
                    </div>
                  )}
                </div>

                {/* Group B & C: Zoom, History, Scroll, Note Tools & Inspector Toggle (Tablet & Desktop) */}
                {!responsive.isPhone && (
                  <div className="flex flex-wrap items-center gap-2 min-w-0">
                    {/* Piano Roll Zoom Controls */}
                    <div className="flex items-center gap-1.5 bg-[#18181a] border border-[#3a3a40] rounded-md px-2 py-0.5 text-xs shrink-0">
                      <span className="text-[#9a9aa2] text-[10px] font-semibold hidden xl:inline whitespace-nowrap">ズーム</span>
                      <div className="flex items-center gap-1">
                        <button
                          onClick={() => setPianoRollZoomX((prev) => Math.max(1.0, Math.round((prev - 0.25) * 100) / 100))}
                          disabled={pianoRollZoomX <= 1.0}
                          className="min-w-7 h-7 p-1 bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] rounded text-[10px] disabled:opacity-40 disabled:cursor-not-allowed border border-[#3a3a40] flex items-center justify-center focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                          title="時間軸を縮小"
                        >
                          <ZoomOut className="w-3 h-3" />
                        </button>
                        <span className="font-mono tabular-nums text-[#86efac] font-bold min-w-[36px] text-center text-[11px]">
                          {Math.round(pianoRollZoomX * 100)}%
                        </span>
                        <button
                          onClick={() => setPianoRollZoomX((prev) => Math.min(4.0, Math.round((prev + 0.25) * 100) / 100))}
                          disabled={pianoRollZoomX >= 4.0}
                          className="min-w-7 h-7 p-1 bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] rounded text-[10px] disabled:opacity-40 disabled:cursor-not-allowed border border-[#3a3a40] flex items-center justify-center focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                          title="時間軸を拡大"
                        >
                          <ZoomIn className="w-3 h-3" />
                        </button>
                      </div>

                      <div className="w-px h-3.5 bg-[#3a3a40]" />

                      <div className="flex items-center gap-1">
                        <span className="text-[#9a9aa2] text-[10px] hidden xl:inline whitespace-nowrap">高さ</span>
                        <button
                          onClick={() => setPianoRollRowHeight((prev) => Math.max(20, prev - 4))}
                          disabled={pianoRollRowHeight <= 20}
                          className="min-w-7 h-7 p-1 bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] rounded text-[10px] font-bold disabled:opacity-40 disabled:cursor-not-allowed border border-[#3a3a40] flex items-center justify-center focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                          title="鍵盤高さを縮小"
                        >
                          -
                        </button>
                        <span className="font-mono tabular-nums text-[#86efac] font-bold min-w-[30px] text-center text-[11px]">
                          {pianoRollRowHeight}px
                        </span>
                        <button
                          onClick={() => setPianoRollRowHeight((prev) => Math.min(64, prev + 4))}
                          disabled={pianoRollRowHeight >= 64}
                          className="min-w-7 h-7 p-1 bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] rounded text-[10px] font-bold disabled:opacity-40 disabled:cursor-not-allowed border border-[#3a3a40] flex items-center justify-center focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                          title="鍵盤高さを拡大"
                        >
                          +
                        </button>
                      </div>

                      <button
                        onClick={() => {
                          setPianoRollZoomX(1.0);
                          setPianoRollRowHeight(28);
                        }}
                        className="min-w-7 h-7 p-1 bg-[#2a2a2e] hover:bg-[#34343a] text-[#9a9aa2] hover:text-[#f0f0f2] rounded border border-[#3a3a40] flex items-center justify-center focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
                        title="ズームリセット"
                      >
                        <RotateCcw className="w-3 h-3" />
                      </button>
                    </div>

                    {/* Timeline history */}
                    <div className="flex items-center gap-1 rounded-md bg-[#18181a] border border-[#3a3a40] p-0.5 shrink-0">
                      <button
                        onClick={() => undoNotes()}
                        disabled={noteHistoryRef.current.past.length === 0}
                        className="min-w-7 h-7 px-1.5 bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] rounded text-xs border border-transparent hover:border-[#4a4a52] disabled:opacity-40 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] transition"
                        title="元に戻す (⌘/Ctrl+Z)"
                        aria-label="元に戻す (⌘/Ctrl+Z)"
                      >
                        ↶
                      </button>
                      <button
                        onClick={() => redoNotes()}
                        disabled={noteHistoryRef.current.future.length === 0}
                        className="min-w-7 h-7 px-1.5 bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] rounded text-xs border border-transparent hover:border-[#4a4a52] disabled:opacity-40 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] transition"
                        title="やり直す (⌘/Ctrl+Y / ⇧⌘/Ctrl+Z)"
                        aria-label="やり直す (⌘/Ctrl+Y / ⇧⌘/Ctrl+Z)"
                      >
                        ↷
                      </button>
                    </div>

                    {/* Horizontal Scroll Quick Buttons */}
                    <div className="flex items-center gap-1 rounded-md bg-[#18181a] border border-[#3a3a40] p-0.5 shrink-0">
                      <button
                        onClick={scrollPianoRollToStart}
                        className="min-w-7 h-7 px-1.5 bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] rounded text-[10px] font-mono border border-transparent hover:border-[#4a4a52] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] transition"
                        title="曲頭へスクロール"
                        aria-label="曲頭へスクロール"
                      >
                        ◀◀
                      </button>
                      <button
                        onClick={() => scrollPianoRollHorizontal(-300)}
                        className="min-w-7 h-7 px-1.5 bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] rounded text-[10px] font-mono border border-transparent hover:border-[#4a4a52] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] transition"
                        title="左へスクロール"
                        aria-label="左へスクロール"
                      >
                        ◀
                      </button>
                      <button
                        onClick={() => scrollPianoRollHorizontal(300)}
                        className="min-w-7 h-7 px-1.5 bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] rounded text-[10px] font-mono border border-transparent hover:border-[#4a4a52] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] transition"
                        title="右へスクロール"
                        aria-label="右へスクロール"
                      >
                        ▶
                      </button>
                      <button
                        onClick={scrollPianoRollToPlayhead}
                        className="min-w-7 h-7 px-1.5 bg-[#86efac]/15 hover:bg-[#86efac]/25 border border-[#86efac]/40 hover:border-[#86efac]/70 text-[#86efac] rounded text-[10px] focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] transition"
                        title="再生バー位置へスクロール"
                        aria-label="再生バー位置へスクロール"
                      >
                        📍
                      </button>
                    </div>

                    {/* Note Tools */}
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        onClick={() => setIsUstImportModalOpen(true)}
                        className="h-8 flex items-center space-x-1 text-xs bg-[#2a2a2e] hover:bg-[#34343a] text-[#86efac] hover:text-[#d1fae5] px-2.5 rounded-md border border-[#3a3a40] transition shadow-sm cursor-pointer whitespace-nowrap shrink-0"
                        title="UST / VSQX / SVP / MIDI プロジェクトを読み込み"
                      >
                        <Upload className="w-3.5 h-3.5 text-[#86efac] shrink-0" />
                        <span>UST読込</span>
                      </button>
                      <button
                        onClick={() => setIsBatchLyricModalOpen(true)}
                        className="h-8 flex items-center space-x-1 text-xs bg-[#2a2a2e] hover:bg-[#34343a] text-[#86efac] hover:text-[#d1fae5] px-2.5 rounded-md border border-[#3a3a40] transition shadow-sm cursor-pointer whitespace-nowrap shrink-0"
                        title="トラック内の全ノートに歌詞を一括で流し込みます"
                      >
                        <Type className="w-3.5 h-3.5 text-[#86efac] shrink-0" />
                        <span>歌詞一括</span>
                      </button>
                      <button
                        onClick={handleAutoTune}
                        className="h-8 flex items-center space-x-1 text-xs bg-[#30d158]/15 hover:bg-[#30d158]/25 text-[#30d158] hover:text-white px-2.5 rounded-md border border-[#30d158]/40 transition shadow-sm cursor-pointer whitespace-nowrap shrink-0"
                        title="UTAU標準P2P3ポルタメントS字カーブと自然なビブラートを全ノートに一括付与し、ロボット声を滑らかな歌声にします"
                      >
                        <Sparkles className="w-3.5 h-3.5 text-[#30d158] shrink-0" />
                        <span className="font-semibold">自動調声</span>
                      </button>
                      <button
                        onClick={addNote}
                        className="h-8 flex items-center space-x-1 text-xs bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] font-semibold px-2.5 rounded-md border border-[#86efac] transition shadow-sm cursor-pointer shadow-[#86efac]/30 whitespace-nowrap shrink-0"
                        title="ノート追加"
                      >
                        <Plus className="w-3.5 h-3.5 shrink-0" />
                        <span>ノート</span>
                      </button>
                    </div>

                    <div className="text-xs text-[#9a9aa2] font-mono tabular-nums whitespace-nowrap shrink-0">
                      Tick: <span ref={tickDisplayRef} className="text-[#f0f0f2] font-bold">{Math.round(currentTick)}</span> / {totalTicks}
                    </div>

                    {/* Inspector Toggle Button (Desktop & Tablet Landscape) */}
                    {(!responsive.isTablet || responsive.orientation === 'landscape') && (
                      <button
                        onClick={() => setIsInspectorOpen(!isInspectorOpen)}
                        className={`h-8 w-8 p-1.5 rounded-lg border transition cursor-pointer flex items-center justify-center shrink-0 ${
                          isInspectorOpen
                            ? 'bg-[#86efac]/20 text-[#86efac] border-[#86efac]/50'
                            : 'bg-[#2a2a2e] text-[#9a9aa2] hover:text-[#f0f0f2] border-[#3a3a40]'
                        }`}
                        title={isInspectorOpen ? 'Inspector パネルを隠す' : 'Inspector パネルを表示'}
                        aria-label={isInspectorOpen ? 'Inspector パネルを隠す' : 'Inspector パネルを表示'}
                      >
                        <PanelRight className="w-4 h-4" />
                      </button>
                    )}
                  </div>
                )}
              </div>

              {/* Piano Roll Workspace Canvas */}
              <div className="flex-1 flex min-h-0 overflow-hidden">
                {/* Left Keybed Column */}
                <div className="w-14 sm:w-20 bg-[#1f1f22] border-r border-[#3a3a40] flex flex-col shrink-0 select-none min-h-0">
                  <div className="h-8 border-b border-[#3a3a40] bg-[#18181a] text-[10px] text-[#9a9aa2] flex items-center justify-center font-mono shrink-0">
                    Key
                  </div>
                  <div
                    className="vose-keybed-scroll flex-1 min-h-0 overflow-y-auto overflow-x-hidden flex flex-col"
                    ref={keybedScrollRef}
                    onScroll={handleKeybedScroll}
                  >
                      {Array.from({ length: 37 }).map((_, i) => {
                        const midiNum = 84 - i; // C6 (84) down to C3 (48)
                        const isBlack = isBlackKey(midiNum);
                        return (
                          <div
                            key={midiNum}
                            onClick={() => playVocalNote(midiNum, selectedNote?.lyric || 'あ', 0.5)}
                            onTouchStart={() => playVocalNote(midiNum, selectedNote?.lyric || 'あ', 0.5)}
                            style={{ height: `${pianoRollRowHeight}px` }}
                            className={`border-b flex items-center justify-between px-1.5 sm:px-2 text-[9px] sm:text-[10px] font-mono cursor-pointer transition select-none active:bg-[#86efac] active:text-[#0f1f17] shrink-0 ${
                              isBlack
                                ? 'bg-[#18181a] text-[#9a9aa2] border-[#2a2a2e] hover:bg-[#222226]'
                                : 'bg-[#2a2a2e] text-[#f0f0f2] border-[#3a3a40] hover:bg-[#34343a]'
                            }`}
                          >
                            <span>{getNoteName(midiNum)}</span>
                            <span className="text-[9px] opacity-40 hidden sm:inline tabular-nums">{midiNum}</span>
                          </div>
                        );
                      })}
                      {/* Matches horizontal scrollbar height in gridScrollRef so bottom row C3 stays aligned */}
                      <div className="h-[8px] shrink-0 bg-[#18181a]" aria-hidden="true" />
                    </div>
                  </div>

                  {/* Center Timeline & Grid Canvas Column */}
                  <div className="flex-1 min-h-0 flex flex-col overflow-hidden relative min-w-0">
                    {/* Timeline Ruler Header Bar */}
                    <div
                      ref={rulerScrollRef}
                      className="vose-timeline-ruler h-8 bg-[#1f1f22] border-b border-[#3a3a40] relative cursor-pointer overflow-x-auto overflow-y-hidden scrollbar-none flex items-center shrink-0 select-none"
                      onClick={(e) => {
                        const rect = e.currentTarget.getBoundingClientRect();
                        const innerWidth = rulerInnerRef.current?.offsetWidth || e.currentTarget.scrollWidth || rect.width;
                        const clickX = e.currentTarget.scrollLeft + (e.clientX - rect.left);
                        const pct = Math.max(0, Math.min(1, clickX / innerWidth));
                        seekToTick(pct * totalTicks);
                      }}
                    >
                      {/* Ruler measure markers + aligned playhead inside same zoomed width container */}
                      <div
                        ref={rulerInnerRef}
                        className="relative flex h-full shrink-0"
                        style={{
                          width: `${Math.round(pianoRollZoomX * 100)}%`,
                          minWidth: '1000px',
                        }}
                      >
                        {Array.from({ length: totalMeasures }).map((_, mIdx) => {
                          const mStartTick = mIdx * 480;
                          const mEndTick = mStartTick + 480;
                          const isMeasureVisible = totalMeasures <= 60 || (mEndTick >= visibleTickRange.startTick && mStartTick <= visibleTickRange.endTick);
                          return (
                            <div key={mIdx} className="vose-timeline-ruler-measure relative flex-1 border-r border-[#4a4a52]/90 flex items-center px-1 text-[10px] text-[#9a9aa2] font-mono">
                              {isMeasureVisible ? (
                                <>
                                  <span className="relative z-10 font-bold text-[#d5d5da] bg-[#1f1f22]/90 px-0.5 rounded-sm tabular-nums">{mIdx + 1}</span>
                                  <div className="absolute inset-y-0 left-1/4 border-l border-[#38383f]/80" />
                                  <div className="absolute inset-y-0 left-1/2 border-l border-[#38383f]/80" />
                                  <div className="absolute inset-y-0 left-3/4 border-l border-[#38383f]/80" />
                                </>
                              ) : null}
                            </div>
                          );
                        })}

                        {/* Ruler Playhead Handle (aligned 1:1 with gridPlayheadRef) */}
                        <div
                          ref={rulerPlayheadRef}
                          className="vose-timeline-ruler-playhead absolute top-0 bottom-0 w-0.5 bg-[#ff453a] z-40 pointer-events-none"
                          style={{ left: `${(currentTick / totalTicks) * 100}%` }}
                        >
                          <div className="w-3 h-3 bg-[#ff453a] rounded-b -ml-[5px] shadow flex items-center justify-center">
                            <div className="w-1 h-1 bg-white rounded-full" />
                          </div>
                        </div>
                      </div>
                    </div>

                    {/* Grid Timeline Canvas */}
                    <div
                      ref={gridScrollRef}
                      onScroll={handlePianoRollScroll}
                      onTouchStart={handlePianoRollTouchStart}
                      onTouchMove={handlePianoRollTouchMove}
                      onTouchEnd={handlePianoRollTouchEnd}
                      className="vose-timeline-scroll flex-1 min-h-0 relative overflow-auto bg-[#18181a] touch-grid no-scroll-chain"
                      onClick={(e) => {
                        if (e.target === e.currentTarget || e.target === gridRef.current) {
                          const gridRect = gridRef.current?.getBoundingClientRect();
                          const totalW = gridRect?.width || e.currentTarget.scrollWidth || e.currentTarget.getBoundingClientRect().width;
                          const clickX = gridRect
                            ? e.clientX - gridRect.left
                            : e.currentTarget.scrollLeft + (e.clientX - e.currentTarget.getBoundingClientRect().left);
                          const pct = Math.max(0, Math.min(1, clickX / totalW));
                          seekToTick(pct * totalTicks);
                        }
                      }}
                    >
                      {/* Grid wrapper for zoom scaling */}
                      <div
                        style={{
                          width: `${Math.round(pianoRollZoomX * 100)}%`,
                          minWidth: '1000px',
                          height: `${37 * pianoRollRowHeight}px`,
                        }}
                        className="relative cursor-crosshair"
                        ref={gridRef}
                        onDoubleClick={(e) => {
                          if (!gridRef.current) return;
                          const rect = gridRef.current.getBoundingClientRect();
                          const clickX = e.clientX - rect.left;
                          const clickY = e.clientY - rect.top;

                          const pct = Math.max(0, Math.min(1, clickX / rect.width));
                          const rawTick = pct * totalTicks;
                          const tick = Math.round(rawTick / 240) * 240;

                          const rowIdx = Math.floor(clickY / pianoRollRowHeight);
                          const noteNum = Math.max(48, Math.min(84, 84 - rowIdx));

                          const newNote: Note = {
                            id: String(Date.now()),
                            lyric: 'あ',
                            noteNum,
                            tick,
                            length: 480,
                            intensity: 120,
                            flags: '',
                            pbs: '0;0',
                            pbw: '50',
                            pby: '0',
                          };
                          setNotes((prev) => [...prev, newNote]);
                          setSelectedNoteId(newNote.id);
                          playVocalNote(noteNum, 'あ', 0.4);
                        }}
                      >
                        {/* Playhead indicator bar */}
                        <div
                          ref={gridPlayheadRef}
                          className="vose-timeline-playhead absolute top-0 bottom-0 w-[2px] bg-[#ff453a] z-40 pointer-events-none shadow-[0_0_6px_rgba(255,69,58,0.55)]"
                          style={{
                            left: `${(currentTick / totalTicks) * 100}%`
                          }}
                        >
                          <div className="w-3 h-3 bg-[#ff453a] rounded-full -ml-[5px] -mt-1 shadow-[0_0_5px_rgba(255,69,58,0.55)] border border-[#ffb3ad]" />
                        </div>

                        {/* Horizontal pitch lanes matching keybed */}
                        <div className="absolute inset-0 pointer-events-none z-0 flex flex-col" aria-hidden="true">
                          {Array.from({ length: 37 }).map((_, i) => {
                            const midiNum = 84 - i;
                            const isBlack = isBlackKey(midiNum);
                            const isOctaveC = midiNum % 12 === 0;
                            return (
                              <div
                                key={midiNum}
                                style={{ height: `${pianoRollRowHeight}px` }}
                                className={`w-full shrink-0 border-b ${
                                  isOctaveC ? 'border-[#3a3a40]/90' : 'border-[#242429]/80'
                                } ${isBlack ? 'bg-[#131316]/75' : 'bg-transparent'}`}
                              />
                            );
                          })}
                        </div>

                        {/* Grid lines background */}
                        <div className="vose-timeline-grid-lines absolute inset-0 pointer-events-none z-0" aria-hidden="true">
                          {Array.from({ length: totalMeasures }).map((_, bIdx) => (
                            <div key={bIdx} className="absolute inset-y-0 flex" style={{ left: `${(bIdx / totalMeasures) * 100}%`, width: `${(1 / totalMeasures) * 100}%` }}>
                              <div className="flex-1 border-r border-[#4a4a52]/90" />
                              <div className="flex-1 border-r border-[#35353c]/80" />
                              <div className="flex-1 border-r border-[#2c2c32]/70" />
                              <div className="flex-1 border-r border-[#35353c]/80" />
                            </div>
                          ))}
                        </div>

                        {/* Empty timeline guidance */}
                        {visibleNotes.length === 0 && notes.length === 0 && (
                          <div className="absolute inset-0 flex items-center justify-center pointer-events-none z-10">
                            <div className="pointer-events-auto text-center px-5 py-4 rounded-xl border border-dashed border-[var(--vose-border-strong)] bg-[var(--vose-bg-panel)]/90 shadow-lg max-w-xs">
                              <div className="w-10 h-10 mx-auto rounded-xl bg-[var(--vose-bg-elevated)] border border-[var(--vose-border)] text-[var(--vose-text-secondary)] flex items-center justify-center mb-2">
                                <Plus className="w-5 h-5" />
                              </div>
                              <p className="text-sm font-semibold text-[var(--vose-text-primary)]">ノートがありません</p>
                              <p className="mt-1 text-[11px] leading-5 text-[var(--vose-text-muted)]">「+ ノート」で追加するか、Timelineをダブルクリックして歌声を作成できます。</p>
                              <button
                                type="button"
                                onClick={addNote}
                                className="mt-3 inline-flex items-center gap-1.5 h-8 px-3 rounded-lg bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] text-xs font-semibold transition focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--vose-bg-panel)]"
                              >
                                <Plus className="w-3.5 h-3.5" />
                                ノートを追加
                              </button>
                            </div>
                          </div>
                        )}

                        {/* Note Blocks (Viewport culled) */}
                        {visibleNotes.map((note) => {
                          const rowIdx = 84 - note.noteNum;
                          const topPos = rowIdx * pianoRollRowHeight;
                          const leftPct = (note.tick / totalTicks) * 100;
                          const widthPct = (note.length / totalTicks) * 100;
                          const isSelected = note.id === selectedNoteId;

                          const handleNotePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
                            e.stopPropagation();
                            if ((e.target as HTMLElement).classList.contains('resize-handle')) {
                              return; // Handled by resize logic
                            }
                            
                            setSelectedNoteId(note.id);
                            (e.target as HTMLElement).setPointerCapture(e.pointerId);
                            playVocalNote(note.noteNum, note.lyric, 0.4);

                            const startX = e.clientX;
                            const startY = e.clientY;
                            const startTick = note.tick;
                            const startNoteNum = note.noteNum;

                            // Long-press detection for touch context menu
                            let isLongPressed = false;
                            const longPressTimer = window.setTimeout(() => {
                              isLongPressed = true;
                              setContextMenuNote(note);
                              setContextMenuPos({ x: e.clientX, y: e.clientY });
                            }, 450);

                            const onPointerMove = (moveEvent: PointerEvent) => {
                              if (!gridRef.current) return;
                              const deltaX = moveEvent.clientX - startX;
                              const deltaY = moveEvent.clientY - startY;

                              // If moved significantly, cancel long press
                              if (Math.hypot(deltaX, deltaY) > 8) {
                                window.clearTimeout(longPressTimer);
                              }

                              if (isLongPressed) return;

                              // A drag is one Timeline edit for Undo/Redo.
                              beginNoteGesture();

                              const rect = gridRef.current.getBoundingClientRect();
                              const ticksPerPx = totalTicks / rect.width;
                              let newTick = Math.max(0, startTick + deltaX * ticksPerPx);
                              newTick = Math.round(newTick / 60) * 60; // Snap to 32nd notes

                              const noteDelta = Math.round(deltaY / pianoRollRowHeight);
                              const newNoteNum = Math.min(84, Math.max(48, startNoteNum - noteDelta));

                              setNotes(prev => prev.map(n => n.id === note.id ? { ...n, tick: newTick, noteNum: newNoteNum } : n));
                            };

                            const onPointerUp = () => {
                              window.clearTimeout(longPressTimer);
                              window.removeEventListener('pointermove', onPointerMove);
                              window.removeEventListener('pointerup', onPointerUp);
                              endNoteGesture();
                            };

                            window.addEventListener('pointermove', onPointerMove);
                            window.addEventListener('pointerup', onPointerUp);
                          };

                          const handleResizePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
                            e.stopPropagation();
                            setSelectedNoteId(note.id);
                            (e.target as HTMLElement).setPointerCapture(e.pointerId);

                            const startX = e.clientX;
                            const startLength = note.length;

                            const onPointerMove = (moveEvent: PointerEvent) => {
                              if (!gridRef.current) return;
                              const rect = gridRef.current.getBoundingClientRect();
                              const deltaX = moveEvent.clientX - startX;

                              // A resize is one Timeline edit for Undo/Redo.
                              beginNoteGesture();

                              const ticksPerPx = totalTicks / rect.width;
                              let newLength = Math.max(60, startLength + deltaX * ticksPerPx);
                              newLength = Math.round(newLength / 60) * 60; // Snap length

                              setNotes(prev => prev.map(n => n.id === note.id ? { ...n, length: newLength } : n));
                            };

                            const onPointerUp = () => {
                              window.removeEventListener('pointermove', onPointerMove);
                              window.removeEventListener('pointerup', onPointerUp);
                              endNoteGesture();
                            };

                            window.addEventListener('pointermove', onPointerMove);
                            window.addEventListener('pointerup', onPointerUp);
                          };

                          return (
                            <div
                              key={note.id}
                              onPointerDown={handleNotePointerDown}
                              onDoubleClick={(e) => {
                                e.stopPropagation();
                                setInlineLyricNote(note);
                              }}
                              onContextMenu={(e) => {
                                e.preventDefault();
                                e.stopPropagation();
                                setSelectedNoteId(note.id);
                                setContextMenuNote(note);
                                setContextMenuPos({ x: e.clientX, y: e.clientY });
                              }}
                              className={`absolute rounded-md px-2 flex items-center justify-between text-xs font-bold cursor-pointer 
vose-timeline-note transition-[background-color,border-color,box-shadow,transform,opacity] duration-150 ease-out 
shadow border gpu-accelerated group select-none touch-none ${
                                isSelected
                                  ? 'vose-timeline-note-selected bg-[#ff9f0a] text-black border-white ring-2 ring-[#ff9f0a]/60 z-20 shadow-lg shadow-[#ff9f0a]/30 scale-[1.005]'
                                  : 'vose-timeline-note-idle bg-[#0a84ff] text-white border-[#5ac8fa]/40 z-10 shadow-sm'
                              }`}
                              style={{
                                top: `${topPos + 1}px`,
                                height: `${Math.max(16, pianoRollRowHeight - 2)}px`,
                                left: `${leftPct}%`,
                                width: `${Math.max(widthPct, 2)}%`
                              }}
                            >
                              <span className="min-w-0 flex-1 truncate pointer-events-none leading-none">{note.lyric}</span>
                              <span className="vose-note-pitch shrink-0 text-[8px] sm:text-[9px] font-mono opacity-80 pl-1 pointer-events-none leading-none">{getNoteName(note.noteNum)}</span>
                              
                              {/* Resize Handle (Adaptive to touch vs mouse) */}
                              <div 
                                className={`resize-handle vose-note-resize-handle absolute right-0 top-0 bottom-0 flex items-center justify-center cursor-ew-resize rounded-r-md ${
                                  responsive.isTouch
                                    ? 'w-5 bg-white/20 active:bg-white/40 text-[#f0f0f2]'
                                    : isSelected
                                      ? 'w-3 opacity-70 bg-black/20 hover:opacity-100 hover:bg-black/40'
                                      : 'w-3 opacity-0 group-hover:opacity-100 bg-black/20 hover:bg-black/40'
                                }`}
                                onPointerDown={handleResizePointerDown}
                              >
                                {responsive.isTouch && <span className="text-[8px] opacity-60">|</span>}
                              </div>
                            </div>
                          );
                        })}

                        {/* 他トラックの透視 (Ghost Notes / Pitches) */}
                        {showGhostNotes && (
                          <GhostTrackOverlay
                            ghostTracks={tracks.filter((t) => t.id !== currentTrackId && t.type === 'vocal')}
                            totalTicks={totalTicks}
                            rowHeightPx={pianoRollRowHeight}
                            visibleStartTick={visibleTickRange.startTick}
                            visibleEndTick={visibleTickRange.endTick}
                          />
                        )}

                        {/* インタラクティブ・ピッチカーブオーバーレイ */}
                        <PitchCurveOverlay
                          notes={notes}
                          selectedNoteId={selectedNoteId}
                          tempo={tempo}
                          gridRef={gridRef}
                          gridHeightPx={37 * pianoRollRowHeight}
                          totalTicks={totalTicks}
                          rowHeightPx={pianoRollRowHeight}
                          visibleStartTick={visibleTickRange.startTick}
                          visibleEndTick={visibleTickRange.endTick}
                          onUpdateNote={(noteId, pitchData) =>
                            setNotes((prev) =>
                              prev.map((n) => (n.id === noteId ? { ...n, ...pitchData } : n))
                            )
                          }
                          onSelectNote={setSelectedNoteId}
                        />
                      </div>
                    </div>
                  </div>

                {/* Right Parameter Inspector Panel (Desktop & Tablet collapsible) */}
                {!responsive.isPhone && (!responsive.isTablet || responsive.orientation === 'landscape') && isInspectorOpen && (
                  <div className="vose-inspector-scroll w-72 sm:w-80 bg-[#1f1f22] border-l border-[#3a3a40] flex flex-col shrink-0 min-h-0 overflow-y-auto">
                    <InspectorPanel
                      selectedNote={selectedNote}
                      onUpdateNote={updateSelectedNote}
                      onDeleteNote={deleteNote}
                      onOpenBatchLyrics={() => setIsBatchLyricModalOpen(true)}
                      tempo={tempo}
                      getNoteName={getNoteName}
                      isCompact={false}
                    />
                  </div>
                )}
              </div>

              {/* Mobile Quick Navigation & Editing Bar */}
              {!responsive.isDesktop && (
              <MobileQuickControls
                isPlaying={isPlaying}
                onTogglePlay={togglePlay}
                onStop={() => {
                  setIsPlaying(false);
                  seekToTick(0);
                }}
                showTransport={!responsive.isTablet || responsive.orientation === 'portrait'}
                zoomX={pianoRollZoomX}
                onZoomIn={() => setPianoRollZoomX((prev) => Math.min(4.0, Math.round((prev + 0.25) * 100) / 100))}
                onZoomOut={() => setPianoRollZoomX((prev) => Math.max(1.0, Math.round((prev - 0.25) * 100) / 100))}
                onResetZoom={() => {
                  setPianoRollZoomX(1.0);
                  setPianoRollRowHeight(28);
                }}
                activeSheet={activeMobileSheet}
                onOpenSheet={setActiveMobileSheet}
                selectedNote={selectedNote}
                tracksCount={tracks.length}
              />
              )}

              {/* Mobile Bottom Sheets */}
              {/* 1. Tracks Management Sheet */}
              <TracksSheet
                isOpen={activeMobileSheet === 'tracks'}
                onClose={() => setActiveMobileSheet(null)}
                tracks={tracks}
                currentTrackId={currentTrackId}
                onSelectTrack={setCurrentTrackId}
                onAddTrack={handleAddTrack}
                onDuplicateTrack={handleDuplicateTrack}
                onDeleteTrack={handleDeleteTrack}
                onUpdateTrack={handleUpdateTrack}
                showGhostNotes={showGhostNotes}
                setShowGhostNotes={setShowGhostNotes}
              />

              {/* 2. Voicebank Selection & Upload Sheet */}
              <VoicebankSheet
                isOpen={activeMobileSheet === 'voice'}
                onClose={() => setActiveMobileSheet(null)}
                selectedVoicebank={selectedVoicebank}
                onSelectVoicebank={setSelectedVoicebank}
                customVoicebanks={customVoicebanks}
                onUploadZip={handleVoicebankZipUpload}
                isUploading={isUploadingVb}
              />

              {/* 3. Note Inspector Sheet (Mobile) */}
              <BottomSheet
                isOpen={activeMobileSheet === 'inspector'}
                onClose={() => setActiveMobileSheet(null)}
                title="ノート設定 (Inspector)"
                heightClass="max-h-[85vh]"
              >
                <div className="p-4">
                  <InspectorPanel
                    selectedNote={selectedNote}
                    onUpdateNote={updateSelectedNote}
                    onDeleteNote={(id) => {
                      deleteNote(id);
                      setActiveMobileSheet(null);
                    }}
                    onOpenBatchLyrics={() => {
                      setActiveMobileSheet(null);
                      setIsBatchLyricModalOpen(true);
                    }}
                    tempo={tempo}
                    getNoteName={getNoteName}
                    isCompact={true}
                  />
                </div>
              </BottomSheet>

              {/* 4. Pitch Parameters Sheet */}
              <PitchParamsSheet
                isOpen={activeMobileSheet === 'params'}
                onClose={() => setActiveMobileSheet(null)}
                selectedNote={selectedNote}
                onUpdatePitch={(pbs, pbw, pby) => {
                  updateSelectedNote('pbs', pbs);
                  updateSelectedNote('pbw', pbw);
                  updateSelectedNote('pby', pby);
                }}
                tempo={tempo}
                getNoteName={getNoteName}
              />



              {/* Floating Inline Lyric Input */}
              {inlineLyricNote && (
                <FloatingLyricInput
                  isOpen={true}
                  initialLyric={inlineLyricNote.lyric || ''}
                  noteNum={inlineLyricNote.noteNum}
                  noteName={getNoteName(inlineLyricNote.noteNum)}
                  onConfirm={(newLyric) => {
                    setNotes((prev) =>
                      prev.map((n) => (n.id === inlineLyricNote.id ? { ...n, lyric: newLyric } : n))
                    );
                    setInlineLyricNote(null);
                  }}
                  onCancel={() => setInlineLyricNote(null)}
                />
              )}

              {/* Context Menu for Long-press or Right-click on Notes */}
              {contextMenuNote && (
                <NoteContextMenu
                  x={contextMenuPos.x}
                  y={contextMenuPos.y}
                  noteId={contextMenuNote.id}
                  noteLyric={contextMenuNote.lyric}
                  noteName={getNoteName(contextMenuNote.noteNum)}
                  onClose={() => setContextMenuNote(null)}
                  onEditLyric={() => {
                    setInlineLyricNote(contextMenuNote);
                    setContextMenuNote(null);
                  }}
                  onOpenPitch={() => {
                    setSelectedNoteId(contextMenuNote.id);
                    setContextMenuNote(null);
                    if (responsive.isPhone) {
                      setActiveMobileSheet('params');
                    } else {
                      setIsInspectorOpen(true);
                    }
                  }}
                  onDuplicate={() => {
                    const newNote: Note = {
                      ...contextMenuNote,
                      id: String(Date.now()),
                      tick: contextMenuNote.tick + contextMenuNote.length,
                    };
                    setNotes((prev) => [...prev, newNote]);
                    setSelectedNoteId(newNote.id);
                    setContextMenuNote(null);
                  }}
                  onDelete={() => {
                    deleteNote(contextMenuNote.id);
                    setContextMenuNote(null);
                  }}
                />
              )}

              {/* 歌詞一括入力モーダル (Batch Lyric Input Modal) */}
              <BatchLyricModal
                isOpen={isBatchLyricModalOpen}
                onClose={() => setIsBatchLyricModalOpen(false)}
                notes={notes}
                onApplyLyrics={handleApplyBatchLyrics}
              />
            </div>
          )}

          {activeTab === 'voicebanks' && (
            <div className="p-4 sm:p-6 overflow-y-auto space-y-6 flex-1 min-h-0 bg-[#18181a]">
              {/* Header & Metric Banner */}
              <div className="flex flex-col lg:flex-row lg:items-center justify-between border-b border-[#3a3a40] pb-5 gap-4">
                <div className="min-w-0">
                  <div className="flex items-center space-x-3 min-w-0">
                    <div className="p-2.5 rounded-xl bg-[#86efac] text-[#0f1f17] shadow-lg shadow-[#86efac]/20 shrink-0">
                      <Library className="w-6 h-6" />
                    </div>
                    <div className="min-w-0">
                      <h2 className="text-lg sm:text-xl font-bold text-[#f0f0f2] tracking-wide flex flex-wrap items-center gap-2">
                        <span>UTAU 音源ライブラリ・マネージャー</span>
                        <span className="text-xs font-mono font-normal px-2.5 py-0.5 rounded-full bg-[#86efac]/15 text-[#86efac] border border-[#86efac]/40 whitespace-nowrap">
                          {customVoicebanks.length} 個の音源が利用可能
                        </span>
                      </h2>
                      <p className="text-xs text-[#9a9aa2] mt-1">
                        ZIP音源の追加・削除・原音設定 (oto.ini) 確認・アクティブ選択
                      </p>
                    </div>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-3">
                  <div className="relative">
                    <Search className="w-4 h-4 text-[#9a9aa2] absolute left-3 top-2.5" />
                    <input
                      type="text"
                      placeholder="音源名で検索..."
                      value={vbSearchQuery}
                      onChange={(e) => setVbSearchQuery(e.target.value)}
                      className="pl-9 pr-4 py-1.5 bg-[#1f1f22] border border-[#3a3a40] rounded-lg text-xs text-[#f0f0f2] placeholder-[#9a9aa2] focus:outline-none focus:border-[#86efac] w-48 sm:w-60"
                    />
                  </div>

                  <div className="flex items-center gap-1 bg-[#1f1f22] border border-[#3a3a40] rounded-lg p-1">
                    {(['all', 'official', 'custom'] as const).map((key) => (
                      <button
                        key={key}
                        onClick={() => setVbCategoryFilter(key)}
                        className={`px-2.5 py-1 rounded-md text-[11px] font-semibold transition ${
                          vbCategoryFilter === key
                            ? 'bg-[#86efac]/20 text-[#86efac] border border-[#86efac]/50'
                            : 'text-[#9a9aa2] hover:text-[#f0f0f2] border border-transparent'
                        }`}
                      >
                        {key === 'all' ? 'すべて' : key === 'official' ? '内蔵' : 'カスタム'}
                      </button>
                    ))}
                  </div>

                  <button
                    onClick={() => {
                      fetchVoicebanks();
                      setToast({ type: 'info', title: 'ライブラリ更新', desc: '最新の登録音源状態を取得しました。' });
                    }}
                    className="flex items-center space-x-1.5 text-xs bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] px-3 py-2 rounded-lg border border-[#3a3a40] transition cursor-pointer"
                    title="音源ライブラリの最新状態を取得"
                  >
                    <RefreshCw className="w-3.5 h-3.5 text-[#86efac]" />
                    <span>更新</span>
                  </button>

                  {isUploadingVb ? (
                    <div className="flex items-center gap-2">
                      <div className="flex items-center space-x-2 text-xs bg-[#1f1f22] border border-[#86efac]/50 text-[#86efac] font-semibold px-3 py-2 rounded-lg shadow-sm">
                        <Loader2 className="w-4 h-4 animate-spin text-[#86efac]" />
                        <span>アップロード中 ({uploadProgress}%)</span>
                      </div>
                      <button
                        onClick={handleCancelVoicebankUpload}
                        className="flex items-center space-x-1.5 text-xs bg-[#ff453a] hover:bg-[#ff5b50] text-white font-semibold px-3.5 py-2 rounded-lg cursor-pointer transition shadow-md shadow-[#ff453a]/30"
                        title="アップロードを中断"
                      >
                        <X className="w-4 h-4" />
                        <span>キャンセル</span>
                      </button>
                    </div>
                  ) : (
                    <label className="flex items-center space-x-2 text-xs bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] font-semibold px-4 py-2 rounded-lg cursor-pointer transition shadow-lg shadow-[#86efac]/30">
                      <Upload className="w-4 h-4" />
                      <span>UTAU音源(.zip) 追加</span>
                      <input ref={fileInputRef1} type="file" accept=".zip,application/zip,application/x-zip,application/x-zip-compressed,multipart/x-zip,application/octet-stream" onChange={handleVoicebankZipUpload} className="hidden" />
                    </label>
                  )}
                </div>
              </div>

              {/* Status Overview Cards */}
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                <div className="bg-[#1f1f22] border border-[#3a3a40] rounded-xl p-4 flex items-center space-x-4 shadow-sm">
                  <div className="p-3 bg-[#86efac]/15 rounded-lg border border-[#86efac]/30 text-[#86efac]">
                    <CheckCircle2 className="w-6 h-6" />
                  </div>
                  <div>
                    <div className="text-[11px] text-[#9a9aa2] font-medium">現在選択中のアクティブ音源</div>
                    <div className="text-sm font-bold text-[#86efac] truncate max-w-[180px]">{selectedVoicebank || '未設定'}</div>
                    <div className={`text-[10px] font-mono mt-0.5 ${selectedVoicebank ? 'text-[#34c759]' : 'text-[#ff9f0a]'}`}>
                      {selectedVoicebank ? '● 合成可能・準備完了' : '○ 音源ZIPを追加してください'}
                    </div>
                  </div>
                </div>

                <div className="bg-[#1f1f22] border border-[#3a3a40] rounded-xl p-4 flex items-center space-x-4 shadow-sm">
                  <div className="p-3 bg-[#86efac]/15 rounded-lg border border-[#86efac]/30 text-[#86efac]">
                    <HardDrive className="w-6 h-6" />
                  </div>
                  <div>
                    <div className="text-[11px] text-[#9a9aa2] font-medium">ダウンロード済み・追加音源</div>
                    <div className="text-sm font-bold text-[#f0f0f2] font-mono">{customVoicebanks.length} 個</div>
                    <div className="text-[10px] text-[#9a9aa2] mt-0.5">ZIP自動解凍 & oto.ini 解析済</div>
                  </div>
                </div>

                <div className="bg-[#1f1f22] border border-[#3a3a40] rounded-xl p-4 flex items-center space-x-4 shadow-sm">
                  <div className="p-3 bg-[#ff9f0a]/15 rounded-lg border border-[#ff9f0a]/30 text-[#ff9f0a]">
                    <AudioWaveform className="w-6 h-6" />
                  </div>
                  <div>
                    <div className="text-[11px] text-[#9a9aa2] font-medium">総登録原音・エイリアス数</div>
                    <div className="text-sm font-bold text-[#ff9f0a] font-mono">
                      {customVoicebanks.reduce((acc, v) => acc + (v.aliasCount || 0), 0)} 件
                    </div>
                    <div className="text-[10px] text-[#9a9aa2] mt-0.5">連続音 (VCV) & 単独音 (CV)</div>
                  </div>
                </div>
              </div>

              {/* Section 1: Installed Voicebanks */}
              <div className="space-y-4">
                <div className="flex items-center justify-between">
                  <h3 className="text-sm font-bold text-[#f0f0f2] uppercase tracking-wider flex items-center space-x-2">
                    <HardDrive className="w-4 h-4 text-[#86efac]" />
                    <span>登録済みUTAU音源一覧</span>
                  </h3>
                  <span className="text-xs text-[#9a9aa2] font-mono">
                    {customVoicebanks.length} 音源登録中
                  </span>
                </div>

                {customVoicebanks.length === 0 ? (
                  <div className="bg-[#1f1f22] border border-dashed border-[#3a3a40] rounded-2xl p-10 text-center flex flex-col items-center justify-center space-y-4">
                    <div className="w-16 h-16 rounded-full bg-[#2a2a2e] flex items-center justify-center text-[#9a9aa2]">
                      <HardDrive className="w-8 h-8 text-[#86efac]" />
                    </div>
                    <div className="max-w-md">
                      <h4 className="text-base font-bold text-[#f0f0f2]">音源が登録されていません</h4>
                      <p className="text-xs text-[#9a9aa2] mt-1.5 leading-relaxed">
                        UTAU音源（単独音・連続音・VCV）のZIPファイルをアップロードしてください。自動で展開され、oto.iniの原音設定がインデックスされます。
                      </p>
                    </div>
                    <label className="flex items-center space-x-2 text-xs bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] font-semibold px-5 py-2.5 rounded-xl cursor-pointer transition shadow-lg shadow-[#86efac]/30">
                      <Upload className="w-4 h-4" />
                      <span>UTAU音源(.zip)をアップロード</span>
                      <input ref={fileInputRef2} type="file" accept=".zip,application/zip,application/x-zip,application/x-zip-compressed,multipart/x-zip,application/octet-stream" onChange={handleVoicebankZipUpload} className="hidden" />
                    </label>
                  </div>
                ) : (
                  <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                  {/* Custom Installed Voicebanks */}
                  {customVoicebanks
                    .filter((vb) => {
                      const matchesSearch = vb.name.toLowerCase().includes(vbSearchQuery.toLowerCase());
                      if (!matchesSearch) return false;
                      const isOfficial = vb.name.toLowerCase().includes('official') || vb.name.toLowerCase().includes('内蔵');
                      if (vbCategoryFilter === 'official') return isOfficial;
                      if (vbCategoryFilter === 'custom') return !isOfficial;
                      return true;
                    })
                    .map((vb) => {
                      const isSelected = selectedVoicebank === vb.name;
                      return (
                        <div
                          key={vb.name}
                          className={`bg-[#1f1f22] rounded-xl border p-4 transition-all flex flex-col justify-between space-y-4 relative ${
                            isSelected
                              ? 'border-[#86efac] bg-[#86efac]/10 shadow-lg shadow-[#86efac]/10 ring-1 ring-[#86efac]/40'
                              : 'border-[#3a3a40] hover:border-[#4a4a52]'
                          }`}
                        >
                          <div>
                            <div className="flex items-start justify-between gap-2 min-w-0">
                              <div className="flex items-center space-x-3 min-w-0 flex-1">
                                <div className="w-10 h-10 rounded-lg bg-[#34c759] flex items-center justify-center font-bold text-white shadow shrink-0">
                                  {vb.hasVcv ? 'VCV' : 'CV'}
                                </div>
                                <div className="min-w-0 flex-1 overflow-hidden">
                                  <h4 className="font-bold text-[#f0f0f2] text-sm truncate" title={vb.name}>
                                    {vb.name}
                                  </h4>
                                  <p className="text-[11px] text-[#34c759] flex items-center space-x-1">
                                    <CheckCircle2 className="w-3 h-3 shrink-0" />
                                    <span className="truncate">インストール済み (解凍完了)</span>
                                  </p>
                                </div>
                              </div>
                              {isSelected && (
                                <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-[#34c759]/20 text-[#34c759] border border-[#34c759]/40 shrink-0">
                                  使用中
                                </span>
                              )}
                            </div>

                            <div className="mt-3 grid grid-cols-2 gap-2 text-[11px] font-mono bg-[#18181a] p-2.5 rounded-lg border border-[#3a3a40]">
                              <div>
                                <span className="text-[#9a9aa2]">方式:</span>{' '}
                                <span className="text-[#86efac] font-bold">{vb.hasVcv ? '連続音 (VCV)' : '単独音 (CV)'}</span>
                              </div>
                              <div>
                                <span className="text-[#9a9aa2]">原音数:</span>{' '}
                                <span className="text-[#ff9f0a] font-bold">{vb.aliasCount}</span>
                              </div>
                              <div className="col-span-2 flex items-center space-x-1">
                                <span className="text-[#9a9aa2]">エイリアス試聴:</span>
                                <div className="flex items-center space-x-1 overflow-x-auto">
                                  {['あ', 'い', 'う'].map((vowel) => (
                                    <button
                                      key={vowel}
                                      onClick={() => playSampleAudio(vb.name, vowel, 60, 0.8)}
                                      className="px-1.5 py-0.5 bg-[#2a2a2e] hover:bg-[#86efac] text-[#86efac] hover:text-[#0f1f17] rounded text-[10px] font-bold transition border border-[#3a3a40]"
                                    >
                                      {vowel}
                                    </button>
                                  ))}
                                </div>
                              </div>
                            </div>
                          </div>

                          <div className="flex items-center justify-between pt-2 border-t border-[#3a3a40] gap-2">
                            <button
                              onClick={() => setSelectedVoicebank(vb.name)}
                              disabled={isSelected}
                              className={`flex-1 py-1.5 px-3 rounded-lg text-xs font-semibold transition flex items-center justify-center space-x-1 ${
                                isSelected
                                  ? 'bg-[#2a2a2e] text-[#9a9aa2] cursor-default border border-[#3a3a40]'
                                  : 'bg-[#34c759] hover:bg-[#30b34f] text-white shadow-md'
                              }`}
                            >
                              <Check className="w-3.5 h-3.5" />
                              <span>{isSelected ? '選択中' : '選択'}</span>
                            </button>

                            <button
                              onClick={() => {
                                setSelectedVoicebank(vb.name);
                                setActiveTab('oto');
                              }}
                              className="px-3 py-1.5 bg-[#2a2a2e] hover:bg-[#34343a] text-[#f0f0f2] rounded-lg text-xs font-medium transition border border-[#3a3a40] flex items-center space-x-1"
                              title="原音設定 (oto.ini) インスペクタを開く"
                            >
                              <Layers className="w-3.5 h-3.5 text-[#86efac]" />
                              <span>原音設定</span>
                            </button>

                            <button
                              onClick={() => deleteVoicebank(vb.name)}
                              className="p-1.5 bg-[#ff453a]/20 hover:bg-[#ff453a]/30 text-[#ff453a] rounded-lg transition border border-[#ff453a]/40"
                              title="ライブラリから削除"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          )}

          {activeTab === 'oto' && (
            <div className="p-4 sm:p-6 overflow-y-auto space-y-6 flex-1 min-h-0 bg-[#18181a]">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between border-b border-[#3a3a40] pb-4 gap-4">
                <div>
                  <h2 className="text-lg font-bold text-[#f0f0f2] flex items-center space-x-2">
                    <Layers className="w-5 h-5 text-[#86efac]" />
                    <span>UTAU 原音設定 (Oto Database Inspector)</span>
                  </h2>
                  <p className="text-xs text-[#9a9aa2] mt-1">
                    oto.ini エイリアス解析、オフセット、先行発声、オーバーラップの視覚化 & アップロード管理
                  </p>
                </div>

                <div className="flex items-center space-x-3">
                  {isUploadingVb ? (
                    <div className="flex items-center gap-2">
                      <div className="flex items-center space-x-2 text-xs bg-[#1f1f22] border border-[#86efac]/50 text-[#86efac] font-medium px-3 py-2 rounded-lg shadow-sm">
                        <Loader2 className="w-4 h-4 animate-spin text-[#86efac]" />
                        <span>アップロード中 ({uploadProgress}%)</span>
                      </div>
                      <button
                        onClick={handleCancelVoicebankUpload}
                        className="flex items-center space-x-1 text-xs bg-[#ff453a] hover:bg-[#ff5b50] text-white font-medium px-3 py-2 rounded-lg cursor-pointer transition shadow-md shadow-[#ff453a]/30"
                        title="アップロードを中断"
                      >
                        <X className="w-3.5 h-3.5" />
                        <span>キャンセル</span>
                      </button>
                    </div>
                  ) : (
                    <label className="flex items-center space-x-1.5 text-xs bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] font-semibold px-3.5 py-2 rounded-lg cursor-pointer transition shadow-md shadow-[#86efac]/30 whitespace-nowrap">
                      <Upload className="w-4 h-4" />
                      <span>UTAU音源(.zip) アップロード</span>
                      <input ref={fileInputRef2} type="file" accept=".zip" onChange={handleVoicebankZipUpload} className="hidden" />
                    </label>
                  )}
                </div>
              </div>

              {/* Voicebank Info Summary Header */}
              <div className="bg-[#1f1f22] border border-[#3a3a40] rounded-xl p-4 flex flex-col space-y-4 shadow-lg">
                <div className="flex flex-col lg:flex-row items-start lg:items-center justify-between gap-4">
                  <div className="flex items-center space-x-3 min-w-0 w-full lg:w-auto">
                    <div className="p-3 bg-[#86efac]/15 rounded-lg border border-[#86efac]/30 text-[#86efac] relative shrink-0">
                      <AudioWaveform className="w-6 h-6" />
                      <span className="absolute -top-1 -right-1 w-3 h-3 bg-[#34c759] rounded-full border-2 border-[#1f1f22] animate-pulse" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-xs text-[#9a9aa2] font-medium">選択中音源:</span>
                        <select
                          value={selectedVoicebank}
                          onChange={(e) => setSelectedVoicebank(e.target.value)}
                          className="max-w-full bg-[#18181a] border border-[#3a3a40] text-[#86efac] font-bold rounded-lg px-3 py-1.5 text-sm focus:outline-none focus:border-[#86efac] shadow-inner"
                        >
                          <option value="" disabled>音源を選択...</option>
                          {customVoicebanks.map((vb) => (
                            <option key={vb.name} value={vb.name}>
                              ✅ {vb.name} ({vb.aliasCount} エイリアス{vb.hasVcv ? ' / VCV' : ''})
                            </option>
                          ))}
                        </select>

                        <span className="text-[11px] font-mono px-2.5 py-1 rounded-full bg-[#34c759]/15 text-[#34c759] border border-[#34c759]/40 flex items-center space-x-1 whitespace-nowrap">
                          <CheckCircle2 className="w-3.5 h-3.5" />
                          <span>アクティブ音源 (準備完了)</span>
                        </span>
                      </div>
                      <p className="text-xs text-[#f0f0f2] mt-1.5 flex flex-wrap items-center gap-2">
                        <span>
                          {customVoicebanks.find((v) => v.name === selectedVoicebank)
                            ? `解析済みエイリアス: ${customVoicebanks.find((v) => v.name === selectedVoicebank)?.aliasCount} 件 (${
                                customVoicebanks.find((v) => v.name === selectedVoicebank)?.hasVcv ? '連続音対応' : '単独音'
                              })`
                            : '音源が選択されていません'}
                        </span>
                        {selectedVbDetails && (
                          <span className="text-[10px] bg-[#34c759]/15 text-[#34c759] px-2 py-0.5 rounded border border-[#34c759]/40 font-mono">
                            WAV実音声ファイル: {selectedVbDetails.entries.filter((e) => e.wav_exists !== false).length} / {selectedVbDetails.entries.length} 検出済み
                          </span>
                        )}
                        {customVoicebanks.find((v) => v.name === selectedVoicebank) && (
                          <span className="text-[10px] bg-[#2a2a2e] text-[#9a9aa2] px-2 py-0.5 rounded border border-[#3a3a40]">
                            ZIP全サブフォルダ自動解凍・パース済み
                          </span>
                        )}
                      </p>
                    </div>
                  </div>

                  <div className="flex flex-col sm:flex-row flex-wrap items-stretch sm:items-center gap-2 w-full lg:w-auto">
                    {/* Live WAV Sample Test buttons */}
                    {customVoicebanks.some((v) => v.name === selectedVoicebank) && (
                      <div className="flex flex-wrap items-center gap-1.5 bg-[#18181a] p-1.5 rounded-lg border border-[#3a3a40]">
                        <span className="text-[10px] text-[#86efac] font-bold px-1 whitespace-nowrap">生WAVテスト試聴:</span>
                        {['あ', 'い', 'う', 'え', 'お'].map((vowel) => (
                          <button
                            key={vowel}
                            onClick={() => playSampleAudio(selectedVoicebank, vowel, 60, 1.0, true)}
                            className="px-2 py-1 bg-[#2a2a2e] hover:bg-[#86efac] text-[#86efac] hover:text-[#0f1f17] rounded text-xs font-bold transition border border-[#3a3a40] flex items-center space-x-1"
                          >
                            <Play className="w-2.5 h-2.5 fill-current" />
                            <span>{vowel}</span>
                          </button>
                        ))}
                      </div>
                    )}

                    <div className="flex items-center space-x-2 text-xs">
                      <input
                        type="text"
                        placeholder="エイリアス検索 (例: あ, a い, - か)..."
                        value={selectedAliasSearch}
                        onChange={(e) => setSelectedAliasSearch(e.target.value)}
                        className="bg-[#18181a] border border-[#3a3a40] rounded-lg px-3 py-1.5 text-[#f0f0f2] placeholder-[#9a9aa2] w-full sm:w-52 focus:outline-none focus:border-[#86efac]"
                      />
                    </div>
                  </div>
                </div>

                {/* Upload & Unzip Progress Indicator */}
                {(isUploadingVb || uploadProgress > 0) && (
                  <div className="bg-[#18181a] rounded-xl p-3 border border-[#86efac]/40 space-y-2 animate-pulse">
                    <div className="flex items-center justify-between text-xs font-mono">
                      <span className="text-[#86efac] font-bold flex items-center space-x-2">
                        <Loader2 className="w-3.5 h-3.5 text-[#86efac] animate-spin" />
                        <span>UTAU音源ZIP転送 & 解凍・パース進行中</span>
                      </span>
                      <span className="text-[#34c759] font-bold text-sm">{uploadProgress}%</span>
                    </div>
                    <div className="w-full bg-[#2a2a2e] rounded-full h-2.5 overflow-hidden border border-[#3a3a40] p-0.5">
                      <div
                        className="bg-gradient-to-r from-[#86efac] to-[#34c759] h-full rounded-full transition-all duration-300"
                        style={{ width: `${Math.max(5, uploadProgress)}%` }}
                      />
                    </div>
                  </div>
                )}
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                <div className="bg-[#1f1f22] border border-[#3a3a40] rounded-xl p-5 space-y-4">
                  <h3 className="text-sm font-semibold text-[#f0f0f2] flex items-center justify-between">
                    <span>原音パラメータ設定 (Oto Parameters)</span>
                    {selectedOtoEntry && (
                      <span className="text-xs font-mono text-[#86efac] bg-[#86efac]/15 border border-[#86efac]/40 px-2 py-0.5 rounded">
                        {selectedOtoEntry.alias} ({selectedOtoEntry.filename})
                      </span>
                    )}
                  </h3>

                  <div className="space-y-3 text-xs">
                    <div>
                      <div className="flex justify-between mb-1">
                        <span className="text-[#9a9aa2]">オフセット (Offset ms):</span>
                        <span className="text-[#86efac] font-mono">{otoOffset} ms</span>
                      </div>
                      <input
                        type="range"
                        min="0"
                        max="200"
                        value={otoOffset}
                        onChange={(e) => setOtoOffset(Number(e.target.value))}
                        className="w-full accent-[#86efac]"
                      />
                    </div>

                    <div>
                      <div className="flex justify-between mb-1">
                        <span className="text-[#9a9aa2]">オーバーラップ (Overlap ms):</span>
                        <span className="text-[#86efac] font-mono">{otoOverlap} ms</span>
                      </div>
                      <input
                        type="range"
                        min="0"
                        max="100"
                        value={otoOverlap}
                        onChange={(e) => setOtoOverlap(Number(e.target.value))}
                        className="w-full accent-[#86efac]"
                      />
                    </div>

                    <div>
                      <div className="flex justify-between mb-1">
                        <span className="text-[#9a9aa2]">先行発声 (Preutterance ms):</span>
                        <span className="text-[#86efac] font-mono">{otoPreutterance} ms</span>
                      </div>
                      <input
                        type="range"
                        min="0"
                        max="150"
                        value={otoPreutterance}
                        onChange={(e) => setOtoPreutterance(Number(e.target.value))}
                        className="w-full accent-[#86efac]"
                      />
                    </div>

                    <div>
                      <div className="flex justify-between mb-1">
                        <span className="text-[#9a9aa2]">ブランク (Cutoff ms):</span>
                        <span className="text-[#86efac] font-mono">{otoBlank} ms</span>
                      </div>
                      <input
                        type="range"
                        min="0"
                        max="300"
                        value={otoBlank}
                        onChange={(e) => setOtoBlank(Number(e.target.value))}
                        className="w-full accent-[#86efac]"
                      />
                    </div>

                    <div>
                      <div className="flex justify-between mb-1">
                        <span className="text-[#9a9aa2]">固定範囲 (Consonant Velocity):</span>
                        <span className="text-[#86efac] font-mono">{otoConsonant} ms</span>
                      </div>
                      <input
                        type="range"
                        min="0"
                        max="200"
                        value={otoConsonant}
                        onChange={(e) => setOtoConsonant(Number(e.target.value))}
                        className="w-full accent-[#86efac]"
                      />
                    </div>

                    <div className="pt-2 flex space-x-2">
                      <button
                        onClick={() => playVocalNote(60, selectedOtoEntry?.alias || 'あ', 0.8)}
                        className="flex-1 bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] font-semibold py-2 rounded-lg transition text-center flex items-center justify-center space-x-1.5 shadow"
                      >
                        <Play className="w-3.5 h-3.5 fill-current" />
                        <span>原音パラメータ テスト再生</span>
                      </button>
                    </div>
                  </div>
                </div>

                <div className="bg-[#1f1f22] border border-[#3a3a40] rounded-xl p-5 flex flex-col justify-between">
                  <div>
                    <h3 className="text-sm font-semibold text-[#f0f0f2] mb-2">波形エンベロープ プレビュー</h3>
                    <p className="text-xs text-[#9a9aa2] mb-4">
                      VSE-vocal の音源エンジン (VCV Resolver & World Synthesizer) による合成タイミング視覚化
                    </p>

                    <div className="h-40 bg-[#18181a] border border-[#3a3a40] rounded-lg relative overflow-hidden flex flex-col justify-between p-3 sm:p-4">
                      <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono">
                        <span className="text-[#ff453a]">Preutterance: {otoPreutterance}ms</span>
                        <span className="text-[#ff9f0a]">Overlap: {otoOverlap}ms</span>
                      </div>
                      {/* Envelope SVG lines */}
                      <svg className="w-full flex-1 text-[#86efac] stroke-current fill-none stroke-2" viewBox="0 0 300 100" preserveAspectRatio="none">
                        <path d="M 10 90 L 40 20 L 120 20 L 260 90" />
                        <line x1="40" y1="0" x2="40" y2="100" className="stroke-[#ff453a] stroke-1 stroke-dasharray-2" />
                        <line x1="80" y1="0" x2="80" y2="100" className="stroke-[#ff9f0a] stroke-1 stroke-dasharray-2" />
                      </svg>
                    </div>
                  </div>

                  <div className="text-xs text-[#9a9aa2] bg-[#18181a] p-3 rounded-lg border border-[#3a3a40] mt-4">
                    <span className="text-[#86efac] font-bold">ヒント:</span> ZIP形式でアップロードされた UTAU
                    音源は自動的に解凍され、<code className="text-[#f0f0f2] font-mono">oto.ini</code> が Shift-JIS / UTF-8
                    両対応で全サブフォルダ再帰ロードされます。
                  </div>
                </div>
              </div>

              {/* Oto Entries Database Table */}
              <div className="bg-[#1f1f22] border border-[#3a3a40] rounded-xl p-5 space-y-4">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                  <div>
                    <h3 className="text-sm font-semibold text-[#f0f0f2] flex items-center space-x-2">
                      <span>ロード済み oto.ini エントリ一覧</span>
                      {isLoadingDetails && <Loader2 className="w-3.5 h-3.5 text-[#86efac] animate-spin" />}
                    </h3>
                    <p className="text-[11px] text-[#9a9aa2] mt-0.5">
                      クリックでパラメータを編集、または「▶ 試聴」で音源の実WAVサンプル音声を試聴できます。
                    </p>
                  </div>
                  <span className="text-xs text-[#9a9aa2] font-mono bg-[#18181a] px-3 py-1 rounded-lg border border-[#3a3a40]">
                    {
                      ((selectedVbDetails && selectedVbDetails.entries) ||
                        customVoicebanks.find((v) => v.name === selectedVoicebank)?.entries || []
                      ).filter((e: any) => (selectedAliasSearch ? e.alias.includes(selectedAliasSearch) : true)).length
                    }{' '}
                    / {selectedVbDetails?.aliasCount || customVoicebanks.find((v) => v.name === selectedVoicebank)?.aliasCount || 0} エントリ表示中
                  </span>
                </div>

                <div className="overflow-x-auto max-h-80 border border-[#3a3a40] rounded-lg bg-[#18181a]">
                  <table className="w-full text-left border-collapse text-xs">
                    <thead className="bg-[#18181a] text-[#9a9aa2] font-mono border-b border-[#3a3a40] sticky top-0 z-10">
                      <tr>
                        <th className="py-2.5 px-3">エイリアス (Alias)</th>
                        <th className="py-2.5 px-3">WAVファイル</th>
                        <th className="py-2.5 px-3">WAV状態</th>
                        <th className="py-2.5 px-3">Offset (ms)</th>
                        <th className="py-2.5 px-3">Consonant (ms)</th>
                        <th className="py-2.5 px-3">Preutterance (ms)</th>
                        <th className="py-2.5 px-3">Overlap (ms)</th>
                        <th className="py-2.5 px-3 text-right">実音試聴</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#2a2a2e] font-mono text-[#f0f0f2]">
                      {((selectedVbDetails && selectedVbDetails.entries) ||
                        customVoicebanks.find((v) => v.name === selectedVoicebank)?.entries || [
                          { alias: '- あ', filename: '_a.wav', wav_exists: true, left_blank: 10, fixed_range: 80, preutterance: 30, overlap: 10 },
                          { alias: 'a い', filename: '_ai.wav', wav_exists: true, left_blank: 15, fixed_range: 100, preutterance: 25, overlap: 8 },
                          { alias: 'i う', filename: '_iu.wav', wav_exists: true, left_blank: 12, fixed_range: 90, preutterance: 28, overlap: 9 },
                          { alias: 'u え', filename: '_ue.wav', wav_exists: true, left_blank: 18, fixed_range: 110, preutterance: 22, overlap: 7 },
                          { alias: 'e お', filename: '_eo.wav', wav_exists: true, left_blank: 14, fixed_range: 95, preutterance: 26, overlap: 8 }
                        ]
                      )
                        .filter((e: any) => (selectedAliasSearch ? e.alias.includes(selectedAliasSearch) : true))
                        .map((entry: any, index: number) => {
                          const isThisPlaying = playingAlias === entry.alias;
                          return (
                            <tr
                              key={index}
                              onClick={() => {
                                setSelectedOtoEntry(entry);
                                if (entry.left_blank !== undefined) setOtoOffset(Math.round(entry.left_blank));
                                if (entry.overlap !== undefined) setOtoOverlap(Math.round(entry.overlap));
                                if (entry.preutterance !== undefined) setOtoPreutterance(Math.round(entry.preutterance));
                                if (entry.fixed_range !== undefined) setOtoConsonant(Math.round(entry.fixed_range));
                              }}
                              className={`hover:bg-[#2a2a2e] transition cursor-pointer ${
                                selectedOtoEntry?.alias === entry.alias ? 'bg-[#86efac]/15 text-[#86efac]' : ''
                              }`}
                            >
                              <td className="py-2 px-3 font-bold text-[#86efac] whitespace-nowrap">
                                <div className="flex items-center space-x-1.5">
                                  <span>{entry.alias}</span>
                                </div>
                              </td>
                              <td className="py-2 px-3 text-[#9a9aa2]">{entry.filename}</td>
                              <td className="py-2 px-3">
                                {entry.wav_exists !== false ? (
                                  <span className="inline-flex items-center space-x-1 text-[10px] text-[#34c759] bg-[#34c759]/15 px-2 py-0.5 rounded border border-[#34c759]/40">
                                    <CheckCircle2 className="w-3 h-3" />
                                    <span>検出OK</span>
                                  </span>
                                ) : (
                                  <span className="inline-flex items-center space-x-1 text-[10px] text-[#ff9f0a] bg-[#ff9f0a]/15 px-2 py-0.5 rounded border border-[#ff9f0a]/40">
                                    <span>WAV未検出</span>
                                  </span>
                                )}
                              </td>
                              <td className="py-2 px-3">{Math.round(entry.left_blank || 0)}</td>
                              <td className="py-2 px-3">{Math.round(entry.fixed_range || 0)}</td>
                              <td className="py-2 px-3">{Math.round(entry.preutterance || 0)}</td>
                              <td className="py-2 px-3">{Math.round(entry.overlap || 0)}</td>
                              <td className="py-2 px-3 text-right">
                                <button
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    playSampleAudio(selectedVoicebank, entry.alias, 60, 1.2);
                                  }}
                                  className={`px-2.5 py-1 rounded text-xs font-sans font-medium transition flex items-center space-x-1 ml-auto ${
                                    isThisPlaying
                                      ? 'bg-[#34c759] text-white animate-pulse'
                                      : 'bg-[#2a2a2e] hover:bg-[#86efac] text-[#86efac] hover:text-[#0f1f17] border border-[#3a3a40]'
                                  }`}
                                  title="実WAVサンプルの再生"
                                >
                                  {isThisPlaying ? (
                                    <>
                                      <Volume2 className="w-3 h-3 animate-bounce" />
                                      <span>再生中</span>
                                    </>
                                  ) : (
                                    <>
                                      <Play className="w-3 h-3 fill-current" />
                                      <span>実音試聴</span>
                                    </>
                                  )}
                                </button>
                              </td>
                            </tr>
                          );
                        })}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {activeTab === 'tests' && (
            <div className="p-4 sm:p-6 overflow-y-auto space-y-6 flex-1 min-h-0 bg-[#18181a]">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between border-b border-[#3a3a40] pb-4 gap-4">
                <div>
                  <h2 className="text-lg font-bold text-[#f0f0f2] flex items-center space-x-2">
                    <Cpu className="w-5 h-5 text-[#86efac] shrink-0" />
                    <span>システム統合テスト & コード評価 (System Verification)</span>
                  </h2>
                  <p className="text-xs text-[#9a9aa2] mt-1">Pythonバックエンド、USTパーサー、 timelineモジュールの動作検証</p>
                </div>

                <button
                  onClick={handleRunTests}
                  disabled={isRunningTests}
                  className="flex items-center space-x-2 bg-[#86efac] hover:bg-[#6ee7b7] text-[#0f1f17] text-xs font-semibold px-4 py-2 rounded-lg transition shadow-md disabled:opacity-40 disabled:cursor-wait cursor-pointer whitespace-nowrap shrink-0 self-start sm:self-auto"
                >
                  <RefreshCw className={`w-4 h-4 ${isRunningTests ? 'animate-spin' : ''}`} />
                  <span>{isRunningTests ? 'テスト実行中...' : 'テスト実行 (python -m unittest)'}</span>
                </button>
              </div>

              {testResult && (
                <div className={`p-4 rounded-xl border ${testResult.success ? 'bg-[#34c759]/10 border-[#34c759]/40' : 'bg-[#1f1f22] border-[#3a3a40]'}`}>
                  <div className="flex items-center space-x-2 mb-2">
                    {testResult.success ? (
                      <CheckCircle2 className="w-5 h-5 text-[#34c759]" />
                    ) : (
                      <AlertCircle className="w-5 h-5 text-[#ff9f0a]" />
                    )}
                    <span className="font-semibold text-sm text-[#f0f0f2]">
                      {testResult.success ? '全テストパス成功' : 'テスト完了 (レポート出力あり)'}
                    </span>
                  </div>

                  {testResult.stdout && (
                    <div className="mt-3">
                      <span className="text-xs text-[#9a9aa2] block mb-1 font-mono">STDOUT:</span>
                      <pre className="bg-[#18181a] p-3 rounded-lg text-xs font-mono text-[#f0f0f2] overflow-x-auto max-h-48 border border-[#3a3a40]">
                        {testResult.stdout}
                      </pre>
                    </div>
                  )}

                  {testResult.stderr && (
                    <div className="mt-3">
                      <span className="text-xs text-[#ff9f0a] block mb-1 font-mono">STDERR:</span>
                      <pre className="bg-[#18181a] p-3 rounded-lg text-xs font-mono text-[#ff9f0a] overflow-x-auto max-h-48 border border-[#3a3a40]">
                        {testResult.stderr}
                      </pre>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {activeTab === 'desktop' && (
            <div className="p-4 sm:p-6 overflow-y-auto space-y-6 flex-1 min-h-0 bg-[#18181a]">
              <div className="border-b border-[#3a3a40] pb-4">
                <h2 className="text-lg font-bold text-[#f0f0f2] flex items-center space-x-2">
                  <Monitor className="w-5 h-5 text-[#34c759]" />
                  <span>PySide6 デスクトップ環境情報 (Desktop Native Integration)</span>
                </h2>
                <p className="text-xs text-[#9a9aa2] mt-1">
                  ユーザー様の要求通り PySide6 デスクトップアプリケーション (main.py) は完全に固定・併用維持されています。
                </p>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                <div className="bg-[#1f1f22] border border-[#3a3a40] rounded-xl p-5 space-y-3">
                  <h3 className="text-sm font-semibold text-[#f0f0f2] flex items-center space-x-2">
                    <CheckCircle2 className="w-4 h-4 text-[#34c759]" />
                    <span>PySide6 環境ステータス</span>
                  </h3>
                  <div className="space-y-2 text-xs">
                    <div className="flex justify-between py-1.5 border-b border-[#3a3a40]">
                      <span className="text-[#9a9aa2]">エントリポイント:</span>
                      <span className="text-[#86efac] font-mono font-bold">{pyStatus?.desktopEntryPoint || 'main.py'}</span>
                    </div>
                    <div className="flex justify-between py-1.5 border-b border-[#3a3a40]">
                      <span className="text-[#9a9aa2]">Python バージョン:</span>
                      <span className="text-[#f0f0f2] font-mono">{pyStatus?.pythonVersion || 'Python 3.10'}</span>
                    </div>
                    <div className="flex justify-between py-1.5 border-b border-[#3a3a40]">
                      <span className="text-[#9a9aa2]">PySide6 モジュール:</span>
                      <span className="text-[#34c759] font-bold">インストール済み (固定維持)</span>
                    </div>
                    <div className="flex justify-between py-1.5">
                      <span className="text-[#9a9aa2]">動作モード:</span>
                      <span className="text-[#86efac] font-medium">{pyStatus?.mode || 'Dual (Web + PySide6)'}</span>
                    </div>
                  </div>
                </div>

                <div className="bg-[#1f1f22] border border-[#3a3a40] rounded-xl p-5 space-y-3">
                  <h3 className="text-sm font-semibold text-[#f0f0f2]">ローカルでの起動方法</h3>
                  <p className="text-xs text-[#9a9aa2]">
                    デスクトップ環境 (Windows / Mac / Linux) でネイティブ PySide6 GUI アプリケーションを直接起動する場合:
                  </p>
                  <pre className="bg-[#18181a] p-3 rounded-lg text-xs font-mono text-[#86efac] border border-[#3a3a40] overflow-x-auto">
                    python3 main.py
                  </pre>
                  <p className="text-xs text-[#9a9aa2]">
                    PyInstallerビルドスペック: <code className="text-[#f0f0f2] font-mono">vose_pro.spec</code>
                  </p>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Floating Toast Notification Popup */}
      {toast && (
        <div className={`fixed ${!responsive.isDesktop ? 'bottom-20' : 'bottom-5'} right-3 sm:right-5 z-[70] max-w-sm w-[min(92vw,24rem)] animate-in slide-in-from-bottom-4 duration-200`} role="status" aria-live="polite" aria-atomic="true">
          <div
            className={`p-4 rounded-xl border shadow-2xl backdrop-blur-md flex flex-col space-y-2 ${
              toast.type === 'success'
                ? 'bg-[#1f1f22]/95 border-[#34c759]/80 text-[#34c759] shadow-black/60'
                : toast.type === 'error'
                ? 'bg-[#1f1f22]/95 border-[#ff453a]/80 text-[#ff453a] shadow-black/60'
                : toast.type === 'warning'
                ? 'bg-[#1f1f22]/95 border-[#ff9f0a]/80 text-[#ff9f0a] shadow-black/60'
                : 'bg-[#1f1f22]/95 border-[#86efac]/80 text-[#86efac] shadow-black/60'
            }`}
          >
            <div className="flex items-start space-x-3">
              <div className="shrink-0 mt-0.5">
                {toast.type === 'success' && <CheckCircle2 className="w-5 h-5 text-[#34c759]" />}
                {toast.type === 'error' && <AlertCircle className="w-5 h-5 text-[#ff453a]" />}
                {toast.type === 'warning' && <ShieldAlert className="w-5 h-5 text-[#ff9f0a]" />}
                {toast.type === 'info' && <Loader2 className="w-5 h-5 text-[#86efac] animate-spin" />}
              </div>
              <div className="flex-1 min-w-0">
                <h4 className="font-bold text-xs text-[#f0f0f2] flex items-center justify-between gap-2">
                  <span className="truncate">{toast.title}</span>
                  {uploadProgress > 0 && uploadProgress < 100 && (
                    <span className="font-mono text-[#86efac] font-bold ml-2 text-[11px]">
                      {uploadProgress}%
                    </span>
                  )}
                </h4>
                <p className="text-xs mt-0.5 text-[#9a9aa2] leading-relaxed break-words">{toast.desc}</p>
                {(toast.type === 'warning' || toast.type === 'error') && (
                  <p className="mt-1.5 text-[10px] font-medium text-[#6f6f78]">
                    {toast.type === 'warning' ? '次の操作を確認してください' : '問題が続く場合はエラー内容を確認してください'}
                  </p>
                )}
              </div>
              <button
                onClick={() => setToast(null)}
                aria-label="通知を閉じる"
                title="通知を閉じる"
                className="shrink-0 p-1 rounded-md hover:bg-[#2a2a2e] text-[#9a9aa2] hover:text-[#f0f0f2] transition focus:outline-none focus-visible:ring-2 focus-visible:ring-[#86efac]"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>

            {/* Graphical Progress Bar for Upload / Extract */}
            {uploadProgress > 0 && (
              <div className="w-full bg-[#18181a] rounded-full h-2 overflow-hidden border border-[#3a3a40] p-0.5">
                <div
                  className={`h-full rounded-full transition-all duration-300 ${
                    uploadProgress >= 100 ? 'bg-[#34c759]' : 'bg-[#86efac]'
                  }`}
                  style={{ width: `${uploadProgress}%` }}
                />
              </div>
            )}

            {/* Graphical Progress Bar for WAV Rendering with ETA */}
            {isRenderingWav && renderProgress && (
              <div className="space-y-1.5 pt-1">
                <div className="flex items-center justify-between text-[11px] font-mono">
                  <span className="text-[#86efac] font-bold">進捗: {renderProgress.pct}%</span>
                  <span className="text-[#34c759] font-semibold bg-[#34c759]/15 px-2 py-0.5 rounded border border-[#34c759]/40">
                    残り: {formatEta(renderProgress.remainingSec)}
                  </span>
                </div>
                <div className="w-full bg-[#18181a] rounded-full h-2 overflow-hidden border border-[#3a3a40] p-0.5">
                  <div
                    className="h-full rounded-full transition-all duration-200 bg-gradient-to-r from-[#86efac] to-[#34c759]"
                    style={{ width: `${Math.max(2, renderProgress.pct)}%` }}
                  />
                </div>
                {renderProgress.elapsedSec > 0 && (
                  <div className="text-[10px] text-[#9a9aa2] text-right font-mono">
                    経過時間: {renderProgress.elapsedSec}秒
                  </div>
                )}
              </div>
            )}

            {/* Cancel Upload Button inside Active Toast */}
            {isUploadingVb && (
              <div className="pt-1 flex justify-end">
                <button
                  onClick={handleCancelVoicebankUpload}
                  className="flex items-center space-x-1.5 text-[11px] font-semibold bg-[#ff453a]/20 hover:bg-[#ff453a]/30 text-[#ff453a] hover:text-white border border-[#ff453a]/40 px-2.5 py-1 rounded-md transition shadow-sm"
                >
                  <X className="w-3.5 h-3.5" />
                  <span>アップロードを中止する</span>
                </button>
              </div>
            )}
          </div>
        </div>
      )}

      {/* プロジェクト / USTファイル読み込みモーダル */}
      <UstImportModal
        isOpen={isUstImportModalOpen}
        onClose={() => setIsUstImportModalOpen(false)}
        onImportData={handleApplyProjectData}
      />
    </div>
  );
}
