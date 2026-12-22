SEP = "\n──────────────\n"

HEAD = "vion's bot command list!"

TG_SECTION = """──────────────
TELEGRAM COMMANDS (/)
──────────────
/menu
Show this command list.
──────────────
/login
Add a Discord account with its user token (host as many as you want).
──────────────
/loginpw
Add a Discord account with email (or phone) and password; asks for the 2FA code if the account has one. Or in one message: /loginpw email password. Discord may demand a captcha, then use /login with a token.
──────────────
/cancel
Stop a running /login, /loginpw or /add attack list question.
──────────────
/accounts
List all hosted Discord accounts.
──────────────
/logout @username
Stop hosting that account and remove it.
──────────────
/status
Show status of the Telegram bot and every hosted account.
──────────────
/ping
Reply with pong! and the current ping for Telegram and every account.
──────────────
/setdelay <seconds>
Set the reply speed (default 0.1).
──────────────
/setworkers <1-10>
Set how many parallel senders every hosted account uses (default 5).
──────────────
/add attack <text>
Save a text to the !attack list (run repeatedly).
──────────────
/attacks
Show the saved attack texts.
──────────────
/delattack <number>
Delete one saved attack text by its number from /attacks.
──────────────
/delattack all
Delete all saved attack texts.
──────────────
/cool @username
Send that hosted account into deep sleep: stops everything, sends nothing, until /dcool. Survives restarts.
──────────────
/dcool @username
Wake that account from deep sleep.
──────────────
/saved
List your saved Discord tokens (each user only sees their own).
──────────────
/host @username
Re-host an account from its saved token, no new token needed.
──────────────
/pfp @username
Send a Discord user's profile picture here (their numeric id works too).
──────────────
/follow <username>
Every hosted account sends that user a friend request. /follow <username> @bot uses one account only.
──────────────
/unfollow @username
Slowly remove every friend of that hosted account (about 120 per hour). /unfollow @username status shows progress.
──────────────
/stopunfollow @username
Stop that account's friend removal.
──────────────
/forget @username
Delete a saved token.
──────────────
/add attack list
Send the attack texts as lines (1. text, 2. text, ...) in the same message, or send the command alone and the lines next.
──────────────
/clear attacks
Delete all saved attack texts.
──────────────
/presence @username playing Valorant
Show a status on that account: playing, listening, watching, streaming or competing, plus a name or a preset number. Also /presence @username idle | dnd | online | invisible | clear. It is kept after restarts.
──────────────
/presence @username applemusic <song>
Same Apple Music status with cover art, from Telegram.
──────────────
/games
List the famous presets (games, music, shows) you can pick by name or number.
──────────────
/autoquest @username
Same thing from Telegram. Stop with /stopquest @username.
──────────────
/stopall
Stop every running command.
──────────────
/stopbot @username
Pause that account's running tasks (it remembers them).
──────────────
/startbot @username
Resume that account's paused tasks.
──────────────
/logs
Link to the log bot (events and errors for your accounts).
──────────────
/restart
Owner only: restart the whole bot. It sends ONLINE when it is back.
──────────────
/stopbot
Owner only: stop the bot completely (sends OFFLINE).
──────────────
/access <userid>
Owner only: give that Telegram user access to the bot (they host their own accounts).
──────────────
/access <userid> 30m | 2h | 7d | 1d12h
Owner only: give access that expires after that time. When it ends they are notified to contact you to renew and their accounts are paused. Run /access again to renew.
──────────────
/daccess <userid>
Owner only: remove their access and their hosted accounts.
──────────────
/add @username
Give that Discord account access to all ! commands on every account you host (now and any you host later).
──────────────
/dis @username
Remove that Discord account's access from every account you host.
"""

IG_SECTION = """──────────────
DISCORD COMMANDS (!)
──────────────
!menu
Show this command list.
──────────────
!swipe <text>
Reply to a message; keeps replying to it with the text until stopped.
──────────────
!swipe1 @username <text>
Reply once to every new message that person sends, and mention them (until stopped).
──────────────
!swipe2 <text>
Reply once to every new message anyone sends in this channel, until stopped.
──────────────
!sreact <emoji>
React to every new message sent from this account in this channel.
──────────────
!react <emoji>
Reply to someone's message with it; reacts to all their new messages in this channel.
──────────────
!nc <text>
Change this channel's name in a loop: your text plus the hearts one after another, at the chat speed.
──────────────
!nclock <text>
Lock this channel's name; renamed back whenever changed.
──────────────
!pfplock
Lock this group chat's icon; if anyone changes it, it is put back.
──────────────
!attack @username
Reply-swipe that person with the saved attack texts.
──────────────
!kick @username
Remove that person from this server or group chat (needs the Kick Members permission / group ownership).
──────────────
!autobeef
Reply to someone's message; keeps replying to it with random small lines that fit what they said, never repeating until all are used.
──────────────
!autobeef1 @username
Reply once to every new message that person sends with a small line, and mention them (until stopped).
──────────────
!autobeef2
Reply to every new message anyone sends in this channel with a small line that fits it (until stopped).
──────────────
!autobeef3 @username
Like !autobeef1 but with big lines.
──────────────
-autobeef / -autobeef1 [@username] / -autobeef2 / -autobeef3 [@username]
Stop that autobeef in this channel.
──────────────
!tts <text>
Send that exact text as a voice message in this channel.
──────────────
!song <name>
Search that song and send it as an audio file (files over 9 MB are refused).
──────────────
!ai <question>
Ask the AI anything (free Gemini / Groq key needed). Reply to a message and add !ai <question> to ask about it.
──────────────
!pfp @username
Send that person's profile picture to this channel (and to your Telegram).
──────────────
!chats
List your group chats and DMs with a number each.
──────────────
!gc <number|channel id|name> !command
Run a command in another chat from anywhere, e.g. !gc 2 !swipe1 @user.
──────────────
!follow <username>
Every hosted account sends that user a friend request. !follow <username> <bot username> uses one account.
──────────────
!unfollow [@username]
Slowly remove every friend of that hosted account (default: this one), about 120 per hour. !unfollow @username status shows progress.
──────────────
-unfollow
Stop the friend removal of this account.
──────────────
-autoquest
Stop the quest run of this account.
──────────────
!playing <name or number>
Show "Playing <name>" on this account, for example !playing Valorant. !games lists famous presets.
──────────────
!listening <name>
Show "Listening to <name>", for example !listening Spotify.
──────────────
!watching <name>
Show "Watching <name>".
──────────────
!streaming <name> / !competing <name>
Show "Streaming" (with a Twitch link) or "Competing in".
──────────────
!applemusic <song>
Show "Listening to Apple Music" with the song, artist, album cover and a moving progress bar. Several songs: !applemusic song one | song two. Same as !listening apple music <song>.
──────────────
!online / !idle / !dnd / !invisible
Change the status dot.
──────────────
!clearpresence
Remove the activity and go back to online.
──────────────
!games
List the famous presets you can pick by name or number.
──────────────
!autoquest
Runs every open Discord quest one by one: watch-a-video quests and play-this-game-for-N-minutes quests. Posts a line as each starts and finishes. You claim the orbs and rewards yourself on the Quests page.
──────────────
!stopall
Stop swipes, swipe1, attacks and name locks in THIS channel only.
──────────────
!stopbot [@username]
Pause that account's tasks (or the account seeing it, if no name). It remembers them.
──────────────
!startbot [@username]
Resume the paused tasks of that account.
──────────────
-swipe
Stop the swipe in this channel.
──────────────
-swipe2
Stop swipe2 in this channel.
──────────────
-sreact
Stop self-reacting in this channel.
──────────────
-react [@username]
Stop reacting (reply to their message, or give @username; alone stops all in this channel).
──────────────
-swipe1 [@username]
Stop swipe1 in this channel (for that person, or all).
──────────────
-attack [@username]
Stop attacks in this channel (on that person, or all).
──────────────
-nc
Stop the name changer in this channel.
──────────────
-nclock
Stop the name lock in this channel.
──────────────
-pfplock
Stop the icon lock in this channel.
──────────────
!addbots
Add every hosted account of yours to this group chat (send it from a hosted or admin account that is already in the chat and friends with them).
──────────────
!addmem <username>
Add that user to this group chat (the account must be friends with them).
──────────────
!approve
Accept every pending friend request on this account.
──────────────
!kickbanned
Kick every deleted account from this server or group chat.
──────────────
!setworkers <1-10>
Set how many parallel senders every hosted account uses (default 5).
──────────────
!ping
Reply with pong! and the current ping.
──────────────
!status
Show status of the Discord account.
──────────────
!setdelay <seconds>
Set the reply speed for THIS channel only (default 0.1). !setdelay reset goes back to the default.
──────────────
!add @username
Grant admin access (owner and admins).
──────────────
!dis @username
Remove admin access (owner and admins).
──────────────
vion's bot"""

MENU = HEAD + "\n\n" + TG_SECTION + SEP + IG_SECTION
IG_MENU = HEAD + "\n" + SEP + IG_SECTION


def quote_parts(text, limit=None):
    """Turn a text into blockquote lines (the Discord message box) and split it so no part can
    reach the Discord message limit. Never splits a line."""
    import config
    limit = limit or config.BOX_LIMIT
    out, cur, size = [], [], 0
    for block in text.split(SEP):
        for line in block.strip("\n").split("\n"):
            while len(line) + 3 > limit:            # one absurdly long line: hard-cut it
                if cur:
                    out.append("\n".join(cur))
                    cur, size = [], 0
                out.append("> " + line[:limit - 3])
                line = line[limit - 3:]
            need = len(line) + 3
            if cur and size + need > limit:
                out.append("\n".join(cur))
                cur, size = [], 0
            cur.append("> " + line if line else ">")
            size += need
        cur.append(">")
        size += 2
    if cur:
        out.append("\n".join(cur))
    return [p for p in out if p.strip("> \n")]