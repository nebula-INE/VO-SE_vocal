import React from 'react';
import { parsePitchBend } from '../utils/pitchCurve';

export interface GhostTrackOverlayProps {
  ghostTracks: {
    id: string;
    name: string;
    color?: string;
    notes: any[];
  }[];
  totalTicks: number;
  rowHeightPx: number;
  pixelsPerBeat?: number;
  visibleStartTick?: number;
  visibleEndTick?: number;
}

const DEFAULT_GHOST_COLORS = ['#0a84ff', '#ff9f0a', '#34c759', '#af52de', '#5ac8fa', '#ff375f'];

export const GhostTrackOverlay: React.FC<GhostTrackOverlayProps> = ({
  ghostTracks,
  totalTicks,
  rowHeightPx,
  pixelsPerBeat = 80,
  visibleStartTick,
  visibleEndTick,
}) => {
  if (ghostTracks.length === 0) return null;

  return (
    <div className="vose-ghost-track-overlay absolute inset-0 pointer-events-none z-[5] overflow-hidden">
      {ghostTracks.map((gt, tIdx) => {
        const color = gt.color || DEFAULT_GHOST_COLORS[tIdx % DEFAULT_GHOST_COLORS.length];
        const notesToRender = (visibleStartTick !== undefined && visibleEndTick !== undefined)
          ? gt.notes.filter((note) => (note.tick + (note.length || 480)) >= visibleStartTick && note.tick <= visibleEndTick)
          : gt.notes;

        return (
          <React.Fragment key={gt.id}>
            {notesToRender.map((note) => {
              const rowIdx = 84 - note.noteNum;
              const topPos = rowIdx * rowHeightPx;
              const leftPct = (note.tick / totalTicks) * 100;
              const noteLen = Math.max(1, note.length || 0);
              const noteWidthPx = (noteLen / 480) * pixelsPerBeat;
              const widthPct = (noteLen / totalTicks) * 100;
              const showLyric = noteWidthPx >= 28 && rowHeightPx >= 12 && Boolean(note.lyric);

              return (
                <div
                  key={note.id}
                  className="vose-ghost-note absolute rounded-[3px] border border-dashed flex items-center pl-1 pr-0.5 text-[9px] font-medium overflow-hidden"
                  style={{
                    top: `${topPos + 1}px`,
                    height: `${Math.max(4, rowHeightPx - 2)}px`,
                    left: `${leftPct}%`,
                    width: `${widthPct}%`,
                    minWidth: '2px',
                    backgroundColor: `${color}2a`,
                    borderColor: `${color}91`,
                    color: color,
                  }}
                >
                  {showLyric && (
                    <span className="truncate leading-none brightness-125">{note.lyric}</span>
                  )}
                </div>
              );
            })}
          </React.Fragment>
        );
      })}
    </div>
  );
};

export default GhostTrackOverlay;
