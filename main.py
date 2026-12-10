import asyncio
import os
import secrets
from typing import Optional

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
import uvicorn

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin1234").strip()
HOST = os.getenv("HOST", "0.0.0.0").strip()
PORT = int(os.getenv("PORT", "8000"))
DB_PATH = os.getenv("DB_PATH", "store.db").strip()

raw_admin_ids = os.getenv("ADMIN_IDS", "")
ADMIN_IDS = {
    int(item.strip())
    for item in raw_admin_ids.split(",")
    if item.strip().isdigit()
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ADMIN_HTML_PATH = os.path.join(BASE_DIR, "admin.html")

router = Router()
ACTIVE_SESSIONS: set[str] = set()


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                phone_number TEXT,
                phone_verified INTEGER NOT NULL DEFAULT 0,
                balance REAL NOT NULL DEFAULT 0.0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                price REAL NOT NULL DEFAULT 0.0,
                delivery_data TEXT DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS deposits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                utr TEXT NOT NULL,
                amount REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                product_title TEXT NOT NULL,
                amount REAL NOT NULL DEFAULT 0.0,
                delivery_data TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await db.commit()


def phone_request_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 Verify Phone Number", request_contact=True)]
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


async def main_menu_keyboard(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="🛍️ Store", callback_data="menu:store"),
            InlineKeyboardButton(text="💰 Balance", callback_data="menu:balance"),
        ],
        [
            InlineKeyboardButton(text="➕ Add Balance (UTR)", callback_data="menu:deposit"),
            InlineKeyboardButton(text="📦 My Orders", callback_data="menu:orders"),
        ],
    ]
    if user_id in ADMIN_IDS:
        rows.append(
            [InlineKeyboardButton(text="🔑 Password Checker", callback_data="admin:pw_info")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def ensure_user_record(message: Message) -> dict:
    user = message.from_user
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (user.id,))
        row = await cur.fetchone()
        if not row:
            await db.execute(
                """
                INSERT INTO users (user_id, username, full_name, phone_verified, balance)
                VALUES (?, ?, ?, 0, 0.0)
                """,
                (user.id, user.username or "", user.full_name or ""),
            )
            await db.commit()
            cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (user.id,))
            row = await cur.fetchone()
        else:
            await db.execute(
                "UPDATE users SET username = ?, full_name = ? WHERE user_id = ?",
                (user.username or "", user.full_name or "", user.id),
            )
            await db.commit()
        return dict(row)


@router.message(CommandStart())
async def handle_start(message: Message) -> None:
    user_data = await ensure_user_record(message)
    if not user_data.get("phone_verified"):
        await message.answer(
            "स्वागत है! आगे बढ़ने के लिए कृपया एक बार अपना फ़ोन नंबर वेरीफ़ाई करें।",
            reply_markup=phone_request_keyboard(),
        )
        return

    await message.answer(
        f"नमस्ते {message.from_user.full_name or 'User'}! आपका अकाउंट वेरीफ़ाइड है। नीचे से विकल्प चुनें:",
        reply_markup=ReplyKeyboardRemove(),
    )
    await message.answer(
        "📋 **Main Menu**",
        reply_markup=await main_menu_keyboard(message.from_user.id),
        parse_mode="Markdown",
    )


@router.message(F.contact)
async def handle_contact(message: Message) -> None:
    contact = message.contact
    if not contact:
        return
    if contact.user_id and contact.user_id != message.from_user.id:
        await message.answer(
            "कृपया अपना ही फ़ोन नंबर बटन से शेयर करें।",
            reply_markup=phone_request_keyboard(),
        )
        return

    await ensure_user_record(message)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET phone_number = ?, phone_verified = 1 WHERE user_id = ?",
            (contact.phone_number, message.from_user.id),
        )
        await db.commit()

    await message.answer(
        "✅ आपका फ़ोन नंबर सफलतापूर्वक वेरीफ़ाई हो गया है! अब दोबारा `/start` करने पर नंबर नहीं मांगा जाएगा।",
        reply_markup=ReplyKeyboardRemove(),
    )
    await message.answer(
        "📋 **Main Menu**",
        reply_markup=await main_menu_keyboard(message.from_user.id),
        parse_mode="Markdown",
    )


@router.callback_query(F.data == "admin:pw_info")
async def handle_admin_pw_info(callback: CallbackQuery) -> None:
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("यह विकल्प केवल एडमिन के लिए है।", show_alert=True)
        return
    text = (
        "🔑 **Admin Panel Credentials**\n"
        "URL Path: `/admin`\n"
        f"Current Password: `{ADMIN_PASSWORD}`\n"
        f"Admin IDs Count: `{len(ADMIN_IDS)}`"
    )
    await callback.message.answer(text, parse_mode="Markdown")
    await callback.answer()


@router.callback_query(F.data == "menu:balance")
async def handle_balance(callback: CallbackQuery) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT balance FROM users WHERE user_id = ?", (callback.from_user.id,))
        row = await cur.fetchone()
    bal = float(row["balance"]) if row else 0.0
    await callback.message.answer(f"💰 आपका वर्तमान बैलेंस: **₹{bal:.2f}**", parse_mode="Markdown")
    await callback.answer()


@router.callback_query(F.data == "menu:store")
async def handle_store(callback: CallbackQuery) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM products WHERE is_active = 1 ORDER BY id DESC")
        items = await cur.fetchall()

    if not items:
        await callback.message.answer("अभी स्टोर में कोई आइटम उपलब्ध नहीं है।")
        await callback.answer()
        return

    buttons = []
    lines = ["🛍️ **उपलब्ध आइटम:**\n"]
    for item in items:
        lines.append(
            f"• #{item['id']} **{item['title']}** — ₹{float(item['price']):.2f}\n"
            f"  {item['description'] or ''}"
        )
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"खरीदें #{item['id']} (₹{float(item['price']):.0f})",
                    callback_data=f"buy:{item['id']}",
                )
            ]
        )
    await callback.message.answer(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="Markdown",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("buy:"))
async def handle_buy(callback: CallbackQuery) -> None:
    product_id = int(callback.data.split(":", 1)[1])
    uid = callback.from_user.id
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        p_cur = await db.execute("SELECT * FROM products WHERE id = ? AND is_active = 1", (product_id,))
        product = await p_cur.fetchone()
        u_cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (uid,))
        user = await u_cur.fetchone()

        if not product:
            await callback.answer("यह आइटम उपलब्ध नहीं है।", show_alert=True)
            return
        if not user or not user["phone_verified"]:
            await callback.answer("पहले /start करके फ़ोन नंबर वेरीफ़ाई करें।", show_alert=True)
            return

        price = float(product["price"])
        bal = float(user["balance"])
        if bal < price:
            await callback.answer(f"बैलेंस कम है! ज़रूरी: ₹{price:.2f}, उपलब्ध: ₹{bal:.2f}", show_alert=True)
            return

        new_bal = bal - price
        await db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, uid))
        await db.execute(
            """
            INSERT INTO orders (user_id, product_id, product_title, amount, delivery_data)
            VALUES (?, ?, ?, ?, ?)
            """,
            (uid, product["id"], product["title"], price, product["delivery_data"] or ""),
        )
        await db.commit()

    order_msg = (
        "✅ **ऑर्डर सफल!**\n"
        f"आइटम: **{product['title']}**\n"
        f"राशि: ₹{price:.2f}\n"
        f"डिलीवरी डेटा: `{product['delivery_data'] or 'N/A'}`\n"
        f"नया बैलेंस: ₹{new_bal:.2f}"
    )
    await callback.message.answer(order_msg, parse_mode="Markdown")
    await callback.answer("खरीद सफल!")


@router.callback_query(F.data == "menu:deposit")
async def handle_deposit_prompt(callback: CallbackQuery) -> None:
    await callback.message.answer(
        "➕ डिपॉज़िट रिक्वेस्ट भेजने के लिए टाइप करें:\n"
        "`/utr <UTR_NUMBER> <AMOUNT>`\n"
        "उदाहरण: `/utr 123456789012 100`",
        parse_mode="Markdown",
    )
    await callback.answer()


@router.message(F.text.startswith("/utr"))
async def handle_utr_command(message: Message) -> None:
    parts = (message.text or "").strip().split()
    if len(parts) < 3:
        await message.answer("सही फ़ॉर्मेट इस्तेमाल करें: `/utr <UTR_NUMBER> <AMOUNT>`", parse_mode="Markdown")
        return
    utr = parts[1].strip()
    try:
        amount = float(parts[2])
        if amount <= 0:
            raise ValueError()
    except ValueError:
        await message.answer("कृपया मान्य राशि (amount) डालें।")
        return

    await ensure_user_record(message)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO deposits (user_id, utr, amount, status) VALUES (?, ?, ?, 'pending')",
            (message.from_user.id, utr, amount),
        )
        await db.commit()

    dep_msg = (
        "📩 डिपॉज़िट रिक्वेस्ट दर्ज हो गई है!\n"
        f"UTR: `{utr}`\n"
        f"राशि: ₹{amount:.2f}\n"
        "स्थिति: **pending**"
    )
    await message.answer(dep_msg, parse_mode="Markdown")


@router.callback_query(F.data == "menu:orders")
async def handle_my_orders(callback: CallbackQuery) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT 10",
            (callback.from_user.id,),
        )
        orders = await cur.fetchall()

    if not orders:
        await callback.message.answer("आपके अभी तक कोई ऑर्डर नहीं हैं।")
        await callback.answer()
        return

    lines = ["📦 **आपके हाल के ऑर्डर:**\n"]
    for o in orders:
        lines.append(
            f"• ऑर्डर #{o['id']} — **{o['product_title']}** (₹{float(o['amount']):.2f})\n"
            f"  डेटा: `{o['delivery_data'] or 'N/A'}`"
        )
    await callback.message.answer("\n".join(lines), parse_mode="Markdown")
    await callback.answer()


# ---------------- FastAPI Admin Backend ----------------
app = FastAPI(title="Telegram Bot Admin Control Center")


class LoginRequest(BaseModel):
    password: str


class ProductCreateRequest(BaseModel):
    title: str
    description: str = ""
    price: float
    delivery_data: str = ""


class BalanceUpdateRequest(BaseModel):
    user_id: int
    amount: float
    mode: str = "add"  # "add" or "set"


def verify_admin_token(authorization: Optional[str] = Header(default=None)) -> None:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")
    token = authorization.split(" ", 1)[1].strip()
    if token not in ACTIVE_SESSIONS:
        raise HTTPException(status_code=401, detail="Invalid or expired session")


@app.get("/health")
async def health_check():
    return {"status": "ok", "bot_configured": bool(BOT_TOKEN)}


@app.get("/admin")
async def serve_admin_page():
    if not os.path.exists(ADMIN_HTML_PATH):
        raise HTTPException(status_code=404, detail="admin.html not found")
    return FileResponse(ADMIN_HTML_PATH, media_type="text/html")


@app.post("/api/login")
async def api_login(payload: LoginRequest):
    if payload.password != ADMIN_PASSWORD:
        raise HTTPException(status_code=401, detail="गलत पासवर्ड")
    token = secrets.token_hex(24)
    ACTIVE_SESSIONS.add(token)
    return {"token": token, "admin_ids": sorted(list(ADMIN_IDS))}


@app.get("/api/dashboard", dependencies=[Depends(verify_admin_token)])
async def api_dashboard():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        u_cur = await db.execute("SELECT * FROM users ORDER BY created_at DESC")
        users = [dict(r) for r in await u_cur.fetchall()]

        p_cur = await db.execute("SELECT * FROM products ORDER BY id DESC")
        products = [dict(r) for r in await p_cur.fetchall()]

        d_cur = await db.execute("SELECT * FROM deposits ORDER BY id DESC")
        deposits = [dict(r) for r in await d_cur.fetchall()]

        o_cur = await db.execute("SELECT * FROM orders ORDER BY id DESC")
        orders = [dict(r) for r in await o_cur.fetchall()]

    return {
        "stats": {
            "users_count": len(users),
            "verified_users_count": sum(1 for u in users if u.get("phone_verified")),
            "products_count": len(products),
            "pending_deposits_count": sum(1 for d in deposits if d.get("status") == "pending"),
            "orders_count": len(orders),
            "total_revenue": sum(float(o.get("amount", 0)) for o in orders),
        },
        "users": users,
        "products": products,
        "deposits": deposits,
        "orders": orders,
    }


@app.post("/api/products", dependencies=[Depends(verify_admin_token)])
async def api_create_product(item: ProductCreateRequest):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO products (title, description, price, delivery_data, is_active)
            VALUES (?, ?, ?, ?, 1)
            """,
            (item.title, item.description, item.price, item.delivery_data),
        )
        await db.commit()
    return {"ok": True}


@app.delete("/api/products/{product_id}", dependencies=[Depends(verify_admin_token)])
async def api_delete_product(product_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM products WHERE id = ?", (product_id,))
        await db.commit()
    return {"ok": True}


@app.post("/api/balance", dependencies=[Depends(verify_admin_token)])
async def api_update_balance(req: BalanceUpdateRequest):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT balance FROM users WHERE user_id = ?", (req.user_id,))
        row = await cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="User not found")
        current_bal = float(row["balance"])
        new_bal = (current_bal + req.amount) if req.mode == "add" else req.amount
        await db.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, req.user_id))
        await db.commit()
    return {"ok": True, "balance": new_bal}


@app.post("/api/deposits/{deposit_id}/{action}", dependencies=[Depends(verify_admin_token)])
async def api_handle_deposit(deposit_id: int, action: str):
    if action not in {"approve", "reject"}:
        raise HTTPException(status_code=400, detail="Invalid action")

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM deposits WHERE id = ?", (deposit_id,))
        dep = await cur.fetchone()
        if not dep:
            raise HTTPException(status_code=404, detail="Deposit not found")
        if dep["status"] != "pending":
            return {"ok": True, "status": dep["status"]}

        new_status = "approved" if action == "approve" else "rejected"
        await db.execute("UPDATE deposits SET status = ? WHERE id = ?", (new_status, deposit_id))
        if action == "approve":
            await db.execute(
                "UPDATE users SET balance = balance + ? WHERE user_id = ?",
                (float(dep["amount"]), dep["user_id"]),
            )
        await db.commit()
    return {"ok": True, "status": new_status}


async def start_bot_task() -> None:
    if not BOT_TOKEN:
        print("⚠️ BOT_TOKEN is not set. Telegram bot polling skipped; Admin Web Panel is still running.")
        return
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


async def run_all() -> None:
    await init_db()
    config = uvicorn.Config(app, host=HOST, port=PORT, log_level="info")
    server = uvicorn.Server(config)
    await asyncio.gather(
        server.serve(),
        start_bot_task(),
    )


if __name__ == "__main__":
    asyncio.run(run_all())
