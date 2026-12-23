"""Report generation tests with a fake Anthropic client (no network, no cost)."""

import json
import re
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from pipeline.incidents import group_events, group_incidents
from pipeline.report import ReportError, build_payload, generate_report

META = {"duration_s": 60.0}
SAMPLING = {"mode": "hybrid", "max_gap_s": 2.0}
START = datetime(2026, 11, 16, 23, 58, 40)


def ev(t: float, label: str = "person") -> dict:
    return {
        "timestamp_s": t,
        "frame_index": int(t * 10),
        "label": label,
        "confidence": 0.9,
        "bbox": (0, 0, 10, 10),
        "frame_path": f"f{t}.jpg",
    }


def make_groups(recording_start: datetime | None = START):
    # I1: a person 10-44 s (lingering); I2: a car at 58 s, still in view at the end
    events = [ev(t) for t in range(10, 46, 2)] + [ev(58, "car")]
    return group_incidents(group_events(events, META["duration_s"], recording_start=recording_start))


GROUPS = make_groups()
TEXT = {
    "summary": "One person lingered and a car arrived, after hours.",
    "incidents": [
        {
            "incident_id": "I1",
            "title": "Person lingering",
            "description": "A person stayed in view.",
            "recommended_action": "Review footage 23:58:50-23:59:24",
        },
        {
            "incident_id": "I2",
            "title": "Car arrives",
            "description": "A car entered the scene.",
            "recommended_action": "No action needed",
        },
    ],
}


def reply(text: str, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)])


class FakeClient:
    """Mimics ``client.beta.messages.create``; each call returns the next scripted reply."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        r = self.replies.pop(0)
        if isinstance(r, SimpleNamespace):  # full response, e.g. a non-end_turn stop reason
            return r
        return reply(r if isinstance(r, str) else json.dumps(r))


def generate(client: FakeClient, groups=GROUPS):
    return generate_report(groups, META, SAMPLING, START, client=client, model="m")


def test_report_combines_rule_facts_with_llm_text() -> None:
    client = FakeClient(TEXT)
    report, model = generate(client)
    first, second = report.incidents
    assert model == "m" and len(client.calls) == 1
    schema = client.calls[0]["output_config"]["format"]["schema"]
    assert set(schema["$defs"]["IncidentText"]["properties"]) == {
        "incident_id",
        "title",
        "description",
        "recommended_action",
    }  # no severity, time or grouping fields for the LLM to fill
    assert (first.incident_id, first.title, first.severity) == ("I1", "Person lingering", 4)
    assert (first.wall_start, first.wall_end) == ("2026-11-16T23:58:50", "2026-11-16T23:59:24")
    assert first.after_hours and first.labels == ["person"] and first.candidate_ids == ["C1"]
    assert (second.start_s, second.severity) == (58, 2)


def test_llm_cannot_change_severity_or_times() -> None:
    # Extra fields an LLM might try to send are not part of its schema and are ignored.
    tampered = {**TEXT, "incidents": [{**i, "severity": 1, "start_s": 0} for i in TEXT["incidents"]]}
    report, _ = generate(FakeClient(tampered))
    assert [(i.severity, i.start_s) for i in report.incidents] == [(4, 10), (2, 58)]


def test_same_input_same_report_facts_every_run() -> None:
    runs = [generate(FakeClient(TEXT))[0].model_dump() for _ in range(3)]
    assert runs[0] == runs[1] == runs[2]


def test_payload_has_clock_times_and_after_hours_once_per_incident() -> None:
    payload = build_payload(GROUPS, META, SAMPLING, START)
    first = payload["incidents"][0]
    assert payload["recording_start"] == "2026-11-16T23:58:40"
    assert (first["video_time"], first["clock_time"]) == ("00:10-00:44", "23:58:50-23:59:24")
    assert first["after_hours"] is True and first["severity"] == 4
    assert "unusual_hour" not in first["objects"][0]["flags"]  # carried by after_hours instead
    assert "frame_path" not in first["objects"][0]


def test_payload_without_recording_start_has_no_clock_times() -> None:
    payload = build_payload(make_groups(None), META, SAMPLING, None)
    assert payload["recording_start"] is None
    assert payload["incidents"][0]["clock_time"] is None and payload["incidents"][0]["after_hours"] is False


def test_retries_once_on_invalid_json_then_succeeds() -> None:
    client = FakeClient('{"summary": "trunc', TEXT)
    report, _ = generate(client)
    assert len(client.calls) == 2
    assert "previous attempt was rejected" in client.calls[1]["messages"][0]["content"]
    assert len(report.incidents) == 2


@pytest.mark.parametrize(
    "incidents",
    [
        [TEXT["incidents"][0]],  # missing I2
        [*TEXT["incidents"], {**TEXT["incidents"][0], "incident_id": "I9"}],  # invented ID
        [TEXT["incidents"][0], TEXT["incidents"][0]],  # duplicate I1, no I2
    ],
)
def test_rejects_incomplete_or_invented_incidents(incidents: list[dict]) -> None:
    bad = {**TEXT, "incidents": incidents}
    client = FakeClient(bad, bad)
    with pytest.raises(ReportError, match="invalid report twice"):
        generate(client)
    assert len(client.calls) == 2


@pytest.mark.parametrize("stop_reason", ["max_tokens", "schema_enforcement_failed"])
def test_early_stop_is_retried_once(stop_reason: str) -> None:
    client = FakeClient(reply('{"summary": "cut', stop_reason), TEXT)
    report, _ = generate(client)
    assert len(client.calls) == 2 and len(report.incidents) == 2
    assert stop_reason in client.calls[1]["messages"][0]["content"]


def test_schema_enforcement_failure_twice_fails_cleanly() -> None:
    failed = SimpleNamespace(stop_reason="schema_enforcement_failed", content=[])
    client = FakeClient(failed, failed)
    with pytest.raises(ReportError, match="schema_enforcement_failed"):
        generate(client)
    assert len(client.calls) == 2


@pytest.mark.parametrize("text", ["", '{"summary": "cut off mid-JSON'])
def test_refusal_is_not_retried(text: str) -> None:
    client = FakeClient(reply(text, "refusal"))
    with pytest.raises(ReportError, match="declined"):
        generate(client)
    assert len(client.calls) == 1


def with_leak(field: str, leak: str) -> dict:
    """TEXT with an internal ID added to one reader-facing field."""
    if field == "summary":
        return {**TEXT, "summary": f"{TEXT['summary']} The most significant is {leak}."}
    first, *rest = TEXT["incidents"]
    return {**TEXT, "incidents": [{**first, field: f"{first[field]} (see {leak})"}, *rest]}


@pytest.mark.parametrize("field", ["summary", "title", "description", "recommended_action"])
@pytest.mark.parametrize("leak", ["C1", "I4", "I12"])
def test_internal_ids_never_reach_the_reader(field: str, leak: str) -> None:
    client = FakeClient(with_leak(field, leak), TEXT)  # leaks once, then clean
    report, _ = generate(client)
    text = [report.summary] + [t for i in report.incidents for t in (i.title, i.description, i.recommended_action)]
    assert not any(re.search(r"\b[CI]\d+\b", t) for t in text)
    assert leak in client.calls[1]["messages"][0]["content"]  # the retry says what to fix

    with pytest.raises(ReportError, match="Internal IDs"):  # leaks twice: fail rather than show it
        generate(FakeClient(with_leak(field, leak), with_leak(field, leak)))


def test_no_incidents_skips_llm() -> None:
    client = FakeClient()
    report, _ = generate(client, groups=[])
    assert report.incidents == [] and client.calls == []


def test_fallbacks_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient(TEXT, TEXT)
    monkeypatch.setenv("ANTHROPIC_FALLBACKS", "default")
    generate(client)
    monkeypatch.setenv("ANTHROPIC_FALLBACKS", "")
    generate(client)
    assert client.calls[0]["fallbacks"] == "default"
    assert "fallbacks" not in client.calls[1] and "betas" not in client.calls[1]
