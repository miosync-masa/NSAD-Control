// Wire types of the NSAD-Control backend (docs/api_contract.md).  `null` always means
// "no value" (unobservable, held, not executed, not provided); the reason is carried by
// a status field next to it.  A missing number is never a zero.

export type EngineName = "core" | "phase2";
export const ENGINES: EngineName[] = ["core", "phase2"];

export type ScorerKey = "jump" | "gradual" | "drift" | "reconstruction" | "kernel" | "structural";
export const SCORERS: ScorerKey[] = ["jump", "gradual", "drift", "reconstruction", "kernel", "structural"];

export type OperationalStatus =
  | "OBSERVED_NORMAL"
  | "OBSERVED_ALARM"
  | "OBSERVED_UNKNOWN_REGIME"
  | "REFERENCE_INSUFFICIENT_HOLD"
  | "UNOBSERVABLE_MISSING_VALUE"
  | "COMM_LOSS_GAP"
  | "REJECTED_DUPLICATE_INPUT"
  | "REJECTED_OUT_OF_ORDER"
  | "CONTEXT_UNSEEN_OR_THIN_HOLD";

export interface Gate1View {
  score: number | null;
  binary: boolean | null;
  unknown: boolean | null;
  regime: number | null;
  severity_margin: number | null;
  state: number | null;
  scorers: Record<ScorerKey, number | null>;
}

export interface Gate2View {
  stage1_ratio: number | null;
  stage2_ratio: number | null;
  realtime_ratio: number | null;
  flagged: boolean | null;
  stage2_flagged: boolean | null;
  audit_flagged: boolean | null;
  stabilized_regime: number | null;
  dominant_sensor: number | null;
  dominant_sign: number | null;
  stage2_evaluations: number | null;
  audit_evaluations: number | null;
}

export interface EngineView {
  status: OperationalStatus;
  observable: boolean;
  hold: boolean;
  normal_confirmed: boolean;
  valid_index: number | null;
  gate1: Gate1View;
  gate2: Gate2View;
  ledger: number | null;
  in_candidate_episode: boolean | null;
  in_notification_hold: boolean | null;
}

export interface Clock {
  valid_index: number | null;
  frame_id: number | null;
  timestamp: number | null;
  row: number | null;
}

export interface EpisodeEvent {
  type: "episode";
  engine: EngineName;
  channel: "realtime" | "retrospective";
  key: string;
  start: Clock;
  end: Clock;
  diagnosis_available: boolean;
  record: Record<string, unknown> & {
    episode_id: number;
    primary_channel_origin?: string;
    peak_gate1_score?: number | null;
    active_gate1_scorers?: string[];
    spatial_verdict?: SpatialVerdict | null;
  };
}

export interface SpatialVerdict {
  outcome: string;
  path_a_z?: Record<string, number | null>;
  path_b_z?: Record<string, number | null>;
  deviated_components_a?: string[];
  deviated_components_b?: string[];
  sensor_location_z?: (number | null)[];
  sensor_variance_z?: (number | null)[];
  sensor_temporal_z?: (number | null)[];
  reasons?: string[];
  [key: string]: unknown;
}

export interface DecisionEvent {
  type: "decision";
  engine: EngineName;
  channel: "realtime" | "retrospective";
  key: string;
  start: Clock;
  end: Clock;
  notification: Clock;
  emits_notification: boolean;
  record: {
    episode_id: number;
    primary_mechanism: string;
    policy_mode: string;
    action: string;
    emits_notification: boolean;
    notification_delay_frames: number | null;
    rationale: string;
    [key: string]: unknown;
  };
}

export interface IncidentEvent {
  type: "incident";
  origin: string;
  incident: {
    key: string;
    origin: string;
    watermark: number | null;
    raw_events: number;
    notifications: number;
    recovery_rows: number;
    confirmed_resumed: boolean;
    resumed_timestamp: number | null;
    duration: number | null;
    dropped_frames: number | null;
    dropped_frames_is_estimate: boolean | null;
    dropped_frames_basis: "engine_estimate" | "frame_id_gap" | "elapsed_time_estimate" | null;
    first_row: number;
    last_row: number;
  };
}

export interface GenericEvent {
  type: string;
  [key: string]: unknown;
}

export type TimelineEvent = EpisodeEvent | DecisionEvent | IncidentEvent | GenericEvent;

export interface TimelineRecord {
  source_id?: string;
  counterfactual_tag?: boolean;
  row: number;
  seq: number;
  kind: "frame" | "lost" | "end";
  origin: string;
  epoch_id: number;
  returned_wall_utc: string;
  frame_id: number | null;
  timestamp: number | null;
  tag: string | null;
  tag_supported?: boolean;
  rows_since_supported_switch?: number | null;
  in_transition_window?: boolean;
  raw?: (number | null)[];
  engine_input?: (number | null)[];
  core?: EngineView;
  phase2?: EngineView;
  latency_ms?: Record<EngineName, number>;
  events: TimelineEvent[];
}

export interface ControlEntry {
  index: number;
  type: string;
  origin: string;
  row: number;
  rev: number;
  wall_utc: string;
  [key: string]: unknown;
}

export interface Annotation {
  start: number;
  end: number;
  kind: "command" | "plant_fault" | "scripted_outage" | string;
  label: string;
  supported?: boolean;
  magnitude?: number;
}

export interface ScenarioInfo {
  id: string;
  title: string;
  title_en: string;
  summary: string;
  rows: number;
  seed: number | null;
  source?: { equipment_id: string; time_origin: string; reference: number[]; evaluation: number[]; tag_source: string | null };
  origin: string;
  sampling_interval: number;
  operator_steps: unknown[];
  annotations: Annotation[];
}

export interface EngineBoundaries {
  regimes: number;
  scorer_thresholds: Record<string, Record<ScorerKey, number | null>>;
  combined_tau: Record<string, number | null>;
  likelihood_floor?: number | Record<string, number | null> | null;
  regime_to_tag?: Record<string, string>;
  arm?: string;
}

export interface Integrity {
  fingerprint: Record<string, unknown> & { composite_sha256?: string };
  execution_path: string;
  execution_reason: string;
  environment: Record<string, unknown>;
  state_memory_bytes: number;
  valid_clock_consistent: boolean;
}

export interface Meta {
  session_id: string;
  stream_id: string;
  scenario: ScenarioInfo;
  deployment: {
    feature_names: string[];
    feature_kinds: Record<string, string>;
    feature_units: Record<string, string>;
    engine_feature_units: Record<string, string>;
    sampling_interval: number;
    supported_tags: string[];
    core_fit: Record<string, unknown>;
    phase2_fit: Record<string, unknown>;
    engine_config: Record<string, unknown>;
    comm_loss_gap_multiplier: number;
  };
  stream_digest: string;
  reference_digest: string;
  reference: Record<string, unknown> | null;
  boundaries: {
    gate1_decision_boundary: number;
    gate2_decision_boundary: number;
    core: EngineBoundaries;
    phase2: EngineBoundaries;
  };
  transition_window_rows: number;
  auto_checkpoint_rows: number;
  timeout_rows: number;
  integrity: Record<EngineName, Integrity>;
}

export interface ServerInfo {
  name: string;
  version: string;
  mode: string;
  control_outputs: string;
  boot_id: string;
  pid: number;
  process_started_utc: string;
  restart_allowed: boolean;
}

export interface Tally {
  status: Partial<Record<OperationalStatus, number>>;
  normal_confirmed: number;
  notifications: number;
  episodes: number;
  transition_window_alarm_rows?: number;
  steady_alarm_rows?: number;
  transition_window_rows?: number;
  steady_rows?: number;
}

export interface IncidentSummary {
  origin: string;
  incident_count: number;
  raw_event_count: number;
  unconfirmed: number;
}

export interface SessionInfo {
  session_id: string;
  stream_id: string;
  epoch_id: number;
  rev: number;
  scenario: string;
  origin: string;
  rows: number;
  head: number;
  finished: boolean;
  comm_loss_simulated: boolean;
  created_utc: string;
  restored_from: (Record<string, unknown> & {
    checkpoint_id: string;
    identity_match: Record<EngineName, boolean>;
    phase2_ledger_bit_identical: boolean;
    wheel_sha256_match: boolean;
  }) | null;
  auto_checkpoint_rows: number[];
  tallies: { rows_delivered: number; rows_lost: number } & Record<EngineName, Tally>;
  incidents: Record<string, IncidentSummary>;
}

export interface CheckpointInfo {
  checkpoint_id: string;
  kind: string;
  created_utc: string;
  session_id: string;
  stream: { stream_id: string; scenario: string; origin: string };
  epoch_id: number;
  rev: number;
  position: { next_row: number; [key: string]: unknown };
  composite: Record<EngineName, string>;
  [key: string]: unknown;
}

export interface RevisionState {
  healthy: boolean;
  status: "FRESH" | "HEALTHY" | "MISSING" | "CORRUPTED" | "ROLLED_BACK" | string;
  last_rev: number | null;
  recorded_max_rev: number | null;
  reason: string | null;
}

export interface Status {
  server: ServerInfo;
  revision_state?: RevisionState;
  playback: {
    playing: boolean;
    speed: number;
    effective_rows_per_second: number | null;
    speeds: number[];
    speed_max: number;
  };
  session: SessionInfo | null;
  performance?: {
    latency_ms: Record<EngineName, { frames: number; median: number | null; p99: number | null; max: number | null } | null> | null;
    state_memory_bytes: Record<EngineName, number | null> | null;
  };
  summaries?: Record<EngineName, Record<string, unknown>>;
  checkpoints: CheckpointInfo[];
}

export interface SystemInfo {
  server: ServerInfo;
  revision_state?: RevisionState;
  nsad: {
    installed: boolean;
    distribution: string;
    version: string;
    installed_wheel_sha256: string | null;
    pin: Record<string, string>;
    wheel_sha256_matches_pin: boolean;
    installed_files: { files_checked: number; files_mismatched: number; files_missing: number; verified: boolean };
    source_commit: string;
    source_commit_basis: string;
    status: string;
  };
  scenarios: ScenarioInfo[];
  default_scenario: string;
}
