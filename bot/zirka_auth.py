"""
Одноразовый скрипт для генерации TG_SESSION_STRING,
чтобы бот мог сам заходить в @zirka_robot и считывать курс $DUCK без сторонних API.
Запуск: python zirka_auth.py
"""
import asyncio
from telethon import TelegramClient
from telethon.sessions import StringSession


async def main():
    api_id = int(input("Введите API_ID (с сайта my.telegram.org): ").strip())
    api_hash = input("Введите API_HASH (с сайта my.telegram.org): ").strip()

    async with TelegramClient(StringSession(), api_id, api_hash) as client:
        session_str = client.session.save()
        print("\n✅ Успешно! Скопируйте эту строку в файл .env в переменную TG_SESSION_STRING:\n")
        print(session_str)


if __name__ == "__main__":
    asyncio.run(main())
