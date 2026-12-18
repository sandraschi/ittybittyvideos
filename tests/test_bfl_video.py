"""FLUX 3.1 Video (BFL) service + stock provider against a mocked httpx transport."""

import json
from pathlib import Path

import httpx
import pytest

from videogen_mcp.config.settings import get_settings
from videogen_mcp.services import bfl_video as bv

MP4 = b"\x00\x00\x00\x18ftypmp42-stub-flux"


def _reset_settings(monkeypatch, **env):
    for key in ("BFL_API_KEY", "BFL_API_URL", "BFL_VIDEO_MODEL", "BFL_MODE", "BFL_RESOLUTION"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _clean_cache():
    yield
    get_settings.cache_clear()


def _install_transport(monkeypatch, handler):
    monkeypatch.setattr(bv, "POLL_SECONDS", 0)
    monkeypatch.setattr(bv, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_flux_registered():
    from videogen_mcp.providers import list_providers

    providers = list_providers()
    assert "flux" in providers["stock"]


def test_flux_is_an_ai_stock_provider():
    from videogen_mcp.models.visual_look import AI_STOCK_PROVIDERS

    assert "flux" in AI_STOCK_PROVIDERS


def test_flux_clip_url_parse():
    url = bv.flux_clip_url("fox on a pier & boats", "16:9")
    assert bv.prompt_from_flux_url(url) == "fox on a pier & boats"
    assert bv.aspect_from_flux_url(url) == "16:9"


@pytest.mark.asyncio
async def test_stock_status_flux_without_key(monkeypatch):
    _reset_settings(monkeypatch, VIDEOGEN_STOCK_PROVIDER="flux")
    from videogen_mcp.services.stock_status import stock_footage_status

    status = await stock_footage_status()
    assert status["active_provider"] == "flux"
    assert status["flux_ready"] is False
    assert status["ready_for_renders"] is False
    assert "BFL_API_KEY" in status["hint"]


@pytest.mark.asyncio
async def test_stock_status_flux_with_key(monkeypatch):
    _reset_settings(monkeypatch, VIDEOGEN_STOCK_PROVIDER="flux", BFL_API_KEY="test-bfl-key")
    from videogen_mcp.services.stock_status import stock_footage_status

    status = await stock_footage_status()
    assert status["flux_ready"] is True
    assert status["ready_for_renders"] is True
    assert status["bfl_configured"] is True
    assert status["google_configured"] is False


@pytest.mark.asyncio
async def test_generate_bfl_clip_submits_polls_and_downloads(tmp_path, monkeypatch):
    _reset_settings(monkeypatch, BFL_API_KEY="secret-key")
    seen: list[httpx.Request] = []
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "POST" and request.url.path == "/v1/flux-3.1-video":
            return httpx.Response(200, json={"id": "t1", "polling_url": "https://api.bfl.ai/poll/t1"})
        if request.url.path == "/poll/t1":
            polls["n"] += 1
            if polls["n"] == 1:
                return httpx.Response(200, json={"status": "Pending"})
            return httpx.Response(200, json={"status": "Ready", "result": {"sample": "https://cdn.example/clip.mp4"}})
        if request.url.path == "/clip.mp4":
            return httpx.Response(200, content=MP4)
        return httpx.Response(404, json={"detail": "unexpected"})

    _install_transport(monkeypatch, handler)
    dest = tmp_path / "clip.mp4"
    out = await bv.generate_bfl_clip("a fox on a pier", "16:9", dest, duration_seconds=7.0)

    assert out == dest
    assert dest.read_bytes() == MP4
    assert polls["n"] == 2
    # the key goes to the BFL API only; the signed sample URL is fetched without it
    api_requests = [r for r in seen if r.url.host == "api.bfl.ai"]
    assert len(api_requests) == 3  # submit + 2 polls
    assert all(r.headers.get("x-key") == "secret-key" for r in api_requests)
    assert not seen[-1].headers.get("x-key")

    submit = json.loads(seen[0].content)
    assert seen[0].url.path == "/v1/flux-3.1-video"
    assert submit == {
        "prompt": "a fox on a pier",
        "mode": "quality",
        "resolution": "hd",
        "aspect_ratio": "16:9",
        "duration": 7,
    }


@pytest.mark.asyncio
async def test_bfl_duration_and_aspect_are_normalised(tmp_path, monkeypatch):
    _reset_settings(monkeypatch, BFL_API_KEY="k")
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={"polling_url": "https://api.bfl.ai/poll/x"})
        if request.url.path == "/poll/x":
            return httpx.Response(200, json={"status": "Ready", "result": {"sample": "https://cdn.example/c.mp4"}})
        return httpx.Response(200, content=MP4)

    _install_transport(monkeypatch, handler)
    await bv.generate_bfl_clip("short", "5:4", tmp_path / "a.mp4", duration_seconds=2.0)
    await bv.generate_bfl_clip("long", "4:3", tmp_path / "b.mp4", duration_seconds=99.0)

    assert bodies[0]["duration"] == 5 and bodies[0]["aspect_ratio"] == "9:16"
    assert bodies[1]["duration"] == 20 and bodies[1]["aspect_ratio"] == "4:3"


@pytest.mark.asyncio
async def test_bfl_moderated_status_is_a_clear_error(tmp_path, monkeypatch):
    _reset_settings(monkeypatch, BFL_API_KEY="k")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"polling_url": "https://api.bfl.ai/poll/m"})
        return httpx.Response(200, json={"status": "Content Moderated"})

    _install_transport(monkeypatch, handler)
    with pytest.raises(RuntimeError, match="Content Moderated"):
        await bv.generate_bfl_clip("x", "16:9", tmp_path / "x.mp4")


@pytest.mark.asyncio
async def test_bfl_without_key_names_the_variable(tmp_path, monkeypatch):
    _reset_settings(monkeypatch)
    with pytest.raises(RuntimeError, match="BFL_API_KEY"):
        await bv.generate_bfl_clip("x", "16:9", tmp_path / "x.mp4")


@pytest.mark.asyncio
async def test_flux_provider_search_and_download(tmp_path, monkeypatch):
    _reset_settings(monkeypatch, BFL_API_KEY="k", VIDEOGEN_CLIP_DURATION="6")
    from videogen_mcp.providers import get_stock

    provider = get_stock("flux")
    clips = await provider.search("fox on a pier", count=2, aspect="16:9")
    assert len(clips) == 2
    assert clips[0].url.startswith("flux://generate?prompt=")
    assert clips[0].duration == 6.0
    assert bv.prompt_from_flux_url(clips[0].url) == "fox on a pier"
    assert bv.aspect_from_flux_url(clips[0].url) == "16:9"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"polling_url": "https://api.bfl.ai/poll/p"})
        if request.url.path == "/poll/p":
            return httpx.Response(200, json={"status": "Ready", "result": {"sample": "https://cdn.example/p.mp4"}})
        return httpx.Response(200, content=MP4)

    _install_transport(monkeypatch, handler)
    out = await provider.download(clips[0], tmp_path / "clip.mp4")
    assert Path(out).read_bytes() == MP4
