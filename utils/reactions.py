import random

# Emoji Telegram allows as message reactions (positive ones only)
REACTION_PACK = ["👍", "❤", "🔥", "🥰", "👏", "😁", "🤩", "🎉", "🙏", "👌", "😍", "💯", "⚡", "🏆",
                 "❤‍🔥", "🤗", "🫡", "😎", "🤝", "🎃", "💘", "😘", "🦄", "🍓", "🌚", "🐳"]


def random_reaction() -> str:
    return random.choice(REACTION_PACK)
