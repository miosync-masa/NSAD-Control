import { useEffect, useRef } from "react";
import type { EngineName, Meta, TimelineRecord } from "../types";
import { rowStatus, TONE_COLOR } from "../format";

interface Props {
  records: TimelineRecord[];
  meta: Meta | null;
  engine: EngineName;
  totalRows: number;
  focus: number;
  live: boolean;
  onInspect: (row: number) => void;
}

/** Whole-stream status strip with scenario annotations; click to inspect a row. */
export function Scrubber({ records, meta, engine, totalRows, focus, live, onInspect }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const element = canvas.current;
    if (!element) return;
    const ratio = window.devicePixelRatio || 1;
    const width = element.clientWidth * ratio;
    const height = element.clientHeight * ratio;
    element.width = width;
    element.height = height;
    const ctx = element.getContext("2d");
    if (!ctx) return;
    ctx.clearRect(0, 0, width, height);
    const n = Math.max(totalRows, records.length, 1);
    const scale = width / n;
    records.forEach((record, row) => {
      const s = rowStatus(record, engine);
      ctx.fillStyle = s.tone === "normal" ? "#1d6b4a" : TONE_COLOR[s.tone];
      ctx.fillRect(row * scale, height * 0.45, Math.max(scale, 1), height * 0.55);
    });
    for (const a of meta?.scenario.annotations ?? []) {
      const y = a.kind === "command" ? 0 : a.kind === "plant_fault" ? height * 0.15 : height * 0.3;
      ctx.fillStyle = a.kind === "command" ? (a.supported ? "#2c5c4b" : "#a06d10") : a.kind === "plant_fault" ? "#a32a22" : "#56605c";
      ctx.fillRect(a.start * scale, y, (a.end - a.start) * scale - 1, height * 0.13);
    }
    ctx.fillStyle = "#f0a020";
    ctx.fillRect(focus * scale - ratio, 0, 2 * ratio, height);
  }, [records, records.length, meta, engine, totalRows, focus]);

  return (
    <div className="scrubber">
      <div className="scrub-legend">
        <span>指令</span><span>設備故障(シナリオ注記)</span><span>途絶(台本)</span><span>{engine === "core" ? "CORE" : "PHASE 2"} 運用状態</span>
      </div>
      <canvas
        ref={canvas}
        className={`scrub-canvas ${live ? "" : "inspecting"}`}
        onClick={(event) => {
          const rect = event.currentTarget.getBoundingClientRect();
          const n = Math.max(totalRows, records.length, 1);
          const row = Math.round(((event.clientX - rect.left) / rect.width) * n);
          onInspect(Math.max(0, Math.min(row, records.length - 1)));
        }}
      />
    </div>
  );
}
