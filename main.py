import asyncio
import logging
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from pyrogram import Client

from info import API_ID, API_HASH, BOT_TOKEN, PORT
from utils.refresher import refresh_loop

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

bot = Client(
    name="pocketfm_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    plugins={"root": "plugins"},
    in_memory=True,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await bot.start()
    logging.getLogger("bot").info("Bot started")
    refresher = asyncio.create_task(refresh_loop())
    try:
        yield
    finally:
        refresher.cancel()
        await bot.stop()


app = FastAPI(lifespan=lifespan)


@app.api_route("/", methods=["GET", "HEAD"])
async def health():
    return {"status": "ok", "service": "pocketfm-telegram-bot"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
