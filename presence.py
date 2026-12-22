"""Rich-presence status for a hosted account: Playing / Listening to / Watching / Streaming / Competing in,
plus online / idle / dnd / invisible. Famous presets can be picked by number or by name (`!games`)."""
import discord

KINDS = {"playing": discord.ActivityType.playing, "listening": discord.ActivityType.listening,
         "watching": discord.ActivityType.watching, "streaming": discord.ActivityType.streaming,
         "competing": discord.ActivityType.competing}
STATUSES = {"online": discord.Status.online, "idle": discord.Status.idle, "dnd": discord.Status.dnd,
            "invisible": discord.Status.invisible}
STREAM_URL = "https://www.twitch.tv/vion"

PRESETS = {
    "playing": ["Valorant", "Fortnite", "Minecraft", "Roblox", "Grand Theft Auto V", "Counter-Strike 2", "League of Legends",
                "Call of Duty: Warzone", "Apex Legends", "Rocket League", "Genshin Impact", "Overwatch 2", "Elden Ring",
                "Rainbow Six Siege", "Brawlhalla", "Dota 2", "FIFA 24", "Among Us", "Cyberpunk 2077", "Terraria"],
    "listening": ["Spotify", "Apple Music", "YouTube Music", "SoundCloud", "Drake", "Travis Scott", "The Weeknd",
                  "Kendrick Lamar", "Playboi Carti", "Juice WRLD"],
    "watching": ["YouTube", "Netflix", "Twitch", "Anime", "Crunchyroll", "Disney+", "TikTok", "you", "the stars"],
    "streaming": ["Valorant", "Fortnite", "Minecraft", "Just Chatting"],
    "competing": ["Valorant Ranked", "a tournament", "Fortnite Arena", "the Olympics"],
}


def games_text():
    """A numbered list of every preset, grouped by kind."""
    out = []
    for kind, names in PRESETS.items():
        out.append(f"{kind} (!{kind} <number>):")
        for n, name in enumerate(names, 1):
            out.append(f"{n}. {name}")
    out.append("\nUse !playing <name or number>, !listening ..., !watching ... or your own text.")
    return "\n".join(out)


def resolve(kind, text):
    """'7' -> the 7th preset of that kind (numbers count inside the kind), a preset name in any case -> its proper
    spelling, anything else is used as typed."""
    text = (text or "").strip()
    names = PRESETS.get(kind, [])
    if text.isdigit() and 1 <= int(text) <= len(names):
        return names[int(text) - 1]
    for n in names:
        if n.lower() == text.lower():
            return n
    return text[:128]


def build(kind, name, since_ms=None):
    """The discord activity object for a kind + name. since_ms keeps the 'for X minutes' counter running from the
    original start, so a reconnect does not reset it."""
    ts = {"timestamps": {"start": since_ms}} if since_ms else {}
    if kind == "streaming":
        return discord.Streaming(name=name, url=STREAM_URL, **ts)
    return discord.Activity(type=KINDS[kind], name=name, **ts)


# ---------------------------------------------------------------- Apple Music style "Listening to" with album art
APPLE_APP_ID = 773825528921849856      # the public "Apple Music" Discord application
ITUNES = "https://itunes.apple.com/search"


def lookup_song(query):
    """Find a song on Apple's catalogue (iTunes Search API, no key). Returns a dict with title, artist, album,
    art (600x600 cover url), millis (length) and url. Raises RuntimeError when nothing matches."""
    import requests
    q = (query or "").strip()
    if not q:
        raise RuntimeError("give a song name")
    r = requests.get(ITUNES, params={"term": q, "media": "music", "entity": "song", "limit": 1, "country": "US"}, timeout=15)
    r.raise_for_status()
    res = (r.json().get("results") or [])
    if not res:
        raise RuntimeError(f"no song found for {q!r}")
    t = res[0]
    art = (t.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
    return {"title": t.get("trackName", q)[:128], "artist": t.get("artistName", "")[:128],
            "album": t.get("collectionName", "")[:128], "art": art,
            "millis": int(t.get("trackTimeMillis") or 180000), "url": t.get("trackViewUrl", "")}


def build_music(song, art_proxied, start_ms):
    """Rich-presence activity: 'Listening to Apple Music', song and artist lines, cover art, and a progress bar that
    runs from start_ms for the song's length."""
    assets = discord.ActivityAssets(large_image=art_proxied, large_text=song.get("album") or song["title"]) \
        if art_proxied else None
    return discord.Activity(type=discord.ActivityType.listening, name="Apple Music", application_id=APPLE_APP_ID,
                            details=song["title"], state=song["artist"] or None, assets=assets,
                            timestamps={"start": start_ms, "end": start_ms + song["millis"]})


# ---------------------------------------------------------------- pictures for games, shows and artists
DETECTABLE = "https://discord.com/api/v10/applications/detectable"
_apps = {"t": 0, "list": []}


def _app_list():
    import requests, time
    if not _apps["list"] or time.time() - _apps["t"] > 86400:
        r = requests.get(DETECTABLE, timeout=30)
        r.raise_for_status()
        _apps["list"], _apps["t"] = r.json(), time.time()
    return _apps["list"]


def lookup_game(name):
    """Discord's own game list (25k games): exact name, then starts-with, then shortest name containing it.
    Returns {id, name, art} where art is the game's icon on Discord's CDN, or None."""
    k = (name or "").strip().lower()
    if not k:
        return None
    best = None
    for a in _app_list():
        names = [a["name"].lower()] + [x.lower() for x in (a.get("aliases") or [])]
        rank = 0 if k in names else 1 if any(n.startswith(k) for n in names) else 2 if any(k in n for n in names) else 9
        if rank < 9 and a.get("icon_hash") and (best is None or (rank, len(a["name"])) < best[0]):
            best = ((rank, len(a["name"])), a)
    if not best:
        return None
    a = best[1]
    return {"id": int(a["id"]), "name": a["name"],
            "art": f"https://cdn.discordapp.com/app-icons/{a['id']}/{a['icon_hash']}.png?size=512"}


def lookup_cover(kind, name):
    """Picture for a watching/listening name: a show poster (TVmaze), a film poster, or an artist's album art (Apple)."""
    import requests
    if kind == "watching":
        try:
            r = requests.get("https://api.tvmaze.com/singlesearch/shows", params={"q": name}, timeout=15)
            if r.status_code == 200 and (r.json().get("image") or {}).get("original"):
                return r.json()["image"]["original"]
        except Exception:
            pass
    try:
        media, ent = ("movie", "movie") if kind == "watching" else ("music", "album")
        r = requests.get(ITUNES, params={"term": name, "media": media, "entity": ent, "limit": 1, "country": "US"}, timeout=15)
        res = r.json().get("results") or []
        if res and res[0].get("artworkUrl100"):
            return res[0]["artworkUrl100"].replace("100x100bb", "600x600bb")
    except Exception:
        pass
    return None


def find_picture(kind, name):
    """{'app': id or None, 'art': url or None} for an activity. Games get their Discord icon, others a cover."""
    if kind in ("playing", "competing", "streaming"):
        g = lookup_game(name)
        if g:
            return {"app": g["id"], "art": g["art"], "title": g["name"]}
        return {"app": None, "art": None}
    return {"app": None, "art": lookup_cover(kind, name)}


def build_with_art(kind, name, pic, art_url, since_ms):
    """Activity with a large picture and an elapsed-time counter that keeps running across restarts."""
    assets = discord.ActivityAssets(large_image=art_url, large_text=name) if art_url else None
    kw = dict(type=KINDS[kind], name=name, assets=assets, timestamps={"start": since_ms})
    if pic.get("app"):
        kw["application_id"] = pic["app"]
    if kind == "streaming":
        return discord.Streaming(name=name, url=STREAM_URL, assets=assets, timestamps={"start": since_ms})
    return discord.Activity(**kw)
