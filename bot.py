mkdir -p ~/ksp-express && cd ~/ksp-express && python3 -m venv venv && source venv/bin/activate && pip install --upgrade pip && pip install "python-telegram-bot[rate-limiter]==21.6" python-dotenv && cat > .env << 'EOF'
BOT_TOKEN=ضع_توكن_البوت_هنا
EOF
cat > bot.py << 'PYEOF'
"""
KSP Express Bot - Foundation v0.1
Step 1: Minimal live bot with Arabic UX + Inline Keyboard
"""
import os
import logging
from dotenv import load_dotenv
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)
from telegram.constants import ParseMode

# ------------------ الإعداد ------------------
load_dotenv()
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("KSP")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

# ------------------ النصوص ------------------
WELCOME_AR = (
    "🛍️ *أهلاً بك في KSP Express*\n\n"
    "السوق السيادي للمنتجات الإيرانية الأصلية 🇮🇷\n\n"
    "🚚 توصيل سريع إلى الخليج والعراق\n"
    "💎 منتجات أصلية 100%\n"
    "🔒 دفع آمن وضمان استرداد\n\n"
    "_اختر من القائمة أدناه:_"
)

# ------------------ المعالجات ------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """نقطة الدخول: /start"""
    user = update.effective_user
    logger.info("New user started: %s (id=%s)", user.first_name, user.id)

    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🛒 تسوق الآن", callback_data="shop")],
            [
                InlineKeyboardButton("🔍 بحث ذكي", callback_data="search"),
                InlineKeyboardButton("📦 تتبع طلبي", callback_data="track"),
            ],
            [
                InlineKeyboardButton("💳 رصيدي", callback_data="wallet"),
                InlineKeyboardButton("⚙️ الإعدادات", callback_data="settings"),
            ],
            [InlineKeyboardButton("🌐 اللغة: العربية", callback_data="lang")],
        ]
    )

    await update.message.reply_text(
        WELCOME_AR,
        reply_markup=keyboard,
        parse_mode=ParseMode.MARKDOWN,
    )


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """معالجة ضغطات الأزرار"""
    query = update.callback_query
    await query.answer()  # لإيقاف مؤشر التحميل

    data = query.data
    logger.info("Callback from user %s: %s", query.from_user.id, data)

    responses = {
        "shop": "🛒 *السوق*\n\nقريباً: كتالوج المنتجات الإيرانية (سجاد، مكسرات، حرف يدوية، زعفران...)",
        "search": "🔍 *البحث الذكي*\n\nقريباً: بحث دلالي بالذكاء الاصطناعي + بحث بالصور",
        "track": "📦 *تتبع الطلب*\n\nقريباً: تتبع لحظي للشحنات + إشعارات استباقية",
        "wallet": "💳 *محفظتك*\n\nقريباً: رصيد + محفظة TON + عروض مخصصة",
        "settings": "⚙️ *الإعدادات*\n\nقريباً: العنوان، العملة، اللغة، الإشعارات",
        "lang": "🌐 *اللغة*\n\nقريباً: العربية / الفارسية / الإنجليزية",
    }

    text = responses.get(data, f"🚧 تم اختيار: `{data}`\n\n_هذه الميزة قيد التطوير._")
    await query.edit_message_text(
        text,
        parse_mode=ParseMode.MARKDOWN,
    )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """الرد على الرسائل النصية الحرة"""
    text = (update.message.text or "").strip()
    logger.info("Text from %s: %s", update.effective_user.id, text[:80])

    await update.message.reply_text(
        "🤖 *استلمت رسالتك!*\n\n"
        "في النسخة الكاملة، سيفهم المساعد الذكي طلبك ويقترح عليك المنتجات المناسبة.\n\n"
        "استخدم /start للقائمة الرئيسية.",
        parse_mode=ParseMode.MARKDOWN,
    )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Error: %s", context.error, exc_info=context.error)


# ------------------ التشغيل ------------------
def main() -> None:
    if not BOT_TOKEN or BOT_TOKEN == "ضع_توكن_البوت_هنا":
        raise SystemExit(
            "❌ BOT_TOKEN غير مضبوط.\n"
            "افتح ملف .env وضع توكن البوت من @BotFather ثم أعد التشغيل."
        )

    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", start))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(error_handler)

    logger.info("🚀 KSP Express Bot is starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
PYEOF
echo ""
echo "✅ تم إنشاء المشروع: ~/ksp-express"
echo ""
echo "📋 الخطوات الأخيرة:"
echo "   1) عدّل الملف: ~/ksp-express/.env  (ضع التوكن من @BotFather)"
echo "   2) شغّل البوت:  cd ~/ksp-express && source venv/bin/activate && python bot.py"
