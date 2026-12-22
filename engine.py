import asyncio, concurrent.futures, io, itertools, json, os, random, re, shutil, threading, time, traceback

import discord
from discord import HTTPException, Forbidden, RateLimited

import ai
import beef
import config
import logs
import presence
import quests
import song
import tts
from menu import IG_MENU, quote_parts


class State:
    """Persistent settings (delay, attack texts, admins)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data = {"delay": config.DEFAULT_DELAY, "attacks": [], "tg_admins": [], "ig_admins": [],
                     "tg_access": [], "chat_delays": {}, "deep_cool": [],
                     "workers": config.SEND_WORKERS}
        if os.path.exists(config.STATE_FILE):
            try:
                self.data.update(json.load(open(config.STATE_FILE)))
            except Exception as ex:
                # never silently start empty (that would wipe every /access grant): keep the broken file
                print(f"WARNING: could not read {config.STATE_FILE}: {ex}")
                try:
                    shutil.copy(config.STATE_FILE, config.STATE_FILE + ".broken")
                except Exception:
                    pass

    def save(self):
        with self.lock:
            tmp = config.STATE_FILE + ".tmp"
            with open(tmp, "w") as f:           # write then rename, so a kill mid-write can't corrupt it
                json.dump(self.data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, config.STATE_FILE)

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v
        self.save()

    def set_delay(self, val):
        try:
            d = float(val)
            if d < config.MIN_DELAY:
                raise ValueError
        except ValueError:
            return "usage: setdelay <seconds> e.g. 0.1"
        self["delay"] = d
        return f"delay set to {d}s"

    def set_admin(self, key, user, add):
        u = norm(user)
        if add and (not u or u == "username"):
            return "give a real username, e.g. !add @someone"
        lst = [a for a in self.data.get(key, []) if norm(a) != u]
        if add:
            lst.append(u)
        self[key] = lst
        return f"@{u} is {'now' if add else 'no longer'} an admin"


def norm(u):
    return (u or "").strip().lstrip("@").lower()


MEDIA_JOBS = threading.Semaphore(2)      # at most two downloads / conversions at once
ALL_ENGINES = []               # every live hosted account (used by !addbots / !follow)
HOSTED_IDS = set()             # Discord ids of every account this bot hosts (any user)


def fmt_ms(ms):
    """Latency with a traffic light: green under 300 ms, yellow under 800, red above, warning if no answer."""
    if ms is None:
        return "⚠️ no response"
    return f"{'🟢' if ms < 300 else '🟡' if ms < 800 else '🔴'} {ms} ms"


IG_COMMANDS = ("gc", "chats", "menu", "ping", "status", "stopall", "setdelay", "add", "dis", "swipe", "swipe1", "swipe2",
               "autobeef", "autobeef1", "autobeef2", "autobeef3", "playing", "listening", "watching", "streaming", "competing", "online", "idle", "dnd", "invisible", "clearpresence", "games", "applemusic", "autoquest", "pfp", "follow", "unfollow", "tts", "song", "ai", "sreact", "react", "nclock", "pfplock", "nc", "attack", "kick", "addbots", "addmem",
               "kickbanned", "setworkers", "stopbot", "startbot")
DENIED = "⚠️ Access denied. You can't use this bot or its commands, you're not superior enough to vion."
COOL_STEPS = (300, 600, 1200, 2400, 3600)   # seconds: 5, 10, 20, 40, 60 min; repeats at the cap
COOL_RESET = 6 * 3600                       # a quiet stretch this long resets the steps
DENIED_COOLDOWN = 600         # tell the same person "access denied" once per 10 min (shared by all accounts)
_CLAIM_LOCK = threading.Lock()
_DENIED_AT = {}               # (channel_id, user_id) -> last denial time, shared across every hosted account
_ADDING = set()               # channels where !addbots is running right now
_CLAIMED = {}                 # (channel_id, key) -> time; first account to claim answers/runs the command


_SUB = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")


def claim(cid, key):
    """True for exactly one hosted account per command message, so a channel with several hosted accounts
    gets one menu / one !addbots / one !follow run instead of one per account."""
    now = time.time()
    with _CLAIM_LOCK:
        for k in [k for k, t in _CLAIMED.items() if now - t > 300]:
            del _CLAIMED[k]
        if (cid, key) in _CLAIMED:
            return False
        _CLAIMED[(cid, key)] = now
        return True


def apply_workers(state, val):
    """Set the number of parallel senders for every hosted account (1-10)."""
    try:
        n = int(val)
    except (TypeError, ValueError):
        return f"workers: {state.data.get('workers', config.SEND_WORKERS)}. usage: setworkers <1-10>"
    if not 1 <= n <= 10:
        return "workers must be between 1 and 10"
    state["workers"] = n
    return f"workers set to {n} for every hosted account"


def is_deleted(user):
    """Discord renames deleted accounts to 'Deleted User <hash>' / 'deleted_user_<hash>'."""
    n = (getattr(user, "name", "") or "").lower()
    return n.startswith("deleted user") or n.startswith("deleted_user")


STOP_KINDS = ("swipe", "swipe1", "swipe2", "autobeef", "autobeef1", "autobeef2", "autobeef3", "attack", "unfollow", "autoquest", "nclock", "pfplock", "nc", "sreact", "react")
NC_HEARTS = ("❤️", "🧡", "💛", "💚", "💙", "💜", "🖤", "🤍", "🤎", "🩷", "🩵", "🩶", "💔", "❣️", "💕", "💞",
             "💓", "💗", "💖", "💘", "💝", "💟", "♥️", "❤️‍🔥", "❤️‍🩹")


def lib_problem():
    """Why the installed discord library can't be used, or None if it is fine."""
    if not hasattr(discord, "Client"):
        return ("the 'discord' package installed is not a Discord client library. Run: "
                "pip uninstall -y discord discord.py discord.py-self && pip install -U discord.py-self")
    return None


class _Remote:
    """A command message as if it had been written in another channel: same author and id, other channel,
    no reply target (a reply cannot point across channels)."""
    def __init__(self, m, channel):
        self._m = m
        self.channel = channel
        self.guild = getattr(channel, "guild", None)
        self.reference = None

    def __getattr__(self, name):
        return getattr(self._m, name)


class Engine:
    def __init__(self, notify, state):
        self._notify = notify         # notify(text) -> sends a Telegram message to the owner
        self.state = state            # shared settings (delay, attack texts, admins)
        self.dir = None               # this account's folder (token + creds)
        self.cl = None                # discord client
        self.loop = None              # the client's own event loop (runs in its own thread)
        self.user = None
        self.username = None
        self.owner_id = None          # Discord user id of the hosted account
        self.tg_owner = config.OWNER_ID   # Telegram user id that hosts/controls this account
        self.on_dead = None           # callback(engine) when Discord logs the session out
        self.tasks = {}               # key -> Event
        self.task_defs = {}           # key -> (fn, workers, cid): lets a paused task be started again
        self.paused = None            # snapshot taken by /stop, restored by /start
        self.nclocks = {}             # channel_id -> title
        self.swipe1 = {}              # (channel_id, user_id) -> text (one reply per new message from that person)
        self.pfplocks = {}            # channel_id -> {"data": icon bytes, "key": icon hash}
        self.beef1 = {}               # (channel_id, user_id) -> True (autobeef1: one small line per new message from that person)
        self.beef3 = {}               # (channel_id, user_id) -> True (autobeef3: same, big lines)
        self.beef2 = {}               # channel_id -> True (autobeef2: a small line to every new message from anyone)
        self.swipe2 = {}              # channel_id -> text (reply to every new message from anyone)
        self.sreact = {}              # channel_id -> emoji (react to every new message sent by this account)
        self.react = {}               # (channel_id, user_id) -> emoji (react to every new message from that person)
        self.latest = {}              # (channel_id, user_id) -> newest Message
        self._notified = {}
        self.sent = {}                # ids of messages we sent ourselves
        self.ready = threading.Event()
        self.login_error = None
        self.logged_in = False
        self.started = time.time()
        self.start_ts = time.time()
        self.poll_gen = 0
        self._rr = itertools.count()
        self.send_sem = None
        self._cool_lock = threading.Lock()
        self.cool_until = 0           # epoch seconds; while in the future the account is cooling down
        self.cool_level = 0
        self.cool_last = 0
        self.token = None
        self.proxy = None
        self.counts = {}              # task key -> itertools.count for the count box
        self.seen = 0                 # gateway messages received (diagnostics)
        self.seen_own = 0
        self.last_seen = 0
        self.last_text = ""
        self.unfollow_ev = None
        self._closing = False         # set by logout so the gateway supervisor stops restarting
        self._was_ready = False       # True once this account logged in at least once
        self._keeper_on = False
        self.quest_resume = False     # saved: a restart picks the quest run up again
        self.quest_ev = None          # set while !autoquest runs, one run per account
        self.unfollow_stats = None
        self._music_gen = 0           # bumped to stop the song-rotation thread
        self.presence = {}            # {"status": "idle", "acts": {"playing": {...}, "listening": {...}}}; saved, reapplied on every login

    def debug_text(self):
        ago = f"{int(time.time() - self.last_seen)}s ago" if self.last_seen else "never"
        return (f"➤ @{self.username}: gateway ready={self.logged_in}, latency={self.ping()} ms\n"
                f"    messages received: {self.seen} (own: {self.seen_own}), last: {ago}\n"
                f"    last text: {self.last_text[:60]!r}")

    def notify(self, text):
        """Never blocks (it is called from inside the gateway loop): Telegram is told from a thread, and the same
        message is sent at most once every 60 s so an error that repeats on every message cannot flood or slow anything."""
        now = time.time()
        if now - self._notified.get(text, 0) < 60:
            return
        self._notified[text] = now
        if len(self._notified) > 200:
            self._notified.clear()
        msg = f"@{self.username}: {text}" if self.username else text
        threading.Thread(target=lambda: self._notify(msg), daemon=True).start()
        self.log(text, "⚠️")

    def log(self, text, icon="ℹ️"):
        """Send to the log bot: the owner always, plus the Telegram user who hosts this account."""
        logs.log(f"📡 @{self.username or '?'}\n{text}", self.tg_owner, icon)

    # ------------------------------------------------------------ login
    def _proxy_kw(self):
        """proxies.txt (one URL per line, e.g. http://user:pass@host:port): each account always gets the same line."""
        try:
            lines = [l.strip() for l in open(config.PROXIES_FILE) if l.strip() and not l.startswith("#")]
        except OSError:
            lines = []
        if config.PROXY:
            lines = [config.PROXY]
        if not lines or not self.token:
            return {}
        import hashlib
        pick = lines[int(hashlib.sha1(self.token.encode()).hexdigest(), 16) % len(lines)]
        self.proxy = pick
        return {"proxy": pick}

    def _make_client(self):
        bad = lib_problem()
        if bad:
            raise RuntimeError(bad)
        intents = getattr(discord, "Intents", None)
        pk = self._proxy_kw()
        # same client settings as the original version
        tries = [dict(self_bot=True), dict()]
        cl = None
        for extra in tries:
            try:
                kw = dict(extra, **pk)
                if intents:
                    kw["intents"] = intents.all()
                cl = discord.Client(**kw)
                break
            except TypeError:
                continue
        if cl is None:
            raise RuntimeError("could not create the Discord client (wrong discord library installed?)")
        self.send_sem = None
        self._cool_lock = threading.Lock()
        self.cool_until = 0           # epoch seconds; while in the future the account is cooling down
        self.cool_level = 0
        self.cool_last = 0
        self.token = None
        self.proxy = None
        self.counts = {}              # task key -> itertools.count for the count box
        self.seen = 0                 # gateway messages received (diagnostics)
        self.seen_own = 0
        self.last_seen = 0
        self.last_text = ""
        self.unfollow_ev = None
        self._closing = False         # set by logout so the gateway supervisor stops restarting
        self._was_ready = False       # True once this account logged in at least once
        self._keeper_on = False
        self.quest_resume = False     # saved: a restart picks the quest run up again
        self.quest_ev = None          # set while !autoquest runs, one run per account
        self.unfollow_stats = None
        self._music_gen = 0           # bumped to stop the song-rotation thread
        self.presence = {}            # {"status": "idle", "acts": {"playing": {...}, "listening": {...}}}; saved, reapplied on every login

    def debug_text(self):
        ago = f"{int(time.time() - self.last_seen)}s ago" if self.last_seen else "never"
        return (f"➤ @{self.username}: gateway ready={self.logged_in}, latency={self.ping()} ms\n"
                f"    messages received: {self.seen} (own: {self.seen_own}), last: {ago}\n"
                f"    last text: {self.last_text[:60]!r}")

    def notify(self, text):
        self._notify(f"@{self.username}: {text}" if self.username else text)
        self.log(text, "⚠️")

    def log(self, text, icon="ℹ️"):
        """Send to the log bot: the owner always, plus the Telegram user who hosts this account."""
        logs.log(f"📡 @{self.username or '?'}\n{text}", self.tg_owner, icon)

    # ------------------------------------------------------------ login
    def _proxy_kw(self):
        """proxies.txt (one URL per line, e.g. http://user:pass@host:port): each account always gets the same line."""
        try:
            lines = [l.strip() for l in open(config.PROXIES_FILE) if l.strip() and not l.startswith("#")]
        except OSError:
            lines = []
        if config.PROXY:
            lines = [config.PROXY]
        if not lines or not self.token:
            return {}
        import hashlib
        pick = lines[int(hashlib.sha1(self.token.encode()).hexdigest(), 16) % len(lines)]
        self.proxy = pick
        return {"proxy": pick}

    def _make_client(self):
        bad = lib_problem()
        if bad:
            raise RuntimeError(bad)
        intents = getattr(discord, "Intents", None)
        try:                     # new build with intents
            cl = discord.Client(intents=intents.all(), self_bot=True, **self._proxy_kw()) if intents else discord.Client(self_bot=True, **self._proxy_kw())
        except TypeError:        # build without the self_bot flag
            cl = discord.Client(intents=intents.all(), **self._proxy_kw()) if intents else discord.Client(**self._proxy_kw())
        self.send_sem = asyncio.Semaphore(max(20, config.SEND_WORKERS * 4))   # must not throttle the workers

        @cl.event
        async def on_ready():
            fresh = not (self.ready.is_set() and self.logged_in)     # first login, or after the supervisor rebuilt the client
            if fresh:
                self.user = cl.user
                self.username = cl.user.name
                self.owner_id = str(cl.user.id)
                self.logged_in = True
                self._was_ready = True
                self.log(f"gateway ready as @{self.username}", "🟢")
                self.ready.set()
            await self._reapply_presence(restart_music=fresh)

        @cl.event
        async def on_resumed():
            await self._reapply_presence()

        @cl.event
        async def on_message(m):
            try:
                self.seen += 1
                self.last_seen = time.time()
                self.last_text = m.content or ""
                if self.cl and self.cl.user and m.author.id == self.cl.user.id:
                    self.seen_own += 1
                if self.seen <= 5:
                    self.log(f"gateway message event #{self.seen}: {repr((m.content or '')[:40])} "
                             f"by @{m.author.name} in {m.channel}", "📥")
                await self._on_message(m)
            except Exception as e:
                traceback.print_exc()
                self.log(f"message handler error: {type(e).__name__}: {e}", "❌")

        @cl.event
        async def on_private_channel_update(before, after):
            try:
                await self._on_channel_update(after)
            except Exception as e:
                self.log(f"channel update handler error: {type(e).__name__}: {e}", "❌")

        @cl.event
        async def on_disconnect():
            self.log("gateway disconnected, reconnecting ...", "⚠️")

        return cl

    async def _reapply_presence(self, restart_music=False):
        """Put the saved status back. Discord forgets it on every new gateway session, so this runs on each ready/resume.
        Timers and the music bar come from the saved start times, so a reconnect continues them instead of restarting.
        If the gateway is not quite ready yet it retries a few times; the keeper retries later as well."""
        if not self.presence or self.deep_cooled:
            return
        for attempt in range(4):
            try:
                await self._apply_presence()
                break
            except Exception as e:
                self.log(f"presence failed (try {attempt + 1}/4): {type(e).__name__}: {str(e)[:100]}", "⚠️")
                await asyncio.sleep(5 * (attempt + 1))
        if restart_music and self._music_slot():
            self._music_gen += 1
            threading.Thread(target=self._music_loop, args=(self._music_gen,), daemon=True).start()

    def _keeper(self):
        """Every minute make sure the status is still on after a reconnect (the saved start times keep timers running)."""
        while not self._closing:
            time.sleep(60)
            try:
                if self.presence and self.logged_in and self.cl and not self.deep_cooled:
                    self.submit(self._apply_presence()).result(timeout=30)
            except Exception as e:
                self.log(f"status keeper: {type(e).__name__}: {str(e)[:100]}", "⚠️")

    def _run(self, token):
        """Runs the gateway for good: discord.py reconnects by itself; if the whole connection still ends (network
        outage, Discord closing it), rebuild the client with a growing wait and carry on. Only a dead token or a
        logout stops it."""
        asyncio.set_event_loop(self.loop)
        fails = 0
        while True:
            started = time.time()
            try:
                self.loop.run_until_complete(self.cl.start(token))
            except discord.LoginFailure:
                self._fatal(RuntimeError("Discord rejected that token. Copy the user token again "
                                         "(not the bot token) and make sure it was not reset by a password change."))
                return
            except Exception as e:
                if "4004" in str(e):
                    self._fatal(RuntimeError("Discord rejected the token (gateway 4004). The token is wrong, expired, or was "
                                             "reset (password change / logout). Get a fresh user token and send it again."))
                    return
                self.log(f"connection ended: {type(e).__name__}: {e}", "❌")
                if not self._was_ready:                      # never got in: report to the login that is waiting
                    self.login_error = e
                    self.ready.set()
                    return
            if self._closing or not self._was_ready:
                return
            fails = 0 if time.time() - started > 300 else fails + 1
            wait = min(300, 5 * 2 ** min(fails, 6))
            self.logged_in = False
            self.log(f"gateway lost, reconnecting in {wait}s", "⚠️")
            try:
                self.loop.run_until_complete(self.cl.close())
            except Exception:
                pass
            time.sleep(wait)
            if self._closing:
                return
            try:
                self.cl = self._make_client()
            except Exception as e:
                self.log(f"could not rebuild the client: {e}", "❌")
                time.sleep(30)

    def _fatal(self, err):
        """The token is dead. Before the first login the waiting login gets the error; afterwards the owner is told."""
        self._closing = True
        if self._was_ready:
            self.notify(f"{err}\nThis account is no longer hosted.")
            self.logged_in = False
            if self.on_dead:
                try:
                    self.on_dead(self)
                except Exception:
                    pass
        self.login_error = err
        self.ready.set()

    def login_token(self, token):
        token = token.strip().strip('"\'')
        if token.lower().startswith("bot "):
            token = token[4:].strip()
        if len(token) < 40 or "." not in token:
            raise RuntimeError("That doesn't look like a user token (three parts separated by dots).")
        self.token = token
        self.login_error = None
        self.cl = self._make_client()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self._run, args=(token,), daemon=True).start()
        if not self.ready.wait(config.READY_TIMEOUT):
            raise RuntimeError("Discord did not answer in time. Check the token and the host's network.")
        if self.login_error or not self.logged_in:
            raise RuntimeError(str(self.login_error or "login failed"))
        self._save()
        self._attach()
        if not self._keeper_on:
            self._keeper_on = True
            threading.Thread(target=self._keeper, daemon=True).start()

    def _save(self):
        self.dir = os.path.join(config.ACCOUNTS_DIR, self.owner_id)
        os.makedirs(self.dir, exist_ok=True)
        creds = os.path.join(self.dir, "creds.json")
        json.dump({"username": self.username, "token": self.token, "tg_owner": self.tg_owner,
                   "presence": self.presence, "quest": self.quest_resume}, open(creds, "w"))
        os.chmod(creds, 0o600)

    def restore(self, path):
        """Re-login on restart from an account folder (creds.json)."""
        creds = json.load(open(os.path.join(path, "creds.json")))
        self.tg_owner = creds.get("tg_owner", config.OWNER_ID)
        self.presence = self._migrate(creds.get("presence") or {})
        self.quest_resume = bool(creds.get("quest"))
        self.login_token(creds["token"])
        if self.quest_resume:                   # the run was cut off by a restart: continue; Discord kept the progress
            self.start_autoquest(self.notify)

    def _attach(self):
        self.stopall()
        HOSTED_IDS.add(self.owner_id)
        if self not in ALL_ENGINES:
            ALL_ENGINES.append(self)
        self.sent.clear()
        self.start_ts = time.time()
        self.started = time.time()
        self.poll_gen += 1

    def logout(self, purge=True, keep_hosted=False):
        self._closing = True
        self.stopall()
        self.poll_gen += 1
        if purge and self.dir and os.path.isdir(self.dir):
            shutil.rmtree(self.dir, ignore_errors=True)
        if not keep_hosted:
            HOSTED_IDS.discard(self.owner_id)
        if self in ALL_ENGINES:
            ALL_ENGINES.remove(self)
        if self.cl and self.loop:
            try:
                fut = asyncio.run_coroutine_threadsafe(self.cl.close(), self.loop)
                fut.result(timeout=15)
            except Exception:
                pass
            try:
                self.loop.call_soon_threadsafe(self.loop.stop)
            except Exception:
                pass
        self.logged_in = False
        self.cl = self.loop = self.owner_id = None

    # ------------------------------------------------------------ helpers
    def submit(self, coro):
        if not self.loop:
            raise RuntimeError("not connected")
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def delay(self, cid=None):
        """Reply delay: this channel's own setting (from !setdelay) if any, else the global default."""
        per = self.state.data.get("chat_delays", {}).get(f"{self.owner_id}:{cid}")
        return float(per if per is not None else self.state["delay"])

    def set_chat_delay(self, cid, val):
        key = f"{self.owner_id}:{cid}"
        cd = dict(self.state.data.get("chat_delays", {}))
        if str(val).lower() in ("reset", "default"):
            cd.pop(key, None)
            self.state["chat_delays"] = cd
            return f"this channel now uses the default delay ({self.state['delay']}s)"
        try:
            d = float(val)
            if d < config.MIN_DELAY:
                raise ValueError
        except ValueError:
            return "usage: !setdelay <seconds> (this channel only) or !setdelay reset"
        cd[key] = d
        self.state["chat_delays"] = cd
        return f"delay for this channel set to {d}s"

    @staticmethod
    def clean_name(text):
        n = re.sub(r"[^a-z0-9\-_ ]", "", text.lower())
        n = re.sub(r"\s+", "-", n.strip()).strip("-")
        return (n or "channel")[:config.NAME_LIMIT]

    def ping(self):
        if not self.logged_in:
            return None
        ms = self.cl.latency * 1000
        return None if ms <= 0 else round(ms)

    @staticmethod
    def _chunks(text, limit=config.MSG_LIMIT):
        """Split on line breaks, never mid-line, so nothing gets cut in the middle of a sentence."""
        if len(text) <= limit:
            return [text]
        out, cur = [], ""
        for line in text.split("\n"):
            while len(line) > limit:
                if cur:
                    out.append(cur)
                    cur = ""
                out.append(line[:limit])
                line = line[limit:]
            if cur and len(cur) + len(line) + 1 > limit:
                out.append(cur)
                cur = line
            else:
                cur = f"{cur}\n{line}" if cur else line
        if cur:
            out.append(cur)
        return out

    # ------------------------------------------------------------ cooldown
    @property
    def cooling(self):
        return self.deep_cooled or time.time() < self.cool_until

    @property
    def deep_cooled(self):
        """Manual deep sleep (/cool): nothing is sent or answered until /dcool. Survives restarts."""
        return str(self.owner_id) in self.state.data.get("deep_cool", [])

    def set_deep_cool(self, on):
        pk = str(self.owner_id)
        cur = [x for x in self.state.data.get("deep_cool", []) if x != pk]
        if on:
            cur.append(pk)
        self.state["deep_cool"] = cur
        if on:
            self.stopall()
        else:
            self.cool_until = 0
            self.cool_level = 0

    def cool_left(self):
        return max(0, int(self.cool_until - time.time()))

    def _cool(self, err):
        """Discord limited this account: stop everything and stay quiet until the wait is over, so the
        limit can clear instead of being extended by more requests."""
        with self._cool_lock:
            if self.cooling:
                return
            now = time.time()
            if now - self.cool_last > COOL_RESET:
                self.cool_level = 0
            wait = COOL_STEPS[min(self.cool_level, len(COOL_STEPS) - 1)]
            self.cool_level += 1
            self.cool_last = now
            self.cool_until = now + wait
            gen = self.poll_gen
        self.stopall()
        self.notify(f"🧊 Discord limited this account ({type(err).__name__}). It is now cooling down for "
                    f"{wait // 60} min: everything is stopped and nothing is sent until then. "
                    f"It resumes by itself.")

        def wake():
            while gen == self.poll_gen and self.cooling:
                time.sleep(2)
            if gen == self.poll_gen:
                self.notify("✅ Cooldown over, the account is active again. Start your tasks again.")
        threading.Thread(target=wake, daemon=True).start()

    # ------------------------------------------------------------ sending
    def send(self, cid, text, reply_to=None, cancelled=None):
        """cancelled() is checked again right before every part goes out, so a stop command drops
        everything still queued instead of letting it send. A failing part does not abort the rest."""
        for i, part in enumerate(self._chunks(text)):
            if cancelled and cancelled() or self.cooling:
                return
            ref = reply_to if i == 0 and not isinstance(reply_to, _Remote) else None
            self._do_send(cid, part, ref, cancelled)
            if len(self._chunks(text)) > 1:
                pass

    def send_box(self, cid, text, reply_to=None, sink=None):
        """Send a notice as a Discord blockquote box (the >>> look). Used for command answers and
        confirmations, so the actual replies to a target stay plain text."""
        parts = quote_parts(text)
        for i, part in enumerate(parts):
            ref = reply_to if i == 0 and not isinstance(reply_to, _Remote) else None
            if not self._do_send(cid, part, ref, sink=sink):
                # the boxed form was rejected: retry this part as plain text so it still arrives
                plain = "\n".join(l[2:] if l.startswith("> ") else "" for l in part.split("\n"))
                self._do_send(cid, plain.strip("\n"), ref, sink=sink)
            if len(parts) > 1:
                pass

    def _do_send(self, cid, text, ref, cancelled=None, sink=None):
        if not text:
            return True
        try:
            fut = self.submit(self._send_async(cid, text, ref, cancelled))
            try:
                mid = fut.result(timeout=60)
            except concurrent.futures.TimeoutError:
                fut.cancel()                 # do not leave a stuck send queued behind the next ones
                raise
            if mid and sink is not None:
                sink.append(mid)
            return mid
        except RateLimited as e:
            self._cool(e)
            return False
        except HTTPException as e:
            self.log(f"send failed in {cid}: HTTP {e.status} {e.text} (len {len(text)})", "❌")
            return False
        except Forbidden:
            self.log(f"send failed in {cid}: no permission to talk there", "❌")
            return False
        except Exception as e:
            self.log(f"send failed in {cid}: {type(e).__name__}: {e}", "❌")
            return False

    async def _send_async(self, cid, text, ref, cancelled=None):
        if cancelled and cancelled():
            return False
        async with self.send_sem:
            if cancelled and cancelled():
                return False
            ch = self.cl.get_channel(int(cid))
            if ch is None:
                ch = await self.cl.fetch_channel(int(cid))
            kw = {}
            if ref is not None:
                kw["reference"] = ref
                kw["mention_author"] = False
            try:
                m = await ch.send(text, **kw)
            except RateLimited as e:
                await asyncio.sleep(e.retry_after + 0.3)
                m = await ch.send(text, **kw)
            self.sent[m.id] = 1
            while len(self.sent) > 3000:
                self.sent.pop(next(iter(self.sent)), None)
            return m.id

    def _delete_later(self, cid, ids, after=5):
        """Auto-delete removed: the bot never deletes messages."""
        return

    def numbered(self, key, text):
        """Append a small subscript counter like ₍₂₇₃₉₎ (same as the Instagram bot) to a looping message, counting per task."""
        c = self.counts.get(key)
        if c is None:
            c = self.counts.setdefault(key, itertools.count(1))
        return f"{text}₍{str(next(c)).translate(_SUB)}₎"      # same little quote box as before (\n> ...)

    async def _react(self, cid, m, emoji, still_on):
        """Fire and forget: a reaction never holds up the next message. No permission in a channel (error 50013)
        switches the reaction off there, with one notice, instead of failing on every message."""
        if not still_on():
            return

        async def go():
            try:
                await m.add_reaction(emoji)
            except Forbidden:
                self.sreact.pop(cid, None)
                for k in [k for k in self.react if k[0] == cid]:
                    self.react.pop(k, None)
                self.notify(f"react stopped in {getattr(m.channel, 'name', None) or cid}: Discord says this account may not add "
                            f"reactions there (missing Add Reactions, or blocked). It still works in channels where it is allowed.")
            except RateLimited as e:
                await asyncio.sleep(e.retry_after)
            except Exception as e:
                self.log(f"react failed: {type(e).__name__}: {str(e)[:150]}", "⚠️")
        asyncio.ensure_future(go())

    def ping_text(self):
        return f"『 🏓 𝗣𝗢𝗡𝗚 』\n━━━━━━━━━━━━\n➤ 🎮 @{self.username}: {fmt_ms(self.ping())}"

    def task_counts(self, cid=None):
        """What is running, as (label, count) pairs. cid=None counts every channel, otherwise just that channel."""
        def here(k):
            return cid is None or k == cid
        c = {
            "swipe": sum(1 for k in self.tasks if k[0] == "swipe" and here(k[1])),
            "attack": sum(1 for k in self.tasks if k[0] == "attack" and here(k[1])),
            "swipe1": sum(1 for k in self.swipe1 if here(k[0])),
            "swipe2": sum(1 for k in self.swipe2 if here(k)),
            "autobeef": sum(1 for k in self.tasks if k[0] == "autobeef" and here(k[1])),
            "autobeef1": sum(1 for k in self.beef1 if here(k[0])),
            "autobeef2": sum(1 for k in self.beef2 if here(k)),
            "autobeef3": sum(1 for k in self.beef3 if here(k[0])),
            "sreact": sum(1 for k in self.sreact if here(k)),
            "react": sum(1 for k in self.react if here(k[0])),
            "nclock": sum(1 for k in self.nclocks if here(k)),
            "pfplock": sum(1 for k in self.pfplocks if here(k)),
            "nc": sum(1 for k in self.tasks if k[0] == "nc" and here(k[1])),
        }
        return [(n, v) for n, v in c.items() if v]

    def tasks_line(self, cid=None):
        t = self.task_counts(cid)
        return ", ".join(f"{n} ×{v}" for n, v in t) if t else "none running"

    def uptime_text(self):
        h, r = divmod(int(time.time() - self.started), 3600)
        return f"{h}h {r // 60}m"

    def status_text(self, cid=None):
        """Block for one hosted account: ping, uptime, delay and what is running (this channel and overall)."""
        if not self.logged_in:
            return f"➤ 🎮 @{self.username}: not logged in"
        ms = None if self.cooling else self.ping()
        cool = ("🧊 deep sleep (/dcool to wake)" if self.deep_cooled
                else f"🧊 cooling down, {self.cool_left() // 60 + 1} min left")
        out = (f"➤ 🎮 @{self.username}: " + (cool if self.cooling else fmt_ms(ms)) + "\n"
               f"    ⏱ Uptime {self.uptime_text()} · Delay {self.delay(cid)}s")
        if cid is not None:
            out += f"\n    ▸ This channel: {self.tasks_line(cid)}"
        out += f"\n    ▸ All channels: {self.tasks_line()}"
        if self.paused:
            out += f"\n    ⏸ Paused ({self._snap_count(self.paused)}): !startbot or /startbot @{self.username} resumes"
        return out

    STATE_DICTS = ("nclocks", "pfplocks", "swipe1", "swipe2", "beef1", "beef2", "beef3", "sreact", "react")

    def _snapshot(self):
        snap = {"defs": dict(self.task_defs)}
        for name in self.STATE_DICTS:
            snap[name] = dict(getattr(self, name))
        return snap

    @staticmethod
    def _snap_count(snap):
        return len(snap["defs"]) + sum(len(snap[n]) for n in Engine.STATE_DICTS)

    def pause(self):
        """/stop: stop this account's tasks but remember them, so /start can run the same ones again."""
        snap = self._snapshot()
        if self.paused:                                   # pausing twice keeps what was already paused
            snap["defs"] = {**self.paused["defs"], **snap["defs"]}
            for name in self.STATE_DICTS:
                snap[name] = {**self.paused[name], **snap[name]}
        self.stopall(forget=False)
        self.paused = snap if self._snap_count(snap) else None
        return self._snap_count(snap)

    def resume(self):
        snap, self.paused = self.paused, None
        if not snap or self.cooling:
            return 0
        for name in self.STATE_DICTS:
            getattr(self, name).update(snap[name])
        for key, (fn, workers, cid) in snap["defs"].items():
            self._start(key, fn, workers, cid)
        return self._snap_count(snap)

    def stopall(self, forget=True):
        if forget:                                        # an explicit stop also drops anything /start could bring back
            self.paused = None
        n = (len(self.tasks) + len(self.nclocks) + len(self.pfplocks) + len(self.swipe1) + len(self.swipe2) + len(self.beef1) + len(self.beef2) + len(self.beef3)
             + len(self.sreact) + len(self.react))
        if self.stop_autoquest():
            n += 1
        for ev in list(self.tasks.values()):
            ev.set()
        self.tasks.clear()
        self.task_defs.clear()
        self.nclocks.clear()
        self.pfplocks.clear()
        self.swipe1.clear()
        self.swipe2.clear()
        self.beef1.clear()
        self.beef2.clear()
        self.beef3.clear()
        self.sreact.clear()
        self.react.clear()
        return n

    def stopchat(self, cid, kind=None, uid=None):
        """Stop running commands in ONE channel only. kind: swipe/swipe1/attack/nclock (None = all of them)."""
        n = 0
        if kind == "unfollow":
            return 1 if self.stop_unfollow() else 0
        if kind == "autoquest":
            return 1 if self.stop_autoquest() else 0
        for key in list(self.tasks):
            k, kcid = key[0], key[1]
            if kcid != cid or kind not in (None, k):
                continue
            if uid is not None and not (k == "attack" and key[2] == uid):
                continue
            self.tasks.pop(key).set()
            self.task_defs.pop(key, None)
            n += 1
        if kind in (None, "swipe1"):
            for key in list(self.swipe1):
                if key[0] == cid and uid in (None, key[1]):
                    del self.swipe1[key]
                    n += 1
        for name, bkind in (("beef1", "autobeef1"), ("beef3", "autobeef3")):
            if kind in (None, bkind):
                d = getattr(self, name)
                for key in list(d):
                    if key[0] == cid and uid in (None, key[1]):
                        del d[key]
                        n += 1
        if kind in (None, "autobeef2") and uid is None and self.beef2.pop(cid, None) is not None:
            n += 1
        if kind in (None, "react"):
            for key in list(self.react):
                if key[0] == cid and uid in (None, key[1]):
                    del self.react[key]
                    n += 1
        if kind in (None, "sreact") and uid is None and self.sreact.pop(cid, None) is not None:
            n += 1
        if kind in (None, "swipe2") and uid is None and self.swipe2.pop(cid, None) is not None:
            n += 1
        if kind in (None, "nclock") and uid is None and self.nclocks.pop(cid, None) is not None:
            n += 1
        if kind in (None, "pfplock") and uid is None and self.pfplocks.pop(cid, None) is not None:
            n += 1
        return n

    def _start(self, key, fn, workers=None, cid=None):
        if key in self.tasks:
            self.tasks[key].set()
        ev = threading.Event()
        self.tasks[key] = ev
        self.task_defs[key] = (fn, workers, cid)
        n = workers or max(1, min(10, int(self.state.data.get("workers", config.SEND_WORKERS))))   # follows /setworkers
        alive = [n]

        def run():
            try:
                fn(ev)
            except Exception as e:
                if not ev.is_set():
                    self.notify(f"Task {key} stopped on error: {e}")
                ev.set()
            finally:
                alive[0] -= 1
                if alive[0] == 0 and self.tasks.get(key) is ev:
                    self.tasks.pop(key, None)
                    self.task_defs.pop(key, None)
        # Workers must not fire in the same instant: worker i starts i/n of one delay later (plus a little
        # random jitter), so the sends are spread evenly across the delay, never exactly together.
        base = self.account_offset()          # several hosted accounts: each starts ACCOUNT_GAP after the previous one
        slot = config.WORKER_GAP
        for i in range(n):
            off = base + i * slot + random.uniform(0, slot * 0.3)
            threading.Thread(target=lambda off=off: (ev.wait(off), run()), daemon=True).start()

    # ------------------------------------------------------------ gateway events
    async def _on_message(self, m):
        if self.deep_cooled:              # /cool: deep sleep, nothing is answered or sent
            return
        me = self.cl.user.id
        cid, uid = str(m.channel.id), str(m.author.id)
        own = m.author.id == me
        if m.id in self.sent:             # a message this bot itself sent: never treat it as a command
            if own and cid in self.sreact:
                await self._react(cid, m, self.sreact[cid], lambda: cid in self.sreact)
            return

        text0 = (m.content or "").strip()
        early = None                      # a command from the account or an admin starts first, before any other work on this message
        if text0.startswith("!") or (text0.startswith("-") and text0[1:].split(" ")[0].lower() in STOP_KINDS):
            if own or self._is_admin(m.author):
                early = "cmd" if text0.startswith("!") else "stop"
                self.log(f"{text0[:200]}\nby @{m.author.name} in {m.channel}", "▶️" if early == "cmd" else "⏹")
                threading.Thread(target=self._command if early == "cmd" else self._stop_command, args=(m, text0), daemon=True).start()

        # name lock: react to changes only
        want = self.nclocks.get(cid)
        if want is not None:
            try:
                if m.channel.name != want:
                    await m.channel.edit(name=want)
            except Exception as e:
                self.notify(f"Name lock failed: {e}")

        if own:
            # the hosted account typing ! or - commands itself is the main way to use the bot
            if cid in self.sreact:
                await self._react(cid, m, self.sreact[cid], lambda: cid in self.sreact)
            return

        self.latest[(cid, uid)] = m
        if (cid, uid) in self.react:
            await self._react(cid, m, self.react[(cid, uid)], lambda: (cid, uid) in self.react)

        text = (m.content or "").strip()
        is_admin = self._is_admin(m.author)

        if text.startswith("!"):
            if not is_admin:
                self._deny(cid, uid, m, text[1:].split(" ")[0].lower())
            # no return: a command message from a target is still answered by swipe1 / swipe2 / beef below

        if text.startswith("-") and text[1:].split(" ")[0].lower() in STOP_KINDS:
            if not is_admin:
                self._deny(cid, uid, m, "stop")

        if cid in self.swipe2 and uid not in HOSTED_IDS:   # never answer our own other accounts: no reply loops
            threading.Thread(target=self._safe_send, daemon=True,
                             args=(cid, self.numbered(("swipe2", cid), self.swipe2[cid]), m, lambda: cid not in self.swipe2)).start()
        key = (cid, uid)
        if cid in self.beef2 and uid not in HOSTED_IDS:
            line = beef.pick(("b2", cid, uid), text)
            if line:
                threading.Thread(target=self._safe_send, daemon=True,
                                 args=(cid, self.numbered(("autobeef2", cid), line), m, lambda: cid not in self.beef2)).start()
        for name, kind, size in (("beef1", "autobeef1", "short"), ("beef3", "autobeef3", "long")):
            if key in getattr(self, name) and uid not in HOSTED_IDS:      # one reply per new message from that person
                line = beef.pick((kind, cid, uid), text, size)
                if line:
                    threading.Thread(target=self._safe_send, daemon=True,
                                     args=(cid, self.numbered((kind, cid, uid), f"<@{uid}> {line}"), m,
                                           lambda name=name: key not in getattr(self, name))).start()
        if key in self.swipe1 and uid not in HOSTED_IDS:      # one reply per new message from that person
            threading.Thread(target=self._safe_send, daemon=True,
                             args=(cid, self.numbered(("swipe1", cid, uid), f"<@{uid}> {self.swipe1[key]}"), m, lambda: key not in self.swipe1)).start()

    async def _on_channel_update(self, ch):
        """Group chat renamed or its icon changed: put the locked name / icon back."""
        if self.deep_cooled or self.cooling:
            return
        cid = str(ch.id)
        want = self.nclocks.get(cid)
        if want is not None and getattr(ch, "name", None) != want:
            try:
                await ch.edit(name=want)
            except Exception as e:
                self.notify(f"Name lock failed: {e}")
        lock = self.pfplocks.get(cid)
        if lock is not None:
            key = getattr(getattr(ch, "icon", None), "key", None)
            if key != lock["key"] and time.time() - lock["ts"] > 1:
                lock["ts"] = time.time()
                try:
                    await ch.edit(icon=lock["data"])
                except RateLimited as e:
                    self._cool(e)
                except Exception as e:
                    self.notify(f"Icon lock failed: {e}")

    # ------------------------------------------------------------ media and friends (same commands as the Instagram bot)
    async def _send_file_async(self, cid, data, filename, text, ref):
        ch = self.cl.get_channel(int(cid))
        if ch is None:
            ch = await self.cl.fetch_channel(int(cid))
        kw = {}
        if ref is not None:
            kw["reference"] = ref
            kw["mention_author"] = False
        async with self.send_sem:
            m = await ch.send(text or None, file=discord.File(io.BytesIO(data), filename=filename), **kw)
        self.sent[m.id] = 1
        return m.id

    def send_file(self, cid, path_or_bytes, filename, text="", reply_to=None):
        """Upload a file (a path or bytes) to a channel as a reply. Raises with a plain reason if Discord refuses it."""
        data = path_or_bytes if isinstance(path_or_bytes, bytes) else open(path_or_bytes, "rb").read()
        if len(data) > config.FILE_LIMIT:
            raise RuntimeError(f"file is {len(data) / 1048576:.1f} MB, over Discord's limit for this account")
        return self.submit(self._send_file_async(cid, data, filename, text, reply_to)).result(timeout=120)

    def _send_ai(self, cid, question, context, reply_to):
        try:
            answer = ai.ask(question, context)
            self.log(f"!ai {question[:80]!r} -> {len(answer)} chars", "🤖")
            self.send(cid, answer, reply_to=reply_to)
        except Exception as e:
            self.log(f"!ai failed: {type(e).__name__}: {str(e)[:200]}", "❌")
            self.send(cid, f"ai failed: {str(e)[:120]}", reply_to=reply_to)

    def _send_tts(self, cid, text, reply_to):
        path = None
        try:
            with MEDIA_JOBS:
                path = tts.make_voice(text)
            self.send_file(cid, path, "voice.m4a", "", reply_to)
        except Exception as e:
            self.log(f"!tts failed: {type(e).__name__}: {str(e)[:200]}", "❌")
            self.send_box(cid, f"tts failed: {str(e)[:100]}", reply_to)
        finally:
            if path and os.path.exists(path):
                os.remove(path)

    def _send_song(self, cid, query, reply_to):
        path = None
        threading.Thread(target=lambda: self.send(cid, f"🔎 searching: {query[:60]} ...", reply_to=reply_to), daemon=True).start()
        try:
            with MEDIA_JOBS:
                path, title = song.fetch_song(query)
            self.log(f"!song {query!r} -> {title}", "🎵")
            name = re.sub(r"[^\w .-]+", "", title or "song").strip()[:60] or "song"
            self.send_file(cid, path, f"{name}.m4a", f"🎵 {title}"[:300], reply_to)
        except Exception as e:
            self.log(f"!song failed: {type(e).__name__}: {str(e)[:200]}", "❌")
            self.send_box(cid, f"song failed: {str(e)[:100]}", reply_to)
        finally:
            if path and os.path.exists(path):
                os.remove(path)

    async def _fetch_pfp_async(self, who):
        who = str(who).strip()
        user = None
        if who.isdigit():
            user = self.cl.get_user(int(who)) or await self.cl.fetch_user(int(who))
        else:
            n = norm(who)
            user = next((u for u in list(self.cl.users) if norm(u.name) == n or norm(getattr(u, "display_name", "")) == n), None)
        if user is None:
            raise RuntimeError("user not found (use an @mention or their numeric id)")
        asset = user.display_avatar
        data = await asset.with_size(1024).read() if not asset.is_animated() else await asset.read()
        return data, f"{user.name}.{'gif' if asset.is_animated() else 'png'}", user.name

    def fetch_pfp(self, who):
        """Full-size avatar of a user (id or cached name) as (bytes, filename, username)."""
        return self.submit(self._fetch_pfp_async(who)).result(timeout=40)

    def _tg_document(self, chat_id, data, name, caption):
        import requests
        r = requests.post(f"https://api.telegram.org/bot{config.BOT_TOKEN}/sendDocument",
                          data={"chat_id": chat_id, "caption": caption},
                          files={"document": (name, data)}, timeout=60).json()
        if not r.get("ok"):
            raise RuntimeError(f"Telegram refused the picture: {r.get('description', '?')}")

    def send_pfp_telegram(self, who, chat_id):
        data, name, uname = self.fetch_pfp(who)
        self._tg_document(chat_id, data, name, f"@{uname}")

    def _send_pfp(self, cid, who, reply_to):
        try:
            data, name, uname = self.fetch_pfp(who)
        except Exception as e:
            return self.send_box(cid, f"could not get the pfp: {str(e)[:100]}", reply_to)
        done = []
        try:
            self._tg_document(self.tg_owner, data, name, f"@{uname}")
            done.append("Telegram")
        except Exception as e:
            self.log(f"!pfp telegram copy failed: {str(e)[:100]}", "⚠️")
        try:
            self.send_file(cid, data, name, f"@{uname}", reply_to)
            done.append("Discord")
        except Exception as e:
            self.send_box(cid, f"could not send the pfp here: {str(e)[:100]}", reply_to)
        self.log(f"!pfp {uname}: sent to {', '.join(done) or 'nowhere'}", "🖼")

    def follow_user(self, who):
        """Send a friend request (the Discord version of following). who: username or numeric id."""
        async def go():
            w = str(who).lstrip("@").strip()
            target = await self.cl.fetch_user(int(w)) if w.isdigit() else w
            await self.cl.send_friend_request(target)
        self.submit(go()).result(timeout=40)

    # ------------------------------------------------------------ quests
    def autoquest_running(self):
        return bool(self.quest_ev and not self.quest_ev.is_set())

    def stop_autoquest(self):
        if self.autoquest_running():
            self.quest_ev.set()
            self._set_quest_flag(False)
            return True
        return False

    def _set_quest_flag(self, on):
        if self.quest_resume != on:
            self.quest_resume = on
            if self.dir:
                try:
                    self._save()
                except Exception:
                    pass

    def _quest_http(self):
        """Quests get their own event loop thread and their own HTTP client (own session, own rate-limit buckets), so
        their long-running requests never queue behind commands or the gateway connection of the main client."""
        if not getattr(self, "_qloop", None):
            self._qloop = asyncio.new_event_loop()
            threading.Thread(target=self._qloop.run_forever, daemon=True, name="quests").start()
        async def make():
            from discord.http import HTTPClient
            h = HTTPClient(loop=self._qloop, proxy=getattr(self, "proxy", None))
            await h.startup()
            main = getattr(self.cl, "http", None)
            if main is not None and getattr(main, "headers", None):
                h.headers = main.headers             # same browser fingerprint as the logged-in session
            h._token(self.token)
            h.user_id = self.cl.user.id if self.cl and self.cl.user else None
            return h
        if getattr(self, "_qhttp", None) is None or getattr(self, "_qtoken", None) != self.token:
            self._qhttp = asyncio.run_coroutine_threadsafe(make(), self._qloop).result(timeout=30)
            self._qtoken = self.token
        return self._qhttp

    def qsubmit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._qloop)

    def start_autoquest(self, say):
        """Run every open quest one after another in the background; say(text) reports to the chat. Never claims rewards."""
        if self.autoquest_running():
            return "autoquest is already running. Stop it with -autoquest"
        ev = threading.Event()
        self.quest_ev = ev
        self._set_quest_flag(True)

        box = {}

        async def one(q):
            http = box["http"]
            if not q["enrolled"]:
                await quests.enroll(http, q)
            last = [0.0]

            def prog(done, target):
                if time.time() - last[0] > 60:       # a progress line about once a minute
                    last[0] = time.time()
                    say(f"{q['name']}: {done}/{target}s")
            fn = quests.do_video if q["task"] in quests.VIDEO_TASKS else quests.do_play
            return await fn(http, q, ev.is_set, prog)

        def run():
            try:
                for _ in range(60):                  # after a restart the quest run may start before the login is done
                    if self.logged_in and self.token or ev.is_set():
                        break
                    time.sleep(1)
                if ev.is_set():
                    return
                qhttp = box["http"] = self._quest_http()
                gave_up, idle_said = set(), False
                while not ev.is_set():
                    try:
                        allq = self.qsubmit(quests.fetch(qhttp)).result(timeout=40)
                    except Exception as e:
                        say(f"could not read the quest list ({type(e).__name__} {getattr(e, 'status', '')} {str(e)[:100]}), trying again in 5 min")
                        ev.wait(300)
                        continue
                    todo, skipped = quests.todo(allq)
                    todo = [q for q in todo if q["id"] not in gave_up]
                    if not todo:
                        if not idle_said:
                            idle_said = True
                            say("no open quests right now. Staying on: new quests are accepted and run automatically (checked every 30 min). Stop with -autoquest"
                                + (("\nskipped: " + "; ".join(f"{n} ({w})" for n, w in skipped)) if skipped else ""))
                        ev.wait(1800)
                        continue
                    idle_said = False
                    say(f"autoquest: {len(todo)} quest(s), one by one\n" + "\n".join(f"{i}. {q['name']} ({q['task']}, {q['target']}s)" for i, q in enumerate(todo, 1))
                        + (("\nskipped: " + "; ".join(f"{n} ({w})" for n, w in skipped)) if skipped else ""))
                    finished = []
                    for q in todo:
                        if ev.is_set():
                            break
                        say(f"starting: {q['name']}")
                        ok = None
                        for attempt in range(1, 6):          # a dropped connection is retried from the progress Discord saved
                            try:
                                ok = self.qsubmit(one(q)).result(timeout=q["target"] + 900)
                                break
                            except Exception as e:
                                if ev.is_set():
                                    break
                                st = getattr(e, "status", None)
                                why = f"{type(e).__name__}{f' {st}' if st else ''}: {str(e)[:160]}"
                                if st == 401 and box["http"] is not self.cl.http:
                                    say(f"{q['name']}: quest connection got 401, switching to the main connection")
                                    box["http"] = qhttp = self.cl.http
                                    continue
                                if st in (400, 401, 403, 404) or attempt == 3:     # retrying cannot fix these
                                    say(f"{q['name']} failed: {why}")
                                    gave_up.add(q["id"])
                                    break
                                if attempt == 1:
                                    say(f"{q['name']}: {why}, retrying from the saved progress (up to 3 times)")
                                ev.wait(30)
                                try:
                                    fresh = self.qsubmit(quests.fetch(qhttp)).result(timeout=40)
                                    q.update(next((f for f in fresh if f["id"] == q["id"]), q))
                                except Exception:
                                    pass
                        if ok:
                            finished.append(q["name"])
                            say(f"done: {q['name']}. Claim the reward yourself on the Quests page.")
                        time.sleep(random.uniform(2, 5))
                    if not ev.is_set():
                        say(f"autoquest finished {len(finished)}/{len(todo)}. Claim your rewards on the Quests page.")
                        if not finished:
                            ev.wait(300)
                say("autoquest stopped")
            except Exception as e:
                say(f"autoquest failed: {type(e).__name__}: {str(e)[:160]}")
            finally:
                if self.quest_ev is ev:
                    self._set_quest_flag(False)
                ev.set()
        threading.Thread(target=run, daemon=True).start()
        return "autoquest started. It accepts every open quest, runs them one by one (videos and games) and keeps watching for new ones. Stop with -autoquest"

    def unfollow_running(self):
        return bool(self.unfollow_ev and not self.unfollow_ev.is_set())

    def stop_unfollow(self):
        if self.unfollow_running():
            self.unfollow_ev.set()
            return True
        return False

    def unfollow_status(self):
        st = self.unfollow_stats
        if not st:
            return f"@{self.username}: no unfriend job."
        left = "running" if self.unfollow_running() else "stopped/finished"
        mins = max(1, int((time.time() - st["started"]) / 60))
        return f"@{self.username}: unfriending {left}, {st['done']} removed, {st['failed']} failed, {mins} min."

    def start_unfollow(self, report):
        """Slowly remove every friend of this account (the Discord version of unfollowing), about UNFOLLOW_PER_HOUR
        an hour with random spacing. report(text) gets progress."""
        if not self.cl or self.deep_cooled:
            return f"@{self.username}: account is not active."
        if self.unfollow_running():
            return f"@{self.username}: already running ({self.unfollow_stats['done']} done)."
        ev = threading.Event()
        self.unfollow_ev = ev
        self.unfollow_stats = {"done": 0, "failed": 0, "started": time.time()}
        threading.Thread(target=self._unfollow_loop, args=(ev, report), daemon=True).start()
        return (f"@{self.username}: removing friends, about {max(1, config.UNFOLLOW_PER_HOUR)}/hour. "
                f"Stop with -unfollow or /stopunfollow @{self.username}.")

    def _unfollow_loop(self, ev, report):
        st = self.unfollow_stats
        gap = 3600.0 / max(1, config.UNFOLLOW_PER_HOUR)
        self.log(f"unfriend started at ~{config.UNFOLLOW_PER_HOUR}/h", "➖")
        try:
            friends = [r for r in list(self.cl.friends)]
            report(f"@{self.username}: {len(friends)} friends to remove.")
            for rel in friends:
                if ev.is_set():
                    break
                try:
                    self.submit(rel.delete()).result(timeout=40)
                    st["done"] += 1
                except RateLimited:
                    report(f"@{self.username}: Discord is limiting the account, resting {config.UNFOLLOW_LIMIT_PAUSE // 60} min.")
                    if ev.wait(config.UNFOLLOW_LIMIT_PAUSE):
                        break
                except Exception as e:
                    st["failed"] += 1
                    self.log(f"unfriend failed: {type(e).__name__}: {str(e)[:100]}", "⚠️")
                if ev.wait(gap * random.uniform(0.7, 1.3)):
                    break
            report(f"@{self.username}: unfriend finished. {st['done']} removed, {st['failed']} failed.")
        except Exception as e:
            report(f"@{self.username}: unfriend stopped: {type(e).__name__}: {str(e)[:100]}")
        finally:
            ev.set()

    # ------------------------------------------------------------ status (playing / listening / watching ...)
    @staticmethod
    def _migrate(p):
        """Older saves held one activity (kind/name/pic/since or songs). Now every kind has its own slot in p['acts'],
        so Playing and Listening can be on at the same time."""
        if p and "acts" not in p:
            p = dict(p)
            kind = p.pop("kind", None)
            slot = {k: p.pop(k) for k in ("name", "pic", "since", "songs", "idx", "started") if k in p}
            p["acts"] = {kind: slot} if kind and slot.get("name") else {}
        return p

    def _music_slot(self):
        s = (self.presence.get("acts") or {}).get("listening")
        return s if s and s.get("songs") else None

    def _music_pos(self):
        """(song, start_ms) for right now. The position comes from the wall clock, so after a reconnect or a bot restart
        the bar continues where it would be (and moves on to the next song if the current one ended meanwhile)."""
        p = self._music_slot()
        songs = p["songs"]
        now = int(time.time() * 1000)
        started = p.get("started") or now
        idx = p.get("idx", 0) % len(songs)
        total = sum(x["millis"] for x in songs)
        started += ((now - started) // total) * total if now - started >= total else 0     # skip whole laps
        while now - started >= songs[idx]["millis"]:
            started += songs[idx]["millis"]
            idx = (idx + 1) % len(songs)
        p["idx"], p["started"] = idx, started
        return songs[idx], started

    async def _art(self, art):
        if art and "cdn.discordapp.com" not in art:     # arbitrary urls must go through Discord's media proxy
            try:
                return (await self.cl.proxy_external_application_assets(presence.APPLE_APP_ID, art))[0]
            except Exception as e:
                self.log(f"picture proxy failed: {type(e).__name__}: {str(e)[:100]}", "⚠️")
                return None
        return art

    async def _apply_presence(self):
        """Send every active slot at once (Playing + Listening + ...) together with the online dot."""
        p = self.presence
        acts = []
        for kind, a in (p.get("acts") or {}).items():
            try:
                if a.get("songs"):
                    song, started = self._music_pos()
                    acts.append(presence.build_music(song, await self._art(song.get("art")), started))
                    continue
                since = a.get("since")
                if not since:
                    since = a["since"] = int(time.time() * 1000)
                pic = a.get("pic") or {}
                art = await self._art(pic.get("art"))
                if art:
                    acts.append(presence.build_with_art(kind, a["name"], pic, art, since))
                else:
                    acts.append(presence.build(kind, a["name"], since))
            except Exception as e:
                self.log(f"{kind} status skipped: {type(e).__name__}: {str(e)[:100]}", "⚠️")
        status = presence.STATUSES.get(p.get("status") or "online", discord.Status.online)
        await self.cl.change_presence(activities=acts, status=status)

    def set_music(self, query):
        """Listening to Apple Music with cover art and a progress bar. query: one song, or several separated by |
        (they play one after another, then start over)."""
        names = [q.strip() for q in query.split("|") if q.strip()][:10]
        if not names:
            raise ValueError("give a song name, for example !applemusic Blinding Lights")
        songs = [presence.lookup_song(n) for n in names]
        new = dict(self.presence)
        new["acts"] = dict(new.get("acts") or {})
        new["acts"]["listening"] = {"name": "Apple Music", "songs": songs, "idx": 0, "started": int(time.time() * 1000)}
        self.presence = new
        self.submit(self._apply_presence()).result(timeout=40)
        if self.dir:
            self._save()
        self._music_gen += 1
        threading.Thread(target=self._music_loop, args=(self._music_gen,), daemon=True).start()
        return self.presence_text()

    def _music_loop(self, gen):
        """Keeps the progress bar moving: when a song's length is over, the next song (or the same one again) starts."""
        while gen == self._music_gen:
            if not self._music_slot():
                return
            song, started = self._music_pos()
            time.sleep(max(1.0, (started + song["millis"]) / 1000.0 - time.time()))      # until THIS song really ends
            if gen != self._music_gen or not self.cl:
                return
            try:
                self.submit(self._apply_presence()).result(timeout=40)
            except Exception as e:
                self.log(f"music presence refresh failed: {type(e).__name__}: {str(e)[:100]}", "⚠️")

    def set_presence(self, kind=None, name=None, status=None, clear=False):
        """Change the shown status and remember it. kind in presence.KINDS with a name, and/or status in
        presence.STATUSES. A kind only replaces its own slot, so !playing and !listening show together.
        clear=True removes every activity (and goes back to online)."""
        if kind is not None and kind not in presence.KINDS:
            raise ValueError(f"kind must be one of: {', '.join(presence.KINDS)}")
        if status is not None and status not in presence.STATUSES:
            raise ValueError(f"status must be one of: {', '.join(presence.STATUSES)}")
        new = {} if clear else dict(self.presence)
        acts = dict(new.get("acts") or {})
        if clear:
            acts = {}
            self._music_gen += 1
        if kind is not None:
            if kind == "listening":
                self._music_gen += 1                # a plain listening status replaces the Apple Music one
            nm = presence.resolve(kind, name)
            if not nm:
                raise ValueError("give a name, for example Valorant")
            slot = {"name": nm, "since": int(time.time() * 1000)}
            try:                                    # picture + timer; a missing picture just means text only
                slot["pic"] = presence.find_picture(kind, nm)
            except Exception as e:
                slot["pic"] = {}
                self.log(f"picture lookup failed: {type(e).__name__}: {str(e)[:100]}", "⚠️")
            acts[kind] = slot
        new["acts"] = acts
        if status is not None:
            new["status"] = status
        self.presence = new
        self.submit(self._apply_presence()).result(timeout=30)
        if self.dir:
            self._save()
        return self.presence_text()

    def presence_text(self):
        p = self.presence
        if not p:
            return f"@{self.username}: no custom status (online)"
        parts = []
        for kind, a in (p.get("acts") or {}).items():
            if a.get("songs"):
                s = a["songs"][a.get("idx", 0) % len(a["songs"])]
                parts.append(f"listening to Apple Music: {s['title']} - {s['artist']}" + (f" (+{len(a['songs']) - 1} more)" if len(a["songs"]) > 1 else ""))
            else:
                parts.append(f"{kind} {a['name']}" + (" (with picture)" if (a.get("pic") or {}).get("art") else ""))
        return f"@{self.username}: {' + '.join(parts) or 'no activity'}, {p.get('status', 'online')}"

    def _deny(self, cid, uid, m, word):
        """Tell a non-admin who tried a real command that they can't (not for random '!text')."""
        if word != "stop" and word not in IG_COMMANDS:
            return
        now = time.time()
        with _CLAIM_LOCK:
            if now - _DENIED_AT.get((cid, uid), 0) < DENIED_COOLDOWN:
                return
            _DENIED_AT[(cid, uid)] = now
        self.log(f"blocked !{word} from non-admin {uid} in channel {cid}", "🚫")
        threading.Thread(target=self._safe_send, daemon=True, args=(cid, DENIED, m, None)).start()

    def _safe_send(self, cid, text, reply_to, cancelled):
        try:
            if text is not DENIED:                      # replies from several accounts are spread, not simultaneous
                time.sleep(self.account_offset())
            self.send(cid, text, reply_to=reply_to, cancelled=cancelled)
        except Exception as e:
            self.notify(f"could not send: {e}")

    def _chat_list(self):
        """Group chats and DMs first (newest first), then server text channels. Numbers are stable only within one listing."""
        out = []
        for ch in sorted(getattr(self.cl, "private_channels", []) or [], key=lambda c: -(getattr(c, "last_message_id", 0) or 0)):
            names = getattr(ch, "name", None) or ", ".join(u.name for u in (getattr(ch, "recipients", None) or [getattr(ch, "recipient", None)]) if u)
            out.append((ch, ("group" if self._is_group(ch) else "dm") + ": " + (names or str(ch.id))))
        return out

    def _chats_text(self):
        rows = self._chat_list()[:40]
        if not rows:
            return "no chats found"
        return "chats (use the number or the id with !gc):\n" + "\n".join(f"{i}. {label} ({ch.id})" for i, (ch, label) in enumerate(rows, 1)) \
            + "\n\nserver channels work too: !gc <channel id> !command"

    def _resolve_channel(self, ref):
        ref = ref.strip().strip("<#>")
        rows = self._chat_list()
        if ref.isdigit() and len(ref) < 4 and 1 <= int(ref) <= len(rows[:40]):
            return rows[int(ref) - 1][0]
        if ref.isdigit():
            ch = self.cl.get_channel(int(ref))
            if ch is None:
                try:
                    ch = self.submit(self.cl.fetch_channel(int(ref))).result(timeout=20)
                except Exception:
                    ch = None
            return ch
        low = ref.lower().lstrip("#")
        for ch, label in rows:
            if low in label.lower():
                return ch
        for ch in self.cl.get_all_channels():
            if getattr(ch, "name", "").lower() == low:
                return ch
        return None

    def _is_admin(self, author):
        if str(author.id) == self.owner_id:
            return True
        admins = self.state.data.get(f"ig_admins:{self.owner_id}", []) \
            + self.state.data.get(f"ig_admins_tg:{self.tg_owner}", [])      # set with /add in Telegram: also covers accounts hosted later
        return norm(author.name) in [norm(a) for a in admins]

    def _is_tg_admin(self, author):
        """Admins added from Telegram with /add: the only ones (besides the account itself) who may pause/resume it."""
        return norm(author.name) in [norm(a) for a in self.state.data.get(f"ig_admins_tg:{self.tg_owner}", [])]

    async def _fetch(self, cid, mid):
        ch = self.cl.get_channel(int(cid)) or await self.cl.fetch_channel(int(cid))
        return await ch.fetch_message(int(mid))

    def _ref_message(self, m):
        """The message a command replies to, as a real Message object (None if it was deleted)."""
        if not m.reference or not m.reference.message_id:
            return None
        target = m.reference.cached_message or m.reference.resolved
        if isinstance(target, discord.Message):
            return target
        try:                     # resolved can be a DeletedReferencedMessage stub, so fetch the real one
            return self.submit(self._fetch(m.channel.id, m.reference.message_id)).result(timeout=30)
        except Exception:
            return None

    def _people(self, m):
        """Everyone we can resolve a @name against: server members, or the DM / group participants,
        plus anyone seen talking in this channel."""
        ppl = []
        if m.guild:
            ppl += list(m.guild.members)
        ch = m.channel
        ppl += list(getattr(ch, "recipients", None) or [])
        if getattr(ch, "recipient", None):
            ppl.append(ch.recipient)
        if self.cl and self.cl.user:
            ppl.append(self.cl.user)
        cid = str(ch.id)
        ppl += [msg.author for (c, _), msg in list(self.latest.items()) if c == cid]
        return ppl

    def account_offset(self):
        """This account's place among the hosted accounts, as a small delay, so accounts never fire together."""
        try:
            return ALL_ENGINES.index(self) * config.ACCOUNT_GAP
        except ValueError:
            return 0.0

    @staticmethod
    def _is_group(ch):
        return type(ch).__name__ == "GroupChannel"

    @staticmethod
    def _can_rename(ch):
        """Server channels and group DMs have a name; a 1-to-1 DM does not."""
        return hasattr(ch, "name") and not getattr(ch, "recipient", None) and type(ch).__name__ != "DMChannel"

    @staticmethod
    def _uid_of(members, name, m=None):
        if m is not None:                       # real @mentions work even if the member list is not loaded
            mm = re.fullmatch(r"<@!?(\d+)>", name.strip())
            if mm:
                return mm.group(1)
            for u in m.mentions:
                if norm(u.name) == norm(name):
                    return str(u.id)
        n = norm(name)
        for member in members:
            if norm(member.name) == n or norm(getattr(member, "display_name", "")) == n:
                return str(member.id)
        return None

    # ------------------------------------------------------------ commands
    def _command(self, m, text):
        cid = str(m.channel.id)
        parts = text.split()
        cmd = parts[0][1:].lower()
        args = parts[1:]
        rest = text[len(parts[0]):].strip()
        is_owner = str(m.author.id) == self.owner_id

        def say(t, reply=m):
            self.send(cid, t, reply_to=reply)

        sink = []

        def box(t, reply=m):
            self.send_box(cid, t, reply_to=reply, sink=sink)

        try:
            if cmd == "chats":
                return box(self._chats_text())
            if cmd == "gc":
                tgt = self._resolve_channel(args[0]) if args else None
                inner = text[len(parts[0]) + 1 + len(args[0]):].strip() if args else ""
                if not tgt or not inner.startswith("!") or inner[1:].split(" ")[0].lower() in ("gc", ""):
                    return box("usage: !gc <number|channel id|name> !command   (see !chats)")
                return self._command(_Remote(m, tgt), inner)
            if cmd == "menu":
                if claim(cid, ("menu", m.id)):
                    box(IG_MENU)
            elif cmd == "ping":
                box(self.ping_text())
            elif cmd == "status":
                box("『 📊 𝗦𝗧𝗔𝗧𝗨𝗦 』\n━━━━━━━━━━━━\n" + self.status_text(cid))
            elif cmd == "stopall":
                n = self.stopchat(cid)          # only this channel; Telegram /stopall stops everything
                box(f"stopped everything in this channel ({n})")
            elif cmd == "setdelay":
                box(self.set_chat_delay(cid, args[0] if args else ""))
            elif cmd in ("add", "dis"):
                if not args:
                    return box(f"usage: !{cmd} @username")
                box(self.state.set_admin(f"ig_admins:{self.owner_id}", args[0], cmd == "add"))
            elif cmd == "kick":
                if not args:
                    return box("usage: !kick @username")
                uid = self._uid_of(self._people(m), args[0], m)
                if not uid:
                    return box("user not found in this chat (try a real @mention)")
                if uid in HOSTED_IDS:
                    return box("can't kick a hosted account")
                if m.guild:
                    target = m.guild.get_member(int(uid))
                    if not target:
                        return box("user not found in this server (try a real @mention)")
                    self.submit(target.kick(reason="vion's bot")).result(timeout=30)
                elif self._is_group(m.channel):
                    target = next((u for u in m.channel.recipients if str(u.id) == uid), None)
                    if not target:
                        return box("user not found in this group chat")
                    self.submit(m.channel.remove_recipients(target)).result(timeout=30)
                else:
                    return box("kick works in a server or a group chat")
                box(f"kicked {args[0]}")
            elif cmd == "swipe":
                if not rest:
                    return box("usage: !swipe <text> (as a reply to a message)")
                target = self._ref_message(m)
                if not target:
                    return box("reply to a message with !swipe <text>")
                box(f"swipe started on @{target.author.name}'s message\n"
                    f"text: {rest}\n"
                    f"delay: {self.delay(cid)}s\nauthor: @{self.username}\n\nstop with -swipe")

                self.counts[("swipe", cid)] = itertools.count(1)

                def loop(ev):
                    while not ev.is_set():
                        t0 = time.monotonic()      # the delay is the gap between STARTS, so time spent sending counts toward it
                        self.send(cid, self.numbered(("swipe", cid), rest), reply_to=target, cancelled=ev.is_set)
                        ev.wait(max(0.0, self.delay(cid) - (time.monotonic() - t0)))
                self._start(("swipe", cid), loop, cid=cid)
            elif cmd == "games":
                box(presence.games_text())
            elif cmd == "applemusic" or (cmd == "listening" and rest.lower().startswith("apple music")):
                q = rest if cmd == "applemusic" else rest[len("apple music"):].strip()
                if not q:
                    return box("usage: !applemusic <song>  or  !applemusic <song> | <song> | ...")
                box(self.set_music(q))
            elif cmd in presence.KINDS:
                if not rest:
                    return box(f"usage: !{cmd} <name or number>  (!games lists famous ones)")
                box(self.set_presence(kind=cmd, name=rest))
            elif cmd in presence.STATUSES:
                box(self.set_presence(status=cmd))
            elif cmd == "clearpresence":
                box(self.set_presence(clear=True))
            elif cmd == "tts":
                if not rest:
                    return box("usage: !tts <text>")
                threading.Thread(target=self._send_tts, args=(cid, rest[:1000], m), daemon=True).start()
            elif cmd == "ai":
                if not rest:
                    return box("usage: !ai <question>")
                tgt = self._ref_message(m)
                threading.Thread(target=self._send_ai, args=(cid, rest[:2000], (tgt.content if tgt else None) or None, m), daemon=True).start()
            elif cmd == "song":
                if not rest:
                    return box("usage: !song <song name>")
                threading.Thread(target=self._send_song, args=(cid, rest[:150], m), daemon=True).start()
            elif cmd == "pfp":
                if not args:
                    return box("usage: !pfp @username")
                who = self._uid_of(self._people(m), args[0], m) or args[0].lstrip("@")
                threading.Thread(target=self._send_pfp, args=(cid, who, m), daemon=True).start()
            elif cmd == "follow":
                if not args:
                    return box("usage: !follow <username>  (all accounts)  or  !follow <username> <bot username>  (one account)")
                if not claim(cid, ("follow", m.id)):          # one account runs it for everyone
                    return
                who, only = args[0].lstrip("@"), (args[1].lstrip("@") if len(args) > 1 else "")
                live = [e for e in list(ALL_ENGINES) if e.cl and not e.deep_cooled]
                group = [e for e in live if norm(e.username) == norm(only)] if only else live
                if not group:
                    return box(f"no active hosted account @{only}" if only else "no active hosted accounts")
                box(f"sending a friend request to {who} from {len(group)} account(s)...")

                def run_follow():
                    ok, bad = [], []
                    for i, e in enumerate(group):
                        if i:
                            time.sleep(random.uniform(3, 6))
                        try:
                            e.follow_user(who)
                            ok.append("@" + e.username)
                        except Exception as ex:
                            bad.append(f"@{e.username} ({type(ex).__name__}: {str(ex)[:80]})")
                    self.send_box(cid, "requested: " + (", ".join(ok) or "none") + ("\nfailed: " + "; ".join(bad) if bad else ""), m)
                threading.Thread(target=run_follow, daemon=True).start()
            elif cmd == "approve":
                def run_approve():
                    n, bad = 0, 0
                    try:
                        rels = getattr(self.cl, "relationships", None) or getattr(self.cl.user, "relationships", [])
                        incoming = [r for r in rels if getattr(r.type, "name", "") == "incoming_request"]
                    except Exception:
                        incoming = []
                    for r in incoming:
                        try:
                            self.submit(r.accept()).result(timeout=30)
                            n += 1
                        except Exception as ex:
                            bad += 1
                            self.log(f"approve failed for {getattr(r.user, 'name', '?')}: {type(ex).__name__}: {str(ex)[:150]}", "❌")
                        time.sleep(random.uniform(0.5, 1.2))
                    self.send_box(cid, f"accepted {n} friend request(s)" + (f", failed {bad}" if bad else ""), m)
                box("accepting every pending friend request...")
                threading.Thread(target=run_approve, daemon=True).start()
            elif cmd == "autoquest":
                box(self.start_autoquest(lambda t: self.send_box(cid, t)))
            elif cmd == "unfollow":
                only = (args[0] if args else "").lstrip("@") or self.username
                if not claim(cid, ("unfollow", m.id)):
                    return
                group = [e for e in list(ALL_ENGINES) if e.cl and norm(e.username) == norm(only)]
                if not group:
                    return box(f"no active hosted account @{only}")
                if len(args) > 1 and args[1].lower() == "status":
                    return box(group[0].unfollow_status())
                box(group[0].start_unfollow(lambda t: self.send_box(cid, t, m)))
            elif cmd == "autobeef":
                target = self._ref_message(m)
                if not target:
                    return box("reply to someone's message with !autobeef")
                if not beef.lines():
                    return box("beef_lines.txt is missing")
                tuid = str(target.author.id)
                box(f"autobeef started on @{target.author.name}'s message\n"
                    f"small lines that fit what they said\ndelay: {self.delay(cid)}s\nauthor: @{self.username}\n\nstop with -autobeef")
                self.counts[("autobeef", cid)] = itertools.count(1)

                def loop(ev):
                    while not ev.is_set():
                        t0 = time.monotonic()      # the delay is the gap between STARTS, so time spent sending counts toward it
                        seen = self.latest.get((cid, tuid))
                        line = beef.pick(("b0", cid, tuid), (seen.content if seen else target.content) or "")
                        if line:
                            self.send(cid, self.numbered(("autobeef", cid), line), reply_to=target, cancelled=ev.is_set)
                        ev.wait(max(0.0, self.delay(cid) - (time.monotonic() - t0)))
                self._start(("autobeef", cid), loop, cid=cid)
            elif cmd in ("autobeef1", "autobeef3"):
                if not args:
                    return box(f"usage: !{cmd} @username")
                uid = self._uid_of(self._people(m), args[0], m)
                if not uid:
                    return box("user not found in this chat (try a real @mention)")
                if not beef.lines():
                    return box("beef_lines.txt is missing")
                getattr(self, "beef1" if cmd == "autobeef1" else "beef3")[(cid, uid)] = True
                self.counts[(cmd, cid, uid)] = itertools.count(1)
                box(f"{cmd} started on {args[0]}\n"
                    f"replies once to each new message from them with a {'small' if cmd == 'autobeef1' else 'big'} line\n"
                    f"author: @{self.username}\n\nstop with -{cmd} {args[0]}")
            elif cmd == "autobeef2":
                if not beef.lines():
                    return box("beef_lines.txt is missing")
                self.beef2[cid] = True
                self.counts[("autobeef2", cid)] = itertools.count(1)
                box(f"autobeef2 started in this channel\nreplies to every new message with a small line that fits it\n"
                    f"author: @{self.username}\n\nstop with -autobeef2")
            elif cmd == "swipe1":
                if len(args) < 2:
                    return box("usage: !swipe1 @username <text>")
                uid = self._uid_of(self._people(m), args[0], m)
                if not uid:
                    return box("user not found in this chat (try a real @mention)")
                self.swipe1[(cid, uid)] = text.split(None, 2)[2]
                self.counts[("swipe1", cid, uid)] = itertools.count(1)
                box(f"swipe1 started on {args[0]}\n"
                    f"text: {self.swipe1[(cid, uid)]}\n"
                    f"replies once to each new message from them\nauthor: @{self.username}\n\nstop with -swipe1 {args[0]}")
            elif cmd == "swipe2":
                if not rest:
                    return box("usage: !swipe2 <text>")
                self.swipe2[cid] = rest
                self.counts[("swipe2", cid)] = itertools.count(1)
                box(f"swipe2 started in this channel\n"
                    f"text: {rest}\n"
                    f"delay: {self.delay(cid)}s\nauthor: @{self.username}\n\nstop with -swipe2")
            elif cmd == "sreact":
                if not args:
                    return box("usage: !sreact <emoji>")
                self.sreact[cid] = args[0]
                box(f"sreact started in this channel\n"
                    f"emoji: {args[0]}\nauthor: @{self.username}\n\nstop with -sreact")
            elif cmd == "react":
                if not args:
                    return box("usage: !react <emoji> (as a reply to the person's message)")
                target = self._ref_message(m)
                if not target:
                    return box("reply to that person's message with !react <emoji>")
                uid = str(target.author.id)
                self.react[(cid, uid)] = args[0]
                box(f"react started on {target.author.name}\n"
                    f"emoji: {args[0]}\nauthor: @{self.username}\n\nstop with -react")
            elif cmd == "nclock":
                if not rest:
                    return box("usage: !nclock <text>")
                if not self._can_rename(m.channel):
                    return box("name lock works in server channels and group chats")
                name = self.clean_name(rest)
                if ("nc", cid) in self.tasks:            # a rename loop would fight the lock
                    self.tasks.pop(("nc", cid)).set()
                self.nclocks[cid] = name
                if m.channel.name != name:
                    self.submit(m.channel.edit(name=name)).result(timeout=30)
                box(f"name locked\n"
                    f"name: {name}\nauthor: @{self.username}\n\nstop with -nclock")
            elif cmd == "nc":
                if not rest:
                    return box("usage: !nc <text>")
                if not self._can_rename(m.channel):
                    return box("name changer works in server channels and group chats")
                self.nclocks.pop(cid, None)               # the lock would fight the loop
                base = self.clean_name(rest) if m.guild else rest.strip()   # group chats keep your text as typed
                counter = itertools.count()
                base_part = base[:max(1, config.NAME_LIMIT - 3)]
                box(f"nc started in this channel\n"
                    f"base: {base}\ndelay: {self.delay(cid)}s\nauthor: @{self.username}\n\nstop with -nc")

                def loop(ev):
                    while not ev.is_set():
                        t0 = time.monotonic()      # the delay is the gap between STARTS, so time spent sending counts toward it
                        # hearts are kept in the name (clean_name would strip them and the name would never change)
                        name = f"{base_part} {NC_HEARTS[next(counter) % len(NC_HEARTS)]}"
                        try:
                            if ev.is_set():
                                return
                            fut = self.submit(m.channel.edit(name=name))
                            try:
                                fut.result(timeout=60)
                            except concurrent.futures.TimeoutError:
                                fut.cancel()          # a stuck edit must not stay queued behind the next ones
                                raise
                        except RateLimited as e:
                            self._cool(e)
                            return
                        except Exception as e:
                            self.log(f"rename failed: {e}", "❌")
                        ev.wait(max(0.0, self.delay(cid) - (time.monotonic() - t0)))
                self._start(("nc", cid), loop, cid=cid)      # workers follow /setworkers
            elif cmd == "pfplock":
                if not self._is_group(m.channel):
                    return box("icon lock works in group chats")
                ch = m.channel
                if not ch.icon:
                    return box("couldn't read this group's current icon (does it have one?)")
                data = self.submit(ch.icon.read()).result(timeout=30)
                self.pfplocks[cid] = {"data": data, "key": ch.icon.key, "ts": 0}
                box(f"group icon locked\nauthor: @{self.username}\n\nstop with -pfplock")
            elif cmd in ("stopbot", "startbot"):
                if not (is_owner or self._is_tg_admin(m.author)):
                    box("only the account itself or an admin added with /add in Telegram can do this")
                elif not args or args[0].lstrip("@").lower() == (self.username or "").lower():
                    if cmd == "stopbot":
                        n = self.pause()
                        box(f"⏸ @{self.username}: paused {n} task(s). !startbot resumes them" if n else f"@{self.username}: nothing running")
                    else:
                        n = self.resume()
                        box(f"▶️ @{self.username}: resumed {n} task(s)" if n else
                            f"@{self.username}: nothing paused" + (" (in deep sleep)" if self.cooling else ""))
                # else: addressed to another hosted account, which answers
            elif cmd == "setworkers":
                box(apply_workers(self.state, args[0] if args else ""))
            elif cmd == "addbots":
                if not self._is_group(m.channel):
                    return box("addbots works in group chats")
                if not claim(cid, ("addbots", m.id)):
                    return
                with _CLAIM_LOCK:
                    if cid in _ADDING:
                        return box("already adding accounts to this chat, wait for it to finish")
                    _ADDING.add(cid)
                have = {str(u.id) for u in m.channel.recipients} | {self.owner_id}
                todo = [e for e in list(ALL_ENGINES)
                        if e.tg_owner == self.tg_owner and e.cl and e.owner_id not in have]
                if not todo:
                    with _CLAIM_LOCK:
                        _ADDING.discard(cid)
                    return box("all your hosted accounts are already in this chat")
                box(f"adding {len(todo)} hosted account(s)...")

                def run_ab():
                    ok, bad = [], []
                    for i, e in enumerate(todo):
                        if i:
                            time.sleep(random.uniform(2, 4))
                        try:
                            user = self.submit(self.cl.fetch_user(int(e.owner_id))).result(timeout=30)
                            self.submit(m.channel.add_recipients(user)).result(timeout=30)
                            ok.append("@" + e.username)
                        except Exception as ex:
                            bad.append("@" + e.username)
                            self.log(f"addbots could not add @{e.username}: {type(ex).__name__}: {str(ex)[:200]}", "❌")
                    with _CLAIM_LOCK:
                        _ADDING.discard(cid)
                    sink2 = []
                    self.send_box(cid, "added: " + (", ".join(ok) or "none") +
                                  ("\nfailed: " + ", ".join(bad) + " (this account must be friends with them)" if bad else ""),
                                  reply_to=m, sink=sink2)
                threading.Thread(target=run_ab, daemon=True).start()
            elif cmd == "addmem":
                uname = (args[0] if args else "").lstrip("@")
                if not uname:
                    return box("usage: !addmem <username>")
                if not self._is_group(m.channel):
                    return box("addmem works in group chats")
                uid = self._uid_of(self._people(m), uname, m)
                if not uid and uname.isdigit():
                    uid = uname
                if not uid:                                      # friends list, matched by username
                    for rel in list(self.cl.friends):
                        if norm(rel.user.name) == norm(uname):
                            uid = str(rel.user.id)
                            break
                if uid:
                    try:
                        user = self.submit(self.cl.fetch_user(int(uid))).result(timeout=30)
                        self.submit(m.channel.add_recipients(user)).result(timeout=30)
                        return box(f"added @{user.name}")
                    except Exception as ex:
                        self.log(f"addmem {uname} failed: {type(ex).__name__}: {str(ex)[:300]}", "❌")
                box(f"couldn't add @{uname} (this account must be friends with them and they must exist)")
            elif cmd == "kickbanned":
                ch = m.channel
                if m.guild:
                    members = list(m.guild.members)
                elif self._is_group(ch):
                    members = list(ch.recipients)
                else:
                    return box("kickbanned works in a server or a group chat")
                gone = [u for u in members if is_deleted(u) and str(u.id) not in HOSTED_IDS
                        and str(u.id) != self.owner_id]
                if not gone:
                    return box("no deleted accounts found")
                kicked, failed = [], []
                for u in gone:                     # one at a time: a single failure must not stop the rest
                    try:
                        if m.guild:
                            self.submit(u.kick(reason="vion's bot")).result(timeout=30)
                        else:
                            self.submit(ch.remove_recipients(u)).result(timeout=30)
                        kicked.append(u.name)
                    except Exception as ex:
                        failed.append(u.name)
                        self.log(f"kickbanned could not remove {u.name}: {type(ex).__name__}: {str(ex)[:200]}", "❌")
                    time.sleep(random.uniform(1, 2))
                box(f"found {len(gone)} deleted: kicked {len(kicked)}" + (f", failed {len(failed)}: " + ", ".join(failed) if failed else ""))
            elif cmd == "attack":

                if not args:
                    return box("usage: !attack @username")
                uid = self._uid_of(self._people(m), args[0], m)
                if not uid:
                    return box("user not found in this chat (try a real @mention)")
                if not self.state["attacks"]:
                    return box("no attack texts saved. Use /add attack <text> in Telegram")
                box(f"attack started on {args[0]}\n"
                    f"texts: {len(self.state['attacks'])}\ndelay: {self.delay(cid)}s\n"
                    f"author: @{self.username}\n\nstop with -attack {args[0]}")

                counter = itertools.count()
                self.counts[("attack", cid, uid)] = itertools.count(1)

                def loop(ev):
                    while not ev.is_set():
                        t0 = time.monotonic()      # the delay is the gap between STARTS, so time spent sending counts toward it
                        texts = self.state["attacks"]
                        if not texts:
                            return
                        tgt = self.latest.get((cid, uid))
                        if tgt:
                            self.send(cid, self.numbered(("attack", cid, uid), f"<@{uid}> {texts[next(counter) % len(texts)]}"), reply_to=tgt, cancelled=ev.is_set)
                        ev.wait(max(0.0, self.delay(cid) - (time.monotonic() - t0)))
                self._start(("attack", cid, uid), loop, cid=cid)
            else:
                box("unknown command. Try !menu")
        except Exception as e:
            self.log(f"command failed: {text[:100]}\n{type(e).__name__}: {e}", "❌")
            box(f"error: {e}")

    def _stop_command(self, m, text):
        """-swipe / -swipe1 [@user] / -attack [@user] / -nclock: stop one kind of command in this channel."""
        cid = str(m.channel.id)
        parts = text.split()
        kind = parts[0][1:].lower()
        uid = None
        if kind == "react" and len(parts) == 1:
            target = self._ref_message(m)
            uid = str(target.author.id) if target else None
        elif len(parts) > 1 and kind in ("swipe1", "attack", "react", "autobeef1", "autobeef3"):
            uid = self._uid_of(self._people(m), parts[1], m)
            if not uid:
                return self._stop_reply(cid, m, "user not found in this chat (try a real @mention)")
        n = self.stopchat(cid, kind, uid)
        self._stop_reply(cid, m, (f"stopped {kind}" + (" for that person" if uid else "")) if n
                         else f"no {kind} running in this channel")

    def _stop_reply(self, cid, m, text):
        sink = []
        self.send_box(cid, text, m, sink=sink)
