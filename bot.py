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

STARS_PRICE = 100
RUB_PRICE = 99
TON_PRICE = os.getenv("TON_PRICE", "0.5")
CARD_NUMBER = "2200 2492 0943 9287"
PROMO_CODE = "water100%admin"
SUB_DAYS = 30

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()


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


async def replace_msg(callback: CallbackQuery, text: str, reply_markup=None, parse_mode="HTML"):
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.message.answer(text, parse_mode=parse_mode, reply_markup=reply_markup)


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
    "Все 3 сервера идут в <b>одной ссылке подписки</b> для <b>Happ</b> / <b>Insy</b> — "
    "по отдельности подключать их не нужно. Выдача ссылки пока не реализуется, "
    "автоматическую генерацию подписки через VPS подключим позже."
)


class BotStates(StatesGroup):
    waiting_for_promo = State()
    waiting_for_receipt = State()
    waiting_for_support_msg = State()
    admin_replying = State()
    admin_grant_sub = State()
    admin_revoke_sub = State()
    admin_broadcast = State()


def main_menu_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📊 Статус и подписка", callback_data="sub_manage")],
            [InlineKeyboardButton(text="🌐 3 сервера в 1 ссылке (инфо)", callback_data="servers_menu")],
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
        rows.append([InlineKeyboardButton(text="🔗 Получить ссылку (Happ / Insy)", callback_data="get_link")])
        rows.append([InlineKeyboardButton(text="➕ Продлить подписку", callback_data="pay_menu")])
    else:
        rows.append([InlineKeyboardButton(text="💳 Оформить подписку", callback_data="pay_menu")])
        rows.append([InlineKeyboardButton(text="🎟 Ввести промокод", callback_data="enter_promo")])
    rows.append([InlineKeyboardButton(text="🌐 О серверах в подписке", callback_data="servers_menu")])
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


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    upsert_user(message.from_user.id, message.from_user.username or "NoUsername")
    await message.answer(
        f"Привет, {html.escape(message.from_user.first_name)}! Это <b>WaterVPN</b> — "
        f"стабильный доступ к интернету на протоколе <b>VLESS + Reality</b>.\n\n"
        f"Все <b>3 сервера</b> идут в <b>одной ссылке подписки</b> для <b>Happ</b> и <b>Insy</b> — "
        f"подключать каждый отдельно не нужно. Выбери раздел:",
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

    text = (
        f"📊 <b>Статус и управление подпиской</b>\n\n"
        f"🆔 ID: <code>{callback.from_user.id}</code>\n"
        f"📅 Статус: {sub_status}\n"
        f"🌐 Серверы: 3 сервера в 1 ссылке подписки (Happ / Insy)\n"
        f"📱 Лимит: до 3 устройств на одну подписку"
    )
    await replace_msg(callback, text, reply_markup=sub_manage_kb(active))
    await callback.answer()


@router.callback_query(F.data == "servers_menu")
async def cb_servers_menu(callback: CallbackQuery):
    text = (
        "🌐 <b>3 сервера в одной ссылке подписки (Happ / Insy)</b>\n\n"
        "Все 3 сервера добавляются в клиент одной ссылкой подписки — по отдельности "
        "подключать их не нужно:\n\n"
        "• <b>🇳🇱 Нидерланды</b> — универсальный сервер для повседневного использования "
        "(YouTube, Instagram, Telegram), низкая задержка из России.\n"
        "• <b>📺 YouTube (до 10 Гбит/с)</b> — оптимизирован под видеотрафик и стриминг: "
        "4K без буферизации, стабильная скорость вечером.\n"
        "• <b>🎄 С Новым 2027!</b> — праздничный сервер-заглушка, рекламная витрина."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()


@router.callback_query(F.data == "get_link")
async def cb_get_link(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    active, sub_status = has_active_sub(user)

    if not active:
        await replace_msg(
            callback,
            f"🔒 <b>Подписка не активна</b> ({sub_status})\n\n"
            "Оформи подписку или активируй промокод, чтобы открыть доступ к ссылке подписки.",
            reply_markup=sub_manage_kb(False),
        )
        await callback.answer()
        return

    await replace_msg(
        callback,
        f"🔗 <b>Ссылка подписки (Happ / Insy)</b>\n\n"
        f"Формат: 1 ссылка подписки на 3 сервера (отдельно подключать не нужно)\n"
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
        "Мы используем протокол <b>VLESS + Reality</b>: трафик маскируется под обычный "
        "HTTPS-запрос к легитимному сайту, поэтому DPI не видит сигнатур VPN и не блокирует соединение.\n\n"
        "<b>Особенности:</b>\n"
        "• Маскировка VLESS + Reality — трафик неотличим от обычного HTTPS.\n"
        "• 3 сервера в 1 ссылке подписки для Happ / Insy — не нужно настраивать каждый по отдельности.\n"
        "• Серверы в Нидерландах и выделенный поток под YouTube со скоростью до 10 Гбит/с.\n"
        "• Без логов — не храним историю посещений и не передаём данные третьим лицам.\n"
        "• До 3 устройств на одну подписку.\n"
        "• Замена IP при блокировке — оперативно обновляем конфигурацию подписки.\n\n"
        f"<b>Цена:</b> {RUB_PRICE} ₽, {STARS_PRICE} ⭐ или {TON_PRICE} TON в месяц."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()


@router.callback_query(F.data == "pay_menu")
async def cb_pay_menu(callback: CallbackQuery):
    await replace_msg(
        callback,
        "💳 <b>Оплата подписки WaterVPN (30 дней)</b>\n\n"
        "Все 3 сервера идут в одной ссылке подписки для Happ / Insy. Выбери удобный способ оплаты:",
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
        "Администратор проверит оплату и активирует подписку."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()


@router.callback_query(F.data == "pay_ton")
async def cb_pay_ton(callback: CallbackQuery):
    user_id = callback.from_user.id
    username = html.escape(callback.from_user.username or "NoUsername")
    description = f"WaterVPN ({SUB_DAYS} дн., 3 сервера в 1 ссылке для Happ / Insy)"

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
        f"Срок подписки: <b>{SUB_DAYS} дней</b> (3 сервера в 1 ссылке для Happ / Insy)\n"
        f"ID счёта: <code>{invoice_id}</code>\n\n"
        "Оплати счёт по кнопке ниже, затем нажми <b>«Проверить оплату»</b>.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
    )
    try:
        await bot.send_message(
            ADMIN_ID,
            f"💎 <b>Выписан счёт в TON</b>\n"
            f"Пользователь: @{username} (ID: <code>{user_id}</code>)\n"
            f"Сумма: {TON_PRICE} TON | Invoice ID: <code>{invoice_id}</code>",
            parse_mode="HTML",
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
            f"Подписка <b>WaterVPN</b> (3 сервера в 1 ссылке для Happ / Insy) активна до: "
            f"<b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>\n\n"
            f"{SUBSCRIPTION_LINK_NOTE}",
            reply_markup=main_menu_kb(),
        )
        try:
            await bot.send_message(
                ADMIN_ID,
                f"💎 <b>Оплачен счёт TON!</b>\n"
                f"Пользователь: @{html.escape(callback.from_user.username or 'NoUsername')} "
                f"(ID: <code>{callback.from_user.id}</code>)\n"
                f"Сумма: {TON_PRICE} TON | Invoice ID: <code>{html.escape(str(invoice_id))}</code>",
                parse_mode="HTML",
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
            f"Твоя подписка WaterVPN (3 сервера в 1 ссылке для Happ / Insy) активна до: "
            f"<b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>\n\n"
            f"{SUBSCRIPTION_LINK_NOTE}",
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
    except Exception:
        pass
    await callback.answer("Оплата одобрена")


@router.callback_query(F.data == "sub_manage")
async def cb_sub_manage(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    active, sub_status = has_active_sub(user)

    text = (
        f"📊 <b>Статус и управление подпиской</b>\n\n"
        f"🆔 ID: <code>{callback.from_user.id}</code>\n"
        f"📅 Статус: {sub_status}\n"
        f"🌐 Серверы: 3 сервера в 1 ссылке подписки (Happ / Insy)\n"
        f"📱 Лимит: до 3 устройств на одну подписку"
    )
    await replace_msg(callback, text, reply_markup=sub_manage_kb(active))
    await callback.answer()
@router.callback_query(F.data == "servers_menu")
async def cb_servers_menu(callback: CallbackQuery):
    text = (
        "🌐 <b>3 сервера в одной ссылке подписки (Happ / Insy)</b>\n\n"
        "Все 3 сервера добавляются в клиент одной ссылкой подписки — по отдельности "
        "подключать их не нужно:\n\n"
        "• <b>🇳🇱 Нидерланды</b> — универсальный сервер для повседневного использования "
        "(YouTube, Instagram, Telegram), низкая задержка из России.\n"
        "• <b>📺 YouTube (до 10 Гбит/с)</b> — оптимизирован под видеотрафик и стриминг: "
        "4K без буферизации, стабильная скорость вечером.\n"
        "• <b>🎄 С Новым 2027!</b> — праздничный сервер-заглушка, рекламная витрина."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()
async def cb_servers_menu(callback: CallbackQuery):
    text = (
        "🌐 <b>3 сервера в одной ссылке подписки (Happ / Insy)</b>\n\n"
        "Все 3 сервера добавляются в клиент одной ссылкой подписки — по отдельности "
        "подключать их не нужно:\n\n"
        "• <b>🇳🇱 Нидерланды</b> — универсальный сервер для повседневного использования "
        "(YouTube, Instagram, Telegram), низкая задержка из России.\n"
        "• <b>📺 YouTube (до 10 Гбит/с)</b> — оптимизирован под видеотрафик и стриминг: "
        "4K без буферизации, стабильная скорость вечером.\n"
        "• <b>🎄 С Новым 2027!</b> — праздничный сервер-заглушка, рекламная витрина."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()


@router.callback_query(F.data == "get_link")
async def cb_get_link(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    active, sub_status = has_active_sub(user)

    if not active:
        await replace_msg(
            callback,
            f"🔒 <b>Подписка не активна</b> ({sub_status})\n\n"
            "Оформи подписку или активируй промокод, чтобы открыть доступ к ссылке подписки.",
            reply_markup=sub_manage_kb(False),
        )
        await callback.answer()
        return

    await replace_msg(
        callback,
        f"🔗 <b>Ссылка подписки (Happ / Insy)</b>\n\n"
        f"Формат: 1 ссылка подписки на 3 сервера (отдельно подключать не нужно)\n"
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
        "Мы используем протокол <b>VLESS + Reality</b>: трафик маскируется под обычный "
        "HTTPS-запрос к легитимному сайту, поэтому DPI не видит сигнатур VPN и не блокирует соединение.\n\n"
        "<b>Особенности:</b>\n"
        "• Маскировка VLESS + Reality — трафик неотличим от обычного HTTPS.\n"
        "• 3 сервера в 1 ссылке подписки для Happ / Insy — не нужно настраивать каждый по отдельности.\n"
        "• Серверы в Нидерландах и выделенный поток под YouTube со скоростью до 10 Гбит/с.\n"
        "• Без логов — не храним историю посещений и не передаём данные третьим лицам.\n"
        "• До 3 устройств на одну подписку.\n"
        "• Замена IP при блокировке — оперативно обновляем конфигурацию подписки.\n\n"
        f"<b>Цена:</b> {RUB_PRICE} ₽, {STARS_PRICE} ⭐ или {TON_PRICE} TON в месяц."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()


@router.callback_query(F.data == "pay_menu")
async def cb_pay_menu(callback: CallbackQuery):
    await replace_msg(
        callback,
        "💳 <b>Оплата подписки WaterVPN (30 дней)</b>\n\n"
        "Все 3 сервера идут в одной ссылке подписки для Happ / Insy. Выбери удобный способ оплаты:",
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
        "Администратор проверит оплату и активирует подписку."
    )
    await replace_msg(callback, text, reply_markup=back_kb())
    await callback.answer()


@router.callback_query(F.data == "pay_ton")
async def cb_pay_ton(callback: CallbackQuery):
    user_id = callback.from_user.id
    username = html.escape(callback.from_user.username or "NoUsername")
    description = f"WaterVPN ({SUB_DAYS} дн., 3 сервера в 1 ссылке для Happ / Insy)"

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
        f"Срок подписки: <b>{SUB_DAYS} дней</b> (3 сервера в 1 ссылке для Happ / Insy)\n"
        f"ID счёта: <code>{invoice_id}</code>\n\n"
        "Оплати счёт по кнопке ниже, затем нажми <b>«Проверить оплату»</b>.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
    )
    try:
        await bot.send_message(
            ADMIN_ID,
            f"💎 <b>Выписан счёт в TON</b>\n"
            f"Пользователь: @{username} (ID: <code>{user_id}</code>)\n"
            f"Сумма: {TON_PRICE} TON | Invoice ID: <code>{invoice_id}</code>",
            parse_mode="HTML",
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
            f"Подписка <b>WaterVPN</b> (3 сервера в 1 ссылке для Happ / Insy) активна до: "
            f"<b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>\n\n"
            f"{SUBSCRIPTION_LINK_NOTE}",
            reply_markup=main_menu_kb(),
        )
        try:
            await bot.send_message(
                ADMIN_ID,
                f"💎 <b>Оплачен счёт TON!</b>\n"
                f"Пользователь: @{html.escape(callback.from_user.username or 'NoUsername')} "
                f"(ID: <code>{callback.from_user.id}</code>)\n"
                f"Сумма: {TON_PRICE} TON | Invoice ID: <code>{html.escape(str(invoice_id))}</code>",
                parse_mode="HTML",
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
            f"Твоя подписка WaterVPN (3 сервера в 1 ссылке для Happ / Insy) активна до: "
            f"<b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>\n\n"
            f"{SUBSCRIPTION_LINK_NOTE}",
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
        description="Доступ ко всем 3 серверам WaterVPN (1 ссылка для Happ / Insy, VLESS + Reality) на 30 дней, до 3 устройств.",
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
        f"🎉 Оплата прошла успешно! Подписка <b>WaterVPN</b> (3 сервера в 1 ссылке для Happ / Insy) активна до: "
        f"<b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>\n\n"
        f"{SUBSCRIPTION_LINK_NOTE}",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )
    await bot.send_message(
        ADMIN_ID,
        f"💰 <b>Новая оплата (Stars)!</b>\n"
        f"Пользователь: @{html.escape(message.from_user.username or 'NoUsername')} "
        f"(ID: <code>{message.from_user.id}</code>)\n"
        f"Сумма: {STARS_PRICE} ⭐",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "enter_promo")
async def cb_enter_promo(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.waiting_for_promo)
    await replace_msg(
        callback,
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
                f"✅ Промокод активирован! Подписка <b>WaterVPN</b> (3 сервера в 1 ссылке для Happ / Insy) выдана на 1 месяц "
                f"(до <b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>).\n\n"
                f"{SUBSCRIPTION_LINK_NOTE}",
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


@router.callback_query(F.data == "support")
async def cb_support(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.waiting_for_support_msg)
    await replace_msg(
        callback,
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
    if callback.from_user.id != ADMIN_ID:
        await callback.answer()
        return
    total_users, active_subs = get_stats()
    await replace_msg(
        callback,
        f"📈 <b>Статистика WaterVPN</b>\n\n"
        f"👥 Всего пользователей в базе: <b>{total_users}</b>\n"
        f"✅ Активных подписок сейчас: <b>{active_subs}</b>",
        reply_markup=admin_back_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "adm_grant")
async def cb_adm_grant(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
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
            f"✅ Администратор активировал тебе подписку <b>WaterVPN</b> (3 сервера в 1 ссылке для Happ / Insy) до "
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
    await replace_msg(
        callback,
        "🗑 Введите числовой <b>Telegram ID</b> пользователя, у которого нужно снять подписку "
        "(или /cancel для отмены):",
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
    await replace_msg(
        callback,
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
    
