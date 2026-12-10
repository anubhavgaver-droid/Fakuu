import traceback
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, Message
from info import ADMIN
from database.mongo import get_cached_story, save_story, update_extra_episodes
from utils.pocketfm import search_pocketfm

WAITING_EXTRA_ADMIN = {}


def build_story_caption(story: dict) -> str:
    total = story.get("total_episodes", 0)
    extra = story.get("extra_episodes", 0)
    desc = story.get("description", "")
    return (
        f"**{story['title']}**\n\n"
        f"{desc}\n\n"
        f"**Total Episodes:** {total}\n"
        f"**Extra Episodes:** {extra}"
    )


def build_story_keyboard(story: dict, is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                "Contact",
                callback_data=f"contact_story:{story['title'][:45]}",
            )
        ]
    ]
    if is_admin:
        rows.append(
            [
                InlineKeyboardButton(
                    "Set Extra Episodes",
                    callback_data=f"set_extra:{story['title'][:45]}",
                )
            ]
        )
    return InlineKeyboardMarkup(rows)


@Client.on_message(filters.private & filters.command("start"))
async def start_cmd(client: Client, message: Message):
    await message.reply_text(
        "Pocket FM स्टोरी का **नाम** टाइप करें। बोट स्टोरी डिटेल, फोटो, टोटल व एक्स्ट्रा एपिसोड और नीचे **Contact** बटन भेज देगा।"
    )


@Client.on_message(filters.private & filters.text & ~filters.command(["start"]))
async def handle_text(client: Client, message: Message):
    user_id = message.from_user.id
    text = (message.text or "").strip()
    if not text:
        return

    # Admin updating extra episodes count
    if user_id == ADMIN and user_id in WAITING_EXTRA_ADMIN:
        title = WAITING_EXTRA_ADMIN.pop(user_id)
        if not text.isdigit():
            await message.reply_text("कृपया केवल सही संख्या (number) लिखें।")
            return
        extra_val = int(text)
        await update_extra_episodes(title, extra_val)
        story = await get_cached_story(title)
        await message.reply_text(f"**{title}** के लिए Extra Episodes **{extra_val}** सेट कर दिए गए हैं।")
        if story:
            await send_story_card(client, message.chat.id, story, is_admin=True)
        return

    # 1. तुरंत सर्चिंग स्टेटस भेजें ताकि यूज़र को तुरंत रिस्पांस दिखे
    status = await message.reply_text(f"**{text}** — Pocket FM पर सर्च किया जा रहा है...")

    try:
        story = await get_cached_story(text)
        if not story:
            await status.edit_text(f"**{text}** — Pocket FM से डिटेल फेच की जा रही है...")
            fetched = await search_pocketfm(text)
            if not fetched:
                await status.edit_text(
                    f"**{text}** के लिए Pocket FM से डिटेल नहीं मिल पाई। कृपया पूरा/सही नाम लिखकर दोबारा कोशिश करें।"
                )
                return
            await save_story(fetched)
            story = fetched

        await status.delete()
        await send_story_card(client, message.chat.id, story, is_admin=(user_id == ADMIN))

    except Exception as e:
        print("Search error:", repr(e))
        traceback.print_exc()
        await status.edit_text(f"डिटेल लाते समय समस्या आई: `{type(e).__name__}`")


async def send_story_card(client: Client, chat_id: int, story: dict, is_admin: bool = False):
    caption = build_story_caption(story)
    keyboard = build_story_keyboard(story, is_admin=is_admin)

    if story.get("photo"):
        try:
            await client.send_photo(
                chat_id=chat_id,
                photo=story["photo"],
                caption=caption,
                reply_markup=keyboard,
            )
            return
        except Exception:
            pass

    await client.send_message(
        chat_id=chat_id,
        text=caption,
        reply_markup=keyboard,
    )


@Client.on_callback_query(filters.regex(r"^set_extra:"))
async def set_extra_cb(client: Client, query: CallbackQuery):
    if query.from_user.id != ADMIN:
        await query.answer("केवल एडमिन यह सेटिंग बदल सकता है।", show_alert=True)
        return
    title = query.data.split(":", 1)[1]
    WAITING_EXTRA_ADMIN[ADMIN] = title
    await query.message.reply_text(f"**{title}** के लिए Extra Episodes की संख्या भेजें:")
    await query.answer()
