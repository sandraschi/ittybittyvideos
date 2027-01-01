"""Meta Muse Video 2 - hosted clips with synchronized audio, 4-30 s, extendable.

POST {MUSE_API_URL}/videos with Bearer MODEL_API_KEY returns a job id; poll GET /videos/{id}
until completed; download GET /videos/{id}/content with the same key. previous_video continues
a finished Muse clip. Meta keeps the file 30 days.

Docs checked 2026-12-19: https://dev.meta.ai/docs/muse-video, pricing $0.08/s output and
$0.08/s input video.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import httpx

from videogen_mcp.config import get_settings

DEFAULT_MUSE_MODEL = "muse-video-2.0"
DEFAULT_MUSE_API_URL = "https://api.meta.ai/v1"
MUSE_DURATION_RANGE = (4, 30)
MUSE_ASPECTS = ("16:9", "9:16", "4:3", "3:4", "1:1", "21:9")
POLL_SECONDS = 15.0
USD_PER_SECOND = 0.08


def _aspect_to_ratio(aspect: str) -> str:
    return aspect if aspect in MUSE_ASPECTS else "9:16"


def clip_duration(requested: float) -> int:
    lo, hi = MUSE_DURATION_RANGE
    return max(lo, min(hi, int(round(requested or lo))))


def muse_clip_url(prompt: str, aspect: str) -> str:
    return f"muse://generate?prompt={quote(prompt, safe='')}&aspect={aspect}"


def prompt_from_muse_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme == "muse":
        qs = parse_qs(parsed.query)
        if qs.get("prompt"):
            return unquote(qs["prompt"][0])
    if "prompt=" in url:
        return unquote(url.split("prompt=", 1)[1].split("&", 1)[0])
    return "cinematic scene"


def aspect_from_muse_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme == "muse":
        qs = parse_qs(parsed.query)
        if qs.get("aspect"):
            return qs["aspect"][0]
    if "aspect=" in url:
        return url.split("aspect=", 1)[1].split("&", 1)[0]
    return "9:16"


def muse_configured() -> bool:
    return bool(get_settings().model_api_key.strip())


async def muse_backend_status() -> dict[str, Any]:
    settings = get_settings()
    ready = muse_configured()
    seconds = clip_duration(settings.videogen_clip_duration)
    if ready:
        hint = (
            f"Muse Video 2 ({settings.muse_video_model or DEFAULT_MUSE_MODEL}) - "
            f"{seconds} s clips with audio at 720p. "
            f"${USD_PER_SECOND:.2f}/s output; extend a clip at the same rate plus "
            f"${USD_PER_SECOND:.2f}/s of the previous clip."
        )
    else:
        hint = "Set MODEL_API_KEY (https://dev.meta.ai) to use Muse Video 2."
    return {
        "ready": ready,
        "hint": hint,
        "model": settings.muse_video_model or DEFAULT_MUSE_MODEL,
        "api_key_set": ready,
    }


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=600)


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def _error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200]
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or body)[:200]
        if err:
            return str(err)[:200]
        if body.get("detail"):
            return str(body["detail"])[:200]
    return resp.text[:200]


async def generate_muse_clip(
    prompt: str,
    aspect: str,
    dest: Path,
    duration_seconds: float = 10.0,
    previous_video: str | None = None,
) -> Path:
    settings = get_settings()
    key = settings.model_api_key.strip()
    if not key:
        raise RuntimeError("MODEL_API_KEY required for Muse Video 2 (get one at https://dev.meta.ai).")

    dest.parent.mkdir(parents=True, exist_ok=True)
    duration = clip_duration(duration_seconds)
    ratio = _aspect_to_ratio(aspect)
    payload: dict[str, Any] = {
        "model": settings.muse_video_model or DEFAULT_MUSE_MODEL,
        "prompt": prompt,
        "duration": duration,
        "ratio": ratio,
        "resolution": "720p",
    }
    if previous_video and previous_video.strip():
        prev = previous_video.strip()
        if prev.startswith("video_"):
            payload["previous_video"] = {"video_id": prev}
        else:
            payload["previous_video"] = {"video_url": prev}
        if "previous video" not in prompt.lower():
            payload["prompt"] = f"Continue the previous video. {prompt}"

    base = (settings.muse_api_url or DEFAULT_MUSE_API_URL).rstrip("/")
    headers = _headers(key)

    async with _client() as client:
        submit = await client.post(f"{base}/videos", headers=headers, json=payload)
        if submit.status_code >= 400:
            raise RuntimeError(f"Meta refused the request (HTTP {submit.status_code}): {_error_detail(submit)}")
        data = submit.json()
        video_id = data.get("id")
        if not video_id:
            raise RuntimeError("Meta returned no video id")

        while True:
            await asyncio.sleep(POLL_SECONDS)
            poll = await client.get(f"{base}/videos/{video_id}", headers=headers)
            body: dict[str, Any] = {}
            if poll.content:
                try:
                    parsed = poll.json()
                    body = parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    body = {}
            status = body.get("status")
            if status in ("queued", "in_progress"):
                continue
            if status == "completed":
                break
            if not body and poll.status_code >= 500:
                continue
            detail = ""
            err = body.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or "")
            raise RuntimeError(
                f"Muse task ended as {status or f'HTTP {poll.status_code}'}" + (f": {detail}" if detail else "")
            )

        clip = await client.get(
            f"{base}/videos/{video_id}/content",
            headers={"Authorization": f"Bearer {key}"},
        )
        clip.raise_for_status()
        dest.write_bytes(clip.content)

    if not dest.is_file() or dest.stat().st_size == 0:
        raise RuntimeError("Muse returned an empty video")
    dest.with_suffix(".muse_id").write_text(str(video_id), encoding="utf-8")
    return dest
