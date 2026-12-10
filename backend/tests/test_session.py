"""Timeline, seek and checkpoint behaviour of the session layer (no HTTP)."""
import json

import pytest

from nsad_control.session import Session, list_checkpoints, safe_id

from .conftest import canonical


def test_rows_map_one_to_one_and_json_is_strict(storage):
    session = Session.start("comm_loss", storage)
    records = session.advance(10_000)
    assert session.finished
    assert [r["row"] for r in records] == list(range(len(records)))
    assert records[-1]["kind"] == "end"
    kinds = {r["kind"] for r in records}
    assert kinds == {"frame", "lost", "end"}
    for record in records:
        json.loads(canonical(record))  # raises on NaN tokens


def test_batching_does_not_change_observations(storage):
    """Playback speed only changes how many rows a pump step takes; results must not move."""
    one = Session.start("load_switch", storage)
    many = Session.start("load_switch", storage)
    a = [r for _ in range(400) for r in one.advance(1)]
    b = many.advance(400)
    assert [canonical(r) for r in a] == [canonical(r) for r in b]


def test_unobservable_rows_carry_null_not_zero(storage):
    session = Session.start("comm_loss", storage)
    records = session.advance(400)
    lost = [r for r in records if r["kind"] == "lost"]
    assert lost, "scenario must lose rows"
    recovery = next(r for r in records if r["kind"] == "frame" and r["row"] > 300
                    and r["core"]["status"] == "UNOBSERVABLE_MISSING_VALUE")
    assert recovery["core"]["gate1"]["score"] is None
    assert recovery["core"]["gate1"]["binary"] is None


def test_backward_seek_recomputes_identical_records(storage):
    session = Session.start("full_tour", storage)
    reference = [canonical(r) for r in session.advance(700)]
    result = session.seek(450)
    assert result["method"] == "checkpoint_restore_and_recompute" and result["restored_row"] == 400
    assert [canonical(r) for r in session.records] == reference[:450]
    session.advance(250)
    assert [canonical(r) for r in session.records] == reference
    assert session.rev == 1 and session.keep_since(0) == 400


def test_checkpoint_restore_continues_bit_identically(storage):
    session = Session.start("full_tour", storage)
    session.advance(600)
    manifest = session.save_checkpoint()
    restored = Session.restore(manifest["checkpoint_id"], storage)
    report = restored.restored_from
    assert report["identity_match"] == {"core": True, "phase2": True}
    assert report["phase2_ledger_bit_identical"] is True
    assert report["wheel_sha256_match"] is True
    a = session.advance(500)
    b = restored.advance(500)
    assert [canonical(r) for r in a] == [canonical(r) for r in b]
    continuity = [e for e in restored.control_log if e["type"] == "ledger_continuity"]
    assert continuity and all(e["non_decreasing"] for e in continuity)
    assert manifest["checkpoint_id"] in {c["checkpoint_id"] for c in list_checkpoints(storage)}


def test_tampered_checkpoint_is_refused(storage):
    session = Session.start("normal", storage)
    session.advance(50)
    manifest = session.save_checkpoint()
    target = storage / "checkpoints" / manifest["checkpoint_id"] / "rates.pkl"
    target.write_bytes(target.read_bytes() + b"x")
    with pytest.raises(ValueError, match="does not match its manifest"):
        Session.restore(manifest["checkpoint_id"], storage)


@pytest.mark.parametrize("bad", ["../etc", "a/b", "", ".hidden", "x" * 200, "a b"])
def test_checkpoint_ids_cannot_escape_storage(bad):
    with pytest.raises(ValueError):
        safe_id(bad)


def test_comm_loss_incidents_are_counted_once_per_layer(storage):
    session = Session.start("comm_loss", storage)
    session.advance(10_000)
    incidents = session.describe()["incidents"]
    for layer in ("preprocessor", "core", "phase2"):
        assert incidents[layer]["incident_count"] == 2
        assert incidents[layer]["unconfirmed"] == 0


def test_dropped_frame_counts_keep_their_basis(storage):
    """QA #2 m02: an aggregated count states whether it is an estimate and where it came from."""
    session = Session.start("comm_loss", storage)
    session.advance(10**6)
    final = {}
    for record in session.records:
        for event in record["events"]:
            if event["type"] == "incident":
                final[event["incident"]["key"]] = event["incident"]
    assert final
    expected = {"engine_estimate": True, "elapsed_time_estimate": True, "frame_id_gap": False}
    for incident in final.values():
        assert incident["confirmed_resumed"] and incident["dropped_frames"] is not None
        basis = incident["dropped_frames_basis"]
        assert incident["dropped_frames_is_estimate"] is expected[basis]
        if incident["origin"] in ("core", "phase2"):
            assert basis == "engine_estimate"  # NSAD's dropped_frames_estimate, aggregated


def test_gate2_call_work_and_current_frame_reading_are_distinct(storage):
    """A positive realtime Stage 2 value can come with zero allocator work in the same call.

    The UI must therefore never hide the engine's value behind the work counter
    (docs/qa/gate2_work_scan.json lists every such row of the seven scenarios).
    """
    session = Session.start("checkpoint_restart", storage)
    session.advance(642)
    for name in ("core", "phase2"):
        gate2 = session.records[640][name]["gate2"]
        assert gate2["stage2_ratio"] > 0 and gate2["stage2_evaluations"] == 0
    assert any(e["type"] == "retrospective_span" for e in session.records[640]["events"])
    zero = session.records[641]["core"]["gate2"]
    assert zero["stage2_ratio"] == 0.0 and zero["stage2_evaluations"] == 0  # exact zero, no work


def test_gate2_judgment_without_new_computation_full_tour_row_432(storage):
    """Reported reproduction: full_tour row 432, Phase 2, on the pinned wheel.

    No new Stage 2 / audit computation in this call, yet the engine returns a Stage 2
    ratio above the boundary with both the Stage 2 judgment and the audit flag set
    (from values computed earlier).  a102b11 rendered all three as 「未実行」.
    """
    session = Session.start("full_tour", storage)
    session.advance(433)
    gate2 = session.records[432]["phase2"]["gate2"]
    assert gate2["stage2_evaluations"] == 0 and gate2["audit_evaluations"] == 0
    assert gate2["stage2_ratio"] > 1.0  # above the decision boundary
    assert gate2["stage2_ratio"] == pytest.approx(1.106, abs=1e-3)  # host-independent precision
    assert gate2["stage2_flagged"] is True and gate2["audit_flagged"] is True
