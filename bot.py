"""Section A web design and programming assignment link bot."""

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import psycopg2
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

BOT_TOKEN = os.environ["BOT_TOKEN"]
DATABASE_URL = os.environ["DATABASE_URL"]
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
ROSTER_PATH = Path(__file__).with_name("section_a_groups.json")
GROUPS = json.loads(ROSTER_PATH.read_text(encoding="utf-8"))["groups"]
STUDENT_IDS = {student_id for members in GROUPS.values() for student_id in members}
MAIN_KEYBOARD = ReplyKeyboardMarkup(
    [[KeyboardButton("👤 Individual"), KeyboardButton("👥 Group")], [KeyboardButton("🔎 See Others")]],
    resize_keyboard=True,
)


def db_connect():
    url = DATABASE_URL
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return psycopg2.connect(url)


def init_db():
    with db_connect() as conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS assignment_links (
                assignment_type TEXT NOT NULL CHECK (assignment_type IN ('individual', 'group')),
                assignment_key TEXT NOT NULL,
                student_id TEXT NOT NULL,
                github_url TEXT NOT NULL,
                submitter_telegram_id BIGINT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (assignment_type, assignment_key)
            )
        """)


def normalize_student_id(value: str) -> str:
    value = re.sub(r"\s+", "", value).upper()
    if re.fullmatch(r"\d{7}", value):
        return "BDU" + value
    if re.fullmatch(r"BDU\d{7}", value):
        return value
    return value


def parse_github_repo(value: str):
    raw = value.strip()
    if " " in raw or "\n" in raw:
        return None
    if raw.startswith("github.com/"):
        raw = "https://" + raw
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("https", "http") or parsed.netloc.lower() not in ("github.com", "www.github.com"):
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1]
    repo = re.sub(r"\.git$", "", repo, flags=re.IGNORECASE)
    if not re.fullmatch(r"[A-Za-z0-9-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
        return None
    return owner, repo, f"https://github.com/{owner}/{repo}"


def check_public_github_repo(value: str):
    repo = parse_github_repo(value)
    if not repo:
        return "invalid", None
    owner, name, canonical_url = repo
    api_url = f"https://api.github.com/repos/{owner}/{name}"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "SectionA-Assignment-Bot"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    request = Request(api_url, headers=headers)
    try:
        with urlopen(request, timeout=12) as response:
            details = json.loads(response.read().decode("utf-8"))
        if details.get("private") is True:
            return "private", None
        if details.get("private") is False:
            return "public", details.get("html_url", canonical_url)
        return "unavailable", None
    except HTTPError as error:
        if error.code == 404:
            return check_github_page(canonical_url)
        if error.code in (403, 429) or error.code >= 500:
            log.warning("GitHub API returned HTTP %s; trying repository page fallback", error.code)
            return check_github_page(canonical_url)
        log.warning("GitHub API returned HTTP %s", error.code)
        return "unavailable", None
    except (URLError, TimeoutError, ValueError, json.JSONDecodeError) as error:
        log.warning("GitHub API check failed (%s); trying repository page fallback", type(error).__name__)
        return check_github_page(canonical_url)


def check_github_page(canonical_url: str):
    """Fallback visibility check that does not use GitHub's REST API quota."""
    request = Request(canonical_url, headers={
        "Accept": "text/html",
        "User-Agent": "Mozilla/5.0 (compatible; SectionA-Assignment-Bot/1.0)",
    })
    try:
        with urlopen(request, timeout=15) as response:
            if response.status == 200:
                return "public", response.geturl().split("?", 1)[0].rstrip("/")
            log.warning("GitHub repository page returned HTTP %s", response.status)
            return "unavailable", None
    except HTTPError as error:
        if error.code == 404:
            return "not_found_or_private", None
        log.warning("GitHub repository page returned HTTP %s", error.code)
        return "unavailable", None
    except (URLError, TimeoutError) as error:
        log.warning("GitHub page fallback failed (%s)", type(error).__name__)
        return "unavailable", None


def get_existing(kind: str, key: str):
    with db_connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT student_id, github_url, submitter_telegram_id FROM assignment_links WHERE assignment_type=%s AND assignment_key=%s", (kind, key))
        return cur.fetchone()


def get_owned(telegram_id: int):
    with db_connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT assignment_type, assignment_key, github_url FROM assignment_links WHERE submitter_telegram_id=%s ORDER BY assignment_type, assignment_key", (telegram_id,))
        return cur.fetchall()


def save_link(kind: str, key: str, student_id: str, github_url: str, submitter_id: int, editing=False):
    with db_connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(7281946501)")
        cur.execute("SELECT submitter_telegram_id FROM assignment_links WHERE assignment_type=%s AND assignment_key=%s FOR UPDATE", (kind, key))
        row = cur.fetchone()
        if editing:
            if not row or row[0] != submitter_id:
                return "not_owner"
            cur.execute("UPDATE assignment_links SET student_id=%s, github_url=%s, updated_at=NOW() WHERE assignment_type=%s AND assignment_key=%s",
                        (student_id, github_url, kind, key))
        else:
            if row:
                return "exists"
            cur.execute("INSERT INTO assignment_links (assignment_type, assignment_key, student_id, github_url, submitter_telegram_id) VALUES (%s,%s,%s,%s,%s)",
                        (kind, key, student_id, github_url, submitter_id))
    return "saved"


def list_links(kind: str):
    with db_connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT assignment_key, github_url FROM assignment_links WHERE assignment_type=%s ORDER BY assignment_key", (kind,))
        return cur.fetchall()


def available_group_numbers():
    with db_connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT assignment_key FROM assignment_links WHERE assignment_type='group'")
        submitted = {row[0] for row in cur.fetchall()}
    return [number for number in sorted(GROUPS, key=int) if number not in submitted]


def edit_owned(kind: str, key: str, telegram_id: int, new_url: str):
    with db_connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(7281946501)")
        cur.execute("SELECT student_id, submitter_telegram_id FROM assignment_links WHERE assignment_type=%s AND assignment_key=%s FOR UPDATE", (kind, key))
        row = cur.fetchone()
        if not row or row[1] != telegram_id:
            return False
        cur.execute("UPDATE assignment_links SET github_url=%s, updated_at=NOW() WHERE assignment_type=%s AND assignment_key=%s", (new_url, kind, key))
        return True


def edit_keyboard(telegram_id: int):
    entries = get_owned(telegram_id)
    buttons = []
    for kind, key, _url in entries:
        label = f"Individual ({key})" if kind == "individual" else f"Group {key}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"edit:{kind}:{key}")])
    return InlineKeyboardMarkup(buttons) if buttons else None


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.effective_message.reply_text("Welcome! Submit your individual or group assignment GitHub repository, or browse links submitted by the class.", reply_markup=MAIN_KEYBOARD)


async def begin_submit(update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str):
    context.user_data.clear()
    context.user_data["kind"] = kind
    context.user_data["state"] = "student_id"
    await update.effective_message.reply_text("Enter your student ID:")


async def see_others(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Individual links", callback_data="browse:individual"),
                                      InlineKeyboardButton("Group links", callback_data="browse:group")]])
    await update.effective_message.reply_text("Which submissions do you want to see?", reply_markup=keyboard)


async def handle_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data.startswith("browse:"):
        kind = query.data.split(":", 1)[1]
        rows = await asyncio.to_thread(list_links, kind)
        if not rows:
            await query.message.reply_text("No links have been submitted in this category yet.")
        elif kind == "individual":
            await query.message.reply_text("👤 Individual assignment links\n\n" + "\n".join(url for _, url in rows), disable_web_page_preview=True)
        else:
            await query.message.reply_text("👥 Group assignment links\n\n" + "\n".join(f"Group {key}: {url}" for key, url in rows), disable_web_page_preview=True)
    elif query.data.startswith("edit:"):
        _, kind, key = query.data.split(":", 2)
        row = await asyncio.to_thread(get_existing, kind, key)
        if not row or row[2] != query.from_user.id:
            await query.message.reply_text("Only the original submitter can edit this link.")
            return
        context.user_data.update(state="edit_url", kind=kind, key=key)
        await query.message.reply_text("Send the new public GitHub repository link. Your current link stays active until the new link is confirmed public.")


async def submit_github_link(update: Update, context: ContextTypes.DEFAULT_TYPE, url: str, editing=False):
    result, canonical_url = await asyncio.to_thread(check_public_github_repo, url)
    if result == "private":
        await update.effective_message.reply_text("This GitHub repository is private. Change its visibility to public in GitHub, then send the link again.")
        return
    if result == "not_found_or_private":
        await update.effective_message.reply_text("I couldn't access this repository. Check that the link is correct and the repository exists. If it is private, change its visibility to public, then send the link again.")
        return
    if result == "invalid":
        await update.effective_message.reply_text("Please send a GitHub repository link like https://github.com/owner/repository.")
        return
    if result in ("rate_limited", "unavailable"):
        await update.effective_message.reply_text("I couldn't check this GitHub repository right now. Your current submission is unchanged; please try again later.")
        return

    if editing:
        saved = await asyncio.to_thread(edit_owned, context.user_data["kind"], context.user_data["key"], update.effective_user.id, canonical_url)
        if not saved:
            await update.effective_message.reply_text("Only the original submitter can edit this link.", reply_markup=MAIN_KEYBOARD)
            context.user_data.clear()
            return
    else:
        saved = await asyncio.to_thread(save_link, context.user_data["kind"], context.user_data["key"], context.user_data["student_id"], canonical_url, update.effective_user.id)
        if saved == "exists":
            await update.effective_message.reply_text("A link has already been submitted for this assignment. Use Edit My Link if you were the original submitter.", reply_markup=MAIN_KEYBOARD)
            context.user_data.clear()
            return
    context.user_data.clear()
    await update.effective_message.reply_text(f"✅ Public GitHub repository accepted: {canonical_url}", reply_markup=MAIN_KEYBOARD)
    keyboard = edit_keyboard(update.effective_user.id)
    if keyboard:
        await update.effective_message.reply_text("You can edit your submission:", reply_markup=keyboard)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.effective_message.text or "").strip()
    if text == "👤 Individual":
        await begin_submit(update, context, "individual")
        return
    if text == "👥 Group":
        context.user_data.clear()
        groups = await asyncio.to_thread(available_group_numbers)
        if not groups:
            await update.effective_message.reply_text("All groups have already submitted their links.", reply_markup=MAIN_KEYBOARD)
            return
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"Group {number}", callback_data=f"group:{number}")]
            for number in groups
        ])
        await update.effective_message.reply_text("Choose your group:", reply_markup=keyboard)
        return
    if text == "🔎 See Others":
        await see_others(update, context)
        return
    if text == "✏️ Edit My Link":
        keyboard = await asyncio.to_thread(edit_keyboard, update.effective_user.id)
        await update.effective_message.reply_text("Choose a submission to edit:" if keyboard else "You don't have a submission to edit yet.", reply_markup=keyboard or MAIN_KEYBOARD)
        return

    state = context.user_data.get("state")
    if state == "student_id":
        student_id = normalize_student_id(text)
        kind = context.user_data["kind"]
        if kind == "individual":
            if student_id not in STUDENT_IDS:
                await update.effective_message.reply_text("That ID isn't in the Section A student list. Check it and try again.")
                return
            key = student_id
        else:
            key = context.user_data["group"]
            if student_id not in GROUPS[key]:
                await update.effective_message.reply_text(f"That ID isn't listed in Group {key}. Check it and try again.")
                return
        existing = await asyncio.to_thread(get_existing, kind, key)
        if existing:
            await update.effective_message.reply_text("A link has already been submitted for this assignment. Use Edit My Link if you were the original submitter.", reply_markup=MAIN_KEYBOARD)
            context.user_data.clear()
            return
        context.user_data.update(state="github_url", key=key, student_id=student_id)
        await update.effective_message.reply_text("Send the GitHub repository link. The repository must be public.")
        return
    if state == "github_url":
        await submit_github_link(update, context, text)
        return
    if state == "edit_url":
        await submit_github_link(update, context, text, editing=True)
        return
    await update.effective_message.reply_text("Choose Individual, Group, or See Others below.", reply_markup=MAIN_KEYBOARD)


async def handle_group_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not query.data.startswith("group:"):
        await handle_callbacks(update, context)
        return
    group_number = query.data.split(":", 1)[1]
    if group_number not in GROUPS:
        await query.message.reply_text("I couldn't find that group. Start again with Group.")
        return
    context.user_data.update(kind="group", group=group_number, state="student_id")
    await query.message.reply_text(f"Enter your own student ID to verify you belong to Group {group_number}:")


def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(CallbackQueryHandler(handle_group_callback, pattern=r"^group:"))
    app.add_handler(CallbackQueryHandler(handle_callbacks))
    render_url = os.environ.get("RENDER_EXTERNAL_URL")
    if render_url:
        app.run_webhook(listen="0.0.0.0", port=int(os.environ.get("PORT", "10000")), url_path="webhook",
                        webhook_url=f"{render_url}/webhook", drop_pending_updates=True)
    else:
        app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
