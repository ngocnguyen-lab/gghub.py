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
from urllib.parse import quote
from zoneinfo import ZoneInfo

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    from impot import nap_thu_vien
    nap_thu_vien()
except ImportError as e:
    raise SystemExit(f"Thiếu file impot.py trong {_HERE} ({e})")

import httpx
from flask import Flask
from PIL import Image, ImageDraw
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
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
START_IMAGE_PATH = os.environ.get("START_IMAGE_PATH", os.path.join(_HERE, "IMG_2290.jpeg"))
RELAY_URL = os.environ.get("RELAY_URL", "").strip()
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
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8",
}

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
                draw.rectangle([x, y, x + 2, y + 2], fill=rng.choice(palette))
            frames.append(img.convert("P", palette=Image.Palette.ADAPTIVE))
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=75, loop=0, optimize=True)
        return path
    except Exception:
        return None


def now_str() -> str:
    return datetime.now(TZ).strftime("%d/%m/%Y %H:%M:%S")


def esc_md2(text: str) -> str:
    return re.sub(r"([_*\[\]()~`>#+\-=|{}.!])", r"\\\1", text or "")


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
    conn.execute("INSERT INTO history (watch_id, event, created_at) VALUES (?, ?, ?)", (watch_id, event, now_str()))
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
        return False, "Thiếu UID/username. Cú pháp: <uid|link> | <ghi chú> | <1h..30d|vĩnh viễn>", "", "", None
    parts = [p.strip() for p in raw.split("|")]
    _, uid = detect_platform_and_uid(parts[0])
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,64}", uid):
        return False, "UID/username không hợp lệ.", "", "", None
    note = parts[1] if len(parts) > 1 else ""
    dur_raw = parts[2] if len(parts) > 2 and parts[2] else "vĩnh viễn"
    if dur_raw.lower() not in DURATION_MAP:
        return False, "Thời gian chỉ nhận: 1h, 12h, 24h, 3d, 7d, 15d, 30d, vĩnh viễn.", "", "", None
    return True, "", uid, note, dur_raw


def _relay_wrap(target_url: str) -> str:
    if not RELAY_URL:
        return target_url
    sep = "&" if "?" in RELAY_URL else "?"
    return f"{RELAY_URL}{sep}url={quote(target_url, safe='')}"


def _is_challenge_or_login(html: str, final_url: str) -> bool:
    low = html.lower()
    if any(k in low for k in ("captcha", "verify your identity", "sec_waf_captcha", "login_form", "checkpoint")):
        return True
    if "/login" in final_url.lower() or "checkpoint" in final_url.lower():
        return True
    return False


async def fetch_tiktok_profile(username: str) -> dict:
    username = username.lstrip("@").strip()
    profile_url = f"https://www.tiktok.com/@{username}"
    oembed_url = f"https://www.tiktok.com/oembed?url={quote(profile_url, safe='')}"
    avatar, bio, status = None, "", "UNKNOWN"
    try:
        async with httpx.AsyncClient(timeout=14, follow_redirects=True, headers=HEADERS) as client:
            try:
                ro = await client.get(_relay_wrap(oembed_url))
                if ro.status_code == 200:
                    data = ro.json()
                    avatar = data.get("thumbnail_url")
                    bio = data.get("title") or ""
                    if data.get("author_name") or bio or avatar:
                        status = "LIVE"
                elif ro.status_code == 404:
                    return {"status": "DIE", "avatar": None, "cover": None, "bio": ""}
            except Exception:
                pass

            if not avatar or status == "UNKNOWN":
                r = await client.get(_relay_wrap(profile_url))
                if r.status_code == 404:
                    return {"status": "DIE", "avatar": None, "cover": None, "bio": ""}
                html = r.text
                if any(k in html for k in ['"statusCode":10202', '"statusCode":10221', "Couldn't find this account"]):
                    return {"status": "DIE", "avatar": None, "cover": None, "bio": ""}

                for pat in (
                    r'"avatarLarger":"([^"]+)"',
                    r'"avatarMedium":"([^"]+)"',
                    r'"avatarThumb":"([^"]+)"',
                ):
                    m = re.search(pat, html)
                    if m:
                        avatar = m.group(1).replace("\\u002F", "/").replace("\\/", "/")
                        status = "LIVE"
                        break

                if not avatar:
                    m_script = re.search(
                        r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">(.*?)</script>',
                        html,
                        re.S,
                    )
                    if m_script:
                        data = json.loads(m_script.group(1))
                        ud = data.get("__DEFAULT_SCOPE__", {}).get("webapp.user-detail", {})
                        user = ud.get("userInfo", {}).get("user", {})
                        if ud.get("statusCode") in (10202, 10221):
                            return {"status": "DIE", "avatar": None, "cover": None, "bio": ""}
                        if user:
                            avatar = user.get("avatarLarger") or user.get("avatarMedium") or user.get("avatarThumb")
                            bio = user.get("signature") or bio
                            status = "LIVE"

                if status == "UNKNOWN" and not _is_challenge_or_login(html, str(r.url)) and r.status_code == 200:
                    if f"@{username.lower()}" in html.lower():
                        status = "LIVE"
    except Exception:
        pass
    return {"status": status, "avatar": avatar, "cover": None, "bio": bio}


async def fetch_facebook_profile(uid: str) -> dict:
    uid = uid.strip()
    avatar, bio = None, ""
    die_signals = 0
    live_signals = 0
    try:
        async with httpx.AsyncClient(timeout=14, follow_redirects=True, headers=HEADERS) as client:
            for pic_url in (
                f"https://graph.facebook.com/{uid}/picture?type=large&redirect=false",
                f"https://graph.facebook.com/{uid}/picture?width=720&height=720&redirect=false",
            ):
                try:
                    rp = await client.get(_relay_wrap(pic_url))
                    if rp.status_code == 200:
                        payload = rp.json().get("data", {})
                        url = payload.get("url")
                        if url and not payload.get("is_silhouette"):
                            avatar = url
                            live_signals += 1
                            break
                except Exception:
                    pass

            for base in (f"https://mbasic.facebook.com/{uid}", f"https://www.facebook.com/{uid}"):
                r = await client.get(_relay_wrap(base))
                if r.status_code == 404:
                    die_signals += 1
                    continue
                if r.status_code in (403, 429) or _is_challenge_or_login(r.text, str(r.url)):
                    continue
                if "This content isn't available" in r.text or "Trang này không khả dụng" in r.text:
                    die_signals += 1
                    continue
                if not bio:
                    m_desc = re.search(r'<meta name="description" content="([^"]*)"', r.text)
                    if m_desc and m_desc.group(1).strip():
                        bio = m_desc.group(1).strip()
                        live_signals += 1
                if not avatar:
                    m_av = re.search(r'https://scontent[^"\'\\s]+', r.text)
                    if m_av:
                        avatar = m_av.group(0).replace("&amp;", "&")
                if "content_owner_id_new" in r.text or "profile_id" in r.text:
                    live_signals += 1
                if live_signals > 0:
                    break

        if live_signals > 0:
            return {"status": "LIVE", "avatar": avatar, "cover": None, "bio": bio}
        if die_signals >= 2:
            return {"status": "DIE", "avatar": None, "cover": None, "bio": ""}
        return {"status": "UNKNOWN", "avatar": avatar, "cover": None, "bio": bio}
    except Exception:
        return {"status": "UNKNOWN", "avatar": None, "cover": None, "bio": ""}


async def check_target(platform: str, uid: str) -> dict:
    return await fetch_tiktok_profile(uid) if platform == "TIKTOK" else await fetch_facebook_profile(uid)


def resolve_status_safe(old_status: str, old_streak: int, new_status: str, is_new_record: bool = False) -> tuple[str, int]:
    if new_status == "LIVE":
        return "LIVE", 0
    if new_status == "UNKNOWN":
        return ("UNKNOWN" if is_new_record else old_status), old_streak
    streak = old_streak + 1
    if is_new_record or streak >= 2:
        return "DIE", streak
    return old_status, streak


def db_add_watch_if_new(chat_id: int, platform: str, uid: str, note: str, dur_raw: str | None, info: dict) -> tuple[bool, tuple]:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    existing = cur.execute(
        "SELECT * FROM watches WHERE chat_id=? AND platform=? AND uid=?",
        (chat_id, platform, uid),
    ).fetchone()
    if existing:
        conn.close()
        return False, existing

    dur_label, exp_iso = parse_duration(dur_raw)
    created = now_str()
    final_st, streak = resolve_status_safe("UNKNOWN", 0, info["status"], is_new_record=True)
    cur.execute(
        """
        INSERT INTO watches (chat_id, platform, uid, note, status, avatar_url, cover_url, bio, expires_at, created_at, last_checked, fail_streak)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (chat_id, platform, uid, note, final_st, info["avatar"], None, info["bio"], exp_iso, created, created, streak),
    )
    wid = cur.lastrowid
    conn.commit()
    row = cur.execute("SELECT * FROM watches WHERE id = ?", (wid,)).fetchone()
    conn.close()
    log_history(wid, f"Thêm ({final_st}, hạn: {dur_label})")
    return True, row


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


def format_card_md2(row: tuple, spoiler_uid: bool = False) -> str:
    wid, _, platform, uid, note, status, _, _, _, bio, exp_iso, created, checked, _ = row
    badge = "🟢 LIVE" if status == "LIVE" else ("🔴 DIE" if status == "DIE" else "⚪ CHƯA RÕ")
    exp_txt = "Vĩnh viễn" if not exp_iso else datetime.fromisoformat(exp_iso).strftime("%d/%m/%Y %H:%M")
    link = f"https://www.tiktok.com/@{uid}" if platform == "TIKTOK" else f"https://www.facebook.com/{uid}"
    uid_part = f"||{esc_md2(uid)}||" if spoiler_uid else f"`{esc_md2(uid)}`"
    return (
        f"🆔 ID: `\\#{wid}` \\| {uid_part} \\- [{esc_md2(platform)}]({link})\n"
        f"📌 Trạng thái: {esc_md2(badge)}\n"
        f"📝 Ghi chú: {esc_md2(note or '-')}\n"
        f"🧬 Tiểu sử: {esc_md2(bio or '-')}\n"
        f"⏳ Hạn: {esc_md2(exp_txt)}\n" 
        f"📅 {esc_md2(created)}\n"
        f"⏱ Check: {esc_md2(checked or '-')}"
    )


async def send_avatar_safe(bot, chat_id: int, avatar: str | bytes | None, caption_md2: str, spoiler: bool = False, reply_markup=None):
    payload = avatar
    if isinstance(avatar, str) and avatar.startswith("http"):
        dl_headers = dict(HEADERS)
        dl_headers["Referer"] = "https://www.tiktok.com/" if "tiktok" in avatar else "https://www.facebook.com/"
        try:
            async with httpx.AsyncClient(timeout=12, follow_redirects=True, headers=dl_headers) as client:
                r = await client.get(_relay_wrap(avatar))
                if r.status_code == 200 and len(r.content) > 200:
                    payload = r.content
        except Exception:
            payload = avatar

    if payload:
        try:
            await bot.send_photo(
                chat_id=chat_id,
                photo=payload,
                caption=caption_md2,
                parse_mode=ParseMode.MARKDOWN_V2,
                has_spoiler=spoiler,
                reply_markup=reply_markup,
            )
            return
        except Exception:
            pass

    await bot.send_message(
        chat_id=chat_id,
        text=caption_md2,
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=reply_markup,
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

    asyncio.create_task(_cleanup())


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

    asyncio.create_task(_auto_del())


async def bot_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    msg = update.effective_message
    if not chat:
        return

    caption = (
        "🟣 *🌸MNgoc Check UID🇻🇳* 🟢🔴\n"
        "`📌ZALO📲👇:`\n"
        "• `0️⃣3️⃣4️⃣6️⃣9️⃣9️⃣1️⃣8️⃣6️⃣0️⃣`\n"
        "• `/addtik uid | ghi chú | 1h\\.\\.30d|vĩnh viễn`\n"
        "• `/addfb uid | ghi chú | 1h\\.\\.30d|vĩnh viễn`\n"
        "• `/list`\n"
        "• `/stats`\n"
        "• `/checkall`\n"
        "• `/pause <ID>`\n"
        "• `/resume <ID>`\n"
        "• `/del <ID>`\n"
        "• `/history <ID>`"
    )

    sent = False
    if START_IMAGE_PATH and os.path.exists(START_IMAGE_PATH):
        try:
            with open(START_IMAGE_PATH, "rb") as f:
                await chat.send_photo(
                    photo=f.read(),
                    caption=caption,
                    parse_mode=ParseMode.MARKDOWN_V2,
                    reply_markup=main_menu_kb(),
                )
            sent = True
        except Exception as e:
            print(f"[START PHOTO ERR] {e}")

    if not sent:
        try:
            await chat.send_message(
                text=caption,
                parse_mode=ParseMode.MARKDOWN_V2,
                reply_markup=main_menu_kb(),
            )
        except Exception:
            plain = caption.replace("\\.", ".").replace("*", "").replace("`", "")
            await chat.send_message(text=plain, reply_markup=main_menu_kb())

    if msg and ENABLE_TELE_SAND_GIF:
        async def _del_after_menu():
            await asyncio.sleep(1.5)
            try:
                await msg.delete()
            except Exception:
                pass

        asyncio.create_task(_del_after_menu())


async def bot_add_common(update: Update, context: ContextTypes.DEFAULT_TYPE, platform: str):
    raw = update.message.text.partition(" ")[2].strip()
    ok, err, uid, note, dur_raw = validate_add_payload(raw)
    if not ok:
        await tele_syntax_error_autodel(update, context, err)
        return
    await tele_sand_dissolve_delete(update, context)
    info = await check_target(platform, uid)
    is_new, row = db_add_watch_if_new(update.effective_chat.id, platform, uid, note, dur_raw, info)
    if not is_new:
        wid, _, _, _, _, st, _, av, _, _, _, _, _, _ = row
        msg = f"⚠️ *UID đã tồn tại* trong danh sách: ID `\\#{wid}` \\| ||{esc_md2(uid)}|| \\| {esc_md2(st)}"
        await send_avatar_safe(update.get_bot(), update.effective_chat.id, av, msg, spoiler=(st == "DIE"))
        return
    is_die = row[5] == "DIE"
    await send_avatar_safe(
        update.get_bot(),
        update.effective_chat.id,
        info["avatar"] or row[7],
        format_card_md2(row, spoiler_uid=is_die),
        spoiler=is_die,
    )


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
    await update.effective_chat.send_message(f"🗑 Đã xoá `{target}`." if n else f"Không tìm thấy `{target}`.", parse_mode="Markdown")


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
        f"{'⏸' if p else ('🟢' if s=='LIVE' else ('🔴' if s=='DIE' else '⚪'))} `#{i}` {plat} `{u}` — {n or '-'}"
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
        f"📊 *THỐNG KÊ MNgocMMO*\n• Tổng: *{total}*\n• LIVE: *{live}*\n• DIE: *{die}*\n• Tạm dừng: *{paused}*",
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
    await update.effective_chat.send_message(
        f"🕒 *LỊCH SỬ #{wid}*\n" + "\n".join(f"• `{t}` — {ev}" for ev, t in rows),
        parse_mode="Markdown",
    )


async def run_check_all(chat_id: int, bot) -> str:
    cleanup_expired()
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT * FROM watches WHERE chat_id = ? ORDER BY id DESC", (chat_id,)).fetchall()
    conn.close()
    if not rows:
        return "Danh sách đang trống."
    lines = []
    for row in rows:
        wid, _, platform, uid, note, old_st, paused, old_av, _, _, _, _, _, streak = row
        if paused:
            lines.append(f"⏸ `#{wid}` {platform} `{uid}`")
            continue
        info = await check_target(platform, uid)
        final_st, new_streak = resolve_status_safe(old_st, streak, info["status"], is_new_record=False)
        keep_av = old_av if final_st == "DIE" else (info["avatar"] or old_av)
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            """
            UPDATE watches SET status=?, avatar_url=?, cover_url=NULL,
                bio=CASE WHEN ? != '' THEN ? ELSE bio END, last_checked=?, fail_streak=? WHERE id=?
            """,
            (final_st, keep_av, info["bio"], info["bio"], now_str(), new_streak, wid),
        )
        conn.commit()
        conn.close()
        if old_st in ("LIVE", "DIE") and final_st != old_st and final_st in ("LIVE", "DIE"):
            ev = "🟢 LIVE BACK" if final_st == "LIVE" else "🔴 DIE"
            log_history(wid, ev)
            alert = (
                f"🚨 *\\#{wid}* {esc_md2(platform)} ||{esc_md2(uid)}||: "
                f"{esc_md2(old_st)} ➡️ *{esc_md2(final_st)}*"
            )
            await send_avatar_safe(bot, chat_id, keep_av, alert, spoiler=(final_st == "DIE"))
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
    cid = q.message.chat_id
    if q.data == "checkall":
        m = await q.message.reply_text("⏳ Đang check toàn bộ...")
        rep = await run_check_all(cid, context.bot)
        await m.edit_text(f"📋 *CHECK TOÀN BỘ*\n{rep[:3800]}", parse_mode="Markdown")
    elif q.data == "stats":
        conn = sqlite3.connect(DB_PATH)
        total = conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=?", (cid,)).fetchone()[0]
        live = conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=? AND status='LIVE'", (cid,)).fetchone()[0]
        die = conn.execute("SELECT COUNT(*) FROM watches WHERE chat_id=? AND status='DIE'", (cid,)).fetchone()[0]
        conn.close()
        await q.message.reply_text(f"📊 Tổng: *{total}* | 🟢 LIVE: *{live}* | 🔴 DIE: *{die}*", parse_mode="Markdown")
    elif q.data.startswith("menu:"):
        plat = q.data.split(":")[1]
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
        asyncio.create_task(bg_worker(a))

    app = Application.builder().token(BOT_TOKEN).post_init(_post_init).build()
    for cmd, fn in (
        ("start", bot_start),
        ("addtik", bot_addtik),
        ("addfb", bot_addfb),
        ("del", bot_del),
        ("pause", bot_pause),
        ("resume", bot_resume),
        ("list", bot_list),
        ("stats", bot_stats),
        ("history", bot_history),
        ("checkall", bot_checkall),
    ):
        app.add_handler(CommandHandler(cmd, fn))
    app.add_handler(CallbackQueryHandler(bot_callback))
    app.add_handler(MessageHandler(filters.COMMAND, bot_unknown_cmd))
    app.run_polling(stop_signals=None)


def run_cmd_loop():
    if os.name == "nt":
        os.system("")
    init_db()
    cleanup_expired()
    local_chat_id = 0
    print_banner("CMD + BOT SYNC")
    last_output = ""
    while True:
        sys.stdout.write(f"\033[{len(BANNER_ART) + 4};1H\033[J")
        if last_output:
            print(last_output)
        print(f"  {P_NEON}[1]{RESET} Add UID  {P_NEON}[2]{RESET} Delete  {P_NEON}[3]{RESET} Check all  {P_NEON}[4]{RESET} List  {P_DEEP}[0] Exit{RESET}")
        try:
            choice = input(f"{P_NEON}MNgocMMO>{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if choice == "0":
            break
        if choice == "1":
            raw = input(f"{P_LITE}Nhập UID|note|dur: {RESET}").strip()
            parts = [p.strip() for p in raw.split("|")]
            plat, uid = detect_platform_and_uid(parts[0])
            plat = plat or ("TIKTOK" if raw.startswith("@") else "FACEBOOK")
            note = parts[1] if len(parts) > 1 else ""
            dur = parts[2] if len(parts) > 2 and parts[2] else "vĩnh viễn"
            loop = asyncio.new_event_loop()
            info = loop.run_until_complete(check_target(plat, uid))
            loop.close()
            is_new, row = db_add_watch_if_new(local_chat_id, plat, uid, note, dur, info)
            last_output = (
                f"  [!] UID đã tồn tại: #{row[0]} ({row[5]})"
                if not is_new
                else f"  [OK] Added #{row[0]} | {plat} | {row[3]} | {row[5]}"
            )
        elif choice == "2":
            target = input(f"{P_LITE}ID hoặc UID cần xoá: {RESET}").strip()
            n = db_delete_watch(local_chat_id, target)
            last_output = f"  Đã xoá {n} mục."
        elif choice == "3":
            conn = sqlite3.connect(DB_PATH)
            rows = conn.execute("SELECT * FROM watches ORDER BY id DESC").fetchall()
            conn.close()
            loop = asyncio.new_event_loop()
            out = []
            for row in rows:
                wid, _, plat, uid, note, old_st, paused, old_av, _, _, _, _, _, streak = row
                if paused:
                    out.append(f"  PAUSE #{wid} {uid}")
                    continue
                info = loop.run_until_complete(check_target(plat, uid))
                st, sc = resolve_status_safe(old_st, streak, info["status"], False)
                keep_av = old_av if st == "DIE" else (info["avatar"] or old_av)
                conn = sqlite3.connect(DB_PATH)
                conn.execute("UPDATE watches SET status=?, avatar_url=?, fail_streak=?, last_checked=? WHERE id=?", (st, keep_av, sc, now_str(), wid))
                conn.commit()
                conn.close()
                out.append(f"  {st} #{wid} {plat} {uid}")
            loop.close()
            last_output = "\n".join(out) or "  Trống."
        elif choice == "4":
            conn = sqlite3.connect(DB_PATH)
            rows = conn.execute("SELECT id, platform, uid, status FROM watches ORDER BY id DESC LIMIT 20").fetchall()
            conn.close()
            last_output = "\n".join(f"  #{i} {p} {u} [{s}]" for i, p, u, s in rows) or "  Trống."


def print_banner(note: str):
    sys.stdout.write("\033[2J\033[H")
    for i, line in enumerate(BANNER_ART):
        print(f"{P_NEON if i % 2 == 0 else P_LITE}{line}{RESET}")
    print(f"{P_DEEP}{'━' * 84}{RESET}\n  {note}\n{P_DEEP}{'━' * 84}{RESET}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["auto", "both", "cmd", "bot"], default="auto")
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--make-gif", action="store_true")
    args = parser.parse_args()
    if args.make_gif:
        ensure_sand_gif()
        return
    mode = args.mode
    if mode == "auto":
        mode = "bot" if (os.environ.get("RENDER") or not sys.stdin.isatty()) else "both"
    if mode == "bot":
        run_bot_thread(with_web=bool(args.web or os.environ.get("RENDER")))
    elif mode == "cmd":
        if args.web:
            start_web_server()
        run_cmd_loop()
    else:
        if args.web:
            start_web_server()
        threading.Thread(target=run_bot_thread, kwargs={"with_web": False}, daemon=True).start()
        run_cmd_loop()


if __name__ == "__main__":
    main()
