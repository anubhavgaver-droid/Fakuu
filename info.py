import os

API_ID = int(os.environ.get("API_ID", "123456"))
API_HASH = os.environ.get("API_HASH", "your_api_hash")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "your_bot_token")

MONGO_URL = os.environ.get("MONGO_URL", "mongodb+srv://...")
DB_NAME = os.environ.get("DB_NAME", "pocketfm_bot")

ADMIN = int(os.environ.get("ADMIN", "123456789"))
PORT = int(os.environ.get("PORT", "10000"))
