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


SERVER_NAMES = {
    "nl": "🇳🇱 Нидерланды",
    "yt": "📺 YouTube (до 10 Гбит/с)",
    "ny2027": "🎄 С Новым 2027! (витрина)",
}


# --- СОСТОЯНИЯ (FSM) ---
class BotStates(StatesGroup):
    waiting_for_promo = State()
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
            [InlineKeyboardButton(text="🌐 Серверы и подключение", callback_data="servers_menu")],
            [
                InlineKeyboardButton(text="💳 Купить (100 ⭐)", callback_data="buy_sub"),
                InlineKeyboardButton(text="🎟 Промокод", callback_data="enter_promo"),
            ],
            [
                InlineKeyboardButton(text="ℹ️ О WaterVPN", callback_data="about"),
                InlineKeyboardButton(text="🆘 Поддержка", callback_data="support"),
            ],
        ]
    )


def sub_manage_kb(is_active: bool):
    rows = []
    if is_active:
        rows.append([InlineKeyboardButton(text="🔗 Получить ссылку", callback_data="get_link")])
        rows.append([InlineKeyboardButton(text="➕ Продлить подписку", callback_data="buy_sub")])
    else:
        rows.append([InlineKeyboardButton(text="💳 Оформить подписку", callback_data="buy_sub")])
        rows.append([InlineKeyboardButton(text="🎟 Ввести промокод", callback_data="enter_promo")])
    rows.append([InlineKeyboardButton(text="🌐 Выбрать сервер", callback_data="servers_menu")])
    rows.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def servers_kb(current_server: str):
    def label(key: str, title: str) -> str:
        mark = " • " if current_server == key else ""
        return f"{mark}{title}"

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
        f"Один аккаунт — 3 сервера и переключение прямо в боте. Выбери раздел:",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )


@router.callback_query(F.data == "back_main")
async def cb_back_main(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        "<b>WaterVPN</b> — главное меню. Выбери нужный раздел:",
        parse_mode="HTML",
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
        f"🌐 Выбранный сервер: {srv_title}\n"
        f"📱 Лимит: до 3 устройств на одну подписку"
    )
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=sub_manage_kb(active)
    )
    await callback.answer()


@router.callback_query(F.data == "servers_menu")
async def cb_servers_menu(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    current = user[4] if user and user[4] else "nl"
    text = (
        "🌐 <b>Серверы WaterVPN</b>\n\n"
        "• <b>Нидерланды</b> — универсальный сервер для повседневного использования "
        "(YouTube, Instagram, Telegram), низкая задержка из России.\n"
        "• <b>YouTube</b> — оптимизирован под видеотрафик и стриминг: 4K без буферизации, "
        "стабильная скорость вечером, скорость до 10 Гбит/с.\n"
        "• <b>С Новым 2027!</b> — праздничный сервер-заглушка, рекламная витрина. "
        "Подключение пока недоступно."
    )
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=servers_kb(current)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("srv_"))
async def cb_select_server(callback: CallbackQuery):
    srv_key = callback.data.removeprefix("srv_")
    if srv_key not in SERVER_NAMES:
        await callback.answer()
        return

    set_selected_server(callback.from_user.id, srv_key)
    extra = ""
    if srv_key == "ny2027":
        extra = "\n🎄 Это праздничная витрина — подключение к этому серверу пока недоступно."

    text = (
        f"🌐 <b>Сервер выбран:</b> {SERVER_NAMES[srv_key]}{extra}\n\n"
        "Переключаться между серверами можно в любой момент в этом меню."
    )
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=servers_kb(srv_key)
    )
    await callback.answer("Сервер сохранён")


@router.callback_query(F.data == "get_link")
async def cb_get_link(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    active, sub_status = has_active_sub(user)
    srv_key = user[4] if user and user[4] else "nl"
    srv_title = SERVER_NAMES.get(srv_key, SERVER_NAMES["nl"])

    if not active:
        await callback.message.edit_text(
            f"🔒 <b>Подписка не активна</b> ({sub_status})\n\n"
            "Оформи подписку или активируй промокод, чтобы открыть доступ к серверам.",
            parse_mode="HTML",
            reply_markup=sub_manage_kb(False),
        )
        await callback.answer()
        return

    if srv_key == "ny2027":
        await callback.message.edit_text(
            "🎄 <b>С Новым 2027!</b>\n\n"
            "Это праздничный сервер-заглушка (рекламная витрина). "
            "Подключение пока недоступно — выбери другой сервер.",
            parse_mode="HTML",
            reply_markup=servers_kb(srv_key),
        )
        await callback.answer()
        return

    await callback.message.edit_text(
        f"🔗 <b>Выдача конфигурации</b>\n\n"
        f"Выбранный сервер: {srv_title}\n"
        f"Протокол: VLESS + Reality\n\n"
        f"Ссылка пока не реализуется — автоматическую выдачу через VPS подключим позже.",
        parse_mode="HTML",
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
        "<b>Как это работает — особенности:</b>\n"
        "• Маскировка VLESS + Reality — трафик неотличим от обычного HTTPS.\n"
        "• Серверы в Нидерландах — низкая задержка, стабильный доступ к YouTube и Gemini.\n"
        "• Скорость до 10 Гбит/с — без буферизации и лагов.\n"
        "• Без логов — не храним историю посещений и не передаём данные третьим лицам.\n"
        "• До 3 устройств на одну подписку.\n"
        "• Замена IP при блокировке — оперативно меняем IP и выдаём новую конфигурацию.\n\n"
        "<b>Цена и аккаунт:</b>\n"
        "• Тариф в описании проекта: 99 ₽/мес (в боте доступна оплата 100 ⭐ или промокод).\n"
        "• Один аккаунт — три сервера, переключение в боте."
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=back_kb())
    await callback.answer()


# --- ОПЛАТА TELEGRAM STARS ---
@router.callback_query(F.data == "buy_sub")
async def cb_buy_sub(callback: CallbackQuery):
    await callback.answer()
    prices = [LabeledPrice(label="Подписка WaterVPN (30 дней)", amount=STARS_PRICE)]
    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title="Подписка WaterVPN на 1 месяц",
        description="Доступ к серверам WaterVPN (VLESS + Reality) на 30 дней, до 3 устройств.",
        payload="sub_30_days",
        currency="XTR",
        prices=prices,
    )


@router.pre_checkout_query()
async def process_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    await bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)


@router.message(F.successful_payment)
async def process_successful_payment(message: Message):
    new_until = extend_subscription(message.from_user.id, SUB_DAYS)
    await message.answer(
        f"🎉 Оплата прошла успешно! Подписка <b>WaterVPN</b> активна до: "
        f"<b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>\n\n"
        f"Ссылка пока не реализуется — автоматическую выдачу через VPS подключим позже.",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )
    await bot.send_message(
        ADMIN_ID,
        f"💰 <b>Новая оплата!</b>\n"
        f"Пользователь: @{html.escape(message.from_user.username or 'NoUsername')} "
        f"(ID: <code>{message.from_user.id}</code>)\n"
        f"Сумма: {STARS_PRICE} ⭐",
        parse_mode="HTML",
    )


# --- ПРОМОКОД ---
@router.callback_query(F.data == "enter_promo")
async def cb_enter_promo(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.waiting_for_promo)
    await callback.message.edit_text(
        "🎟 Введите ваш промокод ответным сообщением:",
        reply_markup=back_kb(),
    )
    await callback.answer()


@router.message(BotStates.waiting_for_promo)
async def process_promo(message: Message, state: FSMContext):
    user = get_user(message.from_user.id)
    if message.text and message.text.strip() == PROMO_CODE:
        if user and user[3] == 1:
            await message.answer(
                "⚠️ Вы уже использовали этот промокод.", reply_markup=main_menu_kb()
            )
        else:
            mark_promo_used(message.from_user.id)
            new_until = extend_subscription(message.from_user.id, SUB_DAYS)
            await message.answer(
                f"✅ Промокод активирован! Подписка <b>WaterVPN</b> выдана на 1 месяц "
                f"(до <b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>).\n\n"
                f"Ссылка пока не реализуется — автоматическую выдачу через VPS подключим позже.",
                parse_mode="HTML",
                reply_markup=main_menu_kb(),
            )
            await bot.send_message(
                ADMIN_ID,
                f"🎟 Активирован промокод <code>{html.escape(PROMO_CODE)}</code>!\n"
                f"Юзер: @{html.escape(message.from_user.username or 'NoUsername')} "
                f"(ID: <code>{message.from_user.id}</code>)",
                parse_mode="HTML",
            )
    else:
        await message.answer(
            "❌ Неверный промокод. Попробуйте ещё раз или вернитесь в меню.",
            reply_markup=back_kb(),
        )
        return
    await state.clear()


# --- ПОДДЕРЖКА ---
@router.callback_query(F.data == "support")
async def cb_support(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.waiting_for_support_msg)
    await callback.message.edit_text(
        "🆘 Напишите ваш вопрос или сообщение, и я передам его администратору:",
        reply_markup=back_kb(),
    )
    await callback.answer()


@router.message(BotStates.waiting_for_support_msg)
async def process_support_msg(message: Message, state: FSMContext):
    await state.clear()
    safe_text = html.escape(message.text or "")
    safe_user = html.escape(message.from_user.username or "NoUsername")
    reply_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="↩️ Ответить пользователю",
                    callback_data=f"reply_{message.from_user.id}",
                )
            ]
        ]
    )
    await bot.send_message(
        ADMIN_ID,
        f"📩 <b>Новое сообщение в поддержку!</b>\n"
        f"От: @{safe_user} (ID: <code>{message.from_user.id}</code>)\n\n"
        f"Текст:\n{safe_text}",
        parse_mode="HTML",
        reply_markup=reply_kb,
    )
    await message.answer(
        "✅ Ваше сообщение отправлено в поддержку! Ожидайте ответа.",
        reply_markup=main_menu_kb(),
    )


# --- АДМИН-МЕНЮ ---
@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.clear()
    total_users, active_subs = get_stats()
    await message.answer(
        f"🛠 <b>Админ-меню WaterVPN</b>\n\n"
        f"👥 Всего пользователей: <b>{total_users}</b>\n"
        f"✅ Активных подписок: <b>{active_subs}</b>",
        parse_mode="HTML",
        reply_markup=admin_menu_kb(),
    )


@router.callback_query(F.data == "adm_menu")
async def cb_adm_menu(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer()
        return
    await state.clear()
    total_users, active_subs = get_stats()
    await callback.message.edit_text(
        f"🛠 <b>Админ-меню WaterVPN</b>\n\n"
        f"👥 Всего пользователей: <b>{total_users}</b>\n"
        f"✅ Активных подписок: <b>{active_subs}</b>",
        parse_mode="HTML",
        reply_markup=admin_menu_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "adm_stats")
async def cb_adm_stats(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer()
        return
    total_users, active_subs = get_stats()
    await callback.message.edit_text(
        f"📈 <b>Статистика WaterVPN</b>\n\n"
        f"👥 Всего пользователей в базе: <b>{total_users}</b>\n"
        f"✅ Активных подписок сейчас: <b>{active_subs}</b>",
        parse_mode="HTML",
        reply_markup=admin_back_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "adm_grant")
async def cb_adm_grant(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer()
        return
    await state.set_state(BotStates.admin_grant_sub)
    await callback.message.edit_text(
        f"➕ Введите числовой <b>Telegram ID</b> пользователя, которому нужно выдать подписку на {SUB_DAYS} дней "
        f"(или /cancel для отмены):",
        parse_mode="HTML",
        reply_markup=admin_back_kb(),
    )
    await callback.answer()


@router.message(BotStates.admin_grant_sub)
async def process_adm_grant(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer(
            "❌ Введи корректный числовой ID пользователя или /cancel.",
            reply_markup=admin_back_kb(),
        )
        return

    target_id = int(raw)
    new_until = extend_subscription(target_id, SUB_DAYS)
    await state.clear()
    await message.answer(
        f"✅ Подписка выдана пользователю <code>{target_id}</code> до "
        f"<b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>.",
        parse_mode="HTML",
        reply_markup=admin_menu_kb(),
    )
    try:
        await bot.send_message(
            target_id,
            f"✅ Администратор активировал тебе подписку <b>WaterVPN</b> до "
            f"<b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>.",
            parse_mode="HTML",
        )
    except Exception:
        pass


@router.callback_query(F.data == "adm_revoke")
async def cb_adm_revoke(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer()
        return
    await state.set_state(BotStates.admin_revoke_sub)
    await callback.message.edit_text(
        "🗑 Введите числовой <b>Telegram ID</b> пользователя, у которого нужно снять подписку "
        "(или /cancel для отмены):",
        parse_mode="HTML",
        reply_markup=admin_back_kb(),
    )
    await callback.answer()


@router.message(BotStates.admin_revoke_sub)
async def process_adm_revoke(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer(
            "❌ Введи корректный числовой ID пользователя или /cancel.",
            reply_markup=admin_back_kb(),
        )
        return

    target_id = int(raw)
    revoke_subscription(target_id)
    await state.clear()
    await message.answer(
        f"🗑 Подписка пользователя <code>{target_id}</code> снята.",
        parse_mode="HTML",
        reply_markup=admin_menu_kb(),
    )


@router.callback_query(F.data == "adm_broadcast")
async def cb_adm_broadcast(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer()
        return
    await state.set_state(BotStates.admin_broadcast)
    await callback.message.edit_text(
        "📢 Введите текст рассылки для всех пользователей в базе (или /cancel для отмены):",
        reply_markup=admin_back_kb(),
    )
    await callback.answer()


@router.message(BotStates.admin_broadcast)
async def process_adm_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.clear()
    text_to_send = html.escape(message.text or "")
    user_ids = get_all_user_ids()
    sent = 0
    for uid in user_ids:
        try:
            await bot.send_message(
                uid,
                f"📢 <b>Сообщение от WaterVPN:</b>\n\n{text_to_send}",
                parse_mode="HTML",
            )
            sent += 1
        except Exception:
            continue

    await message.answer(
        f"✅ Рассылка завершена. Доставлено: <b>{sent}</b> из <b>{len(user_ids)}</b>.",
        parse_mode="HTML",
        reply_markup=admin_menu_kb(),
    )


# --- ОТВЕТ АДМИНА В ПОДДЕРЖКЕ ---
@router.callback_query(F.data.startswith("reply_"))
async def cb_admin_reply(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer()
        return
    target_user_id = int(callback.data.split("_")[1])
    await state.update_data(reply_to=target_user_id)
    await state.set_state(BotStates.admin_replying)
    await callback.message.answer(
        f"Введите ответ для пользователя ID <code>{target_user_id}</code> (или /cancel для отмены):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.")


@router.message(BotStates.admin_replying)
async def process_admin_reply(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    data = await state.get_data()
    target_user_id = data.get("reply_to")
    try:
        await bot.send_message(
            target_user_id,
            f"💬 <b>Ответ от поддержки WaterVPN:</b>\n\n{html.escape(message.text or '')}",
            parse_mode="HTML",
        )
        await message.answer("✅ Ответ успешно отправлен пользователю!")
    except Exception as e:
        await message.answer(f"❌ Не удалось отправить сообщение: {html.escape(str(e))}")
    await state.clear()


# --- МИНИ-HTTP СЕРВЕР ДЛЯ RENDER ---
async def healthcheck(request: web.Request):
    return web.Response(text="OK")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", healthcheck)
    app.router.add_get("/health", healthcheck)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


# --- ЗАПУСК ---
async def main():
    init_db()
    dp.include_router(router)
    await start_web_server()
    print("Бот и HTTP-сервер запущены...")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
