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
- On a fresh cache, existing cases and existing audit entries are recorded without posting. Cases and the audit log are seeded separately, each on its own first successful read, so a failing Open index (logged as a warning every poll) never silences the audit log. Only activity after that is posted. A Discord refusal (for example a missing channel permission) is logged and retried next poll.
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

## 5. Phase 2 — actions from Discord (game side LIVE: Security "2026-12-04 v4", lobby v1577)
The bot never edits case records. It only appends commands to one key. A lobby server runs each command once,
through the same code as the in-game Staff Panel (`Security.BotQueue` -> `StaffPanel.Run`).

### Keys (store `AUTD_Security_Settings_v1`, scope `global`)
| Key | Written by | Shape |
|---|---|---|
| `BotQueue` | bot (append only) | JSON list of commands (below). A lobby server claims the whole list atomically and sets it to `[]` |
| `BotResults` | game | JSON list, oldest first, last 200: `{Id, At, Action, UserId?, Ok, Message}` |
| `DiscordLinks` | game | JSON object `{ "<discordId>": {UserId, Name, DiscordName, At} }`. Read it to show link status |
| `DiscordPending` | game | Internal (codes from `LinkStart`). The bot never reads or writes it |

### Command
```json
{"Id": "<uuid4>", "At": <unix seconds>, "Action": "<see below>",
 "Arg": {"UserId": 123, "Index": 2, "Days": 3, "Reason": "...", "On": true, "Rule": "Remote.Flood", "Mode": "Shadow", "Paused": false, "Code": "ABC123", "AlreadyBanned": true},
 "By": {"DiscordId": "<snowflake as string>", "DiscordName": "<display name>", "Role": "Mod"|"SeniorMod"|"Admin"|"Owner"}}
```
- Only the `Arg` fields an action needs are required. Reasons are limited to 200 characters, and control characters are removed.
- `Id` must be unique. The game ignores an `Id` already in `BotResults`, so retries are safe.
- Commands older than 1 hour are refused as expired.
- `By.Role` is the highest staff role the member has in Discord. Trial Mods cannot send actions.

| Action | Arg | Game permission (lower of Discord role and linked group rank) |
|---|---|---|
| `LinkStart` | `Code` (6 to 12 characters, A-Z and 0-9) | none: makes the code valid for 15 minutes |
| `Unlink` | none | none: removes this Discord account's link |
| `Clear` | `UserId`, `Index?` (one incident, otherwise all), `Reason?` | Mod |
| `Confirm` | `UserId`, `Reason?` | SeniorMod |
| `Hold` | `UserId`, `On` (true or false), `Reason?` | SeniorMod |
| `TempBan` | `UserId`, `Days` (1 to 30), `Reason` (required) | SeniorMod |
| `PermBan` | `UserId`, `Reason` (required) | Admin |
| `Unban` | `UserId`, `Reason?` | Admin |
| `Restore` | `UserId`, `Reason?` | Admin |
| `SetRule` | `Rule`, `Mode` (`Shadow`, `Enforce` or `Off`) | Owner |
| `Pause` | `Paused` (true or false) | Owner |

### Write protocol (Open Cloud Data Stores v1)
1. Read `BotQueue` with `GET .../standard-datastores/datastore/entries/entry`. Keep the `roblox-entry-version` response header. A 404 means the list is empty.
2. Append the command and write it back with `POST .../entries/entry`:
   - Add `matchVersion=<version>` when the key exists, or `exclusiveCreate=true` when it doesn't.
   - Send `content-md5` set to the base64 MD5 of the body.
   - On 412 or 409, re-read and retry, up to 5 times.
3. Ping the servers: `POST /messaging-service/v1/universes/{universeId}/topics/AUTDSecurity` with body `{"message": "{\"Kind\":\"BotQueue\"}"}`. The message is JSON text; the game decodes it. Lobby servers also check the queue every 60 seconds.
4. Poll `BotResults` every 5 seconds for up to 2 minutes, matching on `Id`. Then reply to the staff member (ephemeral) with `Message`. Show `Ok=false` messages as they are. They are written for staff, for example "Administrators and above can give permanent bans."
5. If nothing comes back after 2 minutes, reply "No lobby server is running; the action will run when one starts." and keep watching `BotResults` for that `Id`. Bans are the exception, below.

### Linking (/link)
- `/link`: generate a 6-character code (A-Z and 0-9, avoiding 0, O, 1 and I). Queue `LinkStart` with it, then tell the member (ephemeral): "In Roblox, open the Staff Panel, go to the Discord tab, enter CODE within 15 minutes."
- `/link status`: read `DiscordLinks[discordId]`.
- `/unlink`: queue `Unlink`.
- Until linked, every action is refused by the game with "Link your Roblox account first: run /link." The bot may check `DiscordLinks` first and say this itself.
- The game acts as the linked Roblox account, at the lower of the Discord role and that account's AUTD group role. It logs the actor as `Discord:<DiscordName>` in the case's `Actions` and in `Audit`, and refuses actions on the member's own case.

### Buttons
- Case embeds (alerts and `/case`) get these buttons: Clear, Confirm, Hold or Release, Temp ban, Perm ban, Unban, Restore.
- Bans open a modal for the reason, and for days on a temp ban. Other actions take an optional reason.
- Only show or enable buttons the clicker's Discord role allows. The game re-checks anyway.

### Ban fallback (only when no lobby server answers a TempBan or PermBan within 2 minutes)
1. Ban directly with `PATCH /cloud/v2/universes/{universeId}/user-restrictions/{userId}?updateMask=gameJoinRestriction`. Set `gameJoinRestriction` to:
   - `active: true`
   - `duration`: `"<days*86400>s"` for a temp ban, omitted for a permanent one
   - `displayReason`: `"Banned for exploiting. Case AC-<userId>-<caseNumber>. Appeal in our Discord: https://discord.gg/Dg2fgTCYSA"`, with `" (N days)"` appended for a temp ban
   - `privateReason`: `"<caseId> | <action> by Discord:<name>: <reason>"`
   - `excludeAltAccounts: false`
2. Then queue the same ban again with a new `Id` and `Arg.AlreadyBanned=true`. The game records it on the case without banning twice.
3. The bot must not unban this way. Unban always goes through the queue.

### Implementation notes (Phase 2, as built)
- `/link status` is `/link show:status` in Discord (a command cannot also be a subcommand group). `/link` and `/unlink` need Mod or above, because Trial Mods cannot send actions; anyone with a staff role can see their status.
- `/link` replies with the code at once and does not wait for `BotResults`. The Staff Panel's Discord tab processes the queue itself when the code is entered.
- Buttons follow the case state: Hold or Release, Temp ban and Perm ban or Unban (if banned), and Restore only when held rewards are waiting. Alert messages are shared, so they show every button for the state and check the clicker's role on click. `/case` is private, so it shows only the buttons the member's role allows.
- Buttons are persistent (custom_id `autd:a:<button>:<userId>`), so alert buttons keep working after a restart.
- `Clear` asks for an optional incident number. `/case` and incident alerts show `#N`, the 1-based position in `Incidents` that the game uses as `Index`.
- The ban fallback bypasses the game, so before banning the bot repeats the game's checks: the member must be linked, the target must not be the linked account, the acting role is the lower of the Discord role and the linked account's AUTD group rank (public groups API), and the target must not be staff of that rank or higher. If those checks cannot be completed, the ban is not applied directly and stays queued.
- A result that arrives after the 2-minute wait is sent as a follow-up while Discord allows it (15 minutes). The action is always in `CH_AUDIT` once a server runs it.

### Extra Open Cloud key scopes for Phase 2
- `universe-datastores.objects:create`
- `universe-datastores.objects:update`
- `universe-messaging-service:publish`
- `universe.user-restriction:write` (ban fallback)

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
