import os

API_ID = int(os.environ.get("API_ID", "123456"))
API_HASH = os.environ.get("API_HASH", "your_api_hash")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "your_bot_token")

MONGO_URL = os.environ.get("MONGO_URL", "mongodb+srv://...")
DB_NAME = os.environ.get("DB_NAME", "pocketfm_bot")

# Owner = the only person who can search in private chat, change group settings and set group buttons.
# (The Render variable is still called ADMIN so nothing has to be renamed there.)
ADMIN = int(os.environ.get("ADMIN", "123456789"))
OWNER = ADMIN
PORT = int(os.environ.get("PORT", "10000"))

# Public https URL of this service (Render sets RENDER_EXTERNAL_URL automatically; you can override with APP_URL)
APP_URL = (os.environ.get("APP_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
# Telegram Mini Apps must be served over https
MINI_APP_URL = f"{APP_URL}/app" if APP_URL.startswith("https://") else ""
