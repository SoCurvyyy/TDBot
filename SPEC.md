# AUTD Security Discord Bot — Spec v1 (Dec 3, 2026)

A Discord bot for AUTD staff that mirrors the in-game anti-cheat (the `ServerScriptService.Security` folder) into Discord.
Phase 1: alerts and lookups. Phase 2: staff actions from Discord.
The game already holds all the data. The bot talks to Roblox only through **Open Cloud** and opens no inbound ports.

## 1. Hosting and repo
- Runs on the OVH Ubuntu server as a systemd service named `autd-bot` (`Restart=always`), under its own `autd-bot` user.
- Language: Python 3.11+ with discord.py 2.x and httpx. Dependencies are pinned in `requirements.txt`, inside a virtualenv at `/opt/autd-bot/.venv`.
- Repo layout:
  ```
  SPEC.md            this file
  README.md          setup + update steps
  bot/               source
  deploy/setup.sh    first install (user, venv, systemd unit)
  deploy/update.sh   git pull + pip install + restart
  .env.example       every setting, no values
  ```
- Secrets live only in `/etc/autd-bot/.env` (mode 600, owned by autd-bot). `.env` is never committed, and the bot never logs secret values.

### .env keys
| Key | Meaning |
|---|---|
| `DISCORD_TOKEN` | Bot token |
| `ROBLOX_API_KEY` | Open Cloud key (scopes below) |
| `UNIVERSE_ID` | Tester game: `10768570817`. Later: the official AUTD universe |
| `GUILD_ID` | Staff Discord server |
| `CH_CASES` | Channel for new or changed cases |
| `CH_BANS` | Channel for bans and unbans |
| `CH_AUDIT` | Channel for the staff action log |
| `ROLE_OWNER`, `ROLE_ADMIN`, `ROLE_SENIORMOD`, `ROLE_MOD`, `ROLE_TRIALMOD` | Discord role IDs. Each may list several IDs separated by commas (e.g. three Owner roles). `ROLE_TRIALMOD` holds Trial / Junior Mod roles |
| `POLL_SECONDS` | Default 60 |

### Open Cloud key scopes (universe-scoped)
- Phase 1 (read only):
  - `universe-datastores.objects:read`
  - `universe.ordered-data-store.scope.entry:read`
- Phase 2 adds:
  - `universe-datastores.objects:update`
  - `universe-datastores.objects:create`
  - `universe-messaging-service:publish`

## 2. Game data (read-only for the bot except the queue in §5)
All stores use the default scope `global`.

| Store | Key | Contents |
|---|---|---|
| `AUTD_Security_Cases_v1` | `U<userId>` | One case per player (schema below) |
| `AUTD_Security_Open_v1` (ordered) | `<userId>` → unix time last updated | Cases needing attention, newest first |
| `AUTD_Security_Settings_v1` | `Global` | `{PauseAll, Rules={[ruleId]={Shadow?,Off?}}, UpdatedAt, UpdatedBy}` |
| `AUTD_Security_Settings_v1` | `Audit` | Plain list, oldest first, of the last 200 staff actions `{At, By (userId), ByName, Action, Detail}` (from StaffPanel.lua `audit()`). `Detail` may be a string or a table |
| `AUTD_Security_Links_v1` | `L<userId>` / `R<userId>` | Association links / association results |
| `AUTD_Security_Runs_v1` | `H:<Mode>:<World>:<Stage>:<Diff>` | Clear-time and gem histograms per stage |

### Case record (`U<userId>`)
```
{ V=1, UserId, Name, CaseNumber, Status, Created, Updated,      -- unix seconds
  Hold=true|nil, ReviewReason?,
  Incidents=[{Rule, Tier, At, Group, Place, Job, Shadow?, Paused?, Evidence (JSON string, max 800 chars),
              Cleared?, ClearedBy?}],                             -- max 60, oldest dropped
  Ban?={At, By, ByUserId?, Kind?("TempBan"|"PermBan"), Days?, Reason?, Rule?, Tier?, Count?, CaseId},
  HeldRewards?=[{RunId, At, Place, Gains={Num={}, Tables={}, Units=[]}, Restore?, Applied?}],
  Actions?=[...staff action log on this case...], AssocResult? }
```
- Case ID shown everywhere: `AC-<UserId>-<CaseNumber>`.
- Status values: `Open`, `Review`, `Confirmed`, `Banned`, `Cleared`, `Unbanned`.
- Tiers: Critical (bans at 2), High (3), Medium (3), Association (1), Observation and Engineering (never ban). Counts are independent incidents in 30 days, excluding Shadow and Cleared incidents.
- Rules: Arrival.ForgedHandoff, Remote.WrongDirection, Remote.Malformed, Remote.Flood, Vending.Distance, Summon.Location, Lobby.FastStart, Battle.FastClear, Battle.RewardSpike, Association.Strong, Association.Weak. The descriptions are in Config.lua; copy them into `bot/rules.py`.

## 3. Phase 1 — alerts and lookups
**Poller (every `POLL_SECONDS`):**
- Read the top 100 of the `AUTD_Security_Open_v1` ordered store.
- For every user whose value is newer than the bot's last-seen time, read `U<id>` and diff it against the bot's local cache (a SQLite file in `/var/lib/autd-bot`).
- **New incident:** post to `CH_CASES` as an embed containing:
  - Name and user ID, with links to the Roblox profile
  - Case ID and status
  - Rule, tier, and `Shadow` if it applies
  - Evidence, pretty-printed and trimmed
  - The independent count for the tier against its ban threshold
  - Hold state
- **Status changed to Banned:** post to `CH_BANS` with who, kind, days, reason and case ID. Post Unbanned the same way.
- **Audit:** read `Settings/Audit` and post new entries to `CH_AUDIT`.
- Respect Open Cloud rate limits with backoff. One failed poll must never crash the bot.

**Slash commands (everyone with a staff role):**
- `/case <username or userId>`: the full case. Shows incidents (paged), held rewards and the last staff actions. Usernames resolve through the Roblox users API.
- `/open`: the cases needing attention, newest first.
- `/rules`: each rule with its tier, current mode (Shadow / Enforce / Off) and the global pause state.
- `/stage <mode> <world> <stage> <difficulty>`: real-player clear stats (sample count, average, 1st percentile).

**Style:** plain, professional embeds, no emoji, one accent color per tier. Times use Discord's `<t:unix:R>` format.

**Implementation notes (Phase 1, as built):**
- The first poll on a fresh cache records everything already in the stores without posting it. Only activity after that is posted.
- An incident is identified by `Rule|Group` (the game stores one per rule per group). An alert is marked as sent in SQLite only after Discord accepts it, so failures retry and nothing is posted twice.
- The poller reads up to 500 entries of the Open index. The game removes a case from the index on unban or clear, so the bot also re-reads any cached case that drops out of the index. That is how Unbanned is detected.
- Other status changes (Confirmed, Cleared, Review) post a short embed to `CH_CASES`. A case reopening because of a new incident only posts the incident.
- More than 10 new incidents on one case, or 20 new audit entries, in one poll are summarised instead of flooding the channel.
- Slash command replies are ephemeral (only the staff member sees them). Commands are registered to `GUILD_ID` only.
- The service runs a copy of `bot/` from `/opt/autd-bot/app` (home folders are not readable by the `autd-bot` user). `deploy/update.sh` refreshes that copy.
- Rule tiers and descriptions in `bot/rules.py` are copied from `Security.Config` (Version "2026-12-03 v3"). Update both together.

## 4. Discord roles → permissions (must match the game)
| Discord role | Game role | Allowed |
|---|---|---|
| Trial Mod | (Discord only) | View |
| Mod | Mod (250) | View, Clear false positive |
| Senior Mod | SeniorMod (251) | + Confirm, Hold / release results, Temp ban (1–30 days) |
| Admin | Admin (252–253) | + Perm ban, Unban, Appeals, Restore rewards |
| Owner | Owner (254–255) | + Rule modes, Pause all |

Nobody may act on their own linked Roblox account. Every action requires a reason, except Hold release and Restore.

## 5. Phase 2 — actions from Discord (needs a small game-side change, done in the game chat)
The bot never edits case records directly, so there is one code path and no write races with game servers.
1. The bot adds a command to the queue key `AUTD_Security_Settings_v1 / BotQueue` using an Open Cloud update with etag (If-Match) and a retry:
   ```
   {Id=<uuid>, At, Action="Clear"|"Confirm"|"TempBan"|"PermBan"|"Unban"|"Hold"|"Restore"|"SetRule"|"Pause",
    Arg={UserId, Index?, Days?, Reason?, On?, Rule?, Mode?, Paused?},
    By={DiscordId, DiscordName, Role, RobloxUserId?}}
   ```
2. Then it publishes `{Kind="BotQueue"}` to the MessagingService topic `AUTDSecurity` so a live server picks the command up at once. Servers also check the queue every 60 seconds.
3. The game (lobby server) takes each command once, checks the role again, and runs it through the same code as the Staff Panel. It writes the result to `BotResults/<Id>`. The audit log records the actor as `Discord:<name>`.
4. The bot polls `BotResults` and replies to the staff member (ephemeral), then posts to `CH_AUDIT`.
- Buttons on case embeds: Clear, Confirm, Hold / Release, Temp ban, Perm ban, Unban, Restore. Each opens a modal for the reason (and days). Buttons the clicker's role can't use are greyed out.
- Ban fallback: if no server takes a ban within 2 minutes, the bot may ban directly through the Open Cloud User Restrictions API (`universe.user-restriction:write`). It uses the same display message, `Banned for exploiting. Case <ID>. Appeal in our Discord: https://discord.gg/Dg2fgTCYSA`, and logs the ban to `BotQueue` so the case record is updated by the next server.

## 6. Later
- **Appeals channel:** players open an appeal through a button or form. It creates a thread with the case summary. Admins decide, pending the owner's answer on who makes the final call.
- **Official game move:** change `UNIVERSE_ID` and the API key. The stores start empty there.

## 7. Done when
- Phase 1:
  - The bot runs as a service and survives a reboot.
  - A Studio-free live incident on the tester game shows up in `CH_CASES` within 2 polls.
  - `/case` works by username and by ID.
  - `deploy/update.sh` updates the bot in one command.
- Phase 2 (after the game-side queue ships): each action, run from Discord, shows the same result as the Staff Panel and appears in the in-game audit log.
