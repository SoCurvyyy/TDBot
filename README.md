# TDBot

Discord bot for the AUTD anti-cheat. It mirrors cases, bans and the staff audit log from the game into Discord.
**SPEC.md** is the source of truth for what the bot does.

## First install (OVH Ubuntu server)
```
sudo apt update && sudo apt install -y git python3-venv
git clone https://github.com/SoCurvyyy/TDBot.git ~/TDBot
cd ~/TDBot && sudo bash deploy/setup.sh
sudo nano /etc/autd-bot/.env        # paste the token, API key and IDs yourself
sudo systemctl restart autd-bot
```

## Update
```
cd ~/TDBot && sudo bash deploy/update.sh
```

## Logs
```
journalctl -u autd-bot -n 100 -f
```
