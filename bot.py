import asyncio
import html
import logging
import os
import sqlite3
from datetime import datetime, timedelta

import aiohttp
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

BOT_TOKEN = os.getenv("BOT_TOKEN", "9100594689:AAHXGB4XlFwRbt7Wh_dZ9syqbuibLCgMElY")
ADMIN_ID = int(os.getenv("ADMIN_ID", "9278527847"))
CRYPTO_BOT_TOKEN = os.getenv("CRYPTO_BOT_TOKEN", "708758:AA4mtFKlpC6f07fDJWGQ96pnX4XOlozn3uJ")
CRYPTO_BOT_API_URL = os.getenv("CRYPTO_BOT_API_URL", "https://pay.crypt.bot/api")
GROUP_CHAT_ID = int(os.getenv("GROUP_CHAT_ID", "0"))
MOD_IDS_RAW = os.getenv("MOD_IDS", "")
MOD_IDS = {int(x.strip()) for x in MOD_IDS_RAW.split(",") if x.strip().isdigit()}

STARS_PRICE = 100
RUB_PRICE = 99
TON_PRICE = os.getenv("TON_PRICE", "1.2")
CARD_NUMBER = "2200 2492 0943 9287"
PROMO_CODE = "water100%admin"
SUB_DAYS = 30
MAX_DEVICES = 3

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def is_mod_or_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID or user_id in MOD_IDS


def init_db():
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            sub_until TEXT,
            used_promo INTEGER DEFAULT 0
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            device_name TEXT NOT NULL,
            added_at TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS card_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT,
            amount_rub INTEGER NOT NULL,
            status TEXT NOT NULL,
            moderator_id INTEGER,
            created_at TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS month_reset (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            reset_at TEXT NOT NULL
        )
        """
    )
    cur.execute(
        "INSERT OR IGNORE INTO month_reset (id, reset_at) VALUES (1, ?)",
        (datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(),),
    )
    conn.commit()
    conn.close()


def get_user(user_id: int):
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT user_id, username, sub_until, used_promo FROM users WHERE user_id = ?",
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


def list_devices(user_id: int):
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT id, device_name, added_at FROM devices WHERE user_id = ? ORDER BY id ASC",
        (user_id,),
    )
    rows = cur.fetchall()
    conn.close()
    return rows


def add_device(user_id: int, device_name: str) -> tuple[bool, str]:
    clean_name = device_name.strip()[:60]
    if not clean_name:
        return False, "Укажи название устройства."
    current = list_devices(user_id)
    if len(current) >= MAX_DEVICES:
        return False, f"Достигнут лимит устройств ({MAX_DEVICES}). Удали одно из подключённых устройств."
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO devices (user_id, device_name, added_at) VALUES (?, ?, ?)",
        (user_id, clean_name, datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()
    return True, clean_name


def remove_device(user_id: int, device_id: int) -> bool:
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute("DELETE FROM devices WHERE id = ? AND user_id = ?", (device_id, user_id))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


def record_card_payment(user_id: int, username: str, amount_rub: int, status: str, mod_id: int | None):
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO card_payments (user_id, username, amount_rub, status, moderator_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """
        (user_id, username, amount_rub, status, mod_id, datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()


def get_month_reset_date() -> datetime:
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute("SELECT reset_at FROM month_reset WHERE id = 1")
    row = cur.fetchone()
    conn.close()
    if row and row[0]:
        return datetime.fromisoformat(row[0])
    return datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def reset_monthly_card_stats():
    now_iso = datetime.now().isoformat()
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute("UPDATE month_reset SET reset_at = ? WHERE id = 1", (now_iso,))
    conn.commit()
    conn.close()


def get_monthly_card_stats() -> tuple[int, int, datetime]:
    reset_at = get_month_reset_date()
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute(
        """
        SELECT COUNT(*), COALESCE(SUM(amount_rub), 0)
        FROM card_payments
        WHERE status = 'approved' AND created_at >= ?
        """
        (reset_at.isoformat(),),
    )
    count_paid, total_rub = cur.fetchone()
    conn.close()
    return int(count_paid or 0), int(total_rub or 0), reset_at


async def replace_msg(callback: CallbackQuery, text: str, reply_markup=None, parse_mode="HTML"):
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.message.answer(text, parse_mode=parse_mode, reply_markup=reply_markup)


async def send_to_staff_or_group(text: str, reply_markup=None, photo_id: str | None = None):
    target_chat = GROUP_CHAT_ID if GROUP_CHAT_ID else ADMIN_ID
    if photo_id:
        return await bot.send_photo(
            target_chat,
            photo=photo_id,
            caption=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )
    return await bot.send_message(
        target_chat,
        text,
        parse_mode="HTML",
        reply_markup=reply_markup,
    )


async def create_ton_invoice(user_id: int, amount_ton: str, description: str) -> dict:
    url = f"{CRYPTO_BOT_API_URL.rstrip('/')}/createInvoice"
    headers = {"Crypto-Pay-API-Token": CRYPTO_BOT_TOKEN}
    payload = {
        "asset": "TON",
        "amount": str(amount_ton),
        "description": description,
        "payload": f"sub_{SUB_DAYS}d_{user_id}",
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, json=payload, timeout=15) as resp:
            data = await resp.json()
            if not data.get("ok"):
                raise RuntimeError(f"Crypto Pay API error: {data}")
            return data["result"]


async def get_ton_invoice(invoice_id: int | str) -> dict | None:
    url = f"{CRYPTO_BOT_API_URL.rstrip('/')}/getInvoices"
    headers = {"Crypto-Pay-API-Token": CRYPTO_BOT_TOKEN}
    params = {"invoice_ids": str(invoice_id)}
    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers, params=params, timeout=15) as resp:
            data = await resp.json()
            if not data.get("ok"):
                raise RuntimeError(f"Crypto Pay getInvoices error: {data}")
            items = data.get("result", {}).get("items") or []
            return items[0] if items else None


SUBSCRIPTION_LINK_NOTE = (
    "Подписка оформлена и готова к подключению в клиенте. "
    "Выдача ссылки через бота подключается отдельно на стороне сервера."
)


class BotStates(StatesGroup):
    waiting_for_promo = State()
    waiting_for_receipt = State()
    waiting_for_support_msg = State()
    waiting_for_device_name = State()
    admin_replying = State()
    admin_grant_sub = State()
    admin_revoke_sub = State()
    admin_broadcast = State()


def main_menu_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📊 Статус и подписка", callback_data="sub_manage")],
            [InlineKeyboardButton(text="📱 Мои устройства", callback_data="devices_menu")],
            [
                InlineKeyboardButton(
                    text=f"💳 Купить ({RUB_PRICE} ₽ / {STARS_PRICE} ⭐ / {TON_PRICE} TON)",
                    callback_data="pay_menu",
                ),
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
            [InlineKeyboardButton(text=f"💎 TON кошелёк ({TON_PRICE} TON)", callback_data="pay_ton")],
            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_main")],
        ]
    )


def sub_manage_kb(is_active: bool):
    rows = []
    if is_active:
        rows.append([InlineKeyboardButton(text="🔗 Получить ссылку подписки", callback_data="get_link")])
        rows.append([InlineKeyboardButton(text="📱 Управление устройствами", callback_data="devices_menu")])
        rows.append([InlineKeyboardButton(text="➕ Продлить подписку", callback_data="pay_menu")])
    else:
        rows.append([InlineKeyboardButton(text="💳 Оформить подписку", callback_data="pay_menu")])
        rows.append([InlineKeyboardButton(text="🎟 Ввести промокод", callback_data="enter_promo")])
    rows.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def devices_kb(user_id: int):
    devs = list_devices(user_id)
    rows = []
    for dev_id, name, _ in devs:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 Удалить: {name[:28]}",
                    callback_data=f"del_dev_{dev_id}",
                )
            ]
        )
    if len(devs) < MAX_DEVICES:
        rows.append([InlineKeyboardButton(text="➕ Добавить устройство", callback_data="add_device")])
    rows.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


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


def mod_panel_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Сбросить счётчик за месяц", callback_data="mod_reset_month")],
        ]
    )


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    upsert_user(message.from_user.id, message.from_user.username or "NoUsername")
    await message.answer(
        f"Привет, {html.escape(message.from_user.first_name)}! Это <b>WaterVPN</b> — "
        f"стабильный доступ к интернету на протоколе <b>VLESS + Reality</b>.\n\n"
        f"Выбери нужный раздел:",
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
    devs = list_devices(callback.from_user.id)

    text = (
        f"📊 <b>Статус и управление подпиской</b>\n\n"
        f"🆔 ID: <code>{callback.from_user.id}</code>\n"
        f"📅 Статус: {sub_status}\n"
        f"📱 Устройства: <b>{len(devs)}/{MAX_DEVICES}</b>"
    )
    await replace_msg(callback, text, reply_markup=sub_manage_kb(active))
    await callback.answer()


@router.callback_query(F.data == "devices_menu")
async def cb_devices_menu(callback: CallbackQuery):
    devs = list_devices(callback.from_user.id)
    if devs:
        lines = "\n".join(
            f"• <b>{html.escape(name)}</b> (ID: <code>{dev_id}</code>)"
            for dev_id, name, _ in devs
        )
    else:
        lines = "Пока нет добавленных устройств."

    text = (
        f"📱 <b>Управление устройствами ({len(devs)}/{MAX_DEVICES})</b>\n\n"
        f"{lines}\n\n"
        "Добавляй или удаляй устройства, на которых используешь подписку."
    )
    await replace_msg(callback, text, reply_markup=devices_kb(callback.from_user.id))
    await callback.answer()


@router.callback_query(F.data == "add_device")
async def cb_add_device(callback: CallbackQuery, state: FSMContext):
    devs = list_devices(callback.from_user.id)
    if len(devs) >= MAX_DEVICES:
        await callback.answer(f"Лимит {MAX_DEVICES} устройств исчерпан", show_alert=True)
        return
    await state.set_state(BotStates.waiting_for_device_name)
    await replace_msg(
        callback,
        "➕ Введи название устройства (например, <code>iPhone 15</code> или <code>Ноутбук</code>):",
        reply_markup=back_kb(),
    )
    await callback.answer()


@router.message(BotStates.waiting_for_device_name)
async def process_add_device(message: Message, state: FSMContext):
    ok, info = add_device(message.from_user.id, message.text or "")
    if not ok:
        await message.answer(
            f"⚠️ {html.escape(info)}",
            parse_mode="HTML",
            reply_markup=devices_kb(message.from_user.id),
        )
        return
    await state.clear()
    await message.answer(
        f"✅ Устройство <b>{html.escape(info)}</b> добавлено.",
        parse_mode="HTML",
        reply_markup=devices_kb(message.from_user.id),
    )


@router.callback_query(F.data.startswith("del_dev_"))
async def cb_del_device(callback: CallbackQuery):
    try:
        dev_id = int(callback.data.removeprefix("del_dev_"))
    except ValueError:
        await callback.answer("Некорректный ID", show_alert=True)
        return

    removed = remove_device(callback.from_user.id, dev_id)
    if removed:
        await callback.answer("Устройство удалено")
    else:
        await callback.answer("Устройство не найдено", show_alert=True)

    devs = list_devices(callback.from_user.id)
    if devs:
        lines = "\n".join(
            f"• <b>{html.escape(name)}</b> (ID: <code>{d_id}</code>)"
            for d_id, name, _ in devs
        )
    else:
        lines = "Пока нет добавленных устройств."

    text = (
        f"📱 <b>Управление устройствами ({len(devs)}/{MAX_DEVICES})</b>\n\n"
        f"{lines}\n\n"
        "Добавляй или удаляй устройства, на которых используешь подписку."
    )
    await replace_msg(callback, text, reply_markup=devices_kb(callback.from_user.id))


@router.callback_query(F.data == "get_link")
async def cb_get_link(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    active, sub_status = has_active_sub(user)

    if not active:
        await replace_msg(
            callback,
            f"🔒 <b>Подписка не активна</b> ({sub_status})\n\n"
            "Оформи подписку или активируй промокод, чтобы открыть доступ к подписке.",
            reply_markup=sub_manage_kb(False),
        )
        await callback.answer()
        return

    await replace_msg(
        callback,
        f"🔗 <b>Доступ к подписке</b>\n\n"
        f"Протокол: VLESS + Reality\n\n"
        f"{SUBSCRIPTION_LINK_NOTE}",
        reply_markup=sub_manage_kb(True),
    )
    await callback.answer()


@router.callback_query(F.data == "about")
async def cb_about(callback: CallbackQuery):
    text = (
        "<b>WaterVPN — VPN для обхода блокировок</b>\n\n"
        "WaterVPN — это подписка на стабильный доступ к интернету без ограничений. "
        "Мы используем протокол <b>VLESS + Reality</b>: "трафик маскируется под обычный "
        "HTTPS-запрос к легитимному сайту, поэтому DPI не видит сигнатур VPN и не блокирует соединение.\n\n"
        "<b>Особенности:</b>\n"
        "• Маскировка VLESS + Reality — трафик неотличим от обычного HTTPS.\n"
        "• Без логов — не храним историю посещений и не передаём данные третьим лицам.\n"
        f"• До {MAX_DEVICES} устройств на одну подписку с управлением в боте.\n"
        "• Замена IP при блокировке — оперативно обновляем конфигурацию.\n\n"
        f"<b>Цена:</b> {RUB_PRICE} ₽, {STARS_PRICE} ⭐ или {TON_PRICE} TON в месяц."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()


@router.callback_query(F.data == "pay_menu")
async def cb_pay_menu(callback: CallbackQuery):
    await replace_msg(
        callback,
        "💳 <b>Оплата подписки WaterVPN (30 дней)</b>\n\n"
        "Выбери удобный способ оплаты:",
        reply_markup=pay_menu_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "pay_card")
async def cb_pay_card(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.waiting_for_receipt)
    text = (
        f"💳 <b>Оплата переводом на карту</b>\n\n"
        f"Сумма: <b>{RUB_PRICE} ₽</b>\n"
        f"Номер карты (нажми, чтобы скопировать):\n"
        f"<code>{CARD_NUMBER}</code>\n\n"
        "📸 После перевода <b>отправь скриншот чека</b> прямо в этот чат. "
        "Модератор или администратор проверит оплату и активирует подписку."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()


@router.callback_query(F.data == "pay_ton")
async def cb_pay_ton(callback: CallbackQuery):
    user_id = callback.from_user.id
    username = html.escape(callback.from_user.username or "NoUsername")
    description = f"WaterVPN ({SUB_DAYS} дн.)"

    try:
        invoice = await create_ton_invoice(user_id=user_id, amount_ton=TON_PRICE, description=description)
    except Exception as e:
        logging.error("Failed to create TON invoice via Crypto Pay API: %s", e)
        await replace_msg(
            callback,
            f"❌ <b>Не удалось создать счёт в TON</b>\n\n"
            f"Проверь <code>CRYPTO_BOT_TOKEN</code> и <code>CRYPTO_BOT_API_URL</code>. "
            f"Ошибка: <code>{html.escape(str(e))}</code>",
            reply_markup=pay_menu_kb(),
        )
        await callback.answer()
        return

    pay_url = invoice.get("pay_url") or invoice.get("bot_invoice_url") or ""
    raw_invoice_id = str(invoice.get("invoice_id", ""))
    invoice_id = html.escape(raw_invoice_id)

    kb_rows = []
    if pay_url:
        kb_rows.append([InlineKeyboardButton(text="💎 Оплатить в кошельке (TON)", url=pay_url)])
    if raw_invoice_id:
        kb_rows.append([InlineKeyboardButton(text="🔄 Проверить оплату", callback_data=f"check_ton_{raw_invoice_id}")])
    kb_rows.append([InlineKeyboardButton(text="⬅️ Назад к способам оплаты", callback_data="pay_menu")])

    await replace_msg(
        callback,
        f"💎 <b>Счёт на оплату в TON</b>\n\n"
        f"Сумма: <b>{TON_PRICE} TON</b>\n"
        f"Срок подписки: <b>{SUB_DAYS} дней</b>\n"
        f"ID счёта: <code>{invoice_id}</code>\n\n"
        "Оплати счёт по кнопке ниже, затем нажми <b>«Проверить оплату»</b>.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
    )
    try:
        await send_to_staff_or_group(
            f"💎 <b>Выписан счёт в TON</b>\n"
            f"Пользователь: @{username} (ID: <code>{user_id}</code>)\n"
            f"Сумма: {TON_PRICE} TON | Invoice ID: <code>{invoice_id}</code>"
        )
    except Exception:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith("check_ton_"))
async def cb_check_ton(callback: CallbackQuery):
    invoice_id = callback.data.removeprefix("check_ton_")
    try:
        invoice = await get_ton_invoice(invoice_id)
    except Exception as e:
        logging.error("Failed to check TON invoice %s: %s", invoice_id, e)
        await callback.answer("Ошибка проверки счёта", show_alert=True)
        return

    if not invoice:
        await callback.answer("Счёт не найден", show_alert=True)
        return

    status = invoice.get("status")
    if status == "paid":
        new_until = extend_subscription(callback.from_user.id, SUB_DAYS)
        await replace_msg(
            callback,
            f"🎉 <b>Оплата в TON подтверждена!</b>\n"
            f"Подписка <b>WaterVPN</b> активна до: "
            f"<b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>\n\n"
            f"{SUBSCRIPTION_LINK_NOTE}",
            reply_markup=main_menu_kb(),
        )
        try:
            await send_to_staff_or_group(
                f"💎 <b>Оплачен счёт TON!</b>\n"
                f"Пользователь: @{html.escape(callback.from_user.username or 'NoUsername')} "
                f"(ID: <code>{callback.from_user.id}</code>)\n"
                f"Сумма: {TON_PRICE} TON | Invoice ID: <code>{html.escape(str(invoice_id))}</code>"
            )
        except Exception:
            pass
        await callback.answer("Подписка активирована!")
    elif status == "active":
        await callback.answer("Счёт ещё не оплачен. Заверши оплату и нажми проверить снова.", show_alert=True)
    else:
        await callback.answer(f"Статус счёта: {status}", show_alert=True)


@router.message(BotStates.waiting_for_receipt, F.photo)
async def process_receipt_photo(message: Message, state: FSMContext):
    await state.clear()
    photo_id = message.photo[-1].file_id
    raw_username = message.from_user.username or "NoUsername"
    username = html.escape(raw_username)
    user_id = message.from_user.id

    record_card_payment(user_id, raw_username, RUB_PRICE, "pending", None)

    mod_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Одобрить (+30 дн.)", callback_data=f"pay_ok_{user_id}"),
                InlineKeyboardButton(text="❌ Отклонить", callback_data=f"pay_no_{user_id}"),
            ]
        ]
    )

    await send_to_staff_or_group(
        text=(
            f"🧾 <b>Новый чек на карту!</b>\n\n"
            f"Пользователь: @{username}\n"
            f"ID: <code>{user_id}</code>\n"
            f"Сумма: <b>{RUB_PRICE} ₽</b>"
        ),
        reply_markup=mod_kb,
        photo_id=photo_id,
    )
    await message.answer(
        "✅ Скриншот отправлен на проверку! Как только оплата подтвердится, бот пришлёт уведомление.",
        reply_markup=main_menu_kb(),
    )


@router.message(BotStates.waiting_for_receipt)
async def process_receipt_not_photo(message: Message):
    await message.answer(
        "⚠️ Пожалуйста, отправь именно <b>фото/скриншот</b> чека об оплате или вернись в меню.",
        parse_mode="HTML",
        reply_markup=back_kb(),
    )


@router.callback_query(F.data.startswith("pay_ok_"))
async def cb_pay_approve(callback: CallbackQuery):
    if not is_mod_or_admin(callback.from_user.id):
        await callback.answer("Недостаточно прав", show_alert=True)
        return

    target_id = int(callback.data.removeprefix("pay_ok_"))
    new_until = extend_subscription(target_id, SUB_DAYS)
    record_card_payment(
        target_id,
        callback.from_user.username or "Mod",
        RUB_PRICE,
        "approved",
        callback.from_user.id,
    )
    await callback.message.edit_caption(
        caption=(callback.message.caption or "")
        + f"\n\n✅ <b>ОДОБРЕНО</b> (до {new_until.strftime('%d.%m.%Y %H:%M')}) | ID: <code>{callback.from_user.id}</code>",
        parse_mode="HTML",
    )
    try:
        await bot.send_message(
            target_id,
            f"🎉 <b>Оплата подтверждена!</b>\n"
            f"Твоя подписка WaterVPN активна до: "
            f"<b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>\n\n"
            f"{SUBSCRIPTION_LINK_NOTE}",
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
    except Exception:
        pass
    await callback.answer("Оплата одобрена")
    
@router.callback_query(F.data == "adm_menu")
async def cb_adm_menu(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer()
        return
    await state.clear()
    total_users, active_subs = get_stats()
    await replace_msg(
        callback,
        f"🛠 <b>Админ-меню WaterVPN</b>\n\n"
        f"👥 Всего пользователей: <b>{total_users}</b>\n"
        f"✅ Активных подписок: <b>{active_subs}</b>",
        reply_markup=admin_menu_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "adm_stats")
async def cb_adm_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer()
        return
    total_users, active_subs = get_stats()
    paid_count, total_rub, _ = get_monthly_card_stats()
    await replace_msg(
        callback,
        f"📈 <b>Статистика WaterVPN</b>\n\n"
        f"👥 Всего пользователей в базе: <b>{total_users}</b>\n"
        f"✅ Активных подписок сейчас: <b>{active_subs}</b>\n"
        f"💳 Оплат по карте за период: <b>{paid_count}</b> ({total_rub} ₽)",
        reply_markup=admin_back_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "adm_grant")
async def cb_adm_grant(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer()
        return
    await state.set_state(BotStates.admin_grant_sub)
    await replace_msg(
        callback,
        f"➕ Введите числовой <b>Telegram ID</b> пользователя, которому нужно выдать подписку на {SUB_DAYS} дней "
        f"(или /cancel для отмены):",
        reply_markup=admin_back_kb(),
    )
    await callback.answer()


@router.message(BotStates.admin_grant_sub)
async def process_adm_grant(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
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
    if not is_admin(callback.from_user.id):
        await callback.answer()
        return
    await state.set_state(BotStates.admin_revoke_sub)
    await replace_msg(
        callback,
        "🗑 Введите числовой <b>Telegram ID</b> пользователя, у которого нужно снять подписку "
        "(или /cancel для отмены):",
        reply_markup=admin_back_kb(),
    )
    await callback.answer()


@router.message(BotStates.admin_revoke_sub)
async def process_adm_revoke(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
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
    if not is_admin(callback.from_user.id):
        await callback.answer()
        return
    await state.set_state(BotStates.admin_broadcast)
    await replace_msg(
        callback,
        "📢 Введите текст рассылки для всех пользователей в базе (или /cancel для отмены):",
        reply_markup=admin_back_kb(),
    )
    await callback.answer()


@router.message(BotStates.admin_broadcast)
async def process_adm_broadcast(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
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


@router.callback_query(F.data.startswith("reply_"))
async def cb_admin_reply(callback: CallbackQuery, state: FSMContext):
    if not is_mod_or_admin(callback.from_user.id):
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
    if not is_mod_or_admin(message.from_user.id):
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


async def main():
    init_db()
    dp.include_router(router)
    await start_web_server()
    print("Бот и HTTP-сервер запущены...")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
    
