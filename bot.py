"""Telegram bot entry point for Vælori Translator 2.0."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
from pathlib import Path
from dotenv import load_dotenv
from telegram import BotCommand, Update
from telegram.constants import ChatAction
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from bot_utils import command_payload, split_message
from vaelori_engine import VaeloriEngine

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

APP_VERSION = "2.0.0"
try:
    MAX_INPUT_CHARS = int(os.getenv("MAX_INPUT_CHARS", "12000"))
except ValueError as exc:
    raise SystemExit("MAX_INPUT_CHARS должен быть целым числом.") from exc
if not 1 <= MAX_INPUT_CHARS <= 100_000:
    raise SystemExit("MAX_INPUT_CHARS должен быть в диапазоне от 1 до 100000.")
LOG_LEVEL_NAME = os.getenv("LOG_LEVEL", "INFO").upper()
LOG_LEVEL = getattr(logging, LOG_LEVEL_NAME, logging.INFO)

logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
LOG = logging.getLogger("vaelori_bot")


def get_engine() -> VaeloriEngine:
    """Load language data once at startup and require real Russian morphology."""
    data_file = os.getenv("VAELORI_DATA_FILE")
    csv_file = os.getenv("VAELORI_CSV_FILE")
    allow_degraded = os.getenv("ALLOW_DEGRADED_MORPHOLOGY", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }
    engine = VaeloriEngine(
        data_path=data_file or None,
        csv_path=csv_file or None,
        require_morphology=not allow_degraded,
    )
    return engine


def engine_from_context(context: ContextTypes.DEFAULT_TYPE) -> VaeloriEngine:
    engine = context.application.bot_data.get("engine")
    if not isinstance(engine, VaeloriEngine):
        raise RuntimeError("Переводческий движок не загружен.")
    return engine


async def send_result(update: Update, translated: str) -> None:
    message = update.effective_message
    if message is None:
        return
    for part in split_message(translated):
        await message.reply_text(part, disable_web_page_preview=True)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    await message.reply_text(
        "Привет! Я Vælori Translator — переводчик между русским и вэлорским.\n\n"
        "Направления:\n"
        "• Просто отправь сообщение на Vælori — переведу на русский.\n"
        "• Начни сообщение с /t — переведу с русского на Vælori.\n\n"
        "Примеры:\n"
        "Na ka selen ta. → Я люблю тебя.\n"
        "/t Я люблю тебя. → Na ka selen ta.\n\n"
        "Команды: /t, /lookup, /status, /about, /help.\n\n"
        "Подсказка: в группах Telegram может скрывать обычные сообщения от ботов. "
        "Для перевода всех сообщений нужно отключить Privacy Mode через @BotFather."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await start(update, context)


async def translate_to_vaelori(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or not message.text:
        return
    source = command_payload(message.text, "t")
    if not source:
        await message.reply_text("Напиши текст после команды, например:\n/t Я люблю тебя.")
        return
    if len(source) > MAX_INPUT_CHARS:
        await message.reply_text(f"Текст слишком длинный. Максимум — {MAX_INPUT_CHARS:,} символов.".replace(",", " "))
        return

    await context.bot.send_chat_action(chat_id=message.chat_id, action=ChatAction.TYPING)
    try:
        engine = engine_from_context(context)
        result = await asyncio.to_thread(engine.translate_ru_to_vaelori, source)
        await send_result(update, result)
    except Exception:  # noqa: BLE001
        LOG.exception("Russian → Vælori translation failed")
        await message.reply_text("Не удалось выполнить перевод. Попробуй отправить текст ещё раз.")


async def translate_to_russian(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or not message.text or (message.from_user and message.from_user.is_bot):
        return
    source = message.text.strip()
    if not source:
        return
    if len(source) > MAX_INPUT_CHARS:
        await message.reply_text(f"Текст слишком длинный. Максимум — {MAX_INPUT_CHARS:,} символов.".replace(",", " "))
        return

    # Telegram normally routes /t to CommandHandler; this covers pasted literals
    # such as `/t ...` sent in a code block or through a client without command metadata.
    if re.match(r"^/t(?:@\w+)?(?:\s|$)", source, flags=re.IGNORECASE):
        source = command_payload(source, "t")
        if not source:
            await message.reply_text("Напиши русский текст после /t.")
            return
        translate = "ru"
    else:
        translate = "va"

    await context.bot.send_chat_action(chat_id=message.chat_id, action=ChatAction.TYPING)
    try:
        engine = engine_from_context(context)
        if translate == "ru":
            result = await asyncio.to_thread(engine.translate_ru_to_vaelori, source)
        else:
            result = await asyncio.to_thread(engine.translate_vaelori_to_ru, source)
        await send_result(update, result)
    except Exception:  # noqa: BLE001
        LOG.exception("Vælori → Russian translation failed")
        await message.reply_text("Не удалось выполнить перевод. Попробуй отправить текст ещё раз.")


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    stats = engine_from_context(context).stats()
    text = (
        f"Vælori Translator {APP_VERSION}\n"
        f"Версия словаря: {stats['version']}\n"
        f"Всего записей: {stats['dictionary_entries']:,}\n"
        f"Основная лексика: {stats['canonical_entries']:,}\n"
        f"Автоматически созданные соответствия: {stats['coined_entries']:,}\n"
        f"Имена/отчества (транслитерация): {stats['proper_name_entries']:,}\n"
        f"Служебные слова: {stats['function_words']}\n"
        f"Числительные: {stats['numerals']}\n"
        f"Морфология: {stats['morphology']}"
    ).replace(",", " ")
    if stats["morphology"] != "pymorphy3":
        text += "\nВнимание: морфологический анализатор недоступен; склонения могут обрабатываться неточно."
    text += "\n\nПримечание: автоматически созданные словарные соответствия пока не прошли полную семантическую редактуру."
    await message.reply_text(text)


async def about(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    await message.reply_text(
        f"Vælori Translator {APP_VERSION}\n\n"
        "Детерминированный словарно-грамматический переводчик русский ↔ Vælori.\n"
        "Русские словоформы разбираются pymorphy3; времена, число и служебные слова Vælori — правилами языка.\n\n"
        "Важно: часть большой лексики Vælori 1.1 создана автоматически по орфографическим заголовкам и ещё требует семантической редакторской проверки. "
        "Поэтому перевод может быть грамматически обработан, но отдельные слова могут иметь предварительные соответствия."
    )


async def lookup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or not message.text:
        return
    term = command_payload(message.text, "lookup")
    if not term:
        await message.reply_text("Напиши слово для поиска: /lookup maren или /lookup вода")
        return
    if len(term.split()) > 1:
        await message.reply_text("Пока поиск работает по одному слову. Попробуй без пробелов.")
        return
    entry = engine_from_context(context).describe(term)
    if not entry:
        await message.reply_text(
            "Слово не найдено в словаре. Для русского слова попробуй проверить начальную форму; "
            "неизвестные имена при переводе транслитерируются автоматически."
        )
        return
    status_label = {
        "canonical-v1.0": "основная лексика Vælori 1.0",
        "coined-v1.1": "автоматически созданное соответствие Vælori 1.1",
        "transliteration": "имя / отчество: используется транслитерация",
    }.get(str(entry.get("status")), str(entry.get("status")))
    reply = (
        f"{entry['term']}\n"
        f"Vælori: {entry['vaelori']}\n"
        f"Русское значение: {entry['russian']}\n"
        f"Часть речи: {entry['part_of_speech']}\n"
        f"Тип записи: {status_label}"
    )
    if entry.get("source_pages"):
        reply += f"\nСтраница источника: {entry['source_pages']}"
    await message.reply_text(reply)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    if error is not None:
        LOG.error("Unhandled Telegram update error", exc_info=(type(error), error, error.__traceback__))
    else:
        LOG.error("Unhandled Telegram update error without exception details")
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("Произошла внутренняя ошибка. Попробуй повторить запрос позже.")
        except TelegramError:
            LOG.debug("Could not send an error notice to the user", exc_info=True)


async def post_init(application: Application) -> None:
    commands = [
        BotCommand("start", "Начать работу с переводчиком"),
        BotCommand("help", "Инструкция по использованию"),
        BotCommand("t", "Перевести русский текст на Vælori"),
        BotCommand("lookup", "Найти слово в словаре"),
        BotCommand("status", "Статистика словаря и движка"),
        BotCommand("about", "О переводчике и качестве словаря"),
    ]
    await application.bot.set_my_commands(commands)


def run_check() -> int:
    try:
        engine = get_engine()
    except Exception as exc:  # noqa: BLE001
        print(f"Проверка не пройдена: {exc}")
        return 1
    stats = engine.stats()
    print(f"Vælori Translator {APP_VERSION}: OK")
    print(f"Словарных записей: {stats['dictionary_entries']}")
    print(f"Морфология: {stats['morphology']}")
    print(f"Данные: {stats['data_source']}")
    print("Пробный перевод: /t Я люблю тебя. →", engine.translate_ru_to_vaelori("Я люблю тебя."))
    print("Обратный перевод: Na ka selen ta. →", engine.translate_vaelori_to_ru("Na ka selen ta."))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Vælori Russian ↔ Vælori Telegram bot")
    parser.add_argument("--check", action="store_true", help="Проверить файлы словаря и зависимости без запуска Telegram")
    args = parser.parse_args()
    if args.check:
        raise SystemExit(run_check())

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or token == "PASTE_YOUR_BOT_TOKEN_HERE":
        raise SystemExit(
            "Не задан TELEGRAM_BOT_TOKEN. Скопируй .env.example в .env и вставь токен, полученный у @BotFather."
        )

    engine = get_engine()
    app = Application.builder().token(token).post_init(post_init).build()
    app.bot_data["engine"] = engine
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("t", translate_to_vaelori))
    app.add_handler(CommandHandler("lookup", lookup))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("about", about))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, translate_to_russian))
    app.add_error_handler(error_handler)

    LOG.info("Starting Vælori Translator %s; %s entries; morphology=%s", APP_VERSION, len(engine.dictionary), engine.morph_available)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)


if __name__ == "__main__":
    main()
