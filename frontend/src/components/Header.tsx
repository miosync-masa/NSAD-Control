import type { Connection } from "../store";
import type { EngineName, Meta, Status, TimelineRecord } from "../types";
import { ENGINE_LABEL, rowStatus, STATUS, utc } from "../format";

interface Props {
  record: TimelineRecord | undefined;
  engine: EngineName;
  compare: boolean;
  status: Status | null;
  meta: Meta | null;
  connection: Connection;
  live: boolean;
}

/** Large Mincho status of the engine's own operational status for the displayed row. */
export function Header({ record, engine, compare, status, meta, connection, live }: Props) {
  const engines: EngineName[] = compare ? ["core", "phase2"] : [engine];
  const disconnected = connection !== "open";
  const session = status?.session;
  return (
    <header className="topbar">
      <div className="brand">
        <svg viewBox="0 0 40 40" className="brand-hex" aria-hidden>
          <polygon points="20,2 36,11 36,29 20,38 4,29 4,11" />
          <polygon points="20,10 29,15 29,25 20,30 11,25 11,15" />
        </svg>
        <div>
          <div className="brand-name">NSAD-CONTROL</div>
          <div className="brand-sub">Λ³ 観測管制 · OBSERVATION CONTROL ROOM</div>
        </div>
      </div>
      <div className="mode-badges">
        <span className="badge shadow">DEMO · SHADOW MODE</span>
        <span className="badge">制御出力なし · NO CONTROL OUTPUT</span>
        <span className={`badge origin ${meta?.scenario.origin ?? ""}`}>
          {meta ? (meta.scenario.origin === "synthetic" ? "合成データ SYNTHETIC" : "記録再生 REAL DATA REPLAY") : "データなし"}
        </span>
      </div>
      {record?.counterfactual_tag && <span className="badge">COUNTERFACTUAL TAG</span>}
      <div className="big-status">
        {engines.map((e) => {
          const s = disconnected ? { ...STATUS.UNOBSERVABLE_MISSING_VALUE, ja: "接続断", en: "BACKEND LINK LOST · UNOBSERVABLE" } : rowStatus(record, e);
          return (
            <div key={e} className={`status-block tone-${s.tone}`}>
              <span className="status-engine">{ENGINE_LABEL[e]}</span>
              <span className="status-ja">{s.ja}</span>
              <span className="status-en">{s.en}</span>
            </div>
          );
        })}
      </div>
      <div className="clockbox">
        <div title={meta ? [meta.scenario.summary, ...meta.scenario.operator_steps.map((s, i) => `${i + 1}. ${String(s)}`)].join("\n") : ""}>
          <span className="k">SCENARIO</span> {meta ? `${meta.scenario.title} · ${meta.scenario.title_en}` : "—"}{meta?.scenario.seed != null ? ` · seed ${meta.scenario.seed}` : ""}
        </div>
        <div><span className="k">ROW</span> {record?.row ?? "—"} / {session?.rows ?? "—"} {live ? "" : <b className="inspect">INSPECT</b>}</div>
        <div><span className="k">FRAME</span> {record?.frame_id ?? "—"} <span className="k">T</span> {meta?.scenario.source ? `${record?.timestamp ?? "—"} s` : utc(record?.timestamp)}</div>
        <div><span className="k">LINK</span> <span className={`link-${connection}`}>{connection.toUpperCase()}</span> <span className="k">EPOCH</span> {session?.epoch_id ?? "—"} <span className="k">REV</span> {session?.rev ?? "—"}</div>
      </div>
    </header>
  );
}
