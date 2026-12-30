from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from loguru import logger
from pydantic import Field

from videogen_mcp import __version__
from videogen_mcp.config import get_settings
from videogen_mcp.models.schema import GenerateRequest, JobStatus
from videogen_mcp.models.storyboard import PlanRequest
from videogen_mcp.services.config_store import SettingsUpdate
from videogen_mcp.services.logs_api import build_logs_router
from videogen_mcp.webapp_static import webapp_dist_dir

try:
    from fastmcp import FastMCP
except ImportError:
    FastMCP = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    from videogen_mcp.services.addons import activate_installed_addons
    from videogen_mcp.services.job_store import init_db, scan_output_directory
    from videogen_mcp.services.logging_setup import install_activity_logging, log_api

    install_activity_logging()
    init_db()
    activate_installed_addons()
    imported = scan_output_directory()
    logger.info(f"videogen-mcp v{__version__} starting on port {get_settings().videogen_port}")
    log_api("system", f"videogen-mcp v{__version__} started on port {get_settings().videogen_port}")
    if imported:
        logger.info(f"Depot: imported {imported} video(s) from output folder")
        log_api("depot", f"Imported {imported} video(s) from output folder")
    yield
    logger.info("videogen-mcp shutting down")
    log_api("system", "videogen-mcp shutting down")


_start_time = time.time()

rest = FastAPI(
    title="videogen-mcp",
    version=__version__,
    lifespan=lifespan,
)

_tauri_desktop = os.environ.get("VIDEOGEN_TAURI", "").lower() in ("1", "true", "yes")
rest.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:11054",
        "http://localhost:11054",
        "http://goliath:11054",
        "http://127.0.0.1:11055",
        "http://localhost:11055",
        "http://goliath:11055",
        "http://tauri.localhost",
        "https://tauri.localhost",
        "tauri://localhost",
    ],
    allow_origin_regex=r"https?://tauri\.localhost(:\d+)?" if _tauri_desktop else None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

rest.include_router(build_logs_router())


if FastMCP:
    mcp = FastMCP("videogen-mcp")

    @mcp.tool()
    async def videogen_help() -> dict:
        """List MCP tools, workflow hints, and director pack overview.

        Call first when unsure which videogen_* tool to use.

        ## Return Format
        {"success": bool, "tools": [...], "workflow_hints": [...], "tool_count": int}

        ## Examples
        videogen_help()
        """
        from videogen_mcp import __version__
        from videogen_mcp.mcp_registry import mcp_help_payload

        return mcp_help_payload(mcp_enabled=True, version=__version__)

    @mcp.tool()
    async def videogen_generate(
        topic: Annotated[str, Field(description="Topic or keyword for the video.")] = "",
        script: Annotated[str | None, Field(description="Custom script text (skips LLM).")] = None,
        aspect: Annotated[str, Field(description="Aspect ratio: 9:16, 16:9, or 1:1.")] = "9:16",
        voice: Annotated[str, Field(description="TTS voice identifier.")] = "",
        clip_duration: Annotated[float, Field(description="Seconds per clip.", ge=2.0, le=30.0)] = 5.0,
        paragraph_count: Annotated[int, Field(description="Number of script segments.", ge=1, le=10)] = 3,
        llm_provider: Annotated[
            str, Field(description="Topic LLM: deepseek | openai | lmstudio | ollama (ignored with custom script).")
        ] = "",
        structure: Annotated[str, Field(description="R10 trope preset, e.g. trope:pet-food-duo-review.")] = "",
        style_notes: Annotated[str, Field(description="Extra style guidance for scripting.")] = "",
        intro: Annotated[str, Field(description="Intro pack, e.g. intro:bluey-horror-contrast.")] = "",
        visual_style: Annotated[str, Field(description="AI footage style preset (see videogen_visual_look).")] = "",
        visual_material: Annotated[str, Field(description="AI footage material preset.")] = "",
        visual_tone: Annotated[str, Field(description="AI footage tone preset.")] = "",
        muse_extend: Annotated[
            bool,
            Field(description="Muse only: continue each clip from the previous Muse clip."),
        ] = False,
    ) -> dict:
        """Generate a short video from a topic or script.

        ## Return Format
        {"success": bool, "job_id": str, "status": str, "message": str}

        ## Examples
        videogen_generate(topic="Why cats are amazing pets")
        videogen_generate(script="The ocean covers 71% of Earth...", aspect="16:9")
        """
        from videogen_mcp.models.schema import VideoAspect
        from videogen_mcp.services.pipeline import generate_video

        req = GenerateRequest(
            topic=topic,
            script=script,
            aspect=VideoAspect(aspect),
            voice=voice,
            clip_duration=clip_duration,
            paragraph_count=paragraph_count,
            llm_provider=llm_provider,
            structure=structure,
            style_notes=style_notes,
            intro=intro,
            visual_style=visual_style,
            visual_material=visual_material,
            visual_tone=visual_tone,
            muse_extend=muse_extend,
        )
        job = await generate_video(req)
        return {
            "success": True,
            "job_id": job.job_id,
            "status": job.status.value,
            "message": f"Video generation started for: {job.topic}",
        }

    @mcp.tool()
    async def videogen_status(
        job_id: Annotated[str, Field(description="Job ID from videogen_generate.")],
    ) -> dict:
        """Check video generation job progress.

        ## Return Format
        {"success": bool, "job": {job_id, status, progress, output_path, error}}

        ## Examples
        videogen_status(job_id="abc123def456")
        """
        from videogen_mcp.services.pipeline import get_job

        job = get_job(job_id)
        if not job:
            return {"success": False, "message": f"Job {job_id} not found"}
        return {
            "success": True,
            "job": job.model_dump(mode="json"),
        }

    @mcp.tool()
    async def videogen_list_jobs(
        limit: Annotated[int, Field(description="Max jobs to return.", ge=1, le=50)] = 20,
    ) -> dict:
        """List recent video generation jobs.

        ## Return Format
        {"success": bool, "jobs": [{job_id, status, topic, progress}], "count": int}

        ## Examples
        videogen_list_jobs(limit=5)
        """
        from videogen_mcp.services.pipeline import list_jobs

        jobs = list_jobs(limit)
        return {
            "success": True,
            "jobs": [j.model_dump(mode="json") for j in jobs],
            "count": len(jobs),
        }

    @mcp.tool()
    async def videogen_providers() -> dict:
        """List available LLM, stock footage, and TTS providers.

        ## Return Format
        {"success": bool, "providers": {"llm": [...], "stock": [...], "tts": [...]}}

        ## Examples
        videogen_providers()
        """
        from videogen_mcp.providers import list_providers

        return {"success": True, "providers": list_providers()}

    @mcp.tool()
    async def videogen_structures() -> dict:
        """List R10 narrative structure presets (trope YAML templates).

        ## Return Format
        {"success": bool, "structures": [{id, trope_id, label, video_types, exemplar_views, beat_count}]}

        ## Examples
        videogen_structures()
        """
        from videogen_mcp.services.prompt_director import list_structures

        items = list_structures()
        return {"success": True, "structures": items, "count": len(items)}

    @mcp.tool()
    async def videogen_intros() -> dict:
        """List intro sequence packs (serious, contrast, trailer, …).

        ## Return Format
        {"success": bool, "packs": [{id, label, tone, ...}], "count": int}

        ## Examples
        videogen_intros()
        """
        from videogen_mcp.services.intros import list_intro_packs

        packs = list_intro_packs()
        return {"success": True, "packs": packs, "count": len(packs)}

    @mcp.tool()
    async def videogen_credits() -> dict:
        """List end-credits contributor packs (e.g. absurd Pixar-style roll).

        ## Return Format
        {"success": bool, "packs": [{id, label, ...}], "count": int}

        ## Examples
        videogen_credits()
        """
        from videogen_mcp.services.credits import list_credits_packs

        packs = list_credits_packs()
        return {"success": True, "packs": packs, "count": len(packs)}

    @mcp.tool()
    async def videogen_visual_look() -> dict:
        """List AI footage look presets for generative stock (LocalGen, Veo, Omni).

        ## Return Format
        {"success": bool, "ai_stock_providers": [...], "catalog": {style, material, tone}}

        ## Examples
        videogen_visual_look()
        """
        from videogen_mcp.models.visual_look import AI_STOCK_PROVIDERS, LOOK_CATALOG

        return {
            "success": True,
            "ai_stock_providers": sorted(AI_STOCK_PROVIDERS),
            "catalog": LOOK_CATALOG,
        }

    @mcp.tool()
    async def videogen_intro_sample(
        pack: Annotated[
            str, Field(description="Intro pack id or intro:bluey-horror-contrast.")
        ] = "bluey-horror-contrast",
        seed: Annotated[int | None, Field(description="Optional RNG seed for variant lines.")] = None,
    ) -> dict:
        """Sample intro sequence guidance (serious or hilarious visual/audio contrast).

        ## Return Format
        {"success": bool, "pack": str, "tone": str, "text": str}

        ## Examples
        videogen_intro_sample(pack="bluey-horror-contrast")
        videogen_intro_sample(pack="documentary-gravitas")
        """
        from videogen_mcp.services.intros import intro_prompt_block, load_intro_pack, normalize_intro_id

        pack_id = normalize_intro_id(pack) or pack.strip()
        block = intro_prompt_block(pack_id, seed=seed)
        meta = load_intro_pack(pack_id)
        if not block or not meta:
            return {"success": False, "message": f"Intro pack {pack!r} not found"}
        return {"success": True, "pack": pack_id, "tone": meta.tone, "text": block}

    @mcp.tool()
    async def videogen_credits_sample(
        pack: Annotated[str, Field(description="Credits pack id or credits:absurd-pixar.")] = "absurd-pixar",
        lines: Annotated[int, Field(description="Sample lines to return.", ge=5, le=80)] = 24,
        post_credits: Annotated[bool, Field(description="Include post-credits stinger hint.")] = True,
        seed: Annotated[int | None, Field(description="Optional RNG seed.")] = None,
    ) -> dict:
        """Sample absurd end-credits contributor lines (Pixar-style joke roll).

        ## Return Format
        {"success": bool, "pack": str, "text": str, "contributors": [{name, role}]}

        ## Examples
        videogen_credits_sample(pack="absurd-pixar", lines=30)
        """
        from videogen_mcp.services.credits import (
            build_contributor_roll,
            normalize_credits_id,
            sample_credits_block,
        )

        pack_id = normalize_credits_id(pack) or pack.strip()
        block = sample_credits_block(pack_id, line_count=lines, post_credits=post_credits, seed=seed)
        roll = build_contributor_roll(pack_id, count=lines, seed=seed)
        if not block:
            return {"success": False, "message": f"Credits pack {pack!r} not found"}
        return {
            "success": True,
            "pack": pack_id,
            "text": block,
            "contributors": [{"name": e.name, "role": e.role} for e in roll[:lines]],
        }

    @mcp.tool()
    async def videogen_plan(
        topic: Annotated[str, Field(description="Video topic or subject.")],
        video_type: Annotated[
            str, Field(description="tutorial, demo, explainer, documentary, showcase.")
        ] = "explainer",
        target_duration: Annotated[
            float, Field(description="Target length in seconds (30-900).", ge=30, le=900)
        ] = 300.0,
        language: Annotated[str, Field(description="Language code (en, zh, de, ja).")] = "en",
        chapters: Annotated[int, Field(description="Number of chapters.", ge=1, le=12)] = 4,
        style_notes: Annotated[str, Field(description="Style guidance for the planner.")] = "",
        structure: Annotated[str, Field(description="R10 trope preset, e.g. trope:pet-food-duo-review.")] = "",
        intro: Annotated[str, Field(description="Intro pack, e.g. intro:bluey-horror-contrast.")] = "",
        visual_style: Annotated[str, Field(description="AI footage style preset.")] = "",
        visual_material: Annotated[str, Field(description="AI footage material preset.")] = "",
        visual_tone: Annotated[str, Field(description="AI footage tone preset.")] = "",
    ) -> dict:
        """Plan an intermediate-length video storyboard with chapters and scenes.

        Uses LLM + videographer rules to produce a coherent multi-scene structure
        with pacing, B-roll, transitions, and chapter markers. Does NOT render --
        use videogen_plan_render to execute.

        ## Return Format
        {"success": bool, "storyboard": {title, chapters, total_scenes, planned_duration}}

        ## Examples
        videogen_plan(topic="How to use Git", video_type="tutorial", target_duration=300)
        videogen_plan(topic="Vienna coffee culture", video_type="documentary", target_duration=600, language="de")
        """
        from videogen_mcp.models.storyboard import PlanRequest, VideoType
        from videogen_mcp.services.planner import plan_video

        req = PlanRequest(
            topic=topic,
            video_type=VideoType(video_type),
            target_duration=target_duration,
            language=language,
            chapters=chapters,
            style_notes=style_notes,
            structure=structure,
            intro=intro,
            visual_style=visual_style,
            visual_material=visual_material,
            visual_tone=visual_tone,
        )
        board = await plan_video(req)
        return {
            "success": True,
            "storyboard": board.model_dump(mode="json"),
            "summary": f"{board.title}: {board.total_scenes} scenes, {len(board.chapters)} chapters, "
            f"{board.planned_duration:.0f}s planned",
        }

    @mcp.tool()
    async def videogen_plan_render(
        topic: Annotated[str, Field(description="Video topic (same as videogen_plan).")],
        video_type: Annotated[
            str, Field(description="tutorial, demo, explainer, documentary, showcase.")
        ] = "explainer",
        target_duration: Annotated[float, Field(description="Target length in seconds.", ge=30, le=900)] = 300.0,
        aspect: Annotated[str, Field(description="Aspect ratio: 9:16, 16:9, 1:1.")] = "16:9",
        language: Annotated[str, Field(description="Language code.")] = "en",
        voice: Annotated[str, Field(description="TTS voice identifier.")] = "",
        chapters: Annotated[int, Field(description="Number of chapters.", ge=1, le=12)] = 4,
        style_notes: Annotated[str, Field(description="Style guidance.")] = "",
        structure: Annotated[str, Field(description="R10 trope preset.")] = "",
        intro: Annotated[str, Field(description="Intro pack.")] = "",
        visual_style: Annotated[str, Field(description="AI footage style preset.")] = "",
        visual_material: Annotated[str, Field(description="AI footage material preset.")] = "",
        visual_tone: Annotated[str, Field(description="AI footage tone preset.")] = "",
    ) -> dict:
        """Plan AND render an intermediate-length video (3-15 min).

        Full pipeline: LLM storyboard -> videographer rules -> scene-by-scene
        footage + TTS + subtitles -> FFmpeg compose -> .mp4

        ## Return Format
        {"success": bool, "job_id": str, "status": str, "message": str}

        ## Examples
        videogen_plan_render(topic="Python asyncio tutorial", target_duration=300, aspect="16:9")
        videogen_plan_render(topic="videogen-mcp demo", video_type="demo", target_duration=180)
        """
        from videogen_mcp.models.schema import VideoAspect
        from videogen_mcp.models.storyboard import PlanRequest, VideoType
        from videogen_mcp.services.pipeline_extended import generate_planned_video

        req = PlanRequest(
            topic=topic,
            video_type=VideoType(video_type),
            target_duration=target_duration,
            language=language,
            chapters=chapters,
            style_notes=style_notes,
            structure=structure,
            intro=intro,
            visual_style=visual_style,
            visual_material=visual_material,
            visual_tone=visual_tone,
        )
        job = await generate_planned_video(req, aspect=VideoAspect(aspect), voice=voice)
        return {
            "success": True,
            "job_id": job.job_id,
            "status": job.status.value,
            "message": f"Planned video generation started for: {topic} ({target_duration / 60:.0f} min)",
        }

    @mcp.tool()
    async def videogen_review(
        job_id: Annotated[str, Field(description="Completed job to review.")],
        frames: Annotated[int, Field(description="Frames to sample evenly across the video.", ge=1, le=12)] = 6,
    ) -> dict:
        """Screening Room: have a local vision LLM review a finished video.

        Samples frames evenly, critiques footage coherence, subtitle collisions
        and pacing per frame. Requires an OpenAI-compatible VLM endpoint
        (VIDEOGEN_VLM_URL, default Ollama :11434 with a vision model).

        ## Return Format
        {"success": bool, "report": {pass_number, model, scenes: [...]}} or
        {"success": false, "message": str} when the VLM is unreachable.

        ## Examples
        videogen_review(job_id="abc123def456")
        """
        from videogen_mcp.models.storyboard import Scene, SceneType
        from videogen_mcp.services.critic import critique_video
        from videogen_mcp.services.job_store import resolve_output_path
        from videogen_mcp.services.pipeline import get_job

        job = get_job(job_id)
        if not job:
            return {"success": False, "message": f"Job {job_id} not found"}
        path = resolve_output_path(job_id)
        if not path:
            return {"success": False, "message": "Video not ready"}

        # No persisted storyboard for arbitrary jobs: sample evenly with generic scene stubs.
        import subprocess as sp

        probe = await asyncio.to_thread(
            sp.run,
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        try:
            duration = float(probe.stdout.strip())
        except ValueError:
            return {"success": False, "message": "Could not probe video duration (ffprobe)"}

        slot = duration / frames
        stubs = [
            Scene(
                scene_type=SceneType.BROLL,
                title=f"sample {i + 1}/{frames}",
                narration=job.topic,
                search_terms=[],
                duration_target=max(2.0, slot),
            )
            for i in range(frames)
        ]
        report = await critique_video(path, stubs, slot, path.parent / job_id, pass_number=0)
        if report is None:
            return {"success": False, "message": "VLM unreachable (set VIDEOGEN_VLM_URL / start Ollama)"}
        return {"success": True, "report": report.model_dump(mode="json")}

    @mcp.tool()
    async def videogen_depot(
        limit: Annotated[int, Field(description="Max depot items to return.", ge=1, le=100)] = 20,
    ) -> dict:
        """List finished videos persisted in the depot.

        ## Return Format
        {"success": bool, "summary": {...}, "items": [...], "count": int}

        ## Examples
        videogen_depot(limit=10)
        """
        from videogen_mcp.services.depot import depot_summary, list_depot

        items = list_depot(limit)
        return {
            "success": True,
            "summary": depot_summary().model_dump(),
            "items": [i.model_dump() for i in items],
            "count": len(items),
        }

    @mcp.tool()
    async def videogen_publish_pack(
        job_id: Annotated[str, Field(description="Completed job id from generate or plan_render.")],
    ) -> dict:
        """Build publish helpers for a completed job (hashtags, platform URLs).

        ## Return Format
        {"success": bool, "platforms": [...], ...} - same shape as REST publish-pack.

        ## Examples
        videogen_publish_pack(job_id="abc123def456")
        """
        from videogen_mcp.services.job_store import get_job, resolve_output_path
        from videogen_mcp.services.publish import build_publish_pack

        job = get_job(job_id)
        if not job:
            return {"success": False, "message": f"Job {job_id} not found"}
        path = resolve_output_path(job_id)
        if path:
            job = job.model_copy(update={"output_path": str(path)})
        return build_publish_pack(job)


_webapp_dir = webapp_dist_dir()


@rest.get("/")
async def root():
    if _webapp_dir:
        return FileResponse(_webapp_dir / "index.html")
    from fastapi.responses import HTMLResponse

    return HTMLResponse(
        """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>ittybitty</title></head>
<body style="font-family:system-ui;max-width:42rem;margin:3rem auto;padding:0 1rem;color:#111">
<h1>ittybitty</h1>
<p>API and MCP are running on this port (<strong>11054</strong>).</p>
<ul>
<li><strong>Dev dashboard</strong> - <a href="http://127.0.0.1:11055/">http://127.0.0.1:11055/</a>
(run <code>start.bat</code> or <code>just stack</code>)</li>
<li><strong>Single-port UI here</strong> - <code>just build-web</code> then restart the backend</li>
<li><a href="/docs">OpenAPI /docs</a> · <a href="/health">/health</a> · <a href="/mcp">/mcp</a></li>
</ul>
</body></html>"""
    )


@rest.get("/health")
async def health():
    from videogen_mcp.mcp_registry import mcp_tool_count

    return {
        "status": "ok",
        "version": __version__,
        "service": "videogen-mcp",
        "mcp": FastMCP is not None,
        "tool_count": mcp_tool_count() if FastMCP else 0,
    }


@rest.get("/api/v1/diagnostics")
async def cua_diagnostics():
    import os
    import time

    uptime = int(time.time() - _start_time) if "_start_time" in dir() else 0
    cpu = mem = disk = None
    tesseract = window = False
    with __import__("contextlib").suppress(Exception):
        import psutil

        # 0.3s blocking sample + exe spawn — off the loop.
        def _sample() -> tuple:
            return (
                psutil.cpu_percent(interval=0.3),
                psutil.virtual_memory().percent,
                psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\").percent,
            )

        cpu, mem, disk = await asyncio.to_thread(_sample)
    with __import__("contextlib").suppress(Exception):
        import subprocess

        tesseract = (
            await asyncio.to_thread(
                subprocess.run,
                [r"C:\Program Files\Tesseract-OCR\tesseract.exe", "--version"],
                capture_output=True,
                timeout=5,
            )
        ).returncode == 0
    with __import__("contextlib").suppress(Exception):
        import pywinauto

        a = pywinauto.Application(backend="uia").connect(title_re="ittybitty")
        a.window(title_re="ittybitty").wait("visible", timeout=2)
        window = True
    return {
        "success": True,
        "data": {
            "backend": {"status": "ok", "version": "0.2.0", "uptime_seconds": uptime, "port": 11054},
            "system": {"cpu_percent": cpu, "memory_percent": mem, "disk_percent": disk},
            "tools": {"total": 0, "categories": ["videogen"]},
            "errors": {"count": 0, "recent": []},
            "cua_status": {"window_found": window, "backend_reachable": True, "tesseract_available": tesseract},
        },
    }


@rest.post("/api/v1/generate")
async def api_generate(request: GenerateRequest):
    from fastapi import HTTPException

    from videogen_mcp.providers.llm_resolve import ensure_llm_for_topic, resolve_llm_for_topic
    from videogen_mcp.services.pipeline import generate_video

    if not request.script and request.topic.strip():
        try:
            if request.llm_provider.strip():
                await ensure_llm_for_topic(request.llm_provider)
            else:
                await resolve_llm_for_topic(None)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    job = await generate_video(request)
    from videogen_mcp.services.logging_setup import log_api

    label = (request.topic or "custom script")[:80]
    log_api("pipeline", f"Generate queued job {job.job_id}: {label}", job_id=job.job_id)
    return {"success": True, "job_id": job.job_id, "status": job.status.value}


@rest.get("/api/v1/jobs")
async def api_list_jobs(limit: int = 20):
    from videogen_mcp.services.pipeline import list_jobs

    jobs = list_jobs(limit)
    return {"success": True, "jobs": [j.model_dump(mode="json") for j in jobs], "count": len(jobs)}


@rest.get("/api/v1/jobs/{job_id}")
async def api_get_job(job_id: str):
    from videogen_mcp.services.pipeline import get_job

    job = get_job(job_id)
    if not job:
        return {"success": False, "message": f"Job {job_id} not found"}
    return {"success": True, "job": job.model_dump(mode="json")}


@rest.get("/api/v1/jobs/{job_id}/download")
async def api_download(job_id: str):
    from videogen_mcp.services.job_store import resolve_output_path

    path = resolve_output_path(job_id)
    if not path:
        return {"success": False, "message": "Video not ready"}
    return FileResponse(path, filename=f"{job_id}.mp4", media_type="video/mp4")


@rest.get("/api/v1/depot")
async def api_depot(limit: int = 100):
    from videogen_mcp.services.depot import depot_summary, list_depot

    items = list_depot(limit)
    return {
        "success": True,
        "summary": depot_summary().model_dump(),
        "items": [i.model_dump() for i in items],
        "count": len(items),
    }


@rest.post("/api/v1/depot/scan")
async def api_depot_scan():
    from videogen_mcp.services.depot import list_depot, scan_depot

    summary = scan_depot()
    items = list_depot(100)
    return {
        "success": True,
        "summary": summary.model_dump(),
        "items": [i.model_dump() for i in items],
        "message": f"Scan complete; {summary.imported} new import(s)",
    }


@rest.delete("/api/v1/depot/{job_id}")
async def api_depot_delete(job_id: str, delete_file: bool = True):
    from videogen_mcp.services.depot import delete_depot_item

    if delete_depot_item(job_id, delete_file=delete_file):
        return {"success": True, "message": f"Removed {job_id} from depot"}
    return {"success": False, "message": f"Job {job_id} not found"}


@rest.get("/api/v1/depot/{job_id}/poster")
async def api_depot_poster(job_id: str):
    from videogen_mcp.services.depot import ensure_poster

    poster = await asyncio.to_thread(ensure_poster, job_id)
    if not poster:
        return {"success": False, "message": "Poster unavailable"}
    return FileResponse(poster, media_type="image/jpeg")


@rest.post("/api/v1/plan")
async def api_plan(request: PlanRequest):
    from videogen_mcp.services.planner import plan_video

    board = await plan_video(request)
    return {"success": True, "storyboard": board.model_dump(mode="json")}


@rest.get("/api/v1/visual-look/catalog")
async def api_visual_look_catalog():
    from videogen_mcp.models.visual_look import AI_STOCK_PROVIDERS, LOOK_CATALOG

    return {"success": True, "ai_stock_providers": sorted(AI_STOCK_PROVIDERS), "catalog": LOOK_CATALOG}


@rest.get("/api/v1/structures")
async def api_structures():
    from videogen_mcp.services.prompt_director import list_structures

    items = list_structures()
    return {"success": True, "structures": items, "count": len(items)}


@rest.get("/api/v1/credits/packs")
async def api_credits_packs():
    from videogen_mcp.services.credits import list_credits_packs

    packs = list_credits_packs()
    return {"success": True, "packs": packs, "count": len(packs)}


@rest.get("/api/v1/credits/sample")
async def api_credits_sample(
    pack: str = "absurd-pixar",
    lines: int = 24,
    post_credits: bool = True,
    seed: int | None = None,
):
    from videogen_mcp.services.credits import build_contributor_roll, sample_credits_block

    block = sample_credits_block(pack, line_count=lines, post_credits=post_credits, seed=seed)
    roll = build_contributor_roll(pack, count=lines, seed=seed)
    if not block:
        return {"success": False, "message": f"Credits pack {pack!r} not found"}
    return {
        "success": True,
        "pack": pack,
        "text": block,
        "contributors": [{"name": e.name, "role": e.role} for e in roll[:lines]],
    }


@rest.get("/api/v1/intros/packs")
async def api_intro_packs():
    from videogen_mcp.services.intros import list_intro_packs

    packs = list_intro_packs()
    return {"success": True, "packs": packs, "count": len(packs)}


@rest.get("/api/v1/intros/sample")
async def api_intro_sample(pack: str = "bluey-horror-contrast", seed: int | None = None):
    from videogen_mcp.services.intros import intro_prompt_block, load_intro_pack

    block = intro_prompt_block(pack, seed=seed)
    meta = load_intro_pack(pack)
    if not block or not meta:
        return {"success": False, "message": f"Intro pack {pack!r} not found"}
    return {"success": True, "pack": pack, "tone": meta.tone, "text": block}


@rest.post("/api/v1/plan/render")
async def api_plan_render(
    topic: str,
    video_type: str = "explainer",
    target_duration: float = 300.0,
    aspect: str = "16:9",
    language: str = "en",
    voice: str = "",
    chapters: int = 4,
    style_notes: str = "",
    structure: str = "",
    intro: str = "",
    visual_style: str = "",
    visual_material: str = "",
    visual_tone: str = "",
):
    from videogen_mcp.models.schema import VideoAspect
    from videogen_mcp.models.storyboard import VideoType
    from videogen_mcp.services.pipeline_extended import generate_planned_video

    req = PlanRequest(
        topic=topic,
        video_type=VideoType(video_type),
        target_duration=target_duration,
        language=language,
        chapters=chapters,
        style_notes=style_notes,
        structure=structure,
        intro=intro,
        visual_style=visual_style,
        visual_material=visual_material,
        visual_tone=visual_tone,
    )
    job = await generate_planned_video(req, aspect=VideoAspect(aspect), voice=voice)
    return {"success": True, "job_id": job.job_id, "status": job.status.value}


@rest.get("/api/v1/providers")
async def api_providers():
    from videogen_mcp.providers import list_providers

    return {"success": True, "providers": list_providers()}


@rest.get("/api/v1/status")
async def api_status():
    import shutil

    from videogen_mcp.mcp_registry import mcp_tool_count
    from videogen_mcp.providers import list_providers
    from videogen_mcp.providers.llm_resolve import llm_topic_status
    from videogen_mcp.services.align import is_available
    from videogen_mcp.services.pipeline import list_jobs
    from videogen_mcp.services.publish import PLATFORMS
    from videogen_mcp.services.stock_status import stock_footage_status

    settings = get_settings()
    jobs = list_jobs(50)
    llm = await llm_topic_status()
    stock = await stock_footage_status()
    complete = sum(1 for j in jobs if j.status == JobStatus.COMPLETE)
    active = sum(1 for j in jobs if j.status not in (JobStatus.COMPLETE, JobStatus.FAILED))

    return {
        "status": "ok",
        "version": __version__,
        "service": "videogen-mcp",
        "product": "ittybitty",
        "backend_port": settings.videogen_port,
        "frontend_port": 11055,
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "align_available": is_available(),
        "llm": llm,
        "stock": stock,
        "providers": list_providers(),
        "job_count": len(jobs),
        "jobs_complete": complete,
        "jobs_active": active,
        "publish_platforms": len(PLATFORMS),
        "mcp_enabled": FastMCP is not None,
        "tool_count": mcp_tool_count() if FastMCP else 0,
    }


@rest.get("/api/v1/settings")
async def api_get_settings():
    from videogen_mcp.services.settings_api import get_settings_with_models

    return await get_settings_with_models()


@rest.get("/api/v1/settings/models")
async def api_list_models(provider: str | None = None):
    from videogen_mcp.services.model_discovery import discover_all_llm_models, discover_llm_models

    if provider:
        result = await discover_llm_models(provider)
        return {"success": True, "discovery": result.model_dump()}
    results = await discover_all_llm_models()
    return {"success": True, "discoveries": [r.model_dump() for r in results]}


@rest.get("/api/v1/settings/stock")
async def api_stock_status():
    from videogen_mcp.services.stock_status import stock_footage_status

    status = await stock_footage_status()
    return {"success": True, "stock": status}


@rest.put("/api/v1/settings")
async def api_save_settings(payload: SettingsUpdate):
    from videogen_mcp.services.settings_api import save_settings

    saved = await save_settings(payload)
    return {"success": True, "settings": saved.model_dump(), "message": "Settings saved to .env"}


@rest.get("/api/v1/tools")
async def api_tools():
    from videogen_mcp.mcp_registry import mcp_tools_payload

    return mcp_tools_payload()


@rest.get("/api/v1/jobs/{job_id}/publish-pack")
async def api_publish_pack(job_id: str):
    from videogen_mcp.services.job_store import get_job, resolve_output_path
    from videogen_mcp.services.publish import build_publish_pack

    job = get_job(job_id)
    if not job:
        return {"success": False, "message": f"Job {job_id} not found"}
    path = resolve_output_path(job_id)
    if path:
        job = job.model_copy(update={"output_path": str(path)})
    return build_publish_pack(job)


@rest.post("/api/v1/jobs/{job_id}/reveal")
async def api_reveal_job(job_id: str):
    import platform
    import subprocess

    from videogen_mcp.services.job_store import resolve_output_path

    path = resolve_output_path(job_id)
    if not path:
        return {"success": False, "message": "Video not ready"}

    if platform.system() == "Windows":
        subprocess.Popen(["explorer", "/select,", str(path.resolve())])  # noqa: S603
        return {"success": True, "message": "Opened Explorer with file selected."}
    return {
        "success": True,
        "message": "Reveal is Windows-only; use download or open path manually.",
        "path": str(path.resolve()),
    }


@rest.get("/api/v1/addons")
async def api_list_addons():
    from videogen_mcp.services.addons import get_total_size_mb, list_addons

    addons = list_addons()
    installed = sum(1 for a in addons if a["installed"])
    return {
        "success": True,
        "addons": addons,
        "installed_count": installed,
        "total_count": len(addons),
        "total_size_mb": get_total_size_mb(),
    }


@rest.post("/api/v1/addons/install-all")
async def api_install_all_addons():
    from videogen_mcp.services.addons import install_all

    result = await install_all()
    return result


@rest.post("/api/v1/addons/{addon_id}/install")
async def api_install_addon(addon_id: str):
    from videogen_mcp.services.addons import install_addon

    result = await install_addon(addon_id)
    return result


@rest.delete("/api/v1/addons/{addon_id}")
async def api_uninstall_addon(addon_id: str):
    from videogen_mcp.services.addons import uninstall_addon

    result = await uninstall_addon(addon_id)
    return result


if _webapp_dir:
    from fastapi.responses import JSONResponse
    from fastapi.staticfiles import StaticFiles

    assets_dir = _webapp_dir / "assets"
    if assets_dir.is_dir():
        rest.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @rest.get("/{spa_path:path}")
    async def spa_fallback(spa_path: str):
        if spa_path.startswith(("api/", "mcp", "docs", "redoc", "openapi.json", "health")):
            return JSONResponse({"success": False, "message": "Not found"}, status_code=404)
        candidate = _webapp_dir / spa_path
        if candidate.is_file():
            return FileResponse(candidate)
        index = _webapp_dir / "index.html"
        if index.is_file():
            return FileResponse(index)
        return JSONResponse({"success": False, "message": "Webapp not built"}, status_code=404)


if FastMCP:
    rest.mount("/mcp", mcp.http_app(path="/"))

app = rest


def main():
    import uvicorn

    settings = get_settings()
    uvicorn.run(app, host=settings.videogen_host, port=settings.videogen_port)


if __name__ == "__main__":
    main()
