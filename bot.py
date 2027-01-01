"""
KSP Express Bot - v0.7: Unified Gateway + In-Memory Fallback
"""
import os
import json
import logging
import asyncio
import psycopg2
from psycopg2 import pool as pgpool
import aiohttp
from aiohttp import web
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, Bot as TGBot
from telegram.constants import ParseMode

logging.basicConfig(format="%(asctime)s | %(levelname)s | %(name)s | %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("KSP")

# ---------- CONFIG ----------
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BALE_TOKEN = os.getenv("BALE_BOT_TOKEN", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
PORT = int(os.getenv("PORT", "8080"))

WEBHOOK_BASE_URL = os.getenv("WEBHOOK_BASE_URL", "").strip().rstrip("/")
if not WEBHOOK_BASE_URL:
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if domain:
        WEBHOOK_BASE_URL = f"https://{domain}"
        logger.info("🔍 Auto-detected domain: %s", WEBHOOK_BASE_URL)

BALE_API = f"https://tapi.bale.ai/bot{BALE_TOKEN}"

# ---------- IN-MEMORY CACHE (FALLBACK) ----------
USER_LANG_CACHE = {}   # uid -> lang
CART_CACHE = {}        # uid -> {pid: qty}

# ---------- DB POOL ----------
db_pool = None
try:
    if DATABASE_URL:
        db_pool = pgpool.SimpleConnectionPool(1, 10, DATABASE_URL)
        logger.info("✅ PostgreSQL pool created")
    else:
        logger.warning("⚠️ DATABASE_URL not set - memory mode only")
except Exception as e:
    logger.error("❌ DB pool failed: %s", e)

def get_conn():
    return db_pool.getconn()

def release_conn(conn):
    try:
        db_pool.putconn(conn)
    except Exception:
        pass

def init_db():
    if not db_pool:
        logger.warning("⚠️ init_db skipped (no DB)")
        return
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id BIGINT PRIMARY KEY,
                    first_name TEXT,
                    username TEXT,
                    lang TEXT,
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

# ---------- DB HELPERS (WITH MEMORY FALLBACK) ----------
def db_upsert_user(uid, first_name, username, lang=None):
    # Always update memory first
    if lang is not None:
        USER_LANG_CACHE[uid] = lang
    if not db_pool: return
    try:
        conn = get_conn()
        try:
            with conn.cursor() as cur:
                if lang is None:
                    cur.execute("""
                        INSERT INTO users (user_id, first_name, username, last_seen)
                        VALUES (%s, %s, %s, NOW())
                        ON CONFLICT (user_id) DO UPDATE SET
                            first_name = EXCLUDED.first_name,
                            username = EXCLUDED.username,
                            last_seen = NOW();
                    """, (uid, first_name or "", username or ""))
                else:
                    cur.execute("""
                        INSERT INTO users (user_id, first_name, username, lang, last_seen)
                        VALUES (%s, %s, %s, %s, NOW())
                        ON CONFLICT (user_id) DO UPDATE SET
                            first_name = EXCLUDED.first_name,
                            username = EXCLUDED.username,
                            lang = EXCLUDED.lang,
                            last_seen = NOW();
                    """, (uid, first_name or "", username or "", lang))
                conn.commit()
        finally:
            release_conn(conn)
    except Exception as e:
        logger.warning("DB upsert_user (memory fallback): %s", e)

def db_get_lang(uid):
    # Memory first
    if uid in USER_LANG_CACHE:
        return USER_LANG_CACHE[uid]
    if not db_pool: return None
    try:
        conn = get_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT lang FROM users WHERE user_id = %s LIMIT 1;", (uid,))
                row = cur.fetchone()
                if row and row[0]:
                    USER_LANG_CACHE[uid] = row[0]
                    return row[0]
                return None
        finally:
            release_conn(conn)
    except Exception as e:
        logger.warning("DB get_lang: %s", e)
        return None

def db_save_cart(uid, cart):
    # ALWAYS update memory first
    CART_CACHE[uid] = dict(cart)
    if not db_pool: return
    try:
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
        finally:
            release_conn(conn)
    except Exception as e:
        logger.warning("DB save_cart (memory fallback): %s", e)

def db_load_cart(uid):
    # Memory first - key fix!
    if uid in CART_CACHE:
        return dict(CART_CACHE[uid])
    if not db_pool: return {}
    try:
        conn = get_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT items FROM carts WHERE user_id = %s LIMIT 1;", (uid,))
                row = cur.fetchone()
                if row and row[0]:
                    CART_CACHE[uid] = dict(row[0])
                    return dict(row[0])
                return {}
        finally:
            release_conn(conn)
    except Exception as e:
        logger.warning("DB load_cart: %s", e)
        return {}

def db_count(table):
    if not db_pool: return -1
    if table not in ("users", "carts", "orders"): return -1
    try:
        conn = get_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) FROM {table};")
                return cur.fetchone()[0]
        finally:
            release_conn(conn)
    except Exception as e:
        logger.warning("DB count: %s", e)
        return -1

# ---------- STAFF ----------
STAFF = {
    1741732142: {"name": "مبینا کریمی",  "role": "admin"},
    1581481851: {"name": "فرزاد کریمی",  "role": "admin"},
    1716473607: {"name": "فرشته کریمی",  "role": "staff"},
    802142764:  {"name": "اسماعیلی",     "role": "manager"},
}
def staff_role(uid): return STAFF.get(uid, {}).get("role")
def staff_name(uid): return STAFF.get(uid, {}).get("name")

# ---------- CATALOG ----------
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

# ---------- TRANSLATIONS ----------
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

# ---------- KEYBOARDS ----------
def kb_dict(rows):
    return {"inline_keyboard": [[{"text": tx, "callback_data": d} for tx, d in row] for row in rows]}

def dict_to_tg_kb(d):
    if not d: return None
    rows = [[InlineKeyboardButton(b["text"], callback_data=b.get("callback_data")) for b in row]
            for row in d["inline_keyboard"]]
    return InlineKeyboardMarkup(rows)

def lang_rows():
    return [[("🇸🇦 العربية", "setlang_ar")], [("🇮🇷 فارسی", "setlang_fa")], [("🇬🇧 English", "setlang_en")]]

def main_menu_rows(lang, uid=None):
    rows = [
        [(t(lang, "shop"), "shop")],
        [(t(lang, "cart"), "cart"), (t(lang, "track"), "track")],
        [(t(lang, "wallet"), "wallet"), (t(lang, "settings"), "settings")],
    ]
    if uid and staff_role(uid):
        rows.append([(f"🔐 {staff_name(uid)}", "admin")])
    return rows

# ---------- BUSINESS LOGIC ----------
def biz_start(uid, first_name="", username=""):
    db_upsert_user(uid, first_name, username, None)
    lang = db_get_lang(uid)
    if not lang:
        return (T["ar"]["choose_lang"], kb_dict(lang_rows()))
    return (T[lang]["welcome"], kb_dict(main_menu_rows(lang, uid)))

def biz_text(uid, text):
    lang = db_get_lang(uid) or "ar"
    return (t(lang, "use_start"), kb_dict(main_menu_rows(lang, uid)))

def biz_callback(uid, data, first_name="", username=""):
    db_upsert_user(uid, first_name, username, None)
    lang = db_get_lang(uid) or "ar"

    if data.startswith("setlang_"):
        nl = data[8:]
        if nl not in T: nl = "ar"
        db_upsert_user(uid, first_name, username, nl)
        return (T[nl]["welcome"], kb_dict(main_menu_rows(nl, uid)))

    if data == "menu":
        return (T[lang]["welcome"], kb_dict(main_menu_rows(lang, uid)))

    if data == "settings":
        return (T[lang]["choose_lang"], kb_dict(lang_rows()))

    if data == "shop":
        rows = [[(CATEGORIES[cid][lang], f"cat_{cid}")] for cid in CATEGORIES]
        rows.append([(t(lang, "view_cart"), "cart")])
        return (t(lang, "choose_category"), kb_dict(rows))

    if data.startswith("cat_"):
        cid = data[4:]
        if cid not in CATEGORIES:
            return (t(lang, "not_found_category"), kb_dict([[("⬅️", "shop")]]))
        prods = [(pid, p) for pid, p in PRODUCTS.items() if p["category"] == cid]
        rows = [[(f"{p['name'][lang]} — ${p['price']}", f"prod_{pid}")] for pid, p in prods]
        rows.append([(t(lang, "back_cats"), "shop")])
        return (f"*{CATEGORIES[cid][lang]}*\n\n{t(lang, 'choose_product')}", kb_dict(rows))

    if data.startswith("prod_"):
        pid = data[5:]
        p = PRODUCTS.get(pid)
        if not p:
            return (t(lang, "not_found_product"), kb_dict([[("⬅️", "shop")]]))
        stars = "⭐" * int(round(p.get("rating", 5)))
        text = (f"*{p['name'][lang]}*\n\n{p['desc'][lang]}\n\n"
                f"{t(lang, 'price')}: *${p['price']}*\n"
                f"{t(lang, 'stock')}: {p['stock']} {t(lang, 'pieces')}\n"
                f"{t(lang, 'rating')}: {stars} ({p.get('rating', 5)})")
        rows = [
            [(t(lang, "add_to_cart"), f"add_{pid}")],
            [(t(lang, "back"), f"cat_{p['category']}")],
        ]
        return (text, kb_dict(rows))

    if data.startswith("add_"):
        pid = data[4:]
        p = PRODUCTS.get(pid)
        if not p:
            return (t(lang, "not_found_product"), kb_dict([[("⬅️", "shop")]]))
        cart = db_load_cart(uid)
        cart[pid] = cart.get(pid, 0) + 1
        db_save_cart(uid, cart)
        text = t(lang, "added", name=p["name"][lang], price=p["price"], qty=cart[pid])
        rows = [[(t(lang, "view_cart"), "cart")], [(t(lang, "continue"), "shop")]]
        return (text, kb_dict(rows))

    if data == "cart":
        cart = db_load_cart(uid)
        if not cart:
            return (t(lang, "cart_empty"), kb_dict([[(t(lang, "shop"), "shop")]]))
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
        rows = [[(t(lang, "checkout"), "checkout")], [(t(lang, "continue"), "shop")]]
        return ("\n".join(lines), kb_dict(rows))

    if data == "checkout":
        cart = db_load_cart(uid)
        if not cart:
            return (t(lang, "cart_empty_alert"), kb_dict([[(t(lang, "shop"), "shop")]]))
        return (t(lang, "checkout_msg"), kb_dict([[(t(lang, "back"), "cart")]]))

    if data == "admin":
        role = staff_role(uid)
        if not role:
            return (None, None)
        name = staff_name(uid)
        rows = [[("📊 إحصائيات", "adm_stats")]]
        if role in ("admin", "manager"):
            rows.append([("📦 الطلبات", "adm_orders"), ("👥 المستخدمون", "adm_users")])
        if role == "admin":
            rows.append([("👔 الموظفون", "adm_staff")])
        rows.append([("🏠 الرئيسية", "menu")])
        return (f"🔐 *لوحة التحكم*\n\n👤 {name}\n🎭 {role}", kb_dict(rows))

    if data == "adm_stats":
        if not staff_role(uid): return (None, None)
        users = db_count("users")
        orders = db_count("orders")
        carts = db_count("carts")
        db_status = "✅ متصلة" if db_pool else "⚠️ ذاكرة فقط"
        text = f"📊 *الإحصائيات*\n\n🗄️ DB: {db_status}\n👥 المستخدمون: {users}\n🛒 السلات: {carts}\n📦 الطلبات: {orders}"
        return (text, kb_dict([[("⬅️ رجوع", "admin")]]))

    if data == "adm_orders":
        if not staff_role(uid): return (None, None)
        return ("📦 *الطلبات*\n\nقريباً في الخطوة القادمة.", kb_dict([[("⬅️ رجوع", "admin")]]))

    if data == "adm_users":
        if not staff_role(uid): return (None, None)
        return ("👥 *المستخدمون*\n\nقريباً في الخطوة القادمة.", kb_dict([[("⬅️ رجوع", "admin")]]))

    if data == "adm_staff":
        if staff_role(uid) != "admin": return (None, None)
        lines = "\n".join(f"• {s['name']} — `{s['role']}`" for s in STAFF.values())
        return (f"👔 *الموظفون*\n\n{lines}", kb_dict([[("⬅️ رجوع", "admin")]]))

    if data in ("track", "wallet"):
        return (t(lang, "coming_soon", feature=t(lang, f"feature_{data}")),
                kb_dict([[(t(lang, "back_main"), "menu")]]))

    return (t(lang, "use_start"), kb_dict(main_menu_rows(lang, uid)))

# ---------- TELEGRAM ----------
tg_bot = None

async def tg_send(chat_id, text, kb_data=None, edit_msg_id=None):
    if not tg_bot or not text: return
    kb = dict_to_tg_kb(kb_data) if kb_data else None
    try:
        if edit_msg_id:
            await tg_bot.edit_message_text(
                chat_id=chat_id, message_id=edit_msg_id,
                text=text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
        else:
            await tg_bot.send_message(
                chat_id=chat_id, text=text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        if "message is not modified" in str(e).lower():
            return
        logger.error("TG send: %s", e)

async def tg_webhook(request):
    try:
        data = await request.json()
        update = Update.de_json(data, tg_bot)

        if update.message and update.message.text:
            txt = update.message.text.strip()
            u = update.effective_user
            uid = u.id
            if txt.startswith(("/start", "/help", "/shop")):
                text, kb = biz_start(uid, u.first_name or "", u.username or "")
            elif txt.startswith("/lang"):
                lang = db_get_lang(uid) or "ar"
                text, kb = t(lang, "choose_lang"), kb_dict(lang_rows())
            else:
                text, kb = biz_text(uid, txt)
            await tg_send(update.message.chat_id, text, kb)

        elif update.callback_query:
            q = update.callback_query
            await q.answer()
            u = q.from_user
            uid = u.id
            text, kb = biz_callback(uid, q.data, u.first_name or "", u.username or "")
            if text and q.message:
                await tg_send(q.message.chat_id, text, kb, edit_msg_id=q.message.message_id)

        return web.Response(text="ok")
    except Exception as e:
        logger.error("TG webhook: %s", e)
        return web.Response(text="ok")

# ---------- BALE ----------
async def bale_api_call(method, payload):
    if not BALE_TOKEN: return None
    url = f"{BALE_API}/{method}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload) as resp:
                txt = await resp.text()
                if resp.status != 200:
                    logger.error("Bale %s [%s]: %s", method, resp.status, txt[:200])
                    return None
                try: return json.loads(txt)
                except: return txt
    except Exception as e:
        logger.error("Bale API error: %s", e)
        return None

async def bale_send(chat_id, text, kb_data=None, edit_msg_id=None):
    if not text: return
    if edit_msg_id:
        payload = {"chat_id": chat_id, "message_id": edit_msg_id, "text": text, "parse_mode": "Markdown"}
        if kb_data: payload["reply_markup"] = kb_data
        await bale_api_call("editMessageText", payload)
    else:
        payload = {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
        if kb_data: payload["reply_markup"] = kb_data
        await bale_api_call("sendMessage", payload)

async def bale_webhook(request):
    try:
        data = await request.json()

        if "message" in data:
            msg = data["message"]
            u = msg.get("from", {})
            uid = u.get("id")
            fn = u.get("first_name", "") or ""
            un = u.get("username", "") or ""
            txt = (msg.get("text") or "").strip()
            chat_id = msg.get("chat", {}).get("id", uid)

            if txt.startswith(("/start", "/help", "/shop")):
                text, kb = biz_start(uid, fn, un)
            elif txt.startswith("/lang"):
                lang = db_get_lang(uid) or "ar"
                text, kb = t(lang, "choose_lang"), kb_dict(lang_rows())
            else:
                text, kb = biz_text(uid, txt)
            await bale_send(chat_id, text, kb)

        elif "callback_query" in data:
            cq = data["callback_query"]
            u = cq.get("from", {})
            uid = u.get("id")
            fn = u.get("first_name", "") or ""
            un = u.get("username", "") or ""
            dstr = cq.get("data", "")
            msg = cq.get("message") or {}
            chat_id = msg.get("chat", {}).get("id", uid)
            mid = msg.get("message_id")

            await bale_api_call("answerCallbackQuery", {"callback_query_id": cq.get("id")})

            text, kb = biz_callback(uid, dstr, fn, un)
            if text and mid:
                await bale_send(chat_id, text, kb, edit_msg_id=mid)
            elif text:
                await bale_send(chat_id, text, kb)

        return web.Response(text="ok")
    except Exception as e:
        logger.error("Bale webhook: %s", e)
        return web.Response(text="ok")

# ---------- MAIN ----------
async def main():
    global tg_bot
    init_db()

    if not BOT_TOKEN:
        raise SystemExit("❌ BOT_TOKEN missing in Railway Variables")

    tg_bot = TGBot(token=BOT_TOKEN)

    if not WEBHOOK_BASE_URL:
        raise SystemExit("❌ WEBHOOK_BASE_URL غير مضبوط - فعّل Public Domain")

    try:
        await tg_bot.set_webhook(f"{WEBHOOK_BASE_URL}/tg/webhook", drop_pending_updates=True)
        logger.info("✅ Telegram webhook: %s/tg/webhook", WEBHOOK_BASE_URL)
    except Exception as e:
        logger.error("❌ TG webhook failed: %s", e)

    if BALE_TOKEN:
        r = await bale_api_call("setWebhook", {"url": f"{WEBHOOK_BASE_URL}/bale/webhook"})
        logger.info("✅ Bale webhook set: %s", r)
    else:
        logger.warning("⚠️ BALE_BOT_TOKEN not set")

    app = web.Application()
    app.router.add_post("/tg/webhook", tg_webhook)
    app.router.add_post("/bale/webhook", bale_webhook)
    app.router.add_get("/", lambda r: web.Response(text="KSP Express Running"))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("🚀 Gateway on port %d (DB=%s, TG=%s, Bale=%s)",
                PORT, "OK" if db_pool else "MEM", bool(BOT_TOKEN), bool(BALE_TOKEN))

    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())