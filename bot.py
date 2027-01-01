"""
KSP Express Bot v1.1: Mandatory Start + Version Sync
"""
import os, json, logging, asyncio, secrets, time
import psycopg2
from psycopg2 import pool as pgpool
import aiohttp
from aiohttp import web
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, Bot as TGBot, BotCommand
from telegram.constants import ParseMode

logging.basicConfig(format="%(asctime)s | %(levelname)s | %(name)s | %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("KSP")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BALE_TOKEN = os.getenv("BALE_BOT_TOKEN", "").strip()
DATABASE_URL = os.getenv("DATABASE_PUBLIC_URL", "").strip() or os.getenv("DATABASE_URL", "").strip()
PORT = int(os.getenv("PORT", "8080"))

WEBHOOK_BASE_URL = os.getenv("WEBHOOK_BASE_URL", "").strip().rstrip("/")
if not WEBHOOK_BASE_URL:
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if domain:
        WEBHOOK_BASE_URL = f"https://{domain}"

BALE_API = f"https://tapi.bale.ai/bot{BALE_TOKEN}" if BALE_TOKEN else ""

# ---------- SESSION SYNC ----------
BOT_SESSION_ID = secrets.token_hex(8)  # يتغير مع كل restart
USER_SYNC_SESSION = {}                  # uid -> session_id

def is_synced(uid):
    """True إذا كان المستخدم جديد (بلا لغة) أو مُزامن مع الجلسة الحالية"""
    if db_get_lang(uid) is None:
        return True  # مستخدم جديد - سيُوجَّه لـ /start
    return USER_SYNC_SESSION.get(uid) == BOT_SESSION_ID

def mark_synced(uid):
    USER_SYNC_SESSION[uid] = BOT_SESSION_ID

# ---------- CACHES ----------
USER_LANG_CACHE, CART_CACHE, LINK_CODES, AWAITING_LINK, LINKED_CACHE, ORDERS_CACHE = {}, {}, {}, {}, {}, []
ORDERS_COUNTER = [1000]

db_pool = None
try:
    if DATABASE_URL:
        db_pool = pgpool.SimpleConnectionPool(1, 10, DATABASE_URL)
        logger.info("✅ PostgreSQL pool created")
    else:
        logger.warning("⚠️ DATABASE_URL not set - memory mode")
except Exception as e:
    logger.error("❌ DB pool failed: %s", e)

def get_conn(): return db_pool.getconn() if db_pool else None
def release_conn(c):
    if c and db_pool:
        try: db_pool.putconn(c)
        except: pass

def init_db():
    if not db_pool: return
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (user_id BIGINT PRIMARY KEY, first_name TEXT, username TEXT, lang TEXT,
                    platform TEXT DEFAULT 'telegram', created_at TIMESTAMPTZ DEFAULT NOW(), last_seen TIMESTAMPTZ DEFAULT NOW());
                CREATE TABLE IF NOT EXISTS carts (user_id BIGINT PRIMARY KEY, items JSONB DEFAULT '{}'::jsonb, updated_at TIMESTAMPTZ DEFAULT NOW());
                CREATE TABLE IF NOT EXISTS orders (id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL, items JSONB NOT NULL,
                    total NUMERIC NOT NULL, status TEXT DEFAULT 'pending', platform TEXT, created_at TIMESTAMPTZ DEFAULT NOW());
                CREATE TABLE IF NOT EXISTS linked_accounts (primary_user_id BIGINT PRIMARY KEY, primary_platform TEXT,
                    linked_user_id BIGINT NOT NULL, linked_platform TEXT);
            """)
            c.commit()
        logger.info("✅ DB tables ready")
    except Exception as e:
        c.rollback(); logger.error("❌ init_db: %s", e)
    finally: release_conn(c)

def db_upsert_user(uid, fn, un, lang=None, plat="telegram"):
    if lang: USER_LANG_CACHE[uid] = lang
    if not db_pool: return
    c = get_conn()
    try:
        with c.cursor() as cur:
            if lang:
                cur.execute("""INSERT INTO users (user_id,first_name,username,lang,platform,last_seen) VALUES (%s,%s,%s,%s,%s,NOW())
                    ON CONFLICT (user_id) DO UPDATE SET first_name=EXCLUDED.first_name,username=EXCLUDED.username,lang=EXCLUDED.lang,platform=EXCLUDED.platform,last_seen=NOW();""",
                    (uid, fn or "", un or "", lang, plat))
            else:
                cur.execute("""INSERT INTO users (user_id,first_name,username,platform,last_seen) VALUES (%s,%s,%s,%s,NOW())
                    ON CONFLICT (user_id) DO UPDATE SET first_name=EXCLUDED.first_name,username=EXCLUDED.username,platform=EXCLUDED.platform,last_seen=NOW();""",
                    (uid, fn or "", un or "", plat))
            c.commit()
    except Exception as e: logger.warning("upsert: %s", e)
    finally: release_conn(c)

def db_get_lang(uid):
    if uid in USER_LANG_CACHE: return USER_LANG_CACHE[uid]
    if not db_pool: return None
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT lang FROM users WHERE user_id=%s LIMIT 1;", (uid,))
            r = cur.fetchone()
            if r and r[0]: USER_LANG_CACHE[uid] = r[0]; return r[0]
        return None
    except: return None
    finally: release_conn(c)

def db_get_linked(uid):
    if uid in LINKED_CACHE: return LINKED_CACHE[uid]
    if not db_pool: return None
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT linked_user_id,linked_platform FROM linked_accounts WHERE primary_user_id=%s LIMIT 1;", (uid,))
            r = cur.fetchone()
            if r: LINKED_CACHE[uid] = (r[0], r[1]); return LINKED_CACHE[uid]
            cur.execute("SELECT primary_user_id,primary_platform FROM linked_accounts WHERE linked_user_id=%s LIMIT 1;", (uid,))
            r = cur.fetchone()
            if r: LINKED_CACHE[uid] = (r[0], r[1]); return LINKED_CACHE[uid]
        return None
    except: return None
    finally: release_conn(c)

def db_link_accounts(u1, p1, u2, p2):
    LINKED_CACHE[u1] = (u2, p2); LINKED_CACHE[u2] = (u1, p1)
    if not db_pool: return True
    c = get_conn()
    try:
        with c.cursor() as cur:
            for a, b, x, y in [(u1, p1, u2, p2), (u2, p2, u1, p1)]:
                cur.execute("""INSERT INTO linked_accounts (primary_user_id,primary_platform,linked_user_id,linked_platform)
                    VALUES (%s,%s,%s,%s) ON CONFLICT (primary_user_id) DO UPDATE SET linked_user_id=EXCLUDED.linked_user_id,linked_platform=EXCLUDED.linked_platform;""",
                    (a, b, x, y))
            c.commit()
        return True
    except Exception as e: c.rollback(); logger.error("link: %s", e); return False
    finally: release_conn(c)

def db_save_cart(uid, cart):
    CART_CACHE[uid] = dict(cart)
    linked = db_get_linked(uid)
    if linked: CART_CACHE[linked[0]] = dict(cart)
    if not db_pool: return
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("""INSERT INTO carts (user_id,items,updated_at) VALUES (%s,%s::jsonb,NOW())
                ON CONFLICT (user_id) DO UPDATE SET items=EXCLUDED.items,updated_at=NOW();""", (uid, json.dumps(cart)))
            if linked:
                cur.execute("""INSERT INTO carts (user_id,items,updated_at) VALUES (%s,%s::jsonb,NOW())
                    ON CONFLICT (user_id) DO UPDATE SET items=EXCLUDED.items,updated_at=NOW();""", (linked[0], json.dumps(cart)))
            c.commit()
    except Exception as e: logger.warning("save_cart: %s", e)
    finally: release_conn(c)

def db_load_cart(uid):
    if uid in CART_CACHE: return dict(CART_CACHE[uid])
    if not db_pool: return {}
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT items FROM carts WHERE user_id=%s LIMIT 1;", (uid,))
            r = cur.fetchone()
            if r and r[0]: CART_CACHE[uid] = dict(r[0]); return dict(r[0])
        return {}
    except: return {}
    finally: release_conn(c)

def db_clear_cart(uid):
    CART_CACHE[uid] = {}
    linked = db_get_linked(uid)
    if linked: CART_CACHE[linked[0]] = {}
    if not db_pool: return
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("UPDATE carts SET items='{}'::jsonb WHERE user_id=%s;", (uid,))
            if linked: cur.execute("UPDATE carts SET items='{}'::jsonb WHERE user_id=%s;", (linked[0],))
            c.commit()
    except: pass
    finally: release_conn(c)

def db_create_order(uid, items, total, plat="telegram"):
    if not db_pool:
        ORDERS_COUNTER[0] += 1; oid = ORDERS_COUNTER[0]
        ORDERS_CACHE.append({"id": oid, "uid": uid, "total": total, "status": "pending", "plat": plat})
        return oid
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("INSERT INTO orders (user_id,items,total,platform) VALUES (%s,%s::jsonb,%s,%s) RETURNING id;",
                        (uid, json.dumps(items), total, plat))
            oid = cur.fetchone()[0]; c.commit(); return oid
    except Exception as e: c.rollback(); logger.error("order: %s", e); return None
    finally: release_conn(c)

def db_get_orders(limit=15):
    if not db_pool:
        return [(o["id"], o["uid"], None, o["total"], o["status"], o["plat"], None) for o in ORDERS_CACHE[-limit:][::-1]]
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("""SELECT o.id,o.user_id,u.first_name,o.total,o.status,o.platform,o.created_at
                FROM orders o LEFT JOIN users u ON u.user_id=o.user_id ORDER BY o.created_at DESC LIMIT %s;""", (limit,))
            return cur.fetchall()
    except: return []
    finally: release_conn(c)

def db_get_user_carts(limit=15):
    if not db_pool:
        return [(uid, None, c, None) for uid, c in CART_CACHE.items() if c][:limit]
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("""SELECT c.user_id,u.first_name,c.items,c.updated_at FROM carts c LEFT JOIN users u ON u.user_id=c.user_id
                WHERE c.items!='{}'::jsonb ORDER BY c.updated_at DESC LIMIT %s;""", (limit,))
            return cur.fetchall()
    except: return []
    finally: release_conn(c)

def db_count(table):
    if not db_pool:
        if table == "users": return len(USER_LANG_CACHE)
        if table == "carts": return len([c for c in CART_CACHE.values() if c])
        if table == "orders": return len(ORDERS_CACHE)
        return -1
    if table not in ("users", "carts", "orders"): return -1
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM {table};")
            return cur.fetchone()[0]
    except: return -1
    finally: release_conn(c)

STAFF = {
    1741732142: {"name": "مبینا کریمی", "role": "admin"},
    1581481851: {"name": "فرزاد کریمی", "role": "admin"},
    1716473607: {"name": "فرشته کریمی", "role": "staff"},
    802142764:  {"name": "اسماعیلی",    "role": "manager"},
}
def staff_role(uid): return STAFF.get(uid, {}).get("role")
def staff_name(uid): return STAFF.get(uid, {}).get("name")

CATEGORIES = {
    "carpets":     {"ar": "🧵 سجاد", "fa": "🧵 فرش", "en": "🧵 Carpets"},
    "saffron":     {"ar": "🌾 زعفران", "fa": "🌾 زعفران", "en": "🌾 Saffron"},
    "nuts":        {"ar": "🥜 مكسرات", "fa": "🥜 آجیل", "en": "🥜 Nuts"},
    "handicrafts": {"ar": "🎨 حرف يدوية", "fa": "🎨 صنایع دستی", "en": "🎨 Handicrafts"},
    "food":        {"ar": "🍯 أغذية", "fa": "🍯 مواد غذایی", "en": "🍯 Food"},
}

PRODUCTS = {
    "carpet_1": {"category":"carpets","price":1200,"stock":5,"rating":4.9,
        "name":{"ar":"سجادة كاشان يدوية","fa":"فرش دستباف کاشان","en":"Kashan Handmade Carpet"},
        "desc":{"ar":"سجادة كاشان يدوية أصلية 100%، 2×3 متر، صوف طبيعي.",
                "fa":"فرش دستباف اصیل کاشان، ۲×۳ متر، پشم طبیعی.",
                "en":"100% authentic handmade Kashan carpet, 2×3m, natural wool."}},
    "carpet_2": {"category":"carpets","price":800,"stock":3,"rating":4.8,
        "name":{"ar":"سجادة تبريز فاخرة","fa":"فرش دستباف تبریز","en":"Tabriz Luxury Carpet"},
        "desc":{"ar":"سجادة تبريز يدوية، 1.5×2.5 متر، حرير وصوف.",
                "fa":"فرش دستباف تبریز، ۱٫۵×۲٫۵ متر، ابریشم و پشم.",
                "en":"Handmade Tabriz carpet, 1.5×2.5m, silk and wool."}},
    "saffron_1": {"category":"saffron","price":45,"stock":100,"rating":5.0,
        "name":{"ar":"زعفران سمنان 10غ","fa":"زعفران سمنان ۱۰ گرم","en":"Semnan Saffron 10g"},
        "desc":{"ar":"زعفران سمنان فاخر درجة أولى، 10 غرام.",
                "fa":"زعفران ممتاز سمنان درجه یک، ۱۰ گرم.",
                "en":"Premium Semnan saffron, first grade, 10g."}},
    "saffron_2": {"category":"saffron","price":28,"stock":150,"rating":4.9,
        "name":{"ar":"زعفران ممتاز 5غ","fa":"زعفران ممتاز ۵ گرم","en":"Premium Saffron 5g"},
        "desc":{"ar":"زعفران إيراني ممتاز، 5 غرام، علبة هدايا.",
                "fa":"زعفران ممتاز ایرانی، ۵ گرم، جعبه هدیه.",
                "en":"Premium Iranian saffron, 5g, gift box."}},
    "nuts_1": {"category":"nuts","price":35,"stock":80,"rating":4.8,
        "name":{"ar":"فستق كرمان 1 كغم","fa":"پسته کرمان ۱ کیلوگرم","en":"Kerman Pistachio 1kg"},
        "desc":{"ar":"فستق كرمان الإيراني، محمص ومملح.",
                "fa":"پسته کرمان ایرانی، بو داده و شور.",
                "en":"Iranian Kerman pistachios, roasted and salted."}},
    "nuts_2": {"category":"nuts","price":22,"stock":120,"rating":4.7,
        "name":{"ar":"لوز إيراني 1 كغم","fa":"بادام ایرانی ۱ کیلوگرم","en":"Iranian Almond 1kg"},
        "desc":{"ar":"لوز إيراني فاخر، محمص طبيعي.","fa":"بادام ممتاز ایرانی، بو داده طبیعی.","en":"Premium Iranian almonds, naturally roasted."}},
    "nuts_3": {"category":"nuts","price":40,"stock":60,"rating":4.9,
        "name":{"ar":"مكسرات مشكلة فاخرة 1 كغم","fa":"آجیل مخلوط ممتاز ۱ کیلوگرم","en":"Luxury Mixed Nuts 1kg"},
        "desc":{"ar":"فستق ولوز وكاجو وبندق إيراني.","fa":"پسته، بادام، بادام هندی و فندق ایرانی.","en":"Pistachios, almonds, cashews, hazelnuts."}},
    "handicraft_1": {"category":"handicrafts","price":95,"stock":15,"rating":4.8,
        "name":{"ar":"طقم صينية نحاسية","fa":"ست سینی مسی","en":"Copper Tray Set"},
        "desc":{"ar":"طقم صينية نحاسية منقوشة من أصفهان.","fa":"ست سینی مسی قلم‌زنی از اصفهان.","en":"Copper tray set, hand-engraved from Isfahan."}},
    "handicraft_2": {"category":"handicrafts","price":55,"stock":25,"rating":4.7,
        "name":{"ar":"إبريق شاي إيراني","fa":"قوری چای ایرانی","en":"Iranian Teapot"},
        "desc":{"ar":"إبريق شاي نحاسي بالخط الفارسي.","fa":"قوری چای مسی با خط فارسی.","en":"Copper teapot with Persian calligraphy."}},
    "handicraft_3": {"category":"handicrafts","price":65,"stock":20,"rating":4.9,
        "name":{"ar":"طبق سيراميك مينائي","fa":"بشقاب سرامیک مینایی","en":"Enamel Ceramic Plate"},
        "desc":{"ar":"طبق سيراميك إيراني مزخرف، 30 سم.","fa":"بشقاب سرامیک ایرانی مینا، ۳۰ سانتی‌متر.","en":"Iranian ceramic plate, enamel, 30cm."}},
    "food_1": {"category":"food","price":32,"stock":90,"rating":4.9,
        "name":{"ar":"عسل جبلي إيراني 1 كغم","fa":"عسل کوهی ایرانی ۱ کیلوگرم","en":"Iranian Mountain Honey 1kg"},
        "desc":{"ar":"عسل جبلي طبيعي 100%.","fa":"عسل طبیعی کوهی ۱۰۰٪.","en":"100% natural mountain honey."}},
    "food_2": {"category":"food","price":18,"stock":100,"rating":4.8,
        "name":{"ar":"تين مجفف 500 غرام","fa":"انجیر خشک ۵۰۰ گرم","en":"Dried Figs 500g"},
        "desc":{"ar":"تين إيراني مجفف فاخر.","fa":"انجیر خشک ممتاز ایرانی.","en":"Premium Iranian dried figs."}},
}

T = {
    "ar": {"welcome":"🛍️ *أهلاً بك في KSP Express*\n\nالسوق السيادي للمنتجات الإيرانية الأصلية 🇮🇷\n\n_اختر من القائمة:_",
        "choose_lang":"🌐 *اختر لغتك:*","shop":"🛒 تسوق الآن","cart":"🛍️ سلتي","track":"📦 تتبع طلبي",
        "wallet":"💳 رصيدي","settings":"⚙️ الإعدادات","choose_category":"🛒 *اختر الفئة:*",
        "choose_product":"اختر منتجاً:","back":"⬅️ رجوع","back_cats":"⬅️ رجوع للفئات","back_main":"🏠 الرئيسية",
        "add_to_cart":"➕ أضف إلى السلة","added":"✅ *تمت الإضافة!*\n\n*{name}* — ${price}\nالكمية: *{qty}*",
        "continue":"⬅️ متابعة التسوق","view_cart":"🛍️ عرض السلة","cart_empty":"🛍️ سلتك فارغة.",
        "cart_title":"🛍️ *سلتك:*","cart_total":"💰 *الإجمالي: ${total}*","checkout":"✅ إتمام الشراء",
        "checkout_done":"✅ *تم إنشاء طلبك!*\n\nرقم الطلب: *#{oid}*\nالإجمالي: *${total}*",
        "coming_soon":"🚧 *{feature}* — قريباً.","price":"💰 السعر","stock":"📦 المخزون","rating":"⭐ التقييم",
        "pieces":"قطعة","not_found_product":"منتج غير موجود","not_found_category":"فئة غير موجودة",
        "cart_empty_alert":"السلة فارغة","use_start":"🤖 استخدم /start للتسوق.",
        "feature_track":"تتبع الطلب","feature_wallet":"المحفظة",
        "link_btn":"🔗 ربط الحساب","link_desc":"اربط حسابك بين تليجرام وبله لتشارك سلة واحدة",
        "link_generate":"🔗 *رمز الربط:* `{code}`\n\nافتح البوت من المنصة الأخرى ← ⚙️ الإعدادات ← 🔗 ربط ← أدخل الرمز.",
        "link_enter":"📝 *أدخل رمز الربط:*", "link_success":"✅ *تم الربط!* سلتك الآن مشتركة.",
        "link_invalid":"❌ رمز غير صالح.","link_already":"⚠️ حسابك مرتبط بالفعل.",
        "admin_orders":"📦 الطلبات","admin_users":"👥 المستخدمون","admin_staff":"👔 الموظفون",
        "admin_stats":"📊 إحصائيات","no_orders":"لا توجد طلبات بعد.","no_carts":"لا توجد سلات نشطة.",
        "need_refresh":"🔄 *تم تحديث البوت!*\n\nاضغط الزر أدناه للمتابعة.",
        "refresh_btn":"🔄 تحديث الآن"},
    "fa": {"welcome":"🛍️ *به KSP Express خوش آمدید*\n\nبازار حاکمیتی محصولات اصیل ایرانی 🇮🇷\n\n_از منو انتخاب کنید:_",
        "choose_lang":"🌐 *زبان را انتخاب کنید:*","shop":"🛒 خرید کنید","cart":"🛍️ سبد خرید","track":"📦 پیگیری",
        "wallet":"💳 کیف پول","settings":"⚙️ تنظیمات","choose_category":"🛒 *دسته‌بندی:*",
        "choose_product":"محصول را انتخاب کنید:","back":"⬅️ بازگشت","back_cats":"⬅️ دسته‌بندی‌ها","back_main":"🏠 خانه",
        "add_to_cart":"➕ افزودن","added":"✅ *اضافه شد!*\n\n*{name}* — ${price}\nتعداد: *{qty}*",
        "continue":"⬅️ ادامه","view_cart":"🛍️ سبد","cart_empty":"🛍️ سبد خالی است.",
        "cart_title":"🛍️ *سبد:*","cart_total":"💰 *مجموع: ${total}*","checkout":"✅ تکمیل خرید",
        "checkout_done":"✅ *سفارش ایجاد شد!*\n\nشماره: *#{oid}*\nمجموع: *${total}*",
        "coming_soon":"🚧 *{feature}* — به‌زودی.","price":"💰 قیمت","stock":"📦 موجودی","rating":"⭐ امتیاز",
        "pieces":"عدد","not_found_product":"یافت نشد","not_found_category":"دسته یافت نشد",
        "cart_empty_alert":"سبد خالی","use_start":"🤖 از /start استفاده کنید.",
        "feature_track":"پیگیری","feature_wallet":"کیف پول",
        "link_btn":"🔗 اتصال حساب","link_desc":"حساب خود را بین تلگرام و بله متصل کنید",
        "link_generate":"🔗 *کد اتصال:* `{code}`\n\nاز پلتفرم دیگر ← ⚙️ تنظیمات ← 🔗 اتصال ← کد را وارد کنید.",
        "link_enter":"📝 *کد اتصال را وارد کنید:*", "link_success":"✅ *متصل شد!*",
        "link_invalid":"❌ کد نامعتبر.","link_already":"⚠️ قبلاً متصل شده.",
        "admin_orders":"📦 سفارشات","admin_users":"👥 کاربران","admin_staff":"👔 کارمندان",
        "admin_stats":"📊 آمار","no_orders":"سفارشی نیست.","no_carts":"سبد فعالی نیست.",
        "need_refresh":"🔄 *بله به‌روزرسانی شد!*\n\nبرای ادامه دکمه زیر را بزنید.",
        "refresh_btn":"🔄 به‌روزرسانی"},
    "en": {"welcome":"🛍️ *Welcome to KSP Express*\n\nSovereign marketplace for authentic Iranian products 🇮🇷\n\n_Choose from menu:_",
        "choose_lang":"🌐 *Choose language:*","shop":"🛒 Shop Now","cart":"🛍️ My Cart","track":"📦 Track",
        "wallet":"💳 Wallet","settings":"⚙️ Settings","choose_category":"🛒 *Category:*",
        "choose_product":"Choose product:","back":"⬅️ Back","back_cats":"⬅️ Categories","back_main":"🏠 Home",
        "add_to_cart":"➕ Add","added":"✅ *Added!*\n\n*{name}* — ${price}\nQty: *{qty}*",
        "continue":"⬅️ Continue","view_cart":"🛍️ Cart","cart_empty":"🛍️ Cart is empty.",
        "cart_title":"🛍️ *Cart:*","cart_total":"💰 *Total: ${total}*","checkout":"✅ Checkout",
        "checkout_done":"✅ *Order created!*\n\nOrder #*{oid}*\nTotal: *${total}*",
        "coming_soon":"🚧 *{feature}* — coming soon.","price":"💰 Price","stock":"📦 Stock","rating":"⭐ Rating",
        "pieces":"pcs","not_found_product":"Not found","not_found_category":"Category not found",
        "cart_empty_alert":"Cart empty","use_start":"🤖 Use /start.",
        "feature_track":"Track","feature_wallet":"Wallet",
        "link_btn":"🔗 Link Account","link_desc":"Link between Telegram and Bale to share one cart",
        "link_generate":"🔗 *Your code:* `{code}`\n\nOther platform ← ⚙️ Settings ← 🔗 Link ← Enter code.",
        "link_enter":"📝 *Enter code:*", "link_success":"✅ *Linked!*",
        "link_invalid":"❌ Invalid.","link_already":"⚠️ Already linked.",
        "admin_orders":"📦 Orders","admin_users":"👥 Users","admin_staff":"👔 Staff",
        "admin_stats":"📊 Stats","no_orders":"No orders.","no_carts":"No active carts.",
        "need_refresh":"🔄 *Bot updated!*\n\nPress the button below to continue.",
        "refresh_btn":"🔄 Refresh Now"},
}

def t(lang, key, **kw):
    s = T.get(lang, T["ar"]).get(key, T["ar"].get(key, key))
    return s.format(**kw) if kw else s

def kb_dict(rows):
    return {"inline_keyboard": [[{"text": tx, "callback_data": d} for tx, d in row] for row in rows]}

def dict_to_tg_kb(d):
    if not d: return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(b["text"], callback_data=b.get("callback_data")) for b in row] for row in d["inline_keyboard"]])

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

def settings_rows(lang, uid):
    rows = [[(t(lang, "choose_lang"), "settings_lang")], [(t(lang, "link_btn"), "link_menu")]]
    if staff_role(uid): rows.append([(f"🔐 {staff_name(uid)}", "admin")])
    rows.append([(t(lang, "back_main"), "menu")])
    return rows

def refresh_prompt(uid):
    """رسالة إجبارية للتحديث"""
    lang = db_get_lang(uid) or "ar"
    return (t(lang, "need_refresh"), kb_dict([[(t(lang, "refresh_btn"), "force_refresh")]]))

def biz_start(uid, fn="", un="", plat="telegram"):
    mark_synced(uid)  # ✅ /start يُزامن دائماً
    db_upsert_user(uid, fn, un, None, plat)
    lang = db_get_lang(uid)
    if not lang: return (T["ar"]["choose_lang"], kb_dict(lang_rows()))
    return (T[lang]["welcome"], kb_dict(main_menu_rows(lang, uid)))

def biz_text(uid, text, plat="telegram", fn="", un=""):
    # فحص الإصدار أولاً
    if not is_synced(uid):
        return refresh_prompt(uid)
    
    if AWAITING_LINK.get(uid):
        code = text.strip().upper()
        if code in LINK_CODES:
            other_uid, other_plat = LINK_CODES[code]
            db_link_accounts(uid, plat, other_uid, other_plat)
            del LINK_CODES[code]; del AWAITING_LINK[uid]
            lang = db_get_lang(uid) or "ar"
            return (t(lang, "link_success"), kb_dict(main_menu_rows(lang, uid)))
        else:
            lang = db_get_lang(uid) or "ar"
            return (t(lang, "link_invalid"), kb_dict([[(t(lang, "back_main"), "menu")]]))
    lang = db_get_lang(uid) or "ar"
    return (t(lang, "use_start"), kb_dict(main_menu_rows(lang, uid)))

def biz_callback(uid, data, fn="", un="", plat="telegram"):
    # 1) زر التحديث الإجباري
    if data == "force_refresh":
        mark_synced(uid)
        db_upsert_user(uid, fn, un, None, plat)
        lang = db_get_lang(uid) or "ar"
        return (T[lang]["welcome"], kb_dict(main_menu_rows(lang, uid)))
    
    # 2) اختيار اللغة - يُزامن (للمستخدمين الجدد)
    if data.startswith("setlang_"):
        nl = data[8:]
        if nl not in T: nl = "ar"
        mark_synced(uid)
        db_upsert_user(uid, fn, un, nl, plat)
        return (T[nl]["welcome"], kb_dict(main_menu_rows(nl, uid)))
    
    # 3) فحص الإصدار لكل الأزرار الأخرى
    if not is_synced(uid):
        return refresh_prompt(uid)
    
    # 4) باقي المنطق
    db_upsert_user(uid, fn, un, None, plat)
    lang = db_get_lang(uid) or "ar"

    if data == "menu": return (T[lang]["welcome"], kb_dict(main_menu_rows(lang, uid)))
    if data == "settings": return (f"⚙️ *{t(lang, 'settings')}*", kb_dict(settings_rows(lang, uid)))
    if data == "settings_lang": return (t(lang, "choose_lang"), kb_dict(lang_rows()))

    if data == "shop":
        rows = [[(CATEGORIES[cid][lang], f"cat_{cid}")] for cid in CATEGORIES]
        rows.append([(t(lang, "view_cart"), "cart")])
        return (t(lang, "choose_category"), kb_dict(rows))

    if data.startswith("cat_"):
        cid = data[4:]
        if cid not in CATEGORIES: return (t(lang, "not_found_category"), kb_dict([[(t(lang, "back_cats"), "shop")]]))
        prods = [(pid, p) for pid, p in PRODUCTS.items() if p["category"] == cid]
        rows = [[(f"{p['name'][lang]} — ${p['price']}", f"prod_{pid}")] for pid, p in prods]
        rows.append([(t(lang, "back_cats"), "shop")])
        return (f"*{CATEGORIES[cid][lang]}*\n\n{t(lang, 'choose_product')}", kb_dict(rows))

    if data.startswith("prod_"):
        pid = data[5:]; p = PRODUCTS.get(pid)
        if not p: return (t(lang, "not_found_product"), kb_dict([[(t(lang, "back_cats"), "shop")]]))
        stars = "⭐" * int(round(p.get("rating", 5)))
        text = (f"*{p['name'][lang]}*\n\n{p['desc'][lang]}\n\n{t(lang, 'price')}: *${p['price']}*\n"
                f"{t(lang, 'stock')}: {p['stock']} {t(lang, 'pieces')}\n{t(lang, 'rating')}: {stars} ({p.get('rating', 5)})")
        return (text, kb_dict([[(t(lang, "add_to_cart"), f"add_{pid}")], [(t(lang, "back"), f"cat_{p['category']}")]]))

    if data.startswith("add_"):
        pid = data[4:]; p = PRODUCTS.get(pid)
        if not p: return (t(lang, "not_found_product"), kb_dict([[(t(lang, "back_cats"), "shop")]]))
        cart = db_load_cart(uid); cart[pid] = cart.get(pid, 0) + 1; db_save_cart(uid, cart)
        return (t(lang, "added", name=p["name"][lang], price=p["price"], qty=cart[pid]),
                kb_dict([[(t(lang, "view_cart"), "cart")], [(t(lang, "continue"), "shop")]]))

    if data == "cart":
        cart = db_load_cart(uid)
        if not cart: return (t(lang, "cart_empty"), kb_dict([[(t(lang, "shop"), "shop")]]))
        lines = [t(lang, "cart_title"), ""]; total = 0
        for pid, qty in cart.items():
            if pid in PRODUCTS:
                p = PRODUCTS[pid]; sub = p["price"] * qty; total += sub
                lines.append(f"• {p['name'][lang]} × {qty} = ${sub}")
        lines.append(""); lines.append(t(lang, "cart_total", total=total))
        return ("\n".join(lines), kb_dict([[(t(lang, "checkout"), "checkout")], [(t(lang, "continue"), "shop")]]))

    if data == "checkout":
        cart = db_load_cart(uid)
        if not cart: return (t(lang, "cart_empty_alert"), kb_dict([[(t(lang, "shop"), "shop")]]))
        total = sum(PRODUCTS[pid]["price"] * qty for pid, qty in cart.items() if pid in PRODUCTS)
        oid = db_create_order(uid, cart, total, plat)
        if oid:
            db_clear_cart(uid)
            return (t(lang, "checkout_done", oid=oid, total=total), kb_dict([[(t(lang, "shop"), "shop")], [(t(lang, "back_main"), "menu")]]))
        return ("⚠️ فشل إنشاء الطلب.", kb_dict([[(t(lang, "back"), "cart")]]))

    if data == "link_menu":
        if db_get_linked(uid): return (t(lang, "link_already"), kb_dict([[(t(lang, "back_main"), "menu")]]))
        rows = [[("🔗 إنشاء رمز", "link_generate")], [("📝 إدخال رمز", "link_enter")], [(t(lang, "back_main"), "menu")]]
        return (t(lang, "link_desc"), kb_dict(rows))

    if data == "link_generate":
        if db_get_linked(uid): return (t(lang, "link_already"), kb_dict([[(t(lang, "back_main"), "menu")]]))
        code = f"KSP{secrets.token_hex(2).upper()}"
        LINK_CODES[code] = (uid, plat)
        return (t(lang, "link_generate", code=code), kb_dict([[(t(lang, "back_main"), "menu")]]))

    if data == "link_enter":
        AWAITING_LINK[uid] = True
        return (t(lang, "link_enter"), kb_dict([[(t(lang, "back_main"), "menu")]]))

    if data == "admin":
        role = staff_role(uid)
        if not role: return (None, None)
        rows = [[(t(lang, "admin_stats"), "adm_stats")]]
        if role in ("admin", "manager"):
            rows.append([(t(lang, "admin_orders"), "adm_orders"), (t(lang, "admin_users"), "adm_users")])
        if role == "admin": rows.append([(t(lang, "admin_staff"), "adm_staff")])
        rows.append([(t(lang, "back_main"), "menu")])
        return (f"🔐 *لوحة التحكم*\n\n👤 {staff_name(uid)}\n🎭 {role}", kb_dict(rows))

    if data == "adm_stats":
        if not staff_role(uid): return (None, None)
        db_status = "✅ متصلة" if db_pool else "⚠️ ذاكرة فقط"
        text = f"📊 *الإحصائيات*\n\n🗄️ DB: {db_status}\n👥 المستخدمون: {db_count('users')}\n🛒 السلات: {db_count('carts')}\n📦 الطلبات: {db_count('orders')}"
        return (text, kb_dict([[(t(lang, "back"), "admin")]]))

    if data == "adm_orders":
        if not staff_role(uid): return (None, None)
        orders = db_get_orders(15)
        if not orders: return (t(lang, "no_orders"), kb_dict([[(t(lang, "back"), "admin")]]))
        lines = ["📦 *الطلبات:*\n"]
        for o in orders:
            oid, ouid, name, total, status, plat, created = o
            lines.append(f"#{oid} — {name or ouid} — ${total} — `{status}` — {plat or 'tg'}")
        return ("\n".join(lines), kb_dict([[(t(lang, "back"), "admin")]]))

    if data == "adm_users":
        if not staff_role(uid): return (None, None)
        carts = db_get_user_carts(15)
        if not carts: return (t(lang, "no_carts"), kb_dict([[(t(lang, "back"), "admin")]]))
        lines = ["👥 *السلات النشطة:*\n"]
        for c in carts:
            cuid, name, items, updated = c
            n = sum(items.values()) if items else 0
            lines.append(f"👤 {name or cuid} — {n} منتج")
        return ("\n".join(lines), kb_dict([[(t(lang, "back"), "admin")]]))

    if data == "adm_staff":
        if staff_role(uid) != "admin": return (None, None)
        lines = "\n".join(f"• {s['name']} — `{s['role']}`" for s in STAFF.values())
        return (f"👔 *الموظفون*\n\n{lines}", kb_dict([[(t(lang, "back"), "admin")]]))

    if data in ("track", "wallet"):
        return (t(lang, "coming_soon", feature=t(lang, f"feature_{data}")), kb_dict([[(t(lang, "back_main"), "menu")]]))

    return (t(lang, "use_start"), kb_dict(main_menu_rows(lang, uid)))

tg_bot = None

async def tg_send(chat_id, text, kb_data=None, edit_msg_id=None):
    if not tg_bot or not text: return
    kb = dict_to_tg_kb(kb_data) if kb_data else None
    try:
        if edit_msg_id:
            await tg_bot.edit_message_text(chat_id=chat_id, message_id=edit_msg_id, text=text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
        else:
            await tg_bot.send_message(chat_id=chat_id, text=text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        if "message is not modified" in str(e).lower(): return
        logger.error("TG send: %s", e)

async def tg_webhook(request):
    try:
        data = await request.json()
        update = Update.de_json(data, tg_bot)
        if update.message and update.message.text:
            txt = update.message.text.strip(); u = update.effective_user; uid = u.id
            if txt.startswith(("/start", "/help")):
                text, kb = biz_start(uid, u.first_name or "", u.username or "", "telegram")
            elif txt.startswith("/shop"):
                text, kb = biz_callback(uid, "shop", u.first_name or "", u.username or "", "telegram")
            elif txt.startswith("/lang"):
                if not is_synced(uid):
                    text, kb = refresh_prompt(uid)
                else:
                    lang = db_get_lang(uid) or "ar"; text, kb = t(lang, "choose_lang"), kb_dict(lang_rows())
            else:
                text, kb = biz_text(uid, txt, "telegram", u.first_name or "", u.username or "")
            await tg_send(update.message.chat_id, text, kb)
        elif update.callback_query:
            q = update.callback_query; await q.answer(); u = q.from_user; uid = u.id
            text, kb = biz_callback(uid, q.data, u.first_name or "", u.username or "", "telegram")
            if text and q.message: await tg_send(q.message.chat_id, text, kb, edit_msg_id=q.message.message_id)
        return web.Response(text="ok")
    except Exception as e:
        logger.error("TG webhook: %s", e); return web.Response(text="ok")

async def bale_api_call(method, payload):
    if not BALE_TOKEN: return None
    url = f"{BALE_API}/{method}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload) as resp:
                txt = await resp.text()
                if resp.status != 200: logger.error("Bale %s: %s", method, txt[:200]); return None
                try: return json.loads(txt)
                except: return txt
    except Exception as e: logger.error("Bale API: %s", e); return None

async def bale_send(chat_id, text, kb_data=None, edit_msg_id=None):
    if not text: return
    if edit_msg_id:
        p = {"chat_id": chat_id, "message_id": edit_msg_id, "text": text, "parse_mode": "Markdown"}
        if kb_data: p["reply_markup"] = kb_data
        await bale_api_call("editMessageText", p)
    else:
        p = {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
        if kb_data: p["reply_markup"] = kb_data
        await bale_api_call("sendMessage", p)

async def bale_webhook(request):
    try:
        data = await request.json()
        if "message" in data:
            msg = data["message"]; u = msg.get("from", {}); uid = u.get("id")
            fn = u.get("first_name", "") or ""; un = u.get("username", "") or ""
            txt = (msg.get("text") or "").strip(); chat_id = msg.get("chat", {}).get("id", uid)
            if txt.startswith(("/start", "/help")):
                text, kb = biz_start(uid, fn, un, "bale")
            elif txt.startswith("/shop"):
                text, kb = biz_callback(uid, "shop", fn, un, "bale")
            elif txt.startswith("/lang"):
                if not is_synced(uid):
                    text, kb = refresh_prompt(uid)
                else:
                    lang = db_get_lang(uid) or "ar"; text, kb = t(lang, "choose_lang"), kb_dict(lang_rows())
            else:
                text, kb = biz_text(uid, txt, "bale", fn, un)
            await bale_send(chat_id, text, kb)
        elif "callback_query" in data:
            cq = data["callback_query"]; u = cq.get("from", {}); uid = u.get("id")
            fn = u.get("first_name", "") or ""; un = u.get("username", "") or ""
            dstr = cq.get("data", ""); msg = cq.get("message") or {}
            chat_id = msg.get("chat", {}).get("id", uid); mid = msg.get("message_id")
            await bale_api_call("answerCallbackQuery", {"callback_query_id": cq.get("id")})
            text, kb = biz_callback(uid, dstr, fn, un, "bale")
            if text and mid: await bale_send(chat_id, text, kb, edit_msg_id=mid)
            elif text: await bale_send(chat_id, text, kb)
        return web.Response(text="ok")
    except Exception as e:
        logger.error("Bale webhook: %s", e); return web.Response(text="ok")

async def main():
    global tg_bot
    init_db()
    if not BOT_TOKEN: raise SystemExit("❌ BOT_TOKEN missing")
    tg_bot = TGBot(token=BOT_TOKEN)
    if not WEBHOOK_BASE_URL: raise SystemExit("❌ WEBHOOK_BASE_URL missing")
    try:
        await tg_bot.set_webhook(f"{WEBHOOK_BASE_URL}/tg/webhook", drop_pending_updates=True)
        logger.info("✅ TG webhook: %s/tg/webhook", WEBHOOK_BASE_URL)
    except Exception as e: logger.error("❌ TG webhook: %s", e)
    # Bot commands menu (persistent ☰ button)
    try:
        await tg_bot.set_my_commands([
            BotCommand("start", "🔄 بدء / تحديث البوت"),
            BotCommand("shop", "🛒 التسوق"),
            BotCommand("lang", "🌐 تغيير اللغة"),
            BotCommand("help", "❓ مساعدة"),
        ])
        logger.info("✅ Bot commands menu set")
    except Exception as e:
        logger.warning("⚠️ Commands failed: %s", e)
    if BALE_TOKEN:
        r = await bale_api_call("setWebhook", {"url": f"{WEBHOOK_BASE_URL}/bale/webhook"})
        logger.info("✅ Bale webhook: %s", r)
    app = web.Application()
    app.router.add_post("/tg/webhook", tg_webhook)
    app.router.add_post("/bale/webhook", bale_webhook)
    app.router.add_get("/", lambda r: web.Response(text="KSP Express Running"))
    runner = web.AppRunner(app); await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT); await site.start()
    logger.info("🚀 v1.1 on port %d (DB=%s, TG=%s, Bale=%s, session=%s)",
                PORT, "OK" if db_pool else "MEM", bool(BOT_TOKEN), bool(BALE_TOKEN), BOT_SESSION_ID)
    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())