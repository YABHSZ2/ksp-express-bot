"""
KSP Express Bot - v0.3: Multi-language (ar / fa / en)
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

# ------------------ الفئات ------------------
CATEGORIES = {
    "carpets":     {"ar": "🧵 سجاد",       "fa": "🧵 فرش",         "en": "🧵 Carpets"},
    "saffron":     {"ar": "🌾 زعفران",      "fa": "🌾 زعفران",      "en": "🌾 Saffron"},
    "nuts":        {"ar": "🥜 مكسرات",      "fa": "🥜 آجیل",        "en": "🥜 Nuts"},
    "handicrafts": {"ar": "🎨 حرف يدوية",   "fa": "🎨 صنایع دستی",  "en": "🎨 Handicrafts"},
    "food":        {"ar": "🍯 أغذية",       "fa": "🍯 مواد غذایی",  "en": "🍯 Food"},
}

# ------------------ المنتجات (3 لغات) ------------------
PRODUCTS = {
    "carpet_1": {
        "category": "carpets", "price": 1200, "stock": 5, "rating": 4.9,
        "name": {"ar": "سجادة كاشان يدوية", "fa": "فرش دستباف کاشان", "en": "Kashan Handmade Carpet"},
        "desc": {
            "ar": "سجادة كاشان يدوية أصلية 100%، مقاس 2×3 متر، صوف طبيعي، تصميم تقليدي فاخر.",
            "fa": "فرش دستباف اصیل کاشان، اندازه ۲×۳ متر، پشم طبیعی، طرح سنتی لوکس.",
            "en": "100% authentic handmade Kashan carpet, 2×3m, natural wool, luxury traditional design.",
        },
    },
    "carpet_2": {
        "category": "carpets", "price": 800, "stock": 3, "rating": 4.8,
        "name": {"ar": "سجادة تبريز فاخرة", "fa": "فرش دستباف تبریز", "en": "Tabriz Luxury Carpet"},
        "desc": {
            "ar": "سجادة تبريز يدوية، مقاس 1.5×2.5 متر، حرير وصوف، تصميم إيراني أصيل.",
            "fa": "فرش دستباف تبریز، اندازه ۱٫۵×۲٫۵ متر، ابریشم و پشم، طرح اصیل ایرانی.",
            "en": "Handmade Tabriz carpet, 1.5×2.5m, silk and wool, authentic Iranian design.",
        },
    },
    "saffron_1": {
        "category": "saffron", "price": 45, "stock": 100, "rating": 5.0,
        "name": {"ar": "زعفران سمنان 10غ", "fa": "زعفران سمنان ۱۰ گرم", "en": "Semnan Saffron 10g"},
        "desc": {
            "ar": "زعفران سمنان فاخر درجة أولى، 10 غرام، لون ورائحة استثنائية.",
            "fa": "زعفران ممتاز سمنان درجه یک، ۱۰ گرم، رنگ و عطر استثنایی.",
            "en": "Premium Semnan saffron, first grade, 10g, exceptional color and aroma.",
        },
    },
    "saffron_2": {
        "category": "saffron", "price": 28, "stock": 150, "rating": 4.9,
        "name": {"ar": "زعفران ممتاز 5غ", "fa": "زعفران ممتاز ۵ گرم", "en": "Premium Saffron 5g"},
        "desc": {
            "ar": "زعفران إيراني ممتاز، 5 غرام، معبأ في علبة هدايا.",
            "fa": "زعفران ممتاز ایرانی، ۵ گرم، بسته‌بندی جعبه هدیه.",
            "en": "Premium Iranian saffron, 5g, gift box packaging.",
        },
    },
    "nuts_1": {
        "category": "nuts", "price": 35, "stock": 80, "rating": 4.8,
        "name": {"ar": "فستق كرمان 1 كغم", "fa": "پسته کرمان ۱ کیلوگرم", "en": "Kerman Pistachio 1kg"},
        "desc": {
            "ar": "فستق كرمان الإيراني، محمص ومملح، درجة أولى.",
            "fa": "پسته کرمان ایرانی، بو داده و شور، درجه یک.",
            "en": "Iranian Kerman pistachios, roasted and salted, first grade.",
        },
    },
    "nuts_2": {
        "category": "nuts", "price": 22, "stock": 120, "rating": 4.7,
        "name": {"ar": "لوز إيراني 1 كغم", "fa": "بادام ایرانی ۱ کیلوگرم", "en": "Iranian Almond 1kg"},
        "desc": {
            "ar": "لوز إيراني فاخر، محمص طبيعي، غني بالفوائد.",
            "fa": "بادام ممتاز ایرانی، بو داده طبیعی، سرشار از خواص.",
            "en": "Premium Iranian almonds, naturally roasted, rich in benefits.",
        },
    },
    "nuts_3": {
        "category": "nuts", "price": 40, "stock": 60, "rating": 4.9,
        "name": {"ar": "مكسرات مشكلة فاخرة 1 كغم", "fa": "آجیل مخلوط ممتاز ۱ کیلوگرم", "en": "Luxury Mixed Nuts 1kg"},
        "desc": {
            "ar": "تشكيلة فاخرة من الفستق واللوز والكاجو والبندق الإيراني.",
            "fa": "ترکیبی لوکس از پسته، بادام، بادام هندی و فندق ایرانی.",
            "en": "Luxury mix of Iranian pistachios, almonds, cashews, and hazelnuts.",
        },
    },
    "handicraft_1": {
        "category": "handicrafts", "price": 95, "stock": 15, "rating": 4.8,
        "name": {"ar": "طقم صينية نحاسية", "fa": "ست سینی مسی", "en": "Copper Tray Set"},
        "desc": {
            "ar": "طقم صينية نحاسية إيرانية منقوشة يدوياً من أصفهان.",
            "fa": "ست سینی مسی ایرانی، قلم‌زنی دستی از اصفهان.",
            "en": "Iranian copper tray set, hand-engraved from Isfahan.",
        },
    },
    "handicraft_2": {
        "category": "handicrafts", "price": 55, "stock": 25, "rating": 4.7,
        "name": {"ar": "إبريق شاي إيراني", "fa": "قوری چای ایرانی", "en": "Iranian Teapot"},
        "desc": {
            "ar": "إبريق شاي نحاسي مطعم بالخط الفارسي، صناعة يدوية.",
            "fa": "قوری چای مسی با خط فارسی، ساخت دست.",
            "en": "Copper teapot decorated with Persian calligraphy, handmade.",
        },
    },
    "handicraft_3": {
        "category": "handicrafts", "price": 65, "stock": 20, "rating": 4.9,
        "name": {"ar": "طبق سيراميك مينائي", "fa": "بشقاب سرامیک مینایی", "en": "Enamel Ceramic Plate"},
        "desc": {
            "ar": "طبق سيراميك إيراني مزخرف بألوان الميناء، قطر 30 سم.",
            "fa": "بشقاب سرامیک ایرانی با رنگ‌آمیزی مینا، قطر ۳۰ سانتی‌متر.",
            "en": "Iranian ceramic plate decorated with enamel colors, 30cm diameter.",
        },
    },
    "food_1": {
        "category": "food", "price": 32, "stock": 90, "rating": 4.9,
        "name": {"ar": "عسل جبلي إيراني 1 كغم", "fa": "عسل کوهی ایرانی ۱ کیلوگرم", "en": "Iranian Mountain Honey 1kg"},
        "desc": {
            "ar": "عسل جبلي طبيعي 100% من جبال إيران، غني بالفوائد.",
            "fa": "عسل طبیعی کوهی ۱۰۰٪ از کوه‌های ایران، سرشار از خواص.",
            "en": "100% natural mountain honey from Iranian mountains, rich in benefits.",
        },
    },
    "food_2": {
        "category": "food", "price": 18, "stock": 100, "rating": 4.8,
        "name": {"ar": "تين مجفف 500 غرام", "fa": "انجیر خشک ۵۰۰ گرم", "en": "Dried Figs 500g"},
        "desc": {
            "ar": "تين إيراني مجفف فاخر، حبة كبيرة، طعم طبيعي.",
            "fa": "انجیر خشک ممتاز ایرانی، دانه درشت، طعم طبیعی.",
            "en": "Premium Iranian dried figs, large size, natural taste.",
        },
    },
}

# ------------------ الترجمات ------------------
T = {
    "ar": {
        "welcome": "🛍️ *أهلاً بك في KSP Express*\n\nالسوق السيادي للمنتجات الإيرانية الأصلية 🇮🇷\n\n🚚 توصيل سريع إلى الخليج والعراق\n💎 منتجات أصلية 100%\n🔒 دفع آمن وضمان استرداد\n\n_اختر من القائمة:_",
        "choose_lang": "🌐 *اختر لغتك المفضلة:*",
        "shop": "🛒 تسوق الآن",
        "cart": "🛍️ سلتي",
        "track": "📦 تتبع طلبي",
        "wallet": "💳 رصيدي",
        "settings": "⚙️ الإعدادات",
        "language": "🌐 تغيير اللغة",
        "choose_category": "🛒 *اختر الفئة:*",
        "choose_product": "اختر منتجاً:",
        "back": "⬅️ رجوع",
        "back_cats": "⬅️ رجوع للفئات",
        "back_main": "🏠 الرئيسية",
        "add_to_cart": "➕ أضف إلى السلة",
        "added": "✅ *تمت الإضافة!*\n\n*{name}* — ${price}\nالكمية في السلة: *{qty}*",
        "continue": "⬅️ متابعة التسوق",
        "view_cart": "🛍️ عرض السلة",
        "cart_empty": "🛍️ سلتك فارغة.\n\nاضغط تسوق للبدء.",
        "cart_title": "🛍️ *سلتك:*",
        "cart_total": "💰 *الإجمالي: ${total}*",
        "checkout": "✅ إتمام الشراء",
        "checkout_msg": "💳 *إتمام الشراء*\n\nقريباً: الدفع عبر TON / Stripe / الدفع عند الاستلام\n\nسلتك محفوظة.",
        "coming_soon": "🚧 *{feature}* — قريباً في الخطوات القادمة.",
        "price": "💰 السعر",
        "stock": "📦 المخزون",
        "rating": "⭐ التقييم",
        "pieces": "قطعة",
        "not_found_product": "منتج غير موجود",
        "not_found_category": "فئة غير موجودة",
        "cart_empty_alert": "السلة فارغة",
        "use_start": "🤖 استخدم /start للتسوق.",
        "feature_track": "تتبع الطلب",
        "feature_wallet": "المحفظة",
    },
    "fa": {
        "welcome": "🛍️ *به KSP Express خوش آمدید*\n\nبازار حاکمیتی محصولات اصیل ایرانی 🇮🇷\n\n🚚 ارسال سریع به خلیج فارس و عراق\n💎 محصولات ۱۰۰٪ اصیل\n🔒 پرداخت امن و ضمانت بازگشت\n\n_از منو انتخاب کنید:_",
        "choose_lang": "🌐 *زبان مورد نظر خود را انتخاب کنید:*",
        "shop": "🛒 خرید کنید",
        "cart": "🛍️ سبد خرید",
        "track": "📦 پیگیری سفارش",
        "wallet": "💳 کیف پول",
        "settings": "⚙️ تنظیمات",
        "language": "🌐 تغییر زبان",
        "choose_category": "🛒 *دسته‌بندی را انتخاب کنید:*",
        "choose_product": "محصول را انتخاب کنید:",
        "back": "⬅️ بازگشت",
        "back_cats": "⬅️ بازگشت به دسته‌بندی‌ها",
        "back_main": "🏠 خانه",
        "add_to_cart": "➕ افزودن به سبد",
        "added": "✅ *اضافه شد!*\n\n*{name}* — ${price}\nتعداد در سبد: *{qty}*",
        "continue": "⬅️ ادامه خرید",
        "view_cart": "🛍️ مشاهده سبد",
        "cart_empty": "🛍️ سبد خرید خالی است.\n\nبرای شروع خرید کنید.",
        "cart_title": "🛍️ *سبد خرید:*",
        "cart_total": "💰 *مجموع: ${total}*",
        "checkout": "✅ تکمیل خرید",
        "checkout_msg": "💳 *تکمیل خرید*\n\nبه‌زودی: پرداخت با TON / Stripe / پرداخت در محل\n\nسبد شما ذخیره شده است.",
        "coming_soon": "🚧 *{feature}* — به‌زودی در مراحل بعدی.",
        "price": "💰 قیمت",
        "stock": "📦 موجودی",
        "rating": "⭐ امتیاز",
        "pieces": "عدد",
        "not_found_product": "محصول یافت نشد",
        "not_found_category": "دسته‌بندی یافت نشد",
        "cart_empty_alert": "سبد خالی است",
        "use_start": "🤖 از /start برای خرید استفاده کنید.",
        "feature_track": "پیگیری سفارش",
        "feature_wallet": "کیف پول",
    },
    "en": {
        "welcome": "🛍️ *Welcome to KSP Express*\n\nSovereign marketplace for authentic Iranian products 🇮🇷\n\n🚚 Fast delivery to the Gulf & Iraq\n💎 100% authentic products\n🔒 Secure payment & money-back guarantee\n\n_Choose from the menu:_",
        "choose_lang": "🌐 *Choose your preferred language:*",
        "shop": "🛒 Shop Now",
        "cart": "🛍️ My Cart",
        "track": "📦 Track Order",
        "wallet": "💳 Wallet",
        "settings": "⚙️ Settings",
        "language": "🌐 Change Language",
        "choose_category": "🛒 *Choose a category:*",
        "choose_product": "Choose a product:",
        "back": "⬅️ Back",
        "back_cats": "⬅️ Back to Categories",
        "back_main": "🏠 Home",
        "add_to_cart": "➕ Add to Cart",
        "added": "✅ *Added!*\n\n*{name}* — ${price}\nQuantity in cart: *{qty}*",
        "continue": "⬅️ Continue Shopping",
        "view_cart": "🛍️ View Cart",
        "cart_empty": "🛍️ Your cart is empty.\n\nStart shopping to add items.",
        "cart_title": "🛍️ *Your Cart:*",
        "cart_total": "💰 *Total: ${total}*",
        "checkout": "✅ Checkout",
        "checkout_msg": "💳 *Checkout*\n\nComing soon: TON / Stripe / Cash on Delivery\n\nYour cart is saved.",
        "coming_soon": "🚧 *{feature}* — coming in next steps.",
        "price": "💰 Price",
        "stock": "📦 Stock",
        "rating": "⭐ Rating",
        "pieces": "pcs",
        "not_found_product": "Product not found",
        "not_found_category": "Category not found",
        "cart_empty_alert": "Cart is empty",
        "use_start": "🤖 Use /start to shop.",
        "feature_track": "Track Order",
        "feature_wallet": "Wallet",
    },
}

def t(lang, key, **kw):
    s = T[lang][key]
    return s.format(**kw) if kw else s

def get_lang(context):
    return context.user_data.get("lang", "ar")

# ------------------ لوحات المفاتيح ------------------
def lang_kb(show_back=False):
    kb = [
        [InlineKeyboardButton("🇸🇦 العربية", callback_data="setlang_ar")],
        [InlineKeyboardButton("🇮🇷 فارسی", callback_data="setlang_fa")],
        [InlineKeyboardButton("🇬🇧 English", callback_data="setlang_en")],
    ]
    if show_back:
        kb.append([InlineKeyboardButton("🏠", callback_data="menu")])
    return InlineKeyboardMarkup(kb)

def main_menu_kb(lang):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t(lang, "shop"), callback_data="shop")],
        [InlineKeyboardButton(t(lang, "cart"), callback_data="cart"),
         InlineKeyboardButton(t(lang, "track"), callback_data="track")],
        [InlineKeyboardButton(t(lang, "wallet"), callback_data="wallet"),
         InlineKeyboardButton(t(lang, "settings"), callback_data="settings")],
    ])

# ------------------ المعالجات ------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    logger.info("Start: %s (id=%s)", user.first_name, user.id)
    if "lang" not in context.user_data:
        await update.message.reply_text(
            t("ar", "choose_lang"), reply_markup=lang_kb(False), parse_mode=ParseMode.MARKDOWN,
        )
        return
    lang = get_lang(context)
    await update.message.reply_text(
        t(lang, "welcome"), reply_markup=main_menu_kb(lang), parse_mode=ParseMode.MARKDOWN,
    )

async def cmd_lang(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = get_lang(context)
    await update.message.reply_text(
        t(lang, "choose_lang"), reply_markup=lang_kb(True), parse_mode=ParseMode.MARKDOWN,
    )

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data
    lang = get_lang(context)
    logger.info("Callback: %s from %s (lang=%s)", data, q.from_user.id, lang)

    # --- تغيير اللغة ---
    if data.startswith("setlang_"):
        new_lang = data[8:]
        if new_lang not in T:
            new_lang = "ar"
        context.user_data["lang"] = new_lang
        await q.edit_message_text(
            t(new_lang, "welcome"),
            reply_markup=main_menu_kb(new_lang),
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    # --- القائمة الرئيسية ---
    if data == "menu":
        await q.edit_message_text(
            t(lang, "welcome"),
            reply_markup=main_menu_kb(lang),
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    # --- الإعدادات (تعرض اختيار اللغة) ---
    if data == "settings":
        await q.edit_message_text(
            t(lang, "choose_lang"),
            reply_markup=lang_kb(True),
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    # --- التسوق ---
    if data == "shop":
        await show_categories(q, lang)
        return
    if data.startswith("cat_"):
        await show_category(q, context, data[4:])
        return
    if data.startswith("prod_"):
        await show_product(q, context, data[5:])
        return
    if data.startswith("add_"):
        await add_to_cart(q, context, data[4:])
        return
    if data == "cart":
        await show_cart(q, context)
        return
    if data == "checkout":
        await checkout(q, context)
        return

    # --- قريباً ---
    if data in ("track", "wallet"):
        await q.edit_message_text(
            t(lang, "coming_soon", feature=t(lang, f"feature_{data}")),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "back_main"), callback_data="menu")]]),
            parse_mode=ParseMode.MARKDOWN,
        )
        return

async def show_categories(q, lang):
    kb = [[InlineKeyboardButton(name[lang], callback_data=f"cat_{cid}")]
          for cid, name in CATEGORIES.items()]
    kb.append([InlineKeyboardButton(t(lang, "view_cart"), callback_data="cart")])
    await q.edit_message_text(
        t(lang, "choose_category"),
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.MARKDOWN,
    )

async def show_category(q, context, cid):
    lang = get_lang(context)
    if cid not in CATEGORIES:
        await q.answer(t(lang, "not_found_category"))
        return
    prods = [(pid, p) for pid, p in PRODUCTS.items() if p["category"] == cid]
    kb = [[InlineKeyboardButton(f"{p['name'][lang]} — ${p['price']}", callback_data=f"prod_{pid}")]
          for pid, p in prods]
    kb.append([InlineKeyboardButton(t(lang, "back_cats"), callback_data="shop")])
    await q.edit_message_text(
        f"*{CATEGORIES[cid][lang]}*\n\n{t(lang, 'choose_product')}",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.MARKDOWN,
    )

async def show_product(q, context, pid):
    lang = get_lang(context)
    p = PRODUCTS.get(pid)
    if not p:
        await q.answer(t(lang, "not_found_product"))
        return
    stars = "⭐" * int(round(p.get("rating", 5)))
    text = (
        f"*{p['name'][lang]}*\n\n"
        f"{p['desc'][lang]}\n\n"
        f"{t(lang, 'price')}: *${p['price']}*\n"
        f"{t(lang, 'stock')}: {p['stock']} {t(lang, 'pieces')}\n"
        f"{t(lang, 'rating')}: {stars} ({p.get('rating', 5)})"
    )
    kb = [
        [InlineKeyboardButton(t(lang, "add_to_cart"), callback_data=f"add_{pid}")],
        [InlineKeyboardButton(t(lang, "back"), callback_data=f"cat_{p['category']}")],
    ]
    await q.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.MARKDOWN)

async def add_to_cart(q, context, pid):
    lang = get_lang(context)
    p = PRODUCTS.get(pid)
    if not p:
        return
    cart = context.user_data.setdefault("cart", {})
    cart[pid] = cart.get(pid, 0) + 1
    kb = [
        [InlineKeyboardButton(t(lang, "view_cart"), callback_data="cart")],
        [InlineKeyboardButton(t(lang, "continue"), callback_data="shop")],
    ]
    await q.edit_message_text(
        t(lang, "added", name=p['name'][lang], price=p['price'], qty=cart[pid]),
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.MARKDOWN,
    )

async def show_cart(q, context):
    lang = get_lang(context)
    cart = context.user_data.get("cart", {})
    if not cart:
        await q.edit_message_text(
            t(lang, "cart_empty"),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "shop"), callback_data="shop")]]),
        )
        return
    lines = [t(lang, "cart_title"), ""]
    total = 0
    for pid, qty in cart.items():
        if pid in PRODUCTS:
            p = PRODUCTS[pid]
            subtotal = p["price"] * qty
            total += subtotal
            lines.append(f"• {p['name'][lang]} × {qty} = ${subtotal}")
    lines.append("")
    lines.append(t(lang, "cart_total", total=total))
    kb = [
        [InlineKeyboardButton(t(lang, "checkout"), callback_data="checkout")],
        [InlineKeyboardButton(t(lang, "continue"), callback_data="shop")],
    ]
    await q.edit_message_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.MARKDOWN,
    )

async def checkout(q, context):
    lang = get_lang(context)
    cart = context.user_data.get("cart", {})
    if not cart:
        await q.answer(t(lang, "cart_empty_alert"))
        return
    await q.edit_message_text(
        t(lang, "checkout_msg"),
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "back"), callback_data="cart")]]),
        parse_mode=ParseMode.MARKDOWN,
    )

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = get_lang(context)
    await update.message.reply_text(t(lang, "use_start"))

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
    app.add_handler(CommandHandler("lang", cmd_lang))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(error_handler)
    logger.info("🚀 KSP Express Bot v0.3 starting (multi-language)...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

if __name__ == "__main__":
    main()