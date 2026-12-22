"""!autoquest: works through the account's Discord Quests one by one (watch-a-video and play-a-game quests), then stops.
Claiming the reward (orbs, items) stays manual: open the Quests page and press Claim.

Discord has no public API for this and the library has no quest support, so this talks to the same endpoints the
Discord client uses. They are undocumented and can change; every failure is reported per quest, never hidden."""
import asyncio
import random
import time
from datetime import datetime

from discord.http import Route

VIDEO_TASKS = ("WATCH_VIDEO", "WATCH_VIDEO_ON_MOBILE")
PLAY_TASKS = ("PLAY_ON_DESKTOP", "PLAY_ON_XBOX", "PLAY_ON_PLAYSTATION")
SUPPORTED = VIDEO_TASKS + PLAY_TASKS
VIDEO_SPEED = 7          # seconds of video reported per step, the same pace the Discord player moves at
VIDEO_AHEAD = 10         # the server refuses progress further ahead than this many seconds of real time
BEAT_EVERY = 20          # seconds between game heartbeats


def _parse(ts):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return time.time()


def describe(q):
    """Normalise one quest object from the API into the few fields we need."""
    cfg = q.get("config") or {}
    tc = cfg.get("task_config") or cfg.get("task_config_v2") or {}
    tasks = tc.get("tasks") or {}
    task = next((t for t in SUPPORTED if t in tasks), None)
    us = q.get("user_status") or {}
    name = (cfg.get("messages") or {}).get("quest_name") or cfg.get("application", {}).get("name") or q.get("id")
    app = (cfg.get("application") or {})
    exp = cfg.get("expires_at")
    return {"id": q["id"], "name": str(name)[:60], "task": task, "all_tasks": list(tasks),
            "target": int((tasks.get(task) or {}).get("target") or 0) if task else 0,
            "done": int((((us.get("progress") or {}).get(task) or {}).get("value")) or 0) if task else 0,
            "enrolled": bool(us.get("enrolled_at")), "enrolled_at": _parse(us["enrolled_at"]) if us.get("enrolled_at") else None,
            "completed": bool(us.get("completed_at")), "claimed": bool(us.get("claimed_at")),
            "expired": bool(exp) and _parse(exp) < time.time(), "app_id": app.get("id")}


async def fetch(http):
    data = await http.request(Route("GET", "/quests/@me"))
    return [describe(q) for q in (data.get("quests") if isinstance(data, dict) else data) or []]


async def enroll(http, q):
    r = await http.request(Route("POST", "/quests/{quest_id}/enroll", quest_id=q["id"]),
                           json={"location": 11, "is_targeted": False, "metadata_raw": None, "metadata_sealed": None})
    q["enrolled"], q["enrolled_at"] = True, _parse((r or {}).get("enrolled_at") or "") if (r or {}).get("enrolled_at") else time.time()


async def do_video(http, q, stop, on_progress):
    done, target = q["done"], q["target"]
    start = q["enrolled_at"] or time.time()
    while done < target and not stop():
        allowed = int(time.time() - start) + VIDEO_AHEAD
        if allowed - done >= VIDEO_SPEED:
            ts = min(target, done + VIDEO_SPEED + random.random())
            r = await http.request(Route("POST", "/quests/{quest_id}/video-progress", quest_id=q["id"]),
                                   json={"timestamp": ts})
            done = int(ts)
            on_progress(done, target)
            if isinstance(r, dict) and r.get("completed_at"):
                return True
        await asyncio.sleep(1)
    if stop():
        return False
    r = await http.request(Route("POST", "/quests/{quest_id}/video-progress", quest_id=q["id"]), json={"timestamp": target})
    return True


async def do_play(http, q, stop, on_progress):
    target = q["target"]
    done = q["done"]
    while done < target and not stop():
        r = await http.request(Route("POST", "/quests/{quest_id}/heartbeat", quest_id=q["id"]),
                               json={"application_id": q["app_id"], "terminal": False})
        prog = ((((r or {}).get("progress") or {}).get(q["task"]) or {}).get("value"))
        done = int(prog) if prog is not None else done + BEAT_EVERY
        on_progress(done, target)
        if isinstance(r, dict) and (r.get("completed_at") or (r.get("user_status") or {}).get("completed_at")):
            return True
        for _ in range(BEAT_EVERY):
            if stop():
                break
            await asyncio.sleep(1)
    if stop():
        return False
    await http.request(Route("POST", "/quests/{quest_id}/heartbeat", quest_id=q["id"]),
                       json={"application_id": q["app_id"], "terminal": True})
    return True


def todo(quests):
    """Quests worth running now, and a list of (name, why) for the ones skipped."""
    run, skip = [], []
    for q in quests:
        if q["completed"] or q["claimed"]:
            continue
        if q["expired"]:
            skip.append((q["name"], "expired"))
        elif not q["task"]:
            skip.append((q["name"], "needs " + (", ".join(q["all_tasks"]) or "an unsupported task")))
        elif q["task"] in PLAY_TASKS and not q["app_id"]:
            skip.append((q["name"], "game id missing"))
        else:
            run.append(q)
    return run, skip
