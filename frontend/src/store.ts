// Client-side observation store.  The backend owns input order and engine state; this
// store only mirrors the timeline it delivers.  Every delivered row is kept (rendering
// samples the store, it never drops rows from it), and a WebSocket reconnect resumes by
// cursor so nothing is processed or appended twice.

import type {
  ControlEntry,
  DecisionEvent,
  EngineName,
  EpisodeEvent,
  IncidentEvent,
  Meta,
  ServerInfo,
  Status,
  SystemInfo,
  TimelineRecord,
} from "./types";

export type Connection = "connecting" | "open" | "closed";

export interface EpisodeEntry {
  key: string;
  engine: EngineName;
  channel: "realtime" | "retrospective";
  episode?: EpisodeEvent;
  decision?: DecisionEvent;
  episodeReturnedRow?: number;
  episodeReturnedWall?: string;
  decisionReturnedRow?: number;
  decisionReturnedWall?: string;
}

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
  incidents = new Map<string, IncidentEvent["incident"]>();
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
        const keep = message.keep_until as number;
        this.rev = message.rev as number;
        this.meta = (message.meta as Meta | null) ?? this.meta;
        this.records.length = Math.min(this.records.length, keep);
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
    this.incidents = new Map();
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
        this.incidents.set(incident.key, incident);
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

  episodeContaining(engine: EngineName, row: number): EpisodeEntry | undefined {
    let found: EpisodeEntry | undefined;
    for (const entry of this.episodes.values()) {
      if (entry.engine !== engine || !entry.episode) continue;
      const start = entry.episode.start.row ?? Infinity;
      const end = entry.episode.end.row ?? -Infinity;
      if (start <= row && row <= end && (!found || entry.channel === "realtime")) found = entry;
    }
    return found;
  }

  latestDiagnosed(engine: EngineName, atRow: number): EpisodeEntry | undefined {
    let found: EpisodeEntry | undefined;
    for (const entry of this.episodes.values()) {
      if (entry.engine !== engine || !entry.episode || entry.channel !== "realtime") continue;
      if ((entry.episodeReturnedRow ?? Infinity) > atRow) continue;
      if (!found || (entry.episodeReturnedRow ?? 0) >= (found.episodeReturnedRow ?? 0)) found = entry;
    }
    return found;
  }
}

export const store = new ObservationStore();

// ------------------------------------------------------------------ API calls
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
