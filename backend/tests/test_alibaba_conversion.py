"""Raw table conversion fixtures; these are not acquired Alibaba telemetry."""

import csv
import hashlib
import importlib.util
import io
import json
import tarfile
from pathlib import Path

import pytest

from nsad_control.replay import deployment_for, samples


@pytest.fixture
def converter():
    path = Path(__file__).resolve().parents[2] / "scripts/alibaba_v2018.py"
    spec = importlib.util.spec_from_file_location("cp2_alibaba", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_c5_calibration_and_expiry_without_completion(converter):
    times = [1, 5, 10, 100, 345600, 345635, 347500]
    intervals = [(1, 5, 100), (10, 60, 200), (345600, -1, 500)]
    tags, _, bounds = converter.c5(times, intervals)
    assert bounds["lease_seconds"] == 900
    assert tags[1] == "tier0_idle|settling_0_60s"
    assert tags[-3:] == ["tier2_high_batch|onset_0_30s", "tier2_high_batch|steady_active", "tier0_idle|settled_idle"]
    later = converter.c5(times + [349000], intervals + [(349000, 349020, 9000)])
    assert later[0][:-1] == tags and later[2] == bounds


def test_streamed_archive_preserves_source_id_and_invalid_fields(converter, tmp_path, monkeypatch, capsys):
    path = tmp_path / "machine_usage.tar.gz"
    data = b"other,0,9,8,,,0,0,0\nm_384,11,37,20,,,5,2,101\nm_384,1,1,2,,,1,2,\n"
    with tarfile.open(path, "w:gz") as archive:
        member = tarfile.TarInfo("machine_usage.csv")
        member.size = len(data)
        archive.addfile(member, io.BytesIO(data))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setitem(converter.ARCHIVES, "machine_usage", (path.stat().st_size, sha))
    dest = tmp_path / "cut.csv"
    converter.extract(tmp_path, "m_384", dest)
    spec = json.loads(capsys.readouterr().out)
    source = samples(dest.read_bytes(), spec, deployment_for(spec), [0, 20])
    assert source.identifiers == ["3", "2"]
    assert source.trace.frame_ids.tolist() == [0, 1]
    assert source.quality == [{"disk_io_percent": "source_missing"}, {"disk_io_percent": "out_of_range"}]
    assert "tag" not in next(csv.reader(dest.read_text().splitlines()))
    assert spec["reference_policy"] == "LONGEST_CONTIGUOUS"
    assert spec["id"] == "replay-m_384-core-longest"
    assert spec["archives"] == {"machine_usage": sha}
    dest.unlink()
    monkeypatch.setitem(converter.ARCHIVES, "machine_usage", (path.stat().st_size, "0" * 64))
    with pytest.raises(ValueError, match="SHA-256"):
        converter.extract(tmp_path, "m_384", dest)
    assert not dest.exists()


def test_operator_instance_cut_matches_verified_full_table(converter, tmp_path, monkeypatch, capsys):
    import gzip

    table_data = {
        "machine_usage": "m_384,10,11,12,,,1,1,3\nm_384,345610,12,13,,,2,2,4\n",
        "batch_task": "t,1,j,M,ok,1,2,100,1\n",
        "batch_instance": "i,t,j,M,ok,4,6,other,1,1,0,0,0,0\ni,t,j,M,ok,9,20,m_384,1,1,0,0,0,0\n",
    }
    for name, content in table_data.items():
        archive_path = tmp_path / f"{name}.tar.gz"
        with tarfile.open(archive_path, "w:gz") as archive:
            member = tarfile.TarInfo(name + ".csv")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content.encode()))
        data = archive_path.read_bytes()
        monkeypatch.setitem(converter.ARCHIVES, name, (len(data), hashlib.sha256(data).hexdigest()))
    dest = tmp_path / "full.csv"
    converter.extract(tmp_path, "m_384", dest, True)
    full = json.loads(capsys.readouterr().out)
    line = table_data["batch_instance"].splitlines()[1]
    subset = tmp_path / "subset.gz"
    subset.write_bytes(gzip.compress(("2," + line + "\n").encode()))
    converter.extract(tmp_path, "m_384", tmp_path / "cut.csv", True, instance_cut=subset)
    cut = json.loads(capsys.readouterr().out)
    assert full["csv_sha256"] == cut["csv_sha256"] and full["tag_calibration"] == cut["tag_calibration"]
    assert "batch_instance" not in cut["archives"]
    assert cut["batch_instance_cut"]["sha256"] == hashlib.sha256(subset.read_bytes()).hexdigest()
    for damaged in ("", "2," + line.replace("m_384", "other"), "2," + line + "\n2," + line):
        subset.write_bytes(gzip.compress(damaged.encode()))
        with pytest.raises(ValueError):
            converter.extract(tmp_path, "m_384", tmp_path / "bad.csv", True, instance_cut=subset)
