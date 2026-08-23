#!/usr/bin/env python3
import dns.resolver
# Fix for Termux DNS (no /etc/resolv.conf)
res = dns.resolver.Resolver(configure=False)
res.nameservers = ['8.8.8.8', '1.1.1.1']
dns.resolver.default_resolver = res

"""
DeepBomberBot — Credit System + 24h Free Bomb
Developer: @DarkGalaxxyy
"""

import asyncio
import subprocess
import logging
import threading
import time
import random
import string
import certifi
from datetime import datetime, timezone, timedelta
from motor.motor_asyncio import AsyncIOMotorClient
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes

# =================== CONFIGURATION ===================
BOT_TOKEN = "8603777171:AAEOWo0w7-fCcxTu1ZBkasE1KWlhMbAMv-o"
BOT_USERNAME = "DeepBomberBot"
ADMIN_ID = 6131370190
DEVELOPER = "@DarkGalaxxyy"
DISCLAIMER = "\n\n⚠️ <b>Use only for fun purpose.</b>"

MONGO_URI = "mongodb+srv://saitamauchiha01025_db_user:x9fATdrhlDCwozjm@cluster0.mmv9wsx.mongodb.net/?appName=Cluster0"

UPI_ID = "DarkGalaxxyy@naviaxis"
UPI_QR_LINK = "https://t.me/jaiwkwkwkkwkwkjwkq/2"
PAYOUT_CHANNEL = -1003579822719

# No starting credits. Only free thing is 1 bomb per 24 hours.
DEDUCTION_CREDITS = 2

# Auto-finish time for a running bomb (seconds). 2 minutes default.
AUTO_FINISH_SECONDS = 120

PRESET_PAYMENTS = {
    "10": 10,
    "25": 30,
    "50": 65,
}
MIN_CUSTOM_AMOUNT = 50

FORCE_CHANNEL_USERNAME = "siee1234"
FORCE_CHANNEL_LINK = "https://t.me/siee1234"

IST = timezone(timedelta(hours=5, minutes=30))
BINARY_PATH = "./bomber"

# =================== LOGGING ===================
logging.basicConfig(level=logging.INFO)

# =================== MONGODB ===================
client = AsyncIOMotorClient(MONGO_URI, tls=True, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=10000)
db = client["numbot"]
users = db["users"]
orders = db["orders"]

# =================== GLOBALS ===================
running_bombs = {}
bombs_lock = threading.Lock()
MAIN_LOOP = None

# =================== DB FUNCTIONS ===================
async def get_user(user_id):
    return await users.find_one({"user_id": user_id})

async def create_user(user_id, username=None, name=None, force_joined=False):
    user = {
        "user_id": user_id,
        "credits": 0,
        "joined": datetime.now(IST).strftime("%Y-%m-%d"),
        "username": username,
        "name": name,
        "banned": False,
        "force_joined": force_joined,
        "last_free_time": None,
    }
    await users.insert_one(user)
    return user

async def update_credits(user_id, amount):
    result = await users.find_one_and_update(
        {"user_id": user_id},
        {"$inc": {"credits": amount}},
        return_document=True
    )
    return result["credits"] if result else None

async def set_credits(user_id, amount):
    result = await users.update_one({"user_id": user_id}, {"$set": {"credits": amount}})
    return result.modified_count > 0

async def is_admin(user_id):
    return user_id == ADMIN_ID

# =================== KEYBOARDS ===================
def get_main_keyboard(is_admin_user=False):
    keyboard = [
        [KeyboardButton("💣 Bomb"), KeyboardButton("👤 Account")],
        [KeyboardButton("💰 Credits"), KeyboardButton("💳 Buy Credits")],
        [KeyboardButton("❓ Help")],
    ]
    if is_admin_user:
        keyboard.append([KeyboardButton("⚙️ Admin Panel")])
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def join_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Join Channel", url=FORCE_CHANNEL_LINK)],
    ])

def insufficient_credits_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 Buy Credits", callback_data="credits_buy")]
    ])

# =================== FORCE JOIN CHECK ===================
async def check_membership(bot, user_id):
    try:
        member = await bot.get_chat_member(f"@{FORCE_CHANNEL_USERNAME}", user_id)
        return member.status not in ["kicked", "left"]
    except Exception:
        return False

async def force_join_check(bot, user_id):
    if user_id == ADMIN_ID:
        return True
    return await check_membership(bot, user_id)

# =================== WELCOME BACK MESSAGE ===================
def welcome_back_text(name: str) -> str:
    return (
        f"👋 Welcome back, <b>{name}</b>!\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "💣 <b>DeepBomber</b> — Send multiple SMS\n"
        "to any mobile number instantly.\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        "📌 <b>Available Commands</b>\n\n"
        "/bomb &lt;number&gt; — Start bombing a number\n"
        "/stop — Stop current bombing\n"
        "/account — View your account info\n"
        "/credits — Check your credits balance\n"
        "/buy — Buy more credits\n"
        "/help — Show help\n\n"
        "💡 Use the buttons below to navigate."
    )

# =================== BOMBER THREAD ===================
def _schedule(coro):
    if MAIN_LOOP is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(coro, MAIN_LOOP)
    except Exception as e:
        logging.error(f"Failed to schedule coroutine: {e}")

async def _stop_user_bomb(user_id: int, reason: str = "stopped", context: ContextTypes.DEFAULT_TYPE = None, notify_chat_id: int = None):
    proc = None
    auto_task = None
    with bombs_lock:
        entry = running_bombs.get(user_id)
        if entry:
            proc = entry.get("proc")
            auto_task = entry.get("auto_task")
    if proc is not None:
        try:
            if proc.poll() is None:
                proc.terminate()
                for _ in range(10):
                    if proc.poll() is not None:
                        break
                    await asyncio.sleep(0.1)
                if proc.poll() is None:
                    proc.kill()
        except Exception as e:
            logging.error(f"Error stopping proc: {e}")
    if auto_task is not None:
        try:
            auto_task.cancel()
        except Exception:
            pass
    with bombs_lock:
        running_bombs.pop(user_id, None)
    if context is not None and notify_chat_id is not None:
        try:
            if reason == "auto":
                await context.bot.send_message(
                    chat_id=notify_chat_id,
                    text="✅ <b>Bombing finished automatically</b> (time limit reached)." + DISCLAIMER,
                    parse_mode="HTML"
                )
            elif reason == "stopped":
                await context.bot.send_message(
                    chat_id=notify_chat_id,
                    text="✅ <b>Bombing stopped.</b>" + DISCLAIMER,
                    parse_mode="HTML"
                )
        except Exception as e:
            logging.error(f"Failed to notify user: {e}")

async def _auto_finish(user_id: int, chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    try:
        await asyncio.sleep(AUTO_FINISH_SECONDS)
        with bombs_lock:
            still_running = user_id in running_bombs
        if still_running:
            await _stop_user_bomb(user_id, reason="auto", context=context, notify_chat_id=chat_id)
    except asyncio.CancelledError:
        return

def run_bomber_thread(phone: str, user_id: int, chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    try:
        proc = subprocess.Popen(
            [BINARY_PATH],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        with bombs_lock:
            running_bombs[user_id] = {
                "proc": proc,
                "phone": phone,
                "started": datetime.now(IST),
                "chat_id": chat_id,
                "auto_task": None,
            }

        def _create_auto_task():
            task = asyncio.ensure_future(_auto_finish(user_id, chat_id, context))
            with bombs_lock:
                if user_id in running_bombs:
                    running_bombs[user_id]["auto_task"] = task
        if MAIN_LOOP is not None:
            MAIN_LOOP.call_soon_threadsafe(_create_auto_task)

        try:
            proc.stdin.write(phone + "\n")
            proc.stdin.write("y\n")
            proc.stdin.flush()
            proc.stdin.close()
        except Exception as e:
            logging.error(f"Failed to write to bomber stdin: {e}")

        proc.wait()

        with bombs_lock:
            still_present = user_id in running_bombs
        if still_present:
            with bombs_lock:
                entry = running_bombs.pop(user_id, None)
            if entry and entry.get("auto_task"):
                try:
                    entry["auto_task"].cancel()
                except Exception:
                    pass
            _schedule(context.bot.send_message(
                chat_id=chat_id,
                text="✅ <b>Bombing finished.</b>" + DISCLAIMER,
                parse_mode="HTML"
            ))
    except Exception as e:
        with bombs_lock:
            running_bombs.pop(user_id, None)
        _schedule(context.bot.send_message(chat_id=chat_id, text=f"❌ Error: {str(e)[:200]}"))

# =================== START ===================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    username = update.effective_user.username
    name = update.effective_user.full_name
    bot = context.bot

    joined = await force_join_check(bot, user_id)
    if not joined:
        await update.message.reply_text(
            "╔══════════════════════╗\n"
            "        🔐 ACCESS RESTRICTED\n"
            "╚══════════════════════╝\n\n"
            "To use this bot, you must join\n"
            "the official channel:\n\n"
            "📢 Official Channel\n\n"
            "After joining, send /start again ↩️",
            reply_markup=join_keyboard()
        )
        return

    user = await get_user(user_id)
    is_admin_user = await is_admin(user_id)
    if user is None:
        user = await create_user(user_id, username, name, force_joined=joined)
        await update.message.reply_text(
            welcome_back_text(name),
            parse_mode="HTML",
            reply_markup=get_main_keyboard(is_admin_user)
        )
    else:
        if user.get("banned"):
            await update.message.reply_text("🚫 You are banned. Contact @DarkGalaxxyy.")
            return
        if not user.get("force_joined") and joined:
            await users.update_one({"user_id": user_id}, {"$set": {"force_joined": True}})
        await update.message.reply_text(
            welcome_back_text(name),
            parse_mode="HTML",
            reply_markup=get_main_keyboard(is_admin_user)
        )

# =================== BOMB ===================
async def bomb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    bot = context.bot

    joined = await force_join_check(bot, user_id)
    if not joined:
        await update.message.reply_text("Join the channel first.", reply_markup=join_keyboard())
        return

    if not context.args:
        await update.message.reply_text(
            "📌 <b>Usage:</b>\n"
            "<code>/bomb &lt;number&gt;</code>\n\n"
            "Example: <code>/bomb 9876543210</code>" + DISCLAIMER,
            parse_mode="HTML"
        )
        return

    phone = context.args[0].strip()
    if not phone.isdigit() or len(phone) < 10:
        await update.message.reply_text("❌ Invalid number. Digits only, without +91.")
        return

    with bombs_lock:
        already = user_id in running_bombs
    if already:
        await update.message.reply_text(
            "⚠️ <b>A bombing is already running.</b>\n"
            "Stop it first with /stop before starting a new one.",
            parse_mode="HTML"
        )
        return

    user = await get_user(user_id)
    if user is None:
        user = await create_user(user_id)
    if user.get("banned"):
        await update.message.reply_text("🚫 You are banned.")
        return

    now = datetime.now(IST)
    last_free = user.get("last_free_time")
    free_available = False
    if last_free is None:
        free_available = True
    else:
        try:
            last_free_dt = datetime.fromisoformat(last_free)
            if (now - last_free_dt) >= timedelta(hours=24):
                free_available = True
        except Exception:
            free_available = True

    if free_available:
        await users.update_one({"user_id": user_id}, {"$set": {"last_free_time": now.isoformat()}})
        await update.message.reply_text(
            f"✅ <b>Bombing started (FREE) on</b> <code>{phone}</code>\n"
            f"⏱ Auto-finish in <b>{AUTO_FINISH_SECONDS // 60}</b> minute(s)." + DISCLAIMER,
            parse_mode="HTML"
        )
        threading.Thread(target=run_bomber_thread, args=(phone, user_id, chat_id, context), daemon=True).start()
        return

    if user["credits"] < DEDUCTION_CREDITS:
        await update.message.reply_text(
            f"❌ <b>Insufficient credits</b>\n\n"
            f"💳 You have <code>{user['credits']}</code> credits.\n"
            f"💣 Need <b>{DEDUCTION_CREDITS}</b> credits per bomb.\n\n"
            f"💰 Buy more credits using the button below." + DISCLAIMER,
            parse_mode="HTML",
            reply_markup=insufficient_credits_kb()
        )
        return

    new_bal = await update_credits(user_id, -DEDUCTION_CREDITS)
    await update.message.reply_text(
        f"✅ <b>Bombing started on</b> <code>{phone}</code>\n"
        f"💰 <b>Remaining credits:</b> <code>{new_bal}</code>\n"
        f"⏱ Auto-finish in <b>{AUTO_FINISH_SECONDS // 60}</b> minute(s)." + DISCLAIMER,
        parse_mode="HTML"
    )
    threading.Thread(target=run_bomber_thread, args=(phone, user_id, chat_id, context), daemon=True).start()

# =================== STOP ===================
async def stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with bombs_lock:
        entry = running_bombs.get(user_id)
    if entry is None:
        await update.message.reply_text(
            "ℹ️ <b>No bombing process is currently running for you.</b>",
            parse_mode="HTML"
        )
        return
    await update.message.reply_text("🛑 <b>Stopping the bombing process...</b>", parse_mode="HTML")
    await _stop_user_bomb(user_id, reason="stopped", context=context, notify_chat_id=update.effective_chat.id)

# =================== ACCOUNT ===================
async def account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user = await get_user(user_id) or await create_user(user_id)
    last_free = user.get("last_free_time")
    unlock_time = None
    if last_free:
        try:
            last_free_dt = datetime.fromisoformat(last_free)
            now = datetime.now(IST)
            if (now - last_free_dt) >= timedelta(hours=24):
                free_status = "✅ Free bomb available!"
            else:
                remaining = last_free_dt + timedelta(hours=24) - now
                hours = remaining.seconds // 3600
                minutes = (remaining.seconds % 3600) // 60
                free_status = f"⏳ Next free in {hours}h {minutes}m"
                unlock_time = last_free_dt + timedelta(hours=24)
        except Exception:
            free_status = "✅ Free bomb available!"
    else:
        free_status = "✅ Free bomb available (first use)!"

    unlock_text = f"\n🔓 <b>Unlock at:</b> <code>{unlock_time.strftime('%I:%M %p, %d %b')}</code>" if unlock_time else ""

    await update.message.reply_text(
        f"👤 <b>My Account</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🆔 <b>User ID:</b> <code>{user_id}</code>\n"
        f"💰 <b>Credits:</b> <code>{user['credits']}</code>\n"
        f"🎁 <b>Free bomb:</b> {free_status}{unlock_text}\n"
        f"📅 <b>Joined:</b> {user['joined']}\n\n"
        f"👑 <b>Developer:</b> {DEVELOPER}",
        parse_mode="HTML"
    )

# =================== CREDITS ===================
async def credits_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user = await get_user(user_id) or await create_user(user_id)
    await update.message.reply_text(
        f"💰 <b>Credits</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"💳 <b>Your Balance:</b> <code>{user['credits']}</code> credits\n"
        f"💣 Bomb cost: <b>{DEDUCTION_CREDITS}</b> credits\n"
        f"🎁 Free bomb: <b>1 per 24 hours</b>\n\n"
        f"💡 Buy more credits using the button below.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Buy Credits", callback_data="credits_buy")]
        ])
    )

BUY_TEXT = (
    "💳 <b>Buy Credits</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "💵 <b>Select a pack:</b>\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "💰 ₹10 → 10 credits\n"
    "💰 ₹25 → 30 credits\n"
    "💰 ₹50 → 65 credits\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "💵 <b>Custom amount</b> (₹50+)\n\n"
    "🚫 Credits are non-refundable."
)

BUY_KB = InlineKeyboardMarkup([
    [InlineKeyboardButton("₹10", callback_data="buy_preset_10"),
     InlineKeyboardButton("₹25", callback_data="buy_preset_25")],
    [InlineKeyboardButton("₹50", callback_data="buy_preset_50"),
     InlineKeyboardButton("💰 Custom", callback_data="buy_custom")],
    [InlineKeyboardButton("❌ Cancel", callback_data="cancel_payment")],
])

async def buy_credits_menu(update, context):
    if hasattr(update, 'message') and update.message and not hasattr(update, 'data'):
        await update.message.reply_text(BUY_TEXT, parse_mode="HTML", reply_markup=BUY_KB)
    else:
        query = update
        await query.message.reply_text(BUY_TEXT, parse_mode="HTML", reply_markup=BUY_KB)

async def process_payment(update, query, amount, credits):
    user_id = query.from_user.id
    order_id = ''.join(random.choices(string.ascii_letters + string.digits, k=12))
    await orders.insert_one({
        "order_id": order_id,
        "user_id": user_id,
        "name": query.from_user.full_name,
        "username": query.from_user.username,
        "amount": amount,
        "credits": credits,
        "status": "pending",
        "created": datetime.now(IST).strftime("%Y-%m-%d %H:%M")
    })
    try:
        await query.message.delete()
    except Exception:
        pass
    await query.message.chat.send_photo(
        photo=UPI_QR_LINK,
        caption=(
            f"📱 <b>UPI Payment</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Amount: ₹{amount}\n"
            f"Credits: {credits}\n"
            f"UPI: <code>{UPI_ID}</code>\n\n"
            f"Scan QR or pay via UPI.\n"
            f"Then tap '✅ I've Paid'.\n\n"
            f"Order ID: <code>{order_id}</code>"
        ),
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ I've Paid", callback_data=f"paid_{order_id}")],
            [InlineKeyboardButton("❌ Cancel", callback_data="cancel_payment")],
        ])
    )

# =================== HELP ===================
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"❓ <b>Help & Commands</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📖 <b>Commands:</b>\n"
        f"▪️ <code>/bomb &lt;number&gt;</code> – Start bombing\n"
        f"▪️ <code>/stop</code> – Stop running bomb\n"
        f"▪️ <code>/account</code> – Your info\n"
        f"▪️ <code>/credits</code> – Balance\n"
        f"▪️ <code>/buy</code> – Buy credits\n"
        f"▪️ <code>/help</code> – This message\n\n"
        f"⏱ Auto-finish: {AUTO_FINISH_SECONDS // 60} minute(s) per bomb.\n"
        f"🎁 Free bomb: 1 per 24 hours.\n\n"
        f"👑 <b>Developer:</b> {DEVELOPER}",
        parse_mode="HTML"
    )

# =================== BUTTON HANDLERS ===================
MAIN_BUTTONS = ["💣 Bomb", "👤 Account", "💰 Credits", "💳 Buy Credits", "❓ Help", "⚙️ Admin Panel"]

async def handle_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    user_id = update.effective_user.id

    if text in MAIN_BUTTONS and context.user_data.get("custom_payment"):
        context.user_data.pop("custom_payment", None)

    if context.user_data.get("custom_payment"):
        await handle_custom_payment(update, context)
        return

    if text == "💣 Bomb":
        cancel_kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Cancel", callback_data="cancel_bomb")]
        ])
        await update.message.reply_text(
            "📌 <b>Enter number to bomb:</b>\n\n"
            "⚠️ <b>Without +91</b> — digits only\n"
            "<i>Example: <code>9876543210</code></i>" + DISCLAIMER,
            parse_mode="HTML",
            reply_markup=cancel_kb
        )
        context.user_data["waiting_bomb"] = True
        return

    if context.user_data.get("waiting_bomb"):
        context.user_data.pop("waiting_bomb")
        phone = text.strip()
        if phone.isdigit() and len(phone) >= 10:
            context.args = [phone]
            await bomb(update, context)
        else:
            await update.message.reply_text("❌ Invalid number.")
        return

    if text == "👤 Account":
        await account(update, context)
    elif text == "💰 Credits":
        await credits_menu(update, context)
    elif text == "💳 Buy Credits":
        await buy_credits_menu(update, context)
    elif text == "❓ Help":
        await help_command(update, context)
    elif text == "⚙️ Admin Panel":
        if not await is_admin(user_id):
            await update.message.reply_text("❌ Access Denied.")
            return
        await update.message.reply_text(
            "🛡️ Admin Panel\n━━━━━━━━━━━━━━━━━━━━\n\n"
            "Commands:\n"
            "/addcredits <uid> <amount>\n"
            "/removecredits <uid> <amount>\n"
            "/setcredits <uid> <amount>\n"
            "/checkbalance <uid>\n"
            "/orderid <order_id>\n"
            "/ban <uid>\n"
            "/unban <uid>\n"
            "/broadcast <msg>\n"
            "/stats\n"
            "━━━━━━━━━━━━━━━━━━━━"
        )
    else:
        await update.message.reply_text("Unknown. Use /help.")

# =================== CALLBACKS ===================
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    user_id = query.from_user.id
    await query.answer()

    if data == "cancel_bomb":
        context.user_data.pop("waiting_bomb", None)
        try:
            await query.message.edit_text("❌ <b>Bomb cancelled.</b>" + DISCLAIMER, parse_mode="HTML", reply_markup=None)
        except Exception:
            pass
        return

    if data == "credits_buy":
        await buy_credits_menu(query, context)
        return

    if data == "cancel_payment":
        try:
            await query.message.delete()
            await context.bot.send_message(
                chat_id=user_id,
                text="❌ <b>Payment cancelled.</b>\nNo charges were made.",
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Failed to delete payment message: {e}")
        context.user_data.pop("custom_payment", None)
        return

    if data.startswith("buy_preset_"):
        key = data.split("_")[2]
        if key not in PRESET_PAYMENTS:
            await query.answer("Invalid.", show_alert=True)
            return
        amount = int(key)
        credits = PRESET_PAYMENTS[key]
        await process_payment(update, query, amount, credits)
        return

    if data == "buy_custom":
        context.user_data["custom_payment"] = True
        await query.message.edit_text(
            f"Enter amount (₹):\nMinimum: ₹{MIN_CUSTOM_AMOUNT}\nExample: 50",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="cancel_payment")]])
        )
        return

    if data.startswith("paid_"):
        order_id = data.split("_", 1)[1]
        order = await orders.find_one({"order_id": order_id})
        if not order:
            await query.answer("Order not found.", show_alert=True)
            return
        if order.get("submitted"):
            await query.answer("Already submitted!", show_alert=True)
            return
        await orders.update_one({"order_id": order_id}, {"$set": {"submitted": True}})
        name = query.from_user.full_name
        uname = query.from_user.username or "No username"
        amount = order["amount"]
        credits = order["credits"]

        try:
            await query.message.delete()
        except Exception as e:
            logging.error(f"Failed to delete QR message: {e}")

        await context.bot.send_message(
            chat_id=user_id,
            text=(
                f"✅ <b>Payment submitted!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🔖 <b>Order ID:</b> <code>{order_id}</code>\n"
                f"💵 <b>Amount:</b> ₹{amount}\n"
                f"💰 <b>Credits:</b> {credits}\n"
                f"📊 <b>Status:</b> Pending verification ⏳\n\n"
                f"Credits will be added to your account after verification by admin.\n"
                f"You'll be notified once it's approved."
            ),
            parse_mode="HTML"
        )

        sent_msg = await context.bot.send_message(
            chat_id=PAYOUT_CHANNEL,
            text=(
                f"💳 <b>New Payment Order</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"📛 Name: {name}\n"
                f"👤 Username: @{uname}\n"
                f"🆔 User ID: <code>{user_id}</code>\n"
                f"💵 Amount: ₹{amount}\n"
                f"💰 Credits: {credits}\n"
                f"📊 Status: Pending ⏳\n\n"
                f"🔖 Order ID: <code>{order_id}</code>"
            ),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("✅ Done", callback_data=f"done_{order_id}_{user_id}_{credits}"),
                    InlineKeyboardButton("❌ Cancel", callback_data=f"cancel_{order_id}_{user_id}")
                ]
            ])
        )
        await orders.update_one(
            {"order_id": order_id},
            {"$set": {"payout_msg_id": sent_msg.message_id, "payout_chat_id": PAYOUT_CHANNEL, "name": name, "uname": uname}}
        )
        return

    if data.startswith("done_"):
        parts = data.split("_")
        order_id = parts[1]
        uid = int(parts[2])
        credits = int(parts[3])
        await update_credits(uid, credits)
        await orders.update_one({"order_id": order_id}, {"$set": {"status": "done"}})

        order = await orders.find_one({"order_id": order_id})
        if order and order.get("payout_msg_id"):
            try:
                await context.bot.edit_message_text(
                    chat_id=order["payout_chat_id"],
                    message_id=order["payout_msg_id"],
                    text=(
                        f"💳 <b>New Payment Order</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"📛 Name: {order.get('name', 'N/A')}\n"
                        f"👤 Username: @{order.get('uname', 'N/A')}\n"
                        f"🆔 User ID: <code>{uid}</code>\n"
                        f"💵 Amount: ₹{order['amount']}\n"
                        f"💰 Credits: {credits}\n"
                        f"📊 Status: Done ✅\n\n"
                        f"🔖 Order ID: <code>{order_id}</code>"
                    ),
                    parse_mode="HTML",
                    reply_markup=None
                )
            except Exception as e:
                logging.error(f"Failed to edit payout message: {e}")

        try:
            await context.bot.send_message(
                chat_id=uid,
                text=f"🎉 <b>Payment Approved!</b>\n\n💰 {credits} credits added to your account.",
                parse_mode="HTML"
            )
        except Exception:
            pass
        return

    if data.startswith("cancel_"):
        parts = data.split("_")
        order_id = parts[1]
        uid = int(parts[2])
        order = await orders.find_one({"order_id": order_id})
        credits = order.get("credits", 0) if order else 0
        await orders.update_one({"order_id": order_id}, {"$set": {"status": "cancelled"}})

        if order and order.get("payout_msg_id"):
            try:
                await context.bot.edit_message_text(
                    chat_id=order["payout_chat_id"],
                    message_id=order["payout_msg_id"],
                    text=(
                        f"💳 <b>New Payment Order</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n\n"
                        f"📛 Name: {order.get('name', 'N/A')}\n"
                        f"👤 Username: @{order.get('uname', 'N/A')}\n"
                        f"🆔 User ID: <code>{uid}</code>\n"
                        f"💵 Amount: ₹{order['amount']}\n"
                        f"💰 Credits: {credits}\n"
                        f"📊 Status: Cancelled ❌\n\n"
                        f"🔖 Order ID: <code>{order_id}</code>"
                    ),
                    parse_mode="HTML",
                    reply_markup=None
                )
            except Exception as e:
                logging.error(f"Failed to edit payout message: {e}")

        try:
            await context.bot.send_message(
                chat_id=uid,
                text=(
                    f"❌ <b>Your payment order has been cancelled.</b>\n\n"
                    f"🔖 Order ID: <code>{order_id}</code>\n"
                    f"💰 Credits: {credits}\n\n"
                    f"If this is a mistake, contact @DarkGalaxxyy."
                ),
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Failed to send cancellation message: {e}")
        return

# =================== CUSTOM PAYMENT ===================
async def handle_custom_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get("custom_payment"):
        return
    text = update.message.text
    if not text.isdigit():
        await update.message.reply_text("❌ Enter a number.")
        return
    amount = int(text)
    if amount < MIN_CUSTOM_AMOUNT:
        cancel_kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Cancel", callback_data="cancel_payment")]
        ])
        await update.message.reply_text(
            f"❌ Minimum ₹{MIN_CUSTOM_AMOUNT}.\nPlease enter a valid amount or tap Cancel.",
            reply_markup=cancel_kb
        )
        return
    context.user_data.pop("custom_payment")
    credits = amount
    order_id = ''.join(random.choices(string.ascii_letters + string.digits, k=12))
    await orders.insert_one({
        "order_id": order_id,
        "user_id": update.effective_user.id,
        "name": update.effective_user.full_name,
        "username": update.effective_user.username,
        "amount": amount,
        "credits": credits,
        "status": "pending",
        "created": datetime.now(IST).strftime("%Y-%m-%d %H:%M")
    })
    await update.message.reply_photo(
        photo=UPI_QR_LINK,
        caption=(
            f"📱 <b>UPI Payment</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Amount: ₹{amount}\n"
            f"Credits: {credits}\n"
            f"UPI: <code>{UPI_ID}</code>\n\n"
            f"Tap '✅ I've Paid' after payment.\n\n"
            f"Order ID: <code>{order_id}</code>"
        ),
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ I've Paid", callback_data=f"paid_{order_id}")],
            [InlineKeyboardButton("❌ Cancel", callback_data="cancel_payment")],
        ])
    )

# =================== ADMIN COMMANDS ===================
async def admin_addcredits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.effective_user.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /addcredits <user_id> <amount>")
        return
    uid = int(context.args[0])
    amount = int(context.args[1])
    new_bal = await update_credits(uid, amount)
    if new_bal is None:
        await update.message.reply_text("User not found.")
        return
    await update.message.reply_text(f"Added {amount} credits to {uid}. New balance: {new_bal}")

async def admin_removecredits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.effective_user.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /removecredits <user_id> <amount>")
        return
    uid = int(context.args[0])
    amount = int(context.args[1])
    new_bal = await update_credits(uid, -amount)
    if new_bal is None:
        await update.message.reply_text("User not found.")
        return
    await update.message.reply_text(f"Removed {amount} credits from {uid}. New balance: {new_bal}")

async def admin_setcredits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.effective_user.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /setcredits <user_id> <amount>")
        return
    uid = int(context.args[0])
    amount = int(context.args[1])
    if await set_credits(uid, amount):
        await update.message.reply_text(f"Credits set to {amount} for {uid}")
    else:
        await update.message.reply_text("User not found.")

async def admin_checkbalance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("Usage: /checkbalance <user_id>")
        return
    user = await get_user(int(context.args[0]))
    if not user:
        await update.message.reply_text("User not found.")
        return
    await update.message.reply_text(f"User {context.args[0]}: {user['credits']} credits")

async def admin_orderid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("Usage: /orderid <order_id>")
        return
    oid = context.args[0].strip()
    order = await orders.find_one({"order_id": oid})
    if not order:
        await update.message.reply_text(f"❌ Order <code>{oid}</code> not found.", parse_mode="HTML")
        return

    status_map = {
        "pending": "Pending ⏳",
        "done": "Done ✅",
        "cancelled": "Cancelled ❌",
    }
    status = status_map.get(order.get("status", "pending"), order.get("status", "unknown"))

    payout_link_line = ""
    payout_msg_id = order.get("payout_msg_id")
    payout_chat_id = order.get("payout_chat_id")
    if payout_msg_id and payout_chat_id:
        raw_id = str(payout_chat_id)
        if raw_id.startswith("-100"):
            short_id = raw_id[4:]
            payout_link_line = f"\n🔗 <b>Payout Msg:</b> <a href=\"https://t.me/c/{short_id}/{payout_msg_id}\">Open</a>"

    submitted = "Yes ✅" if order.get("submitted") else "No"

    await update.message.reply_text(
        f"🔎 <b>Order Details</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🔖 <b>Order ID:</b> <code>{order.get('order_id')}</code>\n"
        f"🆔 <b>User ID:</b> <code>{order.get('user_id')}</code>\n"
        f"👤 <b>Username:</b> @{order.get('username') or order.get('uname') or 'N/A'}\n"
        f"📛 <b>Name:</b> {order.get('name', 'N/A')}\n"
        f"💵 <b>Amount:</b> ₹{order.get('amount', 0)}\n"
        f"💰 <b>Credits:</b> {order.get('credits', 0)}\n"
        f"📊 <b>Status:</b> {status}\n"
        f"📨 <b>User submitted:</b> {submitted}\n"
        f"📅 <b>Created:</b> {order.get('created', 'N/A')}"
        f"{payout_link_line}",
        parse_mode="HTML",
        disable_web_page_preview=True
    )

async def admin_ban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("Usage: /ban <user_id>")
        return
    uid = int(context.args[0])
    await users.update_one({"user_id": uid}, {"$set": {"banned": True}})
    await update.message.reply_text(f"User {uid} banned.")
    try:
        await context.bot.send_message(chat_id=uid, text="🚫 You have been banned.")
    except Exception:
        pass

async def admin_unban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("Usage: /unban <user_id>")
        return
    uid = int(context.args[0])
    await users.update_one({"user_id": uid}, {"$set": {"banned": False}})
    await update.message.reply_text(f"User {uid} unbanned.")
    try:
        await context.bot.send_message(chat_id=uid, text="✅ You have been unbanned.")
    except Exception:
        pass

async def admin_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.effective_user.id):
        return
    if len(update.message.text.split(" ", 1)) < 2:
        await update.message.reply_text("Usage: /broadcast <message>")
        return
    msg = update.message.text.split(" ", 1)[1]
    success = failed = 0
    async for u in users.find({}, {"user_id": 1}):
        try:
            await context.bot.send_message(chat_id=u["user_id"], text=msg)
            success += 1
        except Exception:
            failed += 1
    await update.message.reply_text(f"Broadcast done. Success: {success}, Failed: {failed}")

async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.effective_user.id):
        return
    total = await users.count_documents({})
    joined = await users.count_documents({"force_joined": True})
    credits = sum([u["credits"] async for u in users.find({}, {"credits": 1})])
    await update.message.reply_text(
        f"📊 Stats\n━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Total Users: {total}\n"
        f"Joined: {joined}\n"
        f"Total Credits: {credits}\n"
        f"Bomb Cost: {DEDUCTION_CREDITS} credits"
    )

# =================== POST INIT ===================
async def _post_init(app):
    global MAIN_LOOP
    MAIN_LOOP = asyncio.get_running_loop()

# =================== MAIN ===================
def main():
    app = Application.builder().token(BOT_TOKEN).post_init(_post_init).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("bomb", bomb))
    app.add_handler(CommandHandler("stop", stop))
    app.add_handler(CommandHandler("account", account))
    app.add_handler(CommandHandler("credits", credits_menu))
    app.add_handler(CommandHandler("buy", buy_credits_menu))
    app.add_handler(CommandHandler("help", help_command))

    app.add_handler(CommandHandler("addcredits", admin_addcredits))
    app.add_handler(CommandHandler("removecredits", admin_removecredits))
    app.add_handler(CommandHandler("setcredits", admin_setcredits))
    app.add_handler(CommandHandler("checkbalance", admin_checkbalance))
    app.add_handler(CommandHandler("orderid", admin_orderid))
    app.add_handler(CommandHandler("ban", admin_ban))
    app.add_handler(CommandHandler("unban", admin_unban))
    app.add_handler(CommandHandler("broadcast", admin_broadcast))
    app.add_handler(CommandHandler("stats", admin_stats))

    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_buttons))

    print("🤖 DeepBomberBot is running... Press Ctrl+C to stop.")
    app.run_polling()

if __name__ == "__main__":
    main()
