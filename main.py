import json
import logging
import os
import re
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    CopyTextButton,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

SCAMMER_DB_FILE = "scammer_db.json"

ADMIN_IDS = [8201358407, 5393032925]

# Shop open/close state (in-memory; resets on restart)
SHOP_CLOSED = False

CLOSE_MESSAGE = (
    '<tg-emoji emoji-id="5276498311048610705">🌙</tg-emoji> ရိုစီ အိပ်ပါပြီ။\n'
    '<tg-emoji emoji-id="5276382952522009503">🏪</tg-emoji> စျေးဆိုင်လေးပိတ်ပါပြီရှင့်\n'
    '<tg-emoji emoji-id="5276002272390697033">🙏</tg-emoji> အားပေးမှုတွက်ကျေးဇူးတင်ပါတယ်'
)

OPEN_MESSAGE = (
    '<tg-emoji emoji-id="5278280580742530173">🏪</tg-emoji> စျေးဆိုင်လေးဖွင့်ပါပြီရှင့်'
)

CLOSED_AUTOREPLY = (
    '<tg-emoji emoji-id="5276382952522009503">🏪</tg-emoji> စျေးဆိုင်လေးပိတ်ပါပြီရှင့်\n'
    '<tg-emoji emoji-id="5276498311048610705">🌙</tg-emoji> နောက်ဆိုင်ဖွင့်ချိန် ပြန်လာပါ'
)

MLBB_ID_PATTERN = re.compile(r"\b(\d{6,12})\b")
MATH_PATTERN = re.compile(r"^\s*[\d\s()+\-*/xX%.^]+\s*$")

# Regex that matches any Unicode emoji character
EMOJI_RE = re.compile(
    "[\U00002600-\U000027BF"
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FA6F"
    "\U0001FA70-\U0001FAFF"
    "\U00002702-\U000027B0"
    "\u2600-\u26FF"
    "\uFE0F\u20E3\u200D]+",
    flags=re.UNICODE,
)

# Mapping: standard emoji → Telegram custom emoji ID
# To get a custom emoji ID:
#   1. Find a sticker pack with custom emojis in Telegram
#   2. Use @userinfobot or getCustomEmojiStickers API to fetch IDs
#   3. Replace the values below with real IDs from your preferred pack
EMOJI_CUSTOM_ID_MAP: dict[str, str] = {
    "✅": "6123181698193559460",
    "❌": "6120660741369369103",
    "🔵": "5332724926216428039",
    "🗑️": "5445267414562389170",
    "⚪": "5413546967957516771",
    "📋": "6230861974322814417",
    "🎮": "5467583879948803288",
    "🧮": "6071389374765865206",
    "🚨": "5395695537687123235",
    "⚠️": "5447644880824181073",
    "🔍": "5231012545799666522",
    "▶": "6192887076082421998",
    "◀": "6190380760801743385",
    "➡️": "6255689604007988106",
    "📄": "5222444124698853913",
    "👋": "5413694143601842851",
    "👇": "5470177992950946662",
    "📝": "5334882760735598374",
    "❓": "5436113877181941026",
}

# Log the mapping on startup so you can verify in console
for _emoji, _cid in EMOJI_CUSTOM_ID_MAP.items():
    logger.info("Emoji map: %s → %s", _emoji, _cid)


def te(emoji: str) -> str:
    """Wraps a single emoji in <tg-emoji> tag using the custom ID map.
    Falls back to the plain emoji if no mapping found."""
    cid = EMOJI_CUSTOM_ID_MAP.get(emoji) or EMOJI_CUSTOM_ID_MAP.get(
        emoji.replace("\uFE0F", "")
    )
    if cid:
        return f'<tg-emoji emoji-id="{cid}">{emoji}</tg-emoji>'
    return emoji


def apply_te(text: str) -> str:
    """Replaces ALL emojis in a text string with <tg-emoji> custom emoji tags.
    Use this on every bot message that uses parse_mode=HTML."""
    return EMOJI_RE.sub(lambda m: te(m.group(0)), text)


def make_icon_button(
    text: str,
    callback_data: str | None = None,
    url: str | None = None,
    style: str | None = None,
    copy_text: "CopyTextButton | None" = None,
) -> InlineKeyboardButton:
    """
    Builds an InlineKeyboardButton.

    - Detects the FIRST emoji in `text` automatically.
    - If that emoji exists in EMOJI_CUSTOM_ID_MAP, strips it from the
      label and sets icon_custom_emoji_id on the button.
    - Falls back to keeping the original text if no mapping found.

    Usage:
        make_icon_button("✅ Confirm", callback_data="ok", style="success")
    """
    found = EMOJI_RE.findall(text)
    icon_id: str | None = None
    clean_text = text

    for raw_emoji in found:
        # Try the raw emoji and common variants (strip variation selectors)
        candidates = [raw_emoji, raw_emoji.replace("\uFE0F", "").replace("\u20E3", "")]
        for candidate in candidates:
            if candidate in EMOJI_CUSTOM_ID_MAP:
                icon_id = EMOJI_CUSTOM_ID_MAP[candidate]
                # Remove that emoji (and optional trailing space) from label
                clean_text = text.replace(raw_emoji, "").strip()
                break
        if icon_id:
            break

    return InlineKeyboardButton(
        text=clean_text,
        callback_data=callback_data,
        url=url,
        style=style,
        copy_text=copy_text,
        icon_custom_emoji_id=icon_id,
    )


def evaluate_math(expression: str):
    safe = re.sub(r"[xX]", "*", expression)
    safe = re.sub(r"[^0-9+\-*/(). %]", "", safe)
    if not safe.strip():
        return None, "empty"
    try:
        result = eval(safe, {"__builtins__": {}}, {})
        if isinstance(result, float) and result == int(result):
            result = int(result)
        return result, safe.strip()
    except ZeroDivisionError:
        return None, "zero"
    except Exception:
        return None, "invalid"


def format_result(result) -> str:
    if isinstance(result, int):
        return f"{result:,}"
    return f"{result:,.6f}".rstrip("0").rstrip(".")


def load_scammers() -> dict:
    if not os.path.exists(SCAMMER_DB_FILE):
        return {}
    with open(SCAMMER_DB_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_scammers(data: dict) -> None:
    with open(SCAMMER_DB_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)


def build_scammer_message(mlbb_id: str, reason: str = "") -> str:
    reason_line = apply_te(f"⚠️ အကြောင်းအရင်း: {reason}\n") if reason else ""
    return apply_te(
        f"🚨⚠️ သတိထားပါ။ SCAMMER တွေ့ရှိ! ⚠️🚨\n\n"
        f"🎮 MLBB ID: <code>{mlbb_id}</code>\n\n"
        f"{reason_line}"
        f"⚠️ ဒီ ID သည် SCAMMER အဖြစ် သတ်မှတ်ခံထားရပါသည်!\n"
        f"⚠️ ငွေကြေး၊ ကိုယ်ရေးအချက်အလက်များ မယုံကြည်ပါနှင့်!\n"
        f"⚠️ သတိထားပါ။ လိမ်လည်မှုခံရနိုင်ပါသည်!\n\n"
        f"[ ⚠️ ကျေးဇူးပြု၍ သတိထားပါ ⚠️ ]\n\n"
        f"#SCAMMER #MLBB #ALERT #BEWARE"
    )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Shows welcome message with custom-emoji icon buttons (Bot API 9.4+)."""
    keyboard = InlineKeyboardMarkup([
        [
            make_icon_button("✅ Confirm",  callback_data="btn_confirm", style="success"),
            make_icon_button("🗑️ Delete",   callback_data="btn_delete",  style="danger"),
        ],
        [
            make_icon_button("🔵 Navigate", callback_data="btn_page",    style="primary"),
            make_icon_button("⚪ Normal",   callback_data="btn_normal"),
        ],
    ])
    await update.message.reply_text(
        apply_te(
            "👋 <b>မင်္ဂလာပါ!</b>\n\n"
            "ဒီ bot မှာ အောက်ပါ features များ ပါဝင်ပါတယ်:\n\n"
            "🎮 MLBB Scammer Tracker\n"
            "🧮 Calculator (2x2 / 100+50)\n"
            "📋 /copy — message ကို reply လုပ်ပြီး copy ယူပါ\n"
            "🔍 /scammer &lt;id&gt; — ID စစ်ဆေးပါ\n\n"
            "👇 Custom emoji icon buttons (Bot API 9.4+):"
        ),
        parse_mode="HTML",
        reply_markup=keyboard,
    )


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handles all inline button callbacks."""
    query = update.callback_query
    await query.answer()

    if query.data.startswith("scammerlist_"):
        page = int(query.data.split("_")[1])
        scammers = load_scammers()
        if not scammers:
            await query.edit_message_text(apply_te("📋 Scammer database သည် အလွတ်ဖြစ်နေသည်။"), parse_mode="HTML")
            return
        text, keyboard = build_scammer_page(scammers, page)
        await query.edit_message_text(text, parse_mode="HTML", reply_markup=keyboard)
        return

    responses = {
        "btn_confirm": "✅ Action confirmed!",
        "btn_delete":  "🗑️ Item deleted!",
        "btn_copy":    "📋 Copied!",
        "btn_page":    "🔵 Navigating...",
        "btn_normal":  "⚪ Normal button clicked",
    }

    text = apply_te(responses.get(query.data, "❓ Unknown action"))
    await query.edit_message_text(text=text, parse_mode="HTML")


async def calc_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /calc <expression>  e.g. /calc 150000 * 3 + 5000"""
    if not context.args:
        await update.message.reply_text(
            apply_te(
                "🧮 <b>Calculator</b>\n\n"
                "အသုံးပြုပုံ: /calc &lt;expression&gt;\n\n"
                "ဥပမာများ:\n"
                "• /calc 150000 * 3\n"
                "• /calc (500 + 200) * 12\n"
                "• /calc 99999 / 3\n"
                "• /calc 2 ** 10"
            ),
            parse_mode="HTML",
        )
        return

    expression = " ".join(context.args)
    result, info = evaluate_math(expression)

    if info == "zero":
        await update.message.reply_text(apply_te("❌ သုညဖြင့် စားမရပါ။"), parse_mode="HTML")
        return
    if result is None:
        await update.message.reply_text(apply_te("❌ မမှန်ကန်သောဂဏန်း expression ဖြစ်သည်။\nဥပမာ: /calc 2x2  /calc 150000*3"), parse_mode="HTML")
        return

    await update.message.reply_text(
        apply_te(
            f"🧮 <b>Calculator</b>\n\n"
            f"📝 {expression}\n"
            f"➡️ <b>{format_result(result)}</b>"
        ),
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([[
            make_icon_button(
                "📋 Copy Result",
                copy_text=CopyTextButton(text=str(result)),
                style="primary",
            )
        ]]),
    )


async def copy_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /copy — reply to any message to get a tap-to-copy button."""
    if not update.message.reply_to_message:
        await update.message.reply_text(
            apply_te("❌ Please reply to a message with /copy to copy its text."),
            parse_mode="HTML",
        )
        return

    replied_msg = update.message.reply_to_message
    text_to_copy = replied_msg.text or replied_msg.caption

    if not text_to_copy:
        await update.message.reply_text(apply_te("❌ This message has no text to copy."), parse_mode="HTML")
        return

    copy_payload = text_to_copy[:256]

    reply_markup = InlineKeyboardMarkup([[
        make_icon_button(
            "📋 Tap to Copy",
            copy_text=CopyTextButton(text=copy_payload),
            style="success",
        )
    ]])

    await update.message.reply_text(
        apply_te(f"📄 <b>Text:</b>\n\n{text_to_copy}"),
        parse_mode="HTML",
        reply_markup=reply_markup,
    )


async def scammer_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /scammer <mlbb_id>"""
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text(
            apply_te("❌ အသုံးပြုပုံ: /scammer &lt;mlbb_id&gt;\nဥပမာ: /scammer 987654321"),
            parse_mode="HTML",
        )
        return

    mlbb_id = context.args[0]
    scammers = load_scammers()

    if mlbb_id in scammers:
        reason = scammers[mlbb_id].get("reason", "")
        await update.message.reply_text(
            build_scammer_message(mlbb_id, reason), parse_mode="HTML"
        )
    else:
        await update.message.reply_text(
            apply_te(f"✅ MLBB ID <code>{mlbb_id}</code> သည် scammer list တွင် မပါဝင်ပါ။\nသို့သော် သတိထားဆောင်ရွက်ပါ။"),
            parse_mode="HTML",
        )


async def addscammer_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /addscammer <mlbb_id> [reason]"""
    user_id = update.effective_user.id

    if ADMIN_IDS and user_id not in ADMIN_IDS:
        await update.message.reply_text(apply_te("❌ ဤ command သည် admin များသာ အသုံးပြုနိုင်သည်။"), parse_mode="HTML")
        return

    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text(
            apply_te("❌ အသုံးပြုပုံ: /addscammer &lt;mlbb_id&gt; [reason]\nဥပမာ: /addscammer 987654321 ငွေကြေးလိမ်လည်မှု"),
            parse_mode="HTML",
        )
        return

    mlbb_id = context.args[0]
    reason = " ".join(context.args[1:]) if len(context.args) > 1 else ""

    scammers = load_scammers()
    scammers[mlbb_id] = {"reason": reason}
    save_scammers(scammers)

    await update.message.reply_text(
        apply_te(f"✅ MLBB ID <code>{mlbb_id}</code> ကို scammer database တွင် ထည့်သွင်းပြီးပါပြီ။\nအကြောင်းအရင်း: {reason or '-'}"),
        parse_mode="HTML",
    )


async def removescammer_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /removescammer <mlbb_id>"""
    user_id = update.effective_user.id

    if ADMIN_IDS and user_id not in ADMIN_IDS:
        await update.message.reply_text(apply_te("❌ ဤ command သည် admin များသာ အသုံးပြုနိုင်သည်။"), parse_mode="HTML")
        return

    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text(apply_te("❌ အသုံးပြုပုံ: /removescammer &lt;mlbb_id&gt;"), parse_mode="HTML")
        return

    mlbb_id = context.args[0]
    scammers = load_scammers()

    if mlbb_id not in scammers:
        await update.message.reply_text(
            apply_te(f"⚠️ MLBB ID <code>{mlbb_id}</code> သည် database တွင် မပါဝင်ပါ။"),
            parse_mode="HTML",
        )
        return

    del scammers[mlbb_id]
    save_scammers(scammers)

    await update.message.reply_text(
        apply_te(f"✅ MLBB ID <code>{mlbb_id}</code> ကို database မှ ဖျက်ပြီးပါပြီ။"),
        parse_mode="HTML",
    )


ITEMS_PER_PAGE = 10


def build_scammer_page(scammers: dict, page: int):
    items = list(scammers.items())
    total = len(items)
    total_pages = max(1, (total + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    start = page * ITEMS_PER_PAGE
    end = start + ITEMS_PER_PAGE
    chunk = items[start:end]

    lines = [
        apply_te(
            f"📋 <b>MLBB Scammer Database</b> ({total} ယောက်)\n"
            f"📄 Page {page + 1} / {total_pages}\n"
        )
    ]
    for sid, entry in chunk:
        reason = entry.get("reason", "-")
        lines.append(apply_te(f"• 🎮 <code>{sid}</code> — {reason}"))

    buttons = []
    if page > 0:
        buttons.append(make_icon_button(
            "◀ Previous",
            callback_data=f"scammerlist_{page - 1}",
            style="primary",
        ))
    if page < total_pages - 1:
        buttons.append(make_icon_button(
            "Next ▶",
            callback_data=f"scammerlist_{page + 1}",
            style="success",
        ))

    keyboard = InlineKeyboardMarkup([buttons]) if buttons else None
    return "\n".join(lines), keyboard


async def listscammers_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Usage: /listscammers or /scammerlist"""
    scammers = load_scammers()

    if not scammers:
        await update.message.reply_text(apply_te("📋 Scammer database သည် အလွတ်ဖြစ်နေသည်။"), parse_mode="HTML")
        return

    text, keyboard = build_scammer_page(scammers, 0)
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=keyboard)


async def close_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin only: /close — announces shop is closed and enables auto-reply."""
    global SHOP_CLOSED
    user_id = update.effective_user.id

    if ADMIN_IDS and user_id not in ADMIN_IDS:
        await update.message.reply_text(
            apply_te("❌ ဤ command သည် admin များသာ အသုံးပြုနိုင်သည်။"),
            parse_mode="HTML",
        )
        return

    SHOP_CLOSED = True
    await update.message.reply_text(CLOSE_MESSAGE, parse_mode="HTML")


async def open_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin only: /open — announces shop is open and disables closed auto-reply."""
    global SHOP_CLOSED
    user_id = update.effective_user.id

    if ADMIN_IDS and user_id not in ADMIN_IDS:
        await update.message.reply_text(
            apply_te("❌ ဤ command သည် admin များသာ အသုံးပြုနိုင်သည်။"),
            parse_mode="HTML",
        )
        return

    SHOP_CLOSED = False
    await update.message.reply_text(OPEN_MESSAGE, parse_mode="HTML")


async def auto_track_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    1. If shop is closed, auto-reply with closed notice (non-admins only).
    2. If message looks like a math expression (e.g. 2+2, 2x2), auto-calculate.
    3. If message contains MLBB IDs (6–12 digits), show copy button + scammer check.
    """
    if not update.message or not update.message.text:
        return

    user_id = update.effective_user.id if update.effective_user else None

    if SHOP_CLOSED and user_id not in ADMIN_IDS:
        await update.message.reply_text(CLOSED_AUTOREPLY, parse_mode="HTML")
        return

    text = update.message.text.strip()

    if MATH_PATTERN.match(text) and re.search(r"[+\-*/xX%]", text):
        result, info = evaluate_math(text)
        if info == "zero":
            await update.message.reply_text(apply_te("❌ သုညဖြင့် စားမရပါ။"), parse_mode="HTML")
        elif result is not None:
            await update.message.reply_text(
                apply_te(f"🧮 <b>{text}</b> = <b>{format_result(result)}</b>"),
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    make_icon_button(
                        "📋 Copy Result",
                        copy_text=CopyTextButton(text=str(result)),
                        style="primary",
                    )
                ]]),
            )
        return

    scammers = load_scammers()

    found_ids = MLBB_ID_PATTERN.findall(text)
    if not found_ids:
        return

    unique_ids = list(dict.fromkeys(found_ids))

    copy_payload = text.strip()[:256]
    reply_markup = InlineKeyboardMarkup([[
        make_icon_button(
            "📋 Copy",
            copy_text=CopyTextButton(text=copy_payload),
            style="primary",
        )
    ]])

    scammer_warnings = []
    for mlbb_id in unique_ids:
        if mlbb_id in scammers:
            scammer_warnings.append((mlbb_id, scammers[mlbb_id].get("reason", "")))

    if scammer_warnings:
        for mlbb_id, reason in scammer_warnings:
            await update.message.reply_text(
                build_scammer_message(mlbb_id, reason),
                parse_mode="HTML",
            )

    await update.message.reply_text(
        f"📋 <b>{text.strip()}</b>",
        parse_mode="HTML",
        reply_markup=reply_markup,
    )


def main() -> None:
    token = os.environ.get("BOT_TOKEN", "8655694454:AAGjeTRJxKCm7LN1nQiOQIGEcgeigWpS88s")
    application = Application.builder().token(token).build()

    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CallbackQueryHandler(button_callback))
    application.add_handler(CommandHandler("calc", calc_command))
    application.add_handler(CommandHandler("copy", copy_command))
    application.add_handler(CommandHandler("scammer", scammer_command))
    application.add_handler(CommandHandler("addscammer", addscammer_command))
    application.add_handler(CommandHandler("removescammer", removescammer_command))
    application.add_handler(CommandHandler("listscammers", listscammers_command))
    application.add_handler(CommandHandler("scammerlist", listscammers_command))
    application.add_handler(CommandHandler("close", close_command))
    application.add_handler(CommandHandler("open", open_command))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, auto_track_message)
    )

    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
