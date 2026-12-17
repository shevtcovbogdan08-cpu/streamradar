import aiosqlite
import logging
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

DB_PATH = "bot.db"


async def init_db() -> None:
    """Создаёт таблицы, если их ещё нет."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS tracked_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                channel_id TEXT NOT NULL,
                channel_title TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'youtube',
                is_live INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, channel_id, platform)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS sent_videos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id TEXT NOT NULL,
                video_id TEXT NOT NULL,
                sent_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(channel_id, video_id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS twitch_tokens (
                telegram_id INTEGER PRIMARY KEY,
                access_token TEXT NOT NULL,
                twitch_user_id TEXT NOT NULL,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await db.commit()
    logger.info("База данных инициализирована.")


async def add_tracked_channel(
    user_id: int,
    channel_id: str,
    channel_title: str,
    platform: str = "youtube",
) -> bool:
    """Добавляет канал в отслеживание. Возвращает True, если запись создана."""
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            await db.execute(
                """
                INSERT INTO tracked_channels (user_id, channel_id, channel_title, platform)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, channel_id, channel_title, platform),
            )
            await db.commit()
            return True
        except aiosqlite.IntegrityError:
            return False


async def remove_tracked_channel(
    user_id: int, channel_id: str, platform: str = "youtube"
) -> bool:
    """Удаляет канал из отслеживания пользователя."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM tracked_channels WHERE user_id = ? AND channel_id = ? AND platform = ?",
            (user_id, channel_id, platform),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_user_channels(user_id: int) -> List[Tuple[str, str, str]]:
    """Возвращает список (channel_id, channel_title, platform) для пользователя."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT channel_id, channel_title, platform FROM tracked_channels WHERE user_id = ?",
            (user_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [(row[0], row[1], row[2]) for row in rows]


async def get_all_tracked_channels(
    platform: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Возвращает уникальные (channel_id, channel_title). Если platform=None — все."""
    async with aiosqlite.connect(DB_PATH) as db:
        if platform:
            query = (
                "SELECT DISTINCT channel_id, channel_title FROM tracked_channels "
                "WHERE platform = ?"
            )
            params = (platform,)
        else:
            query = "SELECT DISTINCT channel_id, channel_title FROM tracked_channels"
            params = ()
        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return [(row[0], row[1]) for row in rows]


async def is_video_sent(channel_id: str, video_id: str) -> bool:
    """Проверяет, было ли видео уже отправлено для этого канала."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM sent_videos WHERE channel_id = ? AND video_id = ?",
            (channel_id, video_id),
        ) as cursor:
            return await cursor.fetchone() is not None


async def mark_video_as_sent(channel_id: str, video_id: str) -> None:
    """Помечает видео как отправленное."""
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            await db.execute(
                "INSERT INTO sent_videos (channel_id, video_id) VALUES (?, ?)",
                (channel_id, video_id),
            )
            await db.commit()
        except aiosqlite.IntegrityError:
            pass


async def mark_all_videos_as_sent(channel_id: str, video_ids: List[str]) -> None:
    """Помечает список видео как отправленных (при первом добавлении канала)."""
    if not video_ids:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executemany(
            "INSERT OR IGNORE INTO sent_videos (channel_id, video_id) VALUES (?, ?)",
            [(channel_id, vid) for vid in video_ids],
        )
        await db.commit()


# ---------- Twitch: токены и статус live ----------

async def save_twitch_token(
    telegram_id: int, access_token: str, twitch_user_id: str
) -> None:
    """Сохраняет или обновляет user access token Twitch для пользователя."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO twitch_tokens (telegram_id, access_token, twitch_user_id)
            VALUES (?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                access_token = excluded.access_token,
                twitch_user_id = excluded.twitch_user_id,
                updated_at = CURRENT_TIMESTAMP
            """,
            (telegram_id, access_token, twitch_user_id),
        )
        await db.commit()


async def get_twitch_token(telegram_id: int) -> Optional[Tuple[str, str]]:
    """Возвращает (access_token, twitch_user_id) или None."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT access_token, twitch_user_id FROM twitch_tokens WHERE telegram_id = ?",
            (telegram_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return (row[0], row[1]) if row else None


async def update_is_live(
    channel_id: str, is_live: int, platform: str = "twitch"
) -> None:
    """Обновляет статус live для канала (для Twitch — чтобы не спамить)."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE tracked_channels SET is_live = ? WHERE channel_id = ? AND platform = ?",
            (is_live, channel_id, platform),
        )
        await db.commit()


async def get_is_live(channel_id: str, platform: str = "twitch") -> int:
    """Возвращает сохранённый статус live для канала."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT is_live FROM tracked_channels WHERE channel_id = ? AND platform = ? LIMIT 1",
            (channel_id, platform),
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0