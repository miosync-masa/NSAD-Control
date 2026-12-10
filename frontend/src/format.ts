import type { EngineName, IncidentEvent, OperationalStatus, TimelineRecord } from "./types";

export const ENGINE_LABEL: Record<EngineName, string> = { core: "CORE", phase2: "PHASE 2" };

export interface StatusStyle {
  ja: string;
  en: string;
  tone: "normal" | "alarm" | "unknown" | "hold" | "void";
}

// Display of the engine's own operational status.  Nothing here re-decides a status.
export const STATUS: Record<OperationalStatus | "LOST" | "END" | "NO_DATA", StatusStyle> = {
  OBSERVED_NORMAL: { ja: "観測正常", en: "OBSERVED NORMAL", tone: "normal" },
  OBSERVED_ALARM: { ja: "逸脱検知", en: "OBSERVED ALARM", tone: "alarm" },
  OBSERVED_UNKNOWN_REGIME: { ja: "未知状態", en: "UNKNOWN REGIME", tone: "unknown" },
  REFERENCE_INSUFFICIENT_HOLD: { ja: "参照不足", en: "REFERENCE HOLD", tone: "hold" },
  CONTEXT_UNSEEN_OR_THIN_HOLD: { ja: "判定保留", en: "CONTEXT HOLD", tone: "hold" },
  UNOBSERVABLE_MISSING_VALUE: { ja: "観測不能", en: "UNOBSERVABLE", tone: "void" },
  COMM_LOSS_GAP: { ja: "通信途絶", en: "COMM LOSS GAP", tone: "void" },
  REJECTED_DUPLICATE_INPUT: { ja: "重複入力棄却", en: "REJECTED DUPLICATE", tone: "void" },
  REJECTED_OUT_OF_ORDER: { ja: "順序逆転棄却", en: "REJECTED OUT OF ORDER", tone: "void" },
  LOST: { ja: "通信途絶", en: "NO SIGNAL · ROW NOT RECEIVED", tone: "void" },
  END: { ja: "観測終了", en: "STREAM END · FLUSHED", tone: "void" },
  NO_DATA: { ja: "待機", en: "NO OBSERVATION", tone: "void" },
};

export function rowStatus(record: TimelineRecord | undefined, engine: EngineName): StatusStyle {
  if (!record) return STATUS.NO_DATA;
  if (record.kind === "lost") return STATUS.LOST;
  if (record.kind === "end") return STATUS.END;
  const view = record[engine];
  return view ? STATUS[view.status] : STATUS.NO_DATA;
}

export const TONE_COLOR: Record<StatusStyle["tone"], string> = {
  normal: "#3fd28a",
  alarm: "#ff3b30",
  unknown: "#ff8a1f",
  hold: "#f0c040",
  void: "#5b6b64",
};

/** A number for display; `null` is shown by the caller's reason text, never as 0. */
export function num(value: number | null | undefined, digits = 3, reason = "—"): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return reason;
  const abs = Math.abs(value);
  if (abs !== 0 && (abs >= 1e5 || abs < 1e-3)) return value.toExponential(2);
  return value.toFixed(digits);
}

export function flag(value: boolean | null | undefined, reason = "—"): string {
  if (value === null || value === undefined) return reason;
  return value ? "TRUE" : "FALSE";
}

export function utc(timestamp: number | null | undefined): string {
  if (timestamp === null || timestamp === undefined) return "—";
  return new Date(timestamp * 1000).toISOString().replace("T", " ").replace(".000Z", "Z");
}

export function shortHash(value: string | null | undefined, length = 12): string {
  return value ? `${value.slice(0, length)}…` : "—";
}

export function bytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return value > 1024 * 1024 ? `${(value / 1024 / 1024).toFixed(2)} MiB` : `${(value / 1024).toFixed(1)} KiB`;
}

export function wallTime(iso: string | null | undefined): string {
  return iso ? iso.replace("T", " ").slice(0, 23) + "Z" : "—";
}

const DROPPED_BASIS: Record<string, string> = {
  engine_estimate: "推定 · NSAD dropped_frames_estimate",
  frame_id_gap: "frame ID 差分",
  elapsed_time_estimate: "推定 · 経過時間÷周期（復旧前）",
};

/** Dropped frames with the basis of the count; an estimate is never shown as a count. */
export function droppedText(incident: IncidentEvent["incident"]): string {
  if (incident.dropped_frames === null) return "?";
  const basis = incident.dropped_frames_basis ? DROPPED_BASIS[incident.dropped_frames_basis] : null;
  return `${incident.dropped_frames}${basis ? ` (${basis})` : incident.dropped_frames_is_estimate ? " (推定)" : ""}`;
}
