"""Music through Music Assistant: some music, favourites, the last station, a genre, a song."""

from __future__ import annotations

from pathlib import Path

from homeassistant.core import SupportsResponse
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_mock_service

from .conftest import Home
from .test_tools_more import _api, _call

FAV = [{"media_type": "track", "uri": "library://track/1", "name": "Something About Us", "favorite": True},
       {"media_type": "track", "uri": "library://track/2", "name": "Get Lucky", "favorite": True}]


async def _music(home: Home, favourites=FAV, found=None, monkeypatch=None):
    import shutil
    import tempfile
    from homeassistant.config_entries import ConfigEntryState
    hass = home.hass
    config = Path(tempfile.mkdtemp())
    hass.config.config_dir = str(config)
    shutil.copytree(Path(__file__).resolve().parent.parent / "glados_modules" / "music",
                    config / "glados_modules" / "music")
    # Music Assistant "loaded", without loading the real integration (not installed here).
    from types import SimpleNamespace
    entries = hass.config_entries.async_entries
    monkeypatch.setattr(hass.config_entries, "async_entries", lambda domain=None, *a, **k: (
        [SimpleNamespace(state=ConfigEntryState.LOADED, entry_id="ma", domain="music_assistant")]
        if domain == "music_assistant" else entries(domain, *a, **k)))
    reg = er.async_get(hass)
    reg.async_get_or_create("media_player", "music_assistant", "xiaomi", suggested_object_id="xiaomi_ma")
    hass.states.async_set("media_player.xiaomi_ma", "idle", {"friendly_name": "Xiaomi Speaker"})
    home.entity("media_player.xiaomi_cast", "idle", area=home.bedroom, friendly_name="Xiaomi Speaker")
    reg.async_get_or_create("media_player", "music_assistant", "office", suggested_object_id="office_ma")
    reg.async_update_entity("media_player.office_ma", area_id=home.office)
    hass.states.async_set("media_player.office_ma", "idle", {"friendly_name": "Office"})

    def library(call):
        if call.data["media_type"] == "track" and call.data.get("favorite"):
            return {"items": favourites}
        if call.data["media_type"] == "radio":
            return {"items": [{"media_type": "radio", "uri": "library://radio/25",
                               "name": "SomaFM Groove Salad"}]}
        return {"items": []}

    async def _library(call):
        return library(call)

    hass.services.async_register("music_assistant", "get_library", _library,
                                 supports_response=SupportsResponse.ONLY)
    async_mock_service(hass, "music_assistant", "search", supports_response=SupportsResponse.ONLY,
                       response=found or {})
    played = async_mock_service(hass, "music_assistant", "play_media")
    return played


async def test_some_music_in_your_room(home: Home, monkeypatch) -> None:
    played = await _music(home, monkeypatch=monkeypatch)
    api = await _api(home)
    assert "play_music" in {t.name for t in api.tools}
    result = await _call(api, "play_music")
    call = played[-1].data
    assert call["entity_id"] == "media_player.xiaomi_ma"  # the bedroom's speaker, via its Cast twin
    assert call["radio_mode"] and call["media_id"][0].startswith("library://track/")
    assert "more like it" in result.data["playing"] and result.data["on"] == "Xiaomi Speaker"


async def test_favourites_and_the_last_station(home: Home, monkeypatch) -> None:
    played = await _music(home, monkeypatch=monkeypatch)
    api = await _api(home)
    await _call(api, "play_music", kind="favourites")
    assert played[-1].data["media_id"] == ["library://track/1", "library://track/2"]
    assert "radio_mode" not in played[-1].data
    result = await _call(api, "play_music", kind="station")
    assert played[-1].data["media_id"] == ["library://radio/25"]
    assert result.data["playing"] == "SomaFM Groove Salad"


async def test_a_genre_and_a_song(home: Home, monkeypatch) -> None:
    found = {"playlists": [{"media_type": "playlist", "uri": "spotify://playlist/x", "name": "Jazz Classics"},
                           {"media_type": "playlist", "uri": "library://playlist/14", "name": "My Jazz",
                            "favorite": True}],
             "tracks": [{"media_type": "track", "uri": "library://track/2", "name": "Get Lucky"}]}
    played = await _music(home, found=found, monkeypatch=monkeypatch)
    api = await _api(home)
    await _call(api, "play_music", kind="genre", what="jazz")
    assert played[-1].data["media_id"] == ["library://playlist/14"]  # your own first
    await _call(api, "play_music", kind="song", what="Get Lucky", artist="Daft Punk")
    assert played[-1].data["media_id"] == ["library://track/2"] and played[-1].data["radio_mode"]


async def test_no_music_assistant_no_tool(home: Home) -> None:
    api = await _api(home)
    assert "play_music" not in {t.name for t in api.tools}
