import type { Meta, Status, TimelineRecord } from "../types";
import type { TagSwitch } from "../store";
import { flag, num, rowStatus } from "../format";
import { phase2AlarmRowsAt } from "../timeline";
import { KV, Panel } from "./Panel";

interface Props {
  records: TimelineRecord[];
  meta: Meta | null;
  status: Status | null;
  focus: number;
  switches: TagSwitch[];
  onRow: (row: number) => void;
}

/** D. Phase 2: command-conditioned observation, HOLD and the side-by-side comparison with the core. */
export function Phase2({ records, meta, focus, switches, onRow }: Props) {
  const record = records[focus];
  const core = record?.kind === "frame" ? record.core : undefined;
  const p2 = record?.kind === "frame" ? record.phase2 : undefined;
  const supported = meta?.deployment.supported_tags ?? [];
  const hold = p2?.status === "CONTEXT_UNSEEN_OR_THIN_HOLD";
  const sCore = rowStatus(record, "core");
  const sP2 = rowStatus(record, "phase2");
  // Counted up to the inspected row, not the session totals (re-audit Minor: INSPECT must
  // not show alarm rows that had not been returned yet).
  // Not memoised: the record array is mutated in place by rewinds, so identity is no key.
  const alarms = phase2AlarmRowsAt(records, focus);
  const window = meta?.transition_window_rows ?? 60;
  const regimeTag = p2?.gate1.regime !== null && p2?.gate1.regime !== undefined
    ? meta?.boundaries.phase2.regime_to_tag?.[String(p2.gate1.regime)] : undefined;
  const visible = switches.filter((s) => s.row <= focus).slice(-6).reverse();

  const rows: [string, string, string][] = [
    ["運用状態", `${sCore.ja}`, `${sP2.ja}`],
    ["合成スコア", num(core?.gate1.score, 3, sCore.ja), num(p2?.gate1.score, 3, sP2.ja)],
    ["BINARY", flag(core?.gate1.binary, sCore.ja), flag(p2?.gate1.binary, sP2.ja)],
    ["未知状態", flag(core?.gate1.unknown, sCore.ja), flag(p2?.gate1.unknown, sP2.ja)],
    ["REGIME", String(core?.gate1.regime ?? sCore.ja), `${p2?.gate1.regime ?? sP2.ja}${regimeTag ? ` (${regimeTag})` : ""}`],
    ["STAGE 1 比", num(core?.gate2.stage1_ratio, 3, sCore.ja), num(p2?.gate2.stage1_ratio, 3, sP2.ja)],
    ["累積台帳", num(core?.ledger, 2, sCore.ja), num(p2?.ledger, 2, sP2.ja)],
    ["正常確認", flag(core?.normal_confirmed, "—"), flag(p2?.normal_confirmed, "—")],
    ["候補エピソード中", flag(core?.in_candidate_episode, sCore.ja), flag(p2?.in_candidate_episode, sP2.ja)],
    ["有効観測指数", String(core?.valid_index ?? "未加算"), String(p2?.valid_index ?? "未加算")],
  ];

  return (
    <Panel code="D" title="PHASE 2 — 指令条件付き観測" subtitle="COMMAND-CONDITIONED OBSERVATION" tone={hold ? "hold" : undefined} className="phase2">
      <div className="tag-strip">
        <div className={`tag-now ${record?.tag_supported === false ? "unseen" : ""}`}>
          <span className="cap">現在の指令タグ</span>
          <span className="tag-name">{record?.tag ?? "—"}</span>
          <span className="cap">{record?.tag_supported === false ? "参照に存在しないタグ · 代用判定なし" : record?.tag ? "支持済みタグ" : ""}</span>
        </div>
        <div className="tag-list">
          <span className="cap">支持済みタグ (参照)</span>
          {supported.map((tag) => (
            <span key={tag} className={`tag-chip ${tag === record?.tag ? "on" : ""}`}>{tag}</span>
          ))}
        </div>
        <div className={`hold-box ${hold ? "on" : ""}`}>
          <span className="hold-ja">{hold ? "HOLD 保留中" : "HOLD なし"}</span>
          <span className="cap">{hold ? "台帳は保持 · 有効観測指数は進まない" : `参照レジーム ${meta?.boundaries.phase2.arm ?? ""}`}</span>
        </div>
      </div>
      <div className="kv-grid three">
        <KV k="切替後経過行" v={record?.rows_since_supported_switch ?? "—"} />
        <KV k={`遷移窓 (${window}行)`} v={record?.in_transition_window ? "遷移窓内" : "定常"} tone={record?.in_transition_window ? "hold" : undefined}
          title="エンジンには切替直後のデバウンスがない（仕様 §10.10/10.11）。表示上の集計区分のみ。" />
        <KV k={`Phase 2 警報行 遷移/定常 (row ${focus}まで)`} v={record ? `${alarms.transition} / ${alarms.steady}` : "—"}
          title={`row 0–${focus} の観測可能行のうち OBSERVED_ALARM の行数（遷移窓内 ${alarms.transitionRows} 行 / 定常 ${alarms.steadyRows} 行中）`} />
      </div>
      <table className="compare">
        <thead><tr><th>同一入力 row {focus}</th><th>CORE (K={meta?.boundaries.core.regimes ?? "—"})</th><th>PHASE 2</th></tr></thead>
        <tbody>
          {rows.map(([label, a, b]) => (
            <tr key={label} className={a !== b ? "differs" : ""}><td>{label}</td><td>{a}</td><td>{b}</td></tr>
          ))}
        </tbody>
      </table>
      <div className="switch-log">
        <span className="cap">タグ切替履歴</span>
        {visible.length === 0 && <span className="muted">切替なし</span>}
        {visible.map((s) => (
          <button key={`${s.row}-${s.to}`} className={`switch ${s.supported ? "" : "unseen"}`} onClick={() => onRow(s.row)}>
            row {s.row} · {s.from ?? "—"} → {s.to}{s.supported ? "" : " (未知)"}
          </button>
        ))}
      </div>
    </Panel>
  );
}
