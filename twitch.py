import aiohttp
import logging
import re
from typing import Optional, Dict, List, Tuple

from config import TWITCH_CLIENT_ID, TWITCH_CLIENT_SECRET

logger = logging.getLogger(__name__)

TWITCH_API_BASE = "https://api.twitch.tv/helix"
TWITCH_OAUTH_TOKEN_URL = "https://id.twitch.tv/oauth2/token"
TWITCH_AUTHORIZE_URL = "https://id.twitch.tv/oauth2/authorize"

# Кэш app access token: (token, expires_at)
_app_token_cache: Optional[Tuple[str, float]] = None


async def get_app_access_token(session: aiohttp.ClientSession) -> Optional[str]:
    """
    Получает и кэширует app access token через client_credentials.
    Возвращает токен или None при ошибке.
    """
    global _app_token_cache

    if _app_token_cache:
        token, expires_at = _app_token_cache
        # Обновляем за 60 секунд до истечения
        if expires_at > __import__("time").time() + 60:
            return token

    try:
        async with session.post(
            TWITCH_OAUTH_TOKEN_URL,
            data={
                "client_id": TWITCH_CLIENT_ID,
                "client_secret": TWITCH_CLIENT_SECRET,
                "grant_type": "client_credentials",
            },
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                text = await resp.text()
                logger.error("Ошибка получения app token Twitch: %s %s", resp.status, text)
                return None
            data = await resp.json()
            token = data.get("access_token")
            expires_in = data.get("expires_in", 3600)
            if token:
                _app_token_cache = (token, __import__("time").time() + expires_in)
                return token
            return None
    except Exception as e:
        logger.error("Неожиданная ошибка при получении app token Twitch: %s", e)
        return None


async def _helix_get(
    session: aiohttp.ClientSession,
    endpoint: str,
    params: Optional[dict] = None,
    user_access_token: Optional[str] = None,
) -> Tuple[int, dict]:
    """
    Универсальный GET к Twitch Helix API.
    Для запросов с user access token передайте user_access_token.
    """
    token = user_access_token or await get_app_access_token(session)
    if not token:
        return -1, {}

    headers = {
        "Client-Id": TWITCH_CLIENT_ID,
        "Authorization": f"Bearer {token}",
    }
    try:
        async with session.get(
            f"{TWITCH_API_BASE}{endpoint}",
            params=params or {},
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            data = await resp.json()
            return resp.status, data
    except aiohttp.ClientError as e:
        logger.error("Ошибка сети при запросе к Twitch API: %s", e)
        return -1, {}
    except Exception as e:
        logger.error("Неожиданная ошибка при запросе к Twitch API: %s", e)
        return -1, {}


async def get_user_by_login(
    session: aiohttp.ClientSession, login: str
) -> Optional[Tuple[str, str]]:
    """
    Возвращает (broadcaster_id, display_name) по логину или ссылке на Twitch.
    Поддерживает: https://twitch.tv/username, twitch.tv/username, username.
    """
    login = login.strip().lower()
    # Извлекаем логин из URL
    match = re.search(r"twitch\.tv/([a-zA-Z0-9_]+)", login)
    if match:
        login = match.group(1).lower()
    elif login.startswith("@"):
        login = login[1:].lower()
    # Убираем возможные query-параметры
    login = login.split("?")[0].split("/")[0]

    status, data = await _helix_get(session, "/users", {"login": login})
    if status == 200 and data.get("data"):
        user = data["data"][0]
        return user["id"], user["display_name"]
    logger.warning("Twitch-пользователь %s не найден (status=%s).", login, status)
    return None


async def get_user_by_token(
    session: aiohttp.ClientSession, user_access_token: str
) -> Optional[Tuple[str, str]]:
    """
    Возвращает (user_id, login) для владельца user access token.
    """
    status, data = await _helix_get(
        session, "/users", user_access_token=user_access_token
    )
    if status == 200 and data.get("data"):
        user = data["data"][0]
        return user["id"], user["login"]
    logger.error("Не удалось получить пользователя по токену Twitch (status=%s).", status)
    return None


async def get_streams(
    session: aiohttp.ClientSession, user_ids: List[str]
) -> Dict[str, dict]:
    """
    Пакетно проверяет до 100 каналов через /streams.
    Возвращает словарь {user_id: stream_data} для тех, кто в эфире.
    """
    if not user_ids:
        return {}

    params = {"user_id": user_ids, "first": 100}
    status, data = await _helix_get(session, "/streams", params)
    if status != 200:
        logger.error("Ошибка получения стримов Twitch (status=%s).", status)
        return {}

    return {item["user_id"]: item for item in data.get("data", [])}


async def get_followed_at(
    session: aiohttp.ClientSession,
    user_access_token: str,
    user_id: str,
    broadcaster_id: str,
) -> Optional[str]:
    """
    Проверяет, следует ли user_id за broadcaster_id.
    Возвращает followed_at (ISO-строка) или None, если не следует / ошибка.
    """
    status, data = await _helix_get(
        session,
        "/channels/followed",
        params={"user_id": user_id, "broadcaster_id": broadcaster_id},
        user_access_token=user_access_token,
    )
    if status == 200 and data.get("data"):
        return data["data"][0].get("followed_at")
    if status == 200:
        return None
    logger.error("Ошибка проверки фоллоу Twitch (status=%s): %s", status, data)
    return None


def build_auth_url() -> str:
    """Формирует ссылку для OAuth implicit grant (user:read:follows)."""
    return (
        f"{TWITCH_AUTHORIZE_URL}"
        f"?client_id={TWITCH_CLIENT_ID}"
        f"&redirect_uri=http://localhost"
        f"&response_type=token"
        f"&scope=user:read:follows"
    )


def parse_access_token_from_url(url: str) -> Optional[str]:
    """Извлекает access_token из фрагмента URL после редиректа."""
    match = re.search(r"access_token=([a-zA-Z0-9]+)", url)
    return match.group(1) if match else None