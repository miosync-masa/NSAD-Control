import type { EpisodeEntry } from "../store";
import { ENGINE_LABEL, utc, wallTime } from "../format";

interface Props {
  sourceTime?: string;
  /** The entry as known at the information horizon (undefined: nothing returned yet). */
  entry: EpisodeEntry | undefined;
  full: EpisodeEntry;
  known: number;
  live: boolean;
  onClose: () => void;
  onRow: (row: number) => void;
}

/** Episode and decision records as the engine returned them, up to the information horizon. */
export function EpisodeDetail({ sourceTime, entry, full, known, live, onClose, onRow }: Props) {
  const ep = entry?.episode;
  const d = entry?.decision;
  const later = [
    !ep && full.episode ? `エピソード記録 (row ${full.episodeReturnedRow} で返却)` : null,
    !d && full.decision ? `判定記録 (row ${full.decisionReturnedRow} で返却)` : null,
  ].filter(Boolean);
  const clocks = (label: string, c: { timestamp: number | null; valid_index: number | null; frame_id: number | null; row: number | null } | undefined) => (
    <tr>
      <td>{label}</td><td>{sourceTime ? `${c?.timestamp ?? "—"} s` : utc(c?.timestamp)}</td><td>{c?.valid_index ?? "—"}</td><td>{c?.frame_id ?? "—"}</td>
      <td>{c?.row !== null && c?.row !== undefined ? <button className="link" onClick={() => onRow(c.row as number)}>{c.row}</button> : "—"}</td>
    </tr>
  );
  return (
    <div className="modal" onClick={onClose}>
      <div className="modal-body" onClick={(e) => e.stopPropagation()}>
        <header>
          <span className="panel-code">EP</span>
          <b>{ENGINE_LABEL[full.engine]} · {full.channel === "realtime" ? "リアルタイム" : "遡及 RETROSPECTIVE"} · episode {ep?.record.episode_id ?? d?.record.episode_id ?? "—"}</b>
          <button onClick={onClose}>閉じる ✕</button>
        </header>
        <table className="clocks">
          <thead><tr><th>時計</th><th>{sourceTime ?? "入力時刻 (UTC)"}</th><th>内部有効観測指数</th><th>元 frame ID</th><th>行</th></tr></thead>
          <tbody>
            {clocks("開始", d?.start ?? ep?.start)}
            {clocks("終了", d?.end ?? ep?.end)}
            {d && clocks("通知フレーム", d.notification)}
            <tr><td>エピソード返却</td><td colSpan={3}>{wallTime(entry?.episodeReturnedWall)}</td><td>{entry?.episodeReturnedRow ?? "—"}</td></tr>
            <tr><td>判定返却</td><td colSpan={3}>{wallTime(entry?.decisionReturnedWall)}</td><td>{entry?.decisionReturnedRow ?? "—"}</td></tr>
          </tbody>
        </table>
        {!live && (
          <p className="horizon">
            表示時点 row {known}: この時点までに返却された記録のみ。
            {later.length > 0 ? ` この時点では未返却 — ${later.join(" · ")}。LIVE に戻すと表示されます。` : ""}
          </p>
        )}
        {d && (
          <p className="rationale">
            <b>{d.record.primary_mechanism}</b> → {d.record.action} · 通知 {String(d.emits_notification)} · 遅延 {d.record.notification_delay_frames ?? "—"} frames<br />
            {d.record.rationale}
          </p>
        )}
        <div className="json-cols">
          <pre>{JSON.stringify(ep?.record ?? `エピソード記録なし（row ${known} 時点で未返却）`, null, 1)}</pre>
          <pre>{JSON.stringify(d?.record ?? `判定記録なし（row ${known} 時点で未返却）`, null, 1)}</pre>
        </div>
      </div>
    </div>
  );
}
