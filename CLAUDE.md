# Working on TDBot

- Read SPEC.md before changing anything. If you change the bot's behaviour, update SPEC.md in the same commit.
- The game side (Roblox anti-cheat: Security folder, stores, Staff Panel) is built in a separate chat. Data shapes come from SPEC.md section 2. Never write to the game's DataStores except the queue described in section 5.
- Secrets live only in /etc/autd-bot/.env. Never print, log, commit or echo them. Never ask the user to paste them into chat.
- Keep it plain: no emoji in Discord output, no emoji in code or docs.
- Commit small, descriptive commits and push to main so the other chat can read them.
