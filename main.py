"""DRAMA VC ELITE — Pro multi-account Telegram voice-chat manager.

Keep this file private. Telegram StringSessions and bot credentials are secrets.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import logging
import os
import re
import secrets
import string
import time
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import PyMongoError
from telethon import TelegramClient
from telethon.errors import (
    SessionPasswordNeededError, PhoneCodeInvalidError, PhoneCodeExpiredError,
    PhoneNumberInvalidError,
)
from telethon.sessions import StringSession
from pytgcalls import PyTgCalls
from pytgcalls.types import MediaStream

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup, ReactionTypeEmoji,
)
from telegram.constants import ParseMode, ChatType
from telegram.error import TelegramError
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, filters,
)

# =============================================================================
# CONFIGURATION — keep all settings here. Fill MONGO_URL before production.
# =============================================================================
BOT_TOKEN = "9007918106:AAEhaVxaKXqKokmYsfMLlnk89U0969MZI8A"  # Rotate in @BotFather before deployment; this token was shared in chat.
BOT_USERNAME = "@Drama_VcProBot"
API_ID = 33360675
API_HASH = "adbbd2f9d5c3f08a1a0e2f41361f38db"
OWNER_ID = 9282845729
ADMIN_IDS: list[int] = [9036427381]  # Optional trusted admins; owner-only password and temp-pass controls remain owner-only.
OWNER_PASSWORD = "Gamer@777"
FERNET_KEY = "LWkfH4LGSdY-gnT4D0Ghkz-TL8TTRHR3aKaH9wTVaH6nCy5C3bgi_muaPP0rJYc4"
MONGO_URL = "mongodb+srv://VCJOINERPRO:VCJOINERPRO@cluster0.dctouyj.mongodb.net/"
MONGO_DATABASE = "drama_vc_elite"

OWNER_URL = "https://t.me/drama_404x"
DEVELOPER_USERNAME = "@Drama_God7"
SUPPORT_URL = "https://t.me/+XinwhTorHMQ5MjJh"
UPDATES_URL = "https://t.me/DramaxAbout"
WELCOME_VIDEO_URL = "https://www.image2url.com/r2/default/videos/1798218231378-7abeeebb-9fa6-4973-8b6c-5a03dc68b993.mp4"
WELCOME_REACTION = "🪄"
WELCOME_CLEANUP_SECONDS = 5
DATA_FILE = Path("drama_vc_fallback.json")  # Used only when MongoDB URI is not configured.
SILENCE_FILE = Path("drama_vc_silence.wav")
LOG_LEVEL = "INFO"

# Operational limits
LOGIN_TTL = 10 * 60
MAX_LOGIN_ATTEMPTS = 3
MAX_ACCOUNTS_PER_USER = 25
TEMP_PASSWORD_MAX_SECONDS = 7 * 24 * 60 * 60
# =============================================================================

logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("DRAMA_VC_ELITE")

mongo: MongoClient | None = None
collections: dict[str, Any] = {}
local_data: dict[str, Any] = {"accounts": {}, "users": {}, "passes": {}}
account_clients: dict[str, TelegramClient] = {}
account_calls: dict[str, PyTgCalls] = {}
pending_logins: dict[int, dict[str, Any]] = {}
login_locks: dict[int, asyncio.Lock] = {}


def mongo_enabled() -> bool:
    return bool(MONGO_URL and not MONGO_URL.startswith("PASTE_"))


def init_storage() -> None:
    global mongo, collections, local_data
    if mongo_enabled():
        mongo = MongoClient(MONGO_URL, serverSelectionTimeoutMS=8000, connectTimeoutMS=8000)
        mongo.admin.command("ping")
        db = mongo[MONGO_DATABASE]
        collections = {
            "accounts": db["accounts"],
            "users": db["users"],
            "passes": db["temporary_passwords"],
        }
        collections["accounts"].create_index("account_id", unique=True)
        collections["accounts"].create_index("owner_user_id")
        collections["users"].create_index("user_id", unique=True)
        collections["passes"].create_index("password_hash", unique=True)
        collections["passes"].create_index("expires_at")
        log.info("MongoDB connected: %s", MONGO_DATABASE)
    else:
        if DATA_FILE.exists():
            try:
                local_data.update(json.loads(DATA_FILE.read_text(encoding="utf-8")))
            except Exception:
                log.exception("Local fallback data could not be read")
        log.warning("MONGO_URL is not configured; using local JSON fallback (not durable on ephemeral hosting).")


def flush_local() -> None:
    if not mongo_enabled():
        tmp = DATA_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(local_data, indent=2), encoding="utf-8")
        os.replace(tmp, DATA_FILE)


def all_accounts() -> list[dict[str, Any]]:
    if mongo_enabled():
        return list(collections["accounts"].find({}))
    return list(local_data.setdefault("accounts", {}).values())


def get_account(account_id: str) -> dict[str, Any] | None:
    if mongo_enabled():
        return collections["accounts"].find_one({"account_id": str(account_id)})
    return local_data.setdefault("accounts", {}).get(str(account_id))


def save_account(record: dict[str, Any]) -> None:
    if mongo_enabled():
        collections["accounts"].replace_one({"account_id": record["account_id"]}, record, upsert=True)
    else:
        local_data.setdefault("accounts", {})[record["account_id"]] = record
        flush_local()


def delete_account(account_id: str) -> dict[str, Any] | None:
    if mongo_enabled():
        return collections["accounts"].find_one_and_delete({"account_id": str(account_id)})
    result = local_data.setdefault("accounts", {}).pop(str(account_id), None)
    flush_local()
    return result


def accounts_for(user_id: int | None = None) -> list[dict[str, Any]]:
    rows = all_accounts()
    if user_id is not None:
        rows = [r for r in rows if int(r.get("owner_user_id", 0)) == int(user_id)]
    return rows


def get_user(user_id: int) -> dict[str, Any] | None:
    if mongo_enabled():
        return collections["users"].find_one({"user_id": int(user_id)})
    return local_data.setdefault("users", {}).get(str(user_id))


def save_user(record: dict[str, Any]) -> None:
    if mongo_enabled():
        collections["users"].replace_one({"user_id": int(record["user_id"])}, record, upsert=True)
    else:
        local_data.setdefault("users", {})[str(record["user_id"])] = record
        flush_local()


def pass_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def save_pass(record: dict[str, Any]) -> None:
    if mongo_enabled():
        collections["passes"].replace_one({"password_hash": record["password_hash"]}, record, upsert=True)
    else:
        local_data.setdefault("passes", {})[record["password_hash"]] = record
        flush_local()


def find_pass(password: str) -> dict[str, Any] | None:
    key = pass_hash(password)
    if mongo_enabled():
        return collections["passes"].find_one({"password_hash": key})
    return local_data.setdefault("passes", {}).get(key)


def delete_pass(password: str) -> bool:
    key = pass_hash(password)
    if mongo_enabled():
        return bool(collections["passes"].delete_one({"password_hash": key}).deleted_count)
    found = local_data.setdefault("passes", {}).pop(key, None)
    flush_local()
    return bool(found)


def cipher() -> Fernet:
    if not FERNET_KEY:
        raise RuntimeError("Set a stable FERNET_KEY in main.py before adding accounts.")
    digest = hashlib.sha256(FERNET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_session(session: str) -> str:
    return cipher().encrypt(session.encode()).decode("ascii")


def decrypt_session(value: str) -> str:
    try:
        return cipher().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, KeyError) as exc:
        raise RuntimeError("Session decrypt failed. Keep the same FERNET_KEY.") from exc


def is_owner(user_id: int) -> bool:
    return int(user_id) == int(OWNER_ID)


def is_admin(user_id: int) -> bool:
    return is_owner(user_id) or int(user_id) in ADMIN_IDS


def is_authorized(user_id: int) -> bool:
    if is_owner(user_id):
        rec = get_user(user_id)
        return bool(rec and rec.get("owner_verified"))
    rec = get_user(user_id)
    return bool(rec and rec.get("role") == "temporary" and float(rec.get("expires_at", 0)) > time.time())


def can_explore(user_id: int) -> bool:
    return is_authorized(user_id)


def is_temp(user_id: int) -> bool:
    rec = get_user(user_id)
    return bool(rec and rec.get("role") == "temporary" and float(rec.get("expires_at", 0)) > time.time())


def menu_keyboard(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("➕ Add My Account", callback_data="account:add")],
        [InlineKeyboardButton("👤 My Accounts", callback_data="account:list"),
         InlineKeyboardButton("🗑 Remove Account", callback_data="account:remove")],
        [InlineKeyboardButton("ℹ️ About", callback_data="about")],
    ]
    if is_owner(user_id):
        rows.insert(0, [InlineKeyboardButton("⚙️ Owner Control Panel", callback_data="owner:panel")])
    return InlineKeyboardMarkup(rows)


def owner_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Dashboard", callback_data="owner:stats")],
        [InlineKeyboardButton("👥 All Accounts", callback_data="owner:accounts")],
        [InlineKeyboardButton("🎙 VC Manager", callback_data="owner:vc")],
        [InlineKeyboardButton("🔐 Temporary Passwords", callback_data="owner:passes")],
        [InlineKeyboardButton("⬅ Main Menu", callback_data="home")],
    ])


def about_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🆘 Support", url=SUPPORT_URL), InlineKeyboardButton("📢 Updates", url=UPDATES_URL)],
        [InlineKeyboardButton("👑 Owner", url=OWNER_URL)],
        [InlineKeyboardButton("⬅ Back", callback_data="home")],
    ])


def welcome_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("ℹ️ ABOUT", callback_data="about")],
        [InlineKeyboardButton("🆘 SUPPORT", url=SUPPORT_URL), InlineKeyboardButton("📢 UPDATES", url=UPDATES_URL)],
        [InlineKeyboardButton("👑 OWNER", url=OWNER_URL)],
    ])


def make_silence_file() -> str:
    if not SILENCE_FILE.exists():
        with wave.open(str(SILENCE_FILE), "wb") as wav:
            wav.setnchannels(2)
            wav.setsampwidth(2)
            wav.setframerate(48000)
            wav.writeframes(b"\x00\x00\x00\x00" * 48000 * 3)
    return str(SILENCE_FILE)


def main_menu_text() -> str:
    return (
        "<b>𓆩 𝐃𝐑𝐀𝐌𝐀 〆 𝐕𝐂 𝐄𝐋𝐈𝐓𝐄 𓆪</b>\n"
        "<i>PREMIUM MULTI-ACCOUNT VOICE MANAGEMENT</i>\n\n"
        "⌬ <b>ACCESS GRANTED</b>\n"
        "Your control space is ready. Manage your own Telegram accounts securely.\n\n"
        "<b>⌁ MODULES</b>  • Account Manager  • Session Vault  • Voice Chat Control"
    )


async def safe_react(update: Update) -> None:
    msg = update.effective_message
    if not msg:
        return
    try:
        await msg.set_reaction([ReactionTypeEmoji(WELCOME_REACTION)])
    except Exception:
        # Reaction support depends on the installed Bot API / chat permissions.
        pass


async def welcome_flow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user or msg.chat.type != ChatType.PRIVATE:
        return
    await safe_react(update)
    loading = await msg.reply_text("<b>⌬ INITIALIZING DRAMA CORE...</b>\n\n⌁ Connecting Telegram services", parse_mode=ParseMode.HTML)
    for label in ["Loading account modules", "Checking secure session vault", "Preparing control interface"]:
        await asyncio.sleep(0.7)
        try:
            await loading.edit_text(f"<b>⌬ DRAMA CORE INITIALIZING</b>\n\n{label}...", parse_mode=ParseMode.HTML)
        except TelegramError:
            pass
    try:
        await loading.edit_text("<b>⌬ SYSTEM READY</b>\n\n<code>██████████ 100%</code>\n🪄 All modules loaded.", parse_mode=ParseMode.HTML)
    except TelegramError:
        pass
    video_msg = None
    if WELCOME_VIDEO_URL:
        try:
            video_msg = await msg.reply_video(
                video=WELCOME_VIDEO_URL,
                caption="<b>𓆩 𝐃𝐑𝐀𝐌𝐀 〆 𝐕𝐂 𝐄𝐋𝐈𝐓𝐄 𓆪</b>\n<i>Premium Voice Management</i>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            log.exception("Welcome video send failed")
    welcome = await msg.reply_text(
        "<b>𓆩 𝐀𝐂𝐂𝐄𝐒𝐒 𝐆𝐑𝐀𝐍𝐓𝐄𝐃 𓆪</b>\n\n"
        "Welcome to <b>DRAMA VC ELITE</b>.\n"
        "A premium space to manage your connected Telegram accounts.\n\n"
        "👑 <b>Owner:</b> <tg-spoiler>@drama_404x</tg-spoiler>\n"
        "⚡ <b>Developer:</b> <tg-spoiler>@Drama_God7</tg-spoiler>\n\n"
        "<i>Secure • Powerful • Designed for control</i>",
        parse_mode=ParseMode.HTML,
        reply_markup=welcome_keyboard(),
    )
    await asyncio.sleep(WELCOME_CLEANUP_SECONDS)
    for old in (loading, video_msg, welcome):
        if old:
            try:
                await old.delete()
            except TelegramError:
                pass
    typing = await msg.reply_text("<b>⌁ Preparing your private control space</b> ▌", parse_mode=ParseMode.HTML)
    for dots in ("▌", "▌ ▌", "▌ ▌ ▌"):
        await asyncio.sleep(0.45)
        try:
            await typing.edit_text(f"<b>⌁ Preparing your private control space</b> {dots}", parse_mode=ParseMode.HTML)
        except TelegramError:
            pass
    await asyncio.sleep(0.35)
    try:
        await typing.edit_text(
            "<b>𓆩 𝐃𝐑𝐀𝐌𝐀 〆 𝐕𝐂 𝐄𝐋𝐈𝐓𝐄 𓆪</b>\n\n"
            "Your next-level voice management experience starts here.\n\n"
            "Tap <b>CONTINUE</b> to unlock your access.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🚀 CONTINUE", callback_data="continue")]]),
        )
    except TelegramError:
        pass


async def ask_password(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    uid = update.effective_user.id
    if is_authorized(uid):
        await q.edit_message_text(main_menu_text(), parse_mode=ParseMode.HTML, reply_markup=menu_keyboard(uid))
        return
    context.user_data["awaiting_access_password"] = True
    await q.edit_message_text(
        "<b>🔐 SECURE ACCESS GATE</b>\n\nSend your owner password or a temporary access password.\n\n<code>/cancel</code> to stop.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id if update.effective_user else 0
    item = pending_logins.pop(uid, None)
    if item and item.get("client"):
        try:
            await item["client"].disconnect()
        except Exception:
            pass
    context.user_data.clear()
    await update.effective_message.reply_text("⌁ Operation cancelled. Temporary login connection closed.")


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await welcome_flow(update, context)


async def cmd_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    if not is_authorized(uid):
        await update.effective_message.reply_text("🔒 Open /start and complete the access check first.")
        return
    await update.effective_message.reply_text(main_menu_text(), parse_mode=ParseMode.HTML, reply_markup=menu_keyboard(uid))


async def show_about(q) -> None:
    await q.answer()
    await q.edit_message_text(
        "<b>𓆩 ABOUT DRAMA VC ELITE 𓆪</b>\n\n"
        "A premium multi-account voice management platform powered by Telethon and PyTgCalls.\n\n"
        "⌁ Encrypted account sessions\n⌁ Multi-account management\n⌁ Owner-controlled voice chat tools\n\n"
        "👑 Owner: <tg-spoiler>@drama_404x</tg-spoiler>\n"
        "⚡ Developer: <tg-spoiler>@Drama_God7</tg-spoiler>",
        parse_mode=ParseMode.HTML,
        reply_markup=about_keyboard(),
    )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    uid = update.effective_user.id
    if not q:
        return
    data_key = q.data or ""
    if data_key == "about":
        await show_about(q)
        return
    if data_key == "continue":
        await ask_password(update, context)
        return
    if data_key == "home":
        await q.answer()
        if not is_authorized(uid):
            await q.edit_message_text("🔒 Access expired. Send /start again.")
            return
        await q.edit_message_text(main_menu_text(), parse_mode=ParseMode.HTML, reply_markup=menu_keyboard(uid))
        return
    if not is_authorized(uid):
        await q.answer("Access required. Use /start.", show_alert=True)
        return
    await q.answer()

    if data_key == "account:add":
        context.user_data["step"] = "login_method"
        await q.edit_message_text("<b>➕ ADD TELEGRAM ACCOUNT</b>\nChoose your login method.", parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📱 Phone + OTP", callback_data="login:phone")],
            [InlineKeyboardButton("🔑 Telethon StringSession", callback_data="login:string")],
            [InlineKeyboardButton("⬅ Back", callback_data="home")],
        ]))
    elif data_key.startswith("login:"):
        method = data_key.split(":", 1)[1]
        context.user_data["step"] = method
        prompt = "Send phone number with country code (example: +919876543210)." if method == "phone" else "Send your Telethon StringSession. It will be encrypted before storage."
        await q.edit_message_text(f"<b>ACCOUNT LOGIN</b>\n\n{prompt}\n\n/cancel to stop.", parse_mode=ParseMode.HTML)
    elif data_key == "account:list":
        rows = accounts_for(uid)
        if not rows:
            body = "No accounts are saved under your user yet."
        else:
            lines = ["<b>YOUR SAVED ACCOUNTS</b>"]
            for r in rows:
                aid = str(r["account_id"])
                status = "🟢 Connected" if aid in account_clients and account_clients[aid].is_connected() else "⚪ Saved"
                lines.append(f"• {html.escape(r.get('name') or 'Telegram account')} · <code>{aid}</code> · {status}")
            body = "\n".join(lines)
        await q.edit_message_text(body, parse_mode=ParseMode.HTML, reply_markup=menu_keyboard(uid))
    elif data_key == "account:remove":
        context.user_data["step"] = "remove_account"
        await q.edit_message_text("Send the account ID to remove from your own account list.\n/cancel to stop.")
    elif data_key == "owner:panel":
        if not is_owner(uid):
            await q.answer("Owner only.", show_alert=True)
            return
        await q.edit_message_text("<b>𓆩 OWNER CONTROL CENTER 𓆪</b>\nChoose a management module.", parse_mode=ParseMode.HTML, reply_markup=owner_keyboard())
    elif data_key == "owner:stats":
        if not is_owner(uid): return
        rows = all_accounts()
        temps = list(collections["users"].find({"role": "temporary"})) if mongo_enabled() else [x for x in local_data.get("users", {}).values() if x.get("role") == "temporary"]
        await q.edit_message_text(f"<b>DRAMA SYSTEM DASHBOARD</b>\n\nAccounts: <code>{len(rows)}</code>\nTemporary users: <code>{len(temps)}</code>\nActive account clients: <code>{len(account_clients)}</code>", parse_mode=ParseMode.HTML, reply_markup=owner_keyboard())
    elif data_key == "owner:accounts":
        if not is_owner(uid): return
        rows = all_accounts()
        lines = ["<b>ALL CONNECTED ACCOUNTS</b>"]
        for r in rows[:50]:
            lines.append(f"• <code>{r['account_id']}</code> · owner <code>{r.get('owner_user_id')}</code> · {html.escape(r.get('name') or 'Account')}")
        await q.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=owner_keyboard())
    elif data_key == "owner:vc":
        if not is_owner(uid): return
        context.user_data["step"] = "vc_chat_id"
        await q.edit_message_text("<b>🎙 VOICE CHAT MANAGER</b>\nSend target group numeric chat ID (usually starts with -100).\nThen choose Join or Leave for saved accounts.", parse_mode=ParseMode.HTML)
    elif data_key == "owner:passes":
        if not is_owner(uid): return
        rows = list(collections["passes"].find({})) if mongo_enabled() else list(local_data.get("passes", {}).values())
        active = [r for r in rows if float(r.get("expires_at", 0)) > time.time() and not r.get("redeemed_by")]
        await q.edit_message_text(
            f"<b>🔐 TEMPORARY ACCESS</b>\nActive unused passwords: <code>{len(active)}</code>\n\nGenerate: <code>/genpass 1h</code>\nCustom: <code>/genpass YourPass 1d</code>\nRevoke: <code>/revoke YourPass</code>\n\nTemporary users can explore the bot and add/remove only their own accounts. VC controls are owner-only.",
            parse_mode=ParseMode.HTML, reply_markup=owner_keyboard(),
        )
    elif data_key.startswith("vc:"):
        if not is_owner(uid):
            await q.answer("Owner-only VC controls.", show_alert=True)
            return
        _, action, chat_id = data_key.split(":", 2)
        await q.edit_message_text(f"⌁ {action.upper()} request queued for <code>{html.escape(chat_id)}</code>.", parse_mode=ParseMode.HTML)
        await perform_vc_action(q.message, action, int(chat_id))


async def persist_client(client: TelegramClient, added_by: int, phone: str = "") -> str:
    me = await client.get_me()
    account_id = str(me.id)
    existing = get_account(account_id)
    if existing and int(existing.get("owner_user_id", 0)) != int(added_by) and not is_owner(added_by):
        raise RuntimeError("This Telegram account is already linked to another bot user.")
    session_string = StringSession.save(client.session)
    record = {
        "account_id": account_id,
        "session_encrypted": encrypt_session(session_string),
        "phone": phone or (getattr(me, "phone", "") or ""),
        "name": " ".join(x for x in [me.first_name, me.last_name] if x),
        "owner_user_id": int(added_by),
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    save_account(record)
    account_clients[account_id] = client
    return account_id


async def restore_accounts() -> None:
    for record in all_accounts():
        aid = str(record.get("account_id"))
        client = None
        try:
            client = TelegramClient(StringSession(decrypt_session(record["session_encrypted"])), API_ID, API_HASH)
            await client.connect()
            if not await client.is_user_authorized():
                log.warning("Saved account %s is no longer authorized; retained in DB for owner review", aid)
                await client.disconnect()
                continue
            account_clients[aid] = client
            log.info("Restored Telegram account %s", aid)
        except Exception:
            log.exception("Could not restore account %s", aid)
            if client and client.is_connected():
                await client.disconnect()


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg, user = update.effective_message, update.effective_user
    if not msg or not user or not msg.text or msg.chat.type != ChatType.PRIVATE:
        return
    raw = msg.text.strip()
    step = context.user_data.get("step")
    sensitive = step in {"phone", "otp", "twofa", "string", "remove_account"} or context.user_data.get("awaiting_access_password")
    if sensitive:
        try: await msg.delete()
        except TelegramError: pass

    if context.user_data.get("awaiting_access_password"):
        context.user_data.pop("awaiting_access_password", None)
        if is_owner(user.id) and secrets.compare_digest(raw, OWNER_PASSWORD):
            save_user({"user_id": int(user.id), "role": "owner", "owner_verified": True, "verified_at": time.time()})
            await msg.reply_text("<b>🔓 OWNER ACCESS VERIFIED</b>\nFull control unlocked.", parse_mode=ParseMode.HTML, reply_markup=menu_keyboard(user.id))
            return
        record = find_pass(raw)
        if record and float(record.get("expires_at", 0)) > time.time() and not record.get("redeemed_by"):
            record["redeemed_by"] = int(user.id)
            record["redeemed_at"] = time.time()
            save_pass(record)
            save_user({"user_id": int(user.id), "role": "temporary", "expires_at": float(record["expires_at"]), "created_at": time.time()})
            await msg.reply_text("<b>🔓 LIMITED ACCESS GRANTED</b>\nYou can explore the bot and manage only your own accounts. VC controls and owner tools are disabled.", parse_mode=ParseMode.HTML, reply_markup=menu_keyboard(user.id))
            return
        await msg.reply_text("❌ Password invalid, expired, or already used. Ask the owner for a new pass.")
        return

    if raw == "/cancel":
        await cmd_cancel(update, context)
        return
    if not is_authorized(user.id):
        return
    if step == "phone":
        if len(accounts_for(user.id)) >= MAX_ACCOUNTS_PER_USER:
            context.user_data.pop("step", None)
            await msg.reply_text(f"Account limit reached ({MAX_ACCOUNTS_PER_USER}).")
            return
        if not re.fullmatch(r"\+[1-9]\d{7,14}", raw):
            await msg.reply_text("Send phone with country code, e.g. +919876543210.")
            return
        lock = login_locks.setdefault(user.id, asyncio.Lock())
        async with lock:
            client = TelegramClient(StringSession(), API_ID, API_HASH)
            try:
                await client.connect()
                sent = await client.send_code_request(raw)
                pending_logins[user.id] = {"client": client, "phone": raw, "phone_code_hash": sent.phone_code_hash, "created": time.time(), "attempts": 0}
                context.user_data["step"] = "otp"
                await msg.reply_text("📩 Telegram OTP sent. Send the complete code in one message. It will be deleted after receipt.")
            except PhoneNumberInvalidError:
                await client.disconnect(); await msg.reply_text("❌ Telegram rejected this phone number.")
            except Exception as exc:
                await client.disconnect(); log.exception("OTP request failed"); await msg.reply_text(f"❌ OTP request failed: {html.escape(str(exc)[:160])}")
        return
    if step == "otp":
        item = pending_logins.get(user.id)
        if not item or time.time() - item.get("created", 0) > LOGIN_TTL:
            pending_logins.pop(user.id, None); context.user_data.pop("step", None)
            await msg.reply_text("⌛ Login request expired. Start Add Account again."); return
        code = raw.replace(" ", "")
        if not re.fullmatch(r"\d{4,8}", code):
            await msg.reply_text("Send the numeric OTP in one message, without spaces."); return
        try:
            await item["client"].sign_in(phone=item["phone"], code=code, phone_code_hash=item["phone_code_hash"])
            aid = await persist_client(item["client"], user.id, item["phone"])
            pending_logins.pop(user.id, None); context.user_data.pop("step", None)
            await msg.reply_text(f"<b>🟢 ACCOUNT LINKED</b>\nAccount ID: <code>{aid}</code>\nEncrypted backup saved.", parse_mode=ParseMode.HTML, reply_markup=menu_keyboard(user.id))
        except SessionPasswordNeededError:
            context.user_data["step"] = "twofa"
            await msg.reply_text("🔐 Two-Step Verification is enabled. Send your Telegram 2FA password.")
        except (PhoneCodeInvalidError, PhoneCodeExpiredError):
            item["attempts"] += 1
            if item["attempts"] >= MAX_LOGIN_ATTEMPTS:
                pending_logins.pop(user.id, None); await item["client"].disconnect(); context.user_data.pop("step", None)
                await msg.reply_text("❌ Too many invalid OTP attempts. Start login again.")
            else:
                await msg.reply_text(f"❌ OTP invalid/expired. Attempts left: {MAX_LOGIN_ATTEMPTS - item['attempts']}.")
        except Exception as exc:
            log.exception("OTP verification failed"); await msg.reply_text(f"❌ OTP verification failed: {html.escape(str(exc)[:160])}")
        return
    if step == "twofa":
        item = pending_logins.get(user.id)
        if not item:
            context.user_data.pop("step", None); await msg.reply_text("Login request expired. Start again."); return
        try:
            await item["client"].sign_in(password=raw)
            aid = await persist_client(item["client"], user.id, item["phone"])
            pending_logins.pop(user.id, None); context.user_data.pop("step", None)
            await msg.reply_text(f"<b>🟢 2FA VERIFIED · ACCOUNT LINKED</b>\nAccount ID: <code>{aid}</code>", parse_mode=ParseMode.HTML, reply_markup=menu_keyboard(user.id))
        except Exception as exc:
            log.exception("2FA verification failed"); await msg.reply_text(f"❌ 2FA verification failed: {html.escape(str(exc)[:160])}\nCheck the password and retry, or /cancel.")
        return
    if step == "string":
        if len(accounts_for(user.id)) >= MAX_ACCOUNTS_PER_USER:
            context.user_data.pop("step", None); await msg.reply_text("Account limit reached."); return
        client = None
        try:
            client = TelegramClient(StringSession(raw), API_ID, API_HASH)
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect(); await msg.reply_text("❌ This StringSession is not authorized."); return
            aid = await persist_client(client, user.id)
            context.user_data.pop("step", None)
            await msg.reply_text(f"<b>🟢 STRING SESSION LINKED</b>\nAccount ID: <code>{aid}</code>", parse_mode=ParseMode.HTML, reply_markup=menu_keyboard(user.id))
        except Exception as exc:
            if client and client.is_connected(): await client.disconnect()
            log.exception("StringSession failed"); await msg.reply_text(f"❌ StringSession failed: {html.escape(str(exc)[:160])}")
        return
    if step == "remove_account":
        aid = raw
        record = get_account(aid)
        if not record or (not is_owner(user.id) and int(record.get("owner_user_id", 0)) != user.id):
            await msg.reply_text("❌ Account not found in your own account list."); return
        call = account_calls.pop(aid, None)
        if call:
            try: await call.stop()
            except Exception: log.exception("Call stop failed")
        client = account_clients.pop(aid, None)
        if client:
            try: await client.disconnect()
            except Exception: pass
        delete_account(aid); context.user_data.pop("step", None)
        await msg.reply_text("<b>🗑 ACCOUNT REMOVED</b>\nSaved session backup deleted.", parse_mode=ParseMode.HTML, reply_markup=menu_keyboard(user.id))
        return
    if step == "vc_chat_id":
        if not is_owner(user.id):
            context.user_data.pop("step", None); await msg.reply_text("Owner only."); return
        if not re.fullmatch(r"-?\d{5,20}", raw):
            await msg.reply_text("Send a numeric group chat ID, usually starting with -100."); return
        context.user_data.pop("step", None)
        await msg.reply_text(f"<b>🎙 SELECT VC ACTION</b>\nTarget: <code>{raw}</code>", parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🟢 JOIN ALL ACCOUNTS", callback_data=f"vc:join:{raw}")],
            [InlineKeyboardButton("🔴 LEAVE ALL ACCOUNTS", callback_data=f"vc:leave:{raw}")],
            [InlineKeyboardButton("⬅ Owner Panel", callback_data="owner:panel")],
        ]))


async def start_call(account_id: str, client: TelegramClient, chat_id: int) -> None:
    call = account_calls.get(account_id)
    if call is None:
        call = PyTgCalls(client)
        await call.start()
        account_calls[account_id] = call
    await call.play(chat_id, MediaStream(make_silence_file()))


async def perform_vc_action(message, action: str, chat_id: int) -> None:
    initial = f"<b>⌬ DRAMA VC ENGINE</b>\n\n{'Requesting voice-chat entry' if action == 'join' else 'Requesting voice-chat exit'}...\n<code>▰▱▱▱▱▱▱▱</code>"
    progress = None
    # Prefer showing the animation in the target group; fall back to the private panel if the bot cannot post there.
    try:
        progress = await message.get_bot().send_message(chat_id=chat_id, text=initial, parse_mode=ParseMode.HTML)
    except Exception:
        progress = await message.reply_text(initial, parse_mode=ParseMode.HTML)
    rows = all_accounts()
    successes: list[str] = []
    failures: list[str] = []
    total = len(rows)
    for index, record in enumerate(rows, 1):
        aid = str(record["account_id"])
        try:
            if action == "join":
                client = account_clients.get(aid)
                if not client:
                    client = TelegramClient(StringSession(decrypt_session(record["session_encrypted"])), API_ID, API_HASH)
                    await client.connect()
                    if not await client.is_user_authorized():
                        raise RuntimeError("session expired or revoked")
                    account_clients[aid] = client
                elif not client.is_connected():
                    await client.connect()
                await start_call(aid, client, chat_id)
                successes.append(aid)
            else:
                call = account_calls.get(aid)
                if call:
                    await call.leave_call(chat_id)
                    successes.append(aid)
                else:
                    failures.append(f"{aid}: not currently connected")
        except Exception as exc:
            log.exception("VC %s failed for %s", action, aid)
            failures.append(f"{aid}: {str(exc)[:85]}")
        pct = int(index / max(total, 1) * 100)
        try:
            await progress.edit_text(
                f"<b>⌬ DRAMA VC ENGINE</b>\n\n{html.escape(action.title())} in progress · {index}/{total}\n<code>{'▰' * (pct // 10)}{'▱' * (10 - pct // 10)}</code> <b>{pct}%</b>",
                parse_mode=ParseMode.HTML,
            )
        except TelegramError:
            pass
    if action == "join":
        title = "🎙 <b>VOICE CHAT JOIN REPORT</b>"
        ok_label = "Joined successfully"
    else:
        title = "👋 <b>VOICE CHAT LEAVE REPORT</b>"
        ok_label = "Left successfully"
    result = f"{title}\n\n🟢 {ok_label}: <b>{len(successes)}</b>"
    if successes:
        result += "\n<code>" + ", ".join(html.escape(x) for x in successes[:25]) + "</code>"
    if failures:
        result += "\n\n🔴 <b>Needs attention:</b>\n" + "\n".join("• " + html.escape(x) for x in failures[:15])
    if not rows:
        result += "\n\nNo saved accounts found. Add accounts first."
    try:
        await progress.edit_text(result, parse_mode=ParseMode.HTML)
    except TelegramError:
        await message.reply_text(result, parse_mode=ParseMode.HTML)


async def joinvc_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid, chat, msg = update.effective_user.id, update.effective_chat, update.effective_message
    if not is_owner(uid) or not is_authorized(uid):
        await msg.reply_text("⛔ VC control is owner-only."); return
    if not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        await msg.reply_text("Use /panel → Owner Control Panel → VC Manager in private chat."); return
    await perform_vc_action(msg, "join", chat.id)


async def leavevc_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid, chat, msg = update.effective_user.id, update.effective_chat, update.effective_message
    if not is_owner(uid) or not is_authorized(uid):
        await msg.reply_text("⛔ VC control is owner-only."); return
    if not chat:
        return
    await perform_vc_action(msg, "leave", chat.id)


def parse_duration(value: str) -> int:
    match = re.fullmatch(r"(\d+)(m|h|d|w)", value.lower())
    if not match:
        raise ValueError("Use duration like 1m, 1h, 1d, or 1w.")
    n, unit = int(match.group(1)), match.group(2)
    seconds = n * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
    if seconds < 60 or seconds > TEMP_PASSWORD_MAX_SECONDS:
        raise ValueError("Temporary password duration must be between 1m and 1w.")
    return seconds


async def genpass_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    if not is_owner(uid) or not is_authorized(uid):
        await update.effective_message.reply_text("⛔ Owner-only command."); return
    args = context.args
    if len(args) == 1:
        password, duration = secrets.token_urlsafe(9), args[0]
    elif len(args) == 2:
        password, duration = args[0], args[1]
    else:
        await update.effective_message.reply_text("Usage: /genpass 1h\nOr: /genpass CustomPass 1d"); return
    try:
        seconds = parse_duration(duration)
    except ValueError as exc:
        await update.effective_message.reply_text(str(exc)); return
    record = {"password_hash": pass_hash(password), "created_by": uid, "created_at": time.time(), "expires_at": time.time() + seconds, "redeemed_by": None}
    save_pass(record)
    await update.effective_message.reply_text(
        f"<b>🔐 TEMPORARY PASSWORD CREATED</b>\n\n<code>{html.escape(password)}</code>\nExpires in: <b>{html.escape(duration)}</b>\n\nPermissions: explore bot + add/remove own accounts only. VC controls and owner panel are blocked.\n\nShare this password privately. It can be redeemed once.",
        parse_mode=ParseMode.HTML,
    )


async def revoke_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    if not is_owner(uid) or not is_authorized(uid):
        await update.effective_message.reply_text("⛔ Owner-only command."); return
    if len(context.args) != 1:
        await update.effective_message.reply_text("Usage: /revoke YourPassword"); return
    ok = delete_pass(context.args[0])
    await update.effective_message.reply_text("🟢 Temporary password revoked." if ok else "Password not found.")


async def post_init(application: Application) -> None:
    await restore_accounts()


async def post_shutdown(application: Application) -> None:
    for call in list(account_calls.values()):
        try: await call.stop()
        except Exception: log.exception("PyTgCalls shutdown failed")
    for client in list(account_clients.values()):
        try: await client.disconnect()
        except Exception: pass
    for item in list(pending_logins.values()):
        try: await item["client"].disconnect()
        except Exception: pass
    if mongo:
        mongo.close()


def main() -> None:
    if not BOT_TOKEN or BOT_TOKEN.startswith("PUT_"):
        raise RuntimeError("Set BOT_TOKEN in main.py.")
    if not API_ID or not API_HASH or not OWNER_ID:
        raise RuntimeError("Set API_ID, API_HASH, and OWNER_ID in main.py.")
    if not OWNER_PASSWORD or OWNER_PASSWORD.startswith("CHANGE_"):
        raise RuntimeError("Change OWNER_PASSWORD in main.py before deployment.")
    init_storage()
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).post_shutdown(post_shutdown).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("panel", cmd_panel))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("joinvc", joinvc_command))
    app.add_handler(CommandHandler("leavevc", leavevc_command))
    app.add_handler(CommandHandler("genpass", genpass_command))
    app.add_handler(CommandHandler("revoke", revoke_command))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))
    log.info("Starting DRAMA VC ELITE Pro")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
