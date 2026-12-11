import type { CheckpointInfo, Meta, Status, SystemInfo } from "../types";
import { ENGINES } from "../types";
import { bytes, ENGINE_LABEL, num, shortHash, wallTime } from "../format";
import { CopyButton, KV, Panel } from "./Panel";

interface Props {
  system: SystemInfo | null;
  status: Status | null;
  meta: Meta | null;
  onRestore: (checkpoint: CheckpointInfo) => void;
}

/** G. System integrity: provenance, execution route, identity, timing, memory, checkpoints. */
export function Integrity({ system, status, meta, onRestore }: Props) {
  const nsad = system?.nsad;
  const perf = status?.performance;
  const session = status?.session;
  const restored = session?.restored_from;
  const revisionState = status?.revision_state ?? system?.revision_state;
  const revisionUnrecoverable = Boolean(revisionState && !revisionState.healthy);
  const revisionLabel = !revisionState
    ? "—"
    : revisionState.healthy
      ? revisionState.last_rev !== null
        ? `${revisionState.status} (last_rev ${revisionState.last_rev})`
        : revisionState.status
      : `${revisionState.status} — 復旧不可`;
  return (
    <Panel code="G" title="SYSTEM INTEGRITY" subtitle="PROVENANCE · IDENTITY · RUNTIME" className="integrity"
      tone={(nsad && nsad.status !== "VERIFIED") || revisionUnrecoverable ? "alarm" : undefined}>
      <div className="kv-grid two">
        <KV k="NSAD 由来" v={nsad?.status ?? "—"} tone={nsad?.status === "VERIFIED" ? "normal" : "alarm"} />
        <KV k="発番記録" v={revisionLabel} tone={revisionState ? (revisionState.healthy ? "normal" : "alarm") : undefined}
          title={revisionState?.reason ?? ""} />
        <KV k="ソースコミット" v={shortHash(nsad?.source_commit, 16)} full={nsad?.source_commit}
          title={`${nsad?.source_commit ?? ""}\n${nsad?.source_commit_basis ?? ""}`} />
        <KV k="WHEEL SHA-256" v={shortHash(nsad?.installed_wheel_sha256, 16)} full={nsad?.installed_wheel_sha256} />
        <KV k="RECORD 再検証" v={nsad ? `${nsad.installed_files.files_checked} files · 不一致 ${nsad.installed_files.files_mismatched}` : "—"} />
        {ENGINES.map((e) => (
          <KV key={`path-${e}`} k={`実行経路 ${ENGINE_LABEL[e]}`} v={meta ? `${meta.integrity[e].execution_path} (${meta.integrity[e].execution_reason})` : "—"} />
        ))}
        {ENGINES.map((e) => (
          <KV key={`fp-${e}`} k={`同一性指紋 ${ENGINE_LABEL[e]}`} v={shortHash(meta?.integrity[e].fingerprint.composite_sha256 as string | undefined, 16)}
            full={meta?.integrity[e].fingerprint.composite_sha256 as string | undefined}
            title={meta ? JSON.stringify(meta.integrity[e].fingerprint, null, 1) : ""} />
        ))}
        {ENGINES.map((e) => (
          <KV key={`lat-${e}`} k={`処理時間 ${ENGINE_LABEL[e]}`} v={perf?.latency_ms?.[e] ? `med ${num(perf.latency_ms[e]?.median, 2)} · p99 ${num(perf.latency_ms[e]?.p99, 2)} ms` : "計測なし"} />
        ))}
        {ENGINES.map((e) => (
          <KV key={`mem-${e}`} k={`動的状態メモリ ${ENGINE_LABEL[e]}`} v={bytes(perf?.state_memory_bytes?.[e])} />
        ))}
        <KV k="BACKEND" v={status ? `pid ${status.server.pid} · boot ${status.server.boot_id.slice(0, 8)}` : "—"} full={status?.server.boot_id} />
        <KV k="プロセス開始" v={wallTime(status?.server.process_started_utc)} />
        <KV k="EPOCH / REV" v={session ? `${session.epoch_id} / ${session.rev}` : "—"} />
        {meta?.scenario.source && <KV k="配備マニフェスト SHA-256" v={shortHash(meta.reference_digest, 16)} full={meta.reference_digest} />}
        <KV k="STREAM DIGEST" v={shortHash(meta?.stream_digest, 16)} full={meta?.stream_digest} />
      </div>
      {restored && (
        <div className={`restore-report ${restored.identity_match.core && restored.identity_match.phase2 && restored.phase2_ledger_bit_identical ? "ok" : "bad"}`}>
          復元: {restored.checkpoint_id} · 指紋一致 core {String(restored.identity_match.core)} / phase2 {String(restored.identity_match.phase2)} · 台帳ビット一致 {String(restored.phase2_ledger_bit_identical)} · wheel一致 {String(restored.wheel_sha256_match)}
        </div>
      )}
      {revisionUnrecoverable && revisionState?.reason && (
        <div className="restore-report bad" role="alert">
          {revisionState.reason}
        </div>
      )}
      <div className="checkpoints">
        <span className="cap">チェックポイント（信頼済みローカル保存のみ）</span>
        {(status?.checkpoints ?? []).length === 0 && <span className="muted">なし</span>}
        {(status?.checkpoints ?? []).slice(0, 8).map((c) => (
          <div key={c.checkpoint_id} className="ckpt">
            <span title={c.checkpoint_id}>{c.stream.scenario} · row {c.position.next_row} · {c.kind}</span>
            <span className="muted">{wallTime(c.created_utc).slice(11, 19)}</span>
            {/* The primary action stays the row's first button; copying the full ID follows it. */}
            <button disabled={revisionUnrecoverable} onClick={() => onRestore(c)}>復元</button>
            <CopyButton value={c.checkpoint_id} />
          </div>
        ))}
      </div>
    </Panel>
  );
}
