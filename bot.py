import os
import re
import json
import shutil
import sqlite3
import logging
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Optional, Tuple, Dict, Set

from dotenv import load_dotenv
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Chat,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    ConversationHandler,
    filters,
)

# -----------------------------
# Config
# -----------------------------
load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS_RAW = os.getenv("ADMIN_IDS", "").strip()
ADMIN_IDS = set()
if ADMIN_IDS_RAW:
    for x in ADMIN_IDS_RAW.split(","):
        x = x.strip()
        if x.isdigit():
            ADMIN_IDS.add(int(x))

DB_PATH = "bot_data.db"
TZ = ZoneInfo("Asia/Yangon")

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("church-community-bot")

# -----------------------------
# Helpers: DB
# -----------------------------
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with get_conn() as conn:
        cur = conn.cursor()

        cur.execute("""
        CREATE TABLE IF NOT EXISTS kv (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phone TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS verses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vtype TEXT NOT NULL,   -- morning/night/any
            text TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS quizzes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question TEXT NOT NULL,
            a TEXT NOT NULL,
            b TEXT NOT NULL,
            c TEXT NOT NULL,
            d TEXT NOT NULL,
            answer TEXT NOT NULL,  -- A/B/C/D
            explanation TEXT DEFAULT ''
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS scores (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            name TEXT,
            score INTEGER NOT NULL DEFAULT 0
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS pray_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT,
            name TEXT,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            chat_id INTEGER NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT,
            name TEXT,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            chat_id INTEGER NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            name TEXT,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS chats (
            chat_id INTEGER PRIMARY KEY,
            type TEXT NOT NULL,
            title TEXT,
            username TEXT,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            chat_id INTEGER PRIMARY KEY,
            quiz_every INTEGER NOT NULL DEFAULT 0,
            msg_count INTEGER NOT NULL DEFAULT 0
        )
        """)

        # defaults
        cur.execute("INSERT OR IGNORE INTO kv(key,value) VALUES(?,?)", ("about_text", "မထည့်ရသေးပါ။ /edabout ဖြင့် admin မှ ထည့်ပါ။"))
        cur.execute("INSERT OR IGNORE INTO kv(key,value) VALUES(?,?)", ("events_text", "မထည့်ရသေးပါ။ /edevents ဖြင့် admin မှ ထည့်ပါ။"))
        cur.execute("INSERT OR IGNORE INTO kv(key,value) VALUES(?,?)", ("birthday_text", "မထည့်ရသေးပါ။ /edbirthday ဖြင့် admin မှ ထည့်ပါ။"))

        conn.commit()

def kv_get(key: str) -> str:
    with get_conn() as conn:
        cur = conn.execute("SELECT value FROM kv WHERE key=?", (key,))
        row = cur.fetchone()
        return row["value"] if row else ""

def kv_set(key: str, value: str):
    with get_conn() as conn:
        conn.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        conn.commit()

def upsert_user(u) -> None:
    now = datetime.now(TZ).isoformat(timespec="seconds")
    user_id = u.id
    username = u.username or ""
    name = (u.full_name or "").strip()
    with get_conn() as conn:
        cur = conn.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,))
        if cur.fetchone():
            conn.execute(
                "UPDATE users SET username=?, name=?, last_seen=? WHERE user_id=?",
                (username, name, now, user_id),
            )
        else:
            conn.execute(
                "INSERT INTO users(user_id, username, name, first_seen, last_seen) VALUES(?,?,?,?,?)",
                (user_id, username, name, now, now),
            )
        conn.commit()

def upsert_chat(chat: Chat) -> None:
    now = datetime.now(TZ).isoformat(timespec="seconds")
    chat_id = chat.id
    ctype = chat.type
    title = getattr(chat, "title", "") or ""
    username = getattr(chat, "username", "") or ""
    with get_conn() as conn:
        cur = conn.execute("SELECT chat_id FROM chats WHERE chat_id=?", (chat_id,))
        if cur.fetchone():
            conn.execute(
                "UPDATE chats SET type=?, title=?, username=?, last_seen=? WHERE chat_id=?",
                (ctype, title, username, now, chat_id),
            )
        else:
            conn.execute(
                "INSERT INTO chats(chat_id, type, title, username, first_seen, last_seen) VALUES(?,?,?,?,?,?)",
                (chat_id, ctype, title, username, now, now),
            )
        conn.commit()

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

def ensure_settings(chat_id: int):
    with get_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO settings(chat_id, quiz_every, msg_count) VALUES(?,?,?)", (chat_id, 0, 0))
        conn.commit()

def set_quiz_every(chat_id: int, n: int):
    ensure_settings(chat_id)
    with get_conn() as conn:
        conn.execute("UPDATE settings SET quiz_every=? WHERE chat_id=?", (n, chat_id))
        conn.commit()

def get_settings(chat_id: int) -> Tuple[int, int]:
    ensure_settings(chat_id)
    with get_conn() as conn:
        row = conn.execute("SELECT quiz_every, msg_count FROM settings WHERE chat_id=?", (chat_id,)).fetchone()
        return int(row["quiz_every"]), int(row["msg_count"])

def set_msg_count(chat_id: int, count: int):
    ensure_settings(chat_id)
    with get_conn() as conn:
        conn.execute("UPDATE settings SET msg_count=? WHERE chat_id=?", (count, chat_id))
        conn.commit()

def increment_score(user_id: int, username: str, name: str, delta: int = 1):
    with get_conn() as conn:
        row = conn.execute("SELECT score FROM scores WHERE user_id=?", (user_id,)).fetchone()
        if row:
            conn.execute("UPDATE scores SET score=score+?, username=?, name=? WHERE user_id=?", (delta, username, name, user_id))
        else:
            conn.execute("INSERT INTO scores(user_id, username, name, score) VALUES(?,?,?,?)", (user_id, username, name, delta))
        conn.commit()

# -----------------------------
# Quiz runtime state (in-memory)
# -----------------------------
@dataclass
class ActiveQuiz:
    quiz_id: int
    correct: str
    answered: Set[int]

# key: (chat_id, message_id) -> ActiveQuiz
ACTIVE_QUIZZES: Dict[Tuple[int, int], ActiveQuiz] = {}

# -----------------------------
# Conversation States
# -----------------------------
(
    ST_EDABOUT,
    ST_EDEVENTS,
    ST_EDBIRTHDAY,
    ST_EDCONTACT,
    ST_EDVERSE_TYPE,
    ST_EDVERSE_TEXT,
    ST_EDQUIZ,
    ST_BROADCAST,
    ST_PRAY,
    ST_REPORT,
    ST_RESTORE,
    ST_ALLCLEAR,
) = range(12)

# -----------------------------
# Text blocks
# -----------------------------
USER_COMMANDS_TEXT = (
    "👋 *Church Community Bot မှ ကြိုဆိုပါတယ်*\n\n"
    "*User Commands*\n"
    "• /about - အသင်းတော်/လူငယ်အဖွဲ့ သမိုင်း & ရည်ရွယ်ချက်\n"
    "• /contact - တာဝန်ခံလူငယ်ခေါင်းဆောင် ဖုန်းနံပါတ်များ\n"
    "• /verse - ယနေ့ဖတ်ရန် ကျမ်းချက် (မနက်/ည auto)\n"
    "• /events - လာမည့် အစီအစဉ်များ\n"
    "• /birthday - ယခုလ မွေးနေ့စာရင်း\n"
    "• /pray <text> - ဆုတောင်းခံချက် ပေးပို့ရန်\n"
    "• /quiz - Quiz တင်ရန် (Random)\n"
    "• /Tops - Quiz Ranking (Top scores)\n"
    "• /report - အကြောင်းအရာ တင်ပြရန်\n\n"
    "_Create by : PINLON-YOUTH_"
)

ADMIN_COMMANDS_TEXT = (
    "🛠 *Admin Commands*\n\n"
    "• /edit - Admin commands list\n"
    "• /edabout - About ထည့်/ပြင်\n"
    "• /edcontact - Contact (အမည်-ဖုန်း) ထည့်/ပြင်\n"
    "• /edverse - Verse ထည့်\n"
    "• /edevents - Events ထည့်/ပြင်\n"
    "• /edbirthday - Birthday list ထည့်/ပြင်\n"
    "• /edquiz - Quiz ထည့်\n"
    "• /broadcast - Groups များထံ သတင်းစကားပို့ (text/photo)\n"
    "• /stats - Users & Groups list\n"
    "• /praylist - ဆုတောင်းခံချက်စာရင်း (username ပါ)\n"
    "• /backup - Database backup\n"
    "• /restore - Backup file ဖြင့် restore\n"
    "• /allclear - Data အားလုံးဖျက် (Confirm လို)\n"
)

# -----------------------------
# Utilities
# -----------------------------
def must_admin(update: Update) -> bool:
    uid = update.effective_user.id if update.effective_user else 0
    return is_admin(uid)

async def deny_if_not_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not must_admin(update):
        await update.effective_message.reply_text("❌ ဒီ command ကို Admin သာ သုံးနိုင်ပါတယ်။")
        return True
    return False

def format_contacts(rows):
    if not rows:
        return "မထည့်ရသေးပါ။ /edcontact ဖြင့် admin မှ ထည့်ပါ။"
    lines = []
    for i, r in enumerate(rows, 1):
        lines.append(f"{i}. *{escape_md(r['name'])}* - `{r['phone']}`")
    return "\n".join(lines)

def escape_md(text: str) -> str:
    # MarkdownV2 not used; using Markdown (legacy) so keep light escape
    return text.replace("*", "\\*").replace("_", "\\_").replace("`", "\\`")

def parse_contacts(text: str):
    """
    Accept:
      Name - Phone
      Name: Phone
    Multi-lines.
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    out = []
    for ln in lines:
        m = re.split(r"\s*[-:]\s*", ln, maxsplit=1)
        if len(m) != 2 or not m[0].strip() or not m[1].strip():
            continue
        out.append((m[0].strip(), m[1].strip()))
    return out

def choose_verse_type_by_time() -> str:
    now = datetime.now(TZ)
    h = now.hour
    # Simple rule:
    # 05:00-11:59 => morning, 18:00-23:59 => night, else any
    if 5 <= h <= 11:
        return "morning"
    if 18 <= h <= 23:
        return "night"
    return "any"

def get_random_verse(vtype: str) -> Optional[sqlite3.Row]:
    with get_conn() as conn:
        # Prefer matching type; fallback to any
        row = conn.execute(
            "SELECT * FROM verses WHERE vtype=? ORDER BY RANDOM() LIMIT 1",
            (vtype,),
        ).fetchone()
        if row:
            return row
        return conn.execute(
            "SELECT * FROM verses ORDER BY RANDOM() LIMIT 1"
        ).fetchone()

def get_random_quiz() -> Optional[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM quizzes ORDER BY RANDOM() LIMIT 1").fetchone()

async def send_quiz(update: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    quiz = get_random_quiz()
    if not quiz:
        await context.bot.send_message(chat_id=chat_id, text="Quiz မရှိသေးပါ။ Admin မှ /edquiz ဖြင့် ထည့်ပါ။")
        return

    qid = int(quiz["id"])
    question = quiz["question"]
    a, b, c, d = quiz["a"], quiz["b"], quiz["c"], quiz["d"]
    correct = (quiz["answer"] or "").strip().upper()

    text = (
        "🧠 *Quiz Time*\n\n"
        f"*Q:* {escape_md(question)}\n\n"
        f"A) {escape_md(a)}\n"
        f"B) {escape_md(b)}\n"
        f"C) {escape_md(c)}\n"
        f"D) {escape_md(d)}\n\n"
        "အဖြေကို အောက်က button နဲ့ရွေးပါ။"
    )

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("A", callback_data=f"quiz|{qid}|A"),
            InlineKeyboardButton("B", callback_data=f"quiz|{qid}|B"),
            InlineKeyboardButton("C", callback_data=f"quiz|{qid}|C"),
            InlineKeyboardButton("D", callback_data=f"quiz|{qid}|D"),
        ]
    ])
    msg = await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
    ACTIVE_QUIZZES[(chat_id, msg.message_id)] = ActiveQuiz(quiz_id=qid, correct=correct, answered=set())

def admin_ids_text() -> str:
    if not ADMIN_IDS:
        return "⚠️ ADMIN_IDS မသတ်မှတ်ရသေးပါ (.env ထဲမှာ ထည့်ပါ)"
    return ", ".join(str(x) for x in sorted(ADMIN_IDS))

# -----------------------------
# Handlers: start/edit/about/contact/verse/events/birthday
# -----------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)
    await update.effective_message.reply_text(USER_COMMANDS_TEXT, parse_mode=ParseMode.MARKDOWN)

async def edit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return
    await update.effective_message.reply_text(
        ADMIN_COMMANDS_TEXT + f"\n\nAdmin IDs: `{admin_ids_text()}`",
        parse_mode=ParseMode.MARKDOWN
    )

async def about(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)
    txt = kv_get("about_text")
    await update.effective_message.reply_text(txt)

async def events(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)
    txt = kv_get("events_text")
    await update.effective_message.reply_text(txt)

async def birthday(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)
    txt = kv_get("birthday_text")
    await update.effective_message.reply_text(txt)

async def contact(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)
    with get_conn() as conn:
        rows = conn.execute("SELECT name, phone FROM contacts ORDER BY id ASC").fetchall()
    await update.effective_message.reply_text(
        "📞 *Contact*\n\n" + format_contacts(rows),
        parse_mode=ParseMode.MARKDOWN
    )

async def verse(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)
    vtype = choose_verse_type_by_time()
    row = get_random_verse(vtype)
    if not row:
        await update.effective_message.reply_text("Verse မရှိသေးပါ။ Admin မှ /edverse ဖြင့် ထည့်ပါ။")
        return
    title = "🌅 Morning Verse" if vtype == "morning" else ("🌙 Night Verse" if vtype == "night" else "📖 Verse")
    await update.effective_message.reply_text(f"{title}\n\n{row['text']}")

# -----------------------------
# Handlers: pray/praylist/report
# -----------------------------
async def pray_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)

    text = " ".join(context.args).strip()
    if text:
        await save_pray_request(update, context, text)
        return

    await update.effective_message.reply_text("🙏 ဆုတောင်းခံချက်ကို message အဖြစ်ပို့ပေးပါ။")
    return ST_PRAY

async def pray_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.effective_message.text or "").strip()
    if not text:
        await update.effective_message.reply_text("စာသားမတွေ့ပါ။ ထပ်ပို့ပေးပါ။")
        return ST_PRAY
    await save_pray_request(update, context, text)
    return ConversationHandler.END

async def save_pray_request(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    u = update.effective_user
    chat = update.effective_chat
    now = datetime.now(TZ).isoformat(timespec="seconds")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO pray_requests(user_id, username, name, text, created_at, chat_id) VALUES(?,?,?,?,?,?)",
            (u.id, u.username or "", u.full_name or "", text, now, chat.id),
        )
        conn.commit()
    await update.effective_message.reply_text("✅ ဆုတောင်းခံချက်ကို လက်ခံပြီးပါပြီ။")

async def praylist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT username, name, text, created_at FROM pray_requests ORDER BY id DESC LIMIT 30"
        ).fetchall()

    if not rows:
        await update.effective_message.reply_text("Pray list မရှိသေးပါ။")
        return

    lines = ["📌 *Pray Requests (Latest 30)*\n"]
    for r in rows:
        uname = r["username"] or ""
        name = r["name"] or ""
        who = f"@{uname}" if uname else name
        lines.append(f"• *{escape_md(who)}* — {escape_md(r['text'])}\n  _{r['created_at']}_")
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)

    text = " ".join(context.args).strip()
    if text:
        await save_report(update, context, text)
        return

    await update.effective_message.reply_text("📝 Report အကြောင်းအရာကို message အဖြစ်ပို့ပေးပါ။")
    return ST_REPORT

async def report_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.effective_message.text or "").strip()
    if not text:
        await update.effective_message.reply_text("စာသားမတွေ့ပါ။ ထပ်ပို့ပေးပါ။")
        return ST_REPORT
    await save_report(update, context, text)
    return ConversationHandler.END

async def save_report(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    u = update.effective_user
    chat = update.effective_chat
    now = datetime.now(TZ).isoformat(timespec="seconds")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO reports(user_id, username, name, text, created_at, chat_id) VALUES(?,?,?,?,?,?)",
            (u.id, u.username or "", u.full_name or "", text, now, chat.id),
        )
        conn.commit()

    await update.effective_message.reply_text("✅ Report ကို လက်ခံပြီး Admin ထံ ပို့ပြီးပါပြီ။")

    # push to admins
    for aid in ADMIN_IDS:
        try:
            who = f"@{u.username}" if u.username else (u.full_name or str(u.id))
            msg = (
                "🚨 *New Report*\n\n"
                f"*From:* {escape_md(who)} (`{u.id}`)\n"
                f"*Chat:* `{chat.id}`\n"
                f"*Time:* _{now}_\n\n"
                f"{escape_md(text)}"
            )
            await context.bot.send_message(aid, msg, parse_mode=ParseMode.MARKDOWN)
        except Exception as e:
            logger.warning(f"Failed to send report to admin {aid}: {e}")

# -----------------------------
# Handlers: quiz, Tops, set
# -----------------------------
async def quiz_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)
    await send_quiz(update, context, update.effective_chat.id)

async def tops(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT user_id, username, name, score FROM scores ORDER BY score DESC, user_id ASC LIMIT 10"
        ).fetchall()

    if not rows:
        await update.effective_message.reply_text("Ranking မရှိသေးပါ။ Quiz ဖြေပြီးမှ ပေါ်လာပါမယ်။")
        return

    lines = ["🏆 *Top Ranking*\n"]
    for i, r in enumerate(rows, 1):
        uname = r["username"] or ""
        name = r["name"] or ""
        who = f"@{uname}" if uname else name if name else str(r["user_id"])
        lines.append(f"{i}. *{escape_md(who)}* — `{r['score']}`")
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

async def set_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    upsert_user(update.effective_user)
    upsert_chat(update.effective_chat)

    # allow group admins or bot admins? Spec says "/set message ပို့တဲ့အရေအတွက်သတ်မှတ်"
    # We'll allow only bot admins to avoid abuse.
    if await deny_if_not_admin(update, context):
        return

    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text('အသုံးပြုရန်: /set 2  (ဥပမာ: group မှာ message 2ခါဆို quiz auto လာမယ်)')
        return

    n = int(context.args[0])
    if n < 0 or n > 200:
        await update.effective_message.reply_text("0 မှ 200 အတွင်းသာ ထည့်ပါ။ (0 = auto quiz ပိတ်)")
        return

    chat_id = update.effective_chat.id
    set_quiz_every(chat_id, n)
    set_msg_count(chat_id, 0)
    await update.effective_message.reply_text(f"✅ ဒီ chat အတွက် Auto-Quiz threshold ကို {n} သတ်မှတ်ပြီးပါပြီ။ (0 ဆို ပိတ်)")

async def quiz_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    await query.answer()

    data = query.data or ""
    parts = data.split("|")
    if len(parts) != 3 or parts[0] != "quiz":
        return

    quiz_id = int(parts[1])
    chosen = parts[2].strip().upper()
    chat_id = query.message.chat.id
    msg_id = query.message.message_id
    user = query.from_user

    key = (chat_id, msg_id)
    state = ACTIVE_QUIZZES.get(key)

    # If bot restarted or state missing: accept but no scoring certainty
    if not state or state.quiz_id != quiz_id:
        await query.answer("ဒီ Quiz state မတွေ့တော့ပါ။ နောက်တစ်ခု /quiz လုပ်ပါ။", show_alert=True)
        return

    if user.id in state.answered:
        await query.answer("တစ်ကြိမ်ပဲဖြေခွင့်ရှိပါတယ်။", show_alert=True)
        return

    state.answered.add(user.id)

    # Fetch explanation
    with get_conn() as conn:
        row = conn.execute("SELECT explanation, answer FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
    explanation = (row["explanation"] if row else "") or ""
    correct = state.correct

    if chosen == correct:
        increment_score(user.id, user.username or "", user.full_name or "", 1)
        msg = f"✅ မှန်ပါတယ်! (+1)\n" + (f"\n📌 {explanation}" if explanation.strip() else "")
        await query.answer("Correct! +1", show_alert=False)
        await query.message.reply_text(msg)
    else:
        msg = f"❌ မမှန်ပါ။ မှန်တဲ့အဖြေ: *{correct}*\n" + (f"\n📌 {escape_md(explanation)}" if explanation.strip() else "")
        await query.answer("Wrong!", show_alert=False)
        await query.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)

# -----------------------------
# Admin: edabout/edevents/edbirthday
# -----------------------------
async def edabout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return ConversationHandler.END
    await update.effective_message.reply_text("✍️ About text ကို တစ်ခါတည်း ပို့ပါ (message တစ်ခုထဲ)။")
    return ST_EDABOUT

async def edabout_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (update.effective_message.text or "").strip()
    if not txt:
        await update.effective_message.reply_text("စာသားမတွေ့ပါ။ ထပ်ပို့ပါ။")
        return ST_EDABOUT
    kv_set("about_text", txt)
    await update.effective_message.reply_text("✅ /about အတွက် သိမ်းပြီးပါပြီ။")
    return ConversationHandler.END

async def edevents(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return ConversationHandler.END
    await update.effective_message.reply_text("📅 Events text ကို ပို့ပါ (အကြောင်းအရာ/ရက်စွဲ/နေရာ စသည်)။")
    return ST_EDEVENTS

async def edevents_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (update.effective_message.text or "").strip()
    if not txt:
        await update.effective_message.reply_text("စာသားမတွေ့ပါ။ ထပ်ပို့ပါ။")
        return ST_EDEVENTS
    kv_set("events_text", txt)
    await update.effective_message.reply_text("✅ /events အတွက် သိမ်းပြီးပါပြီ။")
    return ConversationHandler.END

async def edbirthday(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return ConversationHandler.END
    await update.effective_message.reply_text("🎂 ယခုလ မွေးနေ့စာရင်းကို ပို့ပါ (list)။")
    return ST_EDBIRTHDAY

async def edbirthday_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (update.effective_message.text or "").strip()
    if not txt:
        await update.effective_message.reply_text("စာသားမတွေ့ပါ။ ထပ်ပို့ပါ။")
        return ST_EDBIRTHDAY
    kv_set("birthday_text", txt)
    await update.effective_message.reply_text("✅ /birthday အတွက် သိမ်းပြီးပါပြီ။")
    return ConversationHandler.END

# -----------------------------
# Admin: edcontact
# -----------------------------
async def edcontact(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return ConversationHandler.END

    msg = (
        "📞 Contact list ကို အောက်က format နဲ့ multiline ပို့ပါ:\n\n"
        "Mg Mg - 09xxxxxxx\n"
        "Ma Ma: 09yyyyyyy\n\n"
        "ပို့ပြီးရင် အရင် list အားလုံးကို replace လုပ်သွားပါမယ်။"
    )
    await update.effective_message.reply_text(msg)
    return ST_EDCONTACT

async def edcontact_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (update.effective_message.text or "").strip()
    items = parse_contacts(txt)
    if not items:
        await update.effective_message.reply_text("Format မမှန်ပါ။ Name - Phone နဲ့ multiline ပို့ပါ။")
        return ST_EDCONTACT

    with get_conn() as conn:
        conn.execute("DELETE FROM contacts")
        conn.executemany("INSERT INTO contacts(name, phone) VALUES(?,?)", items)
        conn.commit()

    await update.effective_message.reply_text(f"✅ Contacts {len(items)} ခု သိမ်းပြီးပါပြီ။")
    return ConversationHandler.END

# -----------------------------
# Admin: edverse
# -----------------------------
async def edverse(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return ConversationHandler.END

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Morning", callback_data="vtype|morning"),
            InlineKeyboardButton("Night", callback_data="vtype|night"),
            InlineKeyboardButton("Any", callback_data="vtype|any"),
        ]
    ])
    await update.effective_message.reply_text("Verse အမျိုးအစား ရွေးပါ:", reply_markup=kb)
    return ST_EDVERSE_TYPE

async def edverse_type_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data or ""
    parts = data.split("|")
    if len(parts) != 2 or parts[0] != "vtype":
        return ST_EDVERSE_TYPE

    vtype = parts[1].strip()
    context.user_data["edverse_vtype"] = vtype
    await q.message.reply_text(f"✍️ {vtype} verse text ကို ပို့ပါ:")
    return ST_EDVERSE_TEXT

async def edverse_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (update.effective_message.text or "").strip()
    vtype = context.user_data.get("edverse_vtype", "any")
    if not txt:
        await update.effective_message.reply_text("စာသားမတွေ့ပါ။ ထပ်ပို့ပါ။")
        return ST_EDVERSE_TEXT

    if vtype not in ("morning", "night", "any"):
        vtype = "any"

    with get_conn() as conn:
        conn.execute("INSERT INTO verses(vtype, text) VALUES(?,?)", (vtype, txt))
        conn.commit()

    await update.effective_message.reply_text("✅ Verse ထည့်ပြီးပါပြီ။ /verse နဲ့စမ်းနိုင်ပါတယ်။")
    return ConversationHandler.END

# -----------------------------
# Admin: edquiz
# -----------------------------
QUIZ_TEMPLATE = (
    "Quiz format (ဒီလိုပို့ပါ):\n\n"
    "QUESTION: (မေးခွန်း)\n"
    "A) ...\n"
    "B) ...\n"
    "C) ...\n"
    "D) ...\n"
    "ANSWER: A\n"
    "EXPLANATION: (optional)\n"
)

def parse_quiz_block(text: str):
    # Very tolerant parsing
    t = text.strip()

    q_match = re.search(r"QUESTION\s*:\s*(.+)", t, re.IGNORECASE)
    a_match = re.search(r"^A\)\s*(.+)$", t, re.IGNORECASE | re.MULTILINE)
    b_match = re.search(r"^B\)\s*(.+)$", t, re.IGNORECASE | re.MULTILINE)
    c_match = re.search(r"^C\)\s*(.+)$", t, re.IGNORECASE | re.MULTILINE)
    d_match = re.search(r"^D\)\s*(.+)$", t, re.IGNORECASE | re.MULTILINE)
    ans_match = re.search(r"ANSWER\s*:\s*([ABCD])", t, re.IGNORECASE)
    exp_match = re.search(r"EXPLANATION\s*:\s*(.+)", t, re.IGNORECASE | re.DOTALL)

    if not (q_match and a_match and b_match and c_match and d_match and ans_match):
        return None

    question = q_match.group(1).strip()
    a = a_match.group(1).strip()
    b = b_match.group(1).strip()
    c = c_match.group(1).strip()
    d = d_match.group(1).strip()
    answer = ans_match.group(1).strip().upper()
    explanation = exp_match.group(1).strip() if exp_match else ""

    return question, a, b, c, d, answer, explanation

async def edquiz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return ConversationHandler.END
    await update.effective_message.reply_text("🧠 Quiz ကို template အတိုင်း တစ်ခါတည်း ပို့ပါ:\n\n" + QUIZ_TEMPLATE)
    return ST_EDQUIZ

async def edquiz_save(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (update.effective_message.text or "").strip()
    parsed = parse_quiz_block(txt)
    if not parsed:
        await update.effective_message.reply_text("❌ Format မမှန်ပါ။ Template အတိုင်း ပြန်ပို့ပါ:\n\n" + QUIZ_TEMPLATE)
        return ST_EDQUIZ

    question, a, b, c, d, answer, explanation = parsed
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO quizzes(question,a,b,c,d,answer,explanation) VALUES(?,?,?,?,?,?,?)",
            (question, a, b, c, d, answer, explanation),
        )
        conn.commit()
    await update.effective_message.reply_text("✅ Quiz ထည့်ပြီးပါပြီ။ /quiz နဲ့စမ်းနိုင်ပါတယ်။")
    return ConversationHandler.END

# -----------------------------
# Admin: broadcast
# -----------------------------
async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return ConversationHandler.END
    await update.effective_message.reply_text(
        "📣 Broadcast လုပ်မယ့် message (text / photo+caption) ကို အခု ပို့ပါ။\n"
        "Bot ပါဝင်ထားတဲ့ group/supergroup အားလုံးကို ပို့သွားပါမယ်။"
    )
    return ST_BROADCAST

async def broadcast_send(update: Update, context: ContextTypes.DEFAULT_TYPE):
    src = update.effective_message
    with get_conn() as conn:
        groups = conn.execute(
            "SELECT chat_id, title FROM chats WHERE type IN ('group','supergroup')"
        ).fetchall()

    ok = 0
    fail = 0
    for g in groups:
        cid = int(g["chat_id"])
        try:
            await context.bot.copy_message(
                chat_id=cid,
                from_chat_id=src.chat_id,
                message_id=src.message_id,
            )
            ok += 1
        except Exception as e:
            fail += 1
            logger.warning(f"Broadcast failed to {cid}: {e}")

    await update.effective_message.reply_text(f"✅ Broadcast done.\nSuccess: {ok}\nFailed: {fail}")
    return ConversationHandler.END

# -----------------------------
# Admin: stats
# -----------------------------
async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return
    with get_conn() as conn:
        users_count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        chats_count = conn.execute("SELECT COUNT(*) AS c FROM chats").fetchone()["c"]
        groups = conn.execute(
            "SELECT chat_id, type, title FROM chats WHERE type IN ('group','supergroup') ORDER BY last_seen DESC LIMIT 50"
        ).fetchall()

    lines = [
        "📊 *Stats*",
        f"• Users: `{users_count}`",
        f"• Chats (all): `{chats_count}`",
        "",
        "*Groups (latest 50):*"
    ]
    if not groups:
        lines.append("_No groups tracked yet._")
    else:
        for g in groups:
            title = g["title"] or "(no title)"
            lines.append(f"• `{g['chat_id']}` — {escape_md(title)}")
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

# -----------------------------
# Admin: backup/restore/allclear
# -----------------------------
async def backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return
    ts = datetime.now(TZ).strftime("%Y%m%d_%H%M%S")
    backup_file = f"backup_{ts}.db"
    try:
        shutil.copyfile(DB_PATH, backup_file)
        await update.effective_message.reply_document(
            document=open(backup_file, "rb"),
            filename=backup_file,
            caption="✅ Backup file",
        )
    finally:
        try:
            if os.path.exists(backup_file):
                os.remove(backup_file)
        except:
            pass

async def restore(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return ConversationHandler.END
    await update.effective_message.reply_text("📥 Restore လုပ်ရန် backup `.db` file ကို ဒီ chat ထဲ ပို့ပါ။")
    return ST_RESTORE

async def restore_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.effective_message.document
    if not doc:
        await update.effective_message.reply_text("`.db` file မတွေ့ပါ။ Document အနေနဲ့ပို့ပါ။")
        return ST_RESTORE

    if not (doc.file_name or "").endswith(".db"):
        await update.effective_message.reply_text("`.db` file မဟုတ်ပါ။ မှန်ကန်တဲ့ backup db ပို့ပါ။")
        return ST_RESTORE

    # Download
    file = await doc.get_file()
    tmp_name = "restore_tmp.db"
    await file.download_to_drive(tmp_name)

    # Replace DB
    try:
        shutil.copyfile(tmp_name, DB_PATH)
        await update.effective_message.reply_text("✅ Restore ပြီးပါပြီ။")
    except Exception as e:
        await update.effective_message.reply_text(f"❌ Restore မအောင်မြင်ပါ: {e}")
    finally:
        try:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
        except:
            pass

    return ConversationHandler.END

async def allclear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_not_admin(update, context):
        return ConversationHandler.END
    await update.effective_message.reply_text(
        "⚠️ Data အားလုံးဖျက်မည်!\n"
        "အတည်ပြုရန် `YES` လို့ reply ပို့ပါ။ (မဟုတ်ရင် /cancel)\n",
        parse_mode=ParseMode.MARKDOWN
    )
    return ST_ALLCLEAR

async def allclear_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.effective_message.text or "").strip().upper()
    if text != "YES":
        await update.effective_message.reply_text("မအတည်ပြုပါ။ /allclear ကို ပြန်လုပ်နိုင်ပါတယ်။")
        return ConversationHandler.END

    with get_conn() as conn:
        # Keep kv defaults, but clear editable content & lists
        conn.execute("DELETE FROM contacts")
        conn.execute("DELETE FROM verses")
        conn.execute("DELETE FROM quizzes")
        conn.execute("DELETE FROM scores")
        conn.execute("DELETE FROM pray_requests")
        conn.execute("DELETE FROM reports")
        conn.execute("DELETE FROM users")
        conn.execute("DELETE FROM chats")
        conn.execute("DELETE FROM settings")

        # Reset kv
        conn.execute("UPDATE kv SET value=? WHERE key='about_text'", ("မထည့်ရသေးပါ။ /edabout ဖြင့် admin မှ ထည့်ပါ။",))
        conn.execute("UPDATE kv SET value=? WHERE key='events_text'", ("မထည့်ရသေးပါ။ /edevents ဖြင့် admin မှ ထည့်ပါ။",))
        conn.execute("UPDATE kv SET value=? WHERE key='birthday_text'", ("မထည့်ရသေးပါ။ /edbirthday ဖြင့် admin မှ ထည့်ပါ။",))
        conn.commit()

    ACTIVE_QUIZZES.clear()
    await update.effective_message.reply_text("✅ All data cleared.")
    return ConversationHandler.END

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text("Cancelled.")
    return ConversationHandler.END

# -----------------------------
# Auto: track messages + auto quiz by threshold
# -----------------------------
async def on_any_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Track users/chats always
    if update.effective_user:
        upsert_user(update.effective_user)
    if update.effective_chat:
        upsert_chat(update.effective_chat)

    chat = update.effective_chat
    if not chat:
        return

    # Only auto-quiz in group/supergroup
    if chat.type not in ("group", "supergroup"):
        return

    # ignore bot messages
    if update.effective_user and update.effective_user.is_bot:
        return

    quiz_every, msg_count = get_settings(chat.id)
    if quiz_every <= 0:
        return

    msg_count += 1
    if msg_count >= quiz_every:
        set_msg_count(chat.id, 0)
        await send_quiz(update, context, chat.id)
    else:
        set_msg_count(chat.id, msg_count)

# -----------------------------
# Main
# -----------------------------
def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN မရှိပါ။ .env ထဲမှာ BOT_TOKEN ထည့်ပါ။")

    init_db()
    app = Application.builder().token(TOKEN).build()

    # Public commands
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("about", about))
    app.add_handler(CommandHandler("contact", contact))
    app.add_handler(CommandHandler("verse", verse))
    app.add_handler(CommandHandler("events", events))
    app.add_handler(CommandHandler("birthday", birthday))
    app.add_handler(CommandHandler("quiz", quiz_cmd))
    app.add_handler(CommandHandler(["Tops", "tops"], tops))

    # Admin simple commands
    app.add_handler(CommandHandler("edit", edit))
    app.add_handler(CommandHandler("set", set_cmd))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("backup", backup))

    # Callback for quiz answers
    app.add_handler(CallbackQueryHandler(quiz_callback, pattern=r"^quiz\|"))

    # Conversations
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("edabout", edabout)],
        states={ST_EDABOUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, edabout_save)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("edevents", edevents)],
        states={ST_EDEVENTS: [MessageHandler(filters.TEXT & ~filters.COMMAND, edevents_save)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("edbirthday", edbirthday)],
        states={ST_EDBIRTHDAY: [MessageHandler(filters.TEXT & ~filters.COMMAND, edbirthday_save)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("edcontact", edcontact)],
        states={ST_EDCONTACT: [MessageHandler(filters.TEXT & ~filters.COMMAND, edcontact_save)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("edverse", edverse)],
        states={
            ST_EDVERSE_TYPE: [CallbackQueryHandler(edverse_type_callback, pattern=r"^vtype\|")],
            ST_EDVERSE_TEXT: [MessageHandler(filters.TEXT & ~filters.COMMAND, edverse_save)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("edquiz", edquiz)],
        states={ST_EDQUIZ: [MessageHandler(filters.TEXT & ~filters.COMMAND, edquiz_save)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("broadcast", broadcast)],
        states={ST_BROADCAST: [MessageHandler((filters.TEXT | filters.PHOTO) & ~filters.COMMAND, broadcast_send)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("pray", pray_cmd)],
        states={ST_PRAY: [MessageHandler(filters.TEXT & ~filters.COMMAND, pray_receive)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))
    app.add_handler(CommandHandler("praylist", praylist))

    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("report", report_cmd)],
        states={ST_REPORT: [MessageHandler(filters.TEXT & ~filters.COMMAND, report_receive)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("restore", restore)],
        states={ST_RESTORE: [MessageHandler(filters.Document.ALL & ~filters.COMMAND, restore_receive)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))

    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("allclear", allclear)],
        states={ST_ALLCLEAR: [MessageHandler(filters.TEXT & ~filters.COMMAND, allclear_confirm)]},
        fallbacks=[CommandHandler("cancel", cancel)],
    ))

    # Auto message counter + auto quiz (ignore commands)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_any_message))

    logger.info("Bot started...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
