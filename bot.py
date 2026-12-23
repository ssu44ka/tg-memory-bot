import asyncio
import logging
import os
import re
import sqlite3
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command
from aiogram.types import Message
from gigachat import GigaChat
from gigachat.models import Chat, Messages, MessagesRole

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
GIGACHAT_CREDENTIALS = os.getenv("GIGACHAT_CREDENTIALS")

if not BOT_TOKEN or not GIGACHAT_CREDENTIALS:
    raise ValueError("Ошибка: не найдены BOT_TOKEN или GIGACHAT_CREDENTIALS в файле .env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# Увеличенный таймаут (60 секунд) для стабильного соединения с Telegram
session = AiohttpSession(timeout=60)


bot = Bot(token=BOT_TOKEN, session=session)
dp = Dispatcher()
DB_PATH = "memory.db"


def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                fact_text TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()


def save_message(user_id: int, role: str, content: str):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO messages (user_id, role, content) VALUES (?, ?, ?)",
            (user_id, role, content)
        )
        conn.commit()


def save_fact(user_id: int, fact_text: str):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO facts (user_id, fact_text) VALUES (?, ?)",
            (user_id, fact_text)
        )
        conn.commit()


def get_all_facts(user_id: int) -> list[tuple[int, str]]:
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute(
            "SELECT id, fact_text FROM facts WHERE user_id = ? ORDER BY id ASC",
            (user_id,)
        )
        return cursor.fetchall()


def delete_fact(user_id: int, fact_id: int) -> bool:
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute(
            "DELETE FROM facts WHERE user_id = ? AND id = ?",
            (user_id, fact_id)
        )
        conn.commit()
        return cursor.rowcount > 0


def search_relevant_facts(user_id: int, query: str, top_k: int = 5) -> list[str]:
    all_facts = get_all_facts(user_id)
    if not all_facts:
        return []

    stop_words = {"как", "что", "где", "когда", "мой", "моя", "мое", "мои", "меня", "мне", "над", "про", "это"}
    query_words = [
        w[:5] for w in re.findall(r"[а-яёa-z0-9]+", query.lower())
        if len(w) > 2 and w not in stop_words
    ]

    scored_facts = []
    for _, fact_text in all_facts:
        fact_words = [w[:5] for w in re.findall(r"[а-яёa-z0-9]+", fact_text.lower()) if len(w) > 2]
        score = sum(1 for qw in query_words if any(qw in fw or fw in qw for fw in fact_words))
        if score > 0:
            scored_facts.append((score, fact_text))

    scored_facts.sort(key=lambda x: x[0], reverse=True)

    if not scored_facts and len(all_facts) <= 3:
        return [f[1] for f in all_facts]

    return [fact for _, fact in scored_facts[:top_k]]


def ask_gigachat(system_prompt: str, user_text: str) -> str:
    with GigaChat(credentials=GIGACHAT_CREDENTIALS, verify_ssl_certs=False) as giga:
        # Получаем список доступных моделей для вашего ключа и берём первую текстовую
        models_list = [m.id_ for m in giga.get_models().data if "GigaChat" in m.id_]
        chosen_model = models_list[0] if models_list else "GigaChat-2"

        payload = Chat(
            model=chosen_model,
            messages=[
                Messages(role=MessagesRole.SYSTEM, content=system_prompt),
                Messages(role=MessagesRole.USER, content=user_text),
            ],
            temperature=0.3,
        )
        response = giga.chat(payload)
        return response.choices[0].message.content.strip()


@dp.message(Command("start"))
async def cmd_start(message: Message):
    text = (
        "Привет! Я персональный ассистент с долговременной памятью.\n\n"
        "• Напиши «Запомни, что ...» или /remember <текст> — я сохраню факт.\n"
        "• Задай любой вопрос — я найду нужные факты и отвечу.\n"
        "• /facts — показать все факты.\n"
        "• /forget <номер> — удалить факт."
    )
    await message.answer(text)


@dp.message(Command("facts"))
async def cmd_facts(message: Message):
    facts = get_all_facts(message.from_user.id)
    if not facts:
        await message.answer("В моей памяти пока нет фактов о тебе.")
        return
    lines = [f"{fid}. {ftext}" for fid, ftext in facts]
    await message.answer("Вот что я о тебе помню:\n" + "\n".join(lines))


@dp.message(Command("forget"))
async def cmd_forget(message: Message):
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer("Укажи номер факта. Например: /forget 1")
        return
    fact_id = int(parts[1])
    if delete_fact(message.from_user.id, fact_id):
        await message.answer(f"Факт №{fact_id} удален из памяти.")
    else:
        await message.answer(f"Факт №{fact_id} не найден.")


@dp.message(Command("remember"))
async def cmd_remember(message: Message):
    fact = message.text.replace("/remember", "", 1).strip()
    if not fact:
        await message.answer("Напиши факт после команды, например: /remember я работаю над проектом Витрина")
        return
    save_fact(message.from_user.id, fact)
    save_message(message.from_user.id, "user", message.text)
    reply = f"Запомнил: «{fact}»"
    save_message(message.from_user.id, "assistant", reply)
    await message.answer(reply)


@dp.message(F.text)
async def handle_message(message: Message):
    user_id = message.from_user.id
    user_text = message.text.strip()
    save_message(user_id, "user", user_text)

    match = re.match(r"^запомни[,:\s]+(?:что\s+)?(.+)$", user_text, flags=re.IGNORECASE)
    if match:
        fact_to_save = match.group(1).strip()
        save_fact(user_id, fact_to_save)
        reply = f"Хорошо, я запомнил: «{fact_to_save}»."
        save_message(user_id, "assistant", reply)
        await message.answer(reply)
        return

    relevant_facts = search_relevant_facts(user_id, user_text)
    logging.info(f"User {user_id} | Вопрос: '{user_text}' | Найдено фактов: {relevant_facts}")

    if relevant_facts:
        facts_block = "\n".join(f"- {f}" for f in relevant_facts)
        system_prompt = (
            "Ты персональный Telegram-ассистент. Отвечай кратко, точно и по делу на русском языке. "
            "Используй следующие известные факты о пользователе, если они помогают ответить на вопрос:\n"
            f"{facts_block}"
        )
    else:
        system_prompt = (
            "Ты персональный Telegram-ассистент. Отвечай кратко и по делу на русском языке. "
            "Подходящих фактов о пользователе в базе не найдено."
        )

    try:
        bot_reply = await asyncio.to_thread(ask_gigachat, system_prompt, user_text)
    except Exception as e:
        logging.error(f"Ошибка GigaChat API: {e}")
        bot_reply = f"Ошибка GigaChat:\n{e}"

    save_message(user_id, "assistant", bot_reply)
    await message.answer(bot_reply)


async def main():
    init_db()
    logging.info("База данных инициализирована. Бот запущен!")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
