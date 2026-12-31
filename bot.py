"""
KSP Express Bot - v0.5: Railway PostgreSQL + Staff System
"""
import os
import json
import logging
import psycopg2
from psycopg2 import pool as pgpool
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
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

# ------------------ Connection Pool ------------------
db_pool = None
try:
    if DATABASE_URL:
        db_pool = pgpool.SimpleConnectionPool(1, 10, DATABASE_URL)
        logger.info("✅ PostgreSQL pool created")
    else:
        logger.warning("⚠️ DATABASE_URL not set — memory mode only")
except Exception as e:
    logger.error("❌ DB pool init failed: %s", e)

def get_conn():
    return db_pool.getconn()

def release_conn(conn):
    try:
        db_pool.putconn(conn)
    except Exception:
        pass

def init_db():
    if not db_pool:
        return
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id BIGINT PRIMARY KEY,
                    first_name TEXT,
                    username TEXT,
                    lang TEXT DEFAULT 'ar',
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    last_seen TIMESTAMPTZ DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS carts (
                    user_id BIGINT PRIMARY KEY,
                    items JSONB DEFAULT '{}'::jsonb,
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS orders (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    items JSONB NOT NULL,
                    total NUMERIC NOT NULL,
                    status TEXT DEFAULT 'pending',
                    created_at TIMESTAMPTZ DEFAULT NOW()
                );
            """)
            conn.commit()
        logger.info("✅ DB tables ready")
    except Exception as e:
        conn.rollback()
        logger.error("❌ init_db: %s", e)
    finally:
        release_conn(conn)

# ------------------ DB Helpers ------------------
def db_upsert_user(uid, first_name, username, lang):
    if not db_pool: return
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO users (user_id, first_name, username, lang, last_seen)
                VALUES (%s, %s, %s, %s, NOW())
                ON CONFLICT (user_id) DO UPDATE SET
                    first_name = EXCLUDED.first_name,
                    username = EXCLUDED.username,
                    lang = EXCLUDED.lang,
                    last_seen = NOW();
            """, (uid, first_name or "", username or "", lang or "ar"))
            conn.commit()
    except Exception as e:
        conn.rollback()
        logger.error("DB upsert_user: %s", e)
    finally:
        release_conn(conn)

def db_get_lang(uid):
    if not db_pool: return None
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT lang FROM users WHERE user_id = %s LIMIT 1;", (uid,))
            row = cur.fetchone()
            return row[0] if row else None
    except Exception as e:
        logger.error("DB get_lang: %s", e)
        return None
    finally:
        release_conn(conn)

def db_save_cart(uid, cart):
    if not db_pool: return
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO carts (user_id, items, updated_at)
                VALUES (%s, %s::jsonb, NOW())
                ON CONFLICT (user_id) DO UPDATE SET
                    items = EXCLUDED.items,
                    updated_at = NOW();
            """, (uid, json.dumps(cart)))
            conn.commit()
    except Exception as e:
        conn.rollback()
        logger.error("DB save_cart: %s", e)
    finally:
        release_conn(conn)

def db_load_cart(uid):
    if not db_pool: return {}
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT items FROM carts WHERE user_id = %s LIMIT 1;", (uid,))
            row = cur.fetchone()
            return row[0] if row and row[0] else {}
    except Exception as e:
        logger.error("DB load_cart: %s", e)
        return {}
    finally:
        release_conn(conn)

def db_count(table):
    if not db_pool: return -1
    if table not in ("users", "carts", "orders"): return -1
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM {table};")
            return cur.fetchone()[0]
    except Exception as e:
        logger.error("DB count %s: %s", table, e)
        return -1
    finally:
        release_conn(conn)

# ------------------ الموظفون ------------------
STAFF = {
    1741732142: {"name": "مبینا کریمی",  "role": "admin"},
    1581481851: {"name": "فرزاد کریمی",  "role": "admin"},
    1716473607: {"name": "فرشته کریمی",  "role": "staff"},
    802142764:  {"name": "اسماعیلی",     "role": "manager"},
}

def staff_role(uid): return STAFF.get(uid, {}).get("role")
def staff_name(uid): return STAFF.get(uid, {}).get("name")

# ------------------ الفئات ------------------
CATEGORIES = {
    "carpets":     {"ar": "🧵 سجاد",       "fa": "🧵 فرش",         "en": "🧵 Carpets"},
    "saffron":     {"ar": "🌾 زعفران",      "fa": "🌾 زعفران",      "en": "🌾 Saffron"},
    "nuts":        {"ar": "🥜 مكسرات",      "fa": "🥜 آجیل",        "en": "🥜 Nuts"},
    "handicrafts": {"ar": "🎨 حرف يدوية",   "fa": "🎨 صنایع دستی",  "en": "🎨 Handicrafts"},
    "food":        {"ar": "🍯 أغذية",       "fa": "🍯 مواد غذایی",  "en": "🍯 Food"},
}

PRODUCTS = {
    "carpet_1": {"category":"carpets","price":1200,"stock":5,"rating":4.9,
        "name":{"ar":"سجادة كاشان يدوية","fa":"فرش دستباف کاشان","en":"Kashan Handmade Carpet"},
        "desc":{"ar":"سجادة كاشان يدوية أصلية 100%، مقاس 2×3 متر، صوف طبيعي، تصميم تقليدي فاخر.",
                "fa":"فرش دستباف اصیل کاشان، اندازه ۲×۳ متر، پشم طبیعی، طرح سنتی لوکس.",
                "en":"100% authentic handmade Kashan carpet, 2×3m, natural wool, luxury traditional design."}},
    "carpet_2": {"category":"carpets","price":800,"stock":3,"rating":4.8,
        "name":{"ar":"سجادة تبريز فاخرة","fa":"فرش دستباف تبریز","en":"Tabriz Luxury Carpet"},
        "desc":{"ar":"سجادة تبريز يدوية، مقاس 1.5×2.5 متر، حرير وصوف، تصميم إيراني أصيل.",
                "fa":"فرش دستباف تبریز، اندازه ۱٫۵×۲٫۵ متر، ابریشم و پشم، طرح اصیل ایرانی.",
                "en":"Handmade Tabriz carpet, 1.5×2.5m, silk and wool, authentic Iranian design."}},
    "saffron_1": {"category":"saffron","price":45,"stock":100,"rating":5.0,
        "name":{"ar":"زعفران سمنان 10غ","fa":"زعفران سمنان ۱۰ گرم","en":"Semnan Saffron 10g"},
        "desc":{"ar":"زعفران سمنان فاخر درجة أولى، 10 غرام، لون ورائحة استثنائية.",
                "fa":"زعفران ممتاز سمنان درجه یک، ۱۰ گرم، رنگ و عطر استثنایی.",
                "en":"Premium Semnan saffron, first grade, 10g, exceptional color and aroma."}},
    "saffron_2": {"category":"saffron","price":28,"stock":150,"rating":4.9,
        "name":{"ar":"زعفران ممتاز 5غ","fa":"زعفران ممتاز ۵ گرم","en":"Premium Saffron 5g"},
        "desc":{"ar":"زعفران إيراني ممتاز، 5 غرام، معبأ في علبة هدايا.",
                "fa":"زعفران ممتاز ایرانی، ۵ گرم، بسته‌بندی جعبه هدیه.",
                "en":"Premium Iranian saffron, 5g, gift box packaging."}},
    "nuts_1": {"category":"nuts","price":35,"stock":80,"rating":4.8,
        "name":{"ar":"فستق كرمان 1 كغم","fa":"پسته کرمان ۱ کیلوگرم","en":"Kerman Pistachio 1kg"},
        "desc":{"ar":"فستق كرمان الإيراني، محمص ومملح، درجة أولى.",
                "fa":"پسته کرمان ایرانی، بو داده و شور، درجه یک.",
                "en":"Iranian Kerman pistachios, roasted and salted, first grade."}},
    "nuts_2": {"category":"nuts","price":22,"stock":120,"rating":4.7,
        "name":{"ar":"لوز إيراني 1 كغم","fa":"بادام ایرانی ۱ کیلوگرم","en":"Iranian Almond 1kg"},
        "desc":{"ar":"لوز إيراني فاخر، محمص طبيعي، غني بالفوائد.",
                "fa":"بادام ممتاز ایرانی، بو داده طبیعی، سرشار از خواص.",
                "en":"Premium Iranian almonds, naturally roasted, rich in benefits."}},
    "nuts_3": {"category":"nuts","price":40,"stock":60,"rating":4.9,
        "name":{"ar":"مكسرات مشكلة فاخرة 1 كغم","fa":"آجیل مخلوط ممتاز ۱ کیلوگرم","en":"Luxury Mixed Nuts 1kg"},
        "desc":{"ar":"تشكيلة فاخرة من الفستق واللوز والكاجو والبندق الإيراني.",
                "fa":"ترکیبی لوکس از پسته، بادام، بادام هندی و فندق ایرانی.",
                "en":"Luxury mix of Iranian pistachios, almonds, cashews, and hazelnuts."}},
    "handicraft_1": {"category":"handicrafts","price":95,"stock":15,"rating":4.8,
        "name":{"ar":"طقم صينية نحاسية","fa":"ست سینی مسی","en":"Copper Tray Set"},
        "desc":{"ar":"طقم صينية نحاسية إيرانية منقوشة يدوياً من أصفهان.",
                "fa":"ست سینی مسی ایرانی، قلم‌زنی دستی از اصفهان.",
                "en":"Iranian copper tray set, hand-engraved from Isfahan."}},
    "handicraft_2": {"category":"handicrafts","price":55,"stock":25,"rating":4.7,
        "name":{"ar":"إبريق شاي إيراني","fa":"قوری چای ایرانی","en":"Iranian Teapot"},
        "desc":{"ar":"إبريق شاي نحاسي مطعم بالخط الفارسي، صناعة يدوية.",
                "fa":"قوری چای مسی با خط فارسی، ساخت دست.",
                "en":"Copper teapot decorated with Persian calligraphy, handmade."}},
    "handicraft_3": {"category":"handicrafts","price":65,"stock":20,"rating":4.9,
        "name":{"ar":"طبق سيراميك مينائي","fa":"بشقاب سرامیک مینایی","en":"Enamel Ceramic Plate"},
        "desc":{"ar":"طبق سيراميك إيراني مزخرف بألوان الميناء، قطر 30 سم.",
                "fa":"بشقاب سرامیک ایرانی با رنگ‌آمیزی مینا، قطر ۳۰ سانتی‌متر.",
                "en":"Iranian ceramic plate decorated with enamel colors, 30cm diameter."}},
    "food_1": {"category":"food","price":32,"stock":90,"rating":4.9,
        "name":{"ar":"عسل جبلي إيراني 1 كغم","fa":"عسل کوهی ایرانی ۱ کیلوگرم","en":"Iranian Mountain Honey 1kg"},
        "desc":{"ar":"عسل جبلي طبيعي 100% من جبال إيران، غني بالفوائد.",
                "fa":"عسل طبیعی کوهی ۱۰۰٪ از کوه‌های ایران، سرشار از خواص.",
                "en":"100% natural mountain honey from Iranian mountains, rich in benefits."}},
    "food_2": {"category":"food","price":18,"stock":100,"rating":4.8,
        "name":{"ar":"تين مجفف 500 غرام","fa":"انجیر خشک ۵۰۰ گرم","en":"Dried Figs 500g"},
        "desc":{"ar":"تين إيراني مجفف فاخر، حبة كبيرة، طعم طبيعي.",
                "fa":"انجیر خشک ممتاز ایرانی، دانه درشت، طعم طبیعی.",
                "en":"Premium Iranian dried figs, large size, natural taste."}},
}

# ------------------ الترجمات ------------------
T = {
    "ar": {"welcome":"🛍️ *أهلاً بك في KSP Express*\n\nالسوق السيادي للمنتجات الإيرانية الأصلية 🇮🇷\n\n_اختر من القائمة:_",
        "choose_lang":"🌐 *اختر لغتك:*","shop":"🛒 تسوق الآن","cart":"🛍️ سلتي","track":"📦 تتبع طلبي",
        "wallet":"💳 رصيدي","settings":"⚙️ الإعدادات","choose_category":"🛒 *اختر الفئة:*",
        "choose_product":"اختر منتجاً:","back":"⬅️ رجوع","back_cats":"⬅️ رجوع للفئات","back_main":"🏠 الرئيسية",
        "add_to_cart":"➕ أضف إلى السلة","added":"✅ *تمت الإضافة!*\n\n*{name}* — ${price}\nالكمية: *{qty}*",
        "continue":"⬅️ متابعة التسوق","view_cart":"🛍️ عرض السلة","cart_empty":"🛍️ سلتك فارغة.",
        "cart_title":"🛍️ *سلتك:*","cart_total":"💰 *الإجمالي: ${total}*","checkout":"✅ إتمام الشراء",
        "checkout_msg":"💳 *إتمام الشراء*\n\nقريباً: الدفع عبر TON / Stripe / COD",
        "coming_soon":"🚧 *{feature}* — قريباً.","price":"💰 السعر","stock":"📦 المخزون","rating":"⭐ التقييم",
        "pieces":"قطعة","not_found_product":"منتج غير موجود","not_found_category":"فئة غير موجودة",
        "cart_empty_alert":"السلة فارغة","use_start":"🤖 استخدم /start للتسوق.",
        "feature_track":"تتبع الطلب","feature_wallet":"المحفظة"},
    "fa": {"welcome":"🛍️ *به KSP Express خوش آمدید*\n\nبازار حاکمیتی محصولات اصیل ایرانی 🇮🇷\n\n_از منو انتخاب کنید:_",
        "choose_lang":"🌐 *زبان را انتخاب کنید:*","shop":"🛒 خرید کنید","cart":"🛍️ سبد خرید","track":"📦 پیگیری",
        "wallet":"💳 کیف پول","settings":"⚙️ تنظیمات","choose_category":"🛒 *دسته‌بندی:*",
        "choose_product":"محصول را انتخاب کنید:","back":"⬅️ بازگشت","back_cats":"⬅️ دسته‌بندی‌ها","back_main":"🏠 خانه",
        "add_to_cart":"➕ افزودن","added":"✅ *اضافه شد!*\n\n*{name}* — ${price}\nتعداد: *{qty}*",
        "continue":"⬅️ ادامه","view_cart":"🛍️ سبد","cart_empty":"🛍️ سبد خالی است.",
        "cart_title":"🛍️ *سبد:*","cart_total":"💰 *مجموع: ${total}*","checkout":"✅ تکمیل خرید",
        "checkout_msg":"💳 *تکمیل خرید*\n\nبه‌زودی: TON / Stripe / COD",
        "coming_soon":"🚧 *{feature}* — به‌زودی.","price":"💰 قیمت","stock":"📦 موجودی","rating":"⭐ امتیاز",
        "pieces":"عدد","not_found_product":"یافت نشد","not_found_category":"دسته یافت نشد",
        "cart_empty_alert":"سبد خالی","use_start":"🤖 از /start استفاده کنید.",
        "feature_track":"پیگیری","feature_wallet":"کیف پول"},
    "en": {"welcome":"🛍️ *Welcome to KSP Express*\n\nSovereign marketplace for authentic Iranian products 🇮🇷\n\n_Choose from menu:_",
        "choose_lang":"🌐 *Choose language:*","shop":"🛒 Shop Now","cart":"🛍️ My Cart","track":"📦 Track",
        "wallet":"💳 Wallet","settings":"⚙️ Settings","choose_category":"🛒 *Category:*",
        "choose_product":"Choose product:","back":"⬅️ Back","back_cats":"⬅️ Categories","back_main":"🏠 Home",
        "add_to_cart":"➕ Add","added":"✅ *Added!*\n\n*{name}* — ${price}\nQty: *{qty}*",
        "continue":"⬅️ Continue","view_cart":"🛍️ Cart","cart_empty":"🛍️ Cart is empty.",
        "cart_title":"🛍️ *Cart:*","cart_total":"💰 *Total: ${total}*","checkout":"✅ Checkout",
        "checkout_msg":"💳 *Checkout*\n\nSoon: TON / Stripe / COD",
        "coming_soon":"🚧 *{feature}* — coming soon.","price":"💰 Price","stock":"📦 Stock","rating":"⭐ Rating",
        "pieces":"pcs","not_found_product":"Not found","not_found_category":"Category not found",
        "cart_empty_alert":"Cart empty","use_start":"🤖 Use /start.",
        "feature_track":"Track","feature_wallet":"Wallet"},
}

def t(lang, key, **kw):
    s = T.get(lang, T["ar"]).get(key, T["ar"].get(key, key))
    return s.format(**kw) if kw else s

def get_lang(context):
    return context.user_data.get("lang", "ar")

# ------------------ لوحات المفاتيح ------------------
def lang_kb(back=False):
    kb = [
        [InlineKeyboardButton("🇸🇦 العربية", callback_data="setlang_ar")],
        [InlineKeyboardButton("🇮🇷 فارسی", callback_data="setlang_fa")],
        [InlineKeyboardButton("🇬🇧 English", callback_data="setlang_en")],
    ]
    if back: kb.append([InlineKeyboardButton("🏠", callback_data="menu")])
    return InlineKeyboardMarkup(kb)

def main_menu_kb(lang, uid=None):
    kb = [
        [InlineKeyboardButton(t(lang, "shop"), callback_data="shop")],
        [InlineKeyboardButton(t(lang, "cart"), callback_data="cart"),
         InlineKeyboardButton(t(lang, "track"), callback_data="track")],
        [InlineKeyboardButton(t(lang, "wallet"), callback_data="wallet"),
         InlineKeyboardButton(t(lang, "settings"), callback_data="settings")],
    ]
    if uid and staff_role(uid):
        kb.append([InlineKeyboardButton(f"🔐 {staff_name(uid)}", callback_data="admin")])
    return InlineKeyboardMarkup(kb)

# ------------------ المعالجات ------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    logger.info("Start: %s (id=%s)", user.first_name, user.id)

    if "lang" not in context.user_data:
        dl = db_get_lang(user.id)
        if dl: context.user_data["lang"] = dl
    if "cart" not in context.user_data:
        dc = db_load_cart(user.id)
        if dc: context.user_data["cart"] = dc

    db_upsert_user(user.id, user.first_name, user.username, context.user_data.get("lang"))

    if "lang" not in context.user_data:
        await update.message.reply_text(
            t("ar", "choose_lang"), reply_markup=lang_kb(False), parse_mode=ParseMode.MARKDOWN,
        )
        return

    lang = context.user_data["lang"]
    await update.message.reply_text(
        t(lang, "welcome"), reply_markup=main_menu_kb(lang, user.id), parse_mode=ParseMode.MARKDOWN,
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
    uid = q.from_user.id
    logger.info("Callback: %s from %s", data, uid)

    if data.startswith("setlang_"):
        nl = data[8:]
        if nl not in T: nl = "ar"
        context.user_data["lang"] = nl
        u = q.from_user
        db_upsert_user(u.id, u.first_name, u.username, nl)
        await q.edit_message_text(
            t(nl, "welcome"), reply_markup=main_menu_kb(nl, uid), parse_mode=ParseMode.MARKDOWN,
        )
        return

    if data == "menu":
        await q.edit_message_text(
            t(lang, "welcome"), reply_markup=main_menu_kb(lang, uid), parse_mode=ParseMode.MARKDOWN,
        )
        return

    if data == "settings":
        await q.edit_message_text(
            t(lang, "choose_lang"), reply_markup=lang_kb(True), parse_mode=ParseMode.MARKDOWN,
        )
        return

    if data == "shop":           await show_categories(q, lang); return
    if data.startswith("cat_"):  await show_category(q, context, data[4:]); return
    if data.startswith("prod_"): await show_product(q, context, data[5:]); return
    if data.startswith("add_"):  await add_to_cart(q, context, data[4:]); return
    if data == "cart":           await show_cart(q, context); return
    if data == "checkout":       await checkout(q, context); return

    if data == "admin":          await admin_panel(q, context); return
    if data == "adm_stats":      await adm_stats(q, context); return
    if data in ("adm_orders", "adm_users", "adm_staff"):
        await adm_placeholder(q, context, data); return

    if data in ("track", "wallet"):
        await q.edit_message_text(
            t(lang, "coming_soon", feature=t(lang, f"feature_{data}")),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "back_main"), callback_data="menu")]]),
            parse_mode=ParseMode.MARKDOWN,
        )

async def show_categories(q, lang):
    kb = [[InlineKeyboardButton(name[lang], callback_data=f"cat_{cid}")]
          for cid, name in CATEGORIES.items()]
    kb.append([InlineKeyboardButton(t(lang, "view_cart"), callback_data="cart")])
    await q.edit_message_text(t(lang, "choose_category"), reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.MARKDOWN)

async def show_category(q, context, cid):
    lang = get_lang(context)
    if cid not in CATEGORIES:
        await q.answer(t(lang, "not_found_category")); return
    prods = [(pid, p) for pid, p in PRODUCTS.items() if p["category"] == cid]
    kb = [[InlineKeyboardButton(f"{p['name'][lang]} — ${p['price']}", callback_data=f"prod_{pid}")]
          for pid, p in prods]
    kb.append([InlineKeyboardButton(t(lang, "back_cats"), callback_data="shop")])
    await q.edit_message_text(
        f"*{CATEGORIES[cid][lang]}*\n\n{t(lang, 'choose_product')}",
        reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.MARKDOWN,
    )

async def show_product(q, context, pid):
    lang = get_lang(context)
    p = PRODUCTS.get(pid)
    if not p:
        await q.answer(t(lang, "not_found_product")); return
    stars = "⭐" * int(round(p.get("rating", 5)))
    text = (
        f"*{p['name'][lang]}*\n\n{p['desc'][lang]}\n\n"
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
    if not p: return
    cart = context.user_data.setdefault("cart", {})
    cart[pid] = cart.get(pid, 0) + 1
    db_save_cart(q.from_user.id, cart)
    kb = [
        [InlineKeyboardButton(t(lang, "view_cart"), callback_data="cart")],
        [InlineKeyboardButton(t(lang, "continue"), callback_data="shop")],
    ]
    await q.edit_message_text(
        t(lang, "added", name=p['name'][lang], price=p['price'], qty=cart[pid]),
        reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.MARKDOWN,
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
            sub = p["price"] * qty
            total += sub
            lines.append(f"• {p['name'][lang]} × {qty} = ${sub}")
    lines.append("")
    lines.append(t(lang, "cart_total", total=total))
    kb = [
        [InlineKeyboardButton(t(lang, "checkout"), callback_data="checkout")],
        [InlineKeyboardButton(t(lang, "continue"), callback_data="shop")],
    ]
    await q.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.MARKDOWN)

async def checkout(q, context):
    lang = get_lang(context)
    if not context.user_data.get("cart"):
        await q.answer(t(lang, "cart_empty_alert")); return
    await q.edit_message_text(
        t(lang, "checkout_msg"),
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "back"), callback_data="cart")]]),
        parse_mode=ParseMode.MARKDOWN,
    )

async def admin_panel(q, context):
    uid = q.from_user.id
    role = staff_role(uid)
    if not role:
        await q.answer("⛔"); return
    name = staff_name(uid)
    kb = [[InlineKeyboardButton("📊 إحصائيات", callback_data="adm_stats")]]
    if role in ("admin", "manager"):
        kb.append([InlineKeyboardButton("📦 الطلبات", callback_data="adm_orders"),
                   InlineKeyboardButton("👥 المستخدمون", callback_data="adm_users")])
    if role == "admin":
        kb.append([InlineKeyboardButton("👔 الموظفون", callback_data="adm_staff")])
    kb.append([InlineKeyboardButton("🏠 الرئيسية", callback_data="menu")])
    await q.edit_message_text(
        f"🔐 *لوحة التحكم*\n\n👤 {name}\n🎭 {role}",
        reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.MARKDOWN,
    )

async def adm_stats(q, context):
    if not staff_role(q.from_user.id):
        await q.answer("⛔"); return
    if not db_pool:
        await q.edit_message_text(
            "⚠️ قاعدة البيانات غير متصلة.\nأضف DATABASE_URL في Railway Variables.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️", callback_data="admin")]]),
        )
        return
    users = db_count("users")
    orders = db_count("orders")
    carts = db_count("carts")
    await q.edit_message_text(
        f"📊 *الإحصائيات*\n\n👥 المستخدمون: {users}\n🛒 السلات: {carts}\n📦 الطلبات: {orders}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ رجوع", callback_data="admin")]]),
        parse_mode=ParseMode.MARKDOWN,
    )

async def adm_placeholder(q, context, data):
    if not staff_role(q.from_user.id): return
    msgs = {
        "adm_orders": "📦 *الطلبات*\n\nقريباً في الخطوة القادمة.",
        "adm_users":  "👥 *المستخدمون*\n\nقريباً في الخطوة القادمة.",
        "adm_staff":  "👔 *الموظفون*\n\n" + "\n".join(
            f"• {s['name']} — `{s['role']}`" for s in STAFF.values()
        ),
    }
    await q.edit_message_text(
        msgs.get(data, "🚧"),
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ رجوع", callback_data="admin")]]),
        parse_mode=ParseMode.MARKDOWN,
    )

async def handle_text(update, context):
    lang = get_lang(context)
    await update.message.reply_text(t(lang, "use_start"))

async def error_handler(update, context):
    logger.error("Error: %s", context.error, exc_info=context.error)

# ------------------ التشغيل ------------------
def main():
    if not BOT_TOKEN:
        raise SystemExit("❌ BOT_TOKEN not set in Railway Variables.")
    init_db()
    app = ApplicationBuilder().token(BOT_TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", start))
    app.add_handler(CommandHandler("shop", start))
    app.add_handler(CommandHandler("lang", cmd_lang))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(error_handler)
    logger.info("🚀 KSP Express Bot v0.5 starting (Railway Postgres)...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

if __name__ == "__main__":
    main()