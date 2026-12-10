// Regression tests for the information horizon (M04, M06), outage-history (M05) and
// Gate 2 work/current-frame separation.  Run: npm test  (node --test, type stripping).
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  diagnosisKnownAt,
  entryKnownAt,
  episodesKnownAt,
  incidentsKnownAt,
  knownRow,
  phase2AlarmRowsAt,
  stage2Reading,
  stage2Work,
  staleNotice,
  type EpisodeEntry,
  type Incident,
  type IncidentHistory,
} from "../src/timeline.ts";

const clock = (row: number | null) => ({ valid_index: row, frame_id: row, timestamp: row, row });

function entry(episodeRow?: number, decisionRow?: number, start = 420, end = 427): EpisodeEntry {
  return {
    key: "phase2:realtime:1",
    engine: "phase2",
    channel: "realtime",
    episode: episodeRow === undefined ? undefined : ({ start: clock(start), end: clock(end), record: { episode_id: 1 } } as never),
    decision: decisionRow === undefined ? undefined : ({ emits_notification: true, record: { episode_id: 1 } } as never),
    episodeReturnedRow: episodeRow,
    decisionReturnedRow: decisionRow,
  };
}

test("LIVE horizon includes the finite end row so its flush notifications are listed (M06)", () => {
  assert.equal(knownRow(901, null), 900);
  const flushed = entry(900, 900, 880, 899);
  assert.equal(episodesKnownAt([flushed], knownRow(901, null)).length, 1);
  // INSPECT of the last frame row does not yet know the flush.
  assert.equal(episodesKnownAt([flushed], knownRow(901, 899)).length, 0);
});

test("INSPECT does not show a diagnosis returned after the inspected row (M04)", () => {
  const returnedLater = entry(428, 428);
  assert.equal(diagnosisKnownAt([returnedLater], "phase2", 421, 421), undefined);
  assert.equal(diagnosisKnownAt([returnedLater], "phase2", 421, 428)?.episodeReturnedRow, 428);
});

test("an entry known only in part keeps only the returned part", () => {
  const view = entryKnownAt(entry(428, 460), 430);
  assert.ok(view?.episode);
  assert.equal(view?.decision, undefined);
  assert.equal(view?.decisionReturnedRow, undefined);
  assert.equal(entryKnownAt(entry(428, 460), 427), undefined);
});

test("outage recovery is not shown before the row that confirmed it (M04)", () => {
  const open = { key: "phase2:300", confirmed_resumed: false, first_row: 302, last_row: 302 } as Incident;
  const resumed = { ...open, confirmed_resumed: true, last_row: 345 } as Incident;
  const history: IncidentHistory = new Map([["phase2:300", [{ row: 302, incident: open }, { row: 345, incident: resumed }]]]);
  assert.equal(incidentsKnownAt(history, 315)[0].confirmed_resumed, false);
  assert.equal(incidentsKnownAt(history, 345)[0].confirmed_resumed, true);
  assert.deepEqual(incidentsKnownAt(history, 301), []);
});

test("disconnected screens label their values as history (M05)", () => {
  assert.equal(staleNotice(true, 10, "2026-12-10T00:00:00.000Z"), null);
  const text = staleNotice(false, 512, "2026-12-10T01:02:03.456Z");
  assert.match(text ?? "", /履歴/);
  assert.match(text ?? "", /row 512/);
  assert.match(text ?? "", /2026-12-10 01:02:03Z/);
});

const g2 = (ratio: number | null, work: number | null) => ({
  stage1_ratio: 0, stage2_ratio: ratio, realtime_ratio: 0, flagged: false, stage2_flagged: false,
  audit_flagged: false, stabilized_regime: 0, dominant_sensor: 0, dominant_sign: 0,
  stage2_evaluations: work, audit_evaluations: 0,
});

test("Gate 2: look-back work never decides whether the current frame was evaluated", () => {
  // Work in this call (possibly retrospective) with an exact zero realtime value.
  assert.deepEqual(stage2Reading(g2(0, 12), true), { kind: "value", value: 0, realtime: "zero_ambiguous" });
  // A positive realtime value is shown even if the counter reports no work in this call.
  assert.deepEqual(stage2Reading(g2(0.42, 0), true), { kind: "value", value: 0.42, realtime: "evaluated" });
  assert.deepEqual(stage2Work(g2(0.42, 0)), { stage2: 0, audit: 0 });
  // Exact zero with no work is still shown as the engine's value, not as missing.
  assert.deepEqual(stage2Reading(g2(0, 0), true), { kind: "value", value: 0, realtime: "zero_ambiguous" });
  assert.deepEqual(stage2Reading(g2(null, 0), true), { kind: "unobservable" });
  assert.deepEqual(stage2Reading(g2(0.5, 3), false), { kind: "unobservable" });
  assert.deepEqual(stage2Work(g2(0, null)), { stage2: null, audit: 0 });
  // full_tour row 432, Phase 2 (pinned wheel): judged from already computed values with no
  // new computation in this call.  The a102b11 screen showed all three as 「未実行」.
  const row432 = g2(1.1061019676369266, 0);
  assert.deepEqual(stage2Reading(row432, true), { kind: "value", value: 1.1061019676369266, realtime: "evaluated" });
  assert.deepEqual(stage2Work(row432), { stage2: 0, audit: 0 });
});

test("D panel alarm rows are counted up to the inspected row, not over the session", () => {
  // load_switch row 3 case from the re-audit: the session holds later alarm rows, but at
  // row 3 none had been returned, so the INSPECT view must show 0 / 0.
  const frame = (row: number, alarm: boolean, inWindow: boolean, observable = true) => ({
    row, kind: "frame", in_transition_window: inWindow, events: [],
    phase2: { observable, status: alarm ? "OBSERVED_ALARM" : "OBSERVED_NORMAL" },
  }) as never;
  const records = [
    frame(0, false, false), frame(1, false, false), frame(2, false, false), frame(3, false, true),
    frame(4, true, true), frame(5, true, false), frame(6, true, false, false),
    { row: 7, kind: "lost", events: [] } as never, frame(8, true, false),
  ];
  assert.deepEqual(phase2AlarmRowsAt(records, 3), { transition: 0, steady: 0, transitionRows: 1, steadyRows: 3 });
  assert.deepEqual(phase2AlarmRowsAt(records, 5), { transition: 1, steady: 1, transitionRows: 2, steadyRows: 4 });
  // Unobservable and lost rows are not counted (same basis as the session tallies).
  assert.deepEqual(phase2AlarmRowsAt(records, 99), { transition: 1, steady: 2, transitionRows: 2, steadyRows: 5 });
});
