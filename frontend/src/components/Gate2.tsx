import type { EngineName, Meta, SpatialVerdict, TimelineRecord } from "../types";
import type { EpisodeEntry } from "../store";
import { ENGINE_LABEL, num } from "../format";
import { KV, Panel } from "./Panel";

const AXES = [
  { key: "location", ja: "位置", en: "LOCATION" },
  { key: "variance", ja: "分散", en: "VARIANCE" },
  { key: "coupling", ja: "結合", en: "COUPLING" },
  { key: "temporal", ja: "時間", en: "TEMPORAL" },
] as const;

/** Largest |z| among a path's components of one axis, with the component that has it. */
function axisPeak(z: Record<string, number | null> | undefined, axis: string) {
  if (!z) return null;
  let best: { name: string; value: number } | null = null;
  for (const [name, value] of Object.entries(z)) {
    if (!name.startsWith(axis) || value === null || !Number.isFinite(value)) continue;
    if (!best || Math.abs(value) > Math.abs(best.value)) best = { name, value };
  }
  return best;
}

function deviated(list: string[] | undefined, axis: string): boolean {
  return Boolean(list?.some((name) => name.startsWith(axis)));
}

function zClass(value: number | null | undefined): string {
  if (value === null || value === undefined) return "z-none";
  const a = Math.abs(value);
  return a >= 3 ? "z-hi" : a >= 2 ? "z-mid" : "z-lo";
}

interface Props {
  records: TimelineRecord[];
  meta: Meta | null;
  engine: EngineName;
  focus: number;
  diagnosed: EpisodeEntry | undefined;
  onEpisode: (key: string) => void;
}

/** C. Gate 2: Stage 1 / Stage 2 / audit and the four diagnostic axes of the last diagnosis. */
export function Gate2({ records, meta, engine, focus, diagnosed, onEpisode }: Props) {
  const record = records[focus];
  const view = record?.kind === "frame" ? record[engine] : undefined;
  const g2 = view?.gate2;
  const names = meta?.deployment.feature_names ?? [];
  const reason = record?.kind === "lost" ? "未受信" : view?.hold ? "HOLD 保留" : view && !view.observable ? "観測不能" : "—";
  const stage2Ran = (g2?.stage2_evaluations ?? 0) > 0;
  const auditRan = (g2?.audit_evaluations ?? 0) > 0;
  const boundary = meta?.boundaries.gate2_decision_boundary ?? 1;
  const verdict = diagnosed?.episode?.record.spatial_verdict as SpatialVerdict | null | undefined;
  const dominant = g2?.dominant_sensor;
  const sign = g2?.dominant_sign;

  const ratioBar = (label: string, value: number | null | undefined, ran: boolean, note: string) => {
    const shown = ran ? value : null;
    const width = shown === null || shown === undefined ? 0 : Math.min(100, (shown / (boundary * 2)) * 100);
    return (
      <div className="ratio-row">
        <span className="ratio-label">{label}</span>
        <div className={`ratio-track ${ran ? "" : "not-run"}`}>
          <div className={`ratio-fill ${shown !== null && shown !== undefined && shown >= boundary ? "over" : ""}`} style={{ width: `${width}%` }} />
          <div className="ratio-boundary" style={{ left: "50%" }} />
        </div>
        <span className="ratio-val">{ran ? num(shown, 3, reason) : note}</span>
      </div>
    );
  };

  return (
    <Panel code="C" title="GATE 2 — 構造診断" subtitle={`STRUCTURAL DIAGNOSIS · ${ENGINE_LABEL[engine]}`} className="gate2">
      <div className="ratios">
        {ratioBar("STAGE 1 比", g2?.stage1_ratio, Boolean(view?.observable), reason)}
        {ratioBar("STAGE 2 比", g2?.stage2_ratio, stage2Ran, view?.observable ? "未実行" : reason)}
        {ratioBar("REALTIME 比", g2?.realtime_ratio, Boolean(view?.observable), reason)}
      </div>
      <div className="kv-grid four">
        <KV k="REALTIME 判定" v={view?.observable ? String(g2?.flagged) : reason} tone={g2?.flagged ? "alarm" : undefined} />
        <KV k="STAGE 2 判定" v={stage2Ran ? String(g2?.stage2_flagged) : view?.observable ? "未実行" : reason} tone={g2?.stage2_flagged ? "alarm" : undefined} />
        <KV k="監査 AUDIT" v={auditRan ? `実行 · ${String(g2?.audit_flagged)}` : view?.observable ? "未実行" : reason} tone={g2?.audit_flagged ? "alarm" : undefined} />
        <KV k="STAGE2 / 監査 評価数" v={view?.observable ? `${g2?.stage2_evaluations ?? 0} / ${g2?.audit_evaluations ?? 0}` : reason}
          title="公開カウンタ cumulative_*_fraction × cumulative_valid_frames の差分（因果的遡及評価を含む）" />
        <KV k="支配的センサー" v={dominant !== null && dominant !== undefined ? names[dominant] ?? `#${dominant}` : reason} />
        <KV k="符号" v={sign === null || sign === undefined ? reason : sign > 0 ? "＋ 正方向" : sign < 0 ? "－ 負方向" : "0"} />
        <KV k="安定化レジーム" v={g2?.stabilized_regime ?? reason} />
        <KV k="判定境界" v={`ratio ≥ ${boundary}`} />
      </div>

      <div className="diag-head">
        <span>四診断軸 · 直近の確定診断</span>
        {diagnosed?.episode ? (
          <button className="link" onClick={() => onEpisode(diagnosed.key)}>
            EP {diagnosed.episode.record.episode_id} · 返却 row {diagnosed.episodeReturnedRow} · {verdict?.outcome ?? "診断なし"}
          </button>
        ) : (
          <span className="muted">未実行 — 診断はエピソード確定時のみ</span>
        )}
      </div>
      <table className="diag-matrix">
        <thead>
          <tr><th>AXIS</th><th>PATH A |z|max</th><th>PATH B |z|max</th><th>逸脱成分</th></tr>
        </thead>
        <tbody>
          {AXES.map((axis) => {
            const a = axisPeak(verdict?.path_a_z, axis.key);
            const b = axisPeak(verdict?.path_b_z, axis.key);
            const dev = deviated(verdict?.deviated_components_a, axis.key) || deviated(verdict?.deviated_components_b, axis.key);
            const missing = !diagnosed?.episode ? "未実行" : !diagnosed.episode.diagnosis_available || !verdict ? "観測不能" : "提供なし";
            return (
              <tr key={axis.key} className={dev ? "dev" : ""}>
                <td><b>{axis.ja}</b> <span className="muted">{axis.en}</span></td>
                <td className={zClass(a?.value)} title={a?.name}>{a ? num(a.value, 2) : missing}</td>
                <td className={zClass(b?.value)} title={b?.name}>{b ? num(b.value, 2) : missing}</td>
                <td>{verdict ? (dev ? "DEVIATED" : "—") : missing}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <table className="sensor-matrix">
        <thead>
          <tr><th>SENSOR z</th>{names.map((n) => <th key={n}>{n.replace("_", " ")}</th>)}</tr>
        </thead>
        <tbody>
          {(["sensor_location_z", "sensor_variance_z", "sensor_temporal_z"] as const).map((field) => (
            <tr key={field}>
              <td>{field.replace("sensor_", "").replace("_z", "")}</td>
              {names.map((n, i) => {
                const value = verdict?.[field]?.[i] ?? null;
                return <td key={n} className={zClass(value)}>{verdict?.[field] ? num(value, 1, "—") : "未提供"}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="footnote">z 値は SpatialMomentVerdict（エピソード単位）をそのまま表示。フレーム毎の四軸値はエンジンが提供しないため表示しない。</p>
    </Panel>
  );
}
