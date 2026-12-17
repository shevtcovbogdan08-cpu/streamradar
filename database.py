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
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, channel_id)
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
        await db.commit()
    logger.info("База данных инициализирована.")


async def add_tracked_channel(
    user_id: int, channel_id: str, channel_title: str
) -> bool:
    """Добавляет канал в отслеживание. Возвращает True, если запись создана."""
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            await db.execute(
                """
                INSERT INTO tracked_channels (user_id, channel_id, channel_title)
                VALUES (?, ?, ?)
                """,
                (user_id, channel_id, channel_title),
            )
            await db.commit()
            return True
        except aiosqlite.IntegrityError:
            return False


async def remove_tracked_channel(user_id: int, channel_id: str) -> bool:
    """Удаляет канал из отслеживания пользователя."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM tracked_channels WHERE user_id = ? AND channel_id = ?",
            (user_id, channel_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_user_channels(user_id: int) -> List[Tuple[str, str]]:
    """Возвращает список (channel_id, channel_title) для пользователя."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT channel_id, channel_title FROM tracked_channels WHERE user_id = ?",
            (user_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [(row[0], row[1]) for row in rows]


async def get_all_tracked_channels() -> List[Tuple[str, str]]:
    """Возвращает все уникальные (channel_id, channel_title) из БД."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT DISTINCT channel_id, channel_title FROM tracked_channels"
        ) as cursor:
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
    """Помечает список видео как отправленных (используется при первом добавлении канала)."""
    if not video_ids:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executemany(
            "INSERT OR IGNORE INTO sent_videos (channel_id, video_id) VALUES (?, ?)",
            [(channel_id, vid) for vid in video_ids],
        )
        await db.commit()