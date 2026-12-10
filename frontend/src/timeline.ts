// Time-consistent views of the delivered timeline.
//
// Every engine result is tied to the row at which the engine *returned* it.  When the
// operator inspects row N, a panel may only show what had been returned at or before
// row N; a diagnosis, a notification decision or an outage recovery returned later did
// not exist yet at that point.  These helpers are pure (no React, no DOM) so that they
// can be tested directly with `node --test`.

import type { DecisionEvent, EngineName, EpisodeEvent, Gate2View, IncidentEvent, TimelineRecord } from "./types";

export interface EpisodeEntry {
  key: string;
  engine: EngineName;
  channel: "realtime" | "retrospective";
  episode?: EpisodeEvent;
  decision?: DecisionEvent;
  episodeReturnedRow?: number;
  episodeReturnedWall?: string;
  decisionReturnedRow?: number;
  decisionReturnedWall?: string;
}

export type Incident = IncidentEvent["incident"];

/** One incident state per row at which an outage event updated it, oldest first. */
export type IncidentHistory = Map<string, { row: number; incident: Incident }[]>;

/**
 * The row up to which information is known.  LIVE includes the finite end row, whose
 * flush may return the last notification candidates (M06); INSPECT is the inspected row.
 */
export function knownRow(rows: number, inspect: number | null): number {
  const head = rows - 1;
  return inspect === null || inspect > head ? head : inspect;
}

/** An entry as it was known at row `known`: parts returned later are removed. */
export function entryKnownAt(entry: EpisodeEntry, known: number): EpisodeEntry | undefined {
  const episodeKnown = entry.episode !== undefined && (entry.episodeReturnedRow ?? Infinity) <= known;
  const decisionKnown = entry.decision !== undefined && (entry.decisionReturnedRow ?? Infinity) <= known;
  if (!episodeKnown && !decisionKnown) return undefined;
  return {
    ...entry,
    episode: episodeKnown ? entry.episode : undefined,
    episodeReturnedRow: episodeKnown ? entry.episodeReturnedRow : undefined,
    episodeReturnedWall: episodeKnown ? entry.episodeReturnedWall : undefined,
    decision: decisionKnown ? entry.decision : undefined,
    decisionReturnedRow: decisionKnown ? entry.decisionReturnedRow : undefined,
    decisionReturnedWall: decisionKnown ? entry.decisionReturnedWall : undefined,
  };
}

export function episodesKnownAt(episodes: Iterable<EpisodeEntry>, known: number): EpisodeEntry[] {
  const result: EpisodeEntry[] = [];
  for (const entry of episodes) {
    const view = entryKnownAt(entry, known);
    if (view) result.push(view);
  }
  return result;
}

export function lastReturnedRow(entry: EpisodeEntry): number {
  return Math.max(entry.episodeReturnedRow ?? -1, entry.decisionReturnedRow ?? -1);
}

/** The diagnosed realtime episode of `engine` covering `row`, else the latest one, known at `known`. */
export function diagnosisKnownAt(
  episodes: Iterable<EpisodeEntry>, engine: EngineName, row: number, known: number,
): EpisodeEntry | undefined {
  let covering: EpisodeEntry | undefined;
  let latest: EpisodeEntry | undefined;
  for (const entry of episodesKnownAt(episodes, known)) {
    if (entry.engine !== engine || !entry.episode) continue;
    const start = entry.episode.start.row ?? Infinity;
    const end = entry.episode.end.row ?? -Infinity;
    if (start <= row && row <= end && (!covering || entry.channel === "realtime")) covering = entry;
    if (entry.channel === "realtime"
      && (!latest || (entry.episodeReturnedRow ?? 0) >= (latest.episodeReturnedRow ?? 0))) latest = entry;
  }
  return covering ?? latest;
}

/** Each incident in the state of its last update at or before `known`. */
export function incidentsKnownAt(history: IncidentHistory, known: number): Incident[] {
  const result: Incident[] = [];
  for (const states of history.values()) {
    let found: Incident | undefined;
    for (const state of states) {
      if (state.row <= known) found = state.incident;
      else break;
    }
    if (found) result.push(found);
  }
  return result;
}

export type Stage2Reading =
  | { kind: "unobservable" }
  | { kind: "value"; value: number; realtime: "evaluated" | "zero_ambiguous" };

/**
 * Stage 2 of one frame.  The engine's zero-horizon `realtime_stage2_ratio` is reset to 0
 * for every frame and raised only by a Stage 2 evaluation decided at that frame, so a
 * positive value proves an evaluation now, while an exact 0 cannot tell "not evaluated
 * now" from "evaluated and exactly zero" through the public output.  The allocator work
 * count of the processing call (which includes causal look-back to earlier frames) is a
 * different quantity and never decides whether the current frame was evaluated.
 */
export function stage2Reading(g2: Gate2View | undefined, observable: boolean): Stage2Reading {
  if (!observable || !g2 || g2.stage2_ratio === null || !Number.isFinite(g2.stage2_ratio)) {
    return { kind: "unobservable" };
  }
  return { kind: "value", value: g2.stage2_ratio, realtime: g2.stage2_ratio > 0 ? "evaluated" : "zero_ambiguous" };
}

/** Work of the processing call, kept separate from the current-frame reading. */
export function stage2Work(g2: Gate2View | undefined): { stage2: number | null; audit: number | null } {
  return { stage2: g2?.stage2_evaluations ?? null, audit: g2?.audit_evaluations ?? null };
}

/** Text that marks every value as history while the backend link is down (M05). */
export function staleNotice(connected: boolean, lastRow: number | null, lastWall: string | null): string | null {
  if (connected) return null;
  const row = lastRow === null ? "—" : String(lastRow);
  const wall = lastWall ? lastWall.replace("T", " ").slice(0, 19) + "Z" : "—";
  return `接続断 — 表示は履歴（最終受信 row ${row} · 返却 ${wall}）。現在の設備状態ではありません`;
}

/**
 * Phase 2 alarm rows up to and including row `known`, split by the display-only
 * transition window: the same basis as the session tallies, but at the inspected
 * row instead of the whole session (an INSPECT view must not show later rows).
 */
export function phase2AlarmRowsAt(
  records: readonly TimelineRecord[],
  known: number,
): { transition: number; steady: number; transitionRows: number; steadyRows: number } {
  const out = { transition: 0, steady: 0, transitionRows: 0, steadyRows: 0 };
  const last = Math.min(known, records.length - 1);
  for (let row = 0; row <= last; row += 1) {
    const record = records[row];
    const view = record?.kind === "frame" ? record.phase2 : undefined;
    if (!view?.observable) continue;
    const alarm = view.status === "OBSERVED_ALARM" ? 1 : 0;
    if (record.in_transition_window) {
      out.transitionRows += 1;
      out.transition += alarm;
    } else {
      out.steadyRows += 1;
      out.steady += alarm;
    }
  }
  return out;
}
