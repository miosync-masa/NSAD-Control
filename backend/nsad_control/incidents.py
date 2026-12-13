"""Communication-outage incident accounting (integrator responsibility).

The engine reports outage *events* and leaves incident counting to the
integrator.  The rule implemented here is the NSAD acceptance contract
(``doc/operations/comm_loss_incident_accounting_contract_ja.md``): two events
belong to the same physical outage if and only if they carry the same
observation watermark.  No wall-clock or timeout heuristic is used, and records
whose watermark is unknown are never merged with each other.
"""
from __future__ import annotations

from typing import Any

#: Where each report form carries the watermark, the resume time and the duration.
_FIELDS = {
    ("engine", "recovery_row"): ("prev_timestamp", "resumed_timestamp", "gap_duration"),
    ("engine", "explicit_notification"): ("last_valid_timestamp", "current_timestamp", "outage_duration"),
    ("preprocessor", "recovery_row"): ("previous_timestamp", "timestamp", None),
    ("preprocessor", "explicit_notification"): ("previous_timestamp", "timestamp", None),
}


class IncidentLedger:
    """Correlates raw outage events of one reporting layer into incidents."""

    def __init__(self, origin: str, sampling_interval: float) -> None:
        self.origin = origin
        self.sampling_interval = float(sampling_interval)
        self.incidents: dict[str, dict] = {}
        self._unknown = self._raw = self._unconfirmed = self._count = 0

    def absorb(self, event: dict, row: int) -> dict:
        """Add one raw event and return the incident it belongs to."""
        layer = "preprocessor" if self.origin == "preprocessor" else "engine"
        watermark_key, resume_key, duration_key = _FIELDS[(layer, event["form"])]
        raw: dict[str, Any] = event["raw"]
        watermark = raw.get(watermark_key)
        resume = raw.get(resume_key)
        duration = raw.get(duration_key) if duration_key else None
        if duration is None and watermark is not None and resume is not None:
            duration = resume - watermark
        if watermark is None:
            # Unknown watermark: its own incident, never merged on ``null``.
            self._unknown += 1
            key = f"{self.origin}:unknown:{self._unknown}"
        else:
            key = f"{self.origin}:{watermark!r}"
        incident = self.incidents.get(key)
        if incident is None:
            self._count += 1
            self._unconfirmed += 1
            incident = {
                "key": key, "origin": self.origin, "watermark": watermark,
                "raw_events": 0, "notifications": 0, "recovery_rows": 0,
                "confirmed_resumed": False, "resumed_timestamp": None,
                "duration": None, "dropped_frames": None, "dropped_frames_is_estimate": None,
                "dropped_frames_basis": None,
                "first_row": int(row), "last_row": int(row),
            }
        self._raw += 1
        incident["raw_events"] += 1
        incident["last_row"] = int(row)
        if duration is not None and (incident["duration"] is None or duration > incident["duration"]):
            incident["duration"] = duration
        if event["form"] == "recovery_row":
            incident["recovery_rows"] += 1
            if not incident["confirmed_resumed"]:
                self._unconfirmed -= 1
            incident["confirmed_resumed"] = True
            incident["resumed_timestamp"] = resume
            # NSAD names its own count an estimate (dropped_frames_estimate); keep that label.
            dropped, basis = raw.get("dropped_frames_estimate"), "engine_estimate"
            if dropped is None and raw.get("frame_id") is not None and raw.get("previous_frame_id") is not None:
                dropped, basis = raw["frame_id"] - raw["previous_frame_id"] - 1, "frame_id_gap"
            if dropped is not None:
                incident["dropped_frames"] = int(dropped)
                incident["dropped_frames_is_estimate"] = basis == "engine_estimate"
                incident["dropped_frames_basis"] = basis
        else:
            incident["notifications"] += 1
            if not incident["confirmed_resumed"] and incident["duration"] is not None:
                # Only an explicit notification so far: the frame count is an estimate.
                incident["dropped_frames"] = int(incident["duration"] // self.sampling_interval)
                incident["dropped_frames_is_estimate"] = True
                incident["dropped_frames_basis"] = "elapsed_time_estimate"
        self.incidents[key] = incident
        return dict(incident)

    def summary(self) -> dict:
        return {
            "origin": self.origin,
            "incident_count": self._count,
            "raw_event_count": self._raw,
            "unconfirmed": self._unconfirmed,
        }
