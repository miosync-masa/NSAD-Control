import { useMemo } from "react";
import type { EngineName, Meta, ScorerKey, TimelineRecord } from "../types";
import { SCORERS } from "../types";
import { ENGINE_LABEL, num, rowStatus } from "../format";
import { AXIS_STYLE, EChart, type Option } from "./EChart";
import { KV, Panel } from "./Panel";

const LABEL: Record<ScorerKey, { ja: string; en: string }> = {
  jump: { ja: "跳躍", en: "JUMP" },
  gradual: { ja: "漸変", en: "GRADUAL" },
  drift: { ja: "構造ドリフト", en: "DRIFT" },
  reconstruction: { ja: "再構成", en: "RECONSTRUCTION" },
  kernel: { ja: "カーネル", en: "KERNEL" },
  structural: { ja: "構造", en: "STRUCTURAL" },
};

function hexPoints(cx: number, cy: number, r: number): string {
  return Array.from({ length: 6 }, (_, i) => {
    const angle = (Math.PI / 3) * i + Math.PI / 6;
    return `${(cx + r * Math.cos(angle)).toFixed(1)},${(cy + r * Math.sin(angle)).toFixed(1)}`;
  }).join(" ");
}

interface Props {
  records: TimelineRecord[];
  meta: Meta | null;
  engine: EngineName;
  focus: number;
  onRow: (row: number) => void;
}

/** B. Gate 1: the six observers, the combined score, the boundary, regime and unknown flag. */
export function Gate1({ records, meta, engine, focus, onRow }: Props) {
  const record = records[focus];
  const view = record?.kind === "frame" ? record[engine] : undefined;
  const gate1 = view?.gate1;
  const status = rowStatus(record, engine);
  const bounds = meta?.boundaries[engine];
  const regime = gate1?.regime;
  const thresholds = regime !== null && regime !== undefined ? bounds?.scorer_thresholds[String(regime)] : undefined;
  const boundary = meta?.boundaries.gate1_decision_boundary ?? 1;
  const reason = record?.kind === "lost" ? "未受信" : view?.hold ? "HOLD 保留" : view && !view.observable ? "観測不能" : "—";
  const regimeTag = regime !== null && regime !== undefined ? bounds?.regime_to_tag?.[String(regime)] : undefined;

  const W = 520, H = 330, cx = W / 2, cy = H / 2, R = 128, r = 46;
  const nodes = SCORERS.map((key, i) => {
    const angle = -Math.PI / 2 + (Math.PI / 3) * i;
    const value = gate1?.scorers[key] ?? null;
    const tau = thresholds?.[key] ?? null;
    const ratio = value !== null && tau ? value / tau : null;
    return { key, x: cx + R * 1.45 * Math.cos(angle), y: cy + R * Math.sin(angle), value, tau, ratio };
  });

  const option = useMemo<Option>(() => {
    const end = Math.max(focus, 0);
    const start = Math.max(0, end - 300);
    const data: [number, number | null][] = [];
    for (let row = start; row <= end; row += 1) {
      const v = records[row];
      data.push([row, v?.kind === "frame" ? v[engine]?.gate1.score ?? null : null]);
    }
    return {
      animation: false,
      grid: { left: 40, right: 12, top: 10, bottom: 20 },
      xAxis: { type: "value", min: start, max: Math.max(end, start + 10), ...AXIS_STYLE, splitLine: { show: false } },
      yAxis: { type: "value", min: 0, ...AXIS_STYLE, splitNumber: 2 },
      series: [{
        type: "line", showSymbol: false, data, connectNulls: false, lineStyle: { width: 1.2, color: "#f0a020" },
        areaStyle: { color: "rgba(240,160,32,0.08)" },
        markLine: { silent: true, symbol: "none", data: [{ yAxis: boundary }], lineStyle: { color: "#ff3b30", type: "dashed" }, label: { color: "#ff3b30", formatter: "境界 {c}", fontSize: 10, position: "insideEndTop" } },
      }],
    };
  }, [records, records.length, focus, engine, boundary]);

  const alarm = gate1?.binary === true;
  const unknown = gate1?.unknown === true;
  return (
    <Panel code="B" title="GATE 1 — 六系統観測器" subtitle={`SIX OBSERVERS · ${ENGINE_LABEL[engine]}`} tone={status.tone} className="gate1">
      <svg viewBox={`0 0 ${W} ${H}`} className={`hexnet state-${status.tone}`} role="img" aria-label="Gate 1 observer network">
        <defs>
          <pattern id="grid" width="16" height="16" patternUnits="userSpaceOnUse">
            <path d="M16 0H0V16" fill="none" stroke="#0f2a21" strokeWidth="0.6" />
          </pattern>
        </defs>
        <rect width={W} height={H} fill="url(#grid)" />
        {nodes.map((n) => {
          const lit = n.ratio !== null && n.ratio >= 1;
          return (
            <g key={`edge-${n.key}`}>
              <polyline points={`${cx},${cy} ${(cx + n.x) / 2},${cy} ${n.x},${n.y}`} className={`circuit ${lit ? "lit" : ""}`} />
            </g>
          );
        })}
        <polygon points={hexPoints(cx, cy, r + 14)} className={`core-hex ${alarm ? "alarm" : unknown ? "unknown" : ""}`} />
        <text x={cx} y={cy - 18} className="hex-cap">Σ COMBINED</text>
        <text x={cx} y={cy + 8} className="hex-big">{num(gate1?.score, 3, reason)}</text>
        <text x={cx} y={cy + 26} className="hex-cap">境界 ≥ {boundary.toFixed(1)}</text>
        {nodes.map((n) => {
          const lit = n.ratio !== null && n.ratio >= 1;
          const fill = n.ratio === null ? 0 : Math.max(0, Math.min(1, n.ratio));
          return (
            <g key={n.key} className={`node ${lit ? "lit" : ""}`}>
              <polygon points={hexPoints(n.x, n.y, r)} className="node-hex" />
              <polygon points={hexPoints(n.x, n.y, r * Math.max(0.05, fill))} className="node-fill" />
              <text x={n.x} y={n.y - 16} className="node-ja">{LABEL[n.key].ja}</text>
              <text x={n.x} y={n.y + 2} className="node-val">{num(n.value, 3, reason)}</text>
              <text x={n.x} y={n.y + 17} className="node-tau">τ {num(n.tau, 3, "—")}</text>
              <text x={n.x} y={n.y + 30} className="node-en">{LABEL[n.key].en}</text>
            </g>
          );
        })}
      </svg>
      <div className="kv-grid four">
        <KV k="状態" v={status.ja} tone={status.tone} title={status.en} />
        <KV k="BINARY (score≥1)" v={gate1 ? String(gate1.binary ?? reason) : reason} tone={alarm ? "alarm" : undefined} />
        <KV k="未知状態 UNKNOWN" v={gate1 ? String(gate1.unknown ?? reason) : reason} tone={unknown ? "unknown" : undefined} />
        <KV k="REGIME" v={regime ?? reason} title="エンジンが割り当てたレジーム番号" />
        <KV k="REGIME → TAG" v={regimeTag ?? (engine === "core" ? "(コアはタグを持たない)" : "—")} />
        <KV k="SEVERITY MARGIN" v={num(gate1?.severity_margin, 3, reason)} title="未知状態判定の余裕度（正 = 尤度下限を下回る）" />
        <KV k="COMBINED τ (regime)" v={num(regime !== null && regime !== undefined ? bounds?.combined_tau[String(regime)] : null, 3)} />
        <KV k="STATE" v={gate1?.state ?? reason} />
      </div>
      <EChart option={option} className="chart spark" onRowClick={onRow} />
      <p className="footnote">ノード塗り = 観測値 ÷ 当該レジームの観測器閾値 τ（表示上の正規化。判定はエンジンの合成スコア ≥ {boundary} のみ）。</p>
    </Panel>
  );
}
