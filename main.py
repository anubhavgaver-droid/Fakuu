import asyncio
import logging
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from pyrogram import Client
from pyrogram.types import BotCommand

from info import API_ID, API_HASH, BOT_TOKEN, PORT
from utils.refresher import refresh_loop
from utils.feed import feed_loop
from utils.autodelete import autodelete_loop
from utils import showindex, apiprobe, jobs, apify  # noqa: F401  (apiprobe installs Pocket FM's own search as a source)
from utils import state
from database.mongo import ensure_keys
from web import router as web_router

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
    log = logging.getLogger("bot")
    log.info("Bot started")
    me = await bot.get_me()
    state.bot_username = me.username
    try:
        await ensure_keys()
    except Exception:
        log.exception("ensure_keys failed")
    try:  # the bot registers its own command menu automatically
        await bot.set_bot_commands([
            BotCommand("start", "Start the bot"),
            BotCommand("allstories", "View all stories"),
            BotCommand("miniapp", "Open Mini App"),
            BotCommand("settings", "Group settings (owner)"),
            BotCommand("end", "End chat"),
        ])
    except Exception:
        log.exception("set_bot_commands failed")
    tasks = [
        *jobs.start(),                              # workers that take story searches from every group, one by one
        asyncio.create_task(refresh_loop()),        # re-reads known stories every 36-48h
        asyncio.create_task(feed_loop()),           # trending / new / completed from the feed every 6h
        asyncio.create_task(autodelete_loop(bot)),  # deletes story cards after the group's timer
        asyncio.create_task(showindex.flush_loop()),    # saves show links found on pages into the local index
        asyncio.create_task(showindex.sitemap_loop()),  # reads Pocket FM's sitemap (if it has one) to index every show
    ]
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        await bot.stop()


app = FastAPI(lifespan=lifespan)
app.include_router(web_router)


@app.api_route("/", methods=["GET", "HEAD"])
async def health():
    return {"status": "ok", "service": "pocketfm-telegram-bot"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
