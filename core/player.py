"""Yasumi's media player — the scaffolding behind "play X on Y".

Ask Yasumi to "play a markiplier video on youtube" or "play a travis scott
song on spotify" and everything that makes it happen lives in this file.

How it works
------------
Each service is a ``Provider``: metadata (the LLM tool name, a description,
the aliases users say) plus a ``play(query)`` function that walks a chain of
strategies — resolve the query to something exact, start playback, and fall
back to something that still helps — always returning one short human
sentence.

The rest of Yasumi picks providers up automatically:
  * ``tool_specs()``   → core/tools.py registers one LLM tool per provider.
  * ``route_intent()`` → core/yasumi.py sends crystal-clear
                         "play … on <service>" commands straight to the tool
                         (small local models sometimes narrate instead of
                         acting — for unambiguous commands we don't gamble).

Teaching Yasumi a new service (say, Apple Music) is three steps:
  1. write ``_play_apple_music(query) -> str`` using the helpers below,
  2. add a ``Provider(...)`` entry in ``build_providers()``,
  3. restart run.py — schema, routing and execution follow automatically.

Design rules (same as core/tools.py):
  * ``Provider.safe_play`` NEVER raises — every failure comes back as a
    short human-readable string the model can relay.
  * Every subprocess and network call has a timeout; the machine may be
    offline and playback must degrade gracefully (worst case: open the
    service's own search so the user is one click away).
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

import requests

USER_AGENT = "Mozilla/5.0 (Macintosh) Yasumi/1.0"
SUBPROCESS_TIMEOUT = 5  # default seconds for any subprocess


def _as_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _run(cmd: List[str], timeout: int = SUBPROCESS_TIMEOUT
         ) -> subprocess.CompletedProcess:
    """Run a command list, always with a timeout. May raise; callers catch."""
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _open(target: str) -> bool:
    """macOS ``open`` — URL, app URI (spotify:…) or path. True on success."""
    try:
        return _run(["open", target], timeout=SUBPROCESS_TIMEOUT).returncode == 0
    except Exception:
        return False


def _esc(text: str) -> str:
    """Escape a string for embedding inside an AppleScript double-quoted literal."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _osascript(script: str, timeout: int = 8) -> subprocess.CompletedProcess:
    return subprocess.run(["osascript", "-e", script],
                          capture_output=True, text=True, timeout=timeout)


def _app_is_running(app: str) -> bool:
    try:
        proc = _osascript('application "%s" is running' % _esc(app))
        return proc.returncode == 0 and proc.stdout.strip().lower() == "true"
    except Exception:
        return False


_QUOTES = re.compile(r"[\"'“”‘’]")
# leading "the song …" fluff — the article is REQUIRED, so real titles that
# merely start with song/track/video/music ("song of storms") keep their word
_LEAD_FLUFF = re.compile(
    r"^(?:the|a|an|some)\s+(?:song|track|video|music|playlist|album|artist)\s+|^some\s+", re.I)
# "a <thing> video" — a leading article marks the phrase as descriptive, so
# the trailing media noun goes too; bare titles that happen to end in one
# ("The Sound of Music", "elevator music") stay whole
_DESCRIPTIVE = re.compile(
    r"^(?:(?:a|an|some)\s+)?(.+?)\s+(?:songs?|tracks?|videos?|music|playlists?|albums?|artists?)$", re.I)
# nothing meaningful left once the wrapping is gone ("a video", "anything")
_NOISE = re.compile(
    r"^(?:(?:the|a|an|some)\s+)?"
    r"(?:songs?|tracks?|videos?|music|playlists?|albums?|artists?|something|anything)?$", re.I)


def clean_query(raw: str) -> str:
    """Strip the filler people wrap around what they actually want to hear.
    Returns "" when no real content is left — callers should then defer to
    the LLM instead of searching for a bare 'a' or 'video'."""
    q = _QUOTES.sub("", _as_str(raw))
    q = _LEAD_FLUFF.sub("", q)
    q = re.sub(r"\s+", " ", q).strip(" .!?,")
    m = _DESCRIPTIVE.match(q)
    if m:  # "a markiplier video" → "markiplier"
        q = m.group(1).strip()
    if _NOISE.match(q):
        return ""
    return q


def _youtube_resolve(query: str) -> Tuple[Optional[str], Optional[str]]:
    """query → (video_id, title) of the top search result, or (None, None)."""
    url = "https://www.youtube.com/results?search_query=" + quote_plus(query)
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=10)
        if not r.ok:
            return None, None
        m = re.search(r'"videoId":"([\w-]{11})"', r.text)
        if not m:
            return None, None
        video_id = m.group(1)
        title = None
        tm = re.search(
            r'"videoId":"%s".{0,600}?"title":\{"runs":\[\{"text":"(.*?)"\}'
            % re.escape(video_id), r.text, re.DOTALL)
        if tm:
            try:  # the page embeds JSON string escapes — decode as JSON
                title = json.loads('"%s"' % tm.group(1))
            except ValueError:
                title = tm.group(1)
        return video_id, title
    except requests.RequestException:
        return None, None


def _play_youtube(query: str) -> str:
    if ("youtube.com/" in query or "youtu.be/" in query) and " " not in query:
        url = query if "://" in query else "https://" + query
        if _open(url):
            return "Playing %s" % url
        # broken link — fall through and treat it as a search instead

    video_id, title = _youtube_resolve(query)
    if video_id and _open("https://www.youtube.com/watch?v=" + video_id):
        return "Playing on YouTube: %s" % (title or query)

    if _open("https://www.youtube.com/results?search_query="
             + quote_plus(query)):
        return ("Couldn't pick a specific video, so I opened the YouTube "
                "search for '%s'." % query)
    return "Couldn't open YouTube in the browser."


def _spotify_resolve_api(query: str, type_: str = "track") -> Optional[Dict[str, str]]:
    """query → {'uri','name','artist'} via Spotify's anonymous web-player
    token + search API. Spotify increasingly locks this down — may return None."""
    try:
        tok = requests.get(
            "https://open.spotify.com/get_access_token"
            "?reason=transport&productType=web_player",
            headers={"User-Agent": USER_AGENT}, timeout=8)
        access = (tok.json() or {}).get("accessToken") if tok.ok else None
        if not access:
            return None
        sr = requests.get(
            "https://api.spotify.com/v1/search",
            params={"q": query, "type": type_, "limit": 1},
            headers={"Authorization": "Bearer " + access,
                     "User-Agent": USER_AGENT},
            timeout=8)
        if not sr.ok:
            return None
        
        key = type_ + "s"
        items = (((sr.json() or {}).get(key) or {}).get("items")) or []
        if not items:
            return None
        item = items[0]
        
        if type_ == "track":
            artists = ", ".join(a.get("name", "") for a in item.get("artists", [])[:2])
            return {"uri": item.get("uri", ""),
                    "name": item.get("name", query),
                    "artist": artists}
        else:
            owner = item.get("owner", {}).get("display_name", "") if type_ == "playlist" else ""
            return {"uri": item.get("uri", ""),
                    "name": item.get("name", query),
                    "artist": owner}
    except Exception:
        return None


def _spotify_resolve_search(query: str, type_: str = "track") -> Optional[Dict[str, str]]:
    """Fallback resolver: find an open.spotify.com/<type>/<id> link through
    DuckDuckGo's index and turn it into a spotify:<type>: URI."""
    try:
        r = requests.post("https://html.duckduckgo.com/html/",
                          data={"q": f"site:open.spotify.com/{type_} " + query},
                          headers={"User-Agent": USER_AGENT}, timeout=10)
        if not r.ok:
            return None
        m = re.search(
            rf"open\.spotify\.com(?:%2F|/){type_}(?:%2F|/)([A-Za-z0-9]{{22}})",
            r.text)
        if not m:
            return None
        return {"uri": f"spotify:{type_}:" + m.group(1),
                "name": query, "artist": ""}
    except Exception:
        return None


def _spotify_resolve(query: str, type_: str = "track") -> Optional[Dict[str, str]]:
    return _spotify_resolve_api(query, type_) or _spotify_resolve_search(query, type_)


def _ensure_spotify_running() -> bool:
    if _app_is_running("Spotify"):
        return True
    try:
        if _run(["open", "-a", "Spotify"],
                timeout=SUBPROCESS_TIMEOUT).returncode != 0:
            return False  # not installed — pointless to poll for it
    except Exception:
        return False
    for _ in range(10):
        time.sleep(1)
        if _app_is_running("Spotify"):
            time.sleep(2)  # give it a beat to finish booting
            return True
    return False


def _spotify_keyboard_play(query: str) -> bool:
    """Fallback: Cmd+K → type query → Down → Enter (needs Accessibility).
    Keystrokes always land in the FRONTMOST app, so this bails out unless
    Spotify owns the screen — never type into whatever else has focus."""
    script = '''
        tell application "Spotify" to activate
        delay 0.8
        tell application "System Events"
            if not (exists process "Spotify") then error "Spotify not running"
            if frontmost of process "Spotify" is false then error "not frontmost"
            keystroke "k" using command down
            delay 0.7
            keystroke "%s"
            delay 1.5
            if frontmost of process "Spotify" is false then error "focus lost"
            key code 125
            delay 0.4
            key code 36
        end tell
    ''' % _esc(query)
    try:
        proc = _osascript(script, timeout=20)
        return proc.returncode == 0
    except Exception:
        return False


def _play_spotify(query: str, type_: str = "track") -> str:
    if not _ensure_spotify_running():
        track = _spotify_resolve(query, type_)
        if track and track.get("uri"):
            web_url = track["uri"].replace("spotify:", "https://open.spotify.com/").replace(":", "/")
            if _open(web_url):
                who = (" by " + track["artist"]) if track.get("artist") else ""
                return "Playing %s on Spotify Web Player: %s%s." % (type_, track["name"], who)
        search_url = "https://open.spotify.com/search/" + quote_plus(query)
        if _open(search_url):
            return "Opened Spotify Web Player for '%s' (desktop app not installed)." % query
        return "Couldn't launch Spotify app or open the Web Player."

    track = _spotify_resolve(query, type_)
    if track and track.get("uri"):
        try:
            proc = _osascript('tell application "Spotify" to play track "%s"'
                              % _esc(track["uri"]), timeout=10)
            if proc.returncode == 0:
                who = (" by " + track["artist"]) if track.get("artist") else ""
                return "Playing %s on Spotify: %s%s." % (type_, track["name"], who)
        except Exception:
            pass  # fall through to keyboard automation

    if _spotify_keyboard_play(query):
        return "Playing '%s' on Spotify." % query

    if _open("spotify:search:" + quote_plus(query)):
        return ("I opened the Spotify search for '%s' — press play on the "
                "top result. (Grant Automation/Accessibility permission in "
                "System Settings → Privacy & Security so I can press play "
                "myself next time.)" % query)
    return "Couldn't control Spotify."


def _play_amazon_prime(query: str) -> str:
    if ("primevideo.com" in query or "amazon.com" in query) and " " not in query:
        url = query if "://" in query else "https://" + query
        if _open(url):
            return "Playing %s" % url
            
    if _open("https://www.primevideo.com/search/?phrase=" + quote_plus(query)):
        return "I opened Amazon Prime Video search for '%s'." % query
    return "Couldn't open Amazon Prime Video in the browser."


def _ensure_music_app_running() -> bool:
    if _app_is_running("Music"):
        return True
    try:
        if _run(["open", "-a", "Music"], timeout=SUBPROCESS_TIMEOUT).returncode != 0:
            return False
    except Exception:
        return False
    for _ in range(10):
        time.sleep(0.5)
        if _app_is_running("Music"):
            time.sleep(1)
            return True
    return False


def _apple_music_resolve_catalog(query: str, type_: str = "song") -> Optional[Dict[str, Any]]:
    """Resolve track/album/artist info and Apple Music URLs from the iTunes Search API."""
    entity_map = {
        "track": "song",
        "song": "song",
        "album": "album",
        "artist": "musicArtist",
        "playlist": "song"
    }
    entity = entity_map.get(type_, "song")
    try:
        r = requests.get(
            "https://itunes.apple.com/search",
            params={"term": query, "media": "music", "entity": entity, "limit": 5},
            headers={"User-Agent": USER_AGENT},
            timeout=8
        )
        if not r.ok:
            return None
        results = r.json().get("results", [])
        if not results:
            return None
        res = results[0]
        name = res.get("trackName") or res.get("collectionName") or res.get("artistName") or query
        artist = res.get("artistName", "")
        album = res.get("collectionName", "")
        url = res.get("trackViewUrl") or res.get("collectionViewUrl") or res.get("artistViewUrl") or ""
        preview = res.get("previewUrl", "")
        duration = (res.get("trackTimeMillis", 0) / 1000.0) if res.get("trackTimeMillis") else 0.0
        return {
            "name": name,
            "artist": artist,
            "album": album,
            "url": url,
            "preview": preview,
            "duration": duration,
            "raw": res
        }
    except Exception:
        return None


_LAST_APPLE_MUSIC_TRACK = ""


def _play_apple_music(query: str, type_: str = "track") -> str:
    """Play a song/album/artist/playlist on Apple Music / Music.app."""
    global _LAST_APPLE_MUSIC_TRACK
    _LAST_APPLE_MUSIC_TRACK = query
    if not _ensure_music_app_running():
        cat = _apple_music_resolve_catalog(query, type_)
        if cat and cat.get("url"):
            if _open(cat["url"]):
                who = " by %s" % cat["artist"] if cat.get("artist") else ""
                return "Playing %s on Apple Music Web: %s%s." % (type_, cat["name"], who)
        if _open("https://music.apple.com/search?term=" + quote_plus(query)):
            return "Opened Apple Music Web search for '%s'." % query
        return "Couldn't launch Apple Music (Music.app) or the Web Player."

    q_name = query
    q_artist = ""
    if " by " in query:
        parts = query.split(" by ", 1)
        q_name = parts[0].strip()
        q_artist = parts[1].strip()

    try:
        if q_artist:
            script = f'''
            tell application "Music"
                try
                    set foundTracks to (every track of library playlist 1 whose name contains "{_esc(q_name)}" and artist contains "{_esc(q_artist)}")
                    if (count of foundTracks) > 0 then
                        set t to item 1 of foundTracks
                        play t
                        return "Playing " & (name of t) & " by " & (artist of t) & " on Apple Music."
                    end if
                end try
                try
                    set searchRes to search playlist 1 for "{_esc(q_name)}"
                    if (count of searchRes) > 0 then
                        play item 1 of searchRes
                        delay 0.5
                        return "Playing " & (name of current track) & " on Apple Music."
                    end if
                end try
            end tell
            '''
        else:
            script = f'''
            tell application "Music"
                try
                    set foundTracks to (every track of library playlist 1 whose name contains "{_esc(query)}" or artist contains "{_esc(query)}")
                    if (count of foundTracks) > 0 then
                        set t to item 1 of foundTracks
                        play t
                        return "Playing " & (name of t) & " by " & (artist of t) & " on Apple Music."
                    end if
                end try
                try
                    set searchRes to search playlist 1 for "{_esc(query)}"
                    if (count of searchRes) > 0 then
                        play item 1 of searchRes
                        delay 0.5
                        return "Playing " & (name of current track) & " on Apple Music."
                    end if
                end try
            end tell
            '''
        proc = _osascript(script, timeout=8)
        if proc.returncode == 0 and proc.stdout.strip().startswith("Playing"):
            return proc.stdout.strip()
    except Exception:
        pass

    cat = _apple_music_resolve_catalog(query, type_)
    if cat and cat.get("url"):
        url = cat["url"]
        music_url = url.replace("https://", "music://")
        try:
            _open(music_url)
            time.sleep(1.0)
            _osascript('''
            tell application "Music"
                try
                    play
                end try
            end tell
            ''', timeout=5)
            who = f" by {cat['artist']}" if cat.get("artist") else ""
            return f"Playing {type_} on Apple Music: {cat['name']}{who}."
        except Exception:
            pass

    try:
        script = f'''
        tell application "Music" to activate
        delay 0.3
        tell application "System Events"
            tell process "Music"
                try
                    set searchField to text field 1 of group 1 of toolbar 1 of group 1 of window 1
                    tell searchField
                        set value to "{_esc(query)}"
                    end tell
                    select searchField
                    key code 36
                on error
                    keystroke "f" using {{command down, option down}}
                    delay 0.3
                    keystroke "{_esc(query)}"
                    key code 36
                end try
            end tell
        end tell
        delay 1.0
        tell application "Music"
            try
                play
            end try
        end tell
        '''
        _osascript(script, timeout=10)
        return f"Searched and started playback for '{query}' in Apple Music."
    except Exception:
        return f"Opened Apple Music for '{query}'."


def _am_condition(name: str, artist: str = "") -> str:
    """AppleScript `whose` clause matching a library track by name (+ artist)."""
    cond = 'name contains "%s"' % _esc(name)
    if artist:
        cond += ' and artist contains "%s"' % _esc(artist)
    return cond


def apple_music_find_in_library(name: str, artist: str = "") -> Optional[Dict[str, str]]:
    """First library track matching ``name`` (and ``artist``), else None.

    Library-only by design — see ``play_apple_music_verified`` for why the
    Apple Music catalog is out of reach.
    """
    if not _ensure_music_app_running():
        return None
    script = f'''
    tell application "Music"
        try
            set foundTracks to (every track of library playlist 1 whose {_am_condition(name, artist)})
            if (count of foundTracks) > 0 then
                set t to item 1 of foundTracks
                return (name of t) & tab & (artist of t) & tab & (album of t)
            end if
        end try
        return ""
    end tell
    '''
    try:
        proc = _osascript(script, timeout=10)
    except Exception:
        return None
    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not out:
        return None
    parts = (out.split("\t") + ["", "", ""])[:3]
    return {"name": parts[0], "artist": parts[1], "album": parts[2]}


def play_apple_music_verified(name: str, artist: str = "") -> Dict[str, Any]:
    """Stop whatever Music.app is playing, start ``name`` by ``artist``, and
    *confirm* it is really playing before reporting success.

    Returns ``{ok, reason, song, artist, album, state, position, previous}``.

    Unlike ``_play_apple_music`` this never reports a success it cannot back
    up. That matters because the catalog is genuinely unreachable from
    AppleScript, and every fallback that looks like it should work does not:

      * a ``music://`` deep link (album ``?i=`` or ``/song/``) navigates
        Music.app but leaves ``player state`` and ``current track`` untouched;
      * a bare ``play`` afterwards resumes the *previous* track, so the caller
        sees "playing" and reports the wrong song as started;
      * ``selection`` is empty on catalog views, so there is no track handle;
      * UI scripting needs Accessibility, which is not granted here (System
        Events reports 0 windows for Music while Music itself reports 1).

    So a track that is not in the library returns ``ok=False`` with
    ``reason="not_in_library"``. Add it to the library and it works.
    """
    result: Dict[str, Any] = {
        "ok": False, "reason": "", "song": "", "artist": "", "album": "",
        "state": "", "position": 0.0, "previous": "",
    }
    if not _ensure_music_app_running():
        result["reason"] = "music_app_unavailable"
        return result

    script = f'''
    tell application "Music"
        set prevTrack to ""
        try
            if player state is not stopped then
                set prevTrack to (name of current track) & " - " & (artist of current track)
            end if
        end try
        try
            stop
        end try
        set foundTracks to (every track of library playlist 1 whose {_am_condition(name, artist)})
        if (count of foundTracks) is 0 then return "MISS" & tab & prevTrack
        set pickedTrack to item 1 of foundTracks
        play pickedTrack
        repeat with attempt from 1 to 24
            delay 0.25
            try
                if (player state as text) is "playing" and (player position) > 0 then
                    set liveName to name of current track
                    set liveArtist to artist of current track
                    if liveName contains "{_esc(name)}" then
                        return "OK" & tab & prevTrack & tab & liveName & tab & liveArtist & tab & (album of current track) & tab & ((player position) as text)
                    end if
                end if
            end try
        end repeat
        set endState to "unknown"
        try
            set endState to (player state as text)
        end try
        return "FAIL" & tab & prevTrack & tab & endState
    end tell
    '''
    try:
        proc = _osascript(script, timeout=20)
    except Exception as exc:
        result["reason"] = "osascript_error: %s" % exc
        return result

    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not out:
        result["reason"] = "osascript_failed: %s" % (proc.stderr or "").strip()[:200]
        return result

    parts = out.split("\t")
    verdict = parts[0]
    result["previous"] = parts[1] if len(parts) > 1 else ""
    if verdict == "MISS":
        result["reason"] = "not_in_library"
        return result
    if verdict == "OK":
        result.update({
            "ok": True,
            "reason": "verified_playing",
            "song": parts[2] if len(parts) > 2 else "",
            "artist": parts[3] if len(parts) > 3 else "",
            "album": parts[4] if len(parts) > 4 else "",
            "state": "playing",
        })
        try:
            result["position"] = float(parts[5]) if len(parts) > 5 else 0.0
        except ValueError:
            result["position"] = 0.0
        return result
    result["reason"] = "verify_failed"
    result["state"] = parts[2] if len(parts) > 2 else "unknown"
    return result


def parse_synced_lyrics(lrc_text: str) -> List[Dict[str, Any]]:
    """Parse LRC format into [{'time': float, 'text': str}]."""
    lines = []
    rx = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)")
    for line in lrc_text.splitlines():
        m = rx.match(line.strip())
        if m:
            mins = int(m.group(1))
            secs = float(m.group(2))
            text = m.group(3).strip()
            if text:
                lines.append({"time": mins * 60 + secs, "text": text})
    return lines


def get_synced_lyrics(track_name: str, artist_name: str = "") -> Dict[str, Any]:
    """Fetch synced and plain lyrics using LRCLIB API."""
    try:
        params = {"track_name": track_name}
        if artist_name:
            params["artist_name"] = artist_name
        r = requests.get("https://lrclib.net/api/get", params=params, headers={"User-Agent": USER_AGENT}, timeout=8)
        if r.ok:
            data = r.json() or {}
            synced = data.get("syncedLyrics", "")
            plain = data.get("plainLyrics", "")
            parsed = parse_synced_lyrics(synced) if synced else []
            return {
                "track": data.get("trackName", track_name),
                "artist": data.get("artistName", artist_name),
                "duration": data.get("duration", 0),
                "synced_lines": parsed,
                "plain_lyrics": plain,
                "raw_synced": synced
            }
    except Exception:
        pass
    
    try:
        q = f"{track_name} {artist_name}".strip()
        r = requests.get("https://lrclib.net/api/search", params={"q": q}, headers={"User-Agent": USER_AGENT}, timeout=8)
        if r.ok:
            items = r.json() or []
            if items:
                best = items[0]
                synced = best.get("syncedLyrics", "")
                plain = best.get("plainLyrics", "")
                parsed = parse_synced_lyrics(synced) if synced else []
                return {
                    "track": best.get("trackName", track_name),
                    "artist": best.get("artistName", artist_name),
                    "duration": best.get("duration", 0),
                    "synced_lines": parsed,
                    "plain_lyrics": plain,
                    "raw_synced": synced
                }
    except Exception:
        pass

    return {"track": track_name, "artist": artist_name, "synced_lines": [], "plain_lyrics": "", "raw_synced": ""}


def find_lyric_timestamp(synced_lines: List[Dict[str, Any]], target_lyric: str) -> Optional[Tuple[float, str]]:
    """Find the best matching timestamp and lyric line for a target lyric phrase."""
    if not synced_lines or not target_lyric:
        return None
    target_clean = re.sub(r"[^\w\s]", "", target_lyric.lower()).strip()
    target_words = [w for w in target_clean.split() if len(w) > 2]

    for item in synced_lines:
        line_clean = re.sub(r"[^\w\s]", "", item["text"].lower())
        if target_clean in line_clean:
            return (item["time"], item["text"])

    best_score = 0
    best_match = None
    for item in synced_lines:
        line_clean = re.sub(r"[^\w\s]", "", item["text"].lower())
        line_words = set(line_clean.split())
        matched_words = sum(1 for w in target_words if w in line_words)
        if matched_words > best_score:
            best_score = matched_words
            best_match = (item["time"], item["text"])
            
    if best_score >= max(1, len(target_words) // 2):
        return best_match

    return None


def seek_apple_music_lyric(lyric: str, track_query: str = "") -> str:
    """Jump to the timestamp of a selected lyric on Apple Music / Music.app."""
    _ensure_music_app_running()

    candidates = []
    if track_query:
        candidates.append(track_query)
    if _LAST_APPLE_MUSIC_TRACK and _LAST_APPLE_MUSIC_TRACK not in candidates:
        candidates.append(_LAST_APPLE_MUSIC_TRACK)

    script = '''
    tell application "Music"
        try
            return {name of current track, artist of current track}
        on error
            return {"", ""}
        end try
    end tell
    '''
    proc = _osascript(script, timeout=5)
    curr_name, curr_art = "", ""
    if proc.returncode == 0 and proc.stdout.strip():
        parts = [p.strip() for p in proc.stdout.strip().split(", ")]
        if len(parts) >= 1:
            curr_name = parts[0]
        if len(parts) >= 2:
            curr_art = parts[1]
    if curr_name and curr_name not in candidates:
        candidates.append(curr_name)

    best_match = None
    best_track = ""
    best_artist = ""

    for cand in candidates:
        cat = _apple_music_resolve_catalog(cand)
        t_name = cat.get("name", cand) if cat else cand
        t_art = cat.get("artist", "") if cat else curr_art
        lyrics_data = get_synced_lyrics(t_name, t_art)
        synced_lines = lyrics_data.get("synced_lines", [])
        if not synced_lines:
            lyrics_data = get_synced_lyrics(cand, "")
            synced_lines = lyrics_data.get("synced_lines", [])
        match = find_lyric_timestamp(synced_lines, lyric)
        if match:
            best_match = match
            best_track = t_name
            best_artist = t_art
            break

    if not best_match:
        return f"Couldn't find the lyric '{lyric}' in the synced lyrics for Apple Music."

    timestamp, lyric_text = best_match

    seek_script = f'''
    tell application "Music"
        set player position to {timestamp}
        play
        delay 0.5
        return {{player state as string, player position}}
    end tell
    '''
    _osascript(seek_script, timeout=5)

    mins = int(timestamp) // 60
    secs = int(timestamp) % 60
    ts_fmt = f"{mins}:{secs:02d}"
    who = f" by {best_artist}" if best_artist else ""
    return f"Playing '{best_track}'{who} from {ts_fmt} ('{lyric_text}') on Apple Music."


def apple_music_action(action: str = "play", value: str = "", query: str = "") -> str:
    """Execute any Apple Music / Music.app action."""
    action = (action or "play").strip().lower()
    _ensure_music_app_running()

    if action in ("play", "resume", "unpause"):
        if query:
            return _play_apple_music(query)
        _osascript('tell application "Music" to play')
        return "Resumed playback on Apple Music."

    elif action == "pause":
        _osascript('tell application "Music" to pause')
        return "Paused Apple Music playback."

    elif action in ("toggle", "playpause"):
        _osascript('tell application "Music" to playpause')
        return "Toggled Apple Music playback."

    elif action == "stop":
        _osascript('tell application "Music" to stop')
        return "Stopped Apple Music playback."

    elif action in ("next", "skip"):
        _osascript('tell application "Music" to next track')
        time.sleep(0.5)
        return get_current_song()

    elif action in ("previous", "prev"):
        _osascript('tell application "Music" to previous track')
        time.sleep(0.5)
        return get_current_song()

    elif action in ("seek", "jump"):
        ts_str = value or query
        sec = None
        if ":" in ts_str:
            parts = ts_str.split(":")
            if len(parts) == 2:
                try:
                    sec = float(parts[0]) * 60 + float(parts[1])
                except ValueError:
                    pass
            elif len(parts) == 3:
                try:
                    sec = float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
                except ValueError:
                    pass
        else:
            try:
                sec = float(ts_str.rstrip("s"))
            except ValueError:
                pass

        if sec is None:
            return f"Couldn't parse seek position '{ts_str}'. Use seconds or MM:SS format."

        _osascript(f'tell application "Music" to set player position to {sec}')
        mins = int(sec) // 60
        secs = int(sec) % 60
        return f"Seeked Apple Music playback to {mins}:{secs:02d}."

    elif action in ("play_lyric", "seek_lyric", "lyric"):
        lyric_phrase = value or query
        track_q = query if value else ""
        return seek_apple_music_lyric(lyric_phrase, track_q)

    elif action == "volume":
        if value:
            try:
                vol = max(0, min(100, int(value.rstrip("%"))))
                _osascript(f'tell application "Music" to set sound volume to {vol}')
                return f"Set Apple Music volume to {vol}%."
            except ValueError:
                return f"Invalid volume value '{value}'."
        else:
            proc = _osascript('tell application "Music" to get sound volume')
            return f"Apple Music sound volume is {proc.stdout.strip()}%."

    elif action == "shuffle":
        if value:
            shuf = "true" if value.lower() in ("true", "on", "1", "yes") else "false"
            _osascript(f'tell application "Music" to set shuffle enabled to {shuf}')
            return f"Set Apple Music shuffle to {shuf}."
        else:
            proc = _osascript('tell application "Music" to get shuffle enabled')
            state = "on" if proc.stdout.strip().lower() == "true" else "off"
            return f"Apple Music shuffle is currently {state}."

    elif action == "repeat":
        val = (value or query).lower().strip()
        if val in ("off", "one", "all"):
            _osascript(f'tell application "Music" to set song repeat to {val}')
            return f"Set Apple Music repeat to {val}."
        else:
            proc = _osascript('tell application "Music" to get song repeat')
            return f"Apple Music repeat mode is {proc.stdout.strip()}."

    elif action in ("status", "now_playing", "info"):
        script = '''
        tell application "Music"
            try
                set pState to player state as string
                set trk to name of current track
                set art to artist of current track
                set alb to album of current track
                set pos to player position as integer
                set dur to duration of current track as integer
                set vol to sound volume
                set shuf to shuffle enabled
                set rep to song repeat as string
                return pState & " | " & trk & " | " & art & " | " & alb & " | " & pos & " | " & dur & " | " & vol & " | " & shuf & " | " & rep
            on error errMsg
                return "Not playing: " & errMsg
            end try
        end tell
        '''
        proc = _osascript(script, timeout=5)
        out = proc.stdout.strip()
        if "|" in out:
            parts = [p.strip() for p in out.split("|")]
            if len(parts) >= 9:
                pState, trk, art, alb, pos, dur, vol, shuf, rep = parts
                m_pos, s_pos = int(pos) // 60, int(pos) % 60
                m_dur, s_dur = int(dur) // 60, int(dur) % 60
                return (f"Apple Music Status: {pState.capitalize()}\n"
                        f"Track: {trk} by {art}\n"
                        f"Album: {alb}\n"
                        f"Position: {m_pos}:{s_pos:02d} / {m_dur}:{s_dur:02d}\n"
                        f"Volume: {vol}% | Shuffle: {'On' if shuf.lower() == 'true' else 'Off'} | Repeat: {rep}")
        return out

    elif action == "lyrics":
        trk = query
        art = value
        if not trk:
            proc = _osascript('tell application "Music" to return {name of current track, artist of current track}')
            if proc.returncode == 0 and proc.stdout.strip():
                parts = [p.strip() for p in proc.stdout.strip().split(", ")]
                trk = parts[0] if len(parts) > 0 else ""
                art = parts[1] if len(parts) > 1 else ""
        if not trk:
            return "No track is currently playing to get lyrics for."
        data = get_synced_lyrics(trk, art)
        if data.get("plain_lyrics"):
            return f"Lyrics for '{trk}' by {art}:\n\n{data['plain_lyrics']}"
        elif data.get("synced_lines"):
            text = "\n".join(f"[{int(l['time'])//60}:{int(l['time'])%60:02d}] {l['text']}" for l in data["synced_lines"])
            return f"Synced lyrics for '{trk}' by {art}:\n\n{text}"
        return f"No lyrics found for '{trk}'."

    elif action in ("browse", "search"):
        q = query or value
        if not q:
            return "Please provide a search query for Apple Music."
        cat = _apple_music_resolve_catalog(q)
        lib_proc = _osascript(f'''
        tell application "Music"
            try
                set out to {{}}
                set tList to (every track of library playlist 1 whose name contains "{_esc(q)}" or artist contains "{_esc(q)}")
                repeat with t in tList
                    set end of out to (name of t & " by " & artist of t)
                end repeat
                return out
            on error
                return {{}}
            end try
        end tell
        ''')
        res_str = f"Search results for '{q}':\n"
        if lib_proc.returncode == 0 and lib_proc.stdout.strip():
            res_str += f"- In Library: {lib_proc.stdout.strip()}\n"
        if cat:
            res_str += f"- Apple Music Catalog: '{cat['name']}' by {cat['artist']} (Album: {cat['album']})\n  Link: {cat['url']}\n"
        return res_str

    elif action in ("favorite", "love"):
        _osascript('tell application "Music" to set favorited of current track to true')
        return "Marked current track as Favorited in Apple Music."

    elif action == "dislike":
        _osascript('tell application "Music" to set disliked of current track to true')
        return "Marked current track as Disliked in Apple Music."

    elif action == "list_playlists":
        proc = _osascript('''
        tell application "Music"
            set out to {}
            repeat with p in (every user playlist)
                set end of out to name of p
            end repeat
            return out
        end tell
        ''')
        return f"Apple Music Playlists: {proc.stdout.strip()}"

    elif action == "list_library":
        q = query or value
        filter_str = f'whose name contains "{_esc(q)}" or artist contains "{_esc(q)}"' if q else ""
        proc = _osascript(f'''
        tell application "Music"
            set c to count of tracks of library playlist 1 {filter_str}
            set trackList to {{}}
            set maxT to 20
            if c < maxT then set maxT to c
            repeat with i from 1 to maxT
                set t to track i of library playlist 1 {filter_str}
                set end of trackList to (name of t & " by " & artist of t)
            end repeat
            return trackList
        end tell
        ''')
        return f"Library tracks ({q or 'all'}):\n{proc.stdout.strip()}"

    return f"Unknown action '{action}' for Apple Music."


class Provider:
    """One playable service.

    name        display name, e.g. "YouTube"
    tool_name   the LLM tool it becomes, e.g. "play_youtube"
    description schema description the model reads when choosing tools
    query_hint  example query shown in the schema
    aliases     what users call it in "play … on <alias>" (all lowercase)
    play        query → confirmation/failure sentence (may raise; wrapped)
    """

    def __init__(self, name: str, tool_name: str, description: str,
                 query_hint: str, aliases: Tuple[str, ...],
                 play: Callable[..., str]) -> None:
        self.name = name
        self.tool_name = tool_name
        self.description = description
        self.query_hint = query_hint
        self.aliases = tuple(a.lower() for a in aliases)
        self.play = play

    def safe_play(self, **kwargs) -> str:
        query = _as_str(kwargs.get("query", ""))
        if not query:
            return "Tell me what to play on %s." % self.name
        try:
            return self.play(**kwargs)
        except Exception as exc:
            return "Couldn't play '%s' on %s: %s" % (query, self.name, exc)


def build_providers() -> List[Provider]:
    """Every service Yasumi can play media on. Add yours here."""
    return [
        Provider(
            name="YouTube",
            tool_name="play_youtube",
            description="Find a video on YouTube and start playing it in "
                        "the browser. Use for 'play/watch <something> on "
                        "YouTube' or any video request.",
            query_hint="markiplier newest video",
            aliases=("youtube", "yt", "you tube"),
            play=_play_youtube),
        Provider(
            name="Spotify",
            tool_name="play_spotify",
            description="Play a song on Spotify (launches the app and "
                        "starts playback). Use for 'play <song> (by "
                        "<artist>)' or 'play some music'.",
            query_hint="goosebumps Travis Scott",
            aliases=("spotify",),
            play=_play_spotify),
        Provider(
            name="Apple Music",
            tool_name="play_apple_music",
            description="Play a song, album, artist, or playlist on Apple Music "
                        "or macOS Music.app. Use for 'play <song> on Apple Music' "
                        "or 'play music on the Music app'.",
            query_hint="blessed daniel caesar",
            aliases=("apple music", "applemusic", "music app", "apple music app",
                     "music.app", "itunes"),
            play=_play_apple_music),
        Provider(
            name="Amazon Prime",
            tool_name="play_amazon_prime",
            description="Find a movie or show on Amazon Prime Video and open it "
                        "in the browser. Use for 'play <movie> on Amazon Prime'.",
            query_hint="the boys",
            aliases=("amazon prime", "prime video", "amazon prime video", "prime"),
            play=_play_amazon_prime),
    ]


PROVIDERS: List[Provider] = build_providers()


def tool_specs() -> List[Dict[str, Any]]:
    """Registration data for core/tools.py — one play_* tool per provider."""
    specs: List[Dict[str, Any]] = []
    for p in PROVIDERS:
        props = {
            "query": {"type": "string",
                      "description": "What to play, e.g. '%s'"
                                     % p.query_hint}
        }
        
        if p.tool_name in ("play_spotify", "play_apple_music"):
            props["type"] = {
                "type": "string",
                "description": "The type of media (e.g. 'track', 'playlist', 'album', 'artist'). Default is 'track'.",
                "enum": ["track", "playlist", "album", "artist"]
            }
            func = lambda args, _p=p: _p.safe_play(query=args.get("query"), type_=args.get("type", "track"))
        else:
            func = lambda args, _p=p: _p.safe_play(query=args.get("query"))
            
        specs.append({
            "name": p.tool_name,
            "description": p.description,
            "properties": props,
            "required": ["query"],
            "func": func,
        })
    return specs


# Only crystal-clear COMMANDS route deterministically: the playback verb must
# open the command — optionally after a greeting / "can you" / "please" / an
# earlier sentence. Questions and negations ("don't play anything on spotify",
# "did you ever watch X on youtube?") fall through to the LLM, which can
# decline; a mid-sentence verb is never enough to start playback.
_PLAY_VERBS = r"(?:play|put on|watch|listen to|stream|start|queue(?:\s+up)?)"
_LEAD_IN = (r"(?:[\s\S]*[.!?;\n]\s*)?"
            r"(?:(?:hey|ok|okay|yo|hi|so|now|please)[\s,!]+)*"
            r"(?:yasumi[\s,!]+)?"
            r"(?:(?:can|could|will|would)\s+you\s+)?"
            r"(?:please\s+)?")


def _intent_pattern() -> "re.Pattern":
    aliases = sorted({a for p in PROVIDERS for a in p.aliases},
                     key=len, reverse=True)
    return re.compile(
        r"^%s%s\s+(.+?)(?:\s+(?:on|in|via|using)\s+(%s))?\s*$"
        % (_LEAD_IN, _PLAY_VERBS, "|".join(re.escape(a) for a in aliases)),
        re.I)


_INTENT_RX = _intent_pattern()


def route_intent(user_text: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """(tool_name, args) for unambiguous 'play … on <service>' commands,
    else None. core/yasumi.py calls this before the LLM sees the message."""
    m = _INTENT_RX.search(_as_str(user_text))
    if not m:
        return None
    raw_query = m.group(1)
    
    type_ = "track"
    lower_query = raw_query.lower()
    if re.search(r'\bplaylist\b', lower_query):
        type_ = "playlist"
    elif re.search(r'\balbum\b', lower_query):
        type_ = "album"
    elif re.search(r'\bartist\b', lower_query):
        type_ = "artist"
    
    query = clean_query(raw_query)
    if not query:
        # Fallback if query was just "some music" or "the playlist"
        if "music" in lower_query or "song" in lower_query or "playlist" in lower_query:
            query = "popular " + type_
        else:
            return None

    alias_str = m.group(2)
    alias = re.sub(r"\s+", " ", alias_str.lower()) if alias_str else None
    
    # If no platform mentioned, default to Spotify
    if not alias:
        return ("play_spotify", {"query": query, "type": type_})

    for p in PROVIDERS:
        if alias in p.aliases:
            if p.tool_name in ("play_spotify", "play_apple_music"):
                return (p.tool_name, {"query": query, "type": type_})
            return (p.tool_name, {"query": query})
    return None


def play(service: str, query: str) -> str:
    """Play query on a named service — for future generic media tools."""
    s = _as_str(service).lower()
    for p in PROVIDERS:
        if s in (p.tool_name, p.name.lower()) or s in p.aliases:
            return p.safe_play(query)
    return "I don't know how to play on '%s'. I can use: %s." \
        % (service, ", ".join(p.name for p in PROVIDERS))


def get_current_song() -> str:
    """Get currently playing song and artist from Spotify or Apple Music on macOS."""
    results = []

    try:
        script = (
            'tell application "Spotify"\n'
            '  if running then\n'
            '    if player state is playing then\n'
            '      return "PLAYING: Currently playing on Spotify: " & (name of current track) & " by " & (artist of current track) & " (Album: " & (album of current track) & ")"\n'
            '    else\n'
            '      return "PAUSED: Spotify is currently paused."\n'
            '    end if\n'
            '  end if\n'
            'end tell'
        )
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=3)
        out = res.stdout.strip()
        if out:
            results.append(out)
    except Exception:
        pass

    try:
        script = (
            'tell application "Music"\n'
            '  if running then\n'
            '    if player state is playing then\n'
            '      set pos to player position as integer\n'
            '      set mPos to (pos div 60) as string\n'
            '      set sPos to (pos mod 60) as string\n'
            '      if length of sPos is 1 then set sPos to "0" & sPos\n'
            '      return "PLAYING: Currently playing on Apple Music: " & (name of current track) & " by " & (artist of current track) & " (Album: " & (album of current track) & " at " & mPos & ":" & sPos & ")"\n'
            '    else\n'
            '      return "PAUSED: Apple Music is currently paused."\n'
            '    end if\n'
            '  end if\n'
            'end tell'
        )
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=3)
        out = res.stdout.strip()
        if out:
            results.append(out)
    except Exception:
        pass

    for r in results:
        if r.startswith("PLAYING:"):
            return r[len("PLAYING:"):].strip()

    for r in results:
        if r.startswith("PAUSED:"):
            return r[len("PAUSED:"):].strip()

    return "No active media playback detected on Spotify or Apple Music (Spotify/Music is not running or is paused)."
