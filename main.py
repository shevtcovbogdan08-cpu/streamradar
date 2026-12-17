import asyncio
import logging
from datetime import datetime, timezone

import aiohttp
from dateutil.relativedelta import relativedelta

from aiogram import Bot, Dispatcher, F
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
import twitch as tw

logger = logging.getLogger(__name__)

bot = Bot(token=config.BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)


# ---------- Клавиатуры ----------

def main_menu_kb() -> ReplyKeyboardMarkup:
    builder = ReplyKeyboardBuilder()
    builder.add(KeyboardButton(text="📅 Стаж подписки (YouTube / Twitch)"))
    builder.add(KeyboardButton(text="🔔 Мои уведомления"))
    builder.adjust(1)
    return builder.as_markup(resize_keyboard=True)


def cancel_kb() -> ReplyKeyboardMarkup:
    builder = ReplyKeyboardBuilder()
    builder.add(KeyboardButton(text="Отмена"))
    return builder.as_markup(resize_keyboard=True)


def platform_kb(action: str) -> InlineKeyboardMarkup:
    """Клавиатура выбора платформы. action: 'check' или 'add'."""
    builder = InlineKeyboardBuilder()
    builder.button(text="📺 YouTube", callback_data=f"platform_{action}_youtube")
    builder.button(text="🟣 Twitch", callback_data=f"platform_{action}_twitch")
    builder.adjust(2)
    return builder.as_markup()


# ---------- FSM ----------

class SubscriptionCheck(StatesGroup):
    choosing_platform = State()
    waiting_user_channel = State()
    waiting_target_channel = State()


class TwitchCheck(StatesGroup):
    waiting_auth_url = State()
    waiting_target_channel = State()


class AddChannel(StatesGroup):
    choosing_platform = State()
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
    """Возвращает URL превью максимального доступного качества (YouTube)."""
    thumbnails = video_details.get("snippet", {}).get("thumbnails", {})
    for key in ("maxres", "standard", "high", "medium", "default"):
        if key in thumbnails and thumbnails[key].get("url"):
            return thumbnails[key]["url"]
    return None


# ---------- Хэндлеры: общие ----------

@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "👋 Привет! Я помогу узнать стаж подписки на YouTube-канал или Twitch-канал, "
        "а также буду присылать уведомления о новых видео и стримах.\n\n"
        "Выберите действие в меню ниже 👇",
        reply_markup=main_menu_kb(),
    )


@router.message(F.text == "Отмена")
async def cancel_handler(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено. Возвращаюсь в меню.", reply_markup=main_menu_kb())


# ---------- Хэндлеры: проверка стажа ----------

@router.message(F.text == "📅 Стаж подписки (YouTube / Twitch)")
async def start_subscription_check(message: Message, state: FSMContext):
    await state.set_state(SubscriptionCheck.choosing_platform)
    await message.answer(
        "Выберите платформу, для которой хотите проверить стаж подписки:",
        reply_markup=platform_kb("check"),
    )


@router.callback_query(F.data.startswith("platform_check_"))
async def platform_check_chosen(callback: CallbackQuery, state: FSMContext):
    platform = callback.data.split("_")[-1]
    await callback.answer()

    if platform == "youtube":
        await state.set_state(SubscriptionCheck.waiting_user_channel)
        await callback.message.edit_text(
            "🔗 Отправьте ссылку на **ваш** YouTube-канал.\n\n"
            "Подойдёт ссылка вида `https://www.youtube.com/@ваш_ник` или просто `@ваш_ник`.\n\n"
            "⚠️ Важно: в настройках приватности YouTube список ваших подписок должен быть **открыт**, "
            "иначе API не сможет его прочитать.",
            reply_markup=None,
            parse_mode="Markdown",
        )
        await callback.message.answer("Или нажмите «Отмена», чтобы вернуться.", reply_markup=cancel_kb())
    else:
        # Twitch: отправляем ссылку авторизации
        auth_url = tw.build_auth_url()
        await state.set_state(TwitchCheck.waiting_auth_url)
        text = (
            "🔑 Для проверки стажа фоллоу на Twitch нужно авторизоваться.\n\n"
            "1. Нажмите кнопку ниже и перейдите по ссылке.\n"
            "2. Нажмите «Разрешить» (Authorize).\n"
            "3. Откроется пустая страница `localhost` — **скопируйте всю ссылку из адресной строки браузера**.\n"
            "4. Отправьте скопированную ссылку сюда в чат."
        )
        kb = InlineKeyboardBuilder()
        kb.button(text="🔑 Авторизоваться в Twitch", url=auth_url)
        await callback.message.edit_text(
            text, reply_markup=kb.as_markup(), parse_mode="Markdown"
        )
        await callback.message.answer("Или нажмите «Отмена», чтобы вернуться.", reply_markup=cancel_kb())


# ---------- YouTube: проверка стажа (существующий функционал) ----------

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
                callback_data=f"sub_youtube_{target_channel_id}",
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
                callback_data=f"sub_youtube_{target_channel_id}",
            )
            await wait_msg.edit_text(
                text, reply_markup=kb.as_markup(), parse_mode="Markdown"
            )

        else:
            await wait_msg.edit_text(
                "⚠️ Произошла ошибка при проверке подписки. Попробуйте позже."
            )


# ---------- Twitch: проверка стажа фоллоу ----------

@router.message(TwitchCheck.waiting_auth_url, F.text)
async def process_twitch_auth_url(message: Message, state: FSMContext):
    url = message.text.strip()
    token = tw.parse_access_token_from_url(url)
    if not token:
        await message.answer(
            "❌ Не удалось найти `access_token` в ссылке. "
            "Убедитесь, что вы скопировали **всю** ссылку из адресной строки после редиректа.",
            parse_mode="Markdown",
        )
        return

    wait_msg = await message.answer("⏳ Проверяю токен Twitch...")

    async with aiohttp.ClientSession() as session:
        user_info = await tw.get_user_by_token(session, token)
    if not user_info:
        await wait_msg.edit_text(
            "❌ Не удалось получить информацию о пользователе Twitch. "
            "Попробуйте авторизоваться заново."
        )
        return

    twitch_user_id, twitch_login = user_info
    await db.save_twitch_token(message.from_user.id, token, twitch_user_id)
    await state.update_data(twitch_access_token=token, twitch_user_id=twitch_user_id)
    await state.set_state(TwitchCheck.waiting_target_channel)

    await wait_msg.edit_text(
        f"✅ Авторизация успешна! Ваш Twitch-аккаунт: **{twitch_login}**.\n\n"
        "Теперь отправьте ник или ссылку на стримера, фоллоу на которого нужно проверить.",
        parse_mode="Markdown",
    )
    await message.answer("Или нажмите «Отмена», чтобы вернуться.", reply_markup=cancel_kb())


@router.message(TwitchCheck.waiting_target_channel, F.text)
async def process_twitch_target(message: Message, state: FSMContext):
    data = await state.get_data()
    token = data.get("twitch_access_token")
    user_id = data.get("twitch_user_id")
    target_input = message.text.strip()
    await state.clear()

    if not token or not user_id:
        await message.answer("❌ Данные авторизации потеряны. Начните проверку заново.")
        return

    wait_msg = await message.answer("⏳ Проверяю фоллоу на Twitch...")

    async with aiohttp.ClientSession() as session:
        target = await tw.get_user_by_login(session, target_input)
        if not target:
            await wait_msg.edit_text(
                "❌ Не удалось найти стримера на Twitch. Проверьте ник или ссылку."
            )
            return

        broadcaster_id, broadcaster_name = target
        followed_at = await tw.get_followed_at(session, token, user_id, broadcaster_id)

        if not followed_at:
            text = (
                f"😕 Вы **не фоллоуите** стримера **{broadcaster_name}** (или недавно отписались).\n\n"
                "Но вы всё равно можете включить уведомления о начале стримов — нажмите кнопку ниже."
            )
            kb = InlineKeyboardBuilder()
            kb.button(
                text="🔔 Уведомлять о стримах на Twitch",
                callback_data=f"sub_twitch_{broadcaster_id}",
            )
            await wait_msg.edit_text(
                text, reply_markup=kb.as_markup(), parse_mode="Markdown"
            )
            return

        age = format_subscription_age(followed_at)
        sub_date = datetime.fromisoformat(followed_at.replace("Z", "+00:00")).strftime(
            "%d.%m.%Y"
        )
        text = (
            f"✅ Вы фоллоуите стримера **{broadcaster_name}** на Twitch.\n\n"
            f"📅 Дата фоллоу: {sub_date}\n"
            f"⏳ Стаж: **{age}**\n\n"
            "Хотите получать уведомления о начале стримов?"
        )
        kb = InlineKeyboardBuilder()
        kb.button(
            text="🔔 Уведомлять о стримах на Twitch",
            callback_data=f"sub_twitch_{broadcaster_id}",
        )
        await wait_msg.edit_text(
            text, reply_markup=kb.as_markup(), parse_mode="Markdown"
        )


# ---------- Inline-подписка на уведомления (YouTube + Twitch) ----------

@router.callback_query(F.data.startswith("sub_youtube_"))
async def callback_subscribe_youtube(callback: CallbackQuery):
    channel_id = callback.data[len("sub_youtube_") :]

    async with aiohttp.ClientSession() as session:
        result = await yt.get_channel_id(session, channel_id)
    if not result:
        await callback.answer("Не удалось получить информацию о канале.", show_alert=True)
        return

    _, channel_title = result
    created = await db.add_tracked_channel(
        callback.from_user.id, channel_id, channel_title, platform="youtube"
    )

    if created:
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


@router.callback_query(F.data.startswith("sub_twitch_"))
async def callback_subscribe_twitch(callback: CallbackQuery):
    channel_id = callback.data[len("sub_twitch_") :]

    async with aiohttp.ClientSession() as session:
        # Получаем display_name через Helix
        status, data = await tw._helix_get(session, "/users", {"id": channel_id})
        if status == 200 and data.get("data"):
            channel_title = data["data"][0]["display_name"]
        else:
            channel_title = channel_id

        created = await db.add_tracked_channel(
            callback.from_user.id, channel_id, channel_title, platform="twitch"
        )

        if created:
            # Проверяем, не идёт ли стрим прямо сейчас, чтобы не отправить уведомление
            streams = await tw.get_streams(session, [channel_id])
            is_live = 1 if channel_id in streams else 0
            await db.update_is_live(channel_id, is_live, platform="twitch")

            await callback.answer(f"✅ Уведомления о стримах «{channel_title}» включены!")
            await callback.message.edit_text(
                callback.message.text + "\n\n✅ Уведомления включены.",
                reply_markup=None,
            )
        else:
            await callback.answer("Вы уже подписаны на уведомления этого канала.", show_alert=True)


@router.callback_query(F.data.startswith("unsub_"))
async def callback_unsubscribe(callback: CallbackQuery):
    # Формат: unsub_{platform}_{channel_id}
    parts = callback.data.split("_", 2)
    if len(parts) < 3:
        await callback.answer("Некорректные данные.", show_alert=True)
        return
    platform = parts[1]
    channel_id = parts[2]

    removed = await db.remove_tracked_channel(
        callback.from_user.id, channel_id, platform=platform
    )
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
        kb = InlineKeyboardBuilder()
        for i, (ch_id, title, platform) in enumerate(channels, 1):
            icon = "📺" if platform == "youtube" else "🟣"
            lines.append(f"{i}. {icon} {title}")
            kb.button(text=f"❌ {title} ({platform})", callback_data=f"unsub_{platform}_{ch_id}")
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
    await state.set_state(AddChannel.choosing_platform)
    await callback.message.answer(
        "Выберите платформу канала, который хотите добавить в уведомления:",
        reply_markup=platform_kb("add"),
    )


@router.callback_query(F.data.startswith("platform_add_"))
async def platform_add_chosen(callback: CallbackQuery, state: FSMContext):
    platform = callback.data.split("_")[-1]
    await callback.answer()
    await state.set_state(AddChannel.waiting_channel_link)
    await state.update_data(platform=platform)

    if platform == "youtube":
        prompt = "🔗 Отправьте ссылку на YouTube-канал или @handle."
    else:
        prompt = "🔗 Отправьте ник или ссылку на Twitch-канал (например, `https://twitch.tv/username`)."

    await callback.message.edit_text(prompt, parse_mode="Markdown")
    await callback.message.answer("Или нажмите «Отмена», чтобы вернуться.", reply_markup=cancel_kb())


@router.message(AddChannel.waiting_channel_link, F.text)
async def process_add_channel(message: Message, state: FSMContext):
    data = await state.get_data()
    platform = data.get("platform", "youtube")
    link = message.text.strip()
    await state.clear()

    wait_msg = await message.answer("⏳ Добавляю канал...")

    async with aiohttp.ClientSession() as session:
        if platform == "youtube":
            result = await yt.get_channel_id(session, link)
            if not result:
                await wait_msg.edit_text("❌ Не удалось распознать YouTube-канал. Проверьте ссылку.")
                return
            channel_id, channel_title = result
            created = await db.add_tracked_channel(
                message.from_user.id, channel_id, channel_title, platform="youtube"
            )
            if created:
                video_ids = await yt.fetch_rss_video_ids(session, channel_id)
                await db.mark_all_videos_as_sent(channel_id, video_ids)
                await wait_msg.edit_text(
                    f"✅ YouTube-канал «{channel_title}» добавлен в уведомления!\n"
                    "Вы будете получать сообщения о новых видео и стримах."
                )
            else:
                await wait_msg.edit_text(
                    f"ℹ️ YouTube-канал «{channel_title}» уже есть в ваших уведомлениях."
                )

        else:  # Twitch
            result = await tw.get_user_by_login(session, link)
            if not result:
                await wait_msg.edit_text("❌ Не удалось найти Twitch-канал. Проверьте ник или ссылку.")
                return
            channel_id, channel_title = result
            created = await db.add_tracked_channel(
                message.from_user.id, channel_id, channel_title, platform="twitch"
            )
            if created:
                streams = await tw.get_streams(session, [channel_id])
                is_live = 1 if channel_id in streams else 0
                await db.update_is_live(channel_id, is_live, platform="twitch")
                await wait_msg.edit_text(
                    f"✅ Twitch-канал «{channel_title}» добавлен в уведомления!\n"
                    "Вы будете получать сообщения о начале стримов."
                )
            else:
                await wait_msg.edit_text(
                    f"ℹ️ Twitch-канал «{channel_title}» уже есть в ваших уведомлениях."
                )


# ---------- Фоновый воркер: YouTube ----------

async def youtube_worker():
    """Бесконечный цикл проверки RSS-лент YouTube-каналов."""
    logger.info("Фоновый воркер YouTube запущен.")
    while True:
        try:
            channels = await db.get_all_tracked_channels(platform="youtube")
            if channels:
                async with aiohttp.ClientSession() as session:
                    for channel_id, channel_title in channels:
                        await process_youtube_channel_updates(
                            session, channel_id, channel_title
                        )
        except Exception as e:
            logger.error("Ошибка в YouTube-воркере: %s", e, exc_info=True)
        await asyncio.sleep(90)


async def process_youtube_channel_updates(
    session: aiohttp.ClientSession, channel_id: str, channel_title: str
):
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

        async with db.aiosqlite.connect(db.DB_PATH) as conn:
            async with conn.execute(
                "SELECT user_id FROM tracked_channels WHERE channel_id = ? AND platform = 'youtube'",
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
                    "Не удалось отправить YouTube-уведомление пользователю %s: %s",
                    user_id,
                    e,
                )

        await db.mark_video_as_sent(channel_id, video_id)
        logger.info(
            "YouTube: отправлено уведомление о видео %s (статус: %s) для канала %s",
            video_id,
            live_status,
            channel_title,
        )


# ---------- Фоновый воркер: Twitch ----------

async def twitch_worker():
    """Бесконечный цикл пакетной проверки Twitch-стримов."""
    logger.info("Фоновый воркер Twitch запущен.")
    while True:
        try:
            channels = await db.get_all_tracked_channels(platform="twitch")
            if channels:
                async with aiohttp.ClientSession() as session:
                    await process_twitch_updates(session, channels)
        except Exception as e:
            logger.error("Ошибка в Twitch-воркере: %s", e, exc_info=True)
        await asyncio.sleep(70)


async def process_twitch_updates(
    session: aiohttp.ClientSession, channels: list[tuple[str, str]]
):
    """Пакетно проверяет все Twitch-каналы и рассылает уведомления о начале стримов."""
    channel_map = {cid: title for cid, title in channels}
    channel_ids = list(channel_map.keys())

    # Helix позволяет до 100 user_id за раз
    for i in range(0, len(channel_ids), 100):
        batch = channel_ids[i : i + 100]
        streams = await tw.get_streams(session, batch)

        for channel_id in batch:
            title = channel_map[channel_id]
            prev_live = await db.get_is_live(channel_id, platform="twitch")
            current_live = 1 if channel_id in streams else 0

            if current_live == 1 and prev_live == 0:
                # Переход из офлайна в онлайн — отправляем уведомление
                stream = streams[channel_id]
                game_name = stream.get("game_name") or "Без категории"
                stream_title = stream.get("title") or "Без названия"
                thumbnail = (
                    stream.get("thumbnail_url", "").replace("{width}x{height}", "1280x720")
                )
                stream_url = f"https://twitch.tv/{stream.get('user_login', channel_id)}"

                caption = (
                    f"🟣 **СТРИМ НАЧАЛСЯ** на Twitch у **{title}**!\n\n"
                    f"🎮 Категория: {game_name}\n"
                    f"📝 {stream_title}"
                )
                kb = InlineKeyboardBuilder()
                kb.button(text="▶️ Смотреть на Twitch", url=stream_url)

                async with db.aiosqlite.connect(db.DB_PATH) as conn:
                    async with conn.execute(
                        "SELECT user_id FROM tracked_channels WHERE channel_id = ? AND platform = 'twitch'",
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
                            "Не удалось отправить Twitch-уведомление пользователю %s: %s",
                            user_id,
                            e,
                        )

                logger.info(
                    "Twitch: отправлено уведомление о стриме %s (%s)", channel_id, title
                )

            if current_live != prev_live:
                await db.update_is_live(channel_id, current_live, platform="twitch")


# ---------- Запуск ----------

async def main():
    await db.init_db()
    asyncio.create_task(youtube_worker())
    asyncio.create_task(twitch_worker())
    logger.info("Бот запускается...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())