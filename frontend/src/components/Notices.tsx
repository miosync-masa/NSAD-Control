import { useMemo, useState } from "react";
import type { EpisodeEntry } from "../store";
import { episodesKnownAt, incidentsKnownAt, lastReturnedRow, type IncidentHistory } from "../timeline";
import type { EngineName, Status } from "../types";
import { ENGINE_LABEL, droppedText, utc, wallTime } from "../format";
import { Panel } from "./Panel";

interface Props {
  sourceTime?: string;
  episodes: Map<string, EpisodeEntry>;
  incidents: IncidentHistory;
  status: Status | null;
  connection: string;
  /** Information horizon: only results returned at or before this row are shown. */
  known: number;
  live: boolean;
  onEpisode: (key: string) => void;
  onRow: (row: number) => void;
}

type Filter = "all" | "notify" | "retro";

/** F. Episodes, notification candidates and retrospective records with their three clocks. */
export function Notices({ sourceTime, episodes, incidents, status, connection, known, live, onEpisode, onRow }: Props) {
  const [engine, setEngine] = useState<EngineName | "both">("both");
  const [filter, setFilter] = useState<Filter>("all");
  const list = useMemo(() => {
    return episodesKnownAt(episodes.values(), known)
      .filter((e) => engine === "both" || e.engine === engine)
      .filter((e) => (filter === "notify" ? e.decision?.emits_notification : filter === "retro" ? e.channel === "retrospective" : true))
      .sort((a, b) => lastReturnedRow(b) - lastReturnedRow(a));
  }, [episodes, episodes.size, engine, filter, known]);
  // Tallies are session totals; they are shown only in LIVE, where they are known.
  const tallies = live ? status?.session?.tallies : undefined;
  const incidentList = incidentsKnownAt(incidents, known);

  return (
    <Panel code="F" title="診断・通知管理" subtitle="EPISODES · NOTIFICATION CANDIDATES · RETROSPECTIVE" className="notices"
      right={
        <span className="seg">
          {(["both", "core", "phase2"] as const).map((e) => (
            <button key={e} className={engine === e ? "on" : ""} onClick={() => setEngine(e)}>{e === "both" ? "両方" : ENGINE_LABEL[e]}</button>
          ))}
          {(["all", "notify", "retro"] as const).map((f) => (
            <button key={f} className={filter === f ? "on" : ""} onClick={() => setFilter(f)}>{f === "all" ? "全件" : f === "notify" ? "通知候補" : "遡及"}</button>
          ))}
        </span>
      }>
      <div className="never-normal">
        <b>未通知 ≠ 正常</b>
        {!live && <span className="horizon">row {known} 時点で返却済みの情報のみ</span>}
        {connection !== "open" && <span className="void">通信途絶中 — 現在は観測不能（通知が無いことは何も意味しない）</span>}
        {tallies && (["core", "phase2"] as const).map((e) => {
          const t = tallies[e];
          const total = Object.values(t.status).reduce((a, b) => a + (b ?? 0), 0);
          return (
            <span key={e}>
              {ENGINE_LABEL[e]}: 正常確認 {t.normal_confirmed} / 観測 {total} 行 · 非正常確認 {total - t.normal_confirmed} · 未受信 {tallies.rows_lost} · 通知候補 {t.notifications}
            </span>
          );
        })}
      </div>
      <div className="episode-table-wrap">
        <table className="episodes">
          <thead>
            <tr>
              <th>ENGINE</th><th>CH</th><th>EP</th><th>機構 / 処置</th><th>通知</th>
              <th title="エピソードの観測区間（入力タイムスタンプ）">観測時刻</th>
              <th title="エンジン内部の有効観測指数 (0 起点)">有効観測指数</th>
              <th title="エンジンが結果を返した行と壁時計">返却</th>
            </tr>
          </thead>
          <tbody>
            {list.length === 0 && (
              <tr><td colSpan={8} className="muted">エピソードなし（これは正常を意味しない — 上の正常確認行数を参照）</td></tr>
            )}
            {list.slice(0, 80).map((e) => {
              const d = e.decision;
              const ep = e.episode;
              const start = d?.start ?? ep?.start;
              const end = d?.end ?? ep?.end;
              return (
                <tr key={e.key} className={`${d?.emits_notification ? "notify" : ""} ${e.channel}`} onClick={() => onEpisode(e.key)}>
                  <td>{ENGINE_LABEL[e.engine]}</td>
                  <td>{e.channel === "realtime" ? "RT" : "遡及"}</td>
                  <td>{ep?.record.episode_id ?? d?.record.episode_id}</td>
                  <td>{d ? `${d.record.primary_mechanism} / ${d.record.action}` : "診断待ち (未確定)"}</td>
                  <td>{d ? (d.emits_notification ? `候補 @row ${d.notification.row ?? "—"}` : "なし") : "未確定"}</td>
                  <td>{sourceTime ? `${start?.timestamp ?? "—"} s` : utc(start?.timestamp).slice(11)} – {sourceTime ? `${end?.timestamp ?? "—"} s` : utc(end?.timestamp).slice(11)}</td>
                  <td>{start?.valid_index ?? "—"}–{end?.valid_index ?? "—"}</td>
                  <td>
                    <button className="link" title={`返却 壁時計 ${wallTime(e.decisionReturnedWall ?? e.episodeReturnedWall)}`}
                      onClick={(ev) => { ev.stopPropagation(); onRow(e.decisionReturnedRow ?? e.episodeReturnedRow ?? 0); }}>
                      row {e.decisionReturnedRow ?? e.episodeReturnedRow}
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div className="incidents">
        <span className="cap">通信途絶インシデント（ウォーターマーク相関 · 層別）</span>
        {incidentList.length === 0 && <span className="muted">なし</span>}
        {incidentList.map((i) => (
          <button key={i.key} className={`incident ${i.confirmed_resumed ? "" : "open"}`} onClick={() => onRow(i.first_row)}>
            {i.confirmed_resumed
              ? `${i.origin} · rows ${i.first_row}–${i.last_row} · ${i.duration ?? "—"} s · 欠落 ${droppedText(i)} · 復旧確認 @row ${i.last_row}`
              // Still open: the extent is unknown; duration and gap are those of the last returned update.
              : `${i.origin} · rows ${i.first_row}– 継続中 · row ${i.last_row} 返却時点 ${i.duration ?? "—"} s · 欠落 ${droppedText(i)} · ${live ? "未復旧" : `row ${known} 時点で未復旧`}`}
          </button>
        ))}
      </div>
    </Panel>
  );
}
