// Client-side observation store.  The backend owns input order and engine state; this
// store only mirrors the timeline it delivers.  Every delivered row is kept (rendering
// samples the store, it never drops rows from it), and a WebSocket reconnect resumes by
// cursor so nothing is processed or appended twice.

import type {
  ControlEntry,
  DecisionEvent,
  EpisodeEvent,
  IncidentEvent,
  Meta,
  ServerInfo,
  Status,
  SystemInfo,
  TimelineRecord,
} from "./types";
import type { EpisodeEntry, IncidentHistory } from "./timeline";

export type { EpisodeEntry } from "./timeline";
export type Connection = "connecting" | "open" | "closed";

export interface TagSwitch {
  row: number;
  from: string | null;
  to: string;
  supported: boolean;
}

export interface Notice {
  at: string;
  level: "info" | "warn" | "error";
  text: string;
}

type Listener = () => void;

export class ObservationStore {
  records: TimelineRecord[] = [];
  control: ControlEntry[] = [];
  status: Status | null = null;
  meta: Meta | null = null;
  system: SystemInfo | null = null;
  server: ServerInfo | null = null;
  connection: Connection = "connecting";
  lastMessageAt = 0;
  sessionId: string | null = null;
  rev = -1;
  episodes = new Map<string, EpisodeEntry>();
  /** Every state of every incident with the row that produced it (time-consistent views). */
  incidentHistory: IncidentHistory = new Map();
  tagSwitches: TagSwitch[] = [];
  notices: Notice[] = [];
  version = 0;
  duplicatesDropped = 0;

  private listeners = new Set<Listener>();
  private socket: WebSocket | null = null;
  private retry = 0;
  private closedByUs = false;

  subscribe(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private changed(): void {
    this.version += 1;
    for (const listener of this.listeners) listener();
  }

  notice(level: Notice["level"], text: string): void {
    this.notices = [{ at: new Date().toISOString(), level, text }, ...this.notices].slice(0, 40);
    this.changed();
  }

  // ------------------------------------------------------------------ socket
  connect(): void {
    this.closedByUs = false;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const params = new URLSearchParams({
      rev: String(this.rev),
      cursor: String(this.records.length),
      control: String(this.control.length),
    });
    if (this.sessionId) params.set("session", this.sessionId);
    const socket = new WebSocket(`${proto}//${location.host}/ws?${params}`);
    this.socket = socket;
    this.connection = "connecting";
    this.changed();
    socket.onopen = () => {
      this.retry = 0;
      this.connection = "open";
      this.changed();
    };
    socket.onmessage = (event) => this.receive(JSON.parse(event.data as string));
    socket.onclose = () => {
      if (this.socket !== socket) return;
      this.connection = "closed";
      this.changed();
      if (this.closedByUs) return;
      const delay = Math.min(5000, 400 * 2 ** this.retry);
      this.retry += 1;
      window.setTimeout(() => this.connect(), delay);
    };
  }

  disconnect(): void {
    this.closedByUs = true;
    this.socket?.close();
  }

  private receive(message: Record<string, unknown>): void {
    this.lastMessageAt = Date.now();
    switch (message.type) {
      case "hello": {
        const server = message.server as ServerInfo;
        if (this.server && this.server.boot_id !== server.boot_id) {
          this.notice("warn", `バックエンド再起動を検出 (boot ${server.boot_id.slice(0, 8)}) — メモリ上の状態は失われています`);
        }
        this.server = server;
        void this.loadSystem();
        break;
      }
      case "session": {
        const info = message.session as { session_id: string; rev: number } | null;
        this.clearTimeline();
        this.sessionId = info?.session_id ?? null;
        this.rev = info?.rev ?? -1;
        this.meta = (message.meta as Meta | null) ?? null;
        break;
      }
      case "reset": {
        // A rewind (seek) keeps the unchanged prefix; a restore (a revision this client
        // never saw issued by the restored session) keeps nothing, so no old frame or
        // derived history survives it.
        const keep = message.keep_until as number;
        const controlKeep = (message.control_keep_until as number | undefined) ?? this.control.length;
        const info = message.session as { session_id: string } | undefined;
        this.rev = message.rev as number;
        if (info) this.sessionId = info.session_id;
        this.meta = (message.meta as Meta | null) ?? this.meta;
        this.records.length = Math.min(this.records.length, keep);
        this.control.length = Math.min(this.control.length, controlKeep);
        this.rebuildDerived();
        break;
      }
      case "records": {
        const start = message.start as number;
        const batch = message.records as TimelineRecord[];
        if (start > this.records.length) {
          // A gap would mean lost observations: never paper over it, resubscribe.
          this.notice("error", `受信ギャップ検出 (期待 ${this.records.length} / 受信 ${start}) — 再同期します`);
          this.socket?.close();
          return;
        }
        batch.forEach((record, offset) => {
          const row = start + offset;
          if (row < this.records.length) {
            this.duplicatesDropped += 1;
            return;
          }
          this.records.push(record);
          this.absorb(record);
        });
        break;
      }
      case "control": {
        this.control.push(...(message.entries as ControlEntry[]));
        break;
      }
      case "status": {
        const { type: _ignored, ...status } = message;
        this.status = status as unknown as Status;
        break;
      }
      default:
        break;
    }
    this.changed();
  }

  private clearTimeline(): void {
    this.records = [];
    this.control = [];
    this.rebuildDerived();
  }

  private rebuildDerived(): void {
    this.episodes = new Map();
    this.incidentHistory = new Map();
    this.tagSwitches = [];
    for (const record of this.records) this.absorb(record);
  }

  private absorb(record: TimelineRecord): void {
    for (const event of record.events) {
      if (event.type === "episode" || event.type === "decision") {
        const typed = event as EpisodeEvent | DecisionEvent;
        const entry = this.episodes.get(typed.key) ?? { key: typed.key, engine: typed.engine, channel: typed.channel };
        if (typed.type === "episode") {
          entry.episode = typed;
          entry.episodeReturnedRow = record.row;
          entry.episodeReturnedWall = record.returned_wall_utc;
        } else {
          entry.decision = typed;
          entry.decisionReturnedRow = record.row;
          entry.decisionReturnedWall = record.returned_wall_utc;
        }
        this.episodes.set(typed.key, entry);
      } else if (event.type === "incident") {
        const incident = (event as IncidentEvent).incident;
        const states = this.incidentHistory.get(incident.key) ?? [];
        states.push({ row: record.row, incident });
        this.incidentHistory.set(incident.key, states);
      } else if (event.type === "tag_switch") {
        this.tagSwitches.push({
          row: record.row,
          from: (event.from as string | null) ?? null,
          to: event.to as string,
          supported: Boolean(event.supported),
        });
      }
    }
  }

  async loadSystem(): Promise<void> {
    try {
      const response = await fetch("/api/system");
      this.system = (await response.json()) as SystemInfo;
      this.changed();
    } catch {
      /* the socket loop reports connection loss */
    }
  }

  // ----------------------------------------------------------------- queries
  get head(): number {
    return this.records.length;
  }

  get lastRecord(): TimelineRecord | undefined {
    return this.records[this.records.length - 1];
  }
}

export const store = new ObservationStore();

// ------------------------------------------------------------------ API calls
/**
 * A command on the active session.  It names the session and the timeline revision
 * this screen shows, so a command issued just before another operator (or tab)
 * replaced the session, or rewound / restored its timeline, is refused by the
 * backend (409) instead of acting on what is running now.
 */
export function commandTarget(): { session_id: string | null; rev?: number } {
  return store.rev >= 0 ? { session_id: store.sessionId, rev: store.rev } : { session_id: store.sessionId };
}

export async function command<T = unknown>(path: string, body: Record<string, unknown> = {}): Promise<T> {
  return api<T>(path, { ...body, ...commandTarget() });
}

export async function api<T = unknown>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = (payload as { detail?: string }).detail ?? response.statusText;
    store.notice("error", `${path}: ${detail}`);
    throw new Error(detail);
  }
  return payload as T;
}
