import { useMemo } from "react";
import type { Meta, TimelineRecord } from "../types";
import { num, utc } from "../format";
import { AXIS_STYLE, EChart, type Option } from "./EChart";
import { KV, Panel } from "./Panel";

const WINDOW = 300;

interface Props {
  records: TimelineRecord[];
  meta: Meta | null;
  focus: number;
  live: boolean;
  speed: string;
  connection: string;
  onRow: (row: number) => void;
}

function lostAreas(records: TimelineRecord[], from: number, to: number) {
  const areas: [{ xAxis: number }, { xAxis: number }][] = [];
  let start: number | null = null;
  for (let row = from; row <= to; row += 1) {
    const lost = records[row]?.kind === "lost";
    if (lost && start === null) start = row;
    if ((!lost || row === to) && start !== null) {
      areas.push([{ xAxis: start - 0.5 }, { xAxis: (lost ? row : row - 1) + 0.5 }]);
      start = null;
    }
  }
  return areas;
}

/** A. Plant telemetry: the values handed to NSAD, row by row. */
export function Telemetry({ records, meta, focus, live, speed, connection, onRow }: Props) {
  const names = meta?.deployment.feature_names ?? [];
  const units = meta?.deployment.engine_feature_units ?? {};
  const source = meta?.scenario.source;
  const kinds = meta?.deployment.feature_kinds;
  const current = records[focus];
  const end = Math.max(focus, 0);
  const start = Math.max(0, end - WINDOW + 1);
  const lostRows = records.filter((r) => r.kind === "lost").length;

  const option = useMemo<Option>(() => {
    const rows: number[] = [];
    for (let row = start; row <= end; row += 1) rows.push(row);
    const grids = names.map((_, index) => ({
      left: 44, right: 10, top: `${(index / names.length) * 100 + 1.5}%`, height: `${Math.max(0.5, 85 / names.length)}%`,
    }));
    return {
      animation: false,
      grid: grids,
      tooltip: { trigger: "axis", backgroundColor: "#06110d", borderColor: "#2f5d4c", textStyle: { color: "#d8e8df", fontFamily: "IBM Plex Mono", fontSize: 11 } },
      xAxis: names.map((_, index) => ({
        type: "value", gridIndex: index, min: start, max: Math.max(end, start + 10),
        ...AXIS_STYLE, axisLabel: { ...AXIS_STYLE.axisLabel, show: index === names.length - 1 }, splitLine: { show: false },
      })),
      yAxis: names.map((_, index) => ({ type: "value", gridIndex: index, scale: true, splitNumber: 2, ...AXIS_STYLE })),
      series: names.map((name, index) => ({
        id: name, name, type: "line", xAxisIndex: index, yAxisIndex: index, showSymbol: false, connectNulls: false,
        lineStyle: { width: 1.2, color: kinds?.[name] === "counter" ? "#f0a020" : "#59e0a0" },
        data: rows.map((row) => [row, records[row]?.engine_input?.[index] ?? null]),
        markArea: { silent: true, itemStyle: { color: "rgba(140,150,150,0.18)" }, data: lostAreas(records, start, end) },
        markLine: { silent: true, symbol: "none", lineStyle: { color: "#f0a020", type: "dashed", width: 1 }, label: { show: false }, data: live ? [] : [{ xAxis: focus }] },
      })),
    };
  }, [records, records.length, start, end, names, kinds, focus, live]);

  return (
    <Panel code="A" title="設備テレメトリ" subtitle="PLANT TELEMETRY · ENGINE INPUT" className="telemetry"
      right={<span className="origin-tag">{meta?.scenario.origin === "synthetic" ? "SYNTHETIC DATA" : source ? "REAL DATA REPLAY" : ""}</span>}>
      <div className="kv-grid two">
        <KV k="設備ID / STREAM" v={meta?.stream_id ?? "—"} full={meta?.stream_id} />
        <KV k={source ? "原記録 ID" : "元 FRAME ID"} v={current?.source_id ?? current?.frame_id ?? (current ? "未受信" : "—")} />
        <KV k={source ? source.time_origin : "採取時刻 (UTC)"} v={source ? `${current?.timestamp ?? "—"} s` : utc(current?.timestamp)} />
        <KV k="指令タグ" v={current?.tag ?? "—"} />
        <KV k="取得状態" v={connection === "open" ? (current?.kind === "lost" ? "模擬途絶 · SIMULATED OUTAGE" : source ? "記録再生" : "受信中") : "接続断 · 以下は履歴"} tone={connection !== "open" || current?.kind === "lost" ? "void" : "normal"} />
        <KV k="再生速度" v={speed} />
        <KV k="欠損行" v={`${lostRows} rows`} tone={lostRows ? "hold" : undefined} />
        <KV k="表示行" v={connection !== "open" ? `履歴 · ${focus}` : live ? `LIVE · ${focus}` : `INSPECT · ${focus}`} tone={live && connection === "open" ? undefined : "hold"} />
      </div>
      <div className="telemetry-labels" style={names.length > 6 ? { minHeight: names.length * 50 } : undefined}>
        {names.map((name, index) => (
          <div key={name} className="tl-label" style={{ top: `${(index / names.length) * 100}%` }}>
            <span>{name}</span>
            <span className="unit">{units[name]}</span>
            {source && <span>raw {num(current?.raw?.[index] ?? null, 2)} {meta?.deployment.feature_units[name]}</span>}
            <span className="val">{num(current?.engine_input?.[index] ?? null, 2, current?.kind === "lost" ? "NO SIG" : "—")}</span>
          </div>
        ))}
        <EChart option={option} className="chart telemetry-chart" onRowClick={onRow} />
      </div>
      <p className="footnote">{source ? `参照 [${source.reference.join(", ")}) · 評価 [${source.evaluation.join(", ")}) · ${source.tag_source ?? "指令なし"}` : "energy_counter は CausalRateTransformer で kW に変換した値を表示（エンジン入力そのもの）。灰色帯 = 未受信行。"}</p>
    </Panel>
  );
}
