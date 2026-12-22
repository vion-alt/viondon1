import os

# ---- Credentials: env vars override these defaults. Do NOT push this file to a public GitHub repo. ----
OWNER_ID = int(os.getenv("OWNER_ID", "8978984075"))
BOT_TOKEN = os.getenv("BOT_TOKEN", "9061722989:AAH7jXBDRY9_VmCs1KL0lesF6H4X9ab8ymc").strip()
if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN is not set. Set it as an environment variable.")

# Log bot: a second bot that posts events/errors to the owner and to users with /access
LOG_BOT_TOKEN = os.getenv("LOG_BOT_TOKEN", "9157904616:AAH-ypBTW-CgesTWBs1D2Bn_XTOGBaKp8k8").strip()

# Session bot: a third bot that sends each user their own saved Discord tokens (create it in BotFather, then set
# SESSION_BOT_TOKEN). Empty = tokens are still vaulted locally for /host, just not sent.
SESSION_BOT_TOKEN = os.getenv("SESSION_BOT_TOKEN", "9164263324:AAFhjAh1Dy045reBEcCx8ZSalBZL3G3-7tM").strip()

# ---- Media commands (!tts, !song, !ai) ----
TTS_LANG = os.getenv("TTS_LANG", "en")
SONG_MAX_SECONDS = int(os.getenv("SONG_MAX_SECONDS", "600"))
SONG_PROXY = os.getenv("SONG_PROXY", "").strip()
SONG_COOKIES = os.getenv("SONG_COOKIES", os.path.join(os.path.dirname(os.path.abspath(__file__)), "cookies.txt"))
FILE_LIMIT = int(os.getenv("FILE_LIMIT", str(9 * 1024 * 1024)))      # largest file sent to Discord (non-Nitro limit is 10 MB)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
GROQ_BUILTIN_KEY = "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"   # used if the GROQ_API_KEY env var is missing or rejected
GROQ_API_KEY = (os.getenv("GROQ_API_KEY") or GROQ_BUILTIN_KEY).strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
AI_MODEL = os.getenv("AI_MODEL", "claude-sonnet-5-5")
AI_MAX_TOKENS = int(os.getenv("AI_MAX_TOKENS", "700"))
AI_TIMEOUT = 60

# ---- !unfollow / /unfollow: slowly remove every friend of an account ----
UNFOLLOW_PER_HOUR = int(os.getenv("UNFOLLOW_PER_HOUR", "120"))
UNFOLLOW_LIMIT_PAUSE = 1800

# ---- Behaviour ----
DEFAULT_DELAY = 0.05     # seconds between replies
MIN_DELAY = 0.0
WORKER_GAP = 0.015       # seconds between one worker start and the next
ACCOUNT_GAP = 0.015      # seconds between hosted accounts when several run the same task / reply to the same message
SEND_WORKERS = 5         # default parallel workers for every looping task; change with /setworkers 1-10
MSG_LIMIT = 1800         # Discord allows 2000 per message; keep a real margin
BOX_LIMIT = 1200         # same, for blockquote parts (every line gains a "> " prefix)
NAME_LIMIT = 100         # Discord channel name limit
READY_TIMEOUT = 60       # seconds to wait for the gateway after a login
TG_LIMIT = 3500          # Telegram allows 4096; split below it, on line breaks

# Where state/session live. On Railway/Docker point this at a persistent volume.
DATA_DIR = os.getenv("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
os.makedirs(DATA_DIR, exist_ok=True)
STATE_FILE = os.path.join(DATA_DIR, "state.json")
ACCOUNTS_DIR = os.path.join(DATA_DIR, "accounts")
os.makedirs(ACCOUNTS_DIR, exist_ok=True)

# Shown to users whose timed access expired, so they know who to ask. Without it the bot looks the owner up itself.
OWNER_USERNAME = os.getenv("OWNER_USERNAME", "iclvion")

# ---- Proxies (optional) ----
# One proxy URL for everything (PROXY), or a proxies.txt next to main.py, one URL per line: each account is given one
# line and keeps it. Empty = connect directly.
PROXY = os.getenv("PROXY", "").strip()
PROXIES_FILE = os.getenv("PROXIES_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "proxies.txt"))
