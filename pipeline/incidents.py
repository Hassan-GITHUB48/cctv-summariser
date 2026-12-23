"""Turn per-frame detections into candidates and incidents with deterministic rules.

Two steps, both rule-based so the same detections always give the same result:
1. ``group_events``: detections of one class merge into a time window (a *candidate*),
   flagged and scored for severity.
2. ``group_incidents``: overlapping candidates merge into one *incident*, whose severity
   is the highest of its candidates.

The LLM never sees raw detections and never decides grouping, timing or severity:
it only writes the title, description and recommended action for each incident.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

VEHICLES = {"car", "truck", "motorcycle", "bicycle"}
AFTER_HOURS_FLAG = "unusual_hour"


@dataclass
class Candidate:
    """A continuous window in which one object class was visible."""

    id: str
    label: str
    start_s: float
    end_s: float
    keyframes: int  # keyframes in the window where the label was detected
    max_count: int  # most instances of the label seen in a single frame
    peak_confidence: float
    frame_path: str  # frame with the highest-confidence detection
    flags: list[str] = field(default_factory=list)
    wall_start: str | None = None
    wall_end: str | None = None
    severity: int = 1

    @property
    def duration_s(self) -> float:
        return round(self.end_s - self.start_s, 3)

    def to_dict(self) -> dict:
        return {**asdict(self), "duration_s": self.duration_s}


def candidate_severity(c: Candidate) -> int:
    """Severity 1-5 from fixed rules, so the same evidence always scores the same.

    Start at 1 (routine), then add one point for each:
      +1  a person (rather than only a vehicle)
      +1  on scene for 30 s or more       (+1 more at 120 s or more)
      +1  a group of 3 or more people
      +1  after hours (needs the recording start time)
      +1  a person still present when the footage ends (situation unresolved)
    capped at 5.
    """
    score = 1
    if c.label == "person":
        score += 1
    if c.duration_s >= 30:
        score += 1
    if c.duration_s >= 120:
        score += 1
    if "group" in c.flags:
        score += 1
    if AFTER_HOURS_FLAG in c.flags:
        score += 1
    if c.label == "person" and "present_at_end" in c.flags:
        score += 1
    return min(score, 5)


def _windows(timestamps: list[float], merge_gap_s: float) -> list[list[float]]:
    """Split sorted timestamps into runs where consecutive gaps are <= ``merge_gap_s``."""
    runs: list[list[float]] = []
    for t in timestamps:
        if runs and t - runs[-1][-1] <= merge_gap_s:
            runs[-1].append(t)
        else:
            runs.append([t])
    return runs


def _in_quiet_hours(moment: datetime, quiet_hours: tuple[int, int]) -> bool:
    start, end = quiet_hours  # e.g. (22, 6) wraps past midnight
    h = moment.hour
    return start <= h < end if start < end else h >= start or h < end


def group_events(
    events: list[dict],
    video_duration_s: float,
    merge_gap_s: float = 5.0,
    loiter_s: float = 30.0,
    group_size: int = 3,
    recording_start: datetime | None = None,
    quiet_hours: tuple[int, int] = (22, 6),
) -> list[Candidate]:
    """Turn detection events into candidate incidents, sorted by start time.

    Detections of the same label are merged into one window while the gap
    between sightings is at most ``merge_gap_s`` (tolerates a missed frame or
    two). Each window is then flagged by simple rules: prolonged person
    presence, groups of people, vehicle arrival/departure, and activity in
    quiet hours when the recording's wall-clock start is known.
    """
    by_label: dict[str, dict[float, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for e in events:
        by_label[e["label"]][e["timestamp_s"]].append(e)

    candidates: list[Candidate] = []
    edge_s = merge_gap_s  # windows this close to either end may have started/ended off-camera
    for label, frames in by_label.items():
        for run in _windows(sorted(frames), merge_gap_s):
            dets = [d for t in run for d in frames[t]]
            best = max(dets, key=lambda d: d["confidence"])
            c = Candidate(
                id="",
                label=label,
                start_s=run[0],
                end_s=run[-1],
                keyframes=len(run),
                max_count=max(len(frames[t]) for t in run),
                peak_confidence=best["confidence"],
                frame_path=best["frame_path"],
            )
            if label == "person" and c.duration_s >= loiter_s:
                c.flags.append("prolonged_presence")
            if label == "person" and c.max_count >= group_size:
                c.flags.append("group")
            if label in VEHICLES:
                c.flags.append("vehicle_visit")
            if c.start_s <= edge_s:
                c.flags.append("present_at_start")
            if c.end_s >= video_duration_s - edge_s:
                c.flags.append("present_at_end")
            if recording_start is not None:
                start = recording_start + timedelta(seconds=c.start_s)
                end = recording_start + timedelta(seconds=c.end_s)
                c.wall_start, c.wall_end = start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")
                if _in_quiet_hours(start, quiet_hours) or _in_quiet_hours(end, quiet_hours):
                    c.flags.append(AFTER_HOURS_FLAG)
            c.severity = candidate_severity(c)
            candidates.append(c)

    candidates.sort(key=lambda c: (c.start_s, c.label))
    for i, c in enumerate(candidates, start=1):
        c.id = f"C{i}"
    return candidates


@dataclass
class IncidentGroup:
    """One incident: candidates that overlap in time, treated as one situation."""

    id: str
    candidates: list[Candidate]

    @property
    def start_s(self) -> float:
        return min(c.start_s for c in self.candidates)

    @property
    def end_s(self) -> float:
        return max(c.end_s for c in self.candidates)

    @property
    def severity(self) -> int:
        return max(c.severity for c in self.candidates)

    @property
    def after_hours(self) -> bool:
        return any(AFTER_HOURS_FLAG in c.flags for c in self.candidates)

    @property
    def labels(self) -> list[str]:
        return sorted({c.label for c in self.candidates})

    @property
    def wall_start(self) -> str | None:
        return min(c.wall_start for c in self.candidates) if self.candidates[0].wall_start else None

    @property
    def wall_end(self) -> str | None:
        return max(c.wall_end for c in self.candidates) if self.candidates[0].wall_end else None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "start_s": self.start_s,
            "end_s": self.end_s,
            "wall_start": self.wall_start,
            "wall_end": self.wall_end,
            "severity": self.severity,
            "after_hours": self.after_hours,
            "labels": self.labels,
            "candidate_ids": [c.id for c in self.candidates],
        }


def group_incidents(candidates: list[Candidate], join_gap_s: float = 2.0) -> list[IncidentGroup]:
    """Merge candidates whose time windows overlap (or are within ``join_gap_s``) into incidents.

    E.g. a person and a bicycle seen together become one incident. Deterministic:
    the same candidates always produce the same incidents, in start-time order.
    """
    groups: list[list[Candidate]] = []
    for c in sorted(candidates, key=lambda c: (c.start_s, c.id)):
        if groups and c.start_s <= max(x.end_s for x in groups[-1]) + join_gap_s:
            groups[-1].append(c)
        else:
            groups.append([c])
    return [IncidentGroup(id=f"I{i}", candidates=g) for i, g in enumerate(groups, start=1)]
