"""Muse Video 2 (Meta) - hosted clips with synchronized audio, 4-30 s."""

from __future__ import annotations

from pathlib import Path

from loguru import logger

from videogen_mcp.config import get_settings
from videogen_mcp.providers import register_stock
from videogen_mcp.providers.base import StockClip, StockProvider
from videogen_mcp.services.muse_video import (
    aspect_from_muse_url,
    clip_duration,
    generate_muse_clip,
    muse_backend_status,
    muse_clip_url,
    prompt_from_muse_url,
)


class _MuseVideoStockProvider(StockProvider):
    async def search(self, query: str, count: int = 1, aspect: str = "9:16") -> list[StockClip]:
        dims = {
            "9:16": (720, 1280),
            "16:9": (1280, 720),
            "1:1": (720, 720),
            "4:3": (960, 720),
            "3:4": (720, 960),
            "21:9": (1680, 720),
        }
        width, height = dims.get(aspect, (720, 1280))
        settings = get_settings()
        duration = float(clip_duration(settings.videogen_clip_duration))
        return [
            StockClip(
                url=muse_clip_url(query, aspect),
                duration=duration,
                width=width,
                height=height,
                source=f"muse:{query[:30]}",
            )
            for _ in range(min(count, 2))
        ]

    async def download(self, clip: StockClip, dest: Path) -> Path:
        prompt = prompt_from_muse_url(clip.url)
        aspect = aspect_from_muse_url(clip.url)
        previous = None
        sidecar = dest.with_suffix(".prev_muse_id")
        if sidecar.is_file():
            previous = sidecar.read_text(encoding="utf-8").strip() or None
        out = await generate_muse_clip(prompt, aspect, dest, float(clip.duration or 10), previous_video=previous)
        logger.debug(f"Muse clip: {prompt[:50]} -> {out}")
        return out

    async def health_check(self) -> bool:
        status = await muse_backend_status()
        return bool(status["ready"])


@register_stock("muse")
class MuseStockProvider(_MuseVideoStockProvider):
    pass
