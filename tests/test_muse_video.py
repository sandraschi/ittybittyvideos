"""Muse Video 2 (Meta) service + stock provider against a mocked httpx transport."""

import json
from pathlib import Path

import httpx
import pytest

from videogen_mcp.config.settings import get_settings
from videogen_mcp.services import muse_video as mv

MP4 = b"\x00\x00\x00\x18ftypmp42-stub-muse"


def _reset_settings(monkeypatch, **env):
    for key in ("MODEL_API_KEY", "MUSE_API_URL", "MUSE_VIDEO_MODEL"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _clean_cache():
    yield
    get_settings.cache_clear()


def _install_transport(monkeypatch, handler):
    monkeypatch.setattr(mv, "POLL_SECONDS", 0)
    monkeypatch.setattr(mv, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_muse_registered():
    from videogen_mcp.providers import list_providers

    providers = list_providers()
    assert "muse" in providers["stock"]


def test_muse_is_an_ai_stock_provider():
    from videogen_mcp.models.visual_look import AI_STOCK_PROVIDERS

    assert "muse" in AI_STOCK_PROVIDERS


def test_muse_clip_url_parse():
    url = mv.muse_clip_url("fox on a pier & boats", "16:9")
    assert mv.prompt_from_muse_url(url) == "fox on a pier & boats"
    assert mv.aspect_from_muse_url(url) == "16:9"


@pytest.mark.asyncio
async def test_stock_status_muse_without_key(monkeypatch):
    _reset_settings(monkeypatch, VIDEOGEN_STOCK_PROVIDER="muse")
    from videogen_mcp.services.stock_status import stock_footage_status

    status = await stock_footage_status()
    assert status["active_provider"] == "muse"
    assert status["muse_ready"] is False
    assert status["ready_for_renders"] is False
    assert "MODEL_API_KEY" in status["hint"]


@pytest.mark.asyncio
async def test_stock_status_muse_with_key(monkeypatch):
    _reset_settings(monkeypatch, VIDEOGEN_STOCK_PROVIDER="muse", MODEL_API_KEY="test-meta-key")
    from videogen_mcp.services.stock_status import stock_footage_status

    status = await stock_footage_status()
    assert status["muse_ready"] is True
    assert status["ready_for_renders"] is True
    assert status["muse_configured"] is True


@pytest.mark.asyncio
async def test_generate_muse_clip_submits_polls_and_downloads(tmp_path, monkeypatch):
    _reset_settings(monkeypatch, MODEL_API_KEY="secret-key")
    seen: list[httpx.Request] = []
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "POST" and request.url.path == "/v1/videos":
            return httpx.Response(200, json={"id": "video_abc123", "status": "queued"})
        if request.url.path == "/v1/videos/video_abc123":
            polls["n"] += 1
            if polls["n"] == 1:
                return httpx.Response(200, json={"status": "in_progress"})
            return httpx.Response(200, json={"status": "completed"})
        if request.url.path == "/v1/videos/video_abc123/content":
            return httpx.Response(200, content=MP4)
        return httpx.Response(404, json={"detail": "unexpected"})

    _install_transport(monkeypatch, handler)
    dest = tmp_path / "clip.mp4"
    out = await mv.generate_muse_clip("a fox on a pier", "16:9", dest, duration_seconds=30.0)

    assert out == dest
    assert dest.read_bytes() == MP4
    assert polls["n"] == 2
    assert all(r.headers.get("Authorization") == "Bearer secret-key" for r in seen)

    submit = json.loads(seen[0].content)
    assert seen[0].url.path == "/v1/videos"
    assert submit == {
        "model": "muse-video-2.0",
        "prompt": "a fox on a pier",
        "duration": 30,
        "ratio": "16:9",
        "resolution": "720p",
    }


@pytest.mark.asyncio
async def test_muse_duration_and_aspect_are_normalised(tmp_path, monkeypatch):
    _reset_settings(monkeypatch, MODEL_API_KEY="k")
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "video_x", "status": "queued"})
        if request.url.path == "/v1/videos/video_x":
            return httpx.Response(200, json={"status": "completed"})
        return httpx.Response(200, content=MP4)

    _install_transport(monkeypatch, handler)
    await mv.generate_muse_clip("short", "5:4", tmp_path / "a.mp4", duration_seconds=2.0)
    await mv.generate_muse_clip("long", "4:3", tmp_path / "b.mp4", duration_seconds=99.0)

    assert bodies[0]["duration"] == 4 and bodies[0]["ratio"] == "9:16"
    assert bodies[1]["duration"] == 30 and bodies[1]["ratio"] == "4:3"


@pytest.mark.asyncio
async def test_muse_extend_sends_previous_video(tmp_path, monkeypatch):
    _reset_settings(monkeypatch, MODEL_API_KEY="k")
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "video_next", "status": "queued"})
        if request.url.path == "/v1/videos/video_next":
            return httpx.Response(200, json={"status": "completed"})
        return httpx.Response(200, content=MP4)

    _install_transport(monkeypatch, handler)
    await mv.generate_muse_clip(
        "he walks out",
        "16:9",
        tmp_path / "b.mp4",
        duration_seconds=10,
        previous_video="video_abc123",
    )
    assert bodies[0]["previous_video"] == {"video_id": "video_abc123"}
    assert bodies[0]["prompt"].startswith("Continue the previous video.")


@pytest.mark.asyncio
async def test_muse_failed_status_is_a_clear_error(tmp_path, monkeypatch):
    _reset_settings(monkeypatch, MODEL_API_KEY="k")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"id": "video_m", "status": "queued"})
        return httpx.Response(
            200,
            json={"status": "failed", "error": {"message": "content_policy_violation"}},
        )

    _install_transport(monkeypatch, handler)
    with pytest.raises(RuntimeError, match="content_policy_violation"):
        await mv.generate_muse_clip("x", "16:9", tmp_path / "x.mp4")


@pytest.mark.asyncio
async def test_muse_without_key_names_the_variable(tmp_path, monkeypatch):
    _reset_settings(monkeypatch)
    with pytest.raises(RuntimeError, match="MODEL_API_KEY"):
        await mv.generate_muse_clip("x", "16:9", tmp_path / "x.mp4")


@pytest.mark.asyncio
async def test_muse_provider_search_and_download(tmp_path, monkeypatch):
    _reset_settings(monkeypatch, MODEL_API_KEY="k", VIDEOGEN_CLIP_DURATION="30")
    from videogen_mcp.providers import get_stock

    provider = get_stock("muse")
    clips = await provider.search("fox on a pier", count=2, aspect="16:9")
    assert len(clips) == 2
    assert clips[0].url.startswith("muse://generate?prompt=")
    assert clips[0].duration == 30.0
    assert mv.prompt_from_muse_url(clips[0].url) == "fox on a pier"
    assert mv.aspect_from_muse_url(clips[0].url) == "16:9"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"id": "video_p", "status": "queued"})
        if request.url.path == "/v1/videos/video_p":
            return httpx.Response(200, json={"status": "completed"})
        return httpx.Response(200, content=MP4)

    _install_transport(monkeypatch, handler)
    out = await provider.download(clips[0], tmp_path / "clip.mp4")
    assert Path(out).read_bytes() == MP4
    assert (tmp_path / "clip.muse_id").read_text(encoding="utf-8") == "video_p"


@pytest.mark.asyncio
async def test_muse_provider_download_extends_from_sidecar(tmp_path, monkeypatch):
    _reset_settings(monkeypatch, MODEL_API_KEY="k")
    from videogen_mcp.providers import get_stock

    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "video_next", "status": "queued"})
        if request.url.path == "/v1/videos/video_next":
            return httpx.Response(200, json={"status": "completed"})
        return httpx.Response(200, content=MP4)

    _install_transport(monkeypatch, handler)
    dest = tmp_path / "clip.mp4"
    dest.with_suffix(".prev_muse_id").write_text("video_abc123", encoding="utf-8")
    provider = get_stock("muse")
    clips = await provider.search("he walks out", count=1, aspect="16:9")
    await provider.download(clips[0], dest)
    assert bodies[0]["previous_video"] == {"video_id": "video_abc123"}


def test_generate_request_allows_30s_muse_extend():
    from videogen_mcp.models.schema import GenerateRequest

    req = GenerateRequest(topic="cats", clip_duration=30, muse_extend=True)
    assert req.clip_duration == 30
    assert req.muse_extend is True


@pytest.mark.asyncio
async def test_fetch_footage_muse_uses_request_duration_and_extend(tmp_path, monkeypatch):
    _reset_settings(
        monkeypatch,
        MODEL_API_KEY="k",
        VIDEOGEN_STOCK_PROVIDER="muse",
        VIDEOGEN_CACHE_DIR=str(tmp_path / "cache"),
    )
    from videogen_mcp.models.schema import GenerateRequest, ScriptSegment, VideoScript
    from videogen_mcp.providers.base import StockClip
    from videogen_mcp.services import pipeline as pl

    seen: list[tuple[float, str | None]] = []

    class FakeMuse:
        async def search(self, query: str, count: int = 1, aspect: str = "9:16"):
            return [
                StockClip(
                    url=f"muse://generate?prompt={query}&aspect={aspect}",
                    duration=5.0,
                    width=1280,
                    height=720,
                    source=f"muse:{query[:30]}",
                )
            ]

        async def download(self, clip: StockClip, dest: Path) -> Path:
            prev = None
            sidecar = dest.with_suffix(".prev_muse_id")
            if sidecar.is_file():
                prev = sidecar.read_text(encoding="utf-8").strip() or None
            seen.append((clip.duration, prev))
            dest.write_bytes(MP4)
            dest.with_suffix(".muse_id").write_text(f"video_{len(seen)}", encoding="utf-8")
            return dest

    monkeypatch.setattr(pl, "get_stock", lambda: FakeMuse())
    script = VideoScript(
        title="cats",
        segments=[
            ScriptSegment(narration="one", search_terms=["cats"]),
            ScriptSegment(narration="two", search_terms=["dogs"]),
        ],
    )
    req = GenerateRequest(topic="cats", clip_duration=30, paragraph_count=2, muse_extend=True)
    paths = await pl._fetch_footage("job1", script, req)
    assert len(paths) == 2
    assert seen[0] == (30.0, None)
    assert seen[1] == (30.0, "video_1")
