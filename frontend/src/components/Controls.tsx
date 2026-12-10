import { useState } from "react";
import type { EngineName, Status, SystemInfo } from "../types";
import { api, command } from "../store";

interface Props {
  status: Status | null;
  system: SystemInfo | null;
  engine: EngineName;
  compare: boolean;
  live: boolean;
  focus: number;
  setEngine: (engine: EngineName) => void;
  setCompare: (compare: boolean) => void;
  goLive: () => void;
}

/** Operator controls.  Every action goes to the backend, which owns order and state. */
export function Controls({ status, system, engine, compare, live, focus, setEngine, setCompare, goLive }: Props) {
  const [scenario, setScenario] = useState<string>("");
  const [busy, setBusy] = useState<string | null>(null);
  const session = status?.session;
  const playback = status?.playback;
  const revisionState = status?.revision_state ?? system?.revision_state;
  const locked = Boolean(revisionState && !revisionState.healthy);
  const chosen = scenario || session?.scenario || system?.default_scenario || "";

  const run = async (label: string, action: () => Promise<unknown>) => {
    setBusy(label);
    try {
      await action();
    } catch {
      /* reported by api(); a 409 means the session changed under this screen */
    } finally {
      setBusy(null);
    }
  };

  const speeds = playback?.speeds ?? [1, 2, 4, 8, 16, 32, 64];
  return (
    <div className="controls">
      <div className="group">
        <span className="cap">シナリオ</span>
        <select disabled={locked} value={chosen} onChange={(e) => setScenario(e.target.value)}>
          {(system?.scenarios ?? []).map((s) => (
            <option key={s.id} value={s.id}>{s.title} · {s.title_en} [{s.origin}]</option>
          ))}
        </select>
        <button className="primary" disabled={locked || !chosen || busy !== null} onClick={() => run("start", () => api("/api/session/start", { scenario: chosen }))}>
          {busy === "start" ? "参照学習中…" : "開始 START"}
        </button>
      </div>
      <div className="group">
        <span className="cap">再生</span>
        {playback?.playing ? (
          <button disabled={locked || !session} onClick={() => run("pause", () => command("/api/session/pause", {}))}>❚❚ 一時停止</button>
        ) : (
          <button disabled={locked || !session || session.finished} onClick={() => run("play", () => command("/api/session/play", {}))}>▶ 再生</button>
        )}
        {speeds.map((s) => (
          <button key={s} className={playback?.speed === s ? "on" : ""} disabled={locked || !session} onClick={() => run("speed", () => command("/api/session/speed", { speed: s }))}>×{s}</button>
        ))}
        <button className={playback?.speed === 0 ? "on" : ""} disabled={locked || !session} title="計算できる最速で処理（入力時刻と観測結果は不変）"
          onClick={() => run("speed", () => command("/api/session/speed", { speed: 0 }))}>MAX</button>
        <span className="rate">{playback?.effective_rows_per_second ? `${playback.effective_rows_per_second.toFixed(1)} rows/s` : ""}</span>
      </div>
      <div className="group">
        <span className="cap">表示</span>
        {(["core", "phase2"] as const).map((e) => (
          <button key={e} className={engine === e && !compare ? "on" : ""} onClick={() => { setEngine(e); setCompare(false); }}>{e === "core" ? "CORE" : "PHASE 2"}</button>
        ))}
        <button className={compare ? "on" : ""} onClick={() => setCompare(!compare)}>比較</button>
        <button className={live ? "on" : ""} onClick={goLive}>LIVE</button>
        {!live && (
          <button className="warn" disabled={locked || !session} title="状態復元＋再演算でエンジンをこの行へ移動"
            onClick={() => run("seek", async () => { await command("/api/session/seek", { row: focus }); goLive(); })}>
            {busy === "seek" ? "再演算中…" : `row ${focus} へシーク`}
          </button>
        )}
      </div>
      <div className="group">
        <span className="cap">運用</span>
        <button className={session?.comm_loss_simulated ? "danger on" : ""} disabled={locked || !session || session.finished}
          onClick={() => run("comm", () => command("/api/session/comm-loss", { active: !session?.comm_loss_simulated }))}>
          {session?.comm_loss_simulated ? "通信 復旧" : "通信途絶 模擬"}
        </button>
        <button disabled={locked || !session || session.finished} onClick={() => run("ckpt", () => command("/api/checkpoints", {}))}>チェックポイント保存</button>
        <button className="danger" disabled={locked || !status?.server.restart_allowed}
          onClick={() => { if (window.confirm("バックエンドを再起動します。メモリ上のエンジン状態は失われます。")) void run("restart", () => api("/api/system/restart", {})); }}>
          バックエンド再起動
        </button>
        <a className={`btn ${session ? "" : "disabled"}`} href="/api/export/records.jsonl" download>観測ログ</a>
        <a className={`btn ${session ? "" : "disabled"}`} href="/api/export/events.jsonl" download>イベント</a>
        <button onClick={() => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen())}>全画面</button>
      </div>
    </div>
  );
}
