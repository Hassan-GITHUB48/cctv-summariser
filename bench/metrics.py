"""Recall against every-frame detection.

Ground truth is what the same detector finds when it looks at every frame. Its detections are
linked into *tracks*, one per object appearance, and a sampling mode "finds" an object if any
frame it kept contains a detection of that track. This measures what sampling loses, not how
accurate YOLO is.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

Box = tuple[int, int, int, int]


@dataclass
class Track:
    """One object followed through consecutive frames: frame index -> bounding box, in frame order."""

    label: str
    boxes: dict[int, Box] = field(default_factory=dict)

    @property
    def last_frame(self) -> int:
        return next(reversed(self.boxes))

    def visible_s(self, fps: float) -> float:
        return (self.last_frame - next(iter(self.boxes)) + 1) / fps


def iou(a: Box, b: Box) -> float:
    """Intersection over union of two x1, y1, x2, y2 boxes."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def build_tracks(events: list[dict], fps: float, min_iou: float = 0.3, max_gap_s: float = 1.0) -> list[Track]:
    """Link every-frame detections into tracks, best overlap first.

    A detection joins the same-class track it overlaps most, if that track was seen within
    ``max_gap_s`` (so a briefly missed detection doesn't split an object in two).
    """
    by_frame: dict[int, list[dict]] = defaultdict(list)
    for e in events:
        by_frame[e["frame_index"]].append(e)

    tracks: list[Track] = []
    for frame in sorted(by_frame):
        active = [t for t in tracks if frame - t.last_frame <= max_gap_s * fps]
        pairs = sorted(
            (
                (iou(t.boxes[t.last_frame], e["bbox"]), ti, ei)
                for ti, t in enumerate(active)
                for ei, e in enumerate(by_frame[frame])
                if t.label == e["label"]
            ),
            reverse=True,
        )
        used_tracks: set[int] = set()
        used_events: set[int] = set()
        for overlap, ti, ei in pairs:
            if overlap < min_iou:
                break
            if ti not in used_tracks and ei not in used_events:
                active[ti].boxes[frame] = by_frame[frame][ei]["bbox"]
                used_tracks.add(ti)
                used_events.add(ei)
        for ei, e in enumerate(by_frame[frame]):
            if ei not in used_events:
                tracks.append(Track(e["label"], {frame: e["bbox"]}))
    return tracks


def found(track: Track, events: list[dict], min_iou: float = 0.5) -> bool:
    """True if any sampled detection matches this track in the same frame."""
    return any(
        e["label"] == track.label
        and e["frame_index"] in track.boxes
        and iou(track.boxes[e["frame_index"]], e["bbox"]) >= min_iou
        for e in events
    )


def recall(tracks: list[Track], events: list[dict], fps: float, min_visible_s: float) -> tuple[int, int]:
    """(objects found, objects in total), counting only objects visible for ``min_visible_s`` or longer."""
    eligible = [t for t in tracks if t.visible_s(fps) >= min_visible_s]
    return sum(found(t, events) for t in eligible), len(eligible)


def recall_by_offset(
    tracks: list[Track], events: list[dict], fps: float, step: int, min_visible_s: float
) -> list[float]:
    """Interval-sampling recall for every possible first frame (0 to ``step`` - 1).

    Shows how much of a recall figure is luck in where the samples happen to land. It needs no
    extra detection: sampling every ``step`` frames is a subset of the every-frame run.
    """
    out = []
    for offset in range(step):
        hit, total = recall(tracks, [e for e in events if e["frame_index"] % step == offset], fps, min_visible_s)
        out.append(hit / total if total else 0.0)
    return out
