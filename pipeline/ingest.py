"""Stage 1: probe video metadata with ffprobe and normalise to 720p H.264 with ffmpeg."""

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path

log = logging.getLogger(__name__)


class IngestError(RuntimeError):
    """Raised when ffmpeg/ffprobe fails or the input has no video stream."""


@dataclass(frozen=True)
class VideoMeta:
    """Basic properties of a video file's first video stream."""

    duration_s: float
    fps: float
    width: int
    height: int
    codec: str

    def to_dict(self) -> dict:
        return asdict(self)


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a command, raising IngestError with the tail of stderr on failure."""
    log.debug("Running: %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-5:])
        raise IngestError(f"{cmd[0]} failed (exit {proc.returncode}): {tail}")
    return proc


def _rate(value: str) -> Fraction:
    """Parse an ffprobe rate such as ``30000/1001``; 0 when it is missing or ``0/0``."""
    numerator, _, denominator = value.partition("/")
    return Fraction(int(numerator), int(denominator or 1)) if numerator and denominator != "0" else Fraction(0)


def probe(path: Path) -> VideoMeta:
    """Return metadata for the first video stream in ``path`` using ffprobe."""
    if not path.exists():
        raise IngestError(f"File not found: {path}")
    proc = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_streams",
            "-show_format",
            str(path),
        ]
    )
    info = json.loads(proc.stdout)
    video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if video is None:
        raise IngestError(f"No video stream in {path}")

    # avg_frame_rate is the real average, but some WebM files report nonsense such as 1000/1.
    # An average can't exceed r_frame_rate, the lowest rate that fits every timestamp.
    average, base = (_rate(video.get(key, "")) for key in ("avg_frame_rate", "r_frame_rate"))
    fps = average if 0 < average <= base else base
    return VideoMeta(
        duration_s=float(info["format"].get("duration", video.get("duration", 0.0))),
        fps=round(float(fps), 3),
        width=int(video["width"]),
        height=int(video["height"]),
        codec=video["codec_name"],
    )


def transcode(src: Path, dst: Path, height: int = 720) -> Path:
    """Normalise ``src`` to H.264 at most ``height`` px tall, without audio.

    Never upscales; width is computed to keep aspect ratio (rounded to even, as
    H.264 with yuv420p requires). ``+faststart`` moves the index to the front so
    browsers can start playback before the whole file downloads.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-vf",
            f"scale=-2:'min({height},ih)'",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-an",
            str(dst),
        ]
    )
    log.info("Transcoded %s -> %s", src, dst)
    return dst
