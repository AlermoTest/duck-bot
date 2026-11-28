import asyncio
import json
import logging
import os
import re
import urllib.parse
from datetime import datetime
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Message,
    WebAppInfo,
)
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("duck_bot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "4Iter221").strip()
PORT = int(os.getenv("PORT", "8080"))
ZIRKA_BOT_USERNAME = os.getenv("ZIRKA_BOT_USERNAME", "zirka_robot").strip().lstrip("@")
ZIRKA_REF = os.getenv("ZIRKA_REF", "ref_duck").strip()

# Telethon credentials for direct auto-parsing from @zirka_robot Mini App
TG_API_ID = os.getenv("TG_API_ID", "").strip()
TG_API_HASH = os.getenv("TG_API_HASH", "").strip()
TG_SESSION_STRING = os.getenv("TG_SESSION_STRING", "").strip()

BASE_DIR = Path(__file__).resolve().parent
MINIAPP_PATH = BASE_DIR.parent / "miniapp" / "index.html"
if not MINIAPP_PATH.exists():
    MINIAPP_PATH = BASE_DIR / "miniapp" / "index.html"

DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
STATE_FILE = DATA_DIR / "state.json"

DEFAULT_STATE = {
    "bot_active": True,
    "price_stars": 0.3420,
    "change_24h": 12.40,
    "last_sync": "Ожидание синхронизации",
    "users": [],
    "authorized_admins": [],
    "history": [
        {"t": "10:00", "p": 0.2980},
        {"t": "12:00", "p": 0.3120},
        {"t": "14:00", "p": 0.3215},
        {"t": "16:00", "p": 0.3345},
        {"t": "18:00", "p": 0.3420},
    ],
    "news": [
        {
            "id": "n1",
            "category": "Zirka",
            "title": "Торги $DUCK запущены в Zirka за Telegram Stars ⭐",
            "excerpt": "Покупайте и продавайте $DUCK напрямую в @zirka_robot с мгновенным исполнением.",
            "body": "Официальный пул ликвидности $DUCK доступен в Zirka (@zirka_robot?startapp=ref_duck).\n\nГрафик в реальном времени синхронизируется с данными торгов.",
            "date": "Сегодня",
            "pinned": True,
        }
    ],
}


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            for k, v in DEFAULT_STATE.items():
                data.setdefault(k, v)
            return data
        except Exception as e:
            logger.error("Failed to read state.json: %s", e)
    save_state(DEFAULT_STATE)
    return json.loads(json.dumps(DEFAULT_STATE))


def save_state(data: dict) -> None:
    STATE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


APP_STATE = load_state()


def register_user(user_id: int) -> None:
    if user_id not in APP_STATE["users"]:
        APP_STATE["users"].append(user_id)
        save_state(APP_STATE)


def is_admin(user_id: int) -> bool:
    return user_id in APP_STATE.get("authorized_admins", [])


def update_price_point(new_stars: float, source_label: str = "Zirka", custom_history: list | None = None) -> None:
    if new_stars <= 0:
        return
    now_str = datetime.now().strftime("%H:%M")

    if custom_history and len(custom_history) >= 2:
        APP_STATE["history"] = custom_history[-48:]
    else:
        APP_STATE["history"].append({"t": now_str, "p": round(new_stars, 6)})
        if len(APP_STATE["history"]) > 48:
            APP_STATE["history"] = APP_STATE["history"][-48:]

    old_first = APP_STATE["history"][0]["p"] if APP_STATE["history"] else new_stars
    change = ((new_stars - old_first) / max(0.00001, old_first)) * 100.0

    APP_STATE["price_stars"] = round(new_stars, 6)
    APP_STATE["change_24h"] = round(change, 2)
    APP_STATE["last_sync"] = f"{source_label} ({now_str})"
    save_state(APP_STATE)


def _extract_duck_from_json(node) -> tuple[float | None, list | None]:
    """Recursively searches JSON response from Zirka WebApp for $DUCK price and history."""
    price_keys = (
        "price_stars",
        "priceStars",
        "stars_price",
        "starsPrice",
        "current_price",
        "currentPrice",
        "last_price",
        "lastPrice",
        "price",
        "rate",
        "cost",
        "value",
    )
    history_keys = ("history", "candles", "chart", "prices", "points", "ohlc")

    def parse_history(raw_list) -> list | None:
        if not isinstance(raw_list, list) or len(raw_list) < 2:
            return None
        parsed = []
        for idx, item in enumerate(raw_list[-48:]):
            if isinstance(item, (int, float)) and item > 0:
                parsed.append({"t": f"#{idx + 1}", "p": round(float(item), 6)})
            elif isinstance(item, dict):
                val = None
                for k in ("close", "c", "price", "p", "value", "y", "rate"):
                    if isinstance(item.get(k), (int, float)) and item[k] > 0:
                        val = float(item[k])
                        break
                if val is not None:
                    ts = item.get("time") or item.get("t") or item.get("timestamp") or item.get("date")
                    if isinstance(ts, (int, float)):
                        if ts > 1e11:
                            ts = ts / 1000.0
                        t_label = datetime.fromtimestamp(ts).strftime("%H:%M")
                    elif isinstance(ts, str) and ts:
                        t_label = ts[-5:] if len(ts) >= 5 else ts
                    else:
                        t_label = f"#{idx + 1}"
                    parsed.append({"t": t_label, "p": round(val, 6)})
        return parsed if len(parsed) >= 2 else None

    if isinstance(node, dict):
        blob = " ".join(str(v) for v in node.values() if isinstance(v, (str, int, float))).lower()
        is_duck = any(marker in blob for marker in ("duck", "ref_duck", "$duck"))
        if is_duck:
            found_price = None
            for pk in price_keys:
                v = node.get(pk)
                if isinstance(v, (int, float)) and 0 < v < 1_000_000:
                    found_price = float(v)
                    break
                if isinstance(v, str):
                    try:
                        fv = float(v.replace(",", "."))
                        if 0 < fv < 1_000_000:
                            found_price = fv
                            break
                    except ValueError:
                        pass
            found_hist = None
            for hk in history_keys:
                if hk in node:
                    found_hist = parse_history(node[hk])
                    if found_hist:
                        break
            if found_price is not None:
                return found_price, found_hist

        for v in node.values():
            p, h = _extract_duck_from_json(v)
            if p is not None:
                return p, h

    elif isinstance(node, list):
        for item in node:
            p, h = _extract_duck_from_json(item)
            if p is not None:
                return p, h

    return None, None


# ==========================================
# DIRECT ZIRKA MINI APP PARSER (TELETHON WEBVIEW)
# ==========================================
async def sync_from_zirka_direct() -> tuple[bool, str]:
    """
    Opens @zirka_robot Mini App WebView session via Telethon (RequestWebViewRequest /
    RequestAppWebViewRequest), extracts tgWebAppData (initData), and reads $DUCK
    price & chart directly from the Mini App backend/bundle.
    """
    if not (TG_API_ID and TG_API_HASH and TG_SESSION_STRING):
        return False, "Telethon не настроен (укажите TG_API_ID, TG_API_HASH, TG_SESSION_STRING в Render)"

    try:
        from telethon import TelegramClient, functions, types
        from telethon.sessions import StringSession

        clean_session = "".join(TG_SESSION_STRING.split())
        webview_url = ""

        async with TelegramClient(StringSession(clean_session), int(TG_API_ID), TG_API_HASH) as client:
            entity = await client.get_entity(ZIRKA_BOT_USERNAME)
            input_user = await client.get_input_entity(entity)

            # 1. Discover WebApp URL from bot info or recent inline buttons
            discovered_url = ""
            try:
                full = await client(functions.users.GetFullUserRequest(input_user))
                bot_info = getattr(full.full_user, "bot_info", None)
                menu_btn = getattr(bot_info, "menu_button", None)
                if menu_btn and getattr(menu_btn, "url", ""):
                    discovered_url = menu_btn.url
            except Exception as e:
                logger.info("GetFullUserRequest check: %s", e)

            if not discovered_url:
                msgs = await client.get_messages(entity, limit=6)
                for m in msgs:
                    if m.reply_markup and getattr(m.reply_markup, "rows", None):
                        for row in m.reply_markup.rows:
                            for btn in row.buttons:
                                btn_cls = type(btn).__name__
                                btn_url = getattr(btn, "url", "")
                                if btn_url and ("WebView" in btn_cls or btn_url.startswith("http")):
                                    discovered_url = btn_url
                                    break
                            if discovered_url:
                                break
                    if discovered_url:
                        break

            # 2. Request authenticated WebView session URL with tgWebAppData
            if discovered_url and hasattr(functions.messages, "RequestWebViewRequest"):
                try:
                    res = await client(
                        functions.messages.RequestWebViewRequest(
                            peer=entity,
                            bot=input_user,
                            platform="android",
                            url=discovered_url,
                            start_param=ZIRKA_REF,
                        )
                    )
                    webview_url = getattr(res, "url", "") or ""
                except Exception as e:
                    logger.info("RequestWebViewRequest failed: %s", e)

            if (
                not webview_url
                and hasattr(functions.messages, "RequestAppWebViewRequest")
                and hasattr(types, "InputBotAppShortName")
            ):
                for short_name in ("app", "zirka", "main", "trade", "web", "miniapp"):
                    try:
                        res = await client(
                            functions.messages.RequestAppWebViewRequest(
                                peer=entity,
                                app=types.InputBotAppShortName(bot_id=input_user, short_name=short_name),
                                start_param=ZIRKA_REF,
                                platform="android",
                            )
                        )
                        webview_url = getattr(res, "url", "") or ""
                        if webview_url:
                            break
                    except Exception:
                        continue

            if not webview_url and discovered_url:
                webview_url = discovered_url

        if not webview_url:
            return False, f"Не удалось открыть WebView @{ZIRKA_BOT_USERNAME} (проверьте ZIRKA_BOT_USERNAME)"

        parsed = urllib.parse.urlparse(webview_url)
        frag_params = urllib.parse.parse_qs(parsed.fragment)
        init_data = frag_params.get("tgWebAppData", [""])[0]
        base_page_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if parsed.query:
            base_page_url += f"?{parsed.query}"
        origin = f"{parsed.scheme}://{parsed.netloc}"

        headers = {
            "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36",
            "Accept": "application/json, text/html, */*",
            "Referer": base_page_url,
            "Origin": origin,
        }
        if init_data:
            headers["Authorization"] = f"tma {init_data}"
            headers["X-Telegram-Init-Data"] = init_data
            headers["X-Init-Data"] = init_data

        candidate_endpoints = {
            f"{origin}/api/tokens",
            f"{origin}/api/coins",
            f"{origin}/api/market",
            f"{origin}/api/assets",
            f"{origin}/api/tokens/duck",
            f"{origin}/api/coins/duck",
            f"{origin}/api/v1/tokens",
            f"{origin}/api/v1/coins",
        }

        async with ClientSession(timeout=ClientTimeout(total=15), headers=headers) as http:
            # Fetch Mini App HTML and inspect embedded JSON or JS bundle routes
            try:
                async with http.get(base_page_url) as resp:
                    html = await resp.text(errors="ignore")

                    # Check embedded JSON script tags (__NEXT_DATA__, etc.)
                    for json_blob in re.findall(
                        r'<script[^>]+type=["\']application/json["\'][^>]*>(.*?)</script>',
                        html,
                        re.IGNORECASE | re.DOTALL,
                    ):
                        try:
                            parsed_blob = json.loads(json_blob)
                            price, hist = _extract_duck_from_json(parsed_blob)
                            if price is not None and price > 0:
                                update_price_point(price, "Zirka WebApp", hist)
                                return True, f"Курс $DUCK обновлён из Zirka: {price:.4f} ⭐"
                        except Exception:
                            pass

                    inline_match = re.search(
                        r"(?:duck|ref_duck)[^\{\}]{0,220}?(?:price|rate|stars)[\"']?\s*[:=]\s*[\"']?([0-9]+(?:\.[0-9]+)?)",
                        html,
                        re.IGNORECASE,
                    )
                    if inline_match:
                        val = float(inline_match.group(1))
                        if 0 < val < 1_000_000:
                            update_price_point(val, "Zirka WebApp")
                            return True, f"Курс $DUCK обновлён из Zirka Mini App: {val:.4f} ⭐"

                    # Discover JS bundle URLs and extract API endpoints
                    script_srcs = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', html, re.IGNORECASE)
                    for src in script_srcs[:5]:
                        js_url = urllib.parse.urljoin(base_page_url, src)
                        try:
                            async with http.get(js_url) as js_resp:
                                if js_resp.status == 200:
                                    js_text = await js_resp.text(errors="ignore")
                                    for api_rel in re.findall(r'["\'](/api/[a-zA-Z0-9_/\-]+)["\']', js_text):
                                        if "{" not in api_rel and len(api_rel) < 60:
                                            candidate_endpoints.add(f"{origin}{api_rel}")
                        except Exception:
                            continue
            except Exception as e:
                logger.warning("Failed to fetch Zirka WebApp HTML: %s", e)

            # Query discovered API endpoints using authenticated initData
            for ep in sorted(candidate_endpoints):
                try:
                    async with http.get(ep) as api_resp:
                        if api_resp.status != 200:
                            continue
                        ctype = api_resp.headers.get("Content-Type", "")
                        raw_txt = await api_resp.text(errors="ignore")
                        if "json" in ctype or raw_txt.lstrip().startswith(("{", "[")):
                            data = json.loads(raw_txt)
                            price, hist = _extract_duck_from_json(data)
                            if price is not None and price > 0:
                                update_price_point(price, "Zirka WebApp", hist)
                                return True, f"Курс $DUCK обновлён из Zirka: {price:.4f} ⭐"
                except Exception:
                    continue

        return False, f"WebApp Zirka открыт ({origin}), но эндпоинт цены $DUCK не совпал со стандартным — обновите цену через /setprice или пришлите скрин карточки монеты"
    except Exception as e:
        logger.error("Zirka WebView sync error: %s", e)
        return False, f"Ошибка синхронизации Zirka: {e}"


async def background_zirka_worker():
    while True:
        await asyncio.sleep(300)  # every 5 minutes
        if APP_STATE.get("bot_active") and TG_SESSION_STRING:
            await sync_from_zirka_direct()


# ==========================================
# TELEGRAM BOT (AIOGRAM 3)
# ==========================================
router = Router()


class AdminStates(StatesGroup):
    waiting_password = State()
    broadcast_text = State()
    broadcast_photo = State()
    broadcast_button = State()
    news_category = State()
    news_title = State()
    news_body = State()


def main_user_keyboard() -> InlineKeyboardMarkup:
    rows = []
    if WEBAPP_URL:
        rows.append([
            InlineKeyboardButton(
                text="🚀 Открыть $DUCK App",
                web_app=WebAppInfo(url=WEBAPP_URL),
            )
        ])
    rows.append([
        InlineKeyboardButton(
            text="⭐ Торговать $DUCK в Zirka",
            url=f"https://t.me/{ZIRKA_BOT_USERNAME}?startapp={ZIRKA_REF}",
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_menu_keyboard() -> InlineKeyboardMarkup:
    status_label = "⏸ Пауза бота" if APP_STATE.get("bot_active") else "▶️ Запустить бота"
    rows = [
        [
            InlineKeyboardButton(text=status_label, callback_data="adm_toggle_bot"),
            InlineKeyboardButton(text="🔄 Синхр. Zirka", callback_data="adm_sync_zirka"),
        ],
        [
            InlineKeyboardButton(text="📢 Рассылка всем", callback_data="adm_broadcast"),
            InlineKeyboardButton(text="📰 Опубликовать новость", callback_data="adm_post_news"),
        ],
        [
            InlineKeyboardButton(text="📊 Статистика", callback_data="adm_stats"),
            InlineKeyboardButton(text="📱 Обновить кнопку меню", callback_data="adm_set_menu"),
        ],
    ]
    if WEBAPP_URL:
        rows.append([
            InlineKeyboardButton(
                text="🌐 Открыть Mini App",
                web_app=WebAppInfo(url=WEBAPP_URL),
            )
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def execute_broadcast(bot: Bot, text: str, photo: str = "", btn_text: str = "", btn_url: str = "") -> tuple[int, int]:
    users = list(APP_STATE.get("users", []))
    sent = 0
    failed = 0
    markup = None
    if btn_text and btn_url:
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text=btn_text, url=btn_url)]]
        )

    for uid in users:
        try:
            if photo:
                await bot.send_photo(chat_id=uid, photo=photo, caption=text, reply_markup=markup)
            else:
                await bot.send_message(chat_id=uid, text=text, reply_markup=markup, disable_web_page_preview=True)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)
    return sent, failed


@router.message(CommandStart())
async def cmd_start(message: Message):
    register_user(message.from_user.id)
    if not APP_STATE.get("bot_active") and not is_admin(message.from_user.id):
        await message.answer("⏸ Бот временно на техническом обслуживании. Попробуйте позже.")
        return

    price = APP_STATE.get("price_stars", 0.3420)
    change = APP_STATE.get("change_24h", 0.0)
    sign = "+" if change >= 0 else ""

    text = (
        f"🦆 <b>Добро пожаловать в официальный бот $DUCK!</b>\n\n"
        f"💰 Текущий курс: <b>{price:.4f} ⭐</b> ({sign}{change:.2f}%)\n"
        f"📈 Источник котировок: <b>@zirka_robot</b>\n\n"
        f"Нажмите кнопку ниже, чтобы открыть Mini App с живым графиком и новостями:"
    )
    await message.answer(text, reply_markup=main_user_keyboard())


@router.message(Command("sync"))
async def cmd_sync(message: Message):
    if not is_admin(message.from_user.id):
        return
    wait_msg = await message.answer("🔄 Открываю WebApp @zirka_robot и считываю курс $DUCK...")
    ok, msg = await sync_from_zirka_direct()
    await wait_msg.edit_text(("✅ " if ok else "ℹ️ ") + msg)


@router.message(Command("setprice"))
async def cmd_setprice(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Использование: <code>/setprice 0.3510</code>")
        return
    try:
        val = float(parts[1].replace(",", "."))
        update_price_point(val, "Zirka Sync")
        await message.answer(f"✅ Курс $DUCK обновлён на графике: <b>{val:.4f} ⭐</b>")
    except ValueError:
        await message.answer("❌ Укажите число, например: <code>/setprice 0.3510</code>")


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext):
    register_user(message.from_user.id)
    if is_admin(message.from_user.id):
        await state.clear()
        await message.answer("🤖 <b>Панель управления ботом $DUCK</b>", reply_markup=admin_menu_keyboard())
        return
    await state.set_state(AdminStates.waiting_password)
    await message.answer("🔐 Введите пароль администратора:")


@router.message(AdminStates.waiting_password)
async def process_admin_password(message: Message, state: FSMContext):
    if (message.text or "").strip() == ADMIN_PASSWORD:
        if message.from_user.id not in APP_STATE["authorized_admins"]:
            APP_STATE["authorized_admins"].append(message.from_user.id)
            save_state(APP_STATE)
        await state.clear()
        try:
            await message.delete()
        except Exception:
            pass
        await message.answer("✅ Доступ разрешён.\n\n🤖 <b>Панель управления ботом $DUCK</b>", reply_markup=admin_menu_keyboard())
    else:
        await message.answer("❌ Неверный пароль. Попробуйте снова или отправьте /start.")


@router.callback_query(F.data == "adm_toggle_bot")
async def cb_toggle_bot(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    APP_STATE["bot_active"] = not APP_STATE.get("bot_active", True)
    save_state(APP_STATE)
    status = "активен ▶️" if APP_STATE["bot_active"] else "на паузе ⏸"
    await call.answer(f"Бот теперь {status}")
    await call.message.edit_reply_markup(reply_markup=admin_menu_keyboard())


@router.callback_query(F.data == "adm_sync_zirka")
async def cb_sync_zirka(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    await call.answer("Синхронизация с Mini App @zirka_robot...")
    ok, msg = await sync_from_zirka_direct()
    await call.message.answer(("✅ " if ok else "ℹ️ ") + msg)


@router.callback_query(F.data == "adm_stats")
async def cb_stats(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    await call.answer()
    text = (
        f"📊 <b>Статистика $DUCK Bot</b>\n\n"
        f"• Статус: <b>{'Активен 24/7' if APP_STATE.get('bot_active') else 'На паузе'}</b>\n"
        f"• Пользователей в базе: <b>{len(APP_STATE.get('users', []))}</b>\n"
        f"• Опубликовано новостей: <b>{len(APP_STATE.get('news', []))}</b>\n"
        f"• Текущий курс: <b>{APP_STATE.get('price_stars', 0):.4f} ⭐</b>\n"
        f"• Последняя синхронизация: <b>{APP_STATE.get('last_sync')}</b>"
    )
    await call.message.answer(text)


@router.callback_query(F.data == "adm_set_menu")
async def cb_set_menu(call: CallbackQuery, bot: Bot):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    if not WEBAPP_URL:
        await call.answer("WEBAPP_URL не задан в настройках", show_alert=True)
        return
    await bot.set_chat_menu_button(
        menu_button=MenuButtonWebApp(text="$DUCK App", web_app=WebAppInfo(url=WEBAPP_URL))
    )
    await call.answer("✅ Кнопка меню Telegram обновлена!", show_alert=True)


# --- BROADCAST WIZARD IN BOT ---
@router.callback_query(F.data == "adm_broadcast")
async def cb_start_broadcast(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    await call.answer()
    await state.set_state(AdminStates.broadcast_text)
    await call.message.answer(
        f"📢 <b>Рассылка по всем пользователям ({len(APP_STATE.get('users', []))} чел.)</b>\n\n"
        f"Отправьте текст сообщения (можно с HTML-разметкой <code>&lt;b&gt;</code>, <code>&lt;i&gt;</code>):"
    )


@router.message(AdminStates.broadcast_text)
async def bc_step_text(message: Message, state: FSMContext):
    await state.update_data(bc_text=message.html_text or message.text or "")
    await state.set_state(AdminStates.broadcast_photo)
    await message.answer("🖼 Отправьте картинку для рассылки или напишите <code>-</code> чтобы пропустить:")


@router.message(AdminStates.broadcast_photo)
async def bc_step_photo(message: Message, state: FSMContext):
    photo_id = ""
    if message.photo:
        photo_id = message.photo[-1].file_id
    elif (message.text or "").strip() != "-":
        photo_id = (message.text or "").strip()
    await state.update_data(bc_photo=photo_id)
    await state.set_state(AdminStates.broadcast_button)
    await message.answer(
        "🔗 Отправьте кнопку в формате <code>Текст кнопки | https://ссылка</code> или напишите <code>-</code> чтобы отправить без кнопки:"
    )


@router.message(AdminStates.broadcast_button)
async def bc_step_finish(message: Message, state: FSMContext, bot: Bot):
    raw = (message.text or "").strip()
    btn_text, btn_url = "", ""
    if "|" in raw:
        parts = [p.strip() for p in raw.split("|", 1)]
        if len(parts) == 2 and parts[1].startswith("http"):
            btn_text, btn_url = parts[0], parts[1]

    data = await state.get_data()
    await state.clear()

    status_msg = await message.answer("⏳ Запускаю рассылку по всем пользователям...")
    sent, failed = await execute_broadcast(
        bot=bot,
        text=data.get("bc_text", ""),
        photo=data.get("bc_photo", ""),
        btn_text=btn_text,
        btn_url=btn_url,
    )
    await status_msg.edit_text(
        f"✅ <b>Рассылка завершена!</b>\n\n"
        f"📨 Доставлено: <b>{sent}</b>\n"
        f"🚫 Не доставлено / блок: <b>{failed}</b>",
        reply_markup=admin_menu_keyboard(),
    )


# --- NEWS PUBLISH WIZARD IN BOT ---
@router.callback_query(F.data == "adm_post_news")
async def cb_post_news(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    await call.answer()
    await state.set_state(AdminStates.news_category)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Zirka", callback_data="ncat_Zirka"),
                InlineKeyboardButton(text="Обновления", callback_data="ncat_Обновления"),
                InlineKeyboardButton(text="Комьюнити", callback_data="ncat_Комьюнити"),
            ]
        ]
    )
    await call.message.answer("📰 Выберите категорию новости для сайта:", reply_markup=kb)


@router.callback_query(AdminStates.news_category, F.data.startswith("ncat_"))
async def news_step_cat(call: CallbackQuery, state: FSMContext):
    cat = call.data.replace("ncat_", "")
    await state.update_data(news_cat=cat)
    await state.set_state(AdminStates.news_title)
    await call.answer()
    await call.message.answer(f"Категория: <b>{cat}</b>\n\nВведите заголовок новости:")


@router.message(AdminStates.news_title)
async def news_step_title(message: Message, state: FSMContext):
    await state.update_data(news_title=(message.text or "").strip())
    await state.set_state(AdminStates.news_body)
    await message.answer("Введите полный текст новости:")


@router.message(AdminStates.news_body)
async def news_step_body(message: Message, state: FSMContext):
    body = (message.text or "").strip()
    data = await state.get_data()
    await state.clear()

    item = {
        "id": f"n_{int(datetime.now().timestamp())}",
        "category": data.get("news_cat", "Обновления"),
        "title": data.get("news_title", "Новость $DUCK"),
        "excerpt": body[:110] + ("..." if len(body) > 110 else ""),
        "body": body,
        "date": datetime.now().strftime("%d.%m.%Y"),
        "pinned": False,
    }
    APP_STATE["news"].insert(0, item)
    save_state(APP_STATE)

    await message.answer(
        f"✅ <b>Новость опубликована на сайте Mini App!</b>\n\n"
        f"📌 <b>{item['title']}</b>",
        reply_markup=admin_menu_keyboard(),
    )


# ==========================================
# BUILT-IN AIOHTTP WEB SERVER (MINI APP + API)
# ==========================================
def build_web_app(bot: Bot) -> web.Application:
    app = web.Application()

    async def handle_index(request: web.Request):
        if MINIAPP_PATH.exists():
            return web.FileResponse(MINIAPP_PATH)
        return web.Response(text="Mini App index.html not found", status=404)

    async def handle_health(request: web.Request):
        return web.json_response({"ok": True, "status": "running", "bot_active": APP_STATE.get("bot_active", True)})

    async def handle_get_state(request: web.Request):
        return web.json_response({
            "bot_active": APP_STATE.get("bot_active", True),
            "price_stars": APP_STATE.get("price_stars", 0.3420),
            "change_24h": APP_STATE.get("change_24h", 0.0),
            "last_sync": APP_STATE.get("last_sync", ""),
            "users_count": len(APP_STATE.get("users", [])),
            "history": APP_STATE.get("history", []),
            "news": APP_STATE.get("news", []),
        })

    async def handle_news(request: web.Request):
        payload = await request.json()
        if payload.get("password") != ADMIN_PASSWORD:
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        action = payload.get("action")
        if action == "create" and isinstance(payload.get("item"), dict):
            APP_STATE["news"].insert(0, payload["item"])
            save_state(APP_STATE)
            return web.json_response({"ok": True})
        if action == "delete":
            nid = payload.get("id")
            APP_STATE["news"] = [n for n in APP_STATE["news"] if n.get("id") != nid]
            save_state(APP_STATE)
            return web.json_response({"ok": True})
        return web.json_response({"ok": False, "error": "Unknown action"}, status=400)

    async def handle_bot_control(request: web.Request):
        payload = await request.json()
        if payload.get("password") != ADMIN_PASSWORD:
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        action = payload.get("action")
        if action == "toggle_bot":
            APP_STATE["bot_active"] = not APP_STATE.get("bot_active", True)
            save_state(APP_STATE)
            return web.json_response({"ok": True, "message": "Статус бота изменён"})
        if action == "set_price":
            val = float(payload.get("price_stars", 0))
            if val > 0:
                update_price_point(val, "Zirka Admin")
                return web.json_response({"ok": True, "message": "Курс обновлён"})
        if action == "sync_zirka":
            ok, msg = await sync_from_zirka_direct()
            return web.json_response({"ok": True, "message": msg})
        if action == "set_menu_btn" and WEBAPP_URL:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="$DUCK App", web_app=WebAppInfo(url=WEBAPP_URL))
            )
            return web.json_response({"ok": True, "message": "Кнопка меню обновлена"})
        return web.json_response({"ok": True, "message": "Данные обновлены"})

    async def handle_broadcast(request: web.Request):
        payload = await request.json()
        if payload.get("password") != ADMIN_PASSWORD:
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        text = (payload.get("text") or "").strip()
        if not text:
            return web.json_response({"ok": False, "error": "Пустой текст"}, status=400)
        sent, failed = await execute_broadcast(
            bot=bot,
            text=text,
            photo=(payload.get("photo") or "").strip(),
            btn_text=(payload.get("btn_text") or "").strip(),
            btn_url=(payload.get("btn_url") or "").strip(),
        )
        return web.json_response({"ok": True, "sent": sent, "failed": failed})

    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/api/state", handle_get_state)
    app.router.add_post("/api/news", handle_news)
    app.router.add_post("/api/bot-control", handle_bot_control)
    app.router.add_post("/api/broadcast", handle_broadcast)
    return app


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("Укажите BOT_TOKEN в переменных окружения!")

    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)

    if WEBAPP_URL:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="$DUCK App", web_app=WebAppInfo(url=WEBAPP_URL))
            )
        except Exception as e:
            logger.warning("Could not set menu button automatically: %s", e)

    web_app = build_web_app(bot)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("Web server & Mini App started on http://0.0.0.0:%s", PORT)

    asyncio.create_task(background_zirka_worker())
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
