# DRAMA VC ELITE — Pro Edition

Premium Telegram multi-account voice-chat manager using Telethon + PyTgCalls, with MongoDB-backed encrypted session storage and owner/temporary-user permission separation.

## Before deployment

Open `main.py` and review the CONFIGURATION section:

- `BOT_TOKEN`: current value is included as requested. It was shared in chat; rotate it with @BotFather and replace it before deployment.
- `API_ID`, `API_HASH`, `OWNER_ID`: carried over from the working demo configuration.
- `OWNER_PASSWORD`: replace the placeholder with a long unique password.
- `FERNET_KEY`: keep exactly the same after saving accounts; changing it makes existing encrypted sessions unreadable.
- `MONGO_URL`: paste your MongoDB Atlas connection URI. Until configured, the code falls back to local JSON, which is not durable on ephemeral hosting.
- Support, updates, owner, developer, and welcome video URLs are preconfigured.

## Render Web Service

- Runtime: Python 3.11
- Build command: `pip install -r requirements.txt`
- Start command: `python main.py`
- Use a persistent disk if running without MongoDB. For the intended Pro setup, configure MongoDB Atlas in `MONGO_URL`.

## Main features

- Animated `/start` sequence: 🪄 reaction attempt, loading edits, welcome MP4, welcome message, cleanup after five seconds, typing-style transition, Continue button.
- About popup and Support / Updates / Owner links.
- Phone + OTP, 2FA, and Telethon StringSession account login.
- Encrypted session storage; MongoDB persistence and restore on startup.
- Owner panel, account dashboard, VC manager, temporary password manager.
- `/genpass 1h` creates a random one-use temporary password; `/genpass CustomPass 1d` creates a custom one-use password; `/revoke CustomPass` revokes it.
- Temporary users can explore the bot and add/list/remove only their own accounts. They cannot access `/joinvc`, `/leavevc`, group VC controls, other users' accounts, or owner tools.
- Owner-only VC controls via `/panel` → Owner Control Panel → VC Manager, or `/joinvc` and `/leavevc` where supported.

## Security notes

- Never share the ZIP publicly. Bot token, API credentials, owner password, FERNET key, MongoDB URI, and Telegram StringSessions are secrets.
- Temporary passwords are stored as SHA-256 hashes and can be redeemed once before expiry.
- Telegram Bot API inline buttons do not expose arbitrary per-button colour controls; emoji and labels provide visual distinction.
- Telegram may reject reactions in some chats or API versions; reaction failure is non-fatal.
- Verify voice-chat join/leave against a test group and the installed PyTgCalls version before production use.
