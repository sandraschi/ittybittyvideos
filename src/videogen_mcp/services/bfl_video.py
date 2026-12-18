"""Black Forest Labs FLUX 3.1 Video - hosted reference-to-video with synchronized audio.

One endpoint, one job shape: POST {BFL_API_URL}/flux-3.1-video with the x-key header answers a
polling_url; poll until status is Ready; download result.sample (the signed URL expires after
1 hour). Clips are 5-20 s, MP4 24 fps, hd/fhd/qhd/uhd, quality|fast.

Docs checked 2026-12-12 and 2026-12-18: docs.bfl.ai/flux_3_1/flux31_video_overview, bfl.ai/pricing.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import httpx

from videogen_mcp.config import get_settings

DEFAULT_BFL_MODEL = "flux-3.1-video"
DEFAULT_BFL_API_URL = "https://api.bfl.ai/v1"
BFL_DURATION_RANGE = (5, 20)
BFL_ASPECTS = ("16:9", "9:16", "1:1", "21:9", "2:1", "4:3", "3:4", "9:21")
POLL_SECONDS = 2.0


def _aspect_to_ratio(aspect: str) -> str:
    return aspect if aspect in BFL_ASPECTS else "9:16"


def clip_duration(requested: float) -> int:
    lo, hi = BFL_DURATION_RANGE
    return max(lo, min(hi, int(round(requested or lo))))


def flux_clip_url(prompt: str, aspect: str) -> str:
    return f"flux://generate?prompt={quote(prompt, safe='')}&aspect={aspect}"


def prompt_from_flux_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme == "flux":
        qs = parse_qs(parsed.query)
        if qs.get("prompt"):
            return unquote(qs["prompt"][0])
    if "prompt=" in url:
        return unquote(url.split("prompt=", 1)[1].split("&", 1)[0])
    return "cinematic scene"


def aspect_from_flux_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme == "flux":
        qs = parse_qs(parsed.query)
        if qs.get("aspect"):
            return qs["aspect"][0]
    if "aspect=" in url:
        return url.split("aspect=", 1)[1].split("&", 1)[0]
    return "9:16"


def bfl_configured() -> bool:
    return bool(get_settings().bfl_api_key.strip())


async def bfl_backend_status() -> dict[str, Any]:
    settings = get_settings()
    ready = bfl_configured()
    if ready:
        hint = (
            f"FLUX 3.1 Video ({settings.bfl_video_model or DEFAULT_BFL_MODEL}) - "
            f"{clip_duration(settings.videogen_clip_duration)} s clips with audio, "
            f"{settings.bfl_resolution or 'hd'}/{settings.bfl_mode or 'quality'}. Billed per second."
        )
    else:
        hint = "Set BFL_API_KEY (https://dashboard.bfl.ai) to use FLUX 3.1 Video."
    return {
        "ready": ready,
        "hint": hint,
        "model": settings.bfl_video_model or DEFAULT_BFL_MODEL,
        "api_key_set": ready,
    }


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=600)


async def generate_bfl_clip(
    prompt: str,
    aspect: str,
    dest: Path,
    duration_seconds: float = 6.0,
) -> Path:
    settings = get_settings()
    key = settings.bfl_api_key.strip()
    if not key:
        raise RuntimeError("BFL_API_KEY required for FLUX 3.1 Video (get one at dashboard.bfl.ai).")

    dest.parent.mkdir(parents=True, exist_ok=True)
    duration = clip_duration(duration_seconds)
    aspect_ratio = _aspect_to_ratio(aspect)
    payload = {
        "prompt": prompt,
        "mode": settings.bfl_mode or "quality",
        "resolution": settings.bfl_resolution or "hd",
        "aspect_ratio": aspect_ratio,
        "duration": duration,
    }
    base = (settings.bfl_api_url or DEFAULT_BFL_API_URL).rstrip("/")
    model = settings.bfl_video_model or DEFAULT_BFL_MODEL
    headers = {"x-key": key}

    async with _client() as client:
        submit = await client.post(f"{base}/{model}", headers=headers, json=payload)
        if submit.status_code >= 400:
            raise RuntimeError(f"BFL refused the request (HTTP {submit.status_code}): {submit.text[:200]}")
        data = submit.json()
        polling_url = data.get("polling_url")
        if not polling_url:
            raise RuntimeError("BFL returned no polling_url")

        while True:
            await asyncio.sleep(POLL_SECONDS)
            poll = await client.get(polling_url, headers=headers)
            body: dict[str, Any] = {}
            if poll.content:
                try:
                    parsed = poll.json()
                    body = parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    body = {}
            status = body.get("status")
            if status in ("Pending", "Generating"):
                continue
            if status == "Ready":
                sample = (body.get("result") or {}).get("sample")
                if not sample:
                    raise RuntimeError("BFL reported Ready but returned no video address")
                break
            if not body and poll.status_code >= 500:
                continue  # a failed task can answer HTTP 503 without a body
            raise RuntimeError(f"BFL task ended as {status or f'HTTP {poll.status_code}'}")

        clip = await client.get(sample)
        clip.raise_for_status()
        dest.write_bytes(clip.content)

    if not dest.is_file() or dest.stat().st_size == 0:
        raise RuntimeError("FLUX returned an empty video")
    return dest
