import { useMemo } from "react";
import type { ControlEntry, TimelineRecord } from "../types";
import { num } from "../format";
import { AXIS_STYLE, EChart, type Option } from "./EChart";
import { KV, Panel } from "./Panel";

interface Props {
  records: TimelineRecord[];
  control: ControlEntry[];
  focus: number;
  live: boolean;
  totalRows: number;
  onRow: (row: number) => void;
}

function spans(records: TimelineRecord[], test: (r: TimelineRecord) => boolean) {
  const out: [{ xAxis: number }, { xAxis: number }][] = [];
  let start: number | null = null;
  records.forEach((record, row) => {
    const on = test(record);
    if (on && start === null) start = row;
    if (!on && start !== null) {
      out.push([{ xAxis: start - 0.5 }, { xAxis: row - 0.5 }]);
      start = null;
    }
  });
  if (start !== null) out.push([{ xAxis: start - 0.5 }, { xAxis: records.length - 0.5 }]);
  return out;
}

/** E. frozen_cumulative_ledger of both engines, with HOLD, outages, epochs and checkpoints. */
export function Ledger({ records, control, focus, live, totalRows, onRow }: Props) {
  const option = useMemo<Option>(() => {
    const core = records.map((r) => [r.row, r.kind === "frame" ? r.core?.ledger ?? null : null]);
    const p2 = records.map((r) => [r.row, r.kind === "frame" ? r.phase2?.ledger ?? null : null]);
    const marks = control
      .filter((c) => ["checkpoint_saved", "restored", "seek", "session_started"].includes(c.type))
      .map((c) => ({
        xAxis: c.row,
        lineStyle: { color: c.type === "restored" ? "#ff8a1f" : c.type === "seek" ? "#7fb0ff" : "#3fd28a", type: "dotted" },
        label: { formatter: c.type === "checkpoint_saved" ? "CKPT" : c.type === "restored" ? "RESTORE" : c.type === "seek" ? "SEEK" : "START", color: "#9fb8ae", fontSize: 9 },
      }));
    return {
      animation: false,
      legend: { show: false },
      grid: { left: 52, right: 14, top: 18, bottom: 22 },
      tooltip: { trigger: "axis", backgroundColor: "#06110d", borderColor: "#2f5d4c", textStyle: { color: "#d8e8df", fontFamily: "IBM Plex Mono", fontSize: 11 } },
      xAxis: { type: "value", min: 0, max: Math.max(totalRows, records.length), ...AXIS_STYLE, splitLine: { show: false } },
      yAxis: { type: "value", scale: true, ...AXIS_STYLE, splitNumber: 3 },
      series: [
        {
          id: "core", name: "CORE", type: "line", showSymbol: false, connectNulls: false, data: core,
          lineStyle: { color: "#59e0a0", width: 1.4 },
          markArea: { silent: true, itemStyle: { color: "rgba(140,150,150,0.16)" }, data: spans(records, (r) => r.kind === "lost") },
          markLine: { silent: true, symbol: "none", data: [...marks, ...(live ? [] : [{ xAxis: focus, lineStyle: { color: "#f0a020" }, label: { formatter: "INSPECT", color: "#f0a020", fontSize: 9 } }])] },
        },
        {
          id: "phase2", name: "PHASE 2", type: "line", showSymbol: false, connectNulls: false, data: p2,
          lineStyle: { color: "#f0a020", width: 1.4 },
          markArea: { silent: true, itemStyle: { color: "rgba(240,192,64,0.12)" }, data: spans(records, (r) => r.kind === "frame" && r.phase2?.status === "CONTEXT_UNSEEN_OR_THIN_HOLD") },
        },
      ],
    };
  }, [records, records.length, control, control.length, focus, live, totalRows]);

  const record = records[focus];
  const continuity = [...control].reverse().find((c) => c.type === "ledger_continuity");
  const epochs = new Set(records.map((r) => r.epoch_id));
  return (
    <Panel code="E" title="累積逸脱台帳" subtitle="FROZEN CUMULATIVE LEDGER" className="ledger"
      right={<span className="legend"><i className="sw core" />CORE <i className="sw p2" />PHASE 2 <i className="sw hold" />HOLD <i className="sw lost" />未受信</span>}>
      <div className="kv-grid four">
        <KV k="CORE 台帳" v={num(record?.core?.ledger, 3, !record ? "—" : record.kind === "lost" ? "未受信" : record.kind === "end" ? "終了" : "観測不能 (NaN)")} />
        <KV k="PHASE 2 台帳" v={num(record?.phase2?.ledger, 3, record?.kind === "lost" ? "未受信" : "—")} />
        <KV k="エポック" v={[...epochs].join(", ") || "—"} title="(stream_id, epoch_id, 内部有効観測指数) で継続性を管理" />
        <KV k="復元後連続性" v={continuity ? (continuity.non_decreasing ? `非減少 ✓ (row ${continuity.row})` : "不連続 ✗") : "復元なし"}
          tone={continuity && !continuity.non_decreasing ? "alarm" : undefined} />
      </div>
      <EChart option={option} className="chart ledger-chart" onRowClick={onRow} />
    </Panel>
  );
}
