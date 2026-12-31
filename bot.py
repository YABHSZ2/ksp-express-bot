"""
KSP Express Bot - v0.6: Unified Gateway (Telegram + Bale)
"""
import os
import json
import logging
import asyncio
import psycopg2
from psycopg2 import pool as pgpool
from aiohttp import web
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters,
)
from telegram.constants import ParseMode

logging.basicConfig(format="%(asctime)s | %(levelname)s | %(name)s | %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("KSP")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BALE_TOKEN = os.getenv("BALE_BOT_TOKEN", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
WEBHOOK_BASE_URL = os.getenv("WEBHOOK_BASE_URL", "").strip().rstrip("/")
PORT = int(os.getenv("PORT", "8080"))

# ... (نفس دوال DB: db_upsert_user, db_get_lang, db_save_cart, db_load_cart, db_count, init_db) ...
# ... (نفس STAFF, CATEGORIES, PRODUCTS, T, t, get_lang) ...

# ------------------ دوال المعالجة الموحدة ------------------
async def unified_start(user_id, first_name, username, platform, context_like=None):
    """منطق /start الموحد لكلتا المنصتين"""
    # ... (نفس منطق start الأصلي، لكنه يعيد (text, keyboard) بدلاً من الإرسال مباشرة) ...
    pass

async def unified_callback(user_id, data, platform, first_name="", username=""):
    """منطق الأزرار الموحد"""
    # ... (نفس منطق handle_callback، يعيد (text, keyboard) ...
    pass

# ------------------ خادم Webhook ------------------
async def telegram_webhook(request):
    try:
        data = await request.json()
        update = Update.de_json(data, telegram_app.bot)
        await telegram_app.process_update(update)
        return web.Response(text="ok")
    except Exception as e:
        logger.error("TG webhook: %s", e)
        return web.Response(status=500)

async def bale_webhook(request):
    """يستقبل تحديثات بله ويحولها لمنطق موحد"""
    try:
        data = await request.json()
        # استخراج معلومات أساسية من تحديث بله (يشبه تليجرام)
        msg = data.get("message") or data.get("callback_query", {}).get("message", {})
        user = msg.get("from", {}) if msg else {}
        uid = user.get("id")
        text = msg.get("text", "")
        callback_data = data.get("callback_query", {}).get("data")

        if callback_data:
            reply_text, reply_markup = await unified_callback(
                uid, callback_data, "bale", user.get("first_name",""), user.get("username","")
            )
            # إرسال الرد عبر API بله
            await bale_send(uid, reply_text, reply_markup)
        elif text:
            reply_text, reply_markup = await unified_start(
                uid, user.get("first_name",""), user.get("username",""), "bale"
            )
            await bale_send(uid, reply_text, reply_markup)
        return web.Response(text="ok")
    except Exception as e:
        logger.error("Bale webhook: %s", e)
        return web.Response(status=500)

async def bale_send(chat_id, text, reply_markup=None):
    """إرسال رسالة عبر API بله (متوافق مع تليجرام)"""
    import aiohttp
    url = f"https://tapi.bale.ai/bot{BALE_TOKEN}/sendMessage"
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=payload) as resp:
            if resp.status != 200:
                logger.error("Bale send failed: %s", await resp.text())

# ------------------ التشغيل ------------------
async def main_async():
    global telegram_app
    init_db()

    # 1. تهيئة بوت تليجرام (بدون polling)
    telegram_app = ApplicationBuilder().token(BOT_TOKEN).build()
    telegram_app.add_handler(CommandHandler("start", start))
    telegram_app.add_handler(CallbackQueryHandler(handle_callback))
    telegram_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    await telegram_app.initialize()

    # 2. تسجيل Webhook تليجرام
    if WEBHOOK_BASE_URL:
        await telegram_app.bot.set_webhook(f"{WEBHOOK_BASE_URL}/tg/webhook")
        logger.info("✅ Telegram webhook set")

    # 3. إعداد خادم aiohttp
    app = web.Application()
    app.router.add_post("/tg/webhook", telegram_webhook)
    app.router.add_post("/bale/webhook", bale_webhook)
    app.router.add_get("/", lambda r: web.Response(text="KSP Express is running"))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"🚀 Unified Gateway running on port {PORT}")

    # 4. تشغيل بله (إذا التوكن موجود)
    if BALE_TOKEN:
        # تسجيل Webhook بله
        import aiohttp
        async with aiohttp.ClientSession() as session:
            url = f"https://tapi.bale.ai/bot{BALE_TOKEN}/setWebhook"
            await session.post(url, json={"url": f"{WEBHOOK_BASE_URL}/bale/webhook"})
        logger.info("✅ Bale webhook set")

    # انتظر للأبد
    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main_async())