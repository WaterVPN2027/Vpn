import asyncio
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
            used_promo INTEGER DEFAULT 0
        )
    """)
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
    conn.commit()
    conn.close()


def extend_subscription(user_id: int, days: int):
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


def mark_promo_used(user_id: int):
    conn = sqlite3.connect("bot_db.db")
    cur = conn.cursor()
    cur.execute("UPDATE users SET used_promo = 1 WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


# --- СОСТОЯНИЯ (FSM) ---
class BotStates(StatesGroup):
    waiting_for_promo = State()
    waiting_for_support_msg = State()
    admin_replying = State()


# --- КЛАВИАТУРЫ ---
def main_menu_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💳 Купить подписку (100 ⭐)", callback_data="buy_sub")],
            [InlineKeyboardButton(text="🎟 Ввести промокод", callback_data="enter_promo")],
            [InlineKeyboardButton(text="👤 Мой профиль", callback_data="profile")],
            [
                InlineKeyboardButton(text="🆘 Поддержка", callback_data="support"),
                InlineKeyboardButton(text="ℹ️ Обо мне", callback_data="about"),
            ],
        ]
    )


def back_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="back_main")]
        ]
    )


# --- ОБРАБОТЧИКИ ---
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    upsert_user(message.from_user.id, message.from_user.username or "NoUsername")
    await message.answer(
        f"Привет, {message.from_user.first_name}! Добро пожаловать в бота.\nВыбери нужный раздел:",
        reply_markup=main_menu_kb(),
    )


@router.callback_query(F.data == "back_main")
async def cb_back_main(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        "Главное меню. Выбери нужный раздел:", reply_markup=main_menu_kb()
    )
    await callback.answer()


@router.callback_query(F.data == "about")
async def cb_about(callback: CallbackQuery):
    text = (
        "ℹ️ <b>Обо мне</b>\n\n"
        "Привет! Я создатель этого проекта.\n"
        "• Контакт: @твой_юзернейм\n"
        "• Здесь будет описание твоего канала, услуг или проекта."
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=back_kb())
    await callback.answer()


@router.callback_query(F.data == "profile")
async def cb_profile(callback: CallbackQuery):
    user = get_user(callback.from_user.id)
    sub_text = "❌ Не активна"
    if user and user[2]:
        until = datetime.fromisoformat(user[2])
        if until > datetime.now():
            sub_text = f"✅ Активна до {until.strftime('%d.%m.%Y %H:%M')}"

    text = (
        f"👤 <b>Ваш профиль</b>\n\n"
        f"🆔 ID: <code>{callback.from_user.id}</code>\n"
        f"📅 Подписка: {sub_text}"
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=back_kb())
    await callback.answer()


# --- ОПЛАТА TELEGRAM STARS ---
@router.callback_query(F.data == "buy_sub")
async def cb_buy_sub(callback: CallbackQuery):
    await callback.answer()
    prices = [LabeledPrice(label="Подписка на 30 дней", amount=STARS_PRICE)]
    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title="Подписка на 1 месяц",
        description="Полный доступ к функционалу и закрытым материалам на 30 дней.",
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
        f"🎉 Оплата прошла успешно! Спасибо за покупку.\n"
        f"Подписка активна до: <b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )
    await bot.send_message(
        ADMIN_ID,
        f"💰 <b>Новая оплата!</b>\n"
        f"Пользователь: @{message.from_user.username} (ID: <code>{message.from_user.id}</code>)\n"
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
                f"✅ Промокод активирован!\n"
                f"Вам выдана подписка на 1 месяц (до <b>{new_until.strftime('%d.%m.%Y %H:%M')}</b>).",
                parse_mode="HTML",
                reply_markup=main_menu_kb(),
            )
            await bot.send_message(
                ADMIN_ID,
                f"🎟 Активирован промокод <code>{PROMO_CODE}</code>!\n"
                f"Юзер: @{message.from_user.username} (ID: <code>{message.from_user.id}</code>)",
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
        f"От: @{message.from_user.username} (ID: <code>{message.from_user.id}</code>)\n\n"
        f"Текст:\n{message.text}",
        parse_mode="HTML",
        reply_markup=reply_kb,
    )
    await message.answer(
        "✅ Ваше сообщение отправлено в поддержку! Ожидайте ответа.",
        reply_markup=main_menu_kb(),
    )


# --- ОТВЕТ АДМИНА ---
@router.callback_query(F.data.startswith("reply_"))
async def cb_admin_reply(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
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
            f"💬 <b>Ответ от поддержки:</b>\n\n{message.text}",
            parse_mode="HTML",
        )
        await message.answer("✅ Ответ успешно отправлен пользователю!")
    except Exception as e:
        await message.answer(f"❌ Не удалось отправить сообщение: {e}")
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
    
