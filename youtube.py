import aiohttp
import logging
import xml.etree.ElementTree as ET
from typing import Optional, Tuple, List, Dict

from config import YOUTUBE_API_KEY

logger = logging.getLogger(__name__)

YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
RSS_FEED_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"

NAMESPACES = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}


async def _api_get(
    session: aiohttp.ClientSession, url: str, params: Optional[dict] = None
) -> Tuple[int, dict]:
    """Выполняет GET-запрос к YouTube API, возвращает (status, json)."""
    params = params or {}
    params["key"] = YOUTUBE_API_KEY
    try:
        async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            data = await resp.json()
            return resp.status, data
    except aiohttp.ClientError as e:
        logger.error("Ошибка сети при запросе к YouTube API: %s", e)
        return -1, {}
    except Exception as e:
        logger.error("Неожиданная ошибка при запросе к YouTube API: %s", e)
        return -1, {}


def _extract_channel_id_from_url(url: str) -> Optional[str]:
    """Пытается извлечь channel_id из URL вида .../channel/UC..."""
    if "/channel/" in url:
        part = url.split("/channel/")[-1]
        channel_id = part.split("/")[0].split("?")[0]
        if channel_id.startswith("UC") and len(channel_id) == 24:
            return channel_id
    return None


def _extract_handle_from_url(url: str) -> Optional[str]:
    """Извлекает @handle из URL или возвращает строку, если это уже handle."""
    url = url.strip()
    if url.startswith("@"):
        return url
    if "youtube.com/@" in url:
        handle = url.split("youtube.com/@")[-1].split("/")[0].split("?")[0]
        return "@" + handle
    if "youtube.com/c/" in url or "youtube.com/user/" in url:
        return None
    return None


async def get_channel_id(
    session: aiohttp.ClientSession, link_or_handle: str
) -> Optional[Tuple[str, str]]:
    """
    Возвращает (channel_id, channel_title) по ссылке на канал или @handle.
    Поддерживает:
      - https://www.youtube.com/channel/UC...
      - https://www.youtube.com/@handle
      - @handle
    """
    link_or_handle = link_or_handle.strip()

    # 1. Прямой channel_id из URL
    channel_id = _extract_channel_id_from_url(link_or_handle)
    if channel_id:
        status, data = await _api_get(
            session,
            f"{YOUTUBE_API_BASE}/channels",
            {"part": "snippet", "id": channel_id},
        )
        if status == 200 and data.get("items"):
            title = data["items"][0]["snippet"]["title"]
            return channel_id, title
        logger.warning("Канал с ID %s не найден.", channel_id)
        return None

    # 2. Handle (@username)
    handle = _extract_handle_from_url(link_or_handle)
    if handle:
        status, data = await _api_get(
            session,
            f"{YOUTUBE_API_BASE}/channels",
            {"part": "id,snippet", "forHandle": handle},
        )
        if status == 200 and data.get("items"):
            item = data["items"][0]
            return item["id"], item["snippet"]["title"]
        logger.warning("Канал с handle %s не найден.", handle)
        return None

    logger.warning("Не удалось распознать ссылку или handle: %s", link_or_handle)
    return None


async def get_subscription_date(
    session: aiohttp.ClientSession,
    user_channel_id: str,
    target_channel_id: str,
) -> Tuple[str, Optional[str]]:
    """
    Проверяет подписку user_channel_id на target_channel_id.
    Возвращает (status, published_at):
      - ("ok", published_at) — подписка найдена
      - ("not_found", None) — подписки нет
      - ("forbidden", None) — подписки скрыты (403 subscriptionForbidden)
      - ("error", None) — другая ошибка
    """
    status, data = await _api_get(
        session,
        f"{YOUTUBE_API_BASE}/subscriptions",
        {
            "part": "snippet",
            "channelId": user_channel_id,
            "forChannelId": target_channel_id,
        },
    )

    if status == 200:
        items = data.get("items", [])
        if items:
            published_at = items[0]["snippet"]["publishedAt"]
            return "ok", published_at
        return "not_found", None

    if status == 403:
        reason = None
        try:
            reason = data["error"]["errors"][0]["reason"]
        except (KeyError, IndexError):
            pass
        if reason == "subscriptionForbidden":
            return "forbidden", None

    logger.error("Ошибка subscriptions.list: status=%s data=%s", status, data)
    return "error", None


async def get_video_details(
    session: aiohttp.ClientSession, video_id: str
) -> Optional[Dict]:
    """
    Получает snippet и liveStreamingDetails для видео.
    Возвращает словарь или None при ошибке.
    """
    status, data = await _api_get(
        session,
        f"{YOUTUBE_API_BASE}/videos",
        {"part": "snippet,liveStreamingDetails", "id": video_id},
    )
    if status == 200 and data.get("items"):
        return data["items"][0]
    logger.error("Не удалось получить детали видео %s: status=%s", video_id, status)
    return None


async def fetch_rss_video_ids(
    session: aiohttp.ClientSession, channel_id: str
) -> List[str]:
    """
    Парсит RSS-ленту канала и возвращает список video_id (последние сверху).
    """
    url = RSS_FEED_URL.format(channel_id=channel_id)
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                logger.warning("RSS-лента для %s вернула статус %s", channel_id, resp.status)
                return []
            text = await resp.text()
            root = ET.fromstring(text)
            video_ids: List[str] = []
            for entry in root.findall("atom:entry", NAMESPACES):
                vid_elem = entry.find("yt:videoId", NAMESPACES)
                if vid_elem is not None and vid_elem.text:
                    video_ids.append(vid_elem.text)
            return video_ids
    except aiohttp.ClientError as e:
        logger.error("Ошибка сети при парсинге RSS для %s: %s", channel_id, e)
        return []
    except ET.ParseError as e:
        logger.error("Ошибка парсинга XML RSS для %s: %s", channel_id, e)
        return []
    except Exception as e:
        logger.error("Неожиданная ошибка при парсинге RSS для %s: %s", channel_id, e)
        return []