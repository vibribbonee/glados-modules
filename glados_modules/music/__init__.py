"""Music by voice, through Music Assistant: no scripts, any home that has it.

"Play some music", "something chill", "play my favourites", "put the last station
back on", "play some jazz", "play Get Lucky by Daft Punk". It plays on the Music
Assistant speaker in the room you're in (or the one you name), and:

- a song or artist keeps going with similar music (Music Assistant's radio mode),
  so "play something like Daft Punk" never stops after one track;
- "some music" with nothing named: one of your favourites, then similar music;
- favourites: your favourite tracks, shuffled;
- a genre or mood: a playlist for it (your own first), else a radio station;
- the last station or playlist: the most recently played one.

Offered only when Music Assistant is set up.
"""

from __future__ import annotations

import random
import re
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

DOMAIN_MA = "music_assistant"
EVERYWHERE = re.compile(r"^(everywhere|all( the)? speakers|the whole house|whole house|all rooms|overal)$", re.I)
KINDS = ["something", "song", "artist", "album", "playlist", "genre", "station",
         "favourites", "recent"]


def ma_entry(hass: HomeAssistant) -> str | None:
    """The loaded Music Assistant config entry, if any."""
    for entry in hass.config_entries.async_entries(DOMAIN_MA):
        if entry.state is ConfigEntryState.LOADED:
            return entry.entry_id
    return None


def ma_players(hass: HomeAssistant) -> list[str]:
    from custom_components.glados.addon import module_settings
    picked = [e for e in module_settings(hass, "music").get("players") or [] if isinstance(e, str)]
    if picked:
        return picked
    reg = er.async_get(hass)
    return sorted(e.entity_id for e in reg.entities.values()
                  if e.platform == DOMAIN_MA and e.domain == "media_player"
                  and not e.disabled_by and (s := hass.states.get(e.entity_id))
                  and s.state not in ("unavailable", "unknown"))


def pick_player(hass: HomeAssistant, area: str | None, wanted: str = "") -> str | None:
    """The Music Assistant speaker to play on: the named one, else the one in the room
    (the one already playing first), else the only one there is."""
    from custom_components.glados.audio import plain_name
    from custom_components.glados.tools_more import player_area

    players = ma_players(hass)
    if EVERYWHERE.match(wanted.strip()):
        # The biggest group: Music Assistant's party or a speaker group of the house.
        groups = sorted((e for e in players if _is_group(hass, e)),
                        key=lambda e: -len(hass.states.get(e).attributes.get("group_members") or []))
        return groups[0] if groups else None
    wanted = plain_name(wanted).lower()
    if wanted:
        named = [e for e in players if wanted in hass.states.get(e).name.lower() or wanted in e]
        return named[0] if named else None
    here = [e for e in players if area and player_area(hass, e) == area]
    # A group of several speakers is not "the speaker in this room".
    here = [e for e in here if not _is_group(hass, e)] or here
    here.sort(key=lambda e: hass.states.get(e).state != "playing")
    if here:
        return here[0]
    singles = [e for e in players if not _is_group(hass, e)]
    return singles[0] if len(singles) == 1 else None


def _is_group(hass: HomeAssistant, entity_id: str) -> bool:
    members = hass.states.get(entity_id).attributes.get("group_members") or []
    return len([m for m in members if m != entity_id]) > 0


async def _call(hass: HomeAssistant, service: str, data: dict[str, Any]) -> dict[str, Any]:
    return await hass.services.async_call(DOMAIN_MA, service, data, blocking=True,
                                          return_response=True) or {}


async def library(hass: HomeAssistant, entry: str, media_type: str, **query: Any) -> list[dict]:
    reply = await _call(hass, "get_library", {"config_entry_id": entry, "media_type": media_type,
                                              **query})
    return list(reply.get("items") or [])


async def search(hass: HomeAssistant, entry: str, name: str, types: list[str],
                 artist: str = "", limit: int = 5) -> dict[str, list[dict]]:
    data: dict[str, Any] = {"config_entry_id": entry, "name": name, "media_type": types,
                            "limit": limit}
    if artist:
        data["artist"] = artist
    return await _call(hass, "search", data)


def _first(found: dict[str, list[dict]], *keys: str) -> dict | None:
    """The best match: in your library or a favourite first, then the first found."""
    items = [i for k in keys for i in (found.get(k) or [])]
    mine = [i for i in items if i.get("favorite") or str(i.get("uri", "")).startswith("library://")]
    return (mine or items or [None])[0]


async def choose(hass: HomeAssistant, entry: str, kind: str, what: str,
                 artist: str) -> tuple[list[str], str, str | None, bool] | None:
    """(uris, what it is called, media type, radio mode) or None when nothing fits."""
    if kind == "favourites" or (kind == "something" and not what):
        tracks = await library(hass, entry, "track", favorite=True, order_by="random", limit=50)
        if tracks and kind == "favourites":
            return [t["uri"] for t in tracks], "your favourites", "track", False
        if tracks:
            seed = random.choice(tracks)
            return [seed["uri"]], f"{seed['name']}, then more like it", "track", True
        kind = "recent"
    if kind == "recent" or (kind == "station" and not what):
        for media_type in (("radio", "playlist") if kind == "station" else ("playlist", "radio")):
            items = await library(hass, entry, media_type, order_by="last_played_desc", limit=1)
            if items:
                return [items[0]["uri"]], items[0]["name"], media_type, False
        return None
    if kind == "song" or (kind == "something" and artist):
        found = await search(hass, entry, what, ["track"], artist)
        if item := _first(found, "tracks"):
            return [item["uri"]], item["name"], "track", True
        return None
    if kind == "artist":
        found = await search(hass, entry, what, ["artist"])
        if item := _first(found, "artists"):
            return [item["uri"]], item["name"], "artist", True
        return None
    if kind == "album":
        found = await search(hass, entry, what, ["album"], artist)
        if item := _first(found, "albums"):
            return [item["uri"]], item["name"], "album", False
        return None
    if kind == "station":
        found = await search(hass, entry, what, ["radio"])
        if item := _first(found, "radio"):
            return [item["uri"]], item["name"], "radio", False
        return None
    # A playlist, a genre or a mood ("something"): a playlist first, else a station.
    found = await search(hass, entry, what, ["playlist", "radio"])
    if item := _first(found, "playlists") or _first(found, "radio"):
        return [item["uri"]], item["name"], item.get("media_type"), False
    if kind == "something":  # a free description: try it as an artist or song
        found = await search(hass, entry, what, ["artist", "track"])
        if item := _first(found, "artists", "tracks"):
            return [item["uri"]], item["name"], item.get("media_type"), True
    return None


def _tool():
    import probatio as p

    from homeassistant.helpers import llm

    from custom_components.glados.llm_api import GladosTool, _error, _here, _who
    from custom_components.glados.people import person_area

    class PlayMusic(GladosTool):
        name = "play_music"
        title = "Play music"
        description = (
            "Start music through Music Assistant, in the room the request came from. "
            "kind: something (any music, a mood, or your own recommendation: then put "
            "the artist or song you pick in what, with artist), song, artist, album, "
            "playlist, genre, station (radio), favourites (their favourite tracks), recent "
            "(the last playlist or station they played). 'Play some music' is something with "
            "what empty. 'Recommend something' or 'play something chill': pick a fitting "
            "artist or song yourself. Songs and artists keep going with similar music. "
            "device only when they name a speaker; 'everywhere' for the whole house. Say what "
            "started, in a few words."
        )
        parameters = p.Schema({
            p.Optional("kind", default="something"): p.In(KINDS),
            p.Optional("what", description="The song, artist, album, playlist, genre, "
                                           "station or mood, as said."): str,
            p.Optional("artist", description="For a song or album, who it is by."): str,
            p.Optional("device", description="Only when they name a speaker."): str,
        })

        async def run(self, hass, args, llm_context):
            entry = ma_entry(hass)
            if entry is None:
                return _error("Music Assistant is not running.")
            person = _who(hass, llm_context, "")
            area = _here(hass, llm_context) or (person_area(hass, person) if person else None)
            player = pick_player(hass, area, str(args.get("device") or ""))
            if player is None:
                return _error("No Music Assistant speaker in this room; ask which speaker.")
            kind, what = args["kind"], str(args.get("what") or "").strip()
            artist = str(args.get("artist") or "").strip()
            choice = await choose(hass, entry, kind, what, artist)
            if choice is None:
                return _error(f"Found nothing for {what or kind}.")
            uris, name, media_type, radio = choice
            data: dict[str, Any] = {"entity_id": player, "media_id": uris, "enqueue": "replace"}
            if media_type:
                data["media_type"] = media_type
            from custom_components.glados.addon import module_settings
            if radio and module_settings(hass, "music").get("keep_going", True):
                data["radio_mode"] = True
            await hass.services.async_call(DOMAIN_MA, "play_media", data, blocking=True,
                                           context=llm_context.context)
            return llm.ToolResult(data={"playing": name, "on": hass.states.get(player).name})

    return PlayMusic


def available(hass: HomeAssistant) -> bool:
    return ma_entry(hass) is not None


def addon(hass: HomeAssistant):
    from custom_components.glados.addon import Addon
    return Addon(domain="music", name="Music", tools=lambda data: [_tool()(data)],
                 prompt=lambda hass: "To play music, use play_music.")
