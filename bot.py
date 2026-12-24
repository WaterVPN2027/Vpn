import asyncio
import html
import logging
import os
import sqlite3
from datetime import datetime, timedelta

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

# ================= НАСТРОЙКИ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "9100594689:AAHXGB4XlFwRbt7Wh_dZ9syqbuibLCgMElY")
ADMIN_ID = int(os.getenv("ADMIN_ID", "9278527847"))

STARS_PRICE = 100
RUB_PRICE = 99
CARD_NUMBER = "2200 2492 0943 9287"  # Заглушка
PROMO_CODE = "water100%admin"
SUB_DAYS = 30
# =============================================

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()


# --- БАЗА ДАННЫХ (SQLite) ---
def init_db():
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            sub_until TEXT,
            used_promo INTEGER DEFAULT 0,
            selected_server TEXT DEFAULT 'nl'
        )
    """)
    conn.commit()
    conn.close()


def get_user(user_id: int):
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT user_id, username, sub_until, used_promo, selected_server FROM users WHERE user_id = ?",
        (user_id,),
    )
    row = cur.fetchone()
    conn.close()
    return row


def upsert_user(user_id: int, username: str):
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO users (user_id, username) VALUES (?, ?)",
        (user_id, username),
    )
    cur.execute(
        "UPDATE users SET username = ? WHERE user_id = ?",
        (username, user_id),
    )
    conn.commit()
    conn.close()


def extend_subscription(user_id: int, days: int):
    upsert_user(user_id, "User")
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute("SELECT sub_until FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    now = datetime.now()
    if row and row[0]:
        current_until = datetime.fromisoformat(row[0])
        base_date = current_until if current_until > now else now
    else:
        base_date = now
    new_until = base_date + timedelta(days=days)
    cur.execute(
        "UPDATE users SET sub_until = ? WHERE user_id = ?",
        (new_until.isoformat(), user_id),
    )
    conn.commit()
    conn.close()
    return new_until


def revoke_subscription(user_id: int):
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute("UPDATE users SET sub_until = NULL WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def set_selected_server(user_id: int, server_key: str):
    upsert_user(user_id, "User")
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute(
        "UPDATE users SET selected_server = ? WHERE user_id = ?",
        (server_key, user_id),
    )
    conn.commit()
    conn.close()


def mark_promo_used(user_id: int):
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute("UPDATE users SET used_promo = 1 WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def get_stats():
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM users")
    total_users = cur.fetchone()[0]
    cur.execute("SELECT sub_until FROM users WHERE sub_until IS NOT NULL")
    rows = cur.fetchall()
    conn.close()
    now = datetime.now()
    active_subs = sum(
        1 for (until_str,) in rows if until_str and datetime.fromisoformat(until_str) > now
    )
    return total_users, active_subs


def get_all_user_ids():
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute("SELECT user_id FROM users")
    ids = [row[0] for row in cur.fetchall()]
    conn.close()
    return ids


def has_active_sub(user_row) -> tuple[bool, str]:
    if user_row and user_row[2]:
        until = datetime.fromisoformat(user_row[2])
        if until > datetime.now():
            return True, f"✅ Активна до {until.strftime('%d.%m.%Y %H:%M')}"
    return False, "❌ Не активна"


# --- ВСПОМОГАТЕЛЬНАЯ ФУНКЦИЯ УДАЛЕНИЯ СООБЩЕНИЯ ---
async def replace_msg(callback: CallbackQuery, text: str, reply_markup=None, parse_mode="HTML"):
    """Удаляет предыдущее сообщение и отправляет новое, чтобы не засорять чат."""
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.message.answer(text, parse_mode=parse_mode, reply_markup=reply_markup)


SERVER_NAMES = {
    "nl": "🇳🇱 Нидерланды",
    "yt": "📺 YouTube (до 10 Гбит/с)",
    "ny2027": "🎄 С Новым 2027! (витрина)",
}

SERVER_INFO = {
    "nl": (
        "🇳🇱 <b>Нидерланды</b>\n"
        "Универсальный сервер для повседневного использования: YouTube, Instagram, Telegram, "
        "низкая задержка из России."
    ),
    "yt": (
        "📺 <b>YouTube</b>\n"
        "Оптимизирован под видеотрафик и стриминг: 4K без буферизации, стабильная скорость вечером. "
        "Скорость до 10 Гбит/с."
    ),
    "ny2027": (
        "🎄 <b>С Новым 2027!</b>\n"
        "Праздничный сервер-заглушка, рекламная витрина. Подключение пока недоступно."
    ),
}


# --- СОСТОЯНИЯ (FSM) ---
class BotStates(StatesGroup):
    waiting_for_promo = State()
    waiting_for_receipt = State()
    waiting_for_support_msg = State()
    admin_replying = State()
    admin_grant_sub = State()
    admin_revoke_sub = State()
    admin_broadcast = State()


# --- КЛАВИАТУРЫ ---
def main_menu_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📊 Статус и подписка", callback_data="sub_manage")],
            [InlineKeyboardButton(text="🌐 3 сервера в подписке (инфо)", callback_data="servers_menu")],
            [
                InlineKeyboardButton(text=f"💳 Купить ({RUB_PRICE} ₽ / {STARS_PRICE} ⭐)", callback_data="pay_menu"),
                InlineKeyboardButton(text="🎟 Промокод", callback_data="enter_promo"),
            ],
            [
                InlineKeyboardButton(text="ℹ️ О WaterVPN", callback_data="about"),
                InlineKeyboardButton(text="🆘 Поддержка", callback_data="support"),
            ],
        ]
    )


def pay_menu_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"💳 Перевод на карту ({RUB_PRICE} ₽)", callback_data="pay_card")],
            [InlineKeyboardButton(text=f"⭐ Telegram Stars ({STARS_PRICE} ⭐)", callback_data="buy_stars")],
            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_main")],
        ]
    )


def sub_manage_kb(is_active: bool):
    rows = []
    if is_active:
        rows.append([InlineKeyboardButton(text="🔗 Получить ссылку", callback_data="get_link")])
        rows.append([InlineKeyboardButton(text="➕ Продлить подписку", callback_data="pay_menu")])
    else:
        rows.append([InlineKeyboardButton(text="💳 Оформить подписку", callback_data="pay_menu")])
        rows.append([InlineKeyboardButton(text="🎟 Ввести промокод", callback_data="enter_promo")])
    rows.append([InlineKeyboardButton(text="🌐 Выбрать сервер (3 в подписке)", callback_data="servers_menu")])
    rows.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def servers_kb(current_server: str):
    def label(key: str, title: str) -> str:
        prefix = "✅ " if current_server == key else ""
        return f"{prefix}{title}"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label("nl", "🇳🇱 Нидерланды"), callback_data="srv_nl")],
            [InlineKeyboardButton(text=label("yt", "📺 YouTube"), callback_data="srv_yt")],
            [InlineKeyboardButton(text=label("ny2027", "🎄 С Новым 2027!"), callback_data="srv_ny2027")],
            [InlineKeyboardButton(text="🔗 Получить ссылку", callback_data="get_link")],
            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_main")],
        ]
    )


def back_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_main")]
        ]
    )


def admin_menu_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📈 Статистика", callback_data="adm_stats")],
            [InlineKeyboardButton(text="➕ Выдать подписку (+30 дн.)", callback_data="adm_grant")],
            [InlineKeyboardButton(text="🗑 Снять подписку", callback_data="adm_revoke")],
            [InlineKeyboardButton(text="📢 Рассылка всем", callback_data="adm_broadcast")],
            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_main")],
        ]
    )


def admin_back_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🛠 В админ-меню", callback_data="adm_menu")]
        ]
    )


# --- ОБРАБОТЧИКИ ПОЛЬЗОВАТЕЛЯ ---
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    upsert_user(message.from_user.id, message.from_user.username or "NoUsername")
    await message.answer(
        f"Привет, {html.escape(message.from_user.first_name)}! Это <b>WaterVPN</b> — "
        f"стабильный доступ к интернету на протоколе <b>VLESS + Reality</b>.\n\n"
        f"В подписку входят сразу <b>3 сервера</b> — переключаться можно в боте. Выбери раздел:",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )


@router.callback_query(F.data == "back_main")
async def cb_back_main(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await replace_msg(
        callback,
        "<b>WaterVPN</b> — главное меню. Выбери нужный раздел:",
        reply_markup=main_menu_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "sub_manage")
async def cb_sub_manage(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    active, sub_status = has_active_sub(user)
    srv_key = user[4] if user and user[4] else "nl"
    srv_title = SERVER_NAMES.get(srv_key, SERVER_NAMES["nl"])

    text = (
        f"📊 <b>Статус и управление подпиской</b>\n\n"
        f"🆔 ID: <code>{callback.from_user.id}</code>\n"
        f"📅 Статус: {sub_status}\n"
        f"🌐 В подписке: 3 сервера (выбран: {srv_title})\n"
        f"📱 Лимит: до 3 устройств на одну подписку"
    )
    await replace_msg(callback, text, reply_markup=sub_manage_kb(active))
    await callback.answer()


@router.callback_query(F.data == "servers_menu")
async def cb_servers_menu(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    current = user[4] if user and user[4] else "nl"
    text = (
        "🌐 <b>3 сервера в одной подписке (информация)</b>\n\n"
        "Все сервера входят в единую подписку — покупать их по отдельности не нужно. "
        "Нажми на кнопку сервера ниже, чтобы выбрать его и посмотреть описание:\n\n"
        "• <b>Нидерланды</b> — универсальный сервер для повседневного использования "
        "(YouTube, Instagram, Telegram), низкая задержка из России.\n"
        "• <b>YouTube</b> — оптимизирован под видеотрафик и стриминг: 4K без буферизации, "
        "стабильная скорость вечером, скорость до 10 Гбит/с.\n"
        "• <b>С Новым 2027!</b> — праздничный сервер-заглушка, рекламная витрина. "
        "Подключение пока недоступно."
    )
    await replace_msg(callback, text, reply_markup=servers_kb(current))
    await callback.answer()


@router.callback_query(F.data.startswith("srv_"))
async def cb_select_server(callback: CallbackQuery):
    srv_key = callback.data.removeprefix("srv_")
    if srv_key not in SERVER_NAMES:
        await callback.answer()
        return

    set_selected_server(callback.from_user.id, srv_key)
    info_block = SERVER_INFO.get(srv_key, "")

    text = (
        f"🌐 <b>Активный сервер в подписке:</b> {SERVER_NAMES[srv_key]}\n"
        f"<i>Все 3 сервера доступны в рамках одной подписки.</i>\n\n"
        f"{info_block}"
    )
    await replace_msg(callback, text, reply_markup=servers_kb(srv_key))
    await callback.answer("Сервер выбран")


@router.callback_query(F.data == "get_link")
async def cb_get_link(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    active, sub_status = has_active_sub(user)
    srv_key = user[4] if user and user[4] else "nl"
    srv_title = SERVER_NAMES.get(srv_key, SERVER_NAMES["nl"])

    if not active:
        await replace_msg(
            callback,
            f"🔒 <b>Подписка не активна</b> ({sub_status})\n\n"
            "Оформи подписку или активируй промокод, чтобы открыть доступ к серверам.",
            reply_markup=sub_manage_kb(False),
        )
        await callback.answer()
        return

    if srv_key == "ny2027":
        await replace_msg(
            callback,
            "🎄 <b>С Новым 2027!</b>\n\n"
            "Праздничный сервер-заглушка, рекламная витрина. Подключение пока недоступно — "
            "выбери Нидерланды или YouTube.",
            reply_markup=servers_kb(srv_key),
        )
        await callback.answer()
        return

    await replace_msg(
        callback,
        f"🔗 <b>Выдача конфигурации</b>\n\n"
        f"Выбранный сервер: {srv_title} (всего 3 сервера в подписке)\n"
        f"Протокол: VLESS + Reality\n\n"
        f"Ссылка пока не реализуется — автоматическую выдачу через VPS подключим позже.",
        reply_markup=sub_manage_kb(True),
    )
    await callback.answer()


@router.callback_query(F.data == "about")
async def cb_about(callback: CallbackQuery):
    text = (
        "<b>WaterVPN — VPN для обхода блокировок</b>\n\n"
        "WaterVPN — это подписка на стабильный доступ к интернету без ограничений. "
        "Мы используем протокол <b>VLESS + Reality</b>: трафик маскируется под обычный "
        "HTTPS-запрос к легитимному сайту, поэтому DPI не видит сигнатур VPN и не блокирует соединение.\n\n"
        "<b>Особенности:</b>\n"
        "• Маскировка VLESS + Reality — трафик неотличим от обычного HTTPS.\n"
        "• Серверы в Нидерландах — низкая задержка, стабильный доступ к YouTube и Gemini.\n"
        "• Скорость до 10 Гбит/с — без буферизации и лагов.\n"
        "• Без логов — не храним историю посещений и не передаём данные третьим лицам.\n"
        "• До 3 устройств на одну подписку.\n"
        "• Замена IP при блокировке — оперативно меняем IP и выдаём новую конфигурацию.\n\n"
        f"<b>Цена:</b> {RUB_PRICE} ₽ или {STARS_PRICE} ⭐ в месяц. "
        "Один аккаунт — три сервера, переключение в боте."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()


# --- МЕНЮ ВЫБОРА ОПЛАТЫ ---
@router.callback_query(F.data == "pay_menu")
async def cb_pay_menu(callback: CallbackQuery):
    await replace_msg(
        callback,
        "💳 <b>Оплата подписки WaterVPN (30 дней)</b>\n\n"
        "В подписку входят сразу 3 сервера. Выбери удобный способ оплаты:",
        reply_markup=pay_menu_kb(),
    )
    await callback.answer()


# --- ОПЛАТА НА КАРТУ ПО СКРИНУ ---
@router.callback_query(F.data == "pay_card")
async def cb_pay_card(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.waiting_for_receipt)
    text = (
        f"💳 <b>Оплата переводом на карту</b>\n\n"
        f"Сумма: <b>{RUB_PRICE} ₽</b>\n"
        f"Номер карты (нажми, чтобы скопировать):\n"
        f"<code>{CARD_NUMBER}</code>\n\n"
        "📸 После перевода <b>отправь скриншот чека</b> прямо в этот чат. "
        "Администратор проверит оплату и активирует подписку."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()


@router.message(BotStates.waiting_for_receipt, F.photo)
async def process_receipt_photo(message: Message, state: FSMContext):
    await state.clear()
    photo_id = message.photo[-1].file_id
    username = html.escape(message.from_user.username or "NoUsername")
    user_id = message.from_user.id

    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Одобрить (+30 дн.)", callback_data=f"pay_ok_{user_id}"),
                InlineKeyboardButton(text="❌ Отклонить", callback_data=f"pay_no_{user_id}"),
            ]
        ]
    )

    await bot.send_photo(
        ADMIN_ID,
        photo=photo_id,
        caption=(
            f"🧾 <b>Новый чек на проверку!</b>\n\n"
            f"Пользователь: @{username}\n"
            f"ID: <code>{user_id}</code>\n"
            f"Сумма: {RUB_PRICE} ₽"
        ),
        parse_mode="HTML",
        reply_markup=admin_kb,
    )
    await message.answer(
        "✅ Скриншот отправлен администратору на проверку! Как только оплата подтвердится, бот пришлёт уведомление.",
        reply_markup=main_menu_kb(),
    )


@router.message(BotStates.waiting_for_receipt)
async def process_receipt_not_photo(message: Message):
    await message.answer(
        "⚠️ Пожалуйста, отправь именно <b>фото/скриншот</b> чека об оплате или вернись в меню.",
        parse_mode="HTML",
        reply_markup=back_kb(),
    )


# --- ОДОБРЕНИЕ / ОТКЛОНЕНИЕ ОПЛАТЫ АДМИНОМ ---
@router.callback_query(F.data.startswith("pay_ok_"))
async def cb_pay_approve(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer()
        return

    target_id = int(callback.data.removeprefix("pay_ok_"))
    new_until = extend_subscription(target_id, SUB_DAYS)
    await callback.message.edit_caption(
        caption=(callback.message.caption or "") + f"\n\n✅ <b>ОДОБРЕНО</b> (до {new_until.strftime('%d.%m.%Y %H:%M')})",
        parse_mode="HTML",
    )
    try:
        await bot.send_message(
            target_id,
            f"🎉 <b>Оплата подтверждена!</b>\n"
            f"Твоя подписка WaterVPN (3 сервера) активна до: <b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>\n\n"
            f"Ссылка пока не реализуется — автоматическую выдачу через VPS подключим позже.",
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
    except Exception:
        pass
    await callback.answer("Оплата одобрена")


@router.callback_query(F.data.startswith("pay_no_"))
async def cb_pay_reject(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer()
        return

    target_id = int(callback.data.removeprefix("pay_no_"))
    await callback.message.edit_caption(
        caption=(callback.message.caption or "") + "\n\n❌ <b>ОТКЛОНЕНО</b>",
        parse_mode="HTML",
    )
    try:
        await bot.send_message(
            target_id,
            "❌ <b>Оплата не подтверждена</b>\n\n"
            "Администратор отклонил чек. Если произошла ошибка — напиши в поддержку.",
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
    except Exception:
        pass
    await callback.answer("Оплата отклонена")


# --- ОПЛАТА TELEGRAM STARS ---
@router.callback_query(F.data == "buy_stars")
async def cb_buy_stars(callback: CallbackQuery):
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer()
    prices = [LabeledPrice(label="Подписка WaterVPN (30 дней)", amount=STARS_PRICE)]
    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title="Подписка WaterVPN на 1 месяц",
        description="Доступ ко всем 3 серверам WaterVPN (VLESS + Reality) на 30 дней, до 3 устройств.",
        payload="sub_30_days",
        currency="XTR",
        prices=prices,
    )


@router.pre_checkout_query()
async def process_pre_checkout(pre_checkout_query: PreCheckoutQue
