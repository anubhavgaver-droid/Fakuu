from contextlib import asynccontextmanager
from fastapi import FastAPI
from pyrogram import Client
from info import API_ID, API_HASH, BOT_TOKEN, PORT
import uvicorn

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
    try:
        yield
    finally:
        await bot.stop()


app = FastAPI(lifespan=lifespan)


@app.get("/")
async def health():
    return {"status": "ok", "service": "pocketfm-telegram-bot"}


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=PORT)
