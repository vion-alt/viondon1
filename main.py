import os, random, re, shutil, signal, sys, threading, time, traceback
import requests

import discord

import config
import logs
import sessions
import engine
from engine import Engine, State, norm, fmt_ms, lib_problem
import presence
from menu import MENU

API = f"https://api.telegram.org/bot{config.BOT_TOKEN}/"
S = requests.Session()


def call(method, **p):
    try:
        r = S.post(API + method, json=p, timeout=40)
        return r.json()
    except Exception as e:
        print("telegram error:", e)
        return {}


_reply = threading.local()    # the Telegram command message currently being answered (set in on_message)


def split_text(text, limit=config.TG_LIMIT):
    """Split on line breaks, never mid-line, so no part is cut in the middle of a sentence."""
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts


def say(chat, text, **kw):
    parts = split_text(text)
    rid = getattr(_reply, "ids", {}).get(chat)
    for i, part in enumerate(parts):
        body = dict(kw)
        if i == 0 and rid and "reply_parameters" not in body:
            body["reply_parameters"] = {"message_id": rid, "allow_sending_without_reply": True}
        if i < len(parts) - 1:
            body.pop("reply_markup", None)      # the keyboard belongs on the last part
        r = call("sendMessage", chat_id=chat, text=part, **body)
        if not r.get("ok"):                     # one retry, e.g. after a 429
            time.sleep(1.5)
            r = call("sendMessage", chat_id=chat, text=part, **body)
            if not r.get("ok"):
                print("telegram send failed:", r.get("description"))
        if i < len(parts) - 1:
            time.sleep(0.35)


def notify(text):
    say(config.OWNER_ID, text)


def broadcast(text):
    """Send to the owner and to every user who currently has /access."""
    for chat in [config.OWNER_ID] + [t for t in state["tg_access"] if t != config.OWNER_ID]:
        try:
            say(chat, text)
        except Exception:
            pass


def notifier(chat):
    return lambda text: say(chat, text)


state = State()
accounts = {}                 # discord user id -> Engine (one per hosted account)
drafts = {}
awaiting = {}                 # chat_id -> "token" | "busy"

KEYBOARD = {"inline_keyboard": [
    [{"text": "Add account", "callback_data": "login"}, {"text": "Accounts", "callback_data": "accounts"}],
    [{"text": "Status", "callback_data": "status"}, {"text": "Ping", "callback_data": "ping"}],
    [{"text": "Stop all", "callback_data": "stopall"}, {"text": "Attack texts", "callback_data": "attacks"}],
]}


def keyboard():
    kb = [row[:] for row in KEYBOARD["inline_keyboard"]]
    url = logs.link()
    if url:
        kb.append([{"text": "📜 Log bot", "url": url}])
    return {"inline_keyboard": kb}


def parse_duration(parts):
    """'7d', '2h', '30m', '1d12h' (several parts allowed) -> seconds, or None if nothing valid."""
    total = 0
    for p in parts:
        for n, u in re.findall(r"(\d+)\s*([dhm])", p.lower()):
            total += int(n) * {"d": 86400, "h": 3600, "m": 60}[u]
    return total or None


def fmt_duration(sec):
    d, r = divmod(int(sec), 86400)
    h, r = divmod(r, 3600)
    out = [f"{d}d" if d else "", f"{h}h" if h else "", f"{r // 60}m" if r // 60 else ""]
    return " ".join(x for x in out if x) or "under 1m"


def owner_contact():
    if config.OWNER_USERNAME:
        return "@" + config.OWNER_USERNAME.lstrip("@")
    r = call("getChat", chat_id=config.OWNER_ID)
    un = (r.get("result") or {}).get("username")
    return f"@{un}" if un else f"the owner (tg://user?id={config.OWNER_ID})"


def expire_access(tid):
    """Timed access ran out: remove access, put their accounts into deep sleep, tell them how to renew."""
    exp = dict(state.data.get("access_exp", {}))
    exp.pop(str(tid), None)
    state["access_exp"] = exp
    state["tg_access"] = [t for t in state["tg_access"] if t != tid]
    for e in [e for e in accounts.values() if e.tg_owner == tid]:
        e.set_deep_cool(True)
    logs.log(f"access expired for {tid}", icon="⏳")
    say(tid, f"⏳ Your access to this bot has expired. Your accounts are paused. Message {owner_contact()} to renew it.")
    say(config.OWNER_ID, f"⏳ Access expired for {tid}. Renew with /access {tid} <time>.")


def expiry_watcher():
    while True:
        time.sleep(30)
        try:
            now = time.time()
            for k, t in list(state.data.get("access_exp", {}).items()):
                if t <= now:
                    expire_access(int(k))
        except Exception:
            traceback.print_exc()


def allowed(user):
    uid = user.get("id")
    if uid == config.OWNER_ID:
        return True
    if uid in state["tg_access"]:                 # granted with /access <userid> [time]
        t = state.data.get("access_exp", {}).get(str(uid))
        if t is not None and t <= time.time():
            return False
        return True
    return bool(user.get("username")) and norm(user.get("username")) in [norm(a) for a in state["tg_admins"]]


def mine(uid):
    """Engines this Telegram user controls: the owner sees all, everyone else only the accounts they added."""
    if uid == config.OWNER_ID:
        return list(accounts.values())
    return [e for e in accounts.values() if e.tg_owner == uid]


START = time.time()


def tg_ping():
    t = time.perf_counter()
    r = call("getMe")
    return round((time.perf_counter() - t) * 1000) if r.get("ok") else None


def status(uid):
    es = mine(uid)
    results = {}

    def one(e):
        try:
            results[id(e)] = e.ping()
        except Exception:
            results[id(e)] = None
    threads = [threading.Thread(target=one, args=(e,), daemon=True) for e in es]
    for t in threads:
        t.start()
    tg = tg_ping()
    for t in threads:
        t.join(15)
    up = int(time.time() - START)
    h, r = divmod(up, 3600)
    out = (f"『 📊 𝗦𝗧𝗔𝗧𝗨𝗦 』\n━━━━━━━━━━━━\n"
           f"➤ ✈️ Telegram: {fmt_ms(tg)}\n"
           f"    ⏱ Uptime {h}h {r // 60}m · Delay {state['delay']}s · Admins {len(state['tg_admins'])}\n"
           f"➤ Hosted accounts: {len(es)}")
    for e in es:
        out += "\n" + e.status_text()
    if not es:
        out += "\n➤ 🎮 No Discord account hosted. Use /login."
    return out


def ping_text(uid):
    es = mine(uid)
    results = {}

    def one(e):                       # every account is measured at the same time, not one after another
        try:
            results[id(e)] = e.ping()
        except Exception:
            results[id(e)] = None
    threads = [threading.Thread(target=one, args=(e,), daemon=True) for e in es]
    for t in threads:
        t.start()
    tg = tg_ping()
    for t in threads:
        t.join(15)
    out = f"『 🏓 𝗣𝗢𝗡𝗚 』\n━━━━━━━━━━━━\n➤ ✈️ Telegram: {fmt_ms(tg)}"
    for e in es:
        out += f"\n➤ 🎮 @{e.username}: {fmt_ms(results.get(id(e)))}"
    if not es:
        out += "\n➤ 🎮 No Discord account hosted. Use /login."
    return out


def accounts_text(uid):
    es = mine(uid)
    if not es:
        return "No Discord accounts hosted. Use /login to add one."
    return "Hosted accounts:\n" + "\n".join(f"{i}. @{e.username}" for i, e in enumerate(es, 1))


def find(name, uid):
    n = norm(name)
    for e in mine(uid):
        if norm(e.username) == n:
            return e


def stop_all(uid):
    return sum(e.stopall() for e in mine(uid))


def start_login(chat):
    awaiting[chat] = "token"
    say(chat, "Send the Discord user token of the account to add, in one message.\n"
              "Get it in the browser: open Discord, F12 → Network → any request → Authorization header, "
              "or from your client's token extractor.\nI'll delete the message right after reading it.")


def password_token(login, password, code=None, ticket=None):
    """Email/phone + password -> user token through Discord's login API. Returns ("token", t) or ("mfa", ticket)."""
    import requests
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
         "Content-Type": "application/json", "Origin": "https://discord.com", "Referer": "https://discord.com/login",
         "X-Discord-Locale": "en-US"}
    if code is not None:
        r = requests.post("https://discord.com/api/v9/auth/mfa/totp", json={"code": code, "ticket": ticket}, headers=h, timeout=30)
    else:
        r = requests.post("https://discord.com/api/v9/auth/login", headers=h, timeout=30, json={
            "login": login, "password": password, "undelete": False, "login_source": None, "gift_code_sku_id": None})
    try:
        d = r.json()
    except Exception:
        raise RuntimeError(f"Discord answered HTTP {r.status_code}")
    if d.get("token"):
        return "token", d["token"]
    if d.get("mfa") and d.get("ticket"):
        return "mfa", d["ticket"]
    if d.get("captcha_key"):
        raise RuntimeError("Discord wants a captcha for this login, which a bot cannot solve. Use /login with the token instead.")
    if d.get("errors") or d.get("code") in (50035, 60008):
        raise RuntimeError("Wrong email or password.")
    raise RuntimeError(str(d.get("message") or d)[:200])


def do_pwlogin(chat, uid, login, password, code=None, ticket=None):
    try:
        kind, val = password_token(login, password, code, ticket)
        if kind == "mfa":
            drafts[chat] = {"login": login, "ticket": val}
            awaiting[chat] = "pwcode"
            return say(chat, "Discord wants your 2FA code. Send the 6-digit code from your authenticator app (or /cancel).")
        awaiting[chat] = "busy"
        do_login(chat, uid, val)
    except Exception as e:
        awaiting.pop(chat, None)
        say(chat, f"Password login failed: {e}")


def drop_account(eng):
    for k, v in list(accounts.items()):
        if v is eng:
            accounts.pop(k, None)


def do_login(chat, uid, token):
    say(chat, "Logging in with the token ...")
    try:
        eng = Engine(notifier(chat), state)
        eng.tg_owner = uid
        eng.login_token(token)
        old = accounts.get(eng.owner_id)
        if old and old.tg_owner != uid and uid != config.OWNER_ID:
            eng.logout()
            return say(chat, "That Discord account is already hosted by someone else.")
        if old:                                   # same account added again: replace it
            old.stopall()
            old.poll_gen += 1
            old.logout(purge=False, keep_hosted=True)   # keep the folder + hosted id the new login just wrote
        eng.on_dead = drop_account
        accounts[eng.owner_id] = eng
        sessions.save(uid, eng.username, eng.token)
        eng.log("logged in and hosted", "✅")
        url = sessions.link()
        say(chat, f"Logged in. @{eng.username} is now hosted and will stay hosted across restarts.\n"
                  f"Hosted accounts: {len(mine(uid))}"
                  + (f"\n🔐 Token saved. Open {url} and press Start to get it there; re-host later with /host @{eng.username}."
                     if url else f"\n🔐 Token saved. Re-host later with /host @{eng.username}."))
    except Exception as e:
        logs.error(f"login failed (user {uid}): {e}", uid)
        say(chat, f"Token login failed: {e}")
    finally:
        awaiting.pop(chat, None)


def logout(chat, uid, name):
    if not name and len(mine(uid)) == 1:
        eng = mine(uid)[0]
    elif not name:
        return say(chat, "Several accounts are hosted. Use /logout @username\n\n" + accounts_text(uid))
    else:
        eng = find(name, uid)
    if not eng:
        return say(chat, "No hosted account with that username.\n\n" + accounts_text(uid))
    name = eng.username
    eng.log("logged out and removed", "👋")
    drop_account(eng)           # remove from the list first
    eng.logout()
    say(chat, f"@{name} logged out and removed.")


def grant_access(tid, seconds=None):
    if tid == config.OWNER_ID:
        return "That is the owner; it already has full access."
    exp = dict(state.data.get("access_exp", {}))
    if seconds:
        exp[str(tid)] = time.time() + seconds
    else:
        exp.pop(str(tid), None)
    state["access_exp"] = exp
    until = f" for {fmt_duration(seconds)}" if seconds else ""
    if tid in state["tg_access"]:
        for e in [e for e in accounts.values() if e.tg_owner == tid]:
            e.set_deep_cool(False)
        say(tid, f"Your access was updated{until or ' (no time limit)'}.")
        return f"{tid} access updated{until or ' (no time limit)'}."
    state["tg_access"] = state["tg_access"] + [tid]
    for e in [e for e in accounts.values() if e.tg_owner == tid]:
        e.set_deep_cool(False)
    logs.log(f"access granted to {tid}", icon="🔑")
    url = logs.link()
    say(tid, f"You now have access to this bot{until}. Send /menu, then /login to host your Discord account."
        + (f"\n\n📜 Open the log bot and press Start to get your logs and errors: {url}" if url else ""))
    return f"Access granted to {tid}{until}. They must open this bot and send /start once."


def revoke_access(tid):
    if tid not in state["tg_access"]:
        return f"{tid} has no access."
    state["tg_access"] = [t for t in state["tg_access"] if t != tid]
    exp = dict(state.data.get("access_exp", {}))
    exp.pop(str(tid), None)
    state["access_exp"] = exp
    logs.log(f"access removed from {tid}", icon="🔒")
    sessions.forget_all(tid)
    gone = [e for e in accounts.values() if e.tg_owner == tid]
    for e in gone:
        drop_account(e)
        e.logout()
    say(tid, "Your access to this bot was removed.")
    return f"Access removed from {tid}. Logged out and removed {len(gone)} of their account(s)."


def parse_attack_list(body):
    """'1. text' lines -> list of texts. Numbers are optional; an unnumbered line after a numbered one continues it."""
    num = re.compile(r"^\s*\d+\s*[.)\-:]\s*(.*)$")
    lines = [l.rstrip() for l in body.splitlines() if l.strip()]
    if not any(num.match(l) for l in lines):
        return [l.strip() for l in lines]
    items = []
    for l in lines:
        mm = num.match(l)
        if mm:
            items.append(mm.group(1).strip())
        elif items:
            items[-1] += "\n" + l.strip()
        else:
            items.append(l.strip())
    return [i for i in items if i]


def add_attack_list(chat, body):
    items = parse_attack_list(body)
    if not items:
        return say(chat, "No texts found. Send them like:\n1. first text\n2. second text")
    start = len(state["attacks"])
    state["attacks"] = state["attacks"] + items
    say(chat, f"Saved {len(items)} attack text(s) as #{start + 1} to #{start + len(items)}. See /attacks.")


def handle_command(chat, user, text):
    parts = text.split()
    cmd = parts[0][1:].split("@")[0].lower()
    args = parts[1:]
    uid = user.get("id")
    is_owner = uid == config.OWNER_ID
    if cmd == "startbot" or (cmd == "stopbot" and args):
        accs = mine(uid)
        e = find(args[0], uid) if args else (accs[0] if len(accs) == 1 else None)
        if not e:
            return say(chat, f"usage: /{cmd} @username (see /accounts)" if args or len(accs) != 1
                       else "No hosted account with that username. See /accounts.")
        if cmd == "stopbot":
            n = e.pause()
            say(chat, f"⏸ @{e.username} paused: {n} task(s) remembered. /startbot @{e.username} runs them again." if n
                else f"@{e.username}: nothing running.")
        else:
            n = e.resume()
            say(chat, f"▶️ @{e.username} resumed {n} task(s)." if n else
                f"@{e.username}: nothing paused." + (" It is in deep sleep." if e.cooling else ""))
    elif cmd in ("start", "menu"):
        surl = sessions.link() if cmd == "start" else None
        say(chat, MENU + (f"\n\n🔐 Session bot: {surl}\nOpen it and press Start once. Your hosted accounts' tokens are sent "
                         f"there (only yours), and you can re-host them with /host @username." if surl else ""),
            reply_markup=keyboard())
    elif cmd == "login":
        start_login(chat)
    elif cmd == "accounts":
        say(chat, accounts_text(uid))
    elif cmd == "logout":
        logout(chat, uid, args[0] if args else "")
    elif cmd == "status":
        say(chat, status(uid))
    elif cmd == "ping":
        say(chat, ping_text(uid))
    elif cmd in ("cool", "dcool"):
        if not args:
            return say(chat, f"usage: /{cmd} @username")
        e = find(args[0], uid)
        if not e:
            return say(chat, "No hosted account with that username. See /accounts.")
        if cmd == "cool":
            e.set_deep_cool(True)
            say(chat, f"🧊 @{e.username} is in deep sleep: everything stopped, nothing sent, until you run /dcool @{e.username}.")
        else:
            e.set_deep_cool(False)
            say(chat, f"✅ @{e.username} is awake again. Start your tasks again.")
    elif cmd == "stopall":
        say(chat, f"Stopped everything ({stop_all(uid)}).")
    elif cmd == "logs":
        url = logs.link()
        say(chat, f"📜 Log bot: {url}\nOpen it and press Start once. You'll get events and errors for your accounts there."
            if url else "The log bot is not available right now.")
    elif cmd in ("restart", "stopbot"):
        if not is_owner:
            return say(chat, "Only the owner can restart or stop the bot.")
        if cmd == "restart":
            restart_bot()
        else:
            ack_current()           # so a platform that restarts the program doesn't stop it again
            go_offline()
    elif cmd == "cancel":
        awaiting.pop(chat, None)
        drafts.pop(chat, None)
        say(chat, "Cancelled.")
    elif cmd in ("loginpw", "passlogin"):
        if len(args) >= 2:                      # /loginpw email password  (one message, deleted right after)
            mid = getattr(_reply, "ids", {}).get(chat)
            if mid:
                call("deleteMessage", chat_id=chat, message_id=mid)
            awaiting[chat] = "busy"
            threading.Thread(target=do_pwlogin, args=(chat, uid, args[0], " ".join(args[1:])), daemon=True).start()
        else:
            awaiting[chat] = "pwuser"
            say(chat, "Password login. Send the Discord email or phone number (or /cancel).")
    elif cmd in ("access", "daccess"):
        if not is_owner:
            return say(chat, "Only the owner can grant or remove access.")
        if not args or not args[0].isdigit():
            return say(chat, f"usage: /{cmd} <telegram userid>" + (" [time e.g. 30m, 2h, 7d, 1d12h]" if cmd == "access" else ""))
        if cmd == "daccess":
            return say(chat, revoke_access(int(args[0])))
        secs = parse_duration(args[1:])
        if len(args) > 1 and not secs:
            return say(chat, "Couldn't read that time. Use e.g. 30m, 2h, 7d or 1d12h.")
        say(chat, grant_access(int(args[0]), secs))
    elif cmd == "saved":
        n = sessions.names(uid)
        say(chat, ("Saved tokens (re-host with /host @username):\n" + "\n".join("@" + x for x in n)) if n
            else "No saved tokens yet. They are saved when you /login.")
    elif cmd == "host":
        if not args:
            return say(chat, "usage: /host @username (see /saved)")
        tok = sessions.get(uid, args[0])
        if not tok:
            return say(chat, "No saved token for that username under your account. See /saved.")
        awaiting[chat] = "busy"
        threading.Thread(target=do_login, args=(chat, uid, tok), daemon=True).start()
    elif cmd == "setworkers":
        say(chat, engine.apply_workers(state, args[0] if args else ""))
    elif cmd == "setdelay":
        say(chat, state.set_delay(args[0] if args else ""))
    elif cmd == "attacks":
        a = state["attacks"]
        say(chat, "\n".join(f"{i+1}. {t}" for i, t in enumerate(a)) or "No attack texts saved.")
    elif cmd == "delattack":
        a = list(state["attacks"])
        if args[:1] == ["all"]:
            state["attacks"] = []
            return say(chat, f"Deleted all {len(a)} attack text(s).")
        if not args or not args[0].isdigit():
            return say(chat, "usage: /delattack <number> or /delattack all (see the numbers in /attacks)")
        n = int(args[0])
        if not 1 <= n <= len(a):
            return say(chat, f"No attack text #{n}. You have {len(a)}.")
        gone = a.pop(n - 1)
        state["attacks"] = a
        say(chat, f"Deleted attack text #{n}: {gone[:200]}\nThe rest were renumbered, check /attacks.")
    elif cmd == "pfp":
        who = (args[0] if args else "").lstrip("@")
        if not who:
            return say(chat, "usage: /pfp @username")
        live = [e for e in mine(uid) if e.cl and not e.deep_cooled]
        if not live:
            return say(chat, "No active hosted account to look it up with. See /accounts.")

        def run_pfp():
            try:
                live[0].send_pfp_telegram(who, chat)
            except Exception as ex:
                say(chat, f"Could not get the pfp: {type(ex).__name__}: {str(ex)[:120]}")
        threading.Thread(target=run_pfp, daemon=True).start()
    elif cmd == "follow":
        who = (args[0] if args else "").lstrip("@")
        only = (args[1] if len(args) > 1 else "").lstrip("@")
        if not who:
            return say(chat, "usage: /follow <username>  or  /follow <username> @bot")
        group = [e for e in list(accounts.values()) if e.cl and not e.deep_cooled]
        if only:
            group = [e for e in group if norm(e.username) == norm(only)]
            if not group:
                return say(chat, f"No active hosted account @{only}. See /accounts.")
        if not group:
            return say(chat, "No active hosted accounts.")
        say(chat, f"Sending a friend request to {who} from {len(group)} account(s)...")

        def run_f():
            ok, bad = [], []
            for i, e in enumerate(group):
                if i:
                    time.sleep(random.uniform(3, 6))
                try:
                    e.follow_user(who)
                    ok.append("@" + e.username)
                except Exception as ex:
                    bad.append(f"@{e.username} ({type(ex).__name__}: {str(ex)[:80]})")
            say(chat, "Requested: " + (", ".join(ok) or "none") + ("\nFailed: " + "; ".join(bad) if bad else ""))
        threading.Thread(target=run_f, daemon=True).start()
    elif cmd in ("unfollow", "stopunfollow"):
        name = (args[0] if args else "").lstrip("@")
        if not name:
            es = mine(uid)
            if len(es) != 1:
                return say(chat, f"usage: /{cmd} @username  (a hosted account of yours). See /accounts.")
            e = es[0]
        else:
            e = find(name, uid)
            if not e:
                return say(chat, "No hosted account with that username. See /accounts.")
        if cmd == "stopunfollow":
            return say(chat, f"Stopped removing friends on @{e.username}." if e.stop_unfollow() else f"@{e.username} is not removing friends.")
        if len(args) > 1 and args[1].lower() == "status":
            return say(chat, e.unfollow_status())
        say(chat, e.start_unfollow(lambda t: say(chat, t)))
    elif cmd in ("autoquest", "stopquest"):
        name = (args[0] if args else "").lstrip("@")
        if not name:
            es = mine(uid)
            if len(es) != 1:
                return say(chat, f"usage: /{cmd} @username  (a hosted account of yours). See /accounts.")
            e = es[0]
        else:
            e = find(name, uid)
            if not e:
                return say(chat, "No hosted account with that username. See /accounts.")
        if cmd == "stopquest":
            return say(chat, f"Stopped autoquest on @{e.username}." if e.stop_autoquest() else f"@{e.username} is not running autoquest.")
        say(chat, e.start_autoquest(lambda t: say(chat, t)))
    elif cmd == "games":
        say(chat, presence.games_text())
    elif cmd == "presence":
        usage = ("usage: /presence @username playing Valorant  |  listening Spotify  |  watching YouTube  |  "
                 "streaming Fortnite  |  applemusic <song>  |  competing <text>  |  online / idle / dnd / invisible  |  clear\n"
                 "A number picks a preset of that kind (see /games), e.g. /presence @me playing 1")
        if len(args) < 2:
            return say(chat, usage)
        e = find(args[0], uid)
        if not e:
            return say(chat, "No hosted account with that username. See /accounts.")
        what = args[1].lower()
        name = " ".join(args[2:])
        try:
            if what in presence.KINDS:
                if not name:
                    return say(chat, usage)
                say(chat, e.set_presence(kind=what, name=name))
            elif what in ("applemusic", "apple"):
                if not name:
                    return say(chat, "usage: /presence @username applemusic <song>  (or <song> | <song> | ...)")
                say(chat, e.set_music(name))
            elif what in presence.STATUSES:
                say(chat, e.set_presence(status=what))
            elif what in ("clear", "reset", "off"):
                say(chat, e.set_presence(clear=True))
            else:
                say(chat, usage)
        except Exception as ex:
            say(chat, f"Could not change the status: {str(ex)[:150]}")
    elif cmd == "forget":
        if not args:
            return say(chat, "usage: /forget @username")
        say(chat, "Deleted the saved token." if sessions.forget(uid, args[0]) else "No saved token for that username.")
    elif cmd == "clear" and args[:1] == ["attacks"]:
        state["attacks"] = []
        say(chat, "Attack texts cleared.")
    elif cmd in ("add", "dis"):
        if args[:2] == ["attack", "list"] and cmd == "add":
            body = text.split(None, 3)[3] if len(text.split(None, 3)) > 3 else ""
            if not body.strip():
                awaiting[chat] = "attacklist"
                return say(chat, "Send the attack texts now, one per line:\n1. first text\n2. second text\n...\n(/cancel to abort)")
            return add_attack_list(chat, body)
        if args[:1] == ["attack"] and cmd == "add":
            t = text.split(None, 2)[2] if len(parts) > 2 else ""
            if not t:
                return say(chat, "usage: /add attack <text>")
            state["attacks"] = state["attacks"] + [t]
            say(chat, f"Saved attack text #{len(state['attacks'])}.")
        elif args and args[0].startswith("@"):
            es = mine(uid)
            # Discord username: may run ! commands on every account you host, now and any you host later
            res = state.set_admin(f"ig_admins_tg:{uid}", args[0], cmd == "add")
            if res.startswith("give a real"):
                return say(chat, res)
            for e in es:
                state.set_admin(f"ig_admins:{e.owner_id}", args[0], cmd == "add")
            say(chat, f"@{args[0].lstrip('@')} is {'now' if cmd == 'add' else 'no longer'} a Discord admin on "
                      f"{len(es)} hosted account(s)" + (": " + ", ".join("@" + e.username for e in es) if es else "")
                      + ", and on every account you host later.")
        else:
            say(chat, f"usage: /{cmd} @username" + ("  or  /add attack <text>" if cmd == "add" else ""))
    else:
        say(chat, "Unknown command. Try /menu")


def on_message(msg):
    chat, user, text = msg["chat"]["id"], msg.get("from", {}), msg.get("text", "")
    if not text:
        return
    if not allowed(user):
        print("ignored message from unallowed user:", user.get("id"), user.get("username"), "(OWNER_ID is", config.OWNER_ID, ")")
        return
    st = awaiting.get(chat)
    if st == "attacklist":
        awaiting.pop(chat, None)
        if text.lower().startswith("/cancel"):
            return say(chat, "Cancelled.")
        if not text.startswith("/"):
            return add_attack_list(chat, text)
    if st == "pwuser" and not text.startswith("/"):
        drafts[chat] = {"login": text.strip()}
        awaiting[chat] = "pwpass"
        return say(chat, "Now the password. I'll delete your message right after reading it.")
    if st == "pwpass" and not text.startswith("/"):
        call("deleteMessage", chat_id=chat, message_id=msg["message_id"])
        awaiting[chat] = "busy"
        threading.Thread(target=do_pwlogin, args=(chat, user.get("id"), drafts.get(chat, {}).get("login", ""), text.strip()), daemon=True).start()
        return
    if st == "pwcode" and not text.startswith("/"):
        call("deleteMessage", chat_id=chat, message_id=msg["message_id"])
        d = drafts.get(chat, {})
        awaiting[chat] = "busy"
        threading.Thread(target=do_pwlogin, args=(chat, user.get("id"), d.get("login"), None, re.sub(r"\s", "", text), d.get("ticket")), daemon=True).start()
        return
    if st == "token" and not text.startswith("/"):
        call("deleteMessage", chat_id=chat, message_id=msg["message_id"])
        awaiting[chat] = "busy"
        threading.Thread(target=do_login, args=(chat, user.get("id"), text.strip()), daemon=True).start()
        return
    if text.startswith("/"):
        _reply.ids = {chat: msg["message_id"]}      # answers to this command quote the command message
        try:
            handle_command(chat, user, text)
        finally:
            _reply.ids = {}


def on_callback(cb):
    chat, user, d = cb["message"]["chat"]["id"], cb["from"], cb["data"]
    call("answerCallbackQuery", callback_query_id=cb["id"])
    if not allowed(user):
        return
    if d == "login":
        start_login(chat)
    elif d == "accounts":
        say(chat, accounts_text(user["id"]))
    elif d == "status":
        say(chat, status(user["id"]))
    elif d == "ping":
        say(chat, ping_text(user["id"]))
    elif d == "stopall":
        say(chat, f"Stopped everything ({stop_all(user['id'])}).")
    elif d == "attacks":
        handle_command(chat, user, "/attacks")


def _restore_one(d, path):
    eng = Engine(notify, state)
    eng.restore(path)
    eng._notify = notifier(eng.tg_owner)
    eng.on_dead = drop_account
    accounts[eng.owner_id] = eng
    return eng


def _retry_restore(d, path):
    """The token is fine but Discord or the network was not reachable at start: keep trying instead of giving up."""
    for attempt in range(1, 61):
        time.sleep(60)
        if not os.path.exists(os.path.join(path, "creds.json")):
            return
        try:
            eng = _restore_one(d, path)
            notify(f"✅ @{eng.username} is hosted again (took {attempt} retr{'y' if attempt == 1 else 'ies'}).")
            return
        except Exception as e:
            if "rejected" in str(e) or "not valid" in str(e):
                shutil.rmtree(path, ignore_errors=True)
                notify(f"Account {d}: {e}\nUse /login to add it again.")
                return
    notify(f"Gave up restoring account {d} after an hour. Use /host or /login.")


def restore_accounts():
    names = []
    for d in sorted(os.listdir(config.ACCOUNTS_DIR)):
        path = os.path.join(config.ACCOUNTS_DIR, d)
        if not os.path.exists(os.path.join(path, "creds.json")):
            continue
        try:
            eng = _restore_one(d, path)
            names.append("@" + eng.username)
        except Exception as e:
            if "rejected" in str(e) or "not valid" in str(e):   # token dead: delete it instead of keeping a ghost
                shutil.rmtree(path, ignore_errors=True)
                notify(f"Could not restore account {d}: {e}\nUse /login to add it again.")
            else:                                                # temporary problem: retry in the background
                notify(f"Could not restore account {d} yet: {e}\nI will keep trying every minute.")
                threading.Thread(target=_retry_restore, args=(d, path), daemon=True).start()
            logs.error(f"could not restore account {d}: {e}", None)
    hosting = "\n➤ 🎮 Hosting " + ", ".join(names) if names else "\n➤ 🎮 No accounts yet. Send /login"
    notify("『 🟢 𝗢𝗡𝗟𝗜𝗡𝗘 』\n━━━━━━━━━━━━\n➤ ✈️ Bot is up and running" + hosting)


def go_offline(signum=None, frame=None):
    """Runs on a normal stop (Ctrl+C, redeploy, `kill`): tell the owner, then exit."""
    try:
        broadcast("『 🔴 𝗢𝗙𝗙𝗟𝗜𝗡𝗘 』\n━━━━━━━━━━━━\n➤ ✈️ Bot stopped\n➤ 🎮 Hosted accounts are paused until it starts again")
    finally:
        os._exit(0)


NEXT_OFFSET = None             # update id after the one being handled right now


def ack_current():
    """Tell Telegram the current update (e.g. /restart) is done. Without this, the restarted process asks
    for updates again, receives /restart a second time and restarts forever."""
    if NEXT_OFFSET is not None:
        call("getUpdates", offset=NEXT_OFFSET, timeout=0)


def restart_bot():
    """Start the whole program again in the same process slot (it announces 🟢 ONLINE when it is back)."""
    ack_current()
    notify("🔄 Restarting ...")
    os.execv(sys.executable, [sys.executable] + sys.argv)


def _handle_update(u):
    try:
        if "message" in u:
            on_message(u["message"])
        elif "callback_query" in u:
            on_callback(u["callback_query"])
    except Exception as ex:
        traceback.print_exc()
        try:
            logs.error(f"telegram handler error: {type(ex).__name__}: {ex}")
        except Exception:
            pass


def main():
    signal.signal(signal.SIGTERM, go_offline)
    signal.signal(signal.SIGINT, go_offline)
    call("setMyCommands", commands=[
        {"command": c, "description": d} for c, d in [
            ("menu", "Show all commands"), ("login", "Add a Discord account with a token"), ("loginpw", "Add an account with email, password and 2FA code"), ("accounts", "List hosted accounts"),
            ("logout", "Remove an account"), ("status", "Show status"), ("ping", "pong! + ping"),
            ("setdelay", "Set reply delay"), ("setworkers", "Set parallel senders"),
            ("add", "Add attack text / admin"), ("dis", "Remove admin"), ("delattack", "Delete an attack text"),
            ("cool", "Deep sleep an account"), ("dcool", "Wake an account"), ("saved", "Saved tokens"), ("host", "Re-host a saved token"),
            ("logs", "Link to the log bot"), ("restart", "Restart the bot (owner)"),
            ("stopbot", "Pause an account: /stopbot @username (alone: stop the bot, owner)"), ("access", "Give a userid access (owner)"),
            ("daccess", "Remove a userid's access (owner)"), ("pfp", "Send a profile picture: /pfp @username"), ("presence", "Set playing/listening/watching status: /presence @username playing Valorant"), ("games", "Famous status presets"), ("follow", "Friend request from all accounts: /follow username"), ("unfollow", "Slowly remove friends: /unfollow @username"), ("stopunfollow", "Stop that: /stopunfollow @username"), ("autoquest", "Run every open Discord quest: /autoquest @username"), ("stopquest", "Stop it: /stopquest @username"), ("forget", "Delete a saved token"), ("stopall", "Stop everything"), ("startbot", "Resume an account's paused tasks: /startbot @username")]])
    r = call("deleteWebhook", drop_pending_updates=False)      # a leftover webhook makes getUpdates fail, so commands get no answer
    print("deleteWebhook:", r)
    me = call("getMe")
    print("running as bot:", (me.get("result") or {}).get("username"), "| owner id:", config.OWNER_ID)
    logs.init(state)
    ver = getattr(discord, "__version__", "unknown")
    logs.log(f"discord library loaded: version {ver}", icon="🧩")
    bad = lib_problem()
    if bad:
        logs.error(bad, None)
        notify("⚠️ Discord library problem:\n" + bad)
    threading.Thread(target=restore_accounts, daemon=True, name="restore").start()   # a slow Discord login must not stop Telegram answering
    threading.Thread(target=expiry_watcher, daemon=True).start()
    logs.log("bot started", icon="🟢")
    broadcast("『 🟢 𝗢𝗡𝗟𝗜𝗡𝗘 』\n━━━━━━━━━━━━\n➤ ✅ Bot is running\n➤ 🎮 Hosted accounts are active")
    offset = None
    print(f"Telegram bot running. discord {ver}")
    errors = 0
    while True:
        try:
            r = call("getUpdates", offset=offset, timeout=30, allowed_updates=["message", "callback_query"])
            for u in r.get("result", []):
                offset = u["update_id"] + 1
                global NEXT_OFFSET
                NEXT_OFFSET = offset
                threading.Thread(target=_handle_update, args=(u,), daemon=True).start()   # one slow command never blocks the rest
            if not r.get("ok", True) or "result" not in r:
                print("getUpdates failed:", r)        # 409 = another copy of this bot (or a webhook) is using the same token
                if r.get("error_code") == 401:
                    raise SystemExit("BOT_TOKEN is invalid (401). Fix it and restart.")
                time.sleep(5 if r.get("error_code") == 409 else 2)
            errors = 0
        except Exception as ex:                      # nothing here may ever end the program
            errors += 1
            traceback.print_exc()
            try:
                logs.error(f"main loop error: {type(ex).__name__}: {ex}")
            except Exception:
                pass
            time.sleep(min(30, 2 * errors))


def _thread_crash(args):
    traceback.print_exception(args.exc_type, args.exc_value, args.exc_traceback)
    try:
        logs.error(f"thread {getattr(args.thread, 'name', '?')} crashed: {args.exc_type.__name__}: {args.exc_value}")
    except Exception:
        pass


if __name__ == "__main__":
    threading.excepthook = _thread_crash
    while True:
        try:
            main()
        except SystemExit:
            raise
        except BaseException as ex:                  # a crash while starting: wait and start the whole program again
            traceback.print_exc()
            print("fatal:", ex, "- restarting in 10 s")
            time.sleep(10)
            os.execv(sys.executable, [sys.executable] + sys.argv)