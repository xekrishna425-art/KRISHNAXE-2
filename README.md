# KRISHNAXE Professional Telegram Bot

## Included
- Master bot with inline user menu and admin dashboard
- Multi-bot clone registration using a BotFather token for a bot the submitter owns
- Clone token encryption at rest with Fernet
- SQLite persistence for users, files, channels, settings, clones and download counts
- File links for documents, videos, photos, audio, voice and animations
- Channel membership verification
- Admin commands: /admin /stats /addchannel /removechannel /setcontact /sethelp /setwelcome /maintenance /deletefile /broadcast
- Clone commands on master: /clone /myclones /stopclone

## Security
- Never share bot tokens in chats or screenshots.
- The master token goes only in your local `.env`.
- Clone tokens are encrypted in SQLite. Keep the `.env` FERNET_KEY safe; losing it means saved clone tokens cannot be decrypted.
- This starter allows up to 3 clones per user by default. Change MAX_CLONES_PER_USER in `.env`.
- Only submit tokens for bots you own. Do not collect tokens from other people without their informed consent.
- Run the master bot in a private environment. Keep `.env` and `krishnaxe.db` private.

## Termux installation

```bash
pkg update -y
pkg install python -y
cd ~/downloads
# Extract the ZIP, then enter the project folder
pip install -r requirements.txt
python generate_key.py
```

Copy the generated key. Then create `.env` from `.env.example`:

```bash
cp .env.example .env
nano .env
```

Set:
- MASTER_BOT_TOKEN = a NEW token from BotFather (revoke the token previously exposed)
- MASTER_ADMIN_ID = your Telegram numeric user ID
- MAIN_CHANNEL = @KRISHNAXE (automatically inserted into SQLite on every startup and protected from /removechannel)
- FERNET_KEY = key printed by generate_key.py

Run:

```bash
python app.py
```

## BotFather commands for the MASTER bot

```text
start - Open the bot menu
help - Help and instructions
contact - Contact the bot owner
channels - Show required channels
admin - Open admin dashboard
stats - View bot statistics
addchannel - Add a required channel
removechannel - Remove a required channel
setcontact - Set admin contact
sethelp - Set help message
setwelcome - Set welcome message
maintenance - Toggle maintenance mode
broadcast - Send a message to users
deletefile - Delete a stored file link
clone - Add your own bot as a clone
myclones - List your clone bots
stopclone - Stop one of your clone bots
```

Set commands through BotFather `/setcommands`. Clone bots expose the common user/admin commands handled by the app.

## Important notes
- Add each bot as an administrator in every channel it must verify.
- Public channel usernames are supported by `/addchannel @channel`.
- A clone bot must be started by its owner once if Telegram requires it; its username must be set in BotFather.
- The master process must stay running for all clones to stay online.
- Termux may stop background processes due to Android battery optimization. Use a reliable host for continuous uptime.
- The `/stopclone BOT_ID` command stops a clone temporarily; it is restored on master restart. To permanently remove a clone, delete its row from the `clones` table after stopping it.
- This project is a practical starter, not a guarantee of unlimited scale. Telegram API limits apply.

## Generate Link from text or media
In a private chat with a bot you own, send any of these as the owner:
- Plain text message
- Photo (with optional caption)
- Voice note
- Video or round video note
- Document
- Audio
- Animation/GIF

The bot replies with **GENERATE LINK** and **Cancel** buttons. Tap Generate Link to save the item to SQLite and receive a deep link. Anyone opening the link gets the text/media after passing the required-channel check. The `files` table is migrated automatically with a `text_content` column; existing file records remain intact.
