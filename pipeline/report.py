"""Stage 4: turn candidate incidents into a validated, timestamped report with Claude."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime
from typing import Any

import anthropic
from pydantic import BaseModel, Field, ValidationError, model_validator

from pipeline.incidents import IncidentGroup

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
INTERNAL_ID = re.compile(r"\b[CI]\d+\b")  # candidate (C1) and incident (I4) IDs

SYSTEM_PROMPT = """You are a security analyst reviewing automated CCTV analytics.
You receive incidents that rules have already grouped, timed and scored for severity, each
listing the objects a detector (people and vehicles) saw on sampled frames. For every incident,
write a title, a description and a recommended action for a security guard, plus a short summary.

Rules:
- Return exactly one entry per incident ID you are given: no more, no fewer.
- IDs like "I2" are internal and the reader never sees them. Use them only in the incident_id
  field, never in the summary, titles, descriptions or actions. Refer to an incident by its time
  and what was seen, e.g. "the car at 23:58:58".
- Only describe what the evidence supports. Never invent identities, intent, or objects not listed.
- Severity is already decided by rules and shown for context. Write in a tone that fits it,
  but never state or suggest a different severity.
- Times: when an incident has clock times, refer to times as clock times (HH:MM:SS), including in
  the recommended action, e.g. "Review footage 23:59:20-23:59:29". Otherwise use video time (mm:ss).
- After hours: if any incident is after hours, say so once in the summary. Do not mention the time
  of day, "late at night" or "after hours" in incident titles or descriptions; the interface
  already tags those incidents.
- Recommended action must be concrete (e.g. "Review footage 23:59:20-23:59:29", "No action needed").
- Detections come from sampled frames, so short events between samples may be missed; say so
  in the summary if coverage is a limitation."""


class IncidentText(BaseModel):
    """What the LLM writes for one incident. Times, severity and grouping are not its to change."""

    incident_id: str = Field(description="The incident ID exactly as given, e.g. 'I2'")
    title: str = Field(description="Short headline, e.g. 'Person lingering near entrance'")
    description: str
    recommended_action: str


class LLMReport(BaseModel):
    """The LLM's full response (the structured-output schema)."""

    summary: str = Field(description="2-4 sentence plain-English overview of the footage")
    incidents: list[IncidentText]


class Incident(BaseModel):
    """One incident in the final report: rule-computed facts plus LLM-written text.

    Fields added after Phase 2 have defaults so older stored reports still validate.
    """

    incident_id: str = ""
    start_s: float = Field(ge=0, description="Start time in seconds from the start of the video")
    end_s: float = Field(ge=0, description="End time in seconds from the start of the video")
    wall_start: str | None = None  # ISO local clock time, when the recording start is known
    wall_end: str | None = None
    severity: int = Field(ge=1, le=5)
    after_hours: bool = False
    labels: list[str] = Field(default_factory=list)
    candidate_ids: list[str]
    title: str
    description: str
    recommended_action: str

    @model_validator(mode="after")
    def _times_ordered(self) -> Incident:
        if self.end_s < self.start_s:
            raise ValueError("end_s must be >= start_s")
        return self


class IncidentReport(BaseModel):
    """The final report stored and served by the API."""

    summary: str
    incidents: list[Incident]


class ReportError(RuntimeError):
    """Raised when a valid report could not be produced."""


def check_credentials() -> None:
    """Fail fast, before any video work, if no Anthropic credentials are configured."""
    if not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
        raise ReportError("ANTHROPIC_API_KEY is not set (copy .env.example to .env), or use --no-report")


def _mmss(seconds: float) -> str:
    return f"{int(seconds) // 60:02d}:{int(seconds) % 60:02d}"


def _clock(iso: str) -> str:
    return iso[11:19]  # "2026-11-16T23:59:20" -> "23:59:20"


def build_payload(groups: list[IncidentGroup], meta: dict, sampling: dict, recording_start: datetime | None) -> dict:
    """Compact, structured summary sent to the LLM (no images, no raw detections)."""
    incidents = []
    for g in groups:
        incidents.append(
            {
                "id": g.id,
                "video_time": f"{_mmss(g.start_s)}-{_mmss(g.end_s)}",
                "clock_time": f"{_clock(g.wall_start)}-{_clock(g.wall_end)}" if g.wall_start and g.wall_end else None,
                "severity": g.severity,
                "after_hours": g.after_hours,
                "objects": [
                    {k: c.to_dict()[k] for k in ("label", "duration_s", "keyframes", "max_count", "peak_confidence")}
                    | {"flags": [f for f in c.flags if f != "unusual_hour"]}
                    for c in g.candidates
                ],
            }
        )
    return {
        "video": {"duration_s": round(meta["duration_s"], 1), "sampling": sampling},
        "recording_start": recording_start.isoformat(timespec="seconds") if recording_start else None,
        "incidents": incidents,
    }


def check_complete(llm: LLMReport, groups: list[IncidentGroup]) -> None:
    """Reject replies that skip, invent or duplicate incident IDs."""
    expected = [g.id for g in groups]
    got = [i.incident_id for i in llm.incidents]
    if sorted(got) != sorted(expected):
        missing, extra = sorted(set(expected) - set(got)), sorted(set(got) - set(expected))
        dupes = sorted({i for i in got if got.count(i) > 1})
        raise ValueError(
            f"Expected one entry per incident {expected}; missing {missing}, unknown {extra}, duplicated {dupes}"
        )


def check_no_internal_ids(llm: LLMReport) -> None:
    """Reject replies whose reader-facing text mentions an internal ID such as I4 or C1."""
    texts = {"summary": llm.summary}
    for i in llm.incidents:
        for name in ("title", "description", "recommended_action"):
            texts[f"{name} of {i.incident_id}"] = getattr(i, name)
    leaks = [f"{INTERNAL_ID.findall(text)} in {where}" for where, text in texts.items() if INTERNAL_ID.search(text)]
    if leaks:
        raise ValueError(f"Internal IDs must not appear in text: {'; '.join(leaks)}")


def merge(groups: list[IncidentGroup], llm: LLMReport) -> IncidentReport:
    """Combine rule-computed incident facts with the LLM's text, in start-time order."""
    text = {i.incident_id: i for i in llm.incidents}
    incidents = []
    for g in groups:
        facts = g.to_dict()
        t = text[g.id]
        incidents.append(
            Incident(
                incident_id=g.id,
                **{
                    k: facts[k]
                    for k in (
                        "start_s",
                        "end_s",
                        "wall_start",
                        "wall_end",
                        "severity",
                        "after_hours",
                        "labels",
                        "candidate_ids",
                    )
                },
                title=t.title,
                description=t.description,
                recommended_action=t.recommended_action,
            )
        )
    return IncidentReport(summary=llm.summary, incidents=incidents)


def _call_llm(client: anthropic.Anthropic, model: str, prompt: str) -> LLMReport:
    """One LLM call. Raises ReportError on a refusal, ValueError on output worth retrying.

    Uses ``create`` rather than ``parse`` because ``parse`` validates the JSON before the stop
    reason can be checked, so a refusal partway through would look like invalid JSON.
    """
    kwargs: dict[str, Any] = {}
    if fallbacks := os.getenv("ANTHROPIC_FALLBACKS", "default"):
        kwargs = {"betas": [FALLBACK_BETA], "fallbacks": fallbacks}
    response = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": prompt}],
        output_config={"format": {"type": "json_schema", "schema": anthropic.transform_schema(LLMReport)}},
        **kwargs,
    )
    if response.stop_reason == "refusal":
        raise ReportError("Model declined to produce a report")
    texts = [block.text for block in response.content if block.type == "text"]
    if response.stop_reason != "end_turn" or not texts:  # e.g. max_tokens, schema_enforcement_failed
        raise ValueError(f"Incomplete response (stop_reason={response.stop_reason})")
    return LLMReport.model_validate_json(texts[-1])


def generate_report(
    groups: list[IncidentGroup],
    meta: dict,
    sampling: dict,
    recording_start: datetime | None = None,
    client: anthropic.Anthropic | None = None,
    model: str | None = None,
) -> tuple[IncidentReport, str]:
    """Ask the LLM to write up each incident; retry once on invalid output, then raise ReportError.

    Returns the final report (rule-computed facts + LLM text) and the model name used.
    """
    model = model or os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-6")
    if not groups:  # nothing to analyse: skip the API call entirely
        return IncidentReport(summary="No people or vehicles were detected in the footage.", incidents=[]), model

    if client is None:
        check_credentials()
        client = anthropic.Anthropic()
    payload = build_payload(groups, meta, sampling, recording_start)
    prompt = "Incidents (JSON):\n" + json.dumps(payload, indent=1)
    error: Exception | None = None
    for attempt in (1, 2):
        attempt_prompt = (
            prompt
            if error is None
            else f"{prompt}\n\nA previous attempt was rejected: {error}\nFix this in your answer."
        )
        try:
            llm = _call_llm(client, model, attempt_prompt)
            check_complete(llm, groups)
            check_no_internal_ids(llm)
            log.info("Report generated on attempt %d with %d incidents", attempt, len(llm.incidents))
            return merge(groups, llm), model
        except (ValidationError, ValueError) as exc:
            log.warning("Invalid report on attempt %d: %s", attempt, exc)
            error = exc
        except anthropic.APIError as exc:  # SDK already retried transient errors
            raise ReportError(f"Anthropic API error: {exc}") from exc
    raise ReportError(f"LLM returned an invalid report twice; last error: {error}")
