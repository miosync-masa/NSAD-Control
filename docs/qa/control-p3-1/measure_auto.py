"""Sum P2 auto checkpoint member sizes in fresh profile_session.py output."""

import json
import sys
from pathlib import Path

members = ("adapter.json", "core.ckpt", "phase2.ckpt", "rates.pkl", "manifest.json")
(root,) = (Path(sys.argv[1]) / "sessions").glob("*/auto")
total = dict.fromkeys(members, 0)
results = []
for i, directory in enumerate(sorted(root.glob("[0-9]*")), 1):
    if int(directory.name) != i * 200:
        raise ValueError("auto position mismatch")
    sizes = {name: (directory / name).stat().st_size for name in members}
    for name, size in sizes.items():
        total[name] += size
    if i in (1, 25, 50, 100, 150, 171):
        results.append({"head": i * 200, "bytes": sizes, "sum_bytes": total.copy()})
if len(results) != 6 or i != 171:
    raise ValueError("expected P2 m_384 full run")
print(json.dumps(results, indent=2))
