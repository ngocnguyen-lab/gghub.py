import argparse
import asyncio
import json
import os
import random
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    from impot import nap_thu_vien
    nap_thu_vien()
except ImportError as e:
    raise SystemExit(
        f"Thiếu file impot.py trong {_HERE}. Hãy đặt impot.py cạnh mmo_watcher.py ({e})"
    )

import httpx
from flask import Flask
from PIL import Image, ImageDraw
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
DB_PATH = os.environ.get("MMO_DB_PATH", os.path.join(_HERE, "mmo_watch.db"))
SAND_GIF_PATH = os.path.join(_HERE, "sand_dissolve.gif")
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CHECK_INTERVAL_SECONDS = int(os.environ.get("CHECK_INTERVAL_SECONDS", "300"))
ENABLE_TELE_SAND_GIF = os.environ.get("ENABLE_TELE_SAND_GIF", "1") == "1"

DURATION_MAP = {
    "1h": timedelta(hours=1),
    "12h": timedelta(hours=12),
    "24h": timedelta(hours=24),
    "3d": timedelta(days=3),
    "7d": timedelta(days=7),
    "15d": timedelta(days=15),
    "30d": timedelta(days=30),
    "vinhvien": None,
    "vĩnh viễn": None,
    "vv": None,
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8",
}

# --- ANSI TÍM ĐẬM ---
P_DARK = "\033[38;5;53m"
P_DEEP = "\033[38;5;90m"
P_NEON = "\033[38;5;129m"
P_LITE = "\033[38;5;177m"
RED_FG = "\033[38;5;196m"
GRN_FG = "\033[38;5;46m"
RESET = "\033[0m"

BANNER_ART = [
    "███╗   ███╗███╗   ██╗ ██████╗  ██████╗  ██████╗    ███╗   ███╗███╗   ███╗ ██████╗ ",
    "████╗ ████║████╗  ██║██╔════╝ ██╔═══██╗██╔════╝    ████╗ ████║████╗ ████║██╔═══██╗",
    "██╔████╔██║██╔██╗ ██║██║  ███╗██║   ██║██║         ██╔████╔██║██╔████╔██║██║   ██║",
    "██║╚██╔╝██║██║╚██╗██║██║   ██║██║   ██║██║         ██║╚██╔╝██║██║╚██╔╝██║██║   ██║",
    "██║ ╚═╝ ██║██║ ╚████║╚██████╔╝╚██████╔╝╚██████╗    ██║ ╚═╝ ██║██║ ╚═╝ ██║╚██████╔╝",
    "╚═╝     ╚═╝╚═╝  ╚═══╝ ╚═════╝  ╚═════╝  ╚═════╝    ╚═╝     ╚═╝╚═╝     ╚═╝ ╚═════╝ ",
]

# --- FLASK HEALTH-CHECK (RENDER / UPTIMEROBOT) ---
web_app = Flask(__name__)
_web_started = False


@web_app.route("/")
@web_app.route("/health")
def health():
    init_db()
    conn = sqlite3.connect(DB_PATH)
    total = conn.execute("SELECT COUNT(*) FROM watches").fetchone()[0]
    live = conn.execute("SELECT COUNT(*) FROM watches WHERE status='LIVE'").fetchone()[0]
    conn.close()
    return {"status": "ok", "app": "MNgocMMO", "total": total, "live": live}, 200


def start_web_server():
    global _web_started
    if _web_started:
        return
    port = int(os.environ.get("PORT", "10000"))
    threading.Thread(
        target=lambda: web_app.run(host="0.0.0.0", port=port, use_reloader=False),
        daemon=True,
    ).start()
    _web_started = True


def ensure_sand_gif(path: str = SAND_GIF_PATH) -> str | None:
    if os.path.exists(path) and os.path.getsize(path) > 512:
        return path
    try:
        w, h = 480, 120
        rng = random.Random(256)
        frames = []
        palette = [(138, 43, 226), (186, 85, 211), (102, 16, 158), (225, 165, 255)]
        for step in range(10):
            img = Image.new("RGB", (w, h), (22, 6, 38))
            draw = ImageDraw.Draw(img)
            density = int(1800 * (1.0 - step * 0.085))
            drift = step * 7
            for _ in range(density):
                x = (rng.randint(0, w - 1) + drift) % w
                y = rng.randint(0, h - 1)
                if rng.random() < step * 0.08:
                    continue
                col = rng.choice(palette)
                size = 2 if rng.random() < 0.75 else 3
                draw.rectangle([x, y, x + size, y + size], fill=col)
            frames.append(img.convert("P", palette=Image.Palette.ADAPTIVE))
        frames[0].save(
            path,
            save_all=True,
            append_images=frames[1:],
            duration=75,
            loop=0,
            optimize=True,
        )
        return path
    except Exception:
        return None


def enable_vt_win():
    if os.name == "nt":
        os.system("")


def sand_dissolve_clear(lines: int = 10):
    grains = ["░", "▒", "·", "∙", "✦", " "]
    for frame in range(3):
        buf = []
        for _ in range(lines):
            row = "".join(
                (
                    f"{P_DEEP if random.random() > 0.5 else P_DARK}{random.choice(grains)}{RESET}"
                    if random.random() < 0.45
                    else " "
                )
                for _ in range(68)
            )
            buf.append(row)
        sys.stdout.write("\033[H" + "\n".join(buf) + "\n")
        sys.stdout.flush()
        time.sleep(0.055 if frame < 2 else 0.04)
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def print_banner(status_note: str = "FREE 100% • MMO WATCHER"):
    bg = "\033[48;5;53m"
    sys.stdout.write("\033[2J\033[H")
    for i, line in enumerate(BANNER_ART):
        col = P_NEON if i % 2 == 0 else P_LITE
        print(f"{bg}{col}{line}{RESET}")
    print(f"{P_DEEP}{'━' * 84}{RESET}")
    print(f"{P_LITE}  MNgocMMO  {P_DEEP}|{RESET}  {status_note}  {P_DEEP}|{RESET}  DB: {os.path.basename(DB_PATH)}")
    print(f"{P_DEEP}{'━' * 84}{RESET}")


def clear_below_banner(banner_rows: int = 10):
    sys.stdout.write(f"\033[{banner_rows + 1};1H\033[J")
    sys.stdout.flush()


def erase_last_lines(count: int = 2):
    for _ in range(count):
        sys.stdout.write("\033[1A\033[2K")
    sys.stdout.write("\r")
    sys.stdout.flush()


def now_str() -> str:
    return datetime.now(TZ).strftime("%d/%m/%Y %H:%M:%S")


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS watches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            platform TEXT NOT NULL,
            uid TEXT NOT NULL,
            note TEXT DEFAULT '',
            status TEXT DEFAULT 'UNKNOWN',
            paused INTEGER DEFAULT 0,
            avatar_url TEXT,
            cover_url TEXT,
            bio TEXT DEFAULT '',
            expires_at TEXT,
            created_at TEXT NOT NULL,
            last_checked TEXT,
            fail_streak INTEGER DEFAULT 0
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            watch_id INTEGER NOT NULL,
            event TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_watch_chat_plat_uid ON watches(chat_id, platform, uid)")
    conn.commit()
    conn.close()


def log_history(watch_id: int, event: str):
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "INSERT INTO history (watch_id, event, created_at) VALUES (?, ?, ?)",
        (watch_id, event, now_str()),
    )
    conn.commit()
    conn.close()


def cleanup_expired():
    now_iso = datetime.now(TZ).isoformat()
    conn = sqlite3.connect(DB_PATH)
    expired = conn.execute(
        "SELECT id, platform, uid FROM watches WHERE expires_at IS NOT NULL AND expires_at <= ?",
        (now_iso,),
    ).fetchall()
    for wid, plat, uid in expired:
        log_history(wid, f"Hết hạn tự xoá ({plat} {uid})")
        conn.execute("DELETE FROM watches WHERE id = ?", (wid,))
    conn.commit()
    conn.close()


def parse_duration(raw: str | None) -> tuple[str, str | None]:
    if not raw:
        return "Vĩnh viễn", None
    key = raw.strip().lower()
    if key in DURATION_MAP:
        delta = DURATION_MAP[key]
        if delta is None:
            return "Vĩnh viễn", None
        return raw.strip(), (datetime.now(TZ) + delta).isoformat()
    return "Vĩnh viễn", None


def detect_platform_and_uid(raw_input: str) -> tuple[str | None, str]:
    s = raw_input.strip()
    m_tik = re.search(r"tiktok\.com/@([A-Za-z0-9._]+)", s, re.I)
    if m_tik:
        return "TIKTOK", m_tik.group(1)
    m_fb = re.search(r"(?:facebook\.com|fb\.com)/(?:profile\.php\?id=)?([A-Za-z0-9._-]+)", s, re.I)
    if m_fb and m_fb.group(1).lower() not in ("watch", "share", "reel", "groups"):
        return "FACEBOOK", m_fb.group(1)
    if s.isdigit():
        return "FACEBOOK", s
    if s.startswith("@"):
        return "TIKTOK", s.lstrip("@")
    return None, s.lstrip("@")


def validate_add_payload(raw: str) -> tuple[bool, str, str, str, str | None]:
    if not raw.strip():
        return False, "Thiếu UID/username. Cú pháp: <uid|link> | <ghi chú> | <1h|12h|24h|3d|7d|15d|30d|vĩnh viễn>", "", "", None
    parts = [p.strip() for p in raw.split("|")]
    _, uid = detect_platform_and_uid(parts[0])
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,64}", uid):
        return False, "UID/username không hợp lệ.", "", "", None
    note = parts[1] if len(parts) > 1 else ""
    dur_raw = parts[2] if len(parts) > 2 and parts[2] else "vĩnh viễn"
    if dur_raw.lower() not in DURATION_MAP:
        return False, "Thời gian chỉ nhận: 1h, 12h, 24h, 3d, 7d, 15d, 30d, vĩnh viễn.", "", "", None
    return True, "", uid, note, dur_raw


async def fetch_tiktok_profile(username: str) -> dict:
    username = username.lstrip("@").strip()
    url = f"https://www.tiktok.com/@{username}"
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=True, headers=HEADERS) as client:
            r = await client.get(url)
        if r.status_code == 404:
            return {"status": "DIE", "avatar": None, "cover": None, "bio": ""}
        html = r.text
        if any(k in html for k in ['"statusCode":10202', '"statusCode":10221', "Couldn't find this account"]):
            return {"status": "DIE", "avatar": None, "cover": None, "bio": ""}
        m_script = re.search(
            r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">(.*?)</script>',
            html,
            re.S,
        )
        if m_script:
            data = json.loads(m_script.group(1))
            user_detail = data.get("__DEFAULT_SCOPE__", {}).get("webapp.user-detail", {})
            user = user_detail.get("userInfo", {}).get("user", {})
            if user_detail.get("statusCode") in (10202, 10221) or not user:
                return {"status": "DIE", "avatar": None, "cover": None, "bio": ""}
            return {
                "status": "LIVE",
                "avatar": user.get("avatarLarger") or user.get("avatarMedium"),
                "cover": None,
                "bio": user.get("signature") or "",
            }
        m_av = re.search(r'"avatarLarger":"([^"]+)"', html) or re.search(r'"avatarMedium":"([^"]+)"', html)
        avatar = m_av.group(1).replace("\\u002F", "/") if m_av else None
        m_bio = re.search(r'"signature":"([^"]*)"', html)
        bio = m_bio.group(1).encode("utf-8").decode("unicode_escape", errors="ignore") if m_bio else ""
        return {"status": "LIVE" if avatar else "DIE", "avatar": avatar, "cover": None, "bio": bio}
    except Exception:
        return {"status": "UNKNOWN", "avatar": None, "cover": None, "bio": ""}


async def fetch_facebook_profile(uid: str) -> dict:
    uid = uid.strip()
    avatar, cover, bio = None, None, ""
    pic_url = f"https://graph.facebook.com/{uid}/picture?type=large&redirect=false"
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=True, headers=HEADERS) as client:
            rp = await client.get(pic_url)
            is_silhouette = True
            if rp.status_code == 200:
                payload = rp.json().get("data", {})
                avatar = payload.get("url")
                is_silhouette = bool(payload.get("is_silhouette"))
            r = await client.get(f"https://www.facebook.com/{uid}")
            html = r.text
            if "content_owner_id_new" not in html and (
                "This content isn't available" in html or "Trang này không khả dụng" in html
            ):
                return {"status": "DIE", "avatar": None, "cover": None, "bio": ""}
            m_desc = re.search(r'<meta name="description" content="([^"]*)"', html)
            if m_desc:
                bio = m_desc.group(1)
            m_cov = re.search(r'"cover_photo":\{"photo":\{"image":\{"uri":"([^"]+)"', html)
            if m_cov:
                cover = m_cov.group(1).replace("\\/", "/")
        status = "DIE" if (is_silhouette and not avatar) else "LIVE"
        return {"status": status, "avatar": avatar, "cover": cover, "bio": bio}
    except Exception:
        return {"status": "UNKNOWN", "avatar": None, "cover": None, "bio": ""}


async def check_target(platform: str, uid: str) -> dict:
    return await fetch_tiktok_profile(uid) if platform == "TIKTOK" else await fetch_facebook_profile(uid)


def db_add_watch(chat_id: int, platform: str, uid: str, note: str, dur_raw: str | None, info: dict) -> tuple:
    dur_label, exp_iso = parse_duration(dur_raw)
    created = now_str()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    existing = cur.execute(
        "SELECT id FROM watches WHERE chat_id=? AND platform=? AND uid=?",
        (chat_id, platform, uid),
    ).fetchone()
    if existing:
        wid = existing[0]
        cur.execute(
            """
            UPDATE watches
            SET note=?, status=?, avatar_url=COALESCE(?,avatar_url), cover_url=COALESCE(?,cover_url),
                bio=CASE WHEN ?!='' THEN ? ELSE bio END, expires_at=?, last_checked=?, paused=0
            WHERE id=?
            """,
            (note or "", info["status"], info["avatar"], info["cover"], info["bio"], info["bio"], exp_iso, created, wid),
        )
        conn.commit()
        row = cur.execute("SELECT * FROM watches WHERE id=?", (wid,)).fetchone()
        conn.close()
        log_history(wid, f"Cập nhật lại ({info['status']}, hạn: {dur_label})")
        return row

    cur.execute(
        """
        INSERT INTO watches (chat_id, platform, uid, note, status, avatar_url, cover_url, bio, expires_at, created_at, last_checked)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (chat_id, platform, uid, note, info["status"], info["avatar"], info["cover"], info["bio"], exp_iso, created, created),
    )
    wid = cur.lastrowid
    conn.commit()
    row = cur.execute("SELECT * FROM watches WHERE id = ?", (wid,)).fetchone()
    conn.close()
    log_history(wid, f"Thêm ({info['status']}, hạn: {dur_label})")
    return row


def db_delete_watch(chat_id: int, target: str) -> int:
    t = target.lstrip("#").strip()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    if t.isdigit():
        cur.execute("DELETE FROM watches WHERE chat_id = ? AND (id = ? OR uid = ?)", (chat_id, int(t), t))
    else:
        cur.execute("DELETE FROM watches WHERE chat_id = ? AND uid = ?", (chat_id, t))
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


def db_set_pause(chat_id: int, target: str, paused: int) -> int:
    t = target.lstrip("#").strip()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    if t.isdigit():
        cur.execute("UPDATE watches SET paused=? WHERE chat_id=? AND (id=? OR uid=?)", (paused, chat_id, int(t), t))
    else:
        cur.execute("UPDATE watches SET paused=? WHERE chat_id=? AND uid=?", (paused, chat_id, t))
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


# --- TELEGRAM BOT ---
def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📘 Facebook", callback_data="menu:FACEBOOK"),
                InlineKeyboardButton("🎵 TikTok", callback_data="menu:TIKTOK"),
            ],
            [
                InlineKeyboardButton("🔄 Check toàn bộ", callback_data="checkall"),
                InlineKeyboardButton("📊 Thống kê", callback_data="stats"),
            ],
        ]
    )


def format_card(row: tuple) -> str:
    wid, _, platform, uid, note, status, _, _, cover, bio, exp_iso, created, checked, _ = row
    badge = "🟢 LIVE" if status == "LIVE" else ("🔴 DIE" if status == "DIE" else "⚪ ?")
    exp_txt = "Vĩnh viễn" if not exp_iso else datetime.fromisoformat(exp_iso).strftime("%d/%m/%Y %H:%M")
    link = f"https://www.tiktok.com/@{uid}" if platform == "TIKTOK" else f"https://www.facebook.com/{uid}"
    return (
        f"🆔 ID: `#{wid}` | `{uid}` - [{platform}]({link})\n"
        f"📌 Trạng thái: {badge}\n"
        f"📝 Ghi chú: {note or '-'}\n"
        f"🧬 Tiểu sử: {bio or '-'}\n"
        f"🖼 Ảnh nền/bìa: {cover or 'Không công khai'}\n"
        f"⏳ Hạn: {exp_txt} | 📅 {created}\n"
        f"⏱ Check: {checked or '-'} | 🆓 FREE 100%"
    )


async def tele_sand_dissolve_delete(update: Update, context: ContextTypes.DEFAULT_TYPE, delay: float = 0.75):
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat:
        return
    fx_msg = None
    if ENABLE_TELE_SAND_GIF:
        gif_path = ensure_sand_gif()
        if gif_path and os.path.exists(gif_path):
            try:
                with open(gif_path, "rb") as f:
                    fx_msg = await chat.send_animation(animation=f)
            except Exception:
                fx_msg = None

    async def _cleanup():
        if fx_msg:
            await asyncio.sleep(delay)
            try:
                await fx_msg.delete()
            except Exception:
                pass
        try:
            await msg.delete()
        except Exception:
            pass

    context.application.create_task(_cleanup())


async def tele_syntax_error_autodel(update: Update, context: ContextTypes.DEFAULT_TYPE, err: str, ttl: float = 5.0):
    if not update.effective_message:
        return
    warn = await update.effective_message.reply_text(f"⚠️ Lỗi cú pháp: {err}")

    async def _auto_del():
        await asyncio.sleep(ttl)
        try:
            await warn.delete()
        except Exception:
            pass

    context.application.create_task(_auto_del())


async def bot_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await tele_sand_dissolve_delete(update, context, delay=0.5)
    await update.effective_chat.send_message(
        "🟣 *📌MNgoc Check UID📊🔍 *\n"
        "• `/addtik uid | ghi chú | 1h..30d|vĩnh viễn`\n"
        "• `/addfb uid | ghi chú | 1h..30d|vĩnh viễn`\n"
        "• `/list`\n"
        "• `/stats`\n"
        "• `/checkall`\n"
        "• `/pause <ID>`\n" 
        "• `/resume <ID>`\n"
        "• `/del <ID>`\n"
        "• `/history <ID>`",
        parse_mode="Markdown",
        reply_markup=main_menu_kb(),
    )


async def bot_add_common(update: Update, context: ContextTypes.DEFAULT_TYPE, platform: str):
    raw = update.message.text.partition(" ")[2].strip()
    ok, err, uid, note, dur_raw = validate_add_payload(raw)
    if not ok:
        await tele_syntax_error_autodel(update, context, err)
        return
    await tele_sand_dissolve_delete(update, context)
    info = await check_target(platform, uid)
    row = db_add_watch(update.effective_chat.id, platform, uid, note, dur_raw, info)
    caption = format_card(row)
    if info["avatar"]:
        try:
            await update.effective_chat.send_photo(photo=info["avatar"], caption=caption, parse_mode="Markdown")
            return
        except Exception:
            pass
    await update.effective_chat.send_message(caption, parse_mode="Markdown")


async def bot_addtik(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await bot_add_common(update, context, "TIKTOK")


async def bot_addfb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await bot_add_common(update, context, "FACEBOOK")


async def bot_del(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await tele_syntax_error_autodel(update, context, "Dùng `/del <ID hoặc UID>`")
        return
    target = context.args[0]
    await tele_sand_dissolve_delete(update, context)
    n = db_delete_watch(update.effective_chat.id, target)
    await update.effective_chat.send_message(
        f"🗑 Đã xoá `{target}`." if n else f"Không tìm thấy `{target}`.",
        parse_mode="Markdown",
    )


async def bot_pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await tele_syntax_error_autodel(update, context, "Dùng `/pause <ID hoặc UID>`")
        return
    n = db_set_pause(update.effective_chat.id, context.args[0], 1)
    await update.effective_chat.send_message(f"⏸ Đã tạm dừng `{context.args[0]}`." if n else "Không tìm thấy.", parse_mode="Markdown")


async def bot_resume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await tele_syntax_error_autodel(update, context, "Dùng `/resume <ID hoặc UID>`")
        return
    n = db_set_pause(update.effective_chat.id, context.args[0], 0)
    await update.effective_chat.send_message(f"▶️ Đã bật lại `{context.args[0]}`." if n else "Không tìm thấy.", parse_mode="Markdown")


async def bot_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT id, platform, uid, status, paused, note FROM watches WHERE chat_id=? ORDER BY id DESC LIMIT 30",
        (update.effective_chat.id,),
    ).fetchall()
    conn.close()
    if not rows:
        await update.effective_chat.send_message("Danh sách trống.")
        return
    lines = [
        f"{'⏸' if p else ('🟢' if s=='LIVE' else '🔴')} `#{i}` {plat} `{u}` — {n or '-'}"
        for i, plat, u, s, p, n in rows
    ]
    await update.effective_chat.send_message("📌 *DANH SÁCH THEO DÕI*\n" + "\n".join(lines), parse_mode="Markdown")


async def bot_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cid = update.effective_chat.id
    conn = sqlite3.connect(DB_PATH)
    total = conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=?", (cid,)).fetchone()[0]
    live = conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=? AND status='LIVE'", (cid,)).fetchone()[0]
    die = conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=? AND status='DIE'", (cid,)).fetchone()[0]
    paused = conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=? AND paused=1", (cid,)).fetchone()[0]
    conn.close()
    await update.effective_chat.send_message(
        f"📊 *THỐNG KÊ MNgocMMO*\n• Tổng: *{total}*\n• LIVE: *{live}*\n• DIE (chờ LIVE): *{die}*\n• Tạm dừng: *{paused}*",
        parse_mode="Markdown",
    )


async def bot_history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].lstrip("#").isdigit():
        await tele_syntax_error_autodel(update, context, "Dùng `/history <ID>`")
        return
    wid = int(context.args[0].lstrip("#"))
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT event, created_at FROM history WHERE watch_id=? ORDER BY id DESC LIMIT 10", (wid,)).fetchall()
    conn.close()
    if not rows:
        await update.effective_chat.send_message(f"Không có lịch sử cho `#{wid}`.", parse_mode="Markdown")
        return
    txt = "\n".join(f"• `{t}` — {ev}" for ev, t in rows)
    await update.effective_chat.send_message(f"🕒 *LỊCH SỬ #{wid}*\n{txt}", parse_mode="Markdown")


async def run_check_all(chat_id: int, bot) -> str:
    cleanup_expired()
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT * FROM watches WHERE chat_id = ? ORDER BY id DESC", (chat_id,)).fetchall()
    conn.close()
    if not rows:
        return "Danh sách đang trống."
    lines = []
    for row in rows:
        wid, _, platform, uid, note, old_st, paused, _, _, _, _, _, _, streak = row
        if paused:
            lines.append(f"⏸ `#{wid}` {platform} `{uid}`")
            continue
        info = await check_target(platform, uid)
        new_st = info["status"]
        final_st = old_st
        new_streak = streak
        if new_st == "LIVE":
            final_st, new_streak = "LIVE", 0
        elif new_st == "DIE":
            new_streak = streak + 1
            if new_streak >= 2 or old_st == "UNKNOWN":
                final_st = "DIE"
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            """
            UPDATE watches SET status=?, avatar_url=COALESCE(?,avatar_url), cover_url=COALESCE(?,cover_url),
                bio=CASE WHEN ? != '' THEN ? ELSE bio END, last_checked=?, fail_streak=? WHERE id=?
            """,
            (final_st, info["avatar"], info["cover"], info["bio"], info["bio"], now_str(), new_streak, wid),
        )
        conn.commit()
        conn.close()
        if old_st != "UNKNOWN" and final_st != old_st:
            ev = "🟢 LIVE BACK" if final_st == "LIVE" else "🔴 DIE (vẫn giữ theo dõi)"
            log_history(wid, ev)
            await bot.send_message(chat_id=chat_id, text=f"🚨 *#{wid}* {platform} `{uid}`: {old_st} ➡️ *{final_st}*", parse_mode="Markdown")
        icon = "🟢 LIVE" if final_st == "LIVE" else ("🔴 DIE" if final_st == "DIE" else "⚪ ?")
        lines.append(f"{icon} | `#{wid}` | {platform} `{uid}` | {note or '-'}")
        await asyncio.sleep(1.0)
    return "\n".join(lines)


async def bot_checkall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await tele_sand_dissolve_delete(update, context)
    m = await update.effective_chat.send_message("⏳ Đang check toàn bộ...")
    rep = await run_check_all(update.effective_chat.id, context.bot)
    await m.edit_text(f"📋 *CHECK TOÀN BỘ*\n{rep[:3800]}", parse_mode="Markdown")


async def bot_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data
    cid = q.message.chat_id
    if data == "checkall":
        m = await q.message.reply_text("⏳ Đang check toàn bộ...")
        rep = await run_check_all(cid, context.bot)
        await m.edit_text(f"📋 *CHECK TOÀN BỘ*\n{rep[:3800]}", parse_mode="Markdown")
    elif data == "stats":
        conn = sqlite3.connect(DB_PATH)
        total = conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=?", (cid,)).fetchone()[0]
        live = conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=? AND status='LIVE'", (cid,)).fetchone()[0]
        die = conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=? AND status='DIE'", (cid,)).fetchone()[0]
        conn.close()
        await q.message.reply_text(f"📊 Tổng: *{total}* | 🟢 LIVE: *{live}* | 🔴 DIE: *{die}*", parse_mode="Markdown")
    elif data.startswith("menu:"):
        plat = data.split(":")[1]
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute("SELECT id, uid, status, note FROM watches WHERE chat_id=? AND platform=? ORDER BY id DESC LIMIT 20", (cid, plat)).fetchall()
        conn.close()
        txt = "\n".join(f"{'🟢' if s=='LIVE' else '🔴'} `#{i}` `{u}` — {n or '-'}" for i, u, s, n in rows) or "Trống."
        await q.message.reply_text(f"*{plat}*\n{txt}", parse_mode="Markdown")


async def bot_unknown_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await tele_syntax_error_autodel(update, context, "Lệnh không hợp lệ. Dùng `/start` để xem menu.")


async def bg_worker(app: Application):
    await asyncio.sleep(15)
    while True:
        try:
            cleanup_expired()
            conn = sqlite3.connect(DB_PATH)
            chats = [r[0] for r in conn.execute("SELECT DISTINCT chat_id FROM watches").fetchall()]
            conn.close()
            for cid in chats:
                await run_check_all(cid, app.bot)
        except Exception:
            pass
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)


def run_bot_thread(with_web: bool = False):
    if with_web or os.environ.get("RENDER"):
        start_web_server()
    if not BOT_TOKEN:
        print(f"{P_LITE}[BOT] Chưa đặt TELEGRAM_BOT_TOKEN (chỉ chạy web/CMD nếu có).{RESET}")
        if with_web or os.environ.get("RENDER"):
            while True:
                time.sleep(60)
        return
    if ENABLE_TELE_SAND_GIF:
        ensure_sand_gif()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    init_db()
    async def _post_init(a: Application):
        a.create_task(bg_worker(a))

    app = Application.builder().token(BOT_TOKEN).post_init(_post_init).build()
    app.add_handler(CommandHandler("start", bot_start))
    app.add_handler(CommandHandler("addtik", bot_addtik))
    app.add_handler(CommandHandler("addfb", bot_addfb))
    app.add_handler(CommandHandler("del", bot_del))
    app.add_handler(CommandHandler("pause", bot_pause))
    app.add_handler(CommandHandler("resume", bot_resume))
    app.add_handler(CommandHandler("list", bot_list))
    app.add_handler(CommandHandler("stats", bot_stats))
    app.add_handler(CommandHandler("history", bot_history))
    app.add_handler(CommandHandler("checkall", bot_checkall))
    app.add_handler(CallbackQueryHandler(bot_callback))
    app.add_handler(MessageHandler(filters.COMMAND, bot_unknown_cmd))
    app.run_polling(stop_signals=None)


# --- CMD INTERACTIVE ---
def run_cmd_loop():
    enable_vt_win()
    init_db()
    cleanup_expired()
    local_chat_id = 0
    banner_rows = len(BANNER_ART) + 3
    print_banner("CMD + BOT SYNC • CHỌN 1 / 2 / 3 / 4 / 5")

    def cmd_check_all_sync():
        cleanup_expired()
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute("SELECT * FROM watches ORDER BY id DESC").fetchall()
        conn.close()
        if not rows:
            print(f"  {P_LITE}Danh sách đang trống.{RESET}")
            return
        loop = asyncio.new_event_loop()
        for row in rows:
            wid, _, plat, uid, note, old_st, paused, _, _, _, _, _, _, _ = row
            if paused:
                print(f"  {P_LITE}PAUSE{RESET} | #{wid} | {plat} | {uid} | {note or '-'}")
                continue
            info = loop.run_until_complete(check_target(plat, uid))
            st = info["status"] if info["status"] != "UNKNOWN" else old_st
            conn = sqlite3.connect(DB_PATH)
            conn.execute(
                "UPDATE watches SET status=?, last_checked=?, bio=CASE WHEN ?!='' THEN ? ELSE bio END WHERE id=?",
                (st, now_str(), info["bio"], info["bio"], wid),
            )
            conn.commit()
            conn.close()
            badge = f"{GRN_FG}LIVE{RESET}" if st == "LIVE" else f"{RED_FG}DIE{RESET}"
            print(f"  {badge} | #{wid} | {plat} | {uid} | {note or '-'}")
        loop.close()

    last_output = ""

    while True:
        clear_below_banner(banner_rows)
        if last_output:
            print(last_output)
            print(f"{P_DEEP}{'─' * 84}{RESET}")

        print(
            f"  {P_NEON}[1]{RESET} Add UID   {P_NEON}[2]{RESET} Delete   "
            f"{P_NEON}[3]{RESET} Check all   {P_NEON}[4]{RESET} List   "
            f"{P_NEON}[5]{RESET} Stats   {P_DEEP}[0] Exit{RESET}"
        )
        try:
            choice = input(f"{P_NEON}MNgocMMO (1/2/3/4/5/0)>{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            sand_dissolve_clear()
            break

        erase_last_lines(2)

        if choice == "0" or choice.lower() in ("exit", "quit"):
            sand_dissolve_clear()
            break

        if choice == "1":
            try:
                raw = input(f"{P_LITE}Vui lòng thêm ID tài khoản Tik/FB (vd: @idtaikhoan | ghi chú | 7d): {RESET}").strip()
            except (EOFError, KeyboardInterrupt):
                continue
            erase_last_lines(1)

            parts = [p.strip() for p in raw.split("|")]
            plat, uid = detect_platform_and_uid(parts[0])
            if not plat:
                plat = "TIKTOK" if raw.lstrip().startswith("@") else "FACEBOOK"
            if not re.fullmatch(r"[A-Za-z0-9._-]{2,64}", uid):
                last_output = f"  {RED_FG}[Lỗi cú pháp]{RESET} ID/link không hợp lệ: {raw}"
                continue

            note = parts[1] if len(parts) > 1 else ""
            dur_raw = parts[2] if len(parts) > 2 and parts[2] else "vĩnh viễn"
            if dur_raw.lower() not in DURATION_MAP:
                last_output = f"  {RED_FG}[Lỗi cú pháp]{RESET} Thời gian: 1h, 12h, 24h, 3d, 7d, 15d, 30d, vĩnh viễn."
                continue

            loop = asyncio.new_event_loop()
            info = loop.run_until_complete(check_target(plat, uid))
            loop.close()
            row = db_add_watch(local_chat_id, plat, uid, note, dur_raw, info)
            sand_dissolve_clear()
            print_banner(f"ADDED #{row[0]} ({row[5]})")
            last_output = (
                f"  ID: #{row[0]} | {plat} | {row[3]} | {row[5]}\n"
                f"  Bio: {row[9] or '-'} | Cover: {row[8] or 'Không công khai'}"
            )

        elif choice == "2":
            try:
                target = input(f"{P_LITE}Nhập ID (#...) hoặc UID/username cần xoá: {RESET}").strip()
            except (EOFError, KeyboardInterrupt):
                continue
            erase_last_lines(1)

            if not target:
                last_output = f"  {RED_FG}[Lỗi cú pháp]{RESET} Chưa nhập ID hoặc UID."
                continue
            n = db_delete_watch(local_chat_id, target)
            sand_dissolve_clear()
            print_banner("ĐÃ XOÁ" if n else "KHÔNG TÌM THẤY")
            last_output = f"  Đã xoá {n} mục ({target})." if n else f"  Không tìm thấy {target} trong DB."

        elif choice == "3":
            sand_dissolve_clear()
            print_banner("CHECK TOÀN BỘ")
            cmd_check_all_sync()
            try:
                input(f"\n{P_DEEP}Nhấn Enter để quay lại menu...{RESET}")
            except (EOFError, KeyboardInterrupt):
                break
            last_output = ""

        elif choice == "4":
            conn = sqlite3.connect(DB_PATH)
            rows = conn.execute("SELECT id, platform, uid, status, note FROM watches ORDER BY id DESC LIMIT 20").fetchall()
            conn.close()
            sand_dissolve_clear()
            print_banner(f"DANH SÁCH ({len(rows)})")
            last_output = "\n".join(f"  #{i} | {p} | {u} | {s} | {n or '-'}" for i, p, u, s, n in rows) or "  Trống."

        elif choice == "5":
            conn = sqlite3.connect(DB_PATH)
            total = conn.execute("SELECT COUNT(*) FROM watches").fetchone()[0]
            live = conn.execute("SELECT COUNT(*) FROM watches WHERE status='LIVE'").fetchone()[0]
            die = conn.execute("SELECT COUNT(*) FROM watches WHERE status='DIE'").fetchone()[0]
            paused = conn.execute("SELECT COUNT(*) FROM watches WHERE paused=1").fetchone()[0]
            conn.close()
            sand_dissolve_clear()
            print_banner("THỐNG KÊ")
            last_output = f"  Tổng: {total} | LIVE: {live} | DIE: {die} | Tạm dừng: {paused}"

        else:
            last_output = f"  {RED_FG}[Lỗi cú pháp]{RESET} Chỉ chọn 1, 2, 3, 4, 5 hoặc 0."


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["auto", "both", "cmd", "bot"], default="auto")
    parser.add_argument("--web", action="store_true", help="Bật Flask health-check cho Render/UptimeRobot")
    parser.add_argument("--make-gif", action="store_true")
    args = parser.parse_args()

    if args.make_gif:
        out = ensure_sand_gif()
        print(f"Đã tạo: {out}")
        return

    mode = args.mode
    if mode == "auto":
        is_server = bool(os.environ.get("RENDER") or not sys.stdin.isatty())
        mode = "bot" if is_server else "both"

    if mode == "bot":
        run_bot_thread(with_web=True if (args.web or os.environ.get("RENDER")) else False)
    elif mode == "cmd":
        if args.web:
            start_web_server()
        run_cmd_loop()
    else:
        if args.web:
            start_web_server()
        t = threading.Thread(target=run_bot_thread, kwargs={"with_web": False}, daemon=True)
        t.start()
        run_cmd_loop()


if __name__ == "__main__":
    main()
