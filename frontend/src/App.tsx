import { useEffect, useState } from "react";
import { api, store } from "./store";
import { diagnosisKnownAt, entryKnownAt, knownRow, staleNotice } from "./timeline";
import type { CheckpointInfo, EngineName } from "./types";
import { Controls } from "./components/Controls";
import { EpisodeDetail } from "./components/EpisodeDetail";
import { Gate1 } from "./components/Gate1";
import { Gate2 } from "./components/Gate2";
import { Header } from "./components/Header";
import { Integrity } from "./components/Integrity";
import { Ledger } from "./components/Ledger";
import { Notices } from "./components/Notices";
import { Phase2 } from "./components/Phase2";
import { Scrubber } from "./components/Scrubber";
import { Telemetry } from "./components/Telemetry";

const RENDER_INTERVAL_MS = 100;

/**
 * Re-render at most every RENDER_INTERVAL_MS.  The store keeps every row regardless;
 * rendering only samples it, so drawing load can never drop an observation.
 */
function useStoreVersion(): number {
  const [version, setVersion] = useState(store.version);
  useEffect(() => {
    let timer: number | null = null;
    const unsubscribe = store.subscribe(() => {
      if (timer !== null) return;
      timer = window.setTimeout(() => {
        timer = null;
        requestAnimationFrame(() => setVersion(store.version));
      }, RENDER_INTERVAL_MS);
    });
    return () => {
      unsubscribe();
      if (timer !== null) window.clearTimeout(timer);
    };
  }, []);
  return version;
}

export function App() {
  useStoreVersion();
  const [engine, setEngine] = useState<EngineName>("phase2");
  const [compare, setCompare] = useState(true);
  const [inspect, setInspect] = useState<number | null>(null);
  const [episodeKey, setEpisodeKey] = useState<string | null>(null);

  useEffect(() => {
    store.connect();
    return () => store.disconnect();
  }, []);

  const { records, meta, status, system, connection } = store;
  const head = records.length - 1;
  const live = inspect === null || inspect > head;
  const focus = live ? Math.max(0, records[head]?.kind === "end" ? head - 1 : head) : inspect;
  // Information horizon: LIVE knows everything returned so far, including the finite end
  // row's flush; INSPECT knows only what had been returned at the inspected row.
  const known = knownRow(records.length, inspect);
  const totalRows = (meta?.scenario.rows ?? 0) + 1;
  const record = records[focus];
  const fullEntry = episodeKey ? store.episodes.get(episodeKey) : undefined;
  const entry = fullEntry ? entryKnownAt(fullEntry, known) : undefined;
  const last = store.lastRecord;
  const stale = staleNotice(connection === "open", last?.row ?? null, last?.returned_wall_utc ?? null);
  const gate2Engine: EngineName = compare ? "phase2" : engine;
  const speed = status?.playback
    ? `${status.playback.playing ? "再生中" : "停止"} · ${status.playback.speed === 0 ? "MAX" : `×${status.playback.speed}`}`
    : "—";
  const shownEngines: EngineName[] = compare ? ["core", "phase2"] : [engine];
  const revisionState = status?.revision_state ?? system?.revision_state;
  const revisionUnrecoverable = Boolean(revisionState && !revisionState.healthy);
  const restore = (c: CheckpointInfo) => {
    if (revisionUnrecoverable) return;
    if (window.confirm(`チェックポイント ${c.checkpoint_id} から復元します（ハッシュ検証後に読み込み）。`)) {
      void api(`/api/checkpoints/${encodeURIComponent(c.checkpoint_id)}/restore`, {}).then(() => setInspect(null)).catch(() => undefined);
    }
  };

  const tone = connection !== "open" ? "void" : revisionUnrecoverable ? "alarm" : record?.kind === "lost" ? "void"
    : record?.phase2?.gate1.binary || record?.core?.gate1.binary ? "alarm" : "";

  return (
    <div className={`app ${tone ? `app-${tone}` : ""}`}>
      <Header record={record} engine={engine} compare={compare} status={status} meta={meta} connection={connection} live={live} />
      {revisionUnrecoverable && (
        <div className="revision-banner" role="alert">
          復旧停止（{revisionState?.status}）— {revisionState?.reason ?? "発番記録 state/revision.json を信頼できないため操作を受け付けません。"}
        </div>
      )}
      {!status?.session && !revisionUnrecoverable && (
        <div className="empty-banner">
          {connection !== "open" ? "バックエンドに接続できません — 観測不能（表示中の値はありません）" : "セッションなし — シナリオを選択して開始、またはチェックポイントから復元してください"}
        </div>
      )}
      {stale && records.length > 0 && <div className="stale-banner" role="status">{stale}</div>}
      {!live && <div className="horizon-banner">INSPECT row {focus} — 各パネルは row {known} までに返却された情報のみを表示（後で返却された診断・通知・復旧は含まない）</div>}
      <main className={`grid ${compare ? "compare" : ""} ${stale ? "stale" : ""}`}>
        <Telemetry records={records} meta={meta} focus={focus} live={live} speed={speed} connection={connection} onRow={setInspect} />
        <div className="col-mid">
          <div className={`gate1-pair n${shownEngines.length}`}>
            {shownEngines.map((e) => <Gate1 key={e} records={records} meta={meta} engine={e} focus={focus} onRow={setInspect} />)}
          </div>
          <Ledger records={records} control={store.control} focus={focus} live={live} totalRows={totalRows} onRow={setInspect} />
        </div>
        <div className="col-right">
          <Gate2 records={records} meta={meta} engine={gate2Engine} focus={focus} known={known}
            diagnosed={diagnosisKnownAt(store.episodes.values(), gate2Engine, focus, known)}
            onEpisode={setEpisodeKey} />
          <Phase2 records={records} meta={meta} status={status} focus={focus} switches={store.tagSwitches} onRow={setInspect} />
        </div>
        <Notices sourceTime={meta?.scenario.source?.time_origin} episodes={store.episodes} incidents={store.incidentHistory} status={status} connection={connection} known={known} live={live} onEpisode={setEpisodeKey} onRow={setInspect} />
        <Integrity system={system} status={status} meta={meta} onRestore={restore} />
      </main>
      <footer className="bottombar">
        <Scrubber records={records} meta={meta} engine={compare ? "phase2" : engine} totalRows={totalRows} focus={focus} live={live} onInspect={setInspect} />
        <Controls status={status} system={system} engine={engine} compare={compare} live={live} focus={focus}
          setEngine={setEngine} setCompare={setCompare} goLive={() => setInspect(null)} />
        <div className="notice-line">
          {store.notices.slice(0, 1).map((n) => <span key={n.at} className={`n-${n.level}`}>{n.at.slice(11, 19)} {n.text}</span>)}
          <span className="muted">重複受信破棄 {store.duplicatesDropped} · 受信行 {records.length}</span>
        </div>
      </footer>
      {fullEntry && <EpisodeDetail sourceTime={meta?.scenario.source?.time_origin} entry={entry} full={fullEntry} known={known} live={live} onClose={() => setEpisodeKey(null)} onRow={(row) => { setInspect(row); setEpisodeKey(null); }} />}
    </div>
  );
}
