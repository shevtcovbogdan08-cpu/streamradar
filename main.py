import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl

import aiohttp
from aiohttp import web
from dateutil.relativedelta import relativedelta

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
)
from aiogram.utils.keyboard import ReplyKeyboardBuilder, InlineKeyboardBuilder

import config
import database as db
import youtube as yt

logger = logging.getLogger(__name__)

bot = Bot(token=config.BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)


# ---------- Клавиатуры ----------

def main_menu_kb() -> ReplyKeyboardMarkup:
    builder = ReplyKeyboardBuilder()
    builder.add(KeyboardButton(text="📅 Узнать стаж подписки"))
    builder.add(KeyboardButton(text="🔔 Мои уведомления"))
    builder.adjust(1)
    return builder.as_markup(resize_keyboard=True)


def cancel_kb() -> ReplyKeyboardMarkup:
    builder = ReplyKeyboardBuilder()
    builder.add(KeyboardButton(text="Отмена"))
    return builder.as_markup(resize_keyboard=True)


# ---------- FSM ----------

class SubscriptionCheck(StatesGroup):
    waiting_user_channel = State()
    waiting_target_channel = State()


class AddChannel(StatesGroup):
    waiting_channel_link = State()


# ---------- Вспомогательные функции ----------

def format_subscription_age(published_at: str) -> str:
    """Форматирует стаж подписки в виде «X лет Y месяцев Z дней»."""
    dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    delta = relativedelta(now, dt)
    parts = []
    if delta.years:
        parts.append(f"{delta.years} {plural(delta.years, 'год', 'года', 'лет')}")
    if delta.months:
        parts.append(f"{delta.months} {plural(delta.months, 'месяц', 'месяца', 'месяцев')}")
    parts.append(f"{delta.days} {plural(delta.days, 'день', 'дня', 'дней')}")
    return " ".join(parts)


def plural(n: int, form1: str, form2: str, form5: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return form1
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return form2
    return form5


async def get_thumbnail_url(video_details: dict) -> str | None:
    """Возвращает URL превью максимального доступного качества."""
    thumbnails = video_details.get("snippet", {}).get("thumbnails", {})
    for key in ("maxres", "standard", "high", "medium", "default"):
        if key in thumbnails and thumbnails[key].get("url"):
            return thumbnails[key]["url"]
    return None


# ---------- Хэндлеры ----------

@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "👋 Привет! Я помогу узнать стаж подписки на YouTube-канал "
        "и буду присылать уведомления о новых видео и стримах.\n\n"
        "Выберите действие в меню ниже 👇",
        reply_markup=main_menu_kb(),
    )


@router.message(F.text == "📅 Узнать стаж подписки")
async def start_subscription_check(message: Message, state: FSMContext):
    await state.set_state(SubscriptionCheck.waiting_user_channel)
    await message.answer(
        "🔗 Отправьте ссылку на **ваш** YouTube-канал.\n\n"
        "Подойдёт ссылка вида `https://www.youtube.com/@ваш_ник` или просто `@ваш_ник`.\n\n"
        "⚠️ Важно: в настройках приватности YouTube список ваших подписок должен быть **открыт**, "
        "иначе API не сможет его прочитать.",
        reply_markup=cancel_kb(),
        parse_mode="Markdown",
    )


@router.message(F.text == "Отмена")
async def cancel_handler(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено. Возвращаюсь в меню.", reply_markup=main_menu_kb())


@router.message(SubscriptionCheck.waiting_user_channel, F.text)
async def process_user_channel(message: Message, state: FSMContext):
    await state.update_data(user_channel_link=message.text.strip())
    await state.set_state(SubscriptionCheck.waiting_target_channel)
    await message.answer(
        "✅ Принято. Теперь отправьте ссылку на канал ютубера, "
        "подписку на которого нужно проверить.",
        reply_markup=cancel_kb(),
    )


@router.message(SubscriptionCheck.waiting_target_channel, F.text)
async def process_target_channel(message: Message, state: FSMContext):
    data = await state.get_data()
    user_link = data["user_channel_link"]
    target_link = message.text.strip()
    await state.clear()

    wait_msg = await message.answer("⏳ Проверяю подписку, подождите...")

    async with aiohttp.ClientSession() as session:
        user_result = await yt.get_channel_id(session, user_link)
        if not user_result:
            await wait_msg.edit_text(
                "❌ Не удалось определить ваш канал. Проверьте ссылку и попробуйте снова."
            )
            return

        user_channel_id, user_channel_title = user_result

        target_result = await yt.get_channel_id(session, target_link)
        if not target_result:
            await wait_msg.edit_text(
                "❌ Не удалось определить канал ютубера. Проверьте ссылку и попробуйте снова."
            )
            return

        target_channel_id, target_channel_title = target_result

        status, published_at = await yt.get_subscription_date(
            session, user_channel_id, target_channel_id
        )

        if status == "forbidden":
            text = (
                "🔒 **Доступ к вашим подпискам закрыт.**\n\n"
                "YouTube не отдаёт список подписок, потому что он скрыт настройками приватности.\n\n"
                "**Как открыть:**\n"
                "1. Зайдите в YouTube → Настройки.\n"
                "2. Перейдите в раздел «Конфиденциальность».\n"
                "3. Включите пункт «Показывать список подписок».\n\n"
                "После этого повторите проверку."
            )
            await wait_msg.edit_text(text, parse_mode="Markdown")

        elif status == "not_found":
            text = (
                f"😕 Вы **не подписаны** на канал «{target_channel_title}».\n\n"
                "Но вы всё равно можете включить уведомления о новых видео и стримах "
                "этого канала — нажмите кнопку ниже."
            )
            kb = InlineKeyboardBuilder()
            kb.button(
                text="🔔 Уведомлять о стримах и видео",
                callback_data=f"sub_{target_channel_id}",
            )
            await wait_msg.edit_text(
                text, reply_markup=kb.as_markup(), parse_mode="Markdown"
            )

        elif status == "ok" and published_at:
            age = format_subscription_age(published_at)
            sub_date = datetime.fromisoformat(published_at.replace("Z", "+00:00")).strftime(
                "%d.%m.%Y"
            )
            text = (
                f"✅ Вы подписаны на канал **«{target_channel_title}»**.\n\n"
                f"📅 Дата подписки: {sub_date}\n"
                f"⏳ Стаж подписки: **{age}**\n\n"
                "Хотите получать уведомления о новых видео и стримах?"
            )
            kb = InlineKeyboardBuilder()
            kb.button(
                text="🔔 Уведомлять о стримах и видео",
                callback_data=f"sub_{target_channel_id}",
            )
            await wait_msg.edit_text(
                text, reply_markup=kb.as_markup(), parse_mode="Markdown"
            )

        else:
            await wait_msg.edit_text(
                "⚠️ Произошла ошибка при проверке подписки. Попробуйте позже."
            )


# ---------- Inline-кнопки уведомлений ----------

@router.callback_query(F.data.startswith("sub_"))
async def callback_subscribe(callback: CallbackQuery):
    channel_id = callback.data[len("sub_") :]

    async with aiohttp.ClientSession() as session:
        result = await yt.get_channel_id(session, channel_id)
    if not result:
        await callback.answer("Не удалось получить информацию о канале.", show_alert=True)
        return

    _, channel_title = result
    created = await db.add_tracked_channel(callback.from_user.id, channel_id, channel_title)

    if created:
        # При первом добавлении помечаем все текущие видео как отправленные,
        # чтобы не присылать уведомления о старых роликах.
        async with aiohttp.ClientSession() as session:
            video_ids = await yt.fetch_rss_video_ids(session, channel_id)
        await db.mark_all_videos_as_sent(channel_id, video_ids)

        await callback.answer(f"✅ Уведомления для «{channel_title}» включены!")
        await callback.message.edit_text(
            callback.message.text + "\n\n✅ Уведомления включены.",
            reply_markup=None,
        )
    else:
        await callback.answer("Вы уже подписаны на уведомления этого канала.", show_alert=True)


@router.callback_query(F.data.startswith("unsub_"))
async def callback_unsubscribe(callback: CallbackQuery):
    channel_id = callback.data[len("unsub_") :]
    removed = await db.remove_tracked_channel(callback.from_user.id, channel_id)
    if removed:
        await callback.answer("❌ Уведомления отключены.")
        await show_my_notifications(callback.message, edit=True)
    else:
        await callback.answer("Запись не найдена.", show_alert=True)


# ---------- «Мои уведомления» ----------

@router.message(F.text == "🔔 Мои уведомления")
async def my_notifications(message: Message):
    await show_my_notifications(message)


async def show_my_notifications(message: Message, edit: bool = False):
    channels = await db.get_user_channels(message.chat.id)

    if not channels:
        text = (
            "📭 У вас пока нет отслеживаемых каналов.\n\n"
            "Нажмите «➕ Добавить канал в уведомления», чтобы подписаться на новые видео и стримы."
        )
        kb = InlineKeyboardBuilder()
        kb.button(text="➕ Добавить канал в уведомления", callback_data="add_channel")
        markup = kb.as_markup()
    else:
        lines = ["🔔 **Каналы, за которыми вы следите:**\n"]
        for i, (ch_id, title) in enumerate(channels, 1):
            lines.append(f"{i}. {title}")

        kb = InlineKeyboardBuilder()
        for ch_id, title in channels:
            kb.button(text=f"❌ {title}", callback_data=f"unsub_{ch_id}")
        kb.button(text="➕ Добавить канал в уведомления", callback_data="add_channel")
        kb.adjust(1)
        text = "\n".join(lines)
        markup = kb.as_markup()

    if edit:
        await message.edit_text(text, reply_markup=markup, parse_mode="Markdown")
    else:
        await message.answer(text, reply_markup=markup, parse_mode="Markdown")


@router.callback_query(F.data == "add_channel")
async def callback_add_channel(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.set_state(AddChannel.waiting_channel_link)
    await callback.message.answer(
        "🔗 Отправьте ссылку на канал или @handle, который хотите отслеживать.",
        reply_markup=cancel_kb(),
    )


@router.message(AddChannel.waiting_channel_link, F.text)
async def process_add_channel(message: Message, state: FSMContext):
    link = message.text.strip()
    await state.clear()

    wait_msg = await message.answer("⏳ Добавляю канал...")

    async with aiohttp.ClientSession() as session:
        result = await yt.get_channel_id(session, link)
        if not result:
            await wait_msg.edit_text("❌ Не удалось распознать канал. Проверьте ссылку.")
            return

        channel_id, channel_title = result
        created = await db.add_tracked_channel(message.from_user.id, channel_id, channel_title)

        if created:
            video_ids = await yt.fetch_rss_video_ids(session, channel_id)
            await db.mark_all_videos_as_sent(channel_id, video_ids)

            await wait_msg.edit_text(
                f"✅ Канал «{channel_title}» добавлен в уведомления!\n"
                "Вы будете получать сообщения о новых видео и стримах."
            )
        else:
            await wait_msg.edit_text(
                f"ℹ️ Канал «{channel_title}» уже есть в ваших уведомлениях."
            )


# ---------- Фоновый воркер ----------

async def notification_worker():
    """
    Бесконечный цикл: каждые 90 секунд проверяет RSS-ленты всех
    отслеживаемых каналов и рассылает уведомления о новых видео/стримах.
    """
    logger.info("Фоновый воркер уведомлений запущен.")
    while True:
        try:
            channels = await db.get_all_tracked_channels()
            if channels:
                async with aiohttp.ClientSession() as session:
                    for channel_id, channel_title in channels:
                        await process_channel_updates(session, channel_id, channel_title)
        except Exception as e:
            logger.error("Ошибка в фоновом воркере: %s", e, exc_info=True)
        await asyncio.sleep(90)


async def process_channel_updates(
    session: aiohttp.ClientSession, channel_id: str, channel_title: str
):
    """Проверяет один канал и рассылает уведомления, если появились новые видео."""
    video_ids = await yt.fetch_rss_video_ids(session, channel_id)
    if not video_ids:
        return

    for video_id in video_ids:
        if await db.is_video_sent(channel_id, video_id):
            continue

        details = await yt.get_video_details(session, video_id)
        if not details:
            continue

        snippet = details.get("snippet", {})
        live_status = snippet.get("liveBroadcastContent", "none")
        title = snippet.get("title", "Без названия")

        if live_status == "upcoming":
            # Не отправляем и не помечаем — ждём, пока стрим начнётся.
            continue

        thumbnail = await get_thumbnail_url(details)
        video_url = f"https://www.youtube.com/watch?v={video_id}"

        if live_status == "live":
            caption = (
                f"🔴 **СТРИМ НАЧАЛСЯ** на канале «{channel_title}»!\n\n"
                f"🎥 {title}"
            )
            button_text = "▶️ Смотреть стрим"
        else:
            caption = (
                f"🎬 **Новое видео** на канале «{channel_title}»!\n\n"
                f"🎥 {title}"
            )
            button_text = "▶️ Смотреть видео"

        kb = InlineKeyboardBuilder()
        kb.button(text=button_text, url=video_url)

        # Рассылаем всем пользователям, подписанным на этот канал
        async with db.aiosqlite.connect(db.DB_PATH) as conn:
            async with conn.execute(
                "SELECT user_id FROM tracked_channels WHERE channel_id = ?",
                (channel_id,),
            ) as cursor:
                users = await cursor.fetchall()

        for (user_id,) in users:
            try:
                if thumbnail:
                    await bot.send_photo(
                        chat_id=user_id,
                        photo=thumbnail,
                        caption=caption,
                        reply_markup=kb.as_markup(),
                        parse_mode="Markdown",
                    )
                else:
                    await bot.send_message(
                        chat_id=user_id,
                        text=caption,
                        reply_markup=kb.as_markup(),
                        parse_mode="Markdown",
                    )
            except Exception as e:
                logger.error(
                    "Не удалось отправить уведомление пользователю %s: %s", user_id, e
                )

        await db.mark_video_as_sent(channel_id, video_id)
        logger.info(
            "Отправлено уведомление о видео %s (статус: %s) для канала %s",
            video_id,
            live_status,
            channel_title,
        )


# ---------- Веб-сервер Mini App ----------

INDEX_PATH = Path(__file__).parent / "index.html"


def api_error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message}, status=status)


def get_webapp_user_id(request: web.Request) -> int | None:
    """Проверяет подпись Telegram initData и возвращает ID пользователя."""
    try:
        data = dict(parse_qsl(request.headers.get("X-Telegram-Init-Data", "")))
        received_hash = data.pop("hash")
        check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret = hmac.new(b"WebAppData", config.BOT_TOKEN.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), received_hash.encode()):
            return None
        if time.time() - int(data["auth_date"]) > 86400:
            return None
        return int(json.loads(data["user"])["id"])
    except (KeyError, ValueError, TypeError):
        return None


@web.middleware
async def api_middleware(request: web.Request, handler):
    """Пускает в /api только из Telegram и всегда отвечает на ошибки в JSON."""
    if not request.path.startswith("/api/"):
        return await handler(request)

    user_id = get_webapp_user_id(request)
    if user_id is None:
        return api_error("Откройте приложение через Telegram-бота.", 401)
    request["user_id"] = user_id

    try:
        if request.method != "GET":
            body = await request.json()
            if not isinstance(body, dict):
                return api_error("Некорректный запрос.")
            request["body"] = body
        return await handler(request)
    except json.JSONDecodeError:
        return api_error("Некорректный запрос.")
    except web.HTTPException as e:
        return api_error(e.reason, e.status)
    except Exception as e:
        logger.error("Ошибка API %s: %s", request.path, e, exc_info=True)
        return api_error("Внутренняя ошибка сервера. Попробуйте позже.", 500)


async def web_index(request: web.Request) -> web.StreamResponse:
    if not INDEX_PATH.is_file():
        return web.Response(status=404, text="index.html не найден рядом с main.py")
    return web.FileResponse(INDEX_PATH, headers={"Cache-Control": "no-cache"})


async def api_check_sub(request: web.Request) -> web.Response:
    user_link = str(request["body"].get("user", "")).strip()
    target_link = str(request["body"].get("channel", "")).strip()
    if not user_link or not target_link:
        return api_error("Укажите оба канала.")

    async with aiohttp.ClientSession() as session:
        user_result = await yt.get_channel_id(session, user_link)
        if not user_result:
            return api_error("Не удалось определить ваш канал. Проверьте ссылку.", 404)

        target_result = await yt.get_channel_id(session, target_link)
        if not target_result:
            return api_error("Не удалось определить канал ютубера. Проверьте ссылку.", 404)

        target_channel_id, target_channel_title = target_result
        status, published_at = await yt.get_subscription_date(
            session, user_result[0], target_channel_id
        )

    if status == "forbidden":
        return api_error(
            "Список ваших подписок скрыт. Откройте его в настройках "
            "конфиденциальности YouTube и повторите проверку.",
            403,
        )
    if status == "not_found":
        return web.json_response({"subscribed": False, "channelTitle": target_channel_title})
    if status == "ok" and published_at:
        return web.json_response({
            "subscribed": True,
            "subscribedAt": published_at,
            "channelTitle": target_channel_title,
        })
    return api_error("Произошла ошибка при проверке подписки. Попробуйте позже.", 502)


def channel_to_json(channel_id: str, title: str, handle: str | None = None) -> dict:
    return {
        "id": channel_id,
        "handle": handle or channel_id,
        "title": title,
        "live": False,
        "lastSeen": "Уведомления включены",
        "notifyLive": True,
        "notifyVideo": True,
    }


async def api_get_subscriptions(request: web.Request) -> web.Response:
    channels = await db.get_user_channels(request["user_id"])
    return web.json_response([channel_to_json(ch_id, title) for ch_id, title in channels])


async def api_add_subscription(request: web.Request) -> web.Response:
    handle = str(request["body"].get("handle", "")).strip()
    if not handle:
        return api_error("Укажите канал.")

    async with aiohttp.ClientSession() as session:
        result = await yt.get_channel_id(session, handle)
        if not result:
            return api_error("Не удалось распознать канал. Проверьте ссылку.", 404)

        channel_id, channel_title = result
        created = await db.add_tracked_channel(request["user_id"], channel_id, channel_title)
        if not created:
            return api_error(f"Канал «{channel_title}» уже на радаре.", 409)

        video_ids = await yt.fetch_rss_video_ids(session, channel_id)
        await db.mark_all_videos_as_sent(channel_id, video_ids)

    return web.json_response(channel_to_json(channel_id, channel_title, handle), status=201)


async def api_delete_subscription(request: web.Request) -> web.Response:
    channel_id = str(request["body"].get("id", ""))
    if not await db.remove_tracked_channel(request["user_id"], channel_id):
        return api_error("Запись не найдена.", 404)
    return web.json_response({"ok": True})


async def api_patch_subscription(request: web.Request) -> web.Response:
    # В базе пока нет полей для тумблеров и настроек: честно сообщаем об этом,
    # и фронтенд возвращает переключатель в прежнее положение.
    return api_error("Эта настройка пока не поддерживается.", 501)


async def start_web_server() -> web.AppRunner:
    app = web.Application(middlewares=[api_middleware])
    app.router.add_get("/", web_index)
    app.router.add_get("/index.html", web_index)
    app.router.add_post("/api/check-sub", api_check_sub)
    app.router.add_get("/api/subscriptions", api_get_subscriptions)
    app.router.add_post("/api/subscriptions", api_add_subscription)
    app.router.add_delete("/api/subscriptions", api_delete_subscription)
    app.router.add_patch("/api/subscriptions", api_patch_subscription)

    port = int(os.getenv("PORT", os.getenv("SERVER_PORT", 8080)))
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
    except Exception:
        await runner.cleanup()
        raise
    logger.info("Веб-сервер Mini App запущен на порту %s", port)
    return runner


# ---------- Запуск ----------

async def main():
    await db.init_db()
    asyncio.create_task(notification_worker())
    runner = await start_web_server()
    try:
        logger.info("Бот запускается...")
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())