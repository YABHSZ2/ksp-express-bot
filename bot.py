"""
KSP Express Bot v1.4: Smart Search + Favorites
"""
import os, json, logging, asyncio, secrets, io, gzip
from datetime import datetime, timezone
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
    d = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if d: WEBHOOK_BASE_URL = f"https://{d}"
BALE_API = f"https://tapi.bale.ai/bot{BALE_TOKEN}" if BALE_TOKEN else ""

# ---------- BACKUP CONFIG ----------
S3_ENDPOINT = os.getenv("R2_ENDPOINT", "").strip()
S3_BUCKET = os.getenv("R2_BUCKET_NAME", "").strip()
S3_ACCESS = os.getenv("R2_ACCESS_KEY", "").strip()
S3_SECRET = os.getenv("R2_SECRET_KEY", "").strip()
BACKUP_PREFIX = os.getenv("BACKUP_PREFIX", "ksp-backups/").strip()
BACKUP_ENABLED = bool(S3_ENDPOINT and S3_BUCKET and S3_ACCESS and S3_SECRET)

# ---------- STATES ----------
BOT_SESSION_ID = secrets.token_hex(8)
USER_SYNC_SESSION = {}
AWAITING_SEARCH = set()
AWAITING_FEEDBACK = set()
AWAITING_PRODUCT = {}
AWAITING_LINK = {}
FAVORITES_CACHE = {}
USER_LANG_CACHE, CART_CACHE, LINK_CODES, LINKED_CACHE, ORDERS_CACHE = {}, {}, {}, {}, {}
ORDERS_COUNTER = [1000]

def clear_states(uid):
    AWAITING_SEARCH.discard(uid)
    AWAITING_FEEDBACK.discard(uid)
    AWAITING_PRODUCT.pop(uid, None)
    AWAITING_LINK.pop(uid, None)

def is_synced(uid):
    if db_get_lang(uid) is None: return True
    return USER_SYNC_SESSION.get(uid) == BOT_SESSION_ID
def mark_synced(uid): USER_SYNC_SESSION[uid] = BOT_SESSION_ID

# ---------- DB ----------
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
                CREATE TABLE IF NOT EXISTS feedback (id BIGSERIAL PRIMARY KEY, user_id BIGINT, text TEXT, created_at TIMESTAMPTZ DEFAULT NOW());
                CREATE TABLE IF NOT EXISTS products (id TEXT PRIMARY KEY, category TEXT, price NUMERIC, stock INT, rating NUMERIC DEFAULT 5,
                    image TEXT, name_ar TEXT, name_fa TEXT, name_en TEXT, desc_ar TEXT, desc_fa TEXT, desc_en TEXT, created_at TIMESTAMPTZ DEFAULT NOW());
                CREATE TABLE IF NOT EXISTS favorites (user_id BIGINT NOT NULL, product_id TEXT NOT NULL,
                    created_at TIMESTAMPTZ DEFAULT NOW(), PRIMARY KEY (user_id, product_id));
            """)
            c.commit()
        logger.info("✅ DB tables ready")
        load_products_from_db()
    except Exception as e:
        c.rollback(); logger.error("❌ init_db: %s", e)
    finally: release_conn(c)

def load_products_from_db():
    if not db_pool: return
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT id,category,price,stock,rating,image,name_ar,name_fa,name_en,desc_ar,desc_fa,desc_en FROM products;")
            rows = cur.fetchall()
        for r in rows:
            pid, cat, price, stock, rating, image, nar, nfa, nen, dar, dfa, den = r
            PRODUCTS[pid] = {
                "category": cat, "price": float(price), "stock": int(stock), "rating": float(rating or 5),
                "image": image or "",
                "name": {"ar": nar or "", "fa": nfa or "", "en": nen or ""},
                "desc": {"ar": dar or "", "fa": dfa or "", "en": den or ""},
            }
        if rows: logger.info("✅ Loaded %d products from DB", len(rows))
    except Exception as e:
        logger.error("load_products: %s", e)
    finally: release_conn(c)

def db_save_product(pid, cat, price, stock, image, nar, nfa, nen, dar, dfa, den):
    if not db_pool: return True
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("""INSERT INTO products (id,category,price,stock,image,name_ar,name_fa,name_en,desc_ar,desc_fa,desc_en)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (id) DO UPDATE SET category=EXCLUDED.category,price=EXCLUDED.price,stock=EXCLUDED.stock,
                    image=EXCLUDED.image,name_ar=EXCLUDED.name_ar,name_fa=EXCLUDED.name_fa,name_en=EXCLUDED.name_en,
                    desc_ar=EXCLUDED.desc_ar,desc_fa=EXCLUDED.desc_fa,desc_en=EXCLUDED.desc_en;""",
                (pid, cat, price, stock, image, nar, nfa, nen, dar, dfa, den))
            c.commit()
        return True
    except Exception as e: c.rollback(); logger.error("save_product: %s", e); return False
    finally: release_conn(c)

# ---------- FAVORITES DB ----------
def db_add_favorite(uid, pid):
    FAVORITES_CACHE.setdefault(uid, set()).add(pid)
    if not db_pool: return
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("INSERT INTO favorites (user_id,product_id) VALUES (%s,%s) ON CONFLICT DO NOTHING;", (uid, pid))
            c.commit()
    except Exception as e: logger.warning("fav_add: %s", e)
    finally: release_conn(c)

def db_remove_favorite(uid, pid):
    FAVORITES_CACHE.setdefault(uid, set()).discard(pid)
    if not db_pool: return
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("DELETE FROM favorites WHERE user_id=%s AND product_id=%s;", (uid, pid))
            c.commit()
    except: pass
    finally: release_conn(c)

def db_is_favorite(uid, pid):
    if uid in FAVORITES_CACHE: return pid in FAVORITES_CACHE[uid]
    if not db_pool: return False
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT 1 FROM favorites WHERE user_id=%s AND product_id=%s LIMIT 1;", (uid, pid))
            r = cur.fetchone()
            if r:
                FAVORITES_CACHE.setdefault(uid, set()).add(pid)
                return True
            return False
    except: return False
    finally: release_conn(c)

def db_get_favorites(uid):
    if uid in FAVORITES_CACHE: return list(FAVORITES_CACHE[uid])
    if not db_pool: return []
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT product_id FROM favorites WHERE user_id=%s;", (uid,))
            rows = cur.fetchall()
            pids = [r[0] for r in rows]
            FAVORITES_CACHE[uid] = set(pids)
            return pids
    except: return []
    finally: release_conn(c)

# ---------- USER DB ----------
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
                    VALUES (%s,%s,%s,%s) ON CONFLICT (primary_user_id) DO UPDATE SET linked_user_id=EXCLUDED.linked_user_id,linked_platform=EXCLUDED.linked_platform;""", (a, b, x, y))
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

def db_add_feedback(uid, text):
    if not db_pool: return True
    c = get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("INSERT INTO feedback (user_id,text) VALUES (%s,%s);", (uid, text))
            c.commit()
        return True
    except Exception as e: c.rollback(); logger.error("feedback: %s", e); return False
    finally: release_conn(c)

# ---------- BACKUP ----------
def do_backup():
    if not db_pool: return (False, "قاعدة البيانات غير متصلة")
    if not BACKUP_ENABLED: return (False, "إعدادات S3/R2 غير مكتملة")
    try:
        import subprocess, tempfile, os as _os
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        fname = f"{BACKUP_PREFIX}ksp-{timestamp}.sql.gz"
        res = subprocess.run(["pg_dump", "--no-owner", "--no-privileges", DATABASE_URL],
                             capture_output=True, text=True, timeout=300)
        if res.returncode != 0: return (False, f"pg_dump: {res.stderr[:200]}")
        compressed = gzip.compress(res.stdout.encode("utf-8"))
        import boto3
        s3 = boto3.client("s3", endpoint_url=S3_ENDPOINT, aws_access_key_id=S3_ACCESS,
                          aws_secret_access_key=S3_SECRET, region_name=os.getenv("S3_REGION", "us-east-1"))
        s3.put_object(Bucket=S3_BUCKET, Key=fname, Body=compressed)
        return (True, f"{fname} ({len(compressed)//1024} KB)")
    except Exception as e:
        logger.error("backup: %s", e)
        return (False, str(e)[:200])

# ---------- STAFF ----------
STAFF = {
    1741732142: {"name": "مبینا کریمی", "role": "admin"},
    1581481851: {"name": "فرزاد کریمی", "role": "admin"},
    1716473607: {"name": "فرشته کریمی", "role": "staff"},
    802142764:  {"name": "اسماعیلی",    "role": "manager"},
}
def staff_role(uid): return STAFF.get(uid, {}).get("role")
def staff_name(uid): return STAFF.get(uid, {}).get("name")

# ---------- CATALOG ----------
CATEGORIES = {
    "carpets":     {"ar": "🧵 السجاد الفاخر",     "fa": "🧵 فرش لوکس",           "en": "🧵 Luxury Carpets"},
    "saffron":     {"ar": "🌿 الزعفران الأصيل",    "fa": "🌿 زعفران اصیل",        "en": "🌿 Authentic Saffron"},
    "nuts":        {"ar": "🥜 المكسرات الفاخرة",   "fa": "🥜 آجیل ممتاز",          "en": "🥜 Premium Nuts"},
    "handicrafts": {"ar": "🎨 الحرف اليدوية",      "fa": "🎨 صنایع دستی",         "en": "🎨 Handicrafts"},
    "food":        {"ar": "🍯 الأطعمة الطبيعية",   "fa": "🍯 خوراکی طبیعی",       "en": "🍯 Natural Foods"},
}

def img(pid): return f"https://picsum.photos/seed/{pid}/800/600"

PRODUCTS = {
    "carpet_1": {"category":"carpets","price":1200,"stock":5,"rating":4.9,"image":img("carpet1"),
        "name":{"ar":"سجادة كاشان يدوية","fa":"فرش دستباف کاشان","en":"Kashan Handmade Carpet"},
        "desc":{"ar":"سجادة كاشان يدوية أصلية 100%، مقاس 2×3 متر، صوف طبيعي، تصميم تقليدي فاخر.",
                "fa":"فرش دستباف اصیل کاشان، اندازه ۲×۳ متر، پشم طبیعی، طرح سنتی لوکس.",
                "en":"100% authentic handmade Kashan carpet, 2×3m, natural wool, luxury traditional design."}},
    "carpet_2": {"category":"carpets","price":800,"stock":3,"rating":4.8,"image":img("carpet2"),
        "name":{"ar":"سجادة تبريز فاخرة","fa":"فرش دستباف تبریز","en":"Tabriz Luxury Carpet"},
        "desc":{"ar":"سجادة تبريز يدوية، مقاس 1.5×2.5 متر، حرير وصوف، تصميم إيراني أصيل.",
                "fa":"فرش دستباف تبریز، اندازه ۱٫۵×۲٫۵ متر، ابریشم و پشم، طرح اصیل ایرانی.",
                "en":"Handmade Tabriz carpet, 1.5×2.5m, silk and wool, authentic Iranian design."}},
    "saffron_1": {"category":"saffron","price":45,"stock":100,"rating":5.0,"image":img("saffron1"),
        "name":{"ar":"زعفران سمنان — 10 غرام","fa":"زعفران سمنان — ۱۰ گرم","en":"Semnan Saffron — 10g"},
        "desc":{"ar":"زعفران سمنان فاخر درجة أولى، 10 غرام، لون ورائحة استثنائية.",
                "fa":"زعفران ممتاز سمنان درجه یک، ۱۰ گرم، رنگ و عطر استثنایی.",
                "en":"Premium Semnan saffron, first grade, 10g, exceptional color and aroma."}},
    "saffron_2": {"category":"saffron","price":28,"stock":150,"rating":4.9,"image":img("saffron2"),
        "name":{"ar":"زعفران ممتاز — 5 غرام","fa":"زعفران ممتاز — ۵ گرم","en":"Premium Saffron — 5g"},
        "desc":{"ar":"زعفران إيراني ممتاز، 5 غرام، معبأ في علبة هدايا أنيقة.",
                "fa":"زعفران ممتاز ایرانی، ۵ گرم، بسته‌بندی جعبه هدیه شیک.",
                "en":"Premium Iranian saffron, 5g, elegant gift box packaging."}},
    "nuts_1": {"category":"nuts","price":35,"stock":80,"rating":4.8,"image":img("nuts1"),
        "name":{"ar":"فستق كرمان — 1 كغم","fa":"پسته کرمان — ۱ کیلوگرم","en":"Kerman Pistachio — 1kg"},
        "desc":{"ar":"فستق كرمان الإيراني الأصلي، محمص ومملح، درجة أولى.",
                "fa":"پسته کرمان ایرانی اصل، بو داده و شور، درجه یک.",
                "en":"Authentic Iranian Kerman pistachios, roasted and salted, first grade."}},
    "nuts_2": {"category":"nuts","price":22,"stock":120,"rating":4.7,"image":img("nuts2"),
        "name":{"ar":"لوز إيراني — 1 كغم","fa":"بادام ایرانی — ۱ کیلوگرم","en":"Iranian Almond — 1kg"},
        "desc":{"ar":"لوز إيراني فاخر، محمص طبيعي، غني بالفوائد الصحية.",
                "fa":"بادام ممتاز ایرانی، بو داده طبیعی، سرشار از خواص.",
                "en":"Premium Iranian almonds, naturally roasted, rich in health benefits."}},
    "nuts_3": {"category":"nuts","price":40,"stock":60,"rating":4.9,"image":img("nuts3"),
        "name":{"ar":"مكسرات مشكلة فاخرة — 1 كغم","fa":"آجیل مخلوط ممتاز — ۱ کیلوگرم","en":"Luxury Mixed Nuts — 1kg"},
        "desc":{"ar":"تشكيلة فاخرة من الفستق واللوز والكاجو والبندق الإيراني.",
                "fa":"ترکیبی لوکس از پسته، بادام، بادام هندی و فندق ایرانی.",
                "en":"Luxury mix of Iranian pistachios, almonds, cashews, and hazelnuts."}},
    "handicraft_1": {"category":"handicrafts","price":95,"stock":15,"rating":4.8,"image":img("handicraft1"),
        "name":{"ar":"طقم صينية نحاسية","fa":"ست سینی مسی","en":"Copper Tray Set"},
        "desc":{"ar":"طقم صينية نحاسية إيرانية منقوشة يدوياً من أصفهان.",
                "fa":"ست سینی مسی ایرانی، قلم‌زنی دستی از اصفهان.",
                "en":"Iranian copper tray set, hand-engraved from Isfahan."}},
    "handicraft_2": {"category":"handicrafts","price":55,"stock":25,"rating":4.7,"image":img("handicraft2"),
        "name":{"ar":"إبريق شاي إيراني","fa":"قوری چای ایرانی","en":"Iranian Teapot"},
        "desc":{"ar":"إبريق شاي نحاسي مطعم بالخط الفارسي، صناعة يدوية أصيلة.",
                "fa":"قوری چای مسی با خط فارسی، ساخت دست اصیل.",
                "en":"Copper teapot decorated with Persian calligraphy, authentic handmade."}},
    "handicraft_3": {"category":"handicrafts","price":65,"stock":20,"rating":4.9,"image":img("handicraft3"),
        "name":{"ar":"طبق سيراميك مينائي","fa":"بشقاب سرامیک مینایی","en":"Enamel Ceramic Plate"},
        "desc":{"ar":"طبق سيراميك إيراني مزخرف بألوان الميناء، قطر 30 سم.",
                "fa":"بشقاب سرامیک ایرانی با رنگ‌آمیزی مینا، قطر ۳۰ سانتی‌متر.",
                "en":"Iranian ceramic plate decorated with enamel colors, 30cm diameter."}},
    "food_1": {"category":"food","price":32,"stock":90,"rating":4.9,"image":img("food1"),
        "name":{"ar":"عسل جبلي إيراني — 1 كغم","fa":"عسل کوهی ایرانی — ۱ کیلوگرم","en":"Iranian Mountain Honey — 1kg"},
        "desc":{"ar":"عسل جبلي طبيعي 100% من جبال إيران، غني بالفوائد.",
                "fa":"عسل طبیعی کوهی ۱۰۰٪ از کوه‌های ایران، سرشار از خواص.",
                "en":"100% natural mountain honey from Iranian mountains, rich in benefits."}},
    "food_2": {"category":"food","price":18,"stock":100,"rating":4.8,"image":img("food2"),
        "name":{"ar":"تين مجفف فاخر — 500 غرام","fa":"انجیر خشک ممتاز — ۵۰۰ گرم","en":"Premium Dried Figs — 500g"},
        "desc":{"ar":"تين إيراني مجفف فاخر، حبة كبيرة، طعم طبيعي لا يُقاوم.",
                "fa":"انجیر خشک ممتاز ایرانی، دانه درشت، طعم طبیعی.",
                "en":"Premium Iranian dried figs, large size, natural taste."}},
}

# ---------- TRANSLATIONS ----------
T = {
    "ar": {"welcome":"🛍️ *أهلاً بك في KSP Express*\n\n*السوق السيادي للمنتجات الإيرانية الأصلية* 🇮🇷\n\n━━━━━━━━━━━━━━━\n🚚 توصيل سريع إلى الخليج والعراق\n💎 منتجات أصلية 100%\n🔒 دفع آمن وضمان استرداد\n━━━━━━━━━━━━━━━\n\n_اختر من القائمة:_",
        "choose_lang":"🌐 *اختر لغتك المفضلة:*","shop":"🛒 تسوق الآن","cart":"🛍️ سلتي","track":"📦 تتبع طلبي",
        "wallet":"💳 رصيدي","settings":"⚙️ الإعدادات","feedback":"💬 اقتراح وانتقاد","choose_category":"🛒 *اختر الفئة:*",
        "choose_product":"اختر منتجاً:","back":"⬅️ رجوع","back_cats":"⬅️ رجوع للفئات","back_main":"🏠 الرئيسية",
        "add_to_cart":"➕ أضف إلى السلة","added_title":"تمت الإضافة بنجاح!",
        "cart_summary":"سلتك الآن","items":"منتج","continue":"⬅️ متابعة التسوق","view_cart":"🛍️ عرض السلة",
        "cart_empty":"🛍️ *سلتك فارغة*\n\n_ابدأ التسوق الآن واكتشف أجمل المنتجات الإيرانية._",
        "cart_title":"🛍️ *سلتك:*","cart_total":"💰 *الإجمالي: ${total}*","checkout":"✅ إتمام الشراء",
        "checkout_done":"✅ *تم إنشاء طلبك بنجاح!*\n\n━━━━━━━━━━━━━━━\n📋 *رقم الطلب:* #{oid}\n💰 *الإجمالي:* ${total}\n━━━━━━━━━━━━━━━\n\n_سنتواصل معك قريباً لتأكيد الدفع والشحن._",
        "coming_soon":"🚧 *{feature}* — قريباً.","price":"💰 السعر","stock":"📦 المخزون","rating":"⭐ التقييم",
        "pieces":"قطعة","not_found_product":"منتج غير موجود","not_found_category":"فئة غير موجودة",
        "cart_empty_alert":"السلة فارغة","use_start":"🤖 استخدم /start للتسوق.",
        "feature_track":"تتبع الطلب","feature_wallet":"المحفظة",
        "link_btn":"🔗 ربط الحساب","link_desc":"اربط حسابك بين تليجرام وبله لتشارك سلة واحدة",
        "link_generate":"🔗 *رمز الربط:* `{code}`\n\nافتح البوت من المنصة الأخرى ← ⚙️ الإعدادات ← 🔗 ربط ← أدخل الرمز.",
        "link_enter":"📝 *أدخل رمز الربط:*","link_success":"✅ *تم الربط بنجاح!* سلتك الآن مشتركة بين المنصتين.",
        "link_invalid":"❌ رمز غير صالح.","link_already":"⚠️ حسابك مرتبط بالفعل.",
        "admin_orders":"📦 الطلبات","admin_users":"👥 المستخدمون","admin_staff":"👔 الموظفون",
        "admin_stats":"📊 إحصائيات","no_orders":"لا توجد طلبات بعد.","no_carts":"لا توجد سلات نشطة.",
        "need_refresh":"🔄 *تم تحديث البوت!*\n\nاضغط الزر أدناه للمتابعة.","refresh_btn":"🔄 تحديث الآن",
        "out_of_stock":"نفد المخزون","low_stock":"متبقي","in_stock":"متوفر",
        "feedback_prompt":"💬 *اقتراح أو انتقاد*\n\nاكتب اقتراحك أو انتقادك بحرية، وسيصل مباشرة إلى الإدارة.",
        "feedback_thanks":"🙏 *شكراً لك!*\n\nوصل اقتراحك إلى الإدارة. نسعد بملاحظاتك دائماً.",
        "feedback_forwarded":"📩 *اقتراح جديد من {name}:*\n\n{text}",
        "admin_backup":"💾 نسخ احتياطي","backup_now":"💾 نسخ احتياطي فوري",
        "backup_done":"✅ {msg}","backup_failed":"❌ {msg}","backup_disabled":"⚠️ إعدادات النسخ الاحتياطي غير مكتملة.",
        "admin_products":"📦 إدارة المنتجات","add_product":"➕ إضافة منتج","add_product_name":"📝 *أدخل اسم المنتج (عربي):*",
        "add_product_desc":"📝 *أدخل وصف المنتج (عربي):*","add_product_price":"💰 *أدخل السعر (رقم فقط):*",
        "add_product_stock":"📦 *أدخل الكمية المتوفرة (رقم):*","add_product_category":"📂 *اختر الفئة:*",
        "add_product_photo":"🖼️ *أرسل صورة المنتج الآن* (أو اكتب `skip`):",
        "add_product_done":"✅ *تم إضافة المنتج بنجاح!*\n\n🏷️ {name}\n💰 ${price}\n📦 {stock} قطعة",
        "cancel":"❌ إلغاء","product_cancelled":"تم الإلغاء.","invalid_number":"❌ أدخل رقماً صحيحاً.","invalid_category":"فئة غير صالحة.",
        "search_btn":"🔍 بحث ذكي","fav_btn":"⭐ المفضلة","fav_add":"⭐ إضافة للمفضلة","fav_remove":"💔 إزالة من المفضلة",
        "search_prompt":"🔍 *البحث الذكي*\n\nاكتب اسم المنتج أو كلمة من وصفه، وسأبحث في كل اللغات...",
        "search_again":"🔍 بحث جديد","search_results_title":"🔍 *نتائج البحث عن:* `{q}`",
        "search_results_count":"عدد النتائج: *{n}*",
        "search_no_results":"😔 *لا نتائج لـ* `{q}`\n\n_جرّب كلمة أخرى أو تصفح الفئات._",
        "fav_title":"⭐ *مفضلتك:*","fav_empty":"⭐ *لا توجد منتجات في مفضلتك*\n\n_أضف منتجاتك المفضلة بضغطة زر لتجدها بسهولة._"},
    "fa": {"welcome":"🛍️ *به KSP Express خوش آمدید*\n\n*بازار حاکمیتی محصولات اصیل ایرانی* 🇮🇷\n\n━━━━━━━━━━━━━━━\n🚚 ارسال سریع به خلیج فارس و عراق\n💎 محصولات ۱۰۰٪ اصیل\n🔒 پرداخت امن و ضمانت بازگشت\n━━━━━━━━━━━━━━━\n\n_از منو انتخاب کنید:_",
        "choose_lang":"🌐 *زبان مورد نظر خود را انتخاب کنید:*","shop":"🛒 خرید کنید","cart":"🛍️ سبد خرید",
        "track":"📦 پیگیری","wallet":"💳 کیف پول","settings":"⚙️ تنظیمات","feedback":"💬 انتقاد و پیشنهاد","choose_category":"🛒 *دسته‌بندی:*",
        "choose_product":"محصول را انتخاب کنید:","back":"⬅️ بازگشت","back_cats":"⬅️ دسته‌بندی‌ها","back_main":"🏠 خانه",
        "add_to_cart":"➕ افزودن به سبد","added_title":"با موفقیت اضافه شد!",
        "cart_summary":"سبد خرید شما","items":"محصول","continue":"⬅️ ادامه خرید","view_cart":"🛍️ مشاهده سبد",
        "cart_empty":"🛍️ *سبد خرید خالی است*\n\n_شروع به خرید کنید و زیباترین محصولات ایرانی را کشف کنید._",
        "cart_title":"🛍️ *سبد خرید:*","cart_total":"💰 *مجموع: ${total}*","checkout":"✅ تکمیل خرید",
        "checkout_done":"✅ *سفارش با موفقیت ایجاد شد!*\n\n━━━━━━━━━━━━━━━\n📋 *شماره سفارش:* #{oid}\n💰 *مجموع:* ${total}\n━━━━━━━━━━━━━━━\n\n_به‌زودی برای تأیید پرداخت و ارسال با شما تماس می‌گیریم._",
        "coming_soon":"🚧 *{feature}* — به‌زودی.","price":"💰 قیمت","stock":"📦 موجودی","rating":"⭐ امتیاز",
        "pieces":"عدد","not_found_product":"یافت نشد","not_found_category":"دسته یافت نشد",
        "cart_empty_alert":"سبد خالی","use_start":"🤖 از /start استفاده کنید.",
        "feature_track":"پیگیری","feature_wallet":"کیف پول",
        "link_btn":"🔗 اتصال حساب","link_desc":"حساب خود را بین تلگرام و بله متصل کنید",
        "link_generate":"🔗 *کد اتصال:* `{code}`\n\nاز پلتفرم دیگر ← ⚙️ تنظیمات ← 🔗 اتصال ← کد را وارد کنید.",
        "link_enter":"📝 *کد اتصال را وارد کنید:*","link_success":"✅ *با موفقیت متصل شد!*",
        "link_invalid":"❌ کد نامعتبر.","link_already":"⚠️ قبلاً متصل شده.",
        "admin_orders":"📦 سفارشات","admin_users":"👥 کاربران","admin_staff":"👔 کارمندان",
        "admin_stats":"📊 آمار","no_orders":"سفارشی نیست.","no_carts":"سبد فعالی نیست.",
        "need_refresh":"🔄 *بله به‌روزرسانی شد!*\n\nبرای ادامه دکمه زیر را بزنید.","refresh_btn":"🔄 به‌روزرسانی",
        "out_of_stock":"ناموجود","low_stock":"باقی‌مانده","in_stock":"موجود",
        "feedback_prompt":"💬 *انتقاد و پیشنهاد*\n\nانتقاد یا پیشنهاد خود را آزادانه بنویسید تا مستقیماً به مدیریت برسد.",
        "feedback_thanks":"🙏 *متشکریم!*\n\nپیشنهاد شما به مدیریت رسید.",
        "feedback_forwarded":"📩 *پیشنهاد جدید از {name}:*\n\n{text}",
        "admin_backup":"💾 پشتیبان‌گیری","backup_now":"💾 پشتیبان‌گیری فوری",
        "backup_done":"✅ {msg}","backup_failed":"❌ {msg}","backup_disabled":"⚠️ تنظیمات پشتیبان‌گیری ناقص است.",
        "admin_products":"📦 مدیریت محصولات","add_product":"➕ افزودن محصول","add_product_name":"📝 *نام محصول را وارد کنید (عربی):*",
        "add_product_desc":"📝 *توضیحات محصول را وارد کنید (عربی):*","add_product_price":"💰 *قیمت را وارد کنید (عدد):*",
        "add_product_stock":"📦 *موجودی را وارد کنید (عدد):*","add_product_category":"📂 *دسته‌بندی را انتخاب کنید:*",
        "add_product_photo":"🖼️ *تصویر محصول را ارسال کنید* (یا `skip` بنویسید):",
        "add_product_done":"✅ *محصول با موفقیت اضافه شد!*\n\n🏷️ {name}\n💰 ${price}\n📦 {stock} عدد",
        "cancel":"❌ لغو","product_cancelled":"لغو شد.","invalid_number":"❌ عدد صحیح وارد کنید.","invalid_category":"دسته نامعتبر.",
        "search_btn":"🔍 جستجوی هوشمند","fav_btn":"⭐ علاقه‌مندی‌ها","fav_add":"⭐ افزودن به علاقه‌مندی","fav_remove":"💔 حذف از علاقه‌مندی",
        "search_prompt":"🔍 *جستجوی هوشمند*\n\nنام محصول یا کلمه‌ای از توضیحات را بنویسید، در همه زبان‌ها جستجو خواهم کرد...",
        "search_again":"🔍 جستجوی جدید","search_results_title":"🔍 *نتایج جستجو برای:* `{q}`",
        "search_results_count":"تعداد نتایج: *{n}*",
        "search_no_results":"😔 *نتیجه‌ای برای* `{q}` *یافت نشد*\n\n_کلمه دیگری امتحان کنید._",
        "fav_title":"⭐ *علاقه‌مندی‌های شما:*","fav_empty":"⭐ *هیچ محصولی در علاقه‌مندی‌ها نیست*\n\n_محصولات محبوب خود را با یک کلیک اضافه کنید._"},
    "en": {"welcome":"🛍️ *Welcome to KSP Express*\n\n*Sovereign marketplace for authentic Iranian products* 🇮🇷\n\n━━━━━━━━━━━━━━━\n🚚 Fast delivery to the Gulf & Iraq\n💎 100% authentic products\n🔒 Secure payment & money-back guarantee\n━━━━━━━━━━━━━━━\n\n_Choose from menu:_",
        "choose_lang":"🌐 *Choose your preferred language:*","shop":"🛒 Shop Now","cart":"🛍️ My Cart","track":"📦 Track",
        "wallet":"💳 Wallet","settings":"⚙️ Settings","feedback":"💬 Feedback","choose_category":"🛒 *Choose a category:*",
        "choose_product":"Choose a product:","back":"⬅️ Back","back_cats":"⬅️ Categories","back_main":"🏠 Home",
        "add_to_cart":"➕ Add to Cart","added_title":"Added successfully!",
        "cart_summary":"Your Cart","items":"items","continue":"⬅️ Continue","view_cart":"🛍️ View Cart",
        "cart_empty":"🛍️ *Your cart is empty*\n\n_Start shopping and discover the finest Iranian products._",
        "cart_title":"🛍️ *Your Cart:*","cart_total":"💰 *Total: ${total}*","checkout":"✅ Checkout",
        "checkout_done":"✅ *Order created successfully!*\n\n━━━━━━━━━━━━━━━\n📋 *Order #:* {oid}\n💰 *Total:* ${total}\n━━━━━━━━━━━━━━━\n\n_We'll contact you soon to confirm payment & shipping._",
        "coming_soon":"🚧 *{feature}* — coming soon.","price":"💰 Price","stock":"📦 Stock","rating":"⭐ Rating",
        "pieces":"pcs","not_found_product":"Not found","not_found_category":"Category not found",
        "cart_empty_alert":"Cart empty","use_start":"🤖 Use /start.",
        "feature_track":"Track","feature_wallet":"Wallet",
        "link_btn":"🔗 Link Account","link_desc":"Link between Telegram and Bale to share one cart",
        "link_generate":"🔗 *Your code:* `{code}`\n\nOther platform ← ⚙️ Settings ← 🔗 Link ← Enter code.",
        "link_enter":"📝 *Enter code:*","link_success":"✅ *Linked successfully!*",
        "link_invalid":"❌ Invalid.","link_already":"⚠️ Already linked.",
        "admin_orders":"📦 Orders","admin_users":"👥 Users","admin_staff":"👔 Staff",
        "admin_stats":"📊 Stats","no_orders":"No orders.","no_carts":"No active carts.",
        "need_refresh":"🔄 *Bot updated!*\n\nPress button below to continue.","refresh_btn":"🔄 Refresh Now",
        "out_of_stock":"Out of stock","low_stock":"left","in_stock":"in stock",
        "feedback_prompt":"💬 *Feedback*\n\nWrite your suggestion or criticism freely — it goes straight to management.",
        "feedback_thanks":"🙏 *Thank you!*\n\nYour feedback reached management.",
        "feedback_forwarded":"📩 *New feedback from {name}:*\n\n{text}",
        "admin_backup":"💾 Backup","backup_now":"💾 Backup Now",
        "backup_done":"✅ {msg}","backup_failed":"❌ {msg}","backup_disabled":"⚠️ Backup settings incomplete.",
        "admin_products":"📦 Manage Products","add_product":"➕ Add Product","add_product_name":"📝 *Enter product name (Arabic):*",
        "add_product_desc":"📝 *Enter product description (Arabic):*","add_product_price":"💰 *Enter price (number only):*",
        "add_product_stock":"📦 *Enter stock quantity (number):*","add_product_category":"📂 *Choose category:*",
        "add_product_photo":"🖼️ *Send product image now* (or type `skip`):",
        "add_product_done":"✅ *Product added successfully!*\n\n🏷️ {name}\n💰 ${price}\n📦 {stock} pcs",
        "cancel":"❌ Cancel","product_cancelled":"Cancelled.","invalid_number":"❌ Enter a valid number.","invalid_category":"Invalid category.",
        "search_btn":"🔍 Smart Search","fav_btn":"⭐ Favorites","fav_add":"⭐ Add to Favorites","fav_remove":"💔 Remove from Favorites",
        "search_prompt":"🔍 *Smart Search*\n\nType product name or a word from its description — I'll search across all languages...",
        "search_again":"🔍 New Search","search_results_title":"🔍 *Search results for:* `{q}`",
        "search_results_count":"Results: *{n}*",
        "search_no_results":"😔 *No results for* `{q}`\n\n_Try another word or browse categories._",
        "fav_title":"⭐ *Your Favorites:*","fav_empty":"⭐ *No favorites yet*\n\n_Add your favorite products with one click._"},
}

def t(lang, key, **kw):
    s = T.get(lang, T["ar"]).get(key, T["ar"].get(key, key))
    return s.format(**kw) if kw else s

# ---------- SEARCH ENGINE ----------
def normalize(text):
    """تطبيع النص العربي/الفارسي للبحث"""
    if not text: return ""
    s = text.strip().lower()
    # Arabic
    s = s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    s = s.replace("ة", "ه").replace("ى", "ي")
    s = s.replace("ؤ", "و").replace("ئ", "ي")
    # Persian
    s = s.replace("ي", "ی").replace("ك", "ک")
    return s

def search_products(query):
    """بحث ذكي في اسم ووصف كل المنتجات بثلاث لغات"""
    q = normalize(query)
    if not q: return []
    words = [w for w in q.split() if w]
    results = []
    for pid, p in PRODUCTS.items():
        all_names = [normalize(p["name"].get(l, "")) for l in ("ar", "fa", "en")]
        all_descs = [normalize(p["desc"].get(l, "")) for l in ("ar", "fa", "en")]
        combined = " ".join(all_names + all_descs)
        score = 0
        # Full query in name
        for n in all_names:
            if q == n: score += 100
            elif n.startswith(q): score += 30
            elif q in n: score += 20
        # Multi-word match
        matched = sum(1 for w in words if w in combined)
        if matched == len(words): score += 15
        elif matched > 0: score += matched * 3
        # Description match
        for d in all_descs:
            if q in d: score += 5
        if score > 0:
            results.append((score, pid, p))
    results.sort(key=lambda x: (-x[0], -x[2].get("rating", 0)))
    return [(pid, p) for _, pid, p in results[:10]]

# ---------- KEYBOARDS ----------
def kb_dict(rows):
    return {"inline_keyboard": [[{"text": tx, "callback_data": d} for tx, d in row] for row in rows]}
def dict_to_tg_kb(d):
    if not d: return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(b["text"], callback_data=b.get("callback_data")) for b in row] for row in d["inline_keyboard"]])
def lang_rows(): return [[("🇸🇦 العربية", "setlang_ar")], [("🇮🇷 فارسی", "setlang_fa")], [("🇬🇧 English", "setlang_en")]]

def main_menu_rows(lang, uid=None):
    rows = [
        [(t(lang, "shop"), "shop")],
        [(t(lang, "search_btn"), "search_start"), (t(lang, "fav_btn"), "show_favorites")],
        [(t(lang, "cart"), "cart"), (t(lang, "track"), "track")],
        [(t(lang, "wallet"), "wallet"), (t(lang, "settings"), "settings")],
        [(t(lang, "feedback"), "feedback")],
    ]
    if uid and staff_role(uid): rows.append([(f"🔐 {staff_name(uid)}", "admin")])
    return rows

def settings_rows(lang, uid):
    rows = [[(t(lang, "choose_lang"), "settings_lang")], [(t(lang, "link_btn"), "link_menu")]]
    if staff_role(uid): rows.append([(f"🔐 {staff_name(uid)}", "admin")])
    rows.append([(t(lang, "back_main"), "menu")])
    return rows

def refresh_prompt(uid):
    lang = db_get_lang(uid) or "ar"
    return (t(lang, "need_refresh"), kb_dict([[(t(lang, "refresh_btn"), "force_refresh")]]))

def product_kb(pid, p, lang, is_fav):
    return kb_dict([
        [(t(lang, "add_to_cart"), f"add_{pid}")],
        [(t(lang, "fav_remove") if is_fav else t(lang, "fav_add"), f"fav_toggle_{pid}")],
        [(t(lang, "back"), f"cat_{p['category']}")]
    ])

# ---------- FORMATTERS ----------
def format_product_caption(p, lang):
    stars = "⭐" * int(round(p.get("rating", 5)))
    s = p["stock"]
    if s == 0: stock_line = f"❌ {t(lang, 'out_of_stock')}"
    elif s <= 5: stock_line = f"⚠️ {s} {t(lang, 'pieces')} ({t(lang, 'low_stock')})"
    else: stock_line = f"✅ {s} {t(lang, 'pieces')}"
    return (
        f"🏷️ *{p['name'][lang]}*\n"
        f"━━━━━━━━━━━━━━━\n\n"
        f"📝 {p['desc'][lang]}\n\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💰 *${p['price']}*   |   {stock_line}\n"
        f"⭐ *{p.get('rating', 5)}*  ({stars})"
    )

def format_added_caption(p, lang, qty, total_items, total_price):
    return (
        f"✅ *{t(lang, 'added_title')}*\n"
        f"━━━━━━━━━━━━━━━\n\n"
        f"🏷️ *{p['name'][lang]}*\n"
        f"💰 ${p['price']} × {qty} = *${p['price'] * qty}*\n\n"
        f"━━━━━━━━━━━━━━━\n"
        f"🛒 *{t(lang, 'cart_summary')}:* {total_items} {t(lang, 'items')} | *${total_price}*"
    )

# ---------- BUSINESS LOGIC ----------
def biz_start(uid, fn="", un="", plat="telegram"):
    mark_synced(uid)
    db_upsert_user(uid, fn, un, None, plat)
    lang = db_get_lang(uid)
    if not lang: return (T["ar"]["choose_lang"], kb_dict(lang_rows()))
    return (T[lang]["welcome"], kb_dict(main_menu_rows(lang, uid)))

def do_search(query, lang):
    results = search_products(query)
    if not results:
        return (t(lang, "search_no_results", q=query),
                kb_dict([[(t(lang, "search_again"), "search_start")],
                         [(t(lang, "back_main"), "menu")]]))
    lines = [t(lang, "search_results_title", q=query), ""]
    if len(results) > 1:
        lines.append(t(lang, "search_results_count", n=len(results)))
        lines.append("")
    rows = []
    for pid, p in results:
        lines.append(f"• *{p['name'][lang]}* — ${p['price']}")
        rows.append([(f"{p['name'][lang]} — ${p['price']}", f"prod_{pid}")])
    rows.append([(t(lang, "search_again"), "search_start")])
    rows.append([(t(lang, "back_main"), "menu")])
    return ("\n".join(lines), kb_dict(rows))

def show_favorites(uid, lang):
    pids = db_get_favorites(uid)
    valid = [pid for pid in pids if pid in PRODUCTS]
    if not valid:
        return (t(lang, "fav_empty"), kb_dict([[(t(lang, "shop"), "shop")], [(t(lang, "back_main"), "menu")]]))
    lines = [t(lang, "fav_title"), ""]
    rows = []
    for pid in valid:
        p = PRODUCTS[pid]
        lines.append(f"⭐ *{p['name'][lang]}* — ${p['price']}")
        rows.append([(p['name'][lang], f"prod_{pid}")])
    rows.append([(t(lang, "back_main"), "menu")])
    return ("\n".join(lines), kb_dict(rows))

def handle_product_step(uid, text, lang, fn, un, plat):
    st = AWAITING_PRODUCT[uid]
    step = st["step"]
    txt = text.strip()
    if txt.lower() in ("cancel", "إلغاء", "لغو"):
        AWAITING_PRODUCT.pop(uid, None)
        return (t(lang, "product_cancelled"), kb_dict([[(t(lang, "back_main"), "menu")]]))
    if step == "name":
        st["data"]["name_ar"] = txt
        st["step"] = "desc"
        return (t(lang, "add_product_desc"), kb_dict([[(t(lang, "cancel"), "cancel_product")]]))
    if step == "desc":
        st["data"]["desc_ar"] = txt
        st["step"] = "price"
        return (t(lang, "add_product_price"), kb_dict([[(t(lang, "cancel"), "cancel_product")]]))
    if step == "price":
        try:
            st["data"]["price"] = float(txt.replace(",", "."))
            st["step"] = "stock"
            return (t(lang, "add_product_stock"), kb_dict([[(t(lang, "cancel"), "cancel_product")]]))
        except:
            return (t(lang, "invalid_number"), kb_dict([[(t(lang, "cancel"), "cancel_product")]]))
    if step == "stock":
        try:
            st["data"]["stock"] = int(txt)
            st["step"] = "category"
            rows = [[(CATEGORIES[cid][lang], f"pcat_{cid}")] for cid in CATEGORIES]
            rows.append([(t(lang, "cancel"), "cancel_product")])
            return (t(lang, "add_product_category"), kb_dict(rows))
        except:
            return (t(lang, "invalid_number"), kb_dict([[(t(lang, "cancel"), "cancel_product")]]))
    if step == "photo":
        if txt.lower() in ("skip", "تخطي", "پرش"):
            return handle_product_skip_photo(uid, lang)
        return (t(lang, "add_product_photo"), kb_dict([[(t(lang, "cancel"), "cancel_product")]]))
    return (t(lang, "use_start"), kb_dict(main_menu_rows(lang, uid)))

def biz_text(uid, text, plat="telegram", fn="", un=""):
    if not is_synced(uid): return refresh_prompt(uid)
    lang = db_get_lang(uid) or "ar"
    # 1) Search state (highest priority)
    if uid in AWAITING_SEARCH:
        AWAITING_SEARCH.discard(uid)
        return do_search(text, lang)
    # 2) Feedback state
    if uid in AWAITING_FEEDBACK:
        AWAITING_FEEDBACK.discard(uid)
        db_add_feedback(uid, text)
        for aid, info in STAFF.items():
            if info["role"] in ("admin", "manager"):
                asyncio.create_task(tg_send(aid, t("ar", "feedback_forwarded", name=fn or str(uid), text=text), None))
        return (t(lang, "feedback_thanks"), kb_dict(main_menu_rows(lang, uid)))
    # 3) Product add state
    if uid in AWAITING_PRODUCT:
        return handle_product_step(uid, text, lang, fn, un, plat)
    # 4) Link state
    if AWAITING_LINK.get(uid):
        code = text.strip().upper()
        if code in LINK_CODES:
            other_uid, other_plat = LINK_CODES[code]
            db_link_accounts(uid, plat, other_uid, other_plat)
            del LINK_CODES[code]; del AWAITING_LINK[uid]
            return (t(lang, "link_success"), kb_dict(main_menu_rows(lang, uid)))
        return (t(lang, "link_invalid"), kb_dict([[(t(lang, "back_main"), "menu")]]))
    return (t(lang, "use_start"), kb_dict(main_menu_rows(lang, uid)))

def biz_callback(uid, data, fn="", un="", plat="telegram"):
    if data == "force_refresh":
        mark_synced(uid); db_upsert_user(uid, fn, un, None, plat)
        lang = db_get_lang(uid) or "ar"
        return (T[lang]["welcome"], kb_dict(main_menu_rows(lang, uid)))
    if data.startswith("setlang_"):
        nl = data[8:]
        if nl not in T: nl = "ar"
        mark_synced(uid); db_upsert_user(uid, fn, un, nl, plat)
        return (T[nl]["welcome"], kb_dict(main_menu_rows(nl, uid)))
    if not is_synced(uid): return refresh_prompt(uid)

    db_upsert_user(uid, fn, un, None, plat)
    lang = db_get_lang(uid) or "ar"

    # === STATE SETTERS (with state clear) ===
    if data == "search_start":
        clear_states(uid); AWAITING_SEARCH.add(uid)
        return (t(lang, "search_prompt"), kb_dict([[(t(lang, "cancel"), "menu")]]))
    if data == "feedback":
        clear_states(uid); AWAITING_FEEDBACK.add(uid)
        return (t(lang, "feedback_prompt"), kb_dict([[(t(lang, "back_main"), "menu")]]))
    if data == "link_enter":
        clear_states(uid); AWAITING_LINK[uid] = True
        return (t(lang, "link_enter"), kb_dict([[(t(lang, "back_main"), "menu")]]))
    if data == "adm_add_product":
        if staff_role(uid) not in ("admin", "manager"): return (None, None)
        clear_states(uid); AWAITING_PRODUCT[uid] = {"step": "name", "data": {}}
        return (t(lang, "add_product_name"), kb_dict([[(t(lang, "cancel"), "cancel_product")]]))

    # === NON-STATE CALLBACKS: clear all states ===
    clear_states(uid)

    # Cancel product
    if data == "cancel_product":
        return (t(lang, "product_cancelled"), kb_dict([[(t(lang, "back_main"), "menu")]]))

    # Product category selection (during add_product)
    if data.startswith("pcat_"):
        return (t(lang, "use_start"), kb_dict([[(t(lang, "back_main"), "menu")]]))

    # Menu / settings
    if data == "menu": return (T[lang]["welcome"], kb_dict(main_menu_rows(lang, uid)))
    if data == "settings": return (f"⚙️ *{t(lang, 'settings')}*", kb_dict(settings_rows(lang, uid)))
    if data == "settings_lang": return (t(lang, "choose_lang"), kb_dict(lang_rows()))

    # Shop / browse
    if data == "shop":
        rows = [[(CATEGORIES[cid][lang], f"cat_{cid}")] for cid in CATEGORIES]
        rows.append([(t(lang, "view_cart"), "cart")])
        return (t(lang, "choose_category"), kb_dict(rows))

    if data.startswith("cat_"):
        cid = data[4:]
        if cid not in CATEGORIES: return (t(lang, "not_found_category"), kb_dict([[(t(lang, "back_cats"), "shop")]]))
        prods = [(pid, p) for pid, p in PRODUCTS.items() if p["category"] == cid]
        rows = [[(f"{p['name'][lang]}  •  ${p['price']}", f"prod_{pid}")] for pid, p in prods]
        rows.append([(t(lang, "back_cats"), "shop")])
        return (f"*{CATEGORIES[cid][lang]}*\n\n{t(lang, 'choose_product')}", kb_dict(rows))

    # Product card
    if data.startswith("prod_"):
        pid = data[5:]; p = PRODUCTS.get(pid)
        if not p: return (t(lang, "not_found_product"), kb_dict([[(t(lang, "back_cats"), "shop")]]))
        is_fav = db_is_favorite(uid, pid)
        caption = format_product_caption(p, lang)
        return ("__PHOTO__", p["image"], caption, product_kb(pid, p, lang, is_fav))

    # Add to cart
    if data.startswith("add_"):
        pid = data[4:]; p = PRODUCTS.get(pid)
        if not p: return (t(lang, "not_found_product"), kb_dict([[(t(lang, "back_cats"), "shop")]]))
        cart = db_load_cart(uid); cart[pid] = cart.get(pid, 0) + 1; db_save_cart(uid, cart)
        total_items = sum(cart.values())
        total_price = sum(PRODUCTS[k]["price"] * v for k, v in cart.items() if k in PRODUCTS)
        caption = format_added_caption(p, lang, cart[pid], total_items, total_price)
        is_fav = db_is_favorite(uid, pid)
        kb = kb_dict([
            [(t(lang, "view_cart"), "cart")],
            [(t(lang, "continue"), "shop")],
            [(t(lang, "fav_remove") if is_fav else t(lang, "fav_add"), f"fav_toggle_{pid}")]
        ])
        return ("__PHOTO__", p["image"], caption, kb)

    # Favorite toggle
    if data.startswith("fav_toggle_"):
        pid = data[11:]
        p = PRODUCTS.get(pid)
        if not p: return (None, None)
        if db_is_favorite(uid, pid):
            db_remove_favorite(uid, pid)
        else:
            db_add_favorite(uid, pid)
        is_fav = db_is_favorite(uid, pid)
        caption = format_product_caption(p, lang)
        return ("__PHOTO__", p["image"], caption, product_kb(pid, p, lang, is_fav))

    # Show favorites
    if data == "show_favorites":
        return show_favorites(uid, lang)

    # Cart
    if data == "cart":
        cart = db_load_cart(uid)
        if not cart: return (t(lang, "cart_empty"), kb_dict([[(t(lang, "shop"), "shop")]]))
        lines = [t(lang, "cart_title"), ""]; total = 0
        for pid, qty in cart.items():
            if pid in PRODUCTS:
                p = PRODUCTS[pid]; sub = p["price"] * qty; total += sub
                lines.append(f"• {p['name'][lang]}\n  {qty} × ${p['price']} = *${sub}*")
        lines.append(""); lines.append(f"━━━━━━━━━━━━━━━"); lines.append(t(lang, "cart_total", total=total))
        return ("\n".join(lines), kb_dict([[(t(lang, "checkout"), "checkout")], [(t(lang, "continue"), "shop")]]))

    # Checkout
    if data == "checkout":
        cart = db_load_cart(uid)
        if not cart: return (t(lang, "cart_empty_alert"), kb_dict([[(t(lang, "shop"), "shop")]]))
        total = sum(PRODUCTS[pid]["price"] * qty for pid, qty in cart.items() if pid in PRODUCTS)
        oid = db_create_order(uid, cart, total, plat)
        if oid:
            db_clear_cart(uid)
            return (t(lang, "checkout_done", oid=oid, total=total), kb_dict([[(t(lang, "shop"), "shop")], [(t(lang, "back_main"), "menu")]]))
        return ("⚠️ فشل إنشاء الطلب.", kb_dict([[(t(lang, "back"), "cart")]]))

    # Link menu
    if data == "link_menu":
        if db_get_linked(uid): return (t(lang, "link_already"), kb_dict([[(t(lang, "back_main"), "menu")]]))
        rows = [[("🔗 إنشاء رمز", "link_generate")], [("📝 إدخال رمز", "link_enter")], [(t(lang, "back_main"), "menu")]]
        return (t(lang, "link_desc"), kb_dict(rows))
    if data == "link_generate":
        if db_get_linked(uid): return (t(lang, "link_already"), kb_dict([[(t(lang, "back_main"), "menu")]]))
        code = f"KSP{secrets.token_hex(2).upper()}"
        LINK_CODES[code] = (uid, plat)
        return (t(lang, "link_generate", code=code), kb_dict([[(t(lang, "back_main"), "menu")]]))

    # Admin
    if data == "admin":
        role = staff_role(uid)
        if not role: return (None, None)
        rows = [[(t(lang, "admin_stats"), "adm_stats")]]
        if role in ("admin", "manager"):
            rows.append([(t(lang, "admin_orders"), "adm_orders"), (t(lang, "admin_users"), "adm_users")])
            rows.append([(t(lang, "admin_products"), "adm_products_menu")])
        if role == "admin":
            rows.append([(t(lang, "admin_staff"), "adm_staff")])
            rows.append([(t(lang, "admin_backup"), "adm_backup_menu")])
        rows.append([(t(lang, "back_main"), "menu")])
        return (f"🔐 *لوحة التحكم*\n\n👤 {staff_name(uid)}\n🎭 {role}", kb_dict(rows))

    if data == "adm_backup_menu":
        if staff_role(uid) != "admin": return (None, None)
        status = "✅ مُفعّل" if BACKUP_ENABLED else "⚠️ غير مُفعّل"
        text = f"💾 *النسخ الاحتياطي*\n\n━━━━━━━━━━━━━━━\nالحالة: {status}\n━━━━━━━━━━━━━━━"
        rows = [[(t(lang, "backup_now"), "adm_backup_now")], [(t(lang, "back"), "admin")]]
        return (text, kb_dict(rows))
    if data == "adm_backup_now":
        if staff_role(uid) != "admin": return (None, None)
        ok, msg = do_backup()
        return (t(lang, "backup_done" if ok else "backup_failed", msg=msg), kb_dict([[(t(lang, "back"), "admin")]]))

    if data == "adm_products_menu":
        if staff_role(uid) not in ("admin", "manager"): return (None, None)
        text = f"📦 *إدارة المنتجات*\n\nعدد المنتجات: *{len(PRODUCTS)}*"
        rows = [[(t(lang, "add_product"), "adm_add_product")], [(t(lang, "back"), "admin")]]
        return (text, kb_dict(rows))

    if data == "adm_stats":
        if not staff_role(uid): return (None, None)
        db_status = "✅ متصلة" if db_pool else "⚠️ ذاكرة فقط"
        text = (f"📊 *الإحصائيات*\n\n━━━━━━━━━━━━━━━\n🗄️ DB: {db_status}\n"
                f"👥 المستخدمون: *{db_count('users')}*\n🛒 السلات: *{db_count('carts')}*\n📦 الطلبات: *{db_count('orders')}*")
        return (text, kb_dict([[(t(lang, "back"), "admin")]]))
    if data == "adm_orders":
        if not staff_role(uid): return (None, None)
        orders = db_get_orders(15)
        if not orders: return (t(lang, "no_orders"), kb_dict([[(t(lang, "back"), "admin")]]))
        lines = ["📦 *الطلبات:*\n"]
        for o in orders:
            oid, ouid, name, total, status, plt, created = o
            lines.append(f"#{oid} — {name or ouid} — *${total}* — `{status}`")
        return ("\n".join(lines), kb_dict([[(t(lang, "back"), "admin")]]))
    if data == "adm_users":
        if not staff_role(uid): return (None, None)
        carts = db_get_user_carts(15)
        if not carts: return (t(lang, "no_carts"), kb_dict([[(t(lang, "back"), "admin")]]))
        lines = ["👥 *السلات النشطة:*\n"]
        for c in carts:
            cuid, name, items, _ = c
            n = sum(items.values()) if items else 0
            lines.append(f"👤 {name or cuid} — *{n}* منتج")
        return ("\n".join(lines), kb_dict([[(t(lang, "back"), "admin")]]))
    if data == "adm_staff":
        if staff_role(uid) != "admin": return (None, None)
        lines = "\n".join(f"• *{s['name']}* — `{s['role']}`" for s in STAFF.values())
        return (f"👔 *الموظفون*\n\n{lines}", kb_dict([[(t(lang, "back"), "admin")]]))

    if data in ("track", "wallet"):
        return (t(lang, "coming_soon", feature=t(lang, f"feature_{data}")), kb_dict([[(t(lang, "back_main"), "menu")]]))

    return (t(lang, "use_start"), kb_dict(main_menu_rows(lang, uid)))

# ---------- PRODUCT PHOTO HANDLER ----------
def handle_product_photo(uid, photo_file_id, lang):
    if uid not in AWAITING_PRODUCT: return False
    st = AWAITING_PRODUCT[uid]
    if st["step"] != "photo": return False
    d = st["data"]
    pid = f"custom_{secrets.token_hex(4)}"
    db_save_product(pid, d["category"], d["price"], d["stock"], photo_file_id,
                    d["name_ar"], d["name_ar"], d["name_ar"], d["desc_ar"], d["desc_ar"], d["desc_ar"])
    PRODUCTS[pid] = {"category": d["category"], "price": d["price"], "stock": d["stock"], "rating": 5.0,
                     "image": photo_file_id,
                     "name": {"ar": d["name_ar"], "fa": d["name_ar"], "en": d["name_ar"]},
                     "desc": {"ar": d["desc_ar"], "fa": d["desc_ar"], "en": d["desc_ar"]}}
    AWAITING_PRODUCT.pop(uid, None)
    return (t(lang, "add_product_done", name=d["name_ar"], price=d["price"], stock=d["stock"]),
            kb_dict([[(t(lang, "back_main"), "menu")]]))

def handle_product_skip_photo(uid, lang):
    if uid not in AWAITING_PRODUCT: return False
    st = AWAITING_PRODUCT[uid]
    if st["step"] != "photo": return False
    d = st["data"]
    pid = f"custom_{secrets.token_hex(4)}"
    image_url = img(pid)
    db_save_product(pid, d["category"], d["price"], d["stock"], image_url,
                    d["name_ar"], d["name_ar"], d["name_ar"], d["desc_ar"], d["desc_ar"], d["desc_ar"])
    PRODUCTS[pid] = {"category": d["category"], "price": d["price"], "stock": d["stock"], "rating": 5.0,
                     "image": image_url,
                     "name": {"ar": d["name_ar"], "fa": d["name_ar"], "en": d["name_ar"]},
                     "desc": {"ar": d["desc_ar"], "fa": d["desc_ar"], "en": d["desc_ar"]}}
    AWAITING_PRODUCT.pop(uid, None)
    return (t(lang, "add_product_done", name=d["name_ar"], price=d["price"], stock=d["stock"]),
            kb_dict([[(t(lang, "back_main"), "menu")]]))

# ---------- TELEGRAM ----------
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

async def tg_send_photo(chat_id, photo_url, caption, kb_data=None, edit_msg_id=None):
    if not tg_bot: return
    kb = dict_to_tg_kb(kb_data) if kb_data else None
    try:
        if edit_msg_id:
            await tg_bot.edit_message_caption(chat_id=chat_id, message_id=edit_msg_id, caption=caption, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
        else:
            await tg_bot.send_photo(chat_id=chat_id, photo=photo_url, caption=caption, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        if "message is not modified" in str(e).lower(): return
        logger.error("TG send_photo: %s", e)
        try:
            if edit_msg_id:
                await tg_bot.edit_message_text(chat_id=chat_id, message_id=edit_msg_id, text=caption, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
            else:
                await tg_bot.send_message(chat_id=chat_id, text=caption, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
        except: pass

async def tg_delete(chat_id, message_id):
    try: await tg_bot.delete_message(chat_id=chat_id, message_id=message_id)
    except: pass

async def handle_tg_response(chat_id, msg_id, resp, current_is_photo):
    is_photo = isinstance(resp, tuple) and len(resp) == 4 and resp[0] == "__PHOTO__"
    if is_photo:
        _, photo_url, caption, kb = resp
        if current_is_photo:
            await tg_send_photo(chat_id, photo_url, caption, kb, edit_msg_id=msg_id)
        else:
            await tg_delete(chat_id, msg_id)
            await tg_send_photo(chat_id, photo_url, caption, kb)
    else:
        text, kb = resp
        if text is None: return
        if current_is_photo:
            await tg_delete(chat_id, msg_id)
            await tg_send(chat_id, text, kb)
        else:
            await tg_send(chat_id, text, kb, edit_msg_id=msg_id)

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
                if not is_synced(uid): text, kb = refresh_prompt(uid)
                else: lang = db_get_lang(uid) or "ar"; text, kb = t(lang, "choose_lang"), kb_dict(lang_rows())
            else:
                text, kb = biz_text(uid, txt, "telegram", u.first_name or "", u.username or "")
            await tg_send(update.message.chat_id, text, kb)
        elif update.message and update.message.photo:
            u = update.effective_user; uid = u.id; lang = db_get_lang(uid) or "ar"
            if not is_synced(uid):
                text, kb = refresh_prompt(uid)
                await tg_send(update.message.chat_id, text, kb)
            elif uid in AWAITING_PRODUCT and AWAITING_PRODUCT[uid]["step"] == "photo":
                photo_file_id = update.message.photo[-1].file_id
                resp = handle_product_photo(uid, photo_file_id, lang)
                if resp:
                    text, kb = resp
                    await tg_send(update.message.chat_id, text, kb)
        elif update.callback_query:
            q = update.callback_query; await q.answer(); u = q.from_user; uid = u.id
            cur_photo = bool(q.message.photo) if q.message and hasattr(q.message, 'photo') else False
            resp = biz_callback(uid, q.data, u.first_name or "", u.username or "", "telegram")
            if q.message:
                await handle_tg_response(q.message.chat_id, q.message.message_id, resp, cur_photo)
        return web.Response(text="ok")
    except Exception as e:
        logger.error("TG webhook: %s", e); return web.Response(text="ok")

# ---------- BALE ----------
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

async def bale_send_photo(chat_id, photo_url, caption, kb_data=None, edit_msg_id=None):
    if edit_msg_id:
        p = {"chat_id": chat_id, "message_id": edit_msg_id, "caption": caption, "parse_mode": "Markdown"}
        if kb_data: p["reply_markup"] = kb_data
        r = await bale_api_call("editMessageCaption", p)
        if not r:
            await bale_api_call("deleteMessage", {"chat_id": chat_id, "message_id": edit_msg_id})
            p2 = {"chat_id": chat_id, "photo": photo_url, "caption": caption, "parse_mode": "Markdown"}
            if kb_data: p2["reply_markup"] = kb_data
            await bale_api_call("sendPhoto", p2)
    else:
        p = {"chat_id": chat_id, "photo": photo_url, "caption": caption, "parse_mode": "Markdown"}
        if kb_data: p["reply_markup"] = kb_data
        r = await bale_api_call("sendPhoto", p)
        if not r:
            p2 = {"chat_id": chat_id, "text": caption, "parse_mode": "Markdown"}
            if kb_data: p2["reply_markup"] = kb_data
            await bale_api_call("sendMessage", p2)

async def bale_delete(chat_id, message_id):
    await bale_api_call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

async def handle_bale_response(chat_id, msg_id, resp, current_is_photo):
    is_photo = isinstance(resp, tuple) and len(resp) == 4 and resp[0] == "__PHOTO__"
    if is_photo:
        _, photo_url, caption, kb = resp
        if current_is_photo:
            await bale_send_photo(chat_id, photo_url, caption, kb, edit_msg_id=msg_id)
        else:
            await bale_delete(chat_id, msg_id)
            await bale_send_photo(chat_id, photo_url, caption, kb)
    else:
        text, kb = resp
        if text is None: return
        if current_is_photo:
            await bale_delete(chat_id, msg_id)
            await bale_send(chat_id, text, kb)
        else:
            await bale_send(chat_id, text, kb, edit_msg_id=msg_id)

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
                if not is_synced(uid): text, kb = refresh_prompt(uid)
                else: lang = db_get_lang(uid) or "ar"; text, kb = t(lang, "choose_lang"), kb_dict(lang_rows())
            else:
                text, kb = biz_text(uid, txt, "bale", fn, un)
            await bale_send(chat_id, text, kb)
        elif "callback_query" in data:
            cq = data["callback_query"]; u = cq.get("from", {}); uid = u.get("id")
            fn = u.get("first_name", "") or ""; un = u.get("username", "") or ""
            dstr = cq.get("data", ""); msg = cq.get("message") or {}
            chat_id = msg.get("chat", {}).get("id", uid); mid = msg.get("message_id")
            cur_photo = "photo" in msg if msg else False
            await bale_api_call("answerCallbackQuery", {"callback_query_id": cq.get("id")})
            resp = biz_callback(uid, dstr, fn, un, "bale")
            if mid: await handle_bale_response(chat_id, mid, resp, cur_photo)
            else:
                is_photo = isinstance(resp, tuple) and len(resp) == 4 and resp[0] == "__PHOTO__"
                if is_photo:
                    _, photo_url, caption, kb = resp
                    await bale_send_photo(chat_id, photo_url, caption, kb)
                else:
                    text, kb = resp
                    if text: await bale_send(chat_id, text, kb)
        return web.Response(text="ok")
    except Exception as e:
        logger.error("Bale webhook: %s", e); return web.Response(text="ok")

# ---------- CRON ----------
async def scheduled_backup_loop():
    while True:
        try:
            now = datetime.now(timezone.utc)
            target = now.replace(hour=4, minute=0, second=0, microsecond=0)
            if target <= now: target = target.replace(day=now.day + 1)
            await asyncio.sleep((target - now).total_seconds())
            if BACKUP_ENABLED:
                ok, msg = do_backup()
                logger.info("Scheduled backup: %s", msg)
        except Exception as e:
            logger.error("backup loop: %s", e)
            await asyncio.sleep(3600)

# ---------- MAIN ----------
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
    try:
        await tg_bot.set_my_commands([
            BotCommand("start", "🔄 بدء / تحديث البوت"),
            BotCommand("shop", "🛒 التسوق"),
            BotCommand("lang", "🌐 تغيير اللغة"),
            BotCommand("help", "❓ مساعدة"),
        ])
        logger.info("✅ Bot commands menu set")
    except Exception as e: logger.warning("⚠️ Commands: %s", e)
    if BALE_TOKEN:
        r = await bale_api_call("setWebhook", {"url": f"{WEBHOOK_BASE_URL}/bale/webhook"})
        logger.info("✅ Bale webhook: %s", r)
    if BACKUP_ENABLED:
        asyncio.create_task(scheduled_backup_loop())
        logger.info("✅ Daily backup scheduler started")
    app = web.Application()
    app.router.add_post("/tg/webhook", tg_webhook)
    app.router.add_post("/bale/webhook", bale_webhook)
    app.router.add_get("/", lambda r: web.Response(text="KSP Express Running"))
    runner = web.AppRunner(app); await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT); await site.start()
    logger.info("🚀 v1.4 on port %d (DB=%s, TG=%s, Bale=%s, Backup=%s)",
                PORT, "OK" if db_pool else "MEM", bool(BOT_TOKEN), bool(BALE_TOKEN),
                "ON" if BACKUP_ENABLED else "OFF")
    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())