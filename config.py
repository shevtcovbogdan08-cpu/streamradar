import os
import logging

logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY")
TWITCH_CLIENT_ID = os.getenv("TWITCH_CLIENT_ID")
TWITCH_CLIENT_SECRET = os.getenv("TWITCH_CLIENT_SECRET")

if not BOT_TOKEN:
    raise ValueError(
        "Переменная окружения BOT_TOKEN не задана. "
        "Укажите токен Telegram-бота в панели управления BotHost.ru."
    )

if not YOUTUBE_API_KEY:
    raise ValueError(
        "Переменная окружения YOUTUBE_API_KEY не задана. "
        "Укажите ключ YouTube Data API v3 в панели управления BotHost.ru."
    )

if not TWITCH_CLIENT_ID or not TWITCH_CLIENT_SECRET:
    raise ValueError(
        "Переменные окружения TWITCH_CLIENT_ID и/или TWITCH_CLIENT_SECRET не заданы. "
        "Укажите Client ID и Client Secret приложения Twitch в панели управления BotHost.ru."
    )

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)