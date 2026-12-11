"""Local CSV contract and sealed restore. These fixtures are not Alibaba measurements."""

import csv
import errno
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from nsad_control import replay, synthetic
from nsad_control.checkpoints import CheckpointRejected
from nsad_control.session import VOLATILE_RECORD_FIELDS, Session


def csv_spec(directory, tagged=True):
    trace = synthetic.reference_trace()
    ref_rows = len(trace)
    path = directory / "source.csv"
    with path.open("w", newline="") as output:
        rows = csv.writer(output)
        rows.writerow(
            ["source_id", "timestamp", *synthetic.FEATURE_NAMES, *(["tag", "tag_available_at"] if tagged else [])]
        )
        for i in range(ref_rows + 16):
            index = i % ref_rows
            stamp = i if i < ref_rows + 8 else i + 5
            row = list(trace.values[index])
            if i == ref_rows + 3:
                row[1] = ""
            if i == ref_rows + 10:
                row[-1] = 0
            rows.writerow([f"input/{i}", stamp, *row, *([trace.tags[index], stamp] if tagged else [])])
    content = {
        "id": "replay-test",
        "schema": replay.SCHEMA,
        "equipment_id": "pump",
        "stream_id": "fixture-001",
        "time_origin": "seconds from start",
        "dataset": "QA fixture",
        "data_origin": "synthetic",
        "origin": "generated for unit tests",
        "version": "1",
        "reference": [0, ref_rows],
        "evaluation": [ref_rows, ref_rows + 30],
        "tag_source": "test controller" if tagged else None,
        "sampling_interval": 1,
        "rate_time_unit": 3600,
        "features": [
            {
                "name": k,
                "unit": synthetic.FEATURE_UNITS[k],
                "engine_unit": synthetic.ENGINE_FEATURE_UNITS[k],
                "kind": synthetic.FEATURE_KINDS[k],
            }
            for k in synthetic.FEATURE_NAMES
        ],
        "csv_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    spec = directory / "source.json"
    spec.write_text(json.dumps(content))
    return spec, path, content


def stable(rows):
    return [{k: v for k, v in row.items() if k not in VOLATILE_RECORD_FIELDS} for row in rows]


def test_cold_process_resume_and_refuse_changed_inputs(tmp_path, monkeypatch):
    spec, csv_path, content = csv_spec(tmp_path)
    bundle = replay.prepare(spec, csv_path, tmp_path)
    assert bundle["reference"]["last_source_id"] == f"input/{content['reference'][1] - 1}"
    monkeypatch.setenv("NSAD_CONTROL_REPLAY_CATALOG", str(tmp_path))
    session = Session.start("replay-test", tmp_path / "storage")
    session.advance(6)
    checkpoint = session.save_checkpoint()["checkpoint_id"]
    expected = stable(session.advance(9))
    child = """
import json,sys
from pathlib import Path
from nsad_control.session import Session,VOLATILE_RECORD_FIELDS
s = Session.restore(sys.argv[1], Path(sys.argv[2]))
print(json.dumps([{k:v for k,v in r.items() if k not in VOLATILE_RECORD_FIELDS} for r in s.advance(9)],
                 allow_nan=False))
"""
    stdout = subprocess.check_output([sys.executable, "-c", child, checkpoint, str(tmp_path / "storage")], text=True)
    assert json.loads(stdout.splitlines()[-1]) == expected
    assert any(event["type"] == "comm_loss" for row in expected for event in row["events"])
    assert expected[4]["preprocessor"]["counter_reset"]
    package = tmp_path / "replay-test"
    original = (package / "manifest.json").read_bytes()
    manifest = json.loads(original)
    manifest["spec"]["equipment_id"] = "other"
    (package / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="source changed"):
        session.advance(1)
    with pytest.raises(CheckpointRejected, match="deployment has changed"):
        Session.restore(checkpoint, tmp_path / "storage")
    (package / "manifest.json").write_bytes(original)
    (package / "samples.csv").write_bytes(b"")
    with pytest.raises(ValueError, match="CSV hash"):
        Session.start("replay-test", tmp_path / "storage")


def test_tagless_core_and_aborted_install(tmp_path, monkeypatch):
    spec, csv_path, _ = csv_spec(tmp_path, tagged=False)
    with monkeypatch.context() as scoped:

        def fail(path):
            raise OSError(errno.ENOSPC, "storage full")

        scoped.setattr(replay, "fsync_file_strict", fail)
        with pytest.raises(OSError, match="storage full"):
            replay.prepare(spec, csv_path, tmp_path)
    assert not (tmp_path / "replay-test").exists()
    replay.prepare(spec, csv_path, tmp_path)
    result = replay.load_replay("replay-test", root=tmp_path)
    assert result.references.phase2 is None and not result.trace().tags
    env = dict(os.environ, NSAD_CONTROL_REPLAY_CATALOG=str(tmp_path))
    output = subprocess.check_output(
        [sys.executable, "-m", "nsad_control.replay", "core", "replay-test"], env=env, text=True
    )
    rows = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    assert len(rows) == len(result.trace()) + 1 and rows[-1]["kind"] == "end"
    assert rows[0]["source_id"].startswith("input/") and rows[0]["input"][-1] is None


@pytest.mark.parametrize("change", ["future", "order", "duplicate", "columns", "nonfinite", "overlap"])
def test_source_contract_rejects_invalid_rows(tmp_path, change):
    spec, _, metadata = csv_spec(tmp_path)
    metadata["features"] = [{"name": "x", "unit": "%", "engine_unit": "%", "kind": "instantaneous"}]
    rows = ["source_id,timestamp,x,tag,tag_available_at", "a,0,1,s,0", "b,1,,s,1"]
    if change == "future":
        rows[1] = "a,0,1,s,1"
    elif change == "order":
        rows[2] = "b,0,1,s,0"
    elif change == "duplicate":
        rows[2] = "a,1,1,s,1"
    elif change == "columns":
        rows[0] = rows[0].replace("x,", "y,")
    elif change == "nonfinite":
        rows[1] = "a,0,inf,s,0"
    else:
        metadata["reference"][1] += 1
    with pytest.raises(ValueError):
        dep = replay.deployment_for(metadata)
        replay.samples("\n".join(rows).encode(), metadata, dep, [0, 10])


def test_evaluation_mutation_does_not_change_reference_matrix(tmp_path):
    _, _, metadata = csv_spec(tmp_path)
    metadata.update(
        features=[{"name": "counter", "unit": "u", "engine_unit": "u/s", "kind": "counter"}],
        reference=[0, 3],
        evaluation=[3, 5],
        tag_source=None,
    )
    dep = replay.deployment_for(metadata)
    data = b"source_id,timestamp,counter\na,0,0\nb,1,2\nc,2,5\nd,3,0\n"

    def matrix(raw):
        trace = replay.samples(raw, metadata, dep, metadata["reference"]).trace
        return (
            dep.new_rates()
            .process_chunk(
                trace.values, feature_names=dep.feature_names, frame_ids=trace.frame_ids, timestamps=trace.timestamps
            )
            .values
        )

    np.testing.assert_array_equal(matrix(data), matrix(data.replace(b"d,3,0", b"d,3,42")))


def test_interrupted_install_is_invisible_and_retryable(tmp_path, monkeypatch):
    import signal

    spec, csv_path, _ = csv_spec(tmp_path)
    child = """
import os,sys,signal
from pathlib import Path
from nsad_control import replay
real=os.link
def stop(src,dst,*a,**k):
    if Path(dst).name == "READY":
        os.kill(os.getpid(),signal.SIGKILL)
    return real(src,dst,*a,**k)
os.link=stop
replay.prepare(*map(Path,sys.argv[1:]))
"""
    process = subprocess.run([sys.executable, "-c", child, str(spec), str(csv_path), str(tmp_path)], check=False)
    assert process.returncode == -signal.SIGKILL
    monkeypatch.setenv("NSAD_CONTROL_REPLAY_CATALOG", str(tmp_path))
    assert not replay.catalogue_entries()
    with pytest.raises(ValueError, match="READY"):
        replay.load_replay("replay-test")
    replay.prepare(spec, csv_path, tmp_path)
    (listed,) = replay.catalogue_entries()
    assert listed["id"] == "replay-test"
    assert len(replay.load_replay("replay-test").trace()) == 16


def test_counterfactual_branches_have_identical_warmup_and_core(tmp_path, monkeypatch):
    import runpy

    spec, path, meta = csv_spec(tmp_path)
    source = synthetic.reference_trace()
    count = len(source)
    with path.open(newline="") as stream:
        prefix = list(csv.reader(stream))[: count + 1]
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerows(prefix)
        for row in range(316):
            stamp = count + row
            writer.writerow([f"eval/{row}", stamp, *source.values[row], synthetic.TAG_MID, stamp])
    meta.update(csv_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), evaluation=[count, count + 316])
    variants = []
    for label, tag in [("actual", None), ("alternate", synthetic.TAG_HIGH)]:
        meta.update(
            id="replay-" + label,
            r3_window={
                "warmup": 256,
                "rows": 60,
                "start": count + 256,
                "observed": synthetic.TAG_MID,
                "replacement": tag,
            },
        )
        spec.write_text(json.dumps(meta))
        replay.prepare(spec, path, tmp_path)
        variants.append(meta["id"])
    monkeypatch.setenv("NSAD_CONTROL_REPLAY_CATALOG", str(tmp_path))
    tools = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/compare_tag_pair.py"))
    result = tools["compare"](*variants, tmp_path / "storage")
    assert result["paired_observations"] == 60
    assert result["core_mismatches"] == 0 and result["phase2_differing_rows"] > 0


def test_reference_policy_selects_one_run_and_breaks_length_ties_chronologically():
    mask = np.array([1, 0, 0, 1, 1, 1, 0, 1, 1, 1], dtype=bool)
    assert tuple(replay.select_reference_run(mask, "FIRST_CONTIGUOUS")) == (0, 1)
    assert tuple(replay.select_reference_run(mask, "LONGEST_CONTIGUOUS")) == (3, 6)
    with pytest.raises(ValueError, match="unknown reference policy"):
        replay.select_reference_run(mask, "other")
    with pytest.raises(ValueError, match="no observable reference run"):
        replay.select_reference_run(~np.ones(3, dtype=bool), "LONGEST_CONTIGUOUS")
