from datetime import datetime

import pytest

from pipeline.incidents import Candidate, candidate_severity, group_events, group_incidents


def ev(t: float, label: str = "person", conf: float = 0.8) -> dict:
    return {
        "timestamp_s": t,
        "frame_index": int(t * 10),
        "label": label,
        "confidence": conf,
        "bbox": (0, 0, 10, 10),
        "frame_path": f"frames/{t}.jpg",
    }


def test_merges_close_sightings_and_splits_on_gaps() -> None:
    events = [ev(10), ev(12), ev(14), ev(30), ev(32)]  # 16 s gap > 5 s merge gap
    cands = group_events(events, video_duration_s=60)
    assert [(c.start_s, c.end_s, c.keyframes) for c in cands] == [(10, 14, 3), (30, 32, 2)]
    assert [c.id for c in cands] == ["C1", "C2"]


def test_labels_are_grouped_separately() -> None:
    cands = group_events([ev(10), ev(10, "car"), ev(12, "car")], video_duration_s=60)
    assert {(c.label, c.keyframes) for c in cands} == {("person", 1), ("car", 2)}
    assert "vehicle_visit" in next(c for c in cands if c.label == "car").flags


def test_prolonged_presence_and_group_flags() -> None:
    long_stay = [ev(t) for t in range(10, 46, 2)]  # 10..44 s = 34 s
    crowd = [ev(50, conf=c) for c in (0.9, 0.8, 0.7)]  # three people in one frame
    cands = group_events(long_stay + crowd, video_duration_s=120)
    assert "prolonged_presence" in cands[0].flags
    assert cands[1].max_count == 3 and "group" in cands[1].flags
    assert cands[1].peak_confidence == 0.9


def test_edge_flags() -> None:
    cands = group_events([ev(1), ev(58)], video_duration_s=60)
    assert "present_at_start" in cands[0].flags
    assert "present_at_end" in cands[1].flags


def test_unusual_hour_uses_wall_clock_and_wraps_midnight() -> None:
    late = group_events([ev(10)], video_duration_s=60, recording_start=datetime(2026, 1, 1, 23, 30))
    day = group_events([ev(10)], video_duration_s=60, recording_start=datetime(2026, 1, 1, 14, 0))
    assert "unusual_hour" in late[0].flags and late[0].wall_start == "2026-01-01T23:30:10"
    assert "unusual_hour" not in day[0].flags


def test_no_events_gives_no_candidates() -> None:
    assert group_events([], video_duration_s=60) == []


# --- severity rules and incident grouping ------------------------------------------------


def cand(label: str, start: float, end: float, flags: tuple[str, ...] = (), cid: str = "C1") -> Candidate:
    return Candidate(
        cid, label, start, end, keyframes=1, max_count=1, peak_confidence=0.9, frame_path="f.jpg", flags=list(flags)
    )


@pytest.mark.parametrize(
    ("label", "duration", "flags", "expected"),
    [
        ("car", 0, (), 1),  # passing vehicle
        ("person", 4, (), 2),  # passer-by
        ("person", 35, ("prolonged_presence",), 3),  # lingering 30 s+
        ("person", 130, ("prolonged_presence",), 4),  # lingering 120 s+
        ("person", 4, ("group",), 3),
        ("car", 0, ("unusual_hour",), 2),
        ("person", 4, ("unusual_hour", "present_at_end"), 4),
        ("car", 10, ("present_at_end",), 1),  # only people count for "still present"
        ("person", 200, ("group", "unusual_hour", "present_at_end"), 5),  # capped at 5
    ],
)
def test_severity_rules(label: str, duration: float, flags: tuple[str, ...], expected: int) -> None:
    assert candidate_severity(cand(label, 10, 10 + duration, flags)) == expected


def test_same_input_gives_same_severity_every_run() -> None:
    events = [ev(t) for t in range(10, 50, 2)] + [ev(12, "car"), ev(52, conf=0.7), ev(52), ev(52)]
    start = datetime(2026, 1, 1, 23, 50)
    runs = [[g.to_dict() for g in group_incidents(group_events(events, 60, recording_start=start))] for _ in range(5)]
    assert all(r == runs[0] for r in runs)
    assert [g["severity"] for g in runs[0]] == [5]  # long stay + group + after hours + still present, capped


def test_group_incidents_merges_overlapping_candidates() -> None:
    cands = [
        cand("person", 40, 48, ("unusual_hour",), "C1"),
        cand("bicycle", 46, 48, (), "C2"),  # overlaps C1
        cand("car", 60, 60, (), "C3"),  # separate
    ]
    for c in cands:
        c.severity = candidate_severity(c)
    groups = group_incidents(cands)
    assert [[c.id for c in g.candidates] for g in groups] == [["C1", "C2"], ["C3"]]
    first = groups[0].to_dict()
    assert (first["id"], first["start_s"], first["end_s"]) == ("I1", 40, 48)
    assert first["severity"] == 3 and first["after_hours"] is True  # highest candidate wins
    assert first["labels"] == ["bicycle", "person"]
    assert groups[1].to_dict()["after_hours"] is False
