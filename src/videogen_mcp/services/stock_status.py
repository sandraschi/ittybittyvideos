"""Stock footage provider readiness (free APIs, LocalGen, Google, Jellyfin, Plex)."""

from __future__ import annotations

from videogen_mcp.config import get_settings
from videogen_mcp.services.bfl_video import bfl_backend_status, bfl_configured
from videogen_mcp.services.google_video import google_backend_status
from videogen_mcp.services.jellyfin_library import jellyfin_configured, probe_jellyfin
from videogen_mcp.services.muse_video import muse_backend_status, muse_configured
from videogen_mcp.services.plex_library import plex_configured, probe_plex

_FREE_STOCK = frozenset({"pexels", "pixabay", "coverr", "mixkit", "nasa"})
_NO_KEY_STOCK = frozenset({"mixkit", "nasa"})


async def stock_footage_status() -> dict:
    settings = get_settings()
    pexels_ready = bool(settings.pexels_api_key.strip())
    pixabay_ready = bool(settings.pixabay_api_key.strip())
    coverr_ready = bool(settings.coverr_api_key.strip())
    cogvideo_ready = False
    cogvideo_error = ""
    cogvideo_model = ""
    cogvideo_hint = ""

    localgen_base = (settings.localgen_url or settings.cogvideo_url).strip()
    if localgen_base:
        try:
            import httpx

            base = localgen_base.rstrip("/")
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{base}/api/health")
                if resp.status_code == 200:
                    cogvideo_ready = True
                    body = resp.json()
                    cogvideo_model = str(body.get("model_id", ""))
                    cogvideo_hint = str(body.get("hint", ""))
                    if not body.get("deps_installed", True):
                        cogvideo_ready = False
                        cogvideo_error = body.get("hint") or "LocalGen dependencies not installed on server"
                else:
                    cogvideo_error = f"HTTP {resp.status_code} from {base}/api/health"
        except Exception as e:
            cogvideo_error = str(e)

    veo_status = await google_backend_status("veo")
    omni_status = await google_backend_status("omni")
    flux_status = await bfl_backend_status()
    muse_status = await muse_backend_status()
    jellyfin_ok, jellyfin_msg = await probe_jellyfin()
    plex_ok, plex_msg = await probe_plex()

    active = settings.videogen_stock_provider
    ready_for_renders = (
        (active == "pexels" and pexels_ready)
        or (active == "pixabay" and pixabay_ready)
        or (active == "coverr" and coverr_ready)
        or active in _NO_KEY_STOCK
        or (active in ("localgen", "cogvideo") and cogvideo_ready)
        or (active == "veo" and veo_status["ready"])
        or (active == "omni" and omni_status["ready"])
        or (active == "flux" and flux_status["ready"])
        or (active == "muse" and muse_status["ready"])
        or (active == "jellyfin" and jellyfin_ok)
        or (active == "plex" and plex_ok)
    )

    hint = "Free stock: Pexels/Pixabay/Coverr (API key) or Mixkit/NASA (no key)."
    if active == "mixkit":
        hint = "Mixkit - no API key; free 1080p clips (category search by keyword)."
    elif active == "nasa":
        hint = "NASA Images API - no key required; public-domain space/science footage."
    elif active == "pexels":
        hint = "Pexels API key required - free at pexels.com/api."
    elif active == "pixabay":
        hint = "Pixabay API key required - free at pixabay.com/api/docs."
    elif active == "coverr":
        hint = "Coverr API key required - request at coverr.co/developers."
    elif active in ("localgen", "cogvideo"):
        hint = (
            "LocalGen sidecar required (Wan 2.2 default). Start start-localgen.bat on RTX 4090. "
            "Hybrid multi-provider fallback ships later."
        )
        if cogvideo_ready:
            tier = cogvideo_hint or cogvideo_model or "Wan 2.2"
            hint = f"LocalGen ready ({tier}); ~5s clips at 720p/24fps."
        elif not localgen_base:
            hint = "Set COGVIDEO_URL or LOCALGEN_URL (default http://localhost:8188)."
    elif active == "veo":
        hint = str(veo_status["hint"])
    elif active == "omni":
        hint = str(omni_status["hint"])
    elif active == "flux":
        hint = str(flux_status["hint"])
    elif active == "muse":
        hint = str(muse_status["hint"])
    elif active == "jellyfin":
        hint = jellyfin_msg if jellyfin_configured() else "Set JELLYFIN_SERVER_URL + JELLYFIN_API_KEY."
        if jellyfin_ok:
            dur = settings.videogen_clip_duration
            hint = f"{jellyfin_msg} - searches libraries and ffmpeg-cuts ~{dur}s clips."
    elif active == "plex":
        hint = plex_msg if plex_configured() else "Set PLEX_URL + PLEX_TOKEN."
        if plex_ok:
            hint = f"{plex_msg} - vacation/dog/home videos from your Plex libraries."

    return {
        "active_provider": active,
        "ready_for_renders": ready_for_renders,
        "pexels_ready": pexels_ready,
        "pixabay_ready": pixabay_ready,
        "coverr_ready": coverr_ready,
        "mixkit_ready": True,
        "nasa_ready": True,
        "free_stock_providers": sorted(_FREE_STOCK),
        "cogvideo_url": settings.cogvideo_url,
        "localgen_url": localgen_base,
        "cogvideo_ready": cogvideo_ready,
        "cogvideo_error": cogvideo_error,
        "cogvideo_model": cogvideo_model,
        "cogvideo_server_hint": cogvideo_hint,
        "veo_ready": veo_status["ready"],
        "veo_hint": veo_status["hint"],
        "veo_bridge_ok": veo_status["bridge_ok"],
        "omni_ready": omni_status["ready"],
        "omni_hint": omni_status["hint"],
        "omni_bridge_ok": omni_status["bridge_ok"],
        "google_ai_mcp_url": settings.google_ai_mcp_url,
        "google_configured": veo_status["credentials_configured"],
        "flux_ready": flux_status["ready"],
        "flux_hint": flux_status["hint"],
        "bfl_configured": bfl_configured(),
        "muse_ready": muse_status["ready"],
        "muse_hint": muse_status["hint"],
        "muse_configured": muse_configured(),
        "jellyfin_ready": jellyfin_ok,
        "jellyfin_hint": jellyfin_msg,
        "jellyfin_configured": jellyfin_configured(),
        "plex_ready": plex_ok,
        "plex_hint": plex_msg,
        "plex_configured": plex_configured(),
        "hint": hint,
    }
