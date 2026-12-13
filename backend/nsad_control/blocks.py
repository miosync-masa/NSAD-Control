"""Private, disposable input blocks. Deployment limits never filter rows."""

import json
import os
import sqlite3
from collections.abc import Sequence

import numpy as np


def scratch():
    # An empty filename opens a private on-disk database removed on close.
    db = sqlite3.connect("", check_same_thread=False, cached_statements=0)
    db.executescript("PRAGMA temp_store=FILE; PRAGMA cache_size=-4096; PRAGMA mmap_size=0;")
    return db


class Column(Sequence):
    def __init__(self, blocks, field, length):
        self.blocks, self.field, self.length = blocks, field, length

    def __len__(self):
        return self.length

    def __getitem__(self, index):
        if isinstance(index, slice):
            rows = [self[i] for i in range(*index.indices(len(self)))]
            return np.asarray(rows) if self.field in (0, 2, 3) else rows
        index = int(index)  # NumPy indices otherwise bind to SQLite as blobs.
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        return self.blocks.at(index)[self.field]

    @property
    def nbytes(self):
        return len(self) * self[0].nbytes


class InputBlocks:
    def __init__(self):
        self.db = scratch()
        self.db.executescript("""
          CREATE TABLE ids(id TEXT PRIMARY KEY);
          CREATE TABLE tags(tag TEXT PRIMARY KEY);
          CREATE TABLE samples(i INTEGER PRIMARY KEY, x BLOB, tag TEXT, t BLOB, id TEXT, available BLOB, flags TEXT);
        """)
        self.length = self.longest = 0
        self.start = -1
        self.cache = []

    def identify(self, identifier):
        return self.db.execute("INSERT OR IGNORE INTO ids VALUES (?)", (identifier,)).rowcount == 1

    def tag(self, tag):
        self.longest = max(self.longest, len(tag.encode()))
        self.db.execute("INSERT OR IGNORE INTO tags VALUES (?)", (tag,))

    def envelope(self):
        u = self.db.execute("SELECT COUNT(*) FROM tags").fetchone()[0]
        try:
            upper, width = (int(os.getenv("NSAD_CONTROL_" + k, "0")) for k in ("U_MAX", "L_MAX"))
        except ValueError:
            upper = width = 0
        status = "unspecified"
        if min(upper, width) > 0:
            status = "within" if u <= upper and self.longest <= width else "outside"
        return dict(tag_count=u, max_utf8_bytes=self.longest, u_max=upper, l_max=width, tag_envelope=status)

    def append(self, row, tag, stamp, identifier, when, flags):
        self.db.execute(
            "INSERT INTO samples VALUES(?,?,?,?,?,?,?)",
            (self.length, np.asarray(row, dtype=np.float64).tobytes(), tag,
             np.float64(stamp).tobytes(), identifier, None if when is None else np.float64(when).tobytes(),
             json.dumps(flags)),
        )
        self.length += 1

    def at(self, index):
        if not self.start <= index < self.start + len(self.cache):
            self.start = index
            self.cache = []
            size = 0
            for i, x, tag, t, name, available, flags in self.db.execute(
                "SELECT * FROM samples WHERE i>=? ORDER BY i LIMIT 256", (index,)
            ):
                self.cache.append(
                    (
                        np.frombuffer(x, dtype=np.float64),
                        tag,
                        np.int64(i),
                        np.frombuffer(t, dtype=np.float64)[0],
                        name,
                        None if available is None else float(np.frombuffer(available, dtype=np.float64)[0]),
                        json.loads(flags),
                    )
                )
                size += len(x) + 4 * (len(tag or "") + len(name) + len(flags))
                if size >= 1 << 20:
                    break
        return self.cache[index - self.start]

    def column(self, field, enabled=True):
        return Column(self, field, self.length if enabled else 0)
