import os
import re
import time
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests
import telebot
from telebot.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

# ===== কনফিগারেশন =====
BOT_TOKEN = "9003173248:AAH0UJgnGaNN8NjdljAhEuXDKWT_0SX09QA"
API_KEY = "MH909LQMW60"
BASE_URL = "https://api.2oo9.cloud/MXS47FLFX0U/tness/@public/api"

ADMIN_ID = 6558005466
REFER_REWARD = 0.10     # প্রতি সফল রেফারে 0.10 BDT
OTP_REWARD = 0.05       # প্রতি সফল OTP-তে 0.05 BDT (৫ পয়সা)
MIN_WITHDRAW = 50.00    # মিনিমাম উইথড্র ৫০ টাকা

BTN_NUMBER = "LIVE NUMBER"
BTN_TRAFFIC = "LIVE TRAFFIC"
BTN_INVITE = "INVITE FRIEND"
BTN_WALLET = "WALLET"
BTN_OTP = "LIVE OTP"
BTN_LEADERBOARD = "LEADERBOARD"
BTN_ADMIN = "ADMIN PANEL"

COUNTRY_SHORT_CODES = {
    "united kingdom": "UK",
    "uk": "UK",
    "bangladesh": "BD",
    "india": "IN",
    "united states": "US",
    "usa": "US",
    "chad": "TD",
    "nigeria": "NG",
    "kenya": "KE",
    "indonesia": "ID",
    "philippines": "PH",
    "vietnam": "VN",
    "pakistan": "PK",
    "egypt": "EG",
    "russia": "RU",
    "canada": "CA",
    "germany": "DE",
    "france": "FR",
    "brazil": "BR",
    "thailand": "TH",
    "malaysia": "MY",
}

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="Markdown")
HEADERS = {"mauthapi": API_KEY, "Content-Type": "application/json"}

# ===== SQLite ডাটাবেস সেটআপ =====
DB_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
DB_PATH = os.path.join(DB_DIR, "bot_data.db")
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    balance REAL DEFAULT 0.0,
    referred_by INTEGER,
    ref_count INTEGER DEFAULT 0,
    otp_count INTEGER DEFAULT 0
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS withdraws (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    amount REAL,
    method_info TEXT,
    status TEXT DEFAULT 'pending'
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS ranges_list (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rid TEXT UNIQUE,
    country_name TEXT,
    short_code TEXT,
    service_tag TEXT DEFAULT 'Facebook'
)
""")

cursor.execute("PRAGMA table_info(ranges_list)")
existing_cols = [col[1] for col in cursor.fetchall()]
if "service_tag" not in existing_cols:
    cursor.execute("ALTER TABLE ranges_list ADD COLUMN service_tag TEXT DEFAULT 'Facebook'")

cursor.execute("""
CREATE TABLE IF NOT EXISTS allocated_numbers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    full_number TEXT,
    clean_number TEXT,
    rid TEXT,
    service_tag TEXT DEFAULT 'Facebook',
    created_at INTEGER
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS claimed_otps (
    otp_key TEXT PRIMARY KEY,
    claimed_by INTEGER
)
""")

cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('withdraw_enabled', '1')")
cursor.execute(
    "INSERT OR IGNORE INTO ranges_list (rid, country_name, short_code, service_tag) VALUES (?, ?, ?, ?)",
    ("2359", "Chad", "TD", "Facebook"),
)
conn.commit()

user_states = {}


def digits_only(val: str) -> str:
    return re.sub(r"\D", "", val or "")


def extract_5digit_code(msg_text: str):
    match = re.search(r"\b(\d{5})\b", msg_text or "")
    return match.group(1) if match else None


def get_short_code(country_name: str) -> str:
    clean = (country_name or "").strip()
    if not clean:
        return "XX"
    key = clean.lower()
    if key in COUNTRY_SHORT_CODES:
        return COUNTRY_SHORT_CODES[key]
    words = [w for w in clean.replace("-", " ").split() if w]
    if len(words) >= 2:
        return "".join(w[0] for w in words[:2]).upper()
    return clean[:2].upper()


def is_withdraw_enabled() -> bool:
    cursor.execute("SELECT value FROM settings WHERE key = 'withdraw_enabled'")
    row = cursor.fetchone()
    return (row[0] if row else "1") == "1"


def set_withdraw_enabled(enabled: bool):
    cursor.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('withdraw_enabled', ?)",
        ("1" if enabled else "0",),
    )
    conn.commit()


def ensure_user(tg_user, referrer_id=None):
    uid = tg_user.id
    username = tg_user.username or ""
    first_name = tg_user.first_name or "User"

    cursor.execute("SELECT user_id FROM users WHERE user_id = ?", (uid,))
    exists = cursor.fetchone()

    if not exists:
        valid_ref = None
        if referrer_id and referrer_id != uid:
            cursor.execute("SELECT user_id FROM users WHERE user_id = ?", (referrer_id,))
            if cursor.fetchone():
                valid_ref = referrer_id

        cursor.execute(
            "INSERT INTO users (user_id, username, first_name, balance, referred_by, ref_count, otp_count) VALUES (?, ?, ?, 0.0, ?, 0, 0)",
            (uid, username, first_name, valid_ref),
        )

        if valid_ref:
            cursor.execute(
                "UPDATE users SET balance = ROUND(balance + ?, 2), ref_count = ref_count + 1 WHERE user_id = ?",
                (REFER_REWARD, valid_ref),
            )
            try:
                bot.send_message(
                    valid_ref,
                    f"🎉 *New Referral Bonus!*\nআপনি *{REFER_REWARD:.2f} BDT* পেয়েছেন।",
                )
            except Exception:
                pass
        conn.commit()
    else:
        cursor.execute(
            "UPDATE users SET username = ?, first_name = ? WHERE user_id = ?",
            (username, first_name, uid),
        )
        conn.commit()


def get_user(uid):
    cursor.execute(
        "SELECT user_id, username, first_name, balance, referred_by, ref_count, otp_count FROM users WHERE user_id = ?",
        (uid,),
    )
    return cursor.fetchone()


def get_all_ranges():
    cursor.execute("SELECT id, rid, country_name, short_code, service_tag FROM ranges_list ORDER BY id DESC")
    return cursor.fetchall()


def get_user_numbers(uid: int):
    cursor.execute(
        "SELECT full_number, clean_number, rid, service_tag FROM allocated_numbers WHERE user_id = ? ORDER BY id DESC",
        (uid,),
    )
    return cursor.fetchall()


def allocate_number_for_user(chat_id: int, uid: int, rid: str, is_change: bool = False):
    res = requests.post(
        f"{BASE_URL}/getnum",
        headers=HEADERS,
        json={"rid": rid},
        timeout=15,
    )
    res_json = res.json()
    if res_json.get("meta", {}).get("code") == 200:
        num_info = res_json.get("data", {})
        full_num = str(num_info.get("full_number", ""))
        clean_num = digits_only(full_num)
        country = num_info.get("country", "Unknown")
        scode = get_short_code(country)

        cursor.execute(
            "INSERT INTO allocated_numbers (user_id, full_number, clean_number, rid, service_tag, created_at) VALUES (?, ?, ?, ?, 'Facebook', ?)",
            (uid, full_num, clean_num, rid, int(time.time())),
        )
        conn.commit()

        title = "🔄 *New Number Changed*" if is_change else f"✅ *Number Allocated [{scode}]*"
        markup = InlineKeyboardMarkup()
        markup.row(InlineKeyboardButton("🔄 CHANGE NUMBER", callback_data=f"chg_rid_{rid}"))

        bot.send_message(
            chat_id,
            f"{title}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"📞 Number: `{full_num}`\n"
            f"🌍 Country: {country} (`{scode}`)\n"
            f"📡 Operator: {num_info.get('operator')}\n"
            f"📘 Service: *Facebook*\n"
            f"🔒 Status: *Locked to Your Account*",
            reply_markup=markup,
        )
    else:
        markup = InlineKeyboardMarkup()
        markup.row(InlineKeyboardButton("🔄 TRY ANOTHER / CHANGE", callback_data=f"chg_rid_{rid}"))
        bot.send_message(
            chat_id,
            f"⚠️ *Number Unavailable:* {res_json.get('message', 'Out of stock')}",
            reply_markup=markup,
        )


def main_menu(uid):
    markup = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    markup.row(KeyboardButton(BTN_NUMBER), KeyboardButton(BTN_TRAFFIC))
    markup.row(KeyboardButton(BTN_INVITE), KeyboardButton(BTN_WALLET))
    markup.row(KeyboardButton(BTN_OTP), KeyboardButton(BTN_LEADERBOARD))
    if uid == ADMIN_ID:
        markup.row(KeyboardButton(BTN_ADMIN))
    return markup


def ranges_inline_menu():
    ranges = get_all_ranges()
    markup = InlineKeyboardMarkup(row_width=2)
    buttons = [
        InlineKeyboardButton(f"[{scode}] {country} • {rid}", callback_data=f"pick_rid_{rid}")
        for _rid_id, rid, country, scode, _stag in ranges
    ]
    for i in range(0, len(buttons), 2):
        if i + 1 < len(buttons):
            markup.row(buttons[i], buttons[i + 1])
        else:
            markup.row(buttons[i])
    markup.row(InlineKeyboardButton("CLOSE", callback_data="close_inline"))
    return markup


def admin_panel_inline():
    wd_ok = is_withdraw_enabled()
    wd_status = "ENABLED" if wd_ok else "DISABLED"
    toggle_label = "Disable Withdraw" if wd_ok else "Enable Withdraw"

    markup = InlineKeyboardMarkup(row_width=1)
    markup.row(InlineKeyboardButton("Add Facebook Range (Auto Short Code)", callback_data="adm_add_range"))
    markup.row(InlineKeyboardButton("View / Delete Ranges", callback_data="adm_list_ranges"))
    markup.row(InlineKeyboardButton(f"Withdraw ({wd_status}) — {toggle_label}", callback_data="adm_toggle_wd"))
    markup.row(InlineKeyboardButton("Pending Withdraw Requests", callback_data="adm_pending_wd"))
    markup.row(InlineKeyboardButton("CLOSE", callback_data="close_inline"))
    return markup


@bot.message_handler(commands=["start"])
def start_handler(message):
    ref_id = None
    parts = (message.text or "").split()
    if len(parts) > 1 and parts[1].startswith("ref_"):
        try:
            ref_id = int(parts[1].replace("ref_", ""))
        except ValueError:
            ref_id = None

    ensure_user(message.from_user, referrer_id=ref_id)
    name = message.from_user.first_name or "User"
    bot.send_message(
        message.chat.id,
        f"Welcome {name}, please select an option from the menu.\n\n"
        f"🔒 *Private Number & OTP Isolation Active*\n"
        f"📩 Per OTP: *{OTP_REWARD:.2f} BDT* | 🎁 Per Refer: *{REFER_REWARD:.2f} BDT*\n"
        f"💳 Min Withdraw: *{MIN_WITHDRAW:.2f} BDT*",
        reply_markup=main_menu(message.from_user.id),
    )


@bot.message_handler(func=lambda m: m.text == BTN_NUMBER)
def live_number_menu_handler(message):
    ensure_user(message.from_user)
    ranges = get_all_ranges()
    if not ranges:
        bot.send_message(message.chat.id, "⚠️ এখনো কোনো রেঞ্জ অ্যাড করা হয়নি।")
        return

    bot.send_message(
        message.chat.id,
        "📱 *Select Facebook Range:*",
        reply_markup=ranges_inline_menu(),
    )


@bot.message_handler(func=lambda m: m.text == BTN_OTP)
def live_otp_handler(message):
    uid = message.from_user.id
    ensure_user(message.from_user)

    my_nums = get_user_numbers(uid)
    if not my_nums:
        bot.send_message(
            message.chat.id,
            "🔒 আপনি এখনো কোনো নাম্বার নেননি।\nআগে *LIVE NUMBER* থেকে একটি নাম্বার নিয়ে Facebook-এ ব্যবহার করুন।",
        )
        return

    my_clean_set = {row[1] for row in my_nums if row[1]}

    try:
        res = requests.get(f"{BASE_URL}/success-otp", headers=HEADERS, timeout=15)
        data = res.json()
        otps = data.get("data", {}).get("otps", [])

        matched_otps = []
        for item in otps:
            otp_num_clean = digits_only(str(item.get("number", "")))
            if otp_num_clean and any(
                otp_num_clean == own or otp_num_clean.endswith(own) or own.endswith(otp_num_clean)
                for own in my_clean_set
            ):
                matched_otps.append(item)

        if not matched_otps:
            bot.send_message(
                message.chat.id,
                "📭 আপনার নেওয়া নাম্বারগুলোতে এখনো কোনো নতুন OTP আসেনি।\n(নিরাপত্তার স্বার্থে অন্য ইউজারের নাম্বারের OTP দেখানো হয় না।)",
            )
            return

        latest = matched_otps[0]
        msg_body = str(latest.get("message", ""))
        code_5 = extract_5digit_code(msg_body)
        otp_id = str(latest.get("otp_id") or f"{latest.get('number')}_{latest.get('time')}_{msg_body}")
        global_otp_key = f"otp:{otp_id}"

        cursor.execute("SELECT claimed_by FROM claimed_otps WHERE otp_key = ?", (global_otp_key,))
        claimed_row = cursor.fetchone()

        if claimed_row is None:
            cursor.execute(
                "INSERT INTO claimed_otps (otp_key, claimed_by) VALUES (?, ?)",
                (global_otp_key, uid),
            )
            cursor.execute(
                "UPDATE users SET balance = ROUND(balance + ?, 2), otp_count = otp_count + 1 WHERE user_id = ?",
                (OTP_REWARD, uid),
            )
            conn.commit()
            reward_msg = f"\n💰 *OTP Reward:* `+{OTP_REWARD:.2f} BDT` আপনার ওয়ালেটে যুক্ত হয়েছে!"
        elif claimed_row[0] == uid:
            reward_msg = "\nℹ️ এই OTP-এর রিওয়ার্ড ইতিমধ্যে আপনার ওয়ালেটে যুক্ত হয়েছে।"
        else:
            reward_msg = "\n🔒 এই OTP ইতিমধ্যে প্রসেস করা হয়েছে।"

        code_line = f"🔢 *5-Digit Code:* `{code_5}`\n" if code_5 else ""

        bot.send_message(
            message.chat.id,
            f"📩 *Your Private OTP*\n"
            f"━━━━━━━━━━━━━━━\n"
            f"📞 Number: `{latest.get('number')}`\n"
            f"{code_line}"
            f"💬 Message: `{msg_body}`"
            f"{reward_msg}",
        )
    except Exception as e:
        bot.send_message(message.chat.id, f"❌ OTP fetch failed: `{e}`")


@bot.message_handler(func=lambda m: m.text == BTN_TRAFFIC)
def live_traffic_handler(message):
    ensure_user(message.from_user)
    try:
        res = requests.get(f"{BASE_URL}/console", headers=HEADERS, timeout=15)
        data = res.json()
        hits = data.get("data", {}).get("hits", [])[:5]
        if not hits:
            bot.send_message(message.chat.id, "📉 এই মুহূর্তে কোনো লাইভ হিট নেই।")
            return

        lines = ["╔══════════════════╗", "   📈 *LIVE TRAFFIC* 🔥", "╚══════════════════╝"]
        for h in hits:
            msg_txt = str(h.get("message", ""))
            c5 = extract_5digit_code(msg_txt)
            tag = f" [5-Digit: `{c5}`]" if c5 else ""
            lines.append(f"🔹 *{h.get('sid')}* (`{h.get('range')}`){tag} → `{msg_txt}`")
            lines.append("- - - - - - - - - - -")
        bot.send_message(message.chat.id, "\n".join(lines))
    except Exception as e:
        bot.send_message(message.chat.id, f"❌ Traffic fetch failed: `{e}`")


@bot.message_handler(func=lambda m: m.text == BTN_WALLET)
def wallet_handler(message):
    ensure_user(message.from_user)
    u = get_user(message.from_user.id)
    balance = u[3] if u else 0.0
    otp_cnt = u[6] if u else 0
    wd_ok = is_withdraw_enabled()
    wd_text = "Enabled" if wd_ok else "Disabled"

    markup = InlineKeyboardMarkup()
    if wd_ok:
        markup.row(InlineKeyboardButton("WITHDRAW REQUEST", callback_data="req_withdraw"))
    else:
        markup.row(InlineKeyboardButton("WITHDRAW DISABLED", callback_data="wd_disabled_alert"))

    bot.send_message(
        message.chat.id,
        f"💳 *WALLET*\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💰 Balance: *{balance:.2f} BDT*\n"
        f"📩 OTP Count: *{otp_cnt}*\n"
        f"📌 Min Withdraw: *{MIN_WITHDRAW:.2f} BDT*\n"
        f"🔄 Withdraw Status: *{wd_text}*",
        reply_markup=markup,
    )


@bot.message_handler(func=lambda m: m.text == BTN_INVITE)
def invite_handler(message):
    ensure_user(message.from_user)
    u = get_user(message.from_user.id)
    ref_count = u[5] if u else 0
    bot_username = bot.get_me().username
    ref_link = f"https://t.me/{bot_username}?start=ref_{message.from_user.id}"

    bot.send_message(
        message.chat.id,
        f"🎁 *INVITE FRIEND*\n"
        f"━━━━━━━━━━━━━━━\n"
        f"👥 Total Referrals: *{ref_count}*\n"
        f"💵 Refer Reward: *{REFER_REWARD:.2f} BDT*\n"
        f"🔗 Invite Link:\n`{ref_link}`",
    )


@bot.message_handler(func=lambda m: m.text == BTN_LEADERBOARD)
def leaderboard_handler(message):
    ensure_user(message.from_user)
    cursor.execute("SELECT first_name, ref_count, balance FROM users ORDER BY ref_count DESC, balance DESC LIMIT 10")
    rows = cursor.fetchall()
    if not rows:
        bot.send_message(message.chat.id, "🏆 এখনো কোনো ইউজার ডেটা নেই।")
        return

    text = "🏆 *LEADERBOARD*\n━━━━━━━━━━━━━━━\n"
    for idx, (fname, rcount, bal) in enumerate(rows, start=1):
        text += f"{idx}. *{fname}* — Ref: `{rcount}` | Bal: `{bal:.2f} BDT`\n"
    bot.send_message(message.chat.id, text)


@bot.message_handler(func=lambda m: m.text == BTN_ADMIN)
def admin_panel_handler(message):
    if message.from_user.id != ADMIN_ID:
        return

    cursor.execute("SELECT COUNT(*) FROM users")
    total_users = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM withdraws WHERE status = 'pending'")
    pending_cnt = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM ranges_list")
    total_ranges = cursor.fetchone()[0]

    bot.send_message(
        message.chat.id,
        f"🛡️ *ADMIN PANEL*\n"
        f"━━━━━━━━━━━━━━━\n"
        f"👤 Users: *{total_users}* | 🌍 Ranges: *{total_ranges}*\n"
        f"⏳ Pending Withdraws: *{pending_cnt}*",
        reply_markup=admin_panel_inline(),
    )


@bot.callback_query_handler(func=lambda call: True)
def callback_handler(call):
    uid = call.from_user.id
    data_str = call.data

    if data_str == "close_inline":
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        return

    if data_str.startswith("pick_rid_") or data_str.startswith("chg_rid_"):
        is_change = data_str.startswith("chg_rid_")
        rid = data_str.replace("pick_rid_", "").replace("chg_rid_", "")
        bot.answer_callback_query(call.id, "Changing number..." if is_change else f"Fetching number ({rid})...")
        try:
            allocate_number_for_user(call.message.chat.id, uid, rid, is_change=is_change)
        except Exception as e:
            bot.send_message(call.message.chat.id, f"❌ Request failed: `{e}`")
        return

    if data_str == "wd_disabled_alert":
        bot.answer_callback_query(call.id, "⛔ বর্তমানে উইথড্র সিস্টেম বন্ধ রয়েছে।", show_alert=True)
        return

    if data_str == "req_withdraw":
        if not is_withdraw_enabled():
            bot.answer_callback_query(call.id, "⛔ উইথড্র বর্তমানে বন্ধ।", show_alert=True)
            return

        u = get_user(uid)
        balance = u[3] if u else 0.0
        if balance < MIN_WITHDRAW:
            bot.answer_callback_query(call.id, "ব্যালেন্স ৫০ BDT এর কম!", show_alert=True)
            bot.send_message(
                call.message.chat.id,
                f"⚠️ উইথড্র করার জন্য কমপক্ষে *{MIN_WITHDRAW:.2f} BDT* ব্যালেন্স প্রয়োজন।\n"
                f"আপনার বর্তমান ব্যালেন্স: *{balance:.2f} BDT*।",
            )
            return

        user_states[uid] = "awaiting_withdraw"
        bot.answer_callback_query(call.id)
        bot.send_message(
            call.message.chat.id,
            f"✍️ টাকার পরিমাণ (সর্বনিম্ন `{MIN_WITHDRAW:.2f} BDT`) এবং মেথড/নাম্বার এক লাইনে লিখুন।\n"
            f"উদাহরণ: `50.00 bKash 017xxxxxxxx`",
        )
        return

    if data_str.startswith("adm_") or data_str.startswith("wd_accept_") or data_str.startswith("wd_reject_") or data_str.startswith("del_rid_"):
        if uid != ADMIN_ID:
            bot.answer_callback_query(call.id, "⛔ Access Denied.", show_alert=True)
            return

        if data_str == "adm_add_range":
            user_states[uid] = "awaiting_add_range"
            bot.answer_callback_query(call.id)
            bot.send_message(
                call.message.chat.id,
                "➕ Facebook রেঞ্জ নম্বর এবং কান্ট্রির নাম লিখুন (শর্ট নেম অটো সেট হবে)।\n"
                "উদাহরণ:\n`2359 Chad`\nঅথবা\n`26134 United Kingdom`",
            )
            return

        if data_str == "adm_list_ranges":
            ranges = get_all_ranges()
            bot.answer_callback_query(call.id)
            if not ranges:
                bot.send_message(call.message.chat.id, "📭 কোনো রেঞ্জ সেভ করা নেই।")
                return

            markup = InlineKeyboardMarkup(row_width=1)
            for rid_id, rid, country, scode, _stag in ranges:
                markup.row(
                    InlineKeyboardButton(f"Delete [{scode}] {country} ({rid})", callback_data=f"del_rid_{rid_id}")
                )
            markup.row(InlineKeyboardButton("CLOSE", callback_data="close_inline"))
            bot.send_message(call.message.chat.id, "📋 *Saved Facebook Ranges:*", reply_markup=markup)
            return

        if data_str.startswith("del_rid_"):
            rid_id = int(data_str.replace("del_rid_", ""))
            cursor.execute("DELETE FROM ranges_list WHERE id = ?", (rid_id,))
            conn.commit()
            bot.answer_callback_query(call.id, "Range deleted!")
            bot.edit_message_text("🗑️ রেঞ্জটি মুছে ফেলা হয়েছে।", call.message.chat.id, call.message.message_id)
            return

        if data_str == "adm_toggle_wd":
            new_state = not is_withdraw_enabled()
            set_withdraw_enabled(new_state)
            status_txt = "ENABLED" if new_state else "DISABLED"
            bot.answer_callback_query(call.id, f"Withdraw {status_txt}")
            bot.edit_message_text(
                f"🔄 Withdraw System এখন *{status_txt}* করা হয়েছে।",
                call.message.chat.id,
                call.message.message_id,
                reply_markup=admin_panel_inline(),
            )
            return

        if data_str == "adm_pending_wd":
            bot.answer_callback_query(call.id)
            cursor.execute("SELECT id, user_id, amount, method_info FROM withdraws WHERE status = 'pending' ORDER BY id ASC")
            rows = cursor.fetchall()
            if not rows:
                bot.send_message(call.message.chat.id, "✅ কোনো পেন্ডিং উইথড্র রিকোয়েস্ট নেই।")
                return

            for wid, target_uid, amt, minfo in rows:
                markup = InlineKeyboardMarkup(row_width=2)
                markup.row(
                    InlineKeyboardButton("ACCEPT", callback_data=f"wd_accept_{wid}"),
                    InlineKeyboardButton("REJECT", callback_data=f"wd_reject_{wid}"),
                )
                bot.send_message(
                    call.message.chat.id,
                    f"📥 *Withdraw Request #{wid}*\n"
                    f"👤 User ID: `{target_uid}`\n"
                    f"💵 Amount: *{amt:.2f} BDT*\n"
                    f"🏦 Info: `{minfo}`",
                    reply_markup=markup,
                )
            return

        if data_str.startswith("wd_accept_") or data_str.startswith("wd_reject_"):
            is_accept = data_str.startswith("wd_accept_")
            wid = int(data_str.replace("wd_accept_", "").replace("wd_reject_", ""))

            cursor.execute("SELECT user_id, amount, method_info, status FROM withdraws WHERE id = ?", (wid,))
            row = cursor.fetchone()
            if not row:
                bot.answer_callback_query(call.id, "রিকোয়েস্ট পাওয়া যায়নি।")
                return

            target_uid, amt, minfo, status = row
            if status != "pending":
                bot.answer_callback_query(call.id, f"ইতিমধ্যে {status} করা হয়েছে।")
                return

            if is_accept:
                cursor.execute("UPDATE withdraws SET status = 'accepted' WHERE id = ?", (wid,))
                conn.commit()
                bot.answer_callback_query(call.id, "Withdraw Accepted!")
                bot.edit_message_text(
                    f"✅ *Withdraw #{wid} ACCEPTED*\n👤 User: `{target_uid}`\n💵 Amount: *{amt:.2f} BDT*\n🏦 Info: `{minfo}`",
                    call.message.chat.id,
                    call.message.message_id,
                )
                try:
                    bot.send_message(target_uid, f"🎉 আপনার *{amt:.2f} BDT* উইথড্র রিকোয়েস্ট (#{wid}) **Accept / Confirm** করা হয়েছে!")
                except Exception:
                    pass
            else:
                cursor.execute("UPDATE withdraws SET status = 'rejected' WHERE id = ?", (wid,))
                cursor.execute("UPDATE users SET balance = ROUND(balance + ?, 2) WHERE user_id = ?", (amt, target_uid))
                conn.commit()
                bot.answer_callback_query(call.id, "Withdraw Rejected & Refunded!")
                bot.edit_message_text(
                    f"❌ *Withdraw #{wid} REJECTED*\n👤 User: `{target_uid}`\n💵 Amount: *{amt:.2f} BDT* (ব্যালেন্স ফেরত দেওয়া হয়েছে)\n🏦 Info: `{minfo}`",
                    call.message.chat.id,
                    call.message.message_id,
                )
                try:
                    bot.send_message(target_uid, f"⚠️ আপনার *{amt:.2f} BDT* উইথড্র রিকোয়েস্ট (#{wid}) **Reject** করা হয়েছে এবং ব্যালেন্স ওয়ালেটে ফেরত দেওয়া হয়েছে।")
                except Exception:
                    pass


@bot.message_handler(func=lambda m: m.from_user.id in user_states)
def stateful_text_handler(message):
    uid = message.from_user.id
    state = user_states.get(uid)
    text = (message.text or "").strip()

    if state == "awaiting_add_range" and uid == ADMIN_ID:
        del user_states[uid]
        parts = text.replace(",", " ").split(maxsplit=1)
        if len(parts) < 2:
            bot.send_message(message.chat.id, "⚠️ সঠিক ফরম্যাটে লিখুন। উদাহরণ: `2359 Chad`")
            return

        rid_clean = parts[0].replace("XXX", "").replace("xxx", "").strip()
        country_clean = parts[1].strip()
        scode = get_short_code(country_clean)

        try:
            cursor.execute(
                "INSERT OR REPLACE INTO ranges_list (rid, country_name, short_code, service_tag) VALUES (?, ?, ?, 'Facebook')",
                (rid_clean, country_clean, scode),
            )
            conn.commit()
            bot.send_message(
                message.chat.id,
                f"✅ *Facebook Range Added!*\n"
                f"🔢 Range ID: `{rid_clean}`\n"
                f"🌍 Country: *{country_clean}*\n"
                f"🏷️ Short Code: `{scode}`\n"
                f"📘 Service: *Facebook*",
            )
        except Exception as e:
            bot.send_message(message.chat.id, f"❌ Range save failed: `{e}`")
        return

    if state == "awaiting_withdraw":
        del user_states[uid]
        if not is_withdraw_enabled():
            bot.send_message(message.chat.id, "⛔ বর্তমানে উইথড্র সিস্টেম বন্ধ রয়েছে।")
            return

        u = get_user(uid)
        balance = u[3] if u else 0.0
        parts = text.replace(",", " ").split()
        try:
            req_amt = round(float(parts[0]), 2)
        except Exception:
            bot.send_message(message.chat.id, "⚠️ প্রথমে টাকার পরিমাণ লিখুন। উদাহরণ: `50.00 bKash 017xxxxxxxx`")
            return

        if req_amt < MIN_WITHDRAW or req_amt > balance:
            bot.send_message(
                message.chat.id,
                f"⚠️ উইথড্র পরিমাণ *{MIN_WITHDRAW:.2f} BDT* থেকে *{balance:.2f} BDT* এর মধ্যে হতে হবে।",
            )
            return

        cursor.execute("UPDATE users SET balance = ROUND(balance - ?, 2) WHERE user_id = ?", (req_amt, uid))
        cursor.execute(
            "INSERT INTO withdraws (user_id, amount, method_info, status) VALUES (?, ?, ?, 'pending')",
            (uid, req_amt, text),
        )
        wid = cursor.lastrowid
        conn.commit()

        bot.send_message(
            message.chat.id,
            f"✅ আপনার উইথড্র রিকোয়েস্ট *#{wid}* সাবমিট হয়েছে (*{req_amt:.2f} BDT*)।",
        )

        markup = InlineKeyboardMarkup(row_width=2)
        markup.row(
            InlineKeyboardButton("ACCEPT", callback_data=f"wd_accept_{wid}"),
            InlineKeyboardButton("REJECT", callback_data=f"wd_reject_{wid}"),
        )
        try:
            bot.send_message(
                ADMIN_ID,
                f"🔔 *নতুন উইথড্র রিকোয়েস্ট #{wid}*\n"
                f"👤 User ID: `{uid}`\n"
                f"💵 Amount: *{req_amt:.2f} BDT*\n"
                f"📝 Details: `{text}`",
                reply_markup=markup,
            )
        except Exception:
            pass


# Render বা ক্লাউড Web Service-এর জন্য হালকা HTTP keep-alive সার্ভার
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is alive")

    def log_message(self, format, *args):
        return


def start_health_server():
    port = int(os.getenv("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()


threading.Thread(target=start_health_server, daemon=True).start()

print("24/7 Ready Number & OTP Bot is running...")
while True:
    try:
        bot.infinity_polling(skip_pending=True, timeout=20, long_polling_timeout=20)
    except Exception as err:
        print(f"Polling interrupted: {err}. Retrying in 5s...")
        time.sleep(5)