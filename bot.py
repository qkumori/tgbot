import os
import sqlite3
import logging
from datetime import datetime, date
from contextlib import closing

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ЗДЕСЬ вставь свой токен от @BotFather (между кавычками)
BOT_TOKEN = "8932250334:AAHkKPZaeKCmp7rs8F9fS8enr-RktLejkdY"

DB_PATH = os.getenv("DB_PATH", "p2p_bot.db")
DEFAULT_COMMISSION = float(os.getenv("DEFAULT_COMMISSION_PERCENT", "0"))

DATE_FORMAT = "%d.%m.%Y"

# Conversation states
CURRENCY, DATE, VOLUME, BUY, SELL = range(5)
ASK_DAY = 5
ASK_COMMISSION = 6


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def get_conn():
    return sqlite3.connect(DB_PATH)


def init_db():
    with closing(get_conn()) as conn, conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                currency TEXT NOT NULL,
                deal_date TEXT NOT NULL,
                volume_usdt REAL NOT NULL,
                buy_price REAL NOT NULL,
                sell_price REAL NOT NULL,
                profit_gross REAL NOT NULL,
                profit_net REAL NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                user_id INTEGER PRIMARY KEY,
                commission_percent REAL NOT NULL
            )
            """
        )


def get_commission(user_id: int) -> float:
    with closing(get_conn()) as conn:
        row = conn.execute(
            "SELECT commission_percent FROM settings WHERE user_id = ?", (user_id,)
        ).fetchone()
    return row[0] if row else DEFAULT_COMMISSION


def set_commission(user_id: int, percent: float):
    with closing(get_conn()) as conn, conn:
        conn.execute(
            """
            INSERT INTO settings (user_id, commission_percent)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET commission_percent = excluded.commission_percent
            """,
            (user_id, percent),
        )


def save_transaction(user_id, currency, deal_date, volume, buy, sell, profit_gross, profit_net):
    with closing(get_conn()) as conn, conn:
        conn.execute(
            """
            INSERT INTO transactions
            (user_id, currency, deal_date, volume_usdt, buy_price, sell_price,
             profit_gross, profit_net, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                currency,
                deal_date,
                volume,
                buy,
                sell,
                profit_gross,
                profit_net,
                datetime.now().isoformat(),
            ),
        )


def get_transactions_for_day(user_id: int, deal_date: str):
    with closing(get_conn()) as conn:
        rows = conn.execute(
            """
            SELECT currency, volume_usdt, buy_price, sell_price, profit_gross, profit_net
            FROM transactions
            WHERE user_id = ? AND deal_date = ?
            ORDER BY id
            """,
            (user_id, deal_date),
        ).fetchall()
    return rows


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_float(text: str) -> float:
    return float(text.replace(",", ".").replace(" ", ""))


def fmt(n: float) -> str:
    return f"{n:,.4f}".rstrip("0").rstrip(".").replace(",", " ")


def main_menu_keyboard():
    keyboard = [
        [InlineKeyboardButton("➕ Добавить сделку", callback_data="add")],
        [InlineKeyboardButton("📊 Прибыль за сегодня", callback_data="today")],
        [InlineKeyboardButton("📅 Прибыль за день", callback_data="byday")],
        [InlineKeyboardButton("⚙️ Комиссия на вывод", callback_data="commission")],
    ]
    return InlineKeyboardMarkup(keyboard)


async def show_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, text="Главное меню:"):
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=main_menu_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=main_menu_keyboard())


# ---------------------------------------------------------------------------
# /start and menu routing
# ---------------------------------------------------------------------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_menu(update, context, "Привет! Я веду учёт твоей прибыли по P2P-сделкам.\n\nВыбери действие:")
    return ConversationHandler.END


async def menu_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    choice = query.data

    if choice == "add":
        await query.edit_message_text("Какая валюта участвовала в сделке?",
                                        reply_markup=InlineKeyboardMarkup([
                                            [InlineKeyboardButton("BTC", callback_data="cur_BTC"),
                                             InlineKeyboardButton("USDT", callback_data="cur_USDT")]
                                        ]))
        return CURRENCY

    if choice == "today":
        await send_day_report(update, context, date.today().strftime(DATE_FORMAT), edit=True)
        return ConversationHandler.END

    if choice == "byday":
        await query.edit_message_text("Введи дату в формате ДД.ММ.ГГГГ (например 04.07.2026):")
        return ASK_DAY

    if choice == "commission":
        current = get_commission(query.from_user.id)
        await query.edit_message_text(
            f"Текущая комиссия на вывод: {fmt(current)}%\n\nВведи новое значение в % (например 1.5):"
        )
        return ASK_COMMISSION

    return ConversationHandler.END


# ---------------------------------------------------------------------------
# Add transaction flow
# ---------------------------------------------------------------------------

async def currency_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    currency = query.data.replace("cur_", "")
    context.user_data["currency"] = currency
    await query.edit_message_text(
        f"Валюта: {currency}\n\nВведи дату сделки в формате ДД.ММ.ГГГГ (или напиши \"сегодня\"):"
    )
    return DATE


async def date_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip().lower()
    if text in ("сегодня", "today"):
        deal_date = date.today().strftime(DATE_FORMAT)
    else:
        try:
            deal_date = datetime.strptime(text, DATE_FORMAT).strftime(DATE_FORMAT)
        except ValueError:
            await update.message.reply_text(
                "Не понял дату. Введи в формате ДД.ММ.ГГГГ (например 04.07.2026) или \"сегодня\":"
            )
            return DATE

    context.user_data["deal_date"] = deal_date
    await update.message.reply_text("Введи объём сделки в USDT:")
    return VOLUME


async def volume_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        volume = parse_float(update.message.text)
    except ValueError:
        await update.message.reply_text("Нужно число. Введи объём сделки в USDT:")
        return VOLUME

    context.user_data["volume"] = volume
    await update.message.reply_text("По какой цене купил?")
    return BUY


async def buy_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        buy_price = parse_float(update.message.text)
        if buy_price <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("Нужно положительное число. По какой цене купил?")
        return BUY

    context.user_data["buy_price"] = buy_price
    await update.message.reply_text("По какой цене продал?")
    return SELL


async def sell_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        sell_price = parse_float(update.message.text)
    except ValueError:
        await update.message.reply_text("Нужно число. По какой цене продал?")
        return SELL

    user_id = update.effective_user.id
    currency = context.user_data["currency"]
    deal_date = context.user_data["deal_date"]
    volume = context.user_data["volume"]
    buy_price = context.user_data["buy_price"]

    profit_percent = (sell_price - buy_price) / buy_price
    profit_gross = volume * profit_percent

    commission = get_commission(user_id)
    profit_net = profit_gross * (1 - commission / 100)

    save_transaction(user_id, currency, deal_date, volume, buy_price, sell_price,
                      profit_gross, profit_net)

    sign = "+" if profit_net >= 0 else ""
    await update.message.reply_text(
        "✅ Сделка сохранена!\n\n"
        f"Валюта: {currency}\n"
        f"Дата: {deal_date}\n"
        f"Объём: {fmt(volume)} USDT\n"
        f"Покупка: {fmt(buy_price)}\n"
        f"Продажа: {fmt(sell_price)}\n\n"
        f"Прибыль: {sign}{fmt(profit_net)} USDT (без комиссии: {sign}{fmt(profit_gross)} USDT)"
    )
    context.user_data.clear()
    await show_menu(update, context, "Что дальше?")
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# Day report
# ---------------------------------------------------------------------------

async def send_day_report(update: Update, context: ContextTypes.DEFAULT_TYPE, deal_date: str, edit: bool = False):
    user_id = update.effective_user.id
    rows = get_transactions_for_day(user_id, deal_date)

    if not rows:
        text = f"За {deal_date} сделок не найдено."
    else:
        lines = [f"📅 Отчёт за {deal_date}\n"]
        total_gross = 0.0
        total_net = 0.0
        for i, (currency, volume, buy, sell, p_gross, p_net) in enumerate(rows, 1):
            total_gross += p_gross
            total_net += p_net
            lines.append(
                f"{i}. {currency}: объём {fmt(volume)} USDT, "
                f"{fmt(buy)} → {fmt(sell)}, "
                f"прибыль {fmt(p_net)} USDT (без комиссии: {fmt(p_gross)} USDT)"
            )
        lines.append(
            f"\nИтого сделок: {len(rows)}"
            f"\nСуммарная прибыль: {fmt(total_net)} USDT (без комиссии: {fmt(total_gross)} USDT)"
        )
        text = "\n".join(lines)

    if edit and update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=main_menu_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=main_menu_keyboard())


async def day_requested(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    try:
        deal_date = datetime.strptime(text, DATE_FORMAT).strftime(DATE_FORMAT)
    except ValueError:
        await update.message.reply_text(
            "Не понял дату. Введи в формате ДД.ММ.ГГГГ (например 04.07.2026):"
        )
        return ASK_DAY

    await send_day_report(update, context, deal_date)
    return ConversationHandler.END


async def commission_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        percent = parse_float(update.message.text)
    except ValueError:
        await update.message.reply_text("Нужно число, например 1.5. Введи комиссию в %:")
        return ASK_COMMISSION

    set_commission(update.effective_user.id, percent)
    await update.message.reply_text(f"Комиссия на вывод обновлена: {fmt(percent)}%")
    await show_menu(update, context, "Что дальше?")
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# Direct commands (без меню)
# ---------------------------------------------------------------------------

async def profit_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/profit ДД.ММ.ГГГГ  -- быстрый запрос прибыли за конкретный день"""
    if context.args:
        text = context.args[0]
        try:
            deal_date = datetime.strptime(text, DATE_FORMAT).strftime(DATE_FORMAT)
        except ValueError:
            await update.message.reply_text("Формат: /profit 04.07.2026")
            return
    else:
        deal_date = date.today().strftime(DATE_FORMAT)

    await send_day_report(update, context, deal_date)


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Отменено.")
    await show_menu(update, context)
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# App wiring
# ---------------------------------------------------------------------------

def main():
    if BOT_TOKEN == "ВСТАВЬ_СЮДА_СВОЙ_ТОКЕН" or not BOT_TOKEN.strip():
        raise SystemExit(
            "Токен не задан! Открой bot.py, найди строку "
            "BOT_TOKEN = \"ВСТАВЬ_СЮДА_СВОЙ_ТОКЕН\" и вставь свой настоящий токен от @BotFather."
        )

    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(menu_router, pattern="^(add|today|byday|commission)$"),
        ],
        states={
            CURRENCY: [CallbackQueryHandler(currency_chosen, pattern="^cur_(BTC|USDT)$")],
            DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, date_entered)],
            VOLUME: [MessageHandler(filters.TEXT & ~filters.COMMAND, volume_entered)],
            BUY: [MessageHandler(filters.TEXT & ~filters.COMMAND, buy_entered)],
            SELL: [MessageHandler(filters.TEXT & ~filters.COMMAND, sell_entered)],
            ASK_DAY: [MessageHandler(filters.TEXT & ~filters.COMMAND, day_requested)],
            ASK_COMMISSION: [MessageHandler(filters.TEXT & ~filters.COMMAND, commission_entered)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("menu", start))
    app.add_handler(CommandHandler("profit", profit_command))
    app.add_handler(conv)

    logger.info("Bot started")
    app.run_polling()


if __name__ == "__main__":
    main()
