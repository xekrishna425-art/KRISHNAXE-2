import os
import logging
import sqlite3
import secrets
import asyncio
from pathlib import Path

from dotenv import load_dotenv
from cryptography.fernet import Fernet, InvalidToken
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, Bot
from telegram.constants import ChatType
from telegram.error import TelegramError
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)

load_dotenv()
MASTER_TOKEN = os.getenv("MASTER_BOT_TOKEN", "9151841138:AAGBf4I5RzfKSmMDg0-bOeBqiOyBaSbkOUU").strip()
ADMIN_ID = int(os.getenv("MASTER_ADMIN_ID", "9233306228"))
FERNET_KEY = os.getenv("FERNET_KEY", "ltrYX9majNkySFq3LnzbjVnIIFNfSEQRudlFD0kNXHM=").strip()
DB_PATH = os.getenv("DB_PATH", "krishnaxe.db")
MAX_CLONES_PER_USER = int(os.getenv("MAX_CLONES_PER_USER", "3"))
MAIN_CHANNEL = os.getenv("MAIN_CHANNEL", "@KRISHNAXE").strip()

if not MASTER_TOKEN or not ADMIN_ID or not FERNET_KEY:
    raise SystemExit("Configure MASTER_BOT_TOKEN, MASTER_ADMIN_ID and FERNET_KEY in .env")

try:
    cipher = Fernet(FERNET_KEY.encode())
except Exception as exc:
    raise SystemExit("FERNET_KEY is invalid. Generate one with: python generate_key.py") from exc

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
log = logging.getLogger("KRISHNAXE")

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA foreign_keys=ON")

db.executescript("""
CREATE TABLE IF NOT EXISTS users (
    bot_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    username TEXT,
    first_name TEXT,
    joined_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (bot_id, user_id)
);
CREATE TABLE IF NOT EXISTS files (
    bot_id TEXT NOT NULL,
    code TEXT NOT NULL,
    file_id TEXT NOT NULL,
    file_type TEXT NOT NULL,
    file_name TEXT,
    uploaded_by INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (bot_id, code)
);
CREATE TABLE IF NOT EXISTS send_targets (
    bot_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (bot_id, chat_id)
);
CREATE TABLE IF NOT EXISTS channels (
    bot_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    PRIMARY KEY (bot_id, channel)
);
CREATE TABLE IF NOT EXISTS settings (
    bot_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (bot_id, key)
);
CREATE TABLE IF NOT EXISTS clones (
    bot_id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    token_encrypted TEXT NOT NULL,
    username TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS bans (
    bot_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (bot_id, user_id)
);
""")
# Backward-compatible schema migration for text posts.
file_columns = {row[1] for row in db.execute("PRAGMA table_info(files)").fetchall()}
if "text_content" not in file_columns:
    db.execute("ALTER TABLE files ADD COLUMN text_content TEXT")
db.commit()

MASTER_ID = "master"
running_clones = {}
clone_start_lock = asyncio.Lock()


def q(sql, params=(), one=False, all_rows=False, commit=False):
    cur = db.execute(sql, params)
    result = cur.fetchone() if one else (cur.fetchall() if all_rows else None)
    if commit:
        db.commit()
    return result


def setting(bot_id, key, default=""):
    row = q("SELECT value FROM settings WHERE bot_id=? AND key=?", (bot_id, key), one=True)
    return row["value"] if row else default


def set_setting(bot_id, key, value):
    q("INSERT INTO settings(bot_id,key,value) VALUES(?,?,?) "
      "ON CONFLICT(bot_id,key) DO UPDATE SET value=excluded.value",
      (bot_id, key, str(value)), commit=True)


def add_user(bot_id, user):
    q("INSERT OR IGNORE INTO users(bot_id,user_id,username,first_name) VALUES(?,?,?,?)",
      (bot_id, user.id, user.username or "", user.first_name or ""), commit=True)


def is_owner(bot_id, user_id):
    if bot_id == MASTER_ID:
        return user_id == ADMIN_ID
    row = q("SELECT owner_id FROM clones WHERE bot_id=?", (bot_id,), one=True)
    return bool(row and row["owner_id"] == user_id)


def get_channels(bot_id):
    return [r["channel"] for r in q(
        "SELECT channel FROM channels WHERE bot_id=? ORDER BY channel", (bot_id,), all_rows=True
    )]


def main_menu(bot_id, user_id):
    rows = [
        [InlineKeyboardButton("📣 Update Channel", url=f"https://t.me/{MAIN_CHANNEL.lstrip('@')}")],
        *([[InlineKeyboardButton("🤖 Create My Own Clone", callback_data="master|create_clone")]] if bot_id == MASTER_ID else []),
        [InlineKeyboardButton("📁 Help", callback_data=f"{bot_id}|help"),
         InlineKeyboardButton("📢 Channels", callback_data=f"{bot_id}|channels")],
        [InlineKeyboardButton("📩 Contact Admin", callback_data=f"{bot_id}|contact")]
    ]
    if is_owner(bot_id, user_id):
        rows.append([InlineKeyboardButton("👑 Admin Dashboard", callback_data=f"{bot_id}|admin")])
    return InlineKeyboardMarkup(rows)


def admin_keyboard(bot_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✍️ Start Message", callback_data=f"{bot_id}|set_welcome"),
         InlineKeyboardButton("🖼 Start Photo", callback_data=f"{bot_id}|set_photo")],
        [InlineKeyboardButton("📢 Force Sub Channels", callback_data=f"{bot_id}|channels"),
         InlineKeyboardButton("👥 Moderators", callback_data=f"{bot_id}|moderators")],
        [InlineKeyboardButton("🗑 Auto Delete", callback_data=f"{bot_id}|auto_delete"),
         InlineKeyboardButton("🚫 No Forward Mode", callback_data=f"{bot_id}|no_forward")],
        [InlineKeyboardButton("🔑 Token Status", callback_data=f"{bot_id}|access_token"),
         InlineKeyboardButton("💾 Database Backup Info", callback_data=f"{bot_id}|transfer_db")],
        [InlineKeyboardButton("🛠 Maintenance: " + ("ON" if setting(bot_id, "maintenance", "off") == "on" else "OFF"), callback_data=f"{bot_id}|toggle_maintenance"),
         InlineKeyboardButton("🔄 Restart Info", callback_data=f"{bot_id}|restart")],
        [InlineKeyboardButton("📣 Select Channel", callback_data=f"{bot_id}|select_channel"),
         InlineKeyboardButton("👥 Select Group", callback_data=f"{bot_id}|select_group")],
        [InlineKeyboardButton("➕ Add Channel/Group", callback_data=f"{bot_id}|add_target_help")],
        [InlineKeyboardButton("📊 Statistics", callback_data=f"{bot_id}|stats"),
         InlineKeyboardButton("📣 Broadcast", callback_data=f"{bot_id}|broadcast_prompt")],
        [InlineKeyboardButton("📁 File Management", callback_data=f"{bot_id}|file_management"),
         InlineKeyboardButton("🧹 Clear My Files", callback_data=f"{bot_id}|clear_files")],
        [InlineKeyboardButton("👤 User Management", callback_data=f"{bot_id}|user_management"),
         InlineKeyboardButton("⛔ Ban User", callback_data=f"{bot_id}|ban_prompt")],
        [InlineKeyboardButton("✅ Unban User", callback_data=f"{bot_id}|unban_prompt"),
         InlineKeyboardButton("📥 Download Stats", callback_data=f"{bot_id}|download_stats")],
        [InlineKeyboardButton("📝 Help Settings", callback_data=f"{bot_id}|helpinfo"),
         InlineKeyboardButton("📩 Contact Settings", callback_data=f"{bot_id}|contactinfo")],
        [InlineKeyboardButton("🔗 Link Settings", callback_data=f"{bot_id}|link_settings"),
         InlineKeyboardButton("🔐 Privacy Settings", callback_data=f"{bot_id}|privacy_settings")],
        [InlineKeyboardButton("⚙️ Bot Settings", callback_data=f"{bot_id}|bot_settings"),
         InlineKeyboardButton("🧾 Clone Info", callback_data=f"{bot_id}|clone_info")],
        [InlineKeyboardButton("📣 Select Channel", callback_data=f"{bot_id}|select_channel"),
         InlineKeyboardButton("👥 Select Group", callback_data=f"{bot_id}|select_group")],
        [InlineKeyboardButton("➕ Add Channel/Group", callback_data=f"{bot_id}|add_target_help")],
        [InlineKeyboardButton("📊 Statistics", callback_data=f"{bot_id}|stats"),
         InlineKeyboardButton("📢 Channels", callback_data=f"{bot_id}|channels")],
        [InlineKeyboardButton("🛠 Maintenance: " + ("ON" if setting(bot_id, "maintenance", "off") == "on" else "OFF"),
                              callback_data=f"{bot_id}|maintenance")],
        [InlineKeyboardButton("📩 Contact Settings", callback_data=f"{bot_id}|contactinfo"),
         InlineKeyboardButton("❓ Help Settings", callback_data=f"{bot_id}|helpinfo")],
        [InlineKeyboardButton("⬅️ Main Menu", callback_data=f"{bot_id}|home")]
    ])


async def send_home(update, context, bot_id):
    user = update.effective_user
    add_user(bot_id, user)
    if q("SELECT 1 FROM bans WHERE bot_id=? AND user_id=?", (bot_id, user.id), one=True):
        await update.effective_message.reply_text("You are not allowed to use this bot.")
        return
    if setting(bot_id, "maintenance", "off") == "on" and not is_owner(bot_id, user.id):
        await update.effective_message.reply_text("🔧 Bot is under maintenance. Please try later.")
        return
    welcome = setting(bot_id, "welcome", "👋 Welcome! I am a file store bot. Send a file link to receive a file.")
    photo_id = setting(bot_id, "start_photo", "")
    markup = main_menu(bot_id, user.id)
    if photo_id:
        try:
            await update.effective_message.reply_photo(photo_id, caption=welcome, reply_markup=markup)
            return
        except TelegramError:
            log.warning("Could not send configured start photo for %s", bot_id)
    await update.effective_message.reply_text(welcome, reply_markup=markup)


async def deliver_file(update, context, bot_id, code):
    row = q("SELECT file_id,file_type,file_name,text_content FROM files WHERE bot_id=? AND code=?",
            (bot_id, code), one=True)
    if not row:
        await update.effective_message.reply_text("❌ File not found.")
        return
    file_id, kind, file_name = row["file_id"], row["file_type"], row["file_name"]
    text_content = row["text_content"] or ""
    chat_id = update.effective_chat.id
    if kind == "text":
        sent_message = await context.bot.send_message(chat_id, text_content)
    elif kind == "document":
        sent_message = await context.bot.send_document(chat_id, file_id, caption=file_name or None)
    elif kind == "video":
        sent_message = await context.bot.send_video(chat_id, file_id, caption=file_name or None)
    elif kind == "photo":
        sent_message = await context.bot.send_photo(chat_id, file_id, caption=file_name or None)
    elif kind == "audio":
        sent_message = await context.bot.send_audio(chat_id, file_id, caption=file_name or None)
    elif kind == "voice":
        sent_message = await context.bot.send_voice(chat_id, file_id)
    elif kind == "animation":
        sent_message = await context.bot.send_animation(chat_id, file_id, caption=file_name or None)
    elif kind == "video_note":
        sent_message = await context.bot.send_video_note(chat_id, file_id)
    else:
        await update.effective_message.reply_text("This file type is not supported.")
        return
    delete_minutes = int(setting(bot_id, "auto_delete_minutes", "0") or 0)
    if delete_minutes > 0:
        async def delayed_delete(chat_id, message_id, seconds):
            await asyncio.sleep(seconds)
            try:
                await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
            except TelegramError:
                log.warning("Auto-delete failed for message %s", message_id)
        asyncio.create_task(delayed_delete(chat_id, sent_message.message_id, delete_minutes * 60))
    q("INSERT OR IGNORE INTO downloads(bot_id,code,user_id) VALUES(?,?,?)",
      (bot_id, code, update.effective_user.id), commit=True)


# Add downloads table separately to keep older DB upgrades safe.
db.execute("""CREATE TABLE IF NOT EXISTS downloads (
    bot_id TEXT NOT NULL, code TEXT NOT NULL, user_id INTEGER NOT NULL,
    downloaded_at TEXT DEFAULT CURRENT_TIMESTAMP
)""")
db.commit()


def make_handlers(app, bot_id):
    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
        add_user(bot_id, update.effective_user)
        if context.args:
            code = context.args[0]
            if not q("SELECT 1 FROM files WHERE bot_id=? AND code=?", (bot_id, code), one=True):
                await update.message.reply_text("❌ File not found.")
                return
            context.user_data["pending_code"] = code
            channels = get_channels(bot_id)
            if not channels:
                await deliver_file(update, context, bot_id, code)
                return
            buttons = []
            for stored in channels:
                ch, invite = (stored.split("|", 1) + [""])[:2] if "|" in stored else (stored, "")
                join_url = invite or f"https://t.me/{ch.lstrip('@')}"
                buttons.append([InlineKeyboardButton(f"📢 Join {ch}", url=join_url)])
            buttons.append([InlineKeyboardButton("✅ I Joined – Verify", callback_data=f"{bot_id}|verify")])
            await update.message.reply_text(
                "🔒 Join all required channels, then tap Verify.",
                reply_markup=InlineKeyboardMarkup(buttons)
            )
            return
        await send_home(update, context, bot_id)

    async def verify(update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        code = context.user_data.get("pending_code")
        if not code:
            await query.message.reply_text("Link expired. Open the file link again.")
            return
        for stored_channel in get_channels(bot_id):
            channel = stored_channel.split("|", 1)[0]
            try:
                member = await context.bot.get_chat_member(channel, query.from_user.id)
                if member.status not in ("member", "administrator", "creator"):
                    await query.answer("Please join all required channels first.", show_alert=True)
                    return
            except TelegramError:
                log.exception("Cannot verify channel %s for bot %s", channel, bot_id)
                await query.message.reply_text(
                    f"Cannot verify {channel}. Ensure this bot is an admin in that channel."
                )
                return
        await deliver_file(update, context, bot_id, code)
        context.user_data.pop("pending_code", None)

    async def receive_content(update: Update, context: ContextTypes.DEFAULT_TYPE):
        # Clone-token entry is handled separately by the master bot.
        if context.user_data.get("awaiting_clone_token"):
            return
        msg = update.effective_message
        # Save forwarded channel/group as a selectable target if bot has permission.
        origin = getattr(msg, "forward_origin", None)
        origin_chat = getattr(origin, "chat", None) if origin else None
        if origin_chat and is_owner(bot_id, update.effective_user.id):
            chat_id = str(origin_chat.id)
            title = getattr(origin_chat, "title", None) or getattr(origin_chat, "username", None) or chat_id
            kind = "channel" if getattr(origin_chat, "type", "") == "channel" else "group"
            try:
                member = await context.bot.get_chat_member(int(chat_id), context.bot.id)
                status = getattr(member, "status", "")
                if status not in ("administrator", "creator"):
                    await msg.reply_text("⚠️ Bot must be admin in that channel/group before saving it.")
                    return
                q("INSERT OR REPLACE INTO send_targets(bot_id,chat_id,title,kind) VALUES(?,?,?,?)",
                  (bot_id, chat_id, title, kind), commit=True)
                await msg.reply_text(f"✅ Saved {kind}: {title}\\nOpen Admin Dashboard → Select {kind.title()}.")
            except TelegramError:
                await msg.reply_text("❌ Could not verify bot permissions. Add bot as admin and forward a fresh post.")
            return
        if context.user_data.get("awaiting_post_content") and is_owner(bot_id, update.effective_user.id):
            if not context.user_data.get("post_target"):
                await msg.reply_text("Select a channel/group first.")
                return
            context.user_data["post_draft_message_id"] = msg.message_id
            context.user_data["post_draft_chat_id"] = msg.chat_id
            context.user_data["awaiting_post_content"] = False
            await msg.reply_text(
                "Preview draft received. Publish to selected target?",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ Send", callback_data=f"{bot_id}|confirm_post"),
                     InlineKeyboardButton("❌ Cancel", callback_data=f"{bot_id}|cancel_post")]
                ])
            )
            return
        pending = context.user_data.get("awaiting_setting")
        if pending and is_owner(bot_id, update.effective_user.id):
            msg = update.effective_message
            if pending == "start_photo":
                if not msg.photo:
                    await msg.reply_text("Please send an image/photo.")
                    return
                value = msg.photo[-1].file_id
            elif pending in ("auto_delete", "no_forward", "maintenance"):
                value = (msg.text or "").strip().lower()
                if value not in ("on", "off"):
                    await msg.reply_text("Send ON or OFF.")
                    return
            elif pending == "force_channel":
                parts=(msg.text or "").strip().split()
                if not parts:
                    await msg.reply_text("Send @username or -100channelid and invite URL.")
                    return
                channel=parts[0]
                invite=parts[1] if len(parts)>1 else ""
                if not (channel.startswith("@") or (channel.startswith("-100") and channel[1:].isdigit())):
                    await msg.reply_text("Invalid channel. Use @username or numeric -100 channel ID.")
                    return
                if channel.startswith("-100") and not invite.startswith(("https://t.me/+","https://t.me/joinchat/")):
                    await msg.reply_text("Private channel requires an invite link after its ID.")
                    return
                stored=f"{channel}|{invite}" if invite else channel
                q("INSERT OR IGNORE INTO channels(bot_id,channel) VALUES(?,?)",(bot_id,stored),commit=True)
                context.user_data.pop("awaiting_setting",None)
                await msg.reply_text(f"✅ Force-sub channel added. Total: {len(get_channels(bot_id))}")
                return
            elif pending in ("ban_user", "unban_user"):
                try:
                    target = int((msg.text or "").strip())
                except ValueError:
                    await msg.reply_text("Send a numeric Telegram user ID.")
                    return
                table = "bans"
                if pending == "ban_user":
                    q("INSERT OR IGNORE INTO bans(bot_id,user_id) VALUES(?,?)", (bot_id, target), commit=True)
                else:
                    q("DELETE FROM bans WHERE bot_id=? AND user_id=?", (bot_id, target), commit=True)
                context.user_data.pop("awaiting_setting", None)
                await msg.reply_text("✅ User action saved.")
                return
            elif pending == "moderators":
                value = (msg.text or "").strip()
                if not value or any(not part.isdigit() for part in value.split()):
                    await msg.reply_text("Send numeric Telegram IDs separated by spaces.")
                    return
            else:
                value = (msg.text or "").strip()
                if not value:
                    await msg.reply_text("Please send a non-empty value.")
                    return
            set_setting(bot_id, pending, value)
            context.user_data.pop("awaiting_setting", None)
            await msg.reply_text(f"✅ Saved {pending.replace('_', ' ').title()}.")
            return
        if not is_owner(bot_id, update.effective_user.id):
            return

        msg = update.effective_message
        draft = None
        if msg.text and not msg.text.startswith("/"):
            draft = {"kind": "text", "file_id": "", "name": "", "text": msg.text}
        elif msg.document:
            draft = {"kind": "document", "file_id": msg.document.file_id,
                     "name": msg.caption or msg.document.file_name or "", "text": ""}
        elif msg.video:
            draft = {"kind": "video", "file_id": msg.video.file_id,
                     "name": msg.caption or "", "text": ""}
        elif msg.photo:
            draft = {"kind": "photo", "file_id": msg.photo[-1].file_id,
                     "name": msg.caption or "", "text": ""}
        elif msg.audio:
            draft = {"kind": "audio", "file_id": msg.audio.file_id,
                     "name": msg.caption or "", "text": ""}
        elif msg.voice:
            draft = {"kind": "voice", "file_id": msg.voice.file_id,
                     "name": msg.caption or "", "text": ""}
        elif msg.animation:
            draft = {"kind": "animation", "file_id": msg.animation.file_id,
                     "name": msg.caption or "", "text": ""}
        elif msg.video_note:
            draft = {"kind": "video_note", "file_id": msg.video_note.file_id,
                     "name": "", "text": ""}
        else:
            return

        context.user_data["content_draft"] = draft
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("🔗 GENERATE LINK", callback_data=f"{bot_id}|generate_link"),
            InlineKeyboardButton("✖️ Cancel", callback_data=f"{bot_id}|cancel_draft")
        ]])
        await msg.reply_text(
            f"✅ {draft['kind'].replace('_', ' ').title()} received.\n"
            "Tap GENERATE LINK to create a shareable link.",
            reply_markup=keyboard
        )

    async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not is_owner(bot_id, update.effective_user.id):
            await update.message.reply_text("⛔ Admin only.")
            return
        await update.message.reply_text("👑 Admin Dashboard", reply_markup=admin_keyboard(bot_id))

    async def channels_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        channels = get_channels(bot_id)
        await update.message.reply_text("📢 Required Channels:\n" + ("\n".join(channels) if channels else "None"))

    async def contact_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        contact = setting(bot_id, "contact", "@KRISHNAXE")
        await update.message.reply_text(f"📩 Contact Admin: {contact}")

    async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.message.reply_text(setting(bot_id, "help", "Send a file link to receive the file. Join required channels and verify if prompted."))

    async def addchannel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not is_owner(bot_id, update.effective_user.id):
            return
        if not context.args:
            await update.message.reply_text(
                "Usage:\\nPublic: /addchannel @channel\\n"
                "Private: /addchannel -1001234567890 https://t.me/+invitecode"
            )
            return
        channel = context.args[0]
        invite = context.args[1] if len(context.args) > 1 else ""
        if not (channel.startswith("@") or channel.startswith("-100") and channel[1:].isdigit()):
            await update.message.reply_text("Use @publicusername or private channel ID starting -100.")
            return
        if channel.startswith("-100") and not invite.startswith(("https://t.me/+", "https://t.me/joinchat/")):
            await update.message.reply_text("Private channel needs its invite URL as the second argument.")
            return
        stored = f"{channel}|{invite}" if invite else channel
        q("INSERT OR IGNORE INTO channels(bot_id,channel) VALUES(?,?)", (bot_id, stored), commit=True)
        await update.message.reply_text(f"✅ Added channel {channel}. Make this bot an admin there.")

    async def removechannel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not is_owner(bot_id, update.effective_user.id):
            return
        if not context.args:
            await update.message.reply_text("Usage: /removechannel @channel")
            return
        channel = context.args[0]
        if bot_id == MASTER_ID and channel.lower() == MAIN_CHANNEL.lower():
            await update.message.reply_text("Main channel cannot be removed.")
            return
        q("DELETE FROM channels WHERE bot_id=? AND channel=?", (bot_id, channel), commit=True)
        await update.message.reply_text(f"✅ Removed {channel}.")

    async def set_command(update, context, key, label):
        if not is_owner(bot_id, update.effective_user.id):
            return
        value = " ".join(context.args).strip()
        if not value:
            await update.message.reply_text(f"Usage: /set{key} Your new {label}")
            return
        set_setting(bot_id, key, value)
        await update.message.reply_text(f"✅ {label} updated.")

    async def setcontact_cmd(update, context):
        await set_command(update, context, "contact", "contact")

    async def sethelp_cmd(update, context):
        await set_command(update, context, "help", "help message")

    async def setwelcome_cmd(update, context):
        await set_command(update, context, "welcome", "welcome message")

    async def maintenance_cmd(update, context):
        if not is_owner(bot_id, update.effective_user.id):
            return
        if not context.args or context.args[0].lower() not in ("on", "off"):
            await update.message.reply_text("Usage: /maintenance on|off")
            return
        set_setting(bot_id, "maintenance", context.args[0].lower())
        await update.message.reply_text(f"Maintenance {context.args[0].upper()}.")

    async def stats_cmd(update, context):
        if not is_owner(bot_id, update.effective_user.id):
            return
        users = q("SELECT COUNT(*) n FROM users WHERE bot_id=?", (bot_id,), one=True)["n"]
        files = q("SELECT COUNT(*) n FROM files WHERE bot_id=?", (bot_id,), one=True)["n"]
        downloads = q("SELECT COUNT(*) n FROM downloads WHERE bot_id=?", (bot_id,), one=True)["n"]
        await update.message.reply_text(f"📊 STATS\nUsers: {users}\nFiles: {files}\nDownloads: {downloads}")

    async def deletefile_cmd(update, context):
        if not is_owner(bot_id, update.effective_user.id):
            return
        if not context.args:
            await update.message.reply_text("Usage: /deletefile FILE_CODE")
            return
        cur = q("DELETE FROM files WHERE bot_id=? AND code=?", (bot_id, context.args[0]), commit=True)
        await update.message.reply_text("✅ Delete request processed.")

    async def broadcast_cmd(update, context):
        if not is_owner(bot_id, update.effective_user.id):
            return
        message = update.effective_message.text.partition(" ")[2].strip()
        if not message:
            await update.message.reply_text("Usage: /broadcast Your message")
            return
        ids = q("SELECT user_id FROM users WHERE bot_id=?", (bot_id,), all_rows=True)
        ok = 0
        for item in ids:
            try:
                await context.bot.send_message(item["user_id"], message)
                ok += 1
                await asyncio.sleep(0.04)
            except TelegramError:
                pass
        await update.message.reply_text(f"Broadcast finished. Delivered: {ok}/{len(ids)}")

    async def button(update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        try:
            target_bot, action = query.data.split("|", 1)
        except ValueError:
            await query.answer()
            return
        if target_bot != bot_id:
            await query.answer()
            return
        if action == "verify":
            await verify(update, context)
            return
        await query.answer()
        user_id = query.from_user.id
        if action == "generate_link":
            if not is_owner(bot_id, user_id):
                await query.answer("Admin only.", show_alert=True)
                return
            draft = context.user_data.get("content_draft")
            if not draft:
                await query.message.reply_text("Draft expired. Send the content again.")
                return
            code = secrets.token_urlsafe(8)
            q("INSERT INTO files(bot_id,code,file_id,file_type,file_name,uploaded_by,text_content) "
              "VALUES(?,?,?,?,?,?,?)",
              (bot_id, code, draft["file_id"], draft["kind"], draft["name"], user_id, draft["text"]),
              commit=True)
            me = await context.bot.get_me()
            link = f"https://t.me/{me.username}?start={code}"
            context.user_data.pop("content_draft", None)
            await query.edit_message_text(
                f"✅ LINK GENERATED SUCCESSFULLY\n\n"
                f"Type: {draft['kind']}\n\n"
                f"🔗 {link}"
            )
        elif action == "cancel_draft":
            context.user_data.pop("content_draft", None)
            await query.edit_message_text("Draft cancelled.")
        elif action == "home":
            await query.edit_message_text("KRISHNAXE Bot Menu", reply_markup=main_menu(bot_id, user_id))
        elif action == "help":
            await query.message.reply_text(setting(bot_id, "help", "Send a file link to receive the file."))
        elif action == "contact":
            await query.message.reply_text("📩 Contact Admin: " + setting(bot_id, "contact", "@KRISHNAXE"))
        elif action == "auto_delete":
            if not is_owner(bot_id, user_id):
                await query.answer("Owner only.", show_alert=True)
                return
            current = setting(bot_id, "auto_delete_minutes", "0")
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("30 Minutes", callback_data=f"{bot_id}|adtime:30"),
                 InlineKeyboardButton("1 Hour", callback_data=f"{bot_id}|adtime:60")],
                [InlineKeyboardButton("2 Hours", callback_data=f"{bot_id}|adtime:120"),
                 InlineKeyboardButton("Disable", callback_data=f"{bot_id}|adtime:0")],
                [InlineKeyboardButton("⬅️ Back", callback_data=f"{bot_id}|admin")]
            ])
            await query.message.reply_text(
                f"🗑 Auto Delete\\nStatus: {'Enabled ✅' if current != '0' else 'Disabled ❌'}"
                f"\\nCurrent timer: {current} minutes\\nSelect timer:",
                reply_markup=kb
            )
        elif action.startswith("adtime:"):
            if not is_owner(bot_id, user_id):
                await query.answer("Owner only.", show_alert=True)
                return
            mins=action.split(":",1)[1]
            if mins not in ("0","30","60","120"):
                await query.answer("Invalid timer", show_alert=True)
                return
            set_setting(bot_id,"auto_delete_minutes",mins)
            await query.answer("Timer updated")
            await query.message.reply_text(
                "Auto Delete disabled ❌" if mins=="0" else f"Auto Delete enabled ✅\\nTimer: {mins} minutes"
            )
        elif action in ("toggle_no_forward","toggle_maintenance"):
            if not is_owner(bot_id,user_id):
                await query.answer("Owner only.",show_alert=True)
                return
            key="no_forward" if action=="toggle_no_forward" else "maintenance"
            new="off" if setting(bot_id,key,"off")=="on" else "on"
            set_setting(bot_id,key,new)
            await query.answer(f"{key}: {new.upper()}")
            await query.message.reply_text(f"✅ {key.replace('_',' ').title()} is now {new.upper()}.",
                                          reply_markup=admin_keyboard(bot_id))
        elif action == "channels":
            if not is_owner(bot_id,user_id):
                await query.answer("Owner only.",show_alert=True)
                return
            chans=get_channels(bot_id)
            rows=[]
            for stored in chans:
                channel=stored.split("|",1)[0]
                rows.append([InlineKeyboardButton(f"❌ Remove {channel}"[:60],
                                                 callback_data=f"{bot_id}|rmforce:{channel}")])
            rows.append([InlineKeyboardButton("➕ Add Channel",callback_data=f"{bot_id}|add_force_channel")])
            rows.append([InlineKeyboardButton("⬅️ Back",callback_data=f"{bot_id}|admin")])
            await query.message.reply_text(
                f"📢 Force Subscribe Channels\\nSaved: {len(chans)}\\n"
                + ("Choose a channel to remove or add one." if chans else "No channels added yet. Tap Add Channel."),
                reply_markup=InlineKeyboardMarkup(rows)
            )
        elif action == "add_force_channel":
            if not is_owner(bot_id,user_id):
                await query.answer("Owner only.",show_alert=True)
                return
            context.user_data["awaiting_setting"]="force_channel"
            await query.message.reply_text(
                "Send channel details in one message:\\nPublic: @channelname\\n"
                "Private: -1001234567890 https://t.me/+invitecode"
            )
        elif action.startswith("rmforce:"):
            if not is_owner(bot_id,user_id):
                await query.answer("Owner only.",show_alert=True)
                return
            channel=action.split(":",1)[1]
            q("DELETE FROM channels WHERE bot_id=? AND (channel=? OR channel LIKE ?)",
              (bot_id,channel,channel+"|%"),commit=True)
            await query.answer("Channel removed")
            chans=get_channels(bot_id)
            rows=[[InlineKeyboardButton(f"❌ Remove {x.split('|',1)[0]}"[:60],
                                        callback_data=f"{bot_id}|rmforce:{x.split('|',1)[0]}")] for x in chans]
            rows.append([InlineKeyboardButton("➕ Add Channel",callback_data=f"{bot_id}|add_force_channel")])
            rows.append([InlineKeyboardButton("⬅️ Back",callback_data=f"{bot_id}|admin")])
            await query.message.reply_text(f"Removed. Force-sub channels remaining: {len(chans)}",
                                          reply_markup=InlineKeyboardMarkup(rows))
        elif action in ("select_channel", "select_group"):
            if not is_owner(bot_id, user_id):
                await query.answer("Owner only.", show_alert=True)
                return
            kind = "channel" if action == "select_channel" else "group"
            rows = q("SELECT chat_id,title FROM send_targets WHERE bot_id=? AND kind=? ORDER BY title",
                     (bot_id, kind), all_rows=True)
            buttons = [[InlineKeyboardButton(title[:50], callback_data=f"{bot_id}|target:{kind}:{chat_id}")]
                       for chat_id, title in rows]
            buttons.append([InlineKeyboardButton("➕ Add target instructions", callback_data=f"{bot_id}|add_target_help")])
            buttons.append([InlineKeyboardButton("⬅️ Back", callback_data=f"{bot_id}|admin")])
            await query.message.reply_text(
                f"Select {kind.title()} to send a post to:" if rows else
                f"No saved {kind}s yet. Add the bot as admin/member, then forward a post from that chat to this bot.",
                reply_markup=InlineKeyboardMarkup(buttons)
            )
        elif action.startswith("target:"):
            if not is_owner(bot_id, user_id):
                await query.answer("Owner only.", show_alert=True)
                return
            _, kind, chat_id = action.split(":", 2)
            context.user_data["post_target"] = chat_id
            context.user_data["awaiting_post_content"] = True
            await query.message.reply_text(
                f"✅ Target selected ({kind}). Now send the poster/message/photo/video here. "
                "I will ask you to confirm before publishing."
            )
        elif action == "add_target_help":
            await query.message.reply_text(
                "📌 Add channel/group target:\\n"
                "1) Add this bot to your channel/group and grant posting permission (channel: admin).\\n"
                "2) Forward a message from that channel/group to this bot in private chat.\\n"
                "3) The bot saves the chat as a selectable target.\\n"
                "Telegram Bot API cannot automatically list every channel/group the bot is in."
            )
        elif action == "confirm_post":
            chat_id = context.user_data.get("post_target")
            msg_id = context.user_data.get("post_draft_message_id")
            source_chat = context.user_data.get("post_draft_chat_id")
            if not chat_id or not msg_id or not source_chat:
                await query.message.reply_text("Draft expired. Select target and send content again.")
                return
            try:
                await context.bot.copy_message(chat_id=int(chat_id), from_chat_id=int(source_chat), message_id=int(msg_id))
                await query.message.reply_text("✅ Published to selected chat.")
            except TelegramError as exc:
                await query.message.reply_text(f"❌ Could not post. Check bot admin/post permission. ({exc})")
            context.user_data.pop("awaiting_post_content", None)
            context.user_data.pop("post_target", None)
            context.user_data.pop("post_draft_message_id", None)
            context.user_data.pop("post_draft_chat_id", None)
        elif action == "cancel_post":
            context.user_data.pop("awaiting_post_content", None)
            context.user_data.pop("post_target", None)
            context.user_data.pop("post_draft_message_id", None)
            context.user_data.pop("post_draft_chat_id", None)
            await query.message.reply_text("Post cancelled.")
        elif action == "create_clone" and bot_id == MASTER_ID:
            context.user_data["awaiting_clone_token"] = True
            await query.message.reply_text(
                "🤖 Create your own bot clone\n\n"
                "Send a BotFather token for a bot you own. It will be encrypted in the local DB. "
                "Your clone gets its own owner dashboard and settings."
            )
        elif action in ("set_welcome", "set_photo", "no_forward",
                        "access_token", "transfer_db", "restart", "moderators",
                        "broadcast_prompt", "file_management", "clear_files",
                        "user_management", "ban_prompt", "unban_prompt",
                        "download_stats", "link_settings", "privacy_settings",
                        "bot_settings", "clone_info"):
            if not is_owner(bot_id, user_id):
                await query.answer("Owner only.", show_alert=True)
                return
            prompts = {
                "set_welcome": ("welcome", "Send the new /start welcome text."),
                "set_photo": ("start_photo", "Send the start photo now; the bot saves its Telegram file_id."),
                "access_token": ("", "Token is encrypted in the master database. For safety, the dashboard does not reveal it."),
                "transfer_db": ("", "Back up the SQLite database file on your own host. Automated DB transfer is not enabled."),
                "restart": ("", "Restart this bot by restarting the hosting Python process."),
                "moderators": ("moderators", "Send moderator Telegram IDs separated by spaces. (Saved; moderator permissions are not yet wired into all actions.)"),
                "broadcast_prompt": ("broadcast", "Send the broadcast message next."),
                "file_management": ("", "Use /stats and /deletefile FILE_CODE for file management."),
                "clear_files": ("", "To prevent accidental loss, use /deletefile FILE_CODE for each file."),
                "user_management": ("", "Use /stats for user totals. Full user search/management is not enabled."),
                "ban_prompt": ("ban_user", "Send the Telegram user ID to ban from this bot."),
                "unban_prompt": ("unban_user", "Send the Telegram user ID to unban."),
                "download_stats": ("", "Download counts are included in /stats."),
                "link_settings": ("", "Share links are generated with /start=CODE and are stored in this bot's own DB namespace."),
                "privacy_settings": ("", "Clone tokens are encrypted in the master DB; never share tokens or .env files."),
                "bot_settings": ("", "Available settings: welcome, help, contact, maintenance, force-sub channels."),
                "clone_info": ("", f"Bot ID: {bot_id}\nOwner ID: {q('SELECT owner_id FROM clones WHERE bot_id=?', (bot_id,), one=True)['owner_id'] if bot_id != MASTER_ID and q('SELECT owner_id FROM clones WHERE bot_id=?', (bot_id,), one=True) else ADMIN_ID}"),
            }
            key, prompt = prompts[action]
            if key:
                context.user_data["awaiting_setting"] = key
            await query.message.reply_text(prompt)
        elif action in ("admin", "stats", "maintenance", "contactinfo", "helpinfo"):
            if not is_owner(bot_id, user_id):
                await query.answer("Admin only.", show_alert=True)
                return
            if action == "admin":
                await query.message.reply_text("👑 Admin Dashboard", reply_markup=admin_keyboard(bot_id))
            elif action == "stats":
                users = q("SELECT COUNT(*) n FROM users WHERE bot_id=?", (bot_id,), one=True)["n"]
                files = q("SELECT COUNT(*) n FROM files WHERE bot_id=?", (bot_id,), one=True)["n"]
                downloads = q("SELECT COUNT(*) n FROM downloads WHERE bot_id=?", (bot_id,), one=True)["n"]
                await query.message.reply_text(f"📊 Users: {users}\n📁 Files: {files}\n⬇️ Downloads: {downloads}")
            elif action == "maintenance":
                new = "off" if setting(bot_id, "maintenance", "off") == "on" else "on"
                set_setting(bot_id, "maintenance", new)
                await query.edit_message_reply_markup(reply_markup=admin_keyboard(bot_id))
            elif action == "contactinfo":
                await query.message.reply_text("Current contact: " + setting(bot_id, "contact", "@KRISHNAXE") + "\nChange with /setcontact @username")
            elif action == "helpinfo":
                await query.message.reply_text("Change help text with /sethelp Your message")
        elif action.startswith("verify:"):
            await verify(update, context)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("contact", contact_cmd))
    app.add_handler(CommandHandler("channels", channels_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("addchannel", addchannel_cmd))
    app.add_handler(CommandHandler("removechannel", removechannel_cmd))
    app.add_handler(CommandHandler("setcontact", setcontact_cmd))
    app.add_handler(CommandHandler("sethelp", sethelp_cmd))
    app.add_handler(CommandHandler("setwelcome", setwelcome_cmd))
    app.add_handler(CommandHandler("maintenance", maintenance_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler("deletefile", deletefile_cmd))
    app.add_handler(CommandHandler("broadcast", broadcast_cmd))
    app.add_handler(CallbackQueryHandler(button))
    app.add_handler(MessageHandler(
        (filters.Document.ALL | filters.VIDEO | filters.PHOTO | filters.AUDIO |
         filters.VOICE | filters.ANIMATION | filters.VIDEO_NOTE |
         (filters.TEXT & ~filters.COMMAND)),
        receive_content
    ))


async def start_clone(bot_id, token, owner_id=None):
    async with clone_start_lock:
        if bot_id in running_clones:
            return True
        app = Application.builder().token(token).build()
        make_handlers(app, bot_id)
        try:
            await app.initialize()
            await app.start()
            await app.updater.start_polling()
            running_clones[bot_id] = app
            log.info("Clone started: %s", bot_id)
            return True
        except Exception:
            log.exception("Could not start clone %s", bot_id)
            try:
                await app.shutdown()
            except Exception:
                pass
            return False


async def stop_clone(bot_id):
    app = running_clones.pop(bot_id, None)
    if not app:
        return
    try:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()
    except Exception:
        log.exception("Error stopping clone %s", bot_id)


async def restore_clones(app):
    rows = q("SELECT bot_id,token_encrypted FROM clones", all_rows=True)
    for row in rows:
        try:
            token = cipher.decrypt(row["token_encrypted"].encode()).decode()
            await start_clone(row["bot_id"], token)
        except (InvalidToken, Exception):
            log.exception("Could not restore clone %s", row["bot_id"])


async def master_clone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != ChatType.PRIVATE:
        await update.message.reply_text("Please create a clone in the bot's private chat.")
        return
    context.user_data["awaiting_clone_token"] = True
    await update.message.reply_text(
        "🤖 Send the BotFather token for your own bot.\n"
        "Only submit a token for a bot you own. The token is encrypted in the local database.\n"
        "It will be removed from this chat where Telegram permits."
    )


async def accept_clone_token(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get("awaiting_clone_token"):
        return
    if update.effective_chat.type != ChatType.PRIVATE:
        return
    token = update.message.text.strip()
    context.user_data["awaiting_clone_token"] = False
    try:
        await update.message.delete()
    except TelegramError:
        pass
    try:
        probe = Bot(token)
        me = await probe.get_me()
        if me.is_bot is not True:
            raise ValueError("Token does not belong to a bot.")
    except Exception:
        await context.bot.send_message(update.effective_chat.id, "❌ Invalid token. Start /clone and try again.")
        return
    if me.id == (await context.bot.get_me()).id:
        await context.bot.send_message(update.effective_chat.id, "That is the master bot token, not a separate clone.")
        return
    count = q("SELECT COUNT(*) n FROM clones WHERE owner_id=?", (update.effective_user.id,), one=True)["n"]
    existing = q("SELECT bot_id FROM clones WHERE bot_id=?", (str(me.id),), one=True)
    if not existing and count >= MAX_CLONES_PER_USER and update.effective_user.id != ADMIN_ID:
        await context.bot.send_message(update.effective_chat.id, f"Clone limit reached ({MAX_CLONES_PER_USER}).")
        return
    encrypted = cipher.encrypt(token.encode()).decode()
    q("INSERT INTO clones(bot_id,owner_id,token_encrypted,username) VALUES(?,?,?,?) "
      "ON CONFLICT(bot_id) DO UPDATE SET owner_id=excluded.owner_id,token_encrypted=excluded.token_encrypted,username=excluded.username",
      (str(me.id), update.effective_user.id, encrypted, me.username or ""), commit=True)
    ok = await start_clone(str(me.id), token, update.effective_user.id)
    if ok:
        await context.bot.send_message(
            update.effective_chat.id,
            f"✅ Clone bot @{me.username} is running.\nOwner ID: {update.effective_user.id}\n"
            "Use /admin inside your clone bot to open its dashboard."
        )
    else:
        await context.bot.send_message(update.effective_chat.id, "Token validated but clone failed to start. Check logs and bot privacy/settings.")


async def clone_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = q("SELECT bot_id,username,owner_id,created_at FROM clones WHERE owner_id=?",
             (update.effective_user.id,), all_rows=True)
    if not rows:
        await update.message.reply_text("You have no clones yet. Use /clone.")
        return
    lines = ["🤖 YOUR CLONE BOTS"]
    for r in rows:
        lines.append(f"@{r['username']} | ID: {r['bot_id']} | {'Running' if r['bot_id'] in running_clones else 'Stopped'}")
    await update.message.reply_text("\n".join(lines))


async def clone_stop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /stopclone BOT_ID")
        return
    bot_id = context.args[0].lstrip("@")
    row = q("SELECT owner_id FROM clones WHERE bot_id=?", (bot_id,), one=True)
    if not row or (row["owner_id"] != update.effective_user.id and update.effective_user.id != ADMIN_ID):
        await update.message.reply_text("Clone not found or not yours.")
        return
    await stop_clone(bot_id)
    await update.message.reply_text("Clone stopped. It will resume after a master restart unless removed.")


async def master_post_init(app):
    await restore_clones(app)


async def master_post_shutdown(app):
    for bot_id in list(running_clones):
        await stop_clone(bot_id)


def main():
    app = Application.builder().token(MASTER_TOKEN).post_init(master_post_init).post_shutdown(master_post_shutdown).build()
    make_handlers(app, MASTER_ID)
    app.add_handler(CommandHandler("clone", master_clone))
    app.add_handler(CommandHandler("createclone", master_clone))
    app.add_handler(CommandHandler("myclones", clone_list))
    app.add_handler(CommandHandler("stopclone", clone_stop_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, accept_clone_token), group=1)
    print("KRISHNAXE PROFESSIONAL MASTER BOT STARTED")
    app.run_polling()


if __name__ == "__main__":
    main()
