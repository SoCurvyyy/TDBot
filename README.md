# TDBot

Discord bot for the AUTD anti-cheat. It mirrors cases, bans and the staff audit log from the game into Discord,
and lets staff act on cases from Discord. **SPEC.md** is the source of truth for what the bot does.
- Phase 1 (alerts and lookups) and Phase 2 (actions from Discord) are built.
- The bot never edits case records. Its only DataStore write is appending commands to `Settings/BotQueue`.
  A lobby server runs each one through the Staff Panel's code.

## What it does
- Every `POLL_SECONDS` (default 60) it reads the game's anti-cheat stores through Open Cloud and posts:
  - new incidents and case status changes to `CH_CASES`
  - bans and unbans to `CH_BANS`
  - staff actions from the in-game Staff Panel to `CH_AUDIT`
- The very first poll fills the local cache without posting old history. After that, each alert is posted once.
- Slash commands for staff (anyone with a `ROLE_*` role). Replies are only visible to the person who ran them.
  - `/case <username or userId>`: the full case, incidents paged with Previous / Next
  - `/open`: cases needing attention, newest first
  - `/rules`: every rule, its tier, its live mode (Shadow / Enforce / Off) and the global pause
  - `/stage <mode> <world> <stage> <difficulty>`: real-player clear time and gem stats (names are case-sensitive)
  - `/link`: get a code to enter in the in-game Staff Panel's Discord tab. `/link show:status` shows your link.
  - `/unlink`: remove your link

## Acting on cases (Phase 2)
1. Link once: run `/link`, then in Roblox open the Staff Panel, go to the Discord tab and enter the code within 15 minutes.
2. Use the buttons on case alerts or on `/case`: Clear, Confirm, Hold / Release, Temp ban, Perm ban, Unban, Restore.
   Bans ask for a reason (and days for a temp ban). Clear can take an incident number (`#N` in `/case`).
3. The reply comes from the game. You act as your linked Roblox account, at the lower of your Discord role and its
   AUTD group role, and never on your own case. The action appears in the audit channel.

If no lobby server is running, actions wait in the queue for up to 1 hour. A Temp or Perm ban that no server
answers within 2 minutes is applied directly through Roblox (after the same rank checks) and recorded on the case
when a lobby server starts.

## Where things live (server)
| Path | What |
|---|---|
| `~/TDBot` | git checkout (pull here) |
| `/opt/autd-bot/app` | copy of `bot/` the service runs |
| `/opt/autd-bot/.venv` | Python 3.12 virtualenv |
| `/etc/autd-bot/.env` | settings and secrets (mode 600, owner autd-bot). Never commit or paste it anywhere |
| `/var/lib/autd-bot/state.sqlite` | cache of what has been posted |
| `autd-bot.service` | systemd service, `Restart=always`, starts on boot |

## Settings (`/etc/autd-bot/.env`)
Every key is listed in `.env.example` and explained in SPEC.md section 1.
- `ROLE_*` may hold several role IDs separated by commas, e.g. `ROLE_OWNER=111,222,333`.
- `ROLE_TRIALMOD` is for Trial / Junior Mod roles (view only).
- Edit: `sudo nano /etc/autd-bot/.env`, then `sudo systemctl restart autd-bot`.

Discord bot: invite with the `bot` and `applications.commands` scopes. It needs View Channel, Send Messages
and Embed Links in the three alert channels. If it is ever removed, the log prints an invite link.

Roblox Open Cloud key, limited to the game's universe, with the server IP in Accepted IP addresses:
- universe-datastores: Read Entry, Create Entry, Update Entry
  (`universe-datastores.objects:read`, `:create`, `:update`)
- ordered-data-store: Read Entry (`universe.ordered-data-store.scope.entry:read`)
- messaging-service: Publish (`universe-messaging-service:publish`)
- user-restrictions: Write (`universe.user-restriction:write`), used only by the ban fallback

## First install (Ubuntu 22.04+)
```
git clone https://github.com/SoCurvyyy/TDBot.git ~/TDBot
cd ~/TDBot && sudo bash deploy/setup.sh
sudo nano /etc/autd-bot/.env        # fill in the token, API key and IDs yourself
sudo systemctl restart autd-bot
```
`setup.sh` installs a stable Python 3.11+ (Ubuntu 22.04's "3.11" is a pre-release, so it uses Python 3.12 from
the deadsnakes PPA), creates the `autd-bot` user, the venv, the settings file and the service. It is safe to run again.

## Update
```
cd ~/TDBot && sudo bash deploy/update.sh
```
This pulls `main`, reinstalls requirements and restarts the bot.

## Logs and status
```
journalctl -u autd-bot -n 100 -f
systemctl status autd-bot
```
Each poll logs one line: `Poll done: N open, N case(s) checked, N alert(s) posted`, followed by any errors.
Common errors:
- `BotQueue` / `INSUFFICIENT_SCOPE` on an action: the API key is missing a Phase 2 scope (see Settings).
- `Missing Access` / `not a member of GUILD_ID`: invite the bot (link is in the log) or fix `GUILD_ID`.
- `required scope ... is missing` / `INSUFFICIENT_SCOPE`: add the scope to the Roblox API key (no restart needed).
- `Missing settings`: a key in `/etc/autd-bot/.env` is empty.

## Moving to the official game
Change `UNIVERSE_ID`, give the API key the same scopes on the new universe (or make a new key), then restart.
The stores start empty there. To start the bot's cache fresh as well: `sudo systemctl stop autd-bot`,
`sudo rm /var/lib/autd-bot/state.sqlite`, `sudo systemctl start autd-bot`.

## Development
```
python -m venv .venv && .venv/bin/pip install -r requirements.txt
python -m unittest tests.test_poller tests.test_actions
```
Rule tiers and descriptions in `bot/rules.py` are copied from the game's `Security.Config`; update both together.
Follow CLAUDE.md: no emoji, no secrets in code or logs, small commits to `main`.
