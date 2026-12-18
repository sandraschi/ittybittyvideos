"""FLUX 3.1 Video (Black Forest Labs) - hosted reference-to-video with synchronized audio."""

from __future__ import annotations

from pathlib import Path

from loguru import logger

from videogen_mcp.config import get_settings
from videogen_mcp.providers import register_stock
from videogen_mcp.providers.base import StockClip, StockProvider
from videogen_mcp.services.bfl_video import (
    aspect_from_flux_url,
    bfl_backend_status,
    clip_duration,
    flux_clip_url,
    generate_bfl_clip,
    prompt_from_flux_url,
)


class _FluxVideoStockProvider(StockProvider):
    async def search(self, query: str, count: int = 1, aspect: str = "9:16") -> list[StockClip]:
        dims = {
            "9:16": (704, 1280),
            "16:9": (1280, 704),
            "1:1": (960, 960),
        }
        width, height = dims.get(aspect, (704, 1280))
        settings = get_settings()
        duration = float(clip_duration(settings.videogen_clip_duration))
        return [
            StockClip(
                url=flux_clip_url(query, aspect),
                duration=duration,
                width=width,
                height=height,
                source=f"flux:{query[:30]}",
            )
            for _ in range(min(count, 2))
        ]

    async def download(self, clip: StockClip, dest: Path) -> Path:
        prompt = prompt_from_flux_url(clip.url)
        aspect = aspect_from_flux_url(clip.url)
        out = await generate_bfl_clip(prompt, aspect, dest, float(clip.duration or 5))
        logger.debug(f"FLUX clip: {prompt[:50]} -> {out}")
        return out

    async def health_check(self) -> bool:
        status = await bfl_backend_status()
        return bool(status["ready"])


@register_stock("flux")
class FluxStockProvider(_FluxVideoStockProvider):
    pass
