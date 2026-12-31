"""
KSP Express Bot - v0.2: Product Catalog
"""
import os
import logging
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

# ------------------ الكتالوج ------------------
CATEGORIES = {
    "carpets": "🧵 سجاد",
    "saffron": "🌾 زعفران",
    "nuts": "🥜 مكسرات",
    "handicrafts": "🎨 حرف يدوية",
    "food": "🍯 أغذية",
}

PRODUCTS = {
    "carpet_1": {
        "name": "سجادة كاشان يدوية",
        "category": "carpets",
        "price": 1200,
        "description": "سجادة كاشان يدوية أصلية 100%، مقاس 2×3 متر، صوف طبيعي، تصميم تقليدي فاخر.",
        "stock": 5,
        "rating": 4.9,
    },
    "carpet_2": {
        "name": "سجادة تبريز فاخرة",
        "category": "carpets",
        "price": 800,
        "description": "سجادة تبريز يدوية، مقاس 1.5×2.5 متر، حرير وصوف، تصميم إيراني أصيل.",
        "stock": 3,
        "rating": 4.8,
    },
    "saffron_1": {
        "name": "زعفران سمنان 10غ",
        "category": "saffron",
        "price": 45,
        "description": "زعفران سمنان فاخر درجة أولى، 10 غرام، لون ورائحة استثنائية.",
        "stock": 100,
        "rating": 5.0,
    },
    "saffron_2": {
        "name": "زعفران ممتاز 5غ",
        "category": "saffron",
        "price": 28,
        "description": "زعفران إيراني ممتاز، 5 غرام، معبأ في علبة هدايا.",
        "stock": 150,
        "rating": 4.9,
    },
    "nuts_1": {
        "name": "فستق كرمان 1 كغم",
        "category": "nuts",
        "price": 35,
        "description": "فستق كرمان الإيراني، محمص ومملح، درجة أولى.",
        "stock": 80,
        "rating": 4.8,
    },
    "nuts_2": {
        "name": "لوز إيراني 1 كغم",
        "category": "nuts",
        "price": 22,
        "description": "لوز إيراني فاخر، محمص طبيعي، غني بالفوائد.",
        "stock": 120,
        "rating": 4.7,
    },
    "nuts_3": {
        "name": "مكسرات مشكلة فاخرة 1 كغم",
        "category": "nuts",
        "price": 40,
        "description": "تشكيلة فاخرة من الفستق واللوز والكاجو والبندق الإيراني.",
        "stock": 60,
        "rating": 4.9,
    },
    "handicraft_1": {
        "name": "طقم صينية نحاسية",
        "category": "handicrafts",
        "price": 95,
        "description": "طقم صينية نحاسية إيرانية منقوشة يدوياً من أصفهان.",
        "stock": 15,
        "rating": 4.8,
    },
    "handicraft_2": {
        "name": "إبريق شاي إيراني",
        "category": "handicrafts",
        "price": 55,
        "description": "إبريق شاي نحاسي مطعم بالخط الفارسي، صناعة يدوية.",
        "stock": 25,
        "rating": 4.7,
    },
    "handicraft_3": {
        "name": "طبق سيراميك مينائي",
        "category": "handicrafts",
        "price": 65,
        "description": "طبق سيراميك إيراني مزخرف بألوان الميناء، قطر 30 سم.",
        "stock": 20,
        "rating": 4.9,
    },
    "food_1": {
        "name": "عسل جبلي إيراني 1 كغم",
        "category": "food",
        "price": 32,
        "description": "عسل جبلي طبيعي 100% من جبال إيران، غني بالفوائد.",
        "stock": 90,
        "rating": 4.9,
    },
    "food_2": {
        "name": "تين مجفف 500 غرام",
        "category": "food",
        "price": 18,
        "description": "تين إيراني مجفف فاخر، حبة كبيرة، طعم طبيعي.",
        "stock": 100,
        "rating": 4.8,
    },
}

# ------------------ مساعدات ------------------
def fmt_price(p):
    return f"${p['price']}"

def product_text(p):
    stars = "⭐" * int(round(p.get("rating", 5)))
    return (
        f"*{p['name']}*\n\n"
        f"📝 {p['description']}\n\n"
        f"💰 السعر: *{fmt_price(p)}*\n"
        f"📦 المخزون: {p['stock']} قطعة\n"
        f"⭐ التقييم: {stars} ({p.get('rating', 5)})"
    )

# ------------------ المعالجات ------------------
async def start(update, context):
    user = update.effective_user
    logger.info("Start: %s (id=%s)", user.first_name, user.id)
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🛒 تسوق الآن", callback_data="shop")],
        [InlineKeyboardButton("🛍️ سلتي", callback_data="cart"),
         InlineKeyboardButton("📦 تتبع طلبي", callback_data="track")],
        [InlineKeyboardButton("💳 رصيدي", callback_data="wallet"),
         InlineKeyboardButton("⚙️ الإعدادات", callback_data="settings")],
    ])
    await update.message.reply_text(
        "🛍️ *أهلاً بك في KSP Express*\n\n"
        "السوق السيادي للمنتجات الإيرانية الأصلية 🇮🇷\n\n"
        "_اختر من القائمة:_",
        reply_markup=keyboard,
        parse_mode=ParseMode.MARKDOWN,
    )

async def handle_callback(update, context):
    q = update.callback_query
    await q.answer()
    data = q.data
    logger.info("Callback: %s from %s", data, q.from_user.id)

    if data == "shop":
        await show_categories(q)
    elif data.startswith("cat_"):
        await show_category(q, data[4:])
    elif data.startswith("prod_"):
        await show_product(q, data[5:])
    elif data.startswith("add_"):
        await add_to_cart(q, context, data[4:])
    elif data == "cart":
        await show_cart(q, context)
    elif data == "checkout":
        await checkout(q, context)
    elif data in ("track", "wallet", "settings"):
        await q.edit_message_text(
            f"🚧 *{data}* — قريباً في الخطوات القادمة.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 الرئيسية", callback_data="shop")]]),
        )

async def show_categories(q):
    kb = [[InlineKeyboardButton(name, callback_data=f"cat_{cid}")]
          for cid, name in CATEGORIES.items()]
    kb.append([InlineKeyboardButton("🛍️ سلتي", callback_data="cart")])
    await q.edit_message_text(
        "🛒 *اختر الفئة:*",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.MARKDOWN,
    )

async def show_category(q, cid):
    if cid not in CATEGORIES:
        await q.answer("فئة غير موجودة")
        return
    prods = [(pid, p) for pid, p in PRODUCTS.items() if p["category"] == cid]
    kb = [[InlineKeyboardButton(f"{p['name']} — {fmt_price(p)}", callback_data=f"prod_{pid}")]
          for pid, p in prods]
    kb.append([InlineKeyboardButton("⬅️ رجوع للفئات", callback_data="shop")])
    await q.edit_message_text(
        f"*{CATEGORIES[cid]}*\n\nاختر منتجاً:",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.MARKDOWN,
    )

async def show_product(q, pid):
    p = PRODUCTS.get(pid)
    if not p:
        await q.answer("منتج غير موجود")
        return
    kb = [
        [InlineKeyboardButton("➕ أضف إلى السلة", callback_data=f"add_{pid}")],
        [InlineKeyboardButton("⬅️ رجوع", callback_data=f"cat_{p['category']}")],
    ]
    await q.edit_message_text(
        product_text(p),
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.MARKDOWN,
    )

async def add_to_cart(q, context, pid):
    p = PRODUCTS.get(pid)
    if not p:
        return
    cart = context.user_data.setdefault("cart", {})
    cart[pid] = cart.get(pid, 0) + 1
    kb = [
        [InlineKeyboardButton("🛍️ عرض السلة", callback_data="cart")],
        [InlineKeyboardButton("⬅️ متابعة التسوق", callback_data="shop")],
    ]
    await q.edit_message_text(
        f"✅ *تمت الإضافة!*\n\n*{p['name']}* — {fmt_price(p)}\n"
        f"الكمية في السلة: *{cart[pid]}*",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.MARKDOWN,
    )

async def show_cart(q, context):
    cart = context.user_data.get("cart", {})
    if not cart:
        await q.edit_message_text(
            "🛍️ سلتك فارغة.\n\nاستخدم /start للتسوق.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🛒 تسوق", callback_data="shop")]]),
        )
        return
    lines = ["🛍️ *سلتك:*\n"]
    total = 0
    for pid, qty in cart.items():
        if pid in PRODUCTS:
            p = PRODUCTS[pid]
            subtotal = p["price"] * qty
            total += subtotal
            lines.append(f"• {p['name']} × {qty} = ${subtotal}")
    lines.append(f"\n💰 *الإجمالي: ${total}*")
    kb = [
        [InlineKeyboardButton("✅ إتمام الشراء", callback_data="checkout")],
        [InlineKeyboardButton("🛒 متابعة التسوق", callback_data="shop")],
    ]
    await q.edit_message_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.MARKDOWN,
    )

async def checkout(q, context):
    cart = context.user_data.get("cart", {})
    if not cart:
        await q.answer("السلة فارغة")
        return
    await q.edit_message_text(
        "💳 *إتمام الشراء*\n\n"
        "قريباً: الدفع عبر TON / Stripe / الدفع عند الاستلام\n\n"
        "سلتك محفوظة. سنعود إليك عند تفعيل الدفع.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ رجوع", callback_data="cart")]]),
        parse_mode=ParseMode.MARKDOWN,
    )

async def handle_text(update, context):
    await update.message.reply_text("🤖 استخدم /start للتسوق.")

async def error_handler(update, context):
    logger.error("Error: %s", context.error, exc_info=context.error)

# ------------------ التشغيل ------------------
def main():
    if not BOT_TOKEN:
        raise SystemExit("❌ BOT_TOKEN غير مضبوط في Railway → Variables.")
    app = ApplicationBuilder().token(BOT_TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", start))
    app.add_handler(CommandHandler("shop", start))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(error_handler)
    logger.info("🚀 KSP Express Bot v0.2 starting (with catalog)...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

if __name__ == "__main__":
    main()