from bench.metrics import build_tracks, iou, recall, recall_by_offset


def det(frame: int, x: int, label: str = "person") -> dict:
    return {"frame_index": frame, "label": label, "bbox": (x, 0, x + 10, 10)}


def test_iou() -> None:
    assert iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0
    assert iou((0, 0, 10, 10), (20, 0, 30, 10)) == 0.0
    assert iou((0, 0, 10, 10), (5, 0, 15, 10)) == 50 / 150


def test_moving_objects_stay_separate_tracks() -> None:
    events = [d for f in range(20) for d in (det(f, f), det(f, 100 + f), det(f, f, "car"))]
    tracks = build_tracks(events, fps=10)
    assert sorted((t.label, len(t.boxes)) for t in tracks) == [("car", 20), ("person", 20), ("person", 20)]


def test_short_gap_is_bridged_but_long_gap_is_a_new_object() -> None:
    assert len(build_tracks([det(0, 0), det(8, 0)], fps=10, max_gap_s=1.0)) == 1
    assert len(build_tracks([det(0, 0), det(30, 0)], fps=10, max_gap_s=1.0)) == 2


def test_recall_counts_objects_seen_in_sampled_frames() -> None:
    truth = [det(f, 0) for f in range(30)] + [det(f, 200) for f in range(10, 16)]  # 3 s and 0.6 s objects
    tracks = build_tracks(truth, fps=10)
    sampled = [e for e in truth if e["frame_index"] in (0, 20)]
    assert recall(tracks, sampled, fps=10, min_visible_s=0.5) == (1, 2)  # the short one fell between samples
    assert recall(tracks, sampled, fps=10, min_visible_s=2.0) == (1, 1)
    assert recall(tracks, truth, fps=10, min_visible_s=0.5) == (2, 2)
    assert recall(tracks, [det(0, 0, "car")], fps=10, min_visible_s=0.5) == (0, 2)  # wrong class doesn't count


def test_recall_by_offset_shows_sampling_luck() -> None:
    truth = [det(f, 0) for f in range(30)] + [det(f, 200) for f in range(10, 15)]  # second object: frames 10-14
    by_offset = recall_by_offset(build_tracks(truth, fps=10), truth, fps=10, step=10, min_visible_s=0.5)
    assert by_offset == [1.0] * 5 + [0.5] * 5  # caught only when a sample lands in frames 10-14
