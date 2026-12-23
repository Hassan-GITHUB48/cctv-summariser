"""The public benchmark clips: where they come from, their licences, and a checked download."""

from __future__ import annotations

import hashlib
import shutil
import urllib.request
from dataclasses import dataclass
from pathlib import Path

INTEL = "https://github.com/intel-iot-devkit/sample-videos/raw/master"


@dataclass(frozen=True)
class Clip:
    """A benchmark clip. ``sha256`` pins the exact file, so results stay comparable."""

    name: str
    filename: str
    scene: str
    url: str
    credit: str
    sha256: str


CLIPS = [
    Clip(
        "parking lot",
        "person-bicycle-car.mp4",
        "occasional people, a bicycle and cars",
        f"{INTEL}/person-bicycle-car-detection.mp4",
        "Intel IoT DevKit, CC BY 4.0",
        "452b11b7e0efbd019f1d9570d0c790e90416ad4ad29eec6003872d08443140ef",
    ),
    Clip(
        "busy street",
        "street-traffic.webm",
        "dense traffic and pedestrians (Market Street, San Francisco)",
        "https://upload.wikimedia.org/wikipedia/commons/7/70/Street_traffic.webm",
        'YouTube user "Editor" via Wikimedia Commons, CC BY 3.0',
        "e5facb24baf755f0c1193999d823e99f6032661ad2bdef5cc28cc1cbbfde03e2",
    ),
    Clip(
        "mostly empty room",
        "people-detection.mp4",
        "a ceiling camera; people cross now and then",
        f"{INTEL}/people-detection.mp4",
        "Intel IoT DevKit, CC BY 4.0",
        "18ffe8672d741e3e29c9d891d22c59d453720b086c25b35c88b393d55f92f693",
    ),
]


def fetch(clip: Clip, folder: Path) -> Path:
    """Return the local path of ``clip``, downloading it if needed and checking its hash."""
    path = folder / clip.filename
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(clip.url, headers={"User-Agent": "cctv-summariser-bench/1.0"})
        with urllib.request.urlopen(request, timeout=120) as response, path.open("wb") as out:
            shutil.copyfileobj(response, out)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != clip.sha256:
        raise RuntimeError(f"{path} does not match the expected file (sha256 {digest})")
    return path
