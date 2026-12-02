"""Personal Bounty & Contest Tracker.

A local Streamlit app. Every bounty is stored in bounties.json beside this
file. Telegram settings are stored in config.json. A reminder is sent only
when you ask, or once a day while the app is open if that option is on.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime
from pathlib import Path

import streamlit as st

from telegram_notify import (
    TelegramError,
    load_config,
    save_config,
    send_deadline_reminders,
)

# Data file lives next to the app so the project folder is self-contained.
DATA_FILE = Path(__file__).parent / "bounties.json"
CONTENT_TYPES = ["Video", "Written", "Meme", "Article", "Feedback", "Other"]
CONTENT_ICONS = {
    "Video": ":material/videocam:",
    "Written": ":material/edit_note:",
    "Meme": ":material/mood:",
    "Article": ":material/article:",
    "Feedback": ":material/reviews:",
    "Other": ":material/category:",
}
PROGRESS_OPTIONS = ["In Progress", "Completed"]
RESULT_OPTIONS = ["Won", "Lost"]
SUBMISSION_OPTIONS = ["Not Submitted", "Submitted"]


def load_bounties() -> list[dict]:
    """Read the bounty list. A missing file means there is nothing saved yet."""
    if not DATA_FILE.exists():
        return []

    try:
        raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        st.error(f"Could not read {DATA_FILE.name}: {exc}")
        st.stop()

    if not isinstance(raw, list):
        st.error(f"{DATA_FILE.name} must contain a JSON list of bounties.")
        st.stop()

    return raw


def save_bounties(bounties: list[dict]) -> None:
    """Write the full list. A temp file is swapped in so a crash cannot truncate it."""
    temporary = DATA_FILE.with_suffix(".tmp")
    payload = json.dumps(bounties, indent=2, ensure_ascii=False) + "\n"
    temporary.write_text(payload, encoding="utf-8")
    temporary.replace(DATA_FILE)


def parse_deadline(value: str) -> date:
    """Turn a stored YYYY-MM-DD string into a date."""
    return datetime.strptime(value, "%Y-%m-%d").date()


def days_until(deadline_iso: str, today: date) -> int:
    """Whole days from today until the deadline. Negative means already past."""
    return (parse_deadline(deadline_iso) - today).days


def urgency(days_left: int) -> tuple[str, str]:
    """Map days remaining to the status emoji and a short label."""
    if days_left < 0:
        return "🔴", "Expired"
    if days_left <= 3:
        return "🟠", "Due in 0–3 days"
    if days_left <= 7:
        return "🟡", "Due in 4–7 days"
    return "🟢", "More than 7 days left"


def days_label(days_left: int) -> str:
    """Human-readable countdown used in the card header and details."""
    if days_left < 0:
        overdue = abs(days_left)
        unit = "day" if overdue == 1 else "days"
        return f"Expired {overdue} {unit} ago"
    if days_left == 0:
        return "Due today"
    if days_left == 1:
        return "1 day left"
    return f"{days_left} days left"


def _is_missing(value: object) -> bool:
    """True for None and for a float NaN left by older spreadsheet-style records."""
    return value is None or (isinstance(value, float) and value != value)


def display_text(value: object, default: str = "—") -> str:
    """Text for the page. Missing fields on older records stay blank, not 'nan'."""
    if _is_missing(value):
        return default
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return default
    return text


def display_winners(value: object) -> str:
    """Winner count for the card. Older records without the field show an em dash."""
    if value is None or value == "" or _is_missing(value):
        return "—"
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return "—"


def http_url(value: object) -> str:
    """Return an http(s) URL, or an empty string when the field is blank or not a link."""
    text = display_text(value, default="")
    if not text:
        return ""
    if text.startswith(("http://", "https://")):
        return text
    if " " not in text and "." in text:
        return f"https://{text}"
    return ""


def normalize_handle(raw: str) -> str:
    """Store handles with a leading @ so the list stays consistent."""
    handle = raw.strip()
    if not handle:
        return ""
    if not handle.startswith("@"):
        handle = f"@{handle.lstrip('@')}"
    return handle


def sort_by_deadline(bounties: list[dict]) -> list[dict]:
    """Nearest deadline first. A broken date sinks to the bottom."""
    def sort_key(bounty: dict) -> tuple[int, date]:
        try:
            return (0, parse_deadline(str(bounty.get("deadline") or "")))
        except (TypeError, ValueError):
            return (1, date.max)

    return sorted(bounties, key=sort_key)


def parse_amount(value: object) -> float | None:
    """Dollar amount stored on a win. Blank and bad values become None."""
    if value is None or value == "" or _is_missing(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def format_money(amount: float | None) -> str:
    """Show a win amount as dollars."""
    if amount is None:
        return "—"
    if amount == int(amount):
        return f"${int(amount):,}"
    return f"${amount:,.2f}"


def outcome_of(bounty: dict) -> tuple[str, str, float | None]:
    """Progress, result, and amount. Older status values still load."""
    progress = display_text(bounty.get("progress_status"), "")
    result = display_text(bounty.get("result"), "")
    amount = parse_amount(bounty.get("won_amount"))
    if progress not in PROGRESS_OPTIONS:
        legacy = display_text(bounty.get("status"), "In Progress")
        if legacy == "Won":
            progress, result = "Completed", "Won"
        elif legacy == "Lost":
            progress, result = "Completed", "Lost"
        else:
            progress, result = "In Progress", ""
    if progress != "Completed" or result not in RESULT_OPTIONS:
        return progress if progress in PROGRESS_OPTIONS else "In Progress", "", None
    if result != "Won":
        amount = None
    return "Completed", result, amount


def status_phrase(progress: str, result: str, amount: float | None) -> str:
    """Short label used in the list and on the card."""
    if progress != "Completed":
        return "In progress"
    if result == "Won":
        won = format_money(amount)
        return "Won" if won == "—" else f"Won · {won}"
    if result == "Lost":
        return "Lost"
    return "Completed"


def legacy_status(progress: str, result: str) -> str:
    """Keep the older status field aligned with the new progress and result."""
    if result == "Won":
        return "Won"
    if result == "Lost":
        return "Lost"
    if progress == "Completed":
        return "Submitted"
    return "In Progress"


def format_win_rate(wins: int, losses: int) -> str:
    """Wins / (wins + losses). An em dash means nothing has been decided yet."""
    decided = wins + losses
    if decided == 0:
        return "—"
    percent = wins / decided * 100
    rounded = round(percent, 1)
    if rounded == int(rounded):
        return f"{int(rounded)}%"
    return f"{rounded}%"


def prize_total(text: str) -> float:
    """Sum dollar amounts written in a prizes field. Text without a $ amount counts as zero."""
    total = 0.0
    for match in re.findall(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)", text or ""):
        total += float(match.replace(",", ""))
    return total


def campaign_pool(bounty: dict) -> float:
    """Prize pool for one campaign. Listed prize amounts are used when no pool was saved."""
    pool = parse_amount(bounty.get("prize_pool"))
    if pool:
        return pool
    return prize_total(display_text(bounty.get("prizes"), ""))


def summarize_bounties(bounties: list[dict], today: date) -> dict:
    """Counts for the dashboard. Recomputed from the saved list on every run."""
    wins = 0
    losses = 0
    submitted = 0
    active = 0
    pending = 0
    completed = 0
    upcoming = 0
    potential = 0.0
    earnings = 0.0
    by_type = {name: 0 for name in CONTENT_TYPES}

    for bounty in bounties:
        progress, result, won_amount = outcome_of(bounty)
        status, _link = submission_of(bounty)
        if status == "Submitted":
            submitted += 1
        if result == "Won":
            wins += 1
            if won_amount:
                earnings += won_amount
        elif result == "Lost":
            losses += 1
        if _is_active(bounty, today):
            active += 1
        if result in RESULT_OPTIONS:
            completed += 1
        if progress == "Completed" and result not in RESULT_OPTIONS:
            pending += 1
        potential += campaign_pool(bounty)
        if _is_upcoming(bounty, today):
            upcoming += 1

        content_type = display_text(bounty.get("content_type"), "Other")
        if content_type not in by_type:
            by_type[content_type] = 0
        by_type[content_type] += 1

    return {
        "total": len(bounties),
        "submitted": submitted,
        "wins": wins,
        "losses": losses,
        "win_rate": format_win_rate(wins, losses),
        "active": active,
        "pending": pending,
        "completed": completed,
        "upcoming": upcoming,
        "potential": potential,
        "earnings": earnings,
        "by_type": by_type,
    }


def add_bounty(
    project_name: str,
    handle: str,
    deadline: date,
    winner_count: int,
    prizes: str,
    content_type: str,
    contest_link: str,
    entry_link: str,
    notes: str,
    progress: str,
    result: str,
    won_amount: float | None,
    prize_pool: float | None = None,
) -> None:
    """Append one bounty and persist the file."""
    if progress not in PROGRESS_OPTIONS:
        progress = "In Progress"
    if progress != "Completed" or result not in RESULT_OPTIONS:
        result = ""
        won_amount = None
    elif result != "Won":
        won_amount = None

    bounties = load_bounties()
    bounties.append(
        {
            "id": str(uuid.uuid4()),
            "project_name": project_name.strip(),
            "handle": normalize_handle(handle),
            "deadline": deadline.isoformat(),
            "winner_count": int(winner_count),
            "prizes": prizes.strip(),
            "prize_pool": prize_pool if prize_pool else None,
            "content_type": content_type,
            "contest_link": http_url(contest_link),
            "entry_link": http_url(entry_link),
            "notes": notes.strip(),
            "progress_status": progress,
            "result": result,
            "won_amount": won_amount,
            "status": legacy_status(progress, result),
            "submission_status": "Not Submitted",
            "my_submission_link": "",
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
    )
    save_bounties(bounties)


def submission_of(bounty: dict) -> tuple[str, str]:
    """Submission choice and the link you saved. Older records count as not submitted."""
    status = display_text(bounty.get("submission_status"), "Not Submitted")
    if status not in SUBMISSION_OPTIONS:
        status = "Not Submitted"
    link = str(bounty.get("my_submission_link") or "").strip()
    if link.lower() == "nan":
        link = ""
    return status, link


def update_bounty(bounty_id: str, **fields: object) -> None:
    """Change saved fields on one bounty and write the file."""
    bounties = load_bounties()
    for item in bounties:
        if str(item.get("id")) == bounty_id:
            item.update(fields)
            break
    save_bounties(bounties)


def delete_bounty(bounty_id: str) -> None:
    """Remove one bounty by id and persist the file."""
    remaining = [item for item in load_bounties() if item.get("id") != bounty_id]
    save_bounties(remaining)


def _ensure_add_form() -> None:
    """Defaults for the add form. Set before the widgets so conditional fields can read them."""
    defaults = {
        "add_project": "",
        "add_handle": "",
        "add_deadline": date.today(),
        "add_winners": 1,
        "add_prizes": "",
        "add_prize_pool": 0.0,
        "add_content": CONTENT_TYPES[0],
        "add_contest": "",
        "add_entry": "",
        "add_notes": "",
        "add_progress": "In Progress",
        "add_result": "Won",
        "add_won_amount": 0.0,
        "add_error": "",
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def submit_new_bounty() -> None:
    """Save the sidebar form. Runs before the widgets are drawn again, so the fields can reset."""
    project_name = str(st.session_state.get("add_project") or "").strip()
    if not project_name:
        st.session_state.add_error = "Project name is required."
        return

    st.session_state.add_error = ""
    deadline = st.session_state.get("add_deadline") or date.today()
    if isinstance(deadline, datetime):
        deadline = deadline.date()

    add_bounty(
        project_name,
        str(st.session_state.get("add_handle") or ""),
        deadline,
        int(st.session_state.get("add_winners") or 0),
        str(st.session_state.get("add_prizes") or ""),
        str(st.session_state.get("add_content") or CONTENT_TYPES[0]),
        str(st.session_state.get("add_contest") or ""),
        str(st.session_state.get("add_entry") or ""),
        str(st.session_state.get("add_notes") or ""),
        "In Progress",
        "",
        None,
        float(st.session_state.get("add_prize_pool") or 0),
    )
    st.session_state.add_project = ""
    st.session_state.add_handle = ""
    st.session_state.add_deadline = date.today()
    st.session_state.add_winners = 1
    st.session_state.add_prizes = ""
    st.session_state.add_prize_pool = 0.0
    st.session_state.add_content = CONTENT_TYPES[0]
    st.session_state.add_contest = ""
    st.session_state.add_entry = ""
    st.session_state.add_notes = ""
    st.session_state.add_progress = "In Progress"
    st.session_state.add_result = "Won"
    st.session_state.add_won_amount = 0.0
    st.session_state.page = "active"
    st.session_state.just_added = project_name


NAV_ITEMS = (
    ("overview", "Home", ":material/home:"),
    ("all", "All Campaigns", ":material/grid_view:"),
    ("active", "Active Campaigns", ":material/progress_activity:"),
    ("submitted", "Submitted Campaigns", ":material/upload:"),
    ("upcoming", "Upcoming Deadlines", ":material/event:"),
    ("completed", "Completed Campaigns", ":material/verified:"),
    ("earnings", "My Total Earning", ":material/account_balance_wallet:"),
    ("settings", "Settings", ":material/settings:"),
)


def open_add_panel() -> None:
    """Open the add panel and close any campaign editor."""
    st.session_state.show_add = True
    st.session_state.edit_id = None


def close_add_panel() -> None:
    """Close the add panel without saving."""
    st.session_state.show_add = False
    st.session_state.add_error = ""


def save_add_panel() -> None:
    """Save the add form and close it when the project name is present."""
    submit_new_bounty()
    if not st.session_state.get("add_error"):
        st.session_state.show_add = False


def open_campaign(bounty_id: str) -> None:
    """Open one campaign's details."""
    st.session_state.edit_id = bounty_id
    st.session_state.show_add = False


def select_page(page_key: str) -> None:
    """Show one section and leave the add panel closed."""
    st.session_state.page = page_key
    st.session_state.show_add = False
    st.session_state.edit_id = None


def render_sidebar() -> None:
    """Compact navigation. The form lives in a side panel, not in this column."""
    if "page" not in st.session_state:
        st.session_state.page = "overview"
    with st.sidebar.container(key="brand_block", gap="small"):
        st.markdown(":material/token: **Bounty Tracker**")
        st.caption("Campaign workspace")
    page = st.session_state.page
    for key, label, icon in NAV_ITEMS:
        slot = st.sidebar.container(key="nav_current") if page == key else st.sidebar
        slot.button(
            label,
            icon=icon,
            key=f"nav_{key}",
            type="tertiary",
            width="stretch",
            on_click=select_page,
            args=(key,),
        )


def _render_add_fields() -> None:
    """Every field collected when a bounty is added."""
    st.text_input("Project Name", key="add_project")
    st.text_input("Social Handle", placeholder="@username", key="add_handle")
    st.date_input("Deadline", key="add_deadline")
    st.number_input("Number of Winners", min_value=0, step=1, key="add_winners")
    st.text_area("Prizes", height=80, placeholder="1st: $500\n2nd: $200", key="add_prizes")
    st.number_input(
        "Prize Pool ($)",
        min_value=0.0,
        step=1.0,
        format="%.2f",
        key="add_prize_pool",
        help="Total reward pool for this campaign. Leave 0 if you only list prizes above.",
    )
    st.selectbox("Content Type", CONTENT_TYPES, key="add_content")
    st.text_input(
        "Contest / Bounty Link",
        placeholder="https://example.com/contest",
        key="add_contest",
    )
    st.text_input(
        "Entry Submission Link",
        placeholder="https://example.com/submit",
        key="add_entry",
    )
    st.text_area("Notes / Keywords", height=80, key="add_notes")
    if st.session_state.add_error:
        st.error(st.session_state.add_error)
    save_col, cancel_col = st.columns(2)
    save_col.button("Save", type="primary", width="stretch", key="add_save", on_click=save_add_panel)
    cancel_col.button("Cancel", width="stretch", key="add_cancel", on_click=close_add_panel)


@st.dialog("Add bounty", width="large", position="right", on_dismiss=close_add_panel)
def add_bounty_dialog() -> None:
    """Slide-over form for a new campaign."""
    _ensure_add_form()
    st.caption("Saved on this machine in bounties.json.")
    _render_add_fields()


def _init_telegram_widgets(config: dict) -> None:
    """Load saved settings into the widgets once per browser session."""
    if "tg_token" not in st.session_state:
        st.session_state.tg_token = config.get("telegram_bot_token", "")
    if "tg_chat_id" not in st.session_state:
        st.session_state.tg_chat_id = config.get("telegram_chat_id", "")
    if "tg_daily" not in st.session_state:
        st.session_state.tg_daily = bool(config.get("daily_reminder"))


def _mark_reminded_today() -> None:
    """Remember that today's reminder already went out, without dropping the token."""
    config = load_config()
    config["last_reminder_date"] = date.today().isoformat()
    save_config(config)


def render_telegram_settings() -> None:
    """Sidebar fields for the bot token and chat ID, plus the notify button."""
    config = load_config()
    _init_telegram_widgets(config)

    with st.container(key="telegram_panel", gap="small"):
        st.markdown(":material/send: **Telegram Settings**")
        st.caption("Saved in config.json and loaded again each time the app starts.")
        _render_telegram_form(config)


def _render_telegram_form(config: dict) -> None:
    """Token, chat ID, and the notify button. Kept together under the Telegram heading."""
    with st.form("telegram_settings"):
        st.text_input("Bot Token", type="password", key="tg_token")
        st.text_input("Chat ID", key="tg_chat_id", placeholder="123456789")
        st.checkbox("Daily reminder while this app is open", key="tg_daily")
        st.caption("Checks about once an hour and sends at most one reminder each day.")
        saved = st.form_submit_button("Save Telegram settings", width="stretch")

    if saved:
        save_config(
            {
                "telegram_bot_token": st.session_state.tg_token,
                "telegram_chat_id": st.session_state.tg_chat_id,
                "daily_reminder": st.session_state.tg_daily,
                "last_reminder_date": config.get("last_reminder_date", ""),
            }
        )
        st.success("Telegram settings saved.")

    if st.button("Send Deadline Reminders", width="stretch"):
        _notify_now()

    last_check = load_config().get("last_reminder_date")
    if last_check:
        st.caption(f"Last reminder sent: {last_check}")


def _upcoming_for_reminders(today: date) -> list[dict]:
    """Campaigns that are in Upcoming Deadlines right now."""
    return [bounty for bounty in load_bounties() if _is_upcoming(bounty, today)]


def _notify_now() -> None:
    """Send reminders for the saved settings and record the day on success."""
    config = load_config()
    token = str(config.get("telegram_bot_token") or "").strip()
    chat_id = str(config.get("telegram_chat_id") or "").strip()
    if not token or not chat_id:
        st.error("Save a bot token and chat ID first.")
        return

    today = date.today()
    try:
        sent = send_deadline_reminders(token, chat_id, _upcoming_for_reminders(today), today)
    except TelegramError as exc:
        st.error(str(exc))
        return

    if sent == 0:
        st.info("No campaigns are in Upcoming Deadlines right now.")
        return

    _mark_reminded_today()
    label = "bounty" if sent == 1 else "bounties"
    st.success(f"Sent a reminder for {sent} {label}.")


@st.fragment(run_every="1h")
def run_daily_reminder() -> None:
    """While the app stays open, send today's due-soon list once."""
    config = load_config()
    if not config.get("daily_reminder"):
        return
    if config.get("last_reminder_date") == date.today().isoformat():
        return

    token = str(config.get("telegram_bot_token") or "").strip()
    chat_id = str(config.get("telegram_chat_id") or "").strip()
    if not token or not chat_id:
        return

    try:
        sent = send_deadline_reminders(
            token, chat_id, _upcoming_for_reminders(date.today()), date.today()
        )
    except TelegramError:
        # The next hourly check tries again. The manual button shows the error.
        return

    if sent == 0:
        return

    _mark_reminded_today()
    label = "bounty" if sent == 1 else "bounties"
    st.toast(f"Daily reminder sent for {sent} {label}.")


def persist_outcome(bounty_id: str) -> None:
    """Write progress, result, and amount so the statistics recount on the next run."""
    progress = st.session_state.get(f"progress-{bounty_id}", "In Progress")
    if progress not in PROGRESS_OPTIONS:
        return

    result = ""
    amount = None
    if progress == "Completed":
        result = str(st.session_state.get(f"result-{bounty_id}") or "Won")
        if result not in RESULT_OPTIONS:
            result = "Won"
        if result == "Won":
            amount = float(st.session_state.get(f"amount-{bounty_id}") or 0)

    bounties = load_bounties()
    for bounty in bounties:
        if str(bounty.get("id")) != bounty_id:
            continue
        bounty["progress_status"] = progress
        bounty["result"] = result
        bounty["won_amount"] = amount
        bounty["status"] = legacy_status(progress, result)
        save_bounties(bounties)
        return


def inject_styles() -> None:
    """Dark dashboard styling. Selectors only target keys this app sets."""
    st.html(
        """
        <style>
        .st-key-app_header h2 {
            letter-spacing: -0.035em;
            margin-bottom: 0.1rem;
        }
        .st-key-brand_block {
            padding-bottom: 0.35rem;
            margin-bottom: 0.2rem;
        }
        .st-key-brand_block p {
            letter-spacing: -0.02em;
            text-align: left;
        }
        [class*="st-key-nav_"] {
            margin-top: 0.05rem;
        }
        [class*="st-key-nav_"] button {
            width: 100% !important;
            display: flex !important;
            justify-content: flex-start !important;
            text-align: left !important;
            background: transparent !important;
            border: 1px solid transparent !important;
            box-shadow: none !important;
            color: #94A3B8 !important;
            padding-left: 0.55rem !important;
            border-radius: 10px !important;
            transition: color 180ms ease, background-color 180ms ease, border-color 180ms ease;
        }
        [class*="st-key-nav_"] button > div {
            justify-content: flex-start !important;
            width: 100%;
        }
        [class*="st-key-nav_"] button:hover {
            color: #F1F5F9 !important;
            background: #151E27 !important;
            border-color: #25313A !important;
        }
        .st-key-nav_current button,
        .st-key-nav_current button:hover {
            color: #10B981 !important;
            font-weight: 600;
            background: rgba(16, 185, 129, 0.12) !important;
            border-color: rgba(16, 185, 129, 0.45) !important;
        }
        [class*="st-key-stat_"] {
            background: #111820;
            border: 1px solid #25313A !important;
            border-radius: 16px !important;
            box-shadow: 0 1px 0 rgba(255, 255, 255, 0.03), 0 12px 28px rgba(0, 0, 0, 0.28);
        }
        [class*="st-key-campaign_"] {
            background: #111820;
            border: 1px solid #25313A !important;
            border-radius: 16px !important;
            box-shadow: 0 10px 28px rgba(0, 0, 0, 0.22);
            transition: border-color 180ms ease, box-shadow 180ms ease;
        }
        [class*="st-key-campaign_"]:hover {
            border-color: #10B981 !important;
            box-shadow: 0 0 0 1px rgba(16, 185, 129, 0.28), 0 14px 32px rgba(0, 0, 0, 0.32);
        }
        [class*="st-key-wonamt_"] p {
            margin: 0.15rem 0 0;
            font-size: 1.75rem;
            font-weight: 700;
            line-height: 1.1;
            letter-spacing: -0.03em;
            color: #10B981;
        }
        .st-key-empty_state {
            background: #111820;
            border: 1px dashed #25313A;
            border-radius: 16px;
            padding: 1.75rem 1.15rem;
        }
        .st-key-telegram_panel {
            background: #111820;
            border: 1px solid #25313A;
            border-radius: 16px;
            padding: 1.15rem 1.2rem 0.35rem;
            box-shadow: 0 10px 28px rgba(0, 0, 0, 0.22);
        }
        </style>
        """
    )


def _metric_card(key: str, icon: str, label: str, value, help_text: str | None = None) -> None:
    """One compact overview figure."""
    with st.container(border=True, key=key):
        st.caption(f"{icon}  {label}")
        st.metric(label, value, label_visibility="collapsed", help=help_text)


def render_dashboard(stats: dict) -> None:
    """Campaign figures, all counted from the saved list."""
    with st.grid(3, gap="small"):
        _metric_card("stat_total", ":material/layers:", "Total Campaigns", stats["total"])
        _metric_card(
            "stat_submitted",
            ":material/send:",
            "Submitted Campaigns",
            stats["submitted"],
            "Every campaign marked Submitted, including ones already Won or Lost.",
        )
        _metric_card(
            "stat_wins",
            ":material/emoji_events:",
            "Total Campaigns Won",
            stats["wins"],
            "Every campaign whose result is Won.",
        )
        _metric_card(
            "stat_active",
            ":material/progress_activity:",
            "Active Campaigns",
            stats["active"],
            "Deadline is today or later, and progress is not Completed.",
        )
        _metric_card(
            "stat_rewards",
            ":material/payments:",
            "Total Potential Rewards",
            format_money(stats["potential"]) if stats["potential"] else "$0",
            "Sum of the prize pool on every saved campaign. When no prize pool is saved, dollar amounts written in prizes are used.",
        )
        _metric_card(
            "stat_completed",
            ":material/verified:",
            "Completed Campaigns",
            stats["completed"],
        )
        _metric_card(
            "stat_earnings",
            ":material/account_balance_wallet:",
            "My Total Earning",
            format_money(stats["earnings"]) if stats["earnings"] else "$0",
            "Sum of Won Amount on every campaign marked Won.",
        )
        _metric_card(
            "stat_rate",
            ":material/percent:",
            "Win Rate",
            stats["win_rate"],
            "Wins divided by wins plus losses.",
        )
        _metric_card(
            "stat_upcoming",
            ":material/event:",
            "Upcoming Deadlines",
            stats["upcoming"],
            "Active campaigns ending today or within the next 3 days. Submitted campaigns are left out.",
        )


def _render_outcome_editor(
    bounty_id: str,
    progress: str,
    result: str,
    won_amount: float | None,
    phrase: str,
) -> None:
    """Progress, then result, then amount. Later fields appear only when the choice needs them."""
    progress_key = f"progress-{bounty_id}"
    result_key = f"result-{bounty_id}"
    amount_key = f"amount-{bounty_id}"
    if progress_key not in st.session_state:
        st.session_state[progress_key] = progress
    if result_key not in st.session_state:
        st.session_state[result_key] = result if result in RESULT_OPTIONS else "Won"
    if amount_key not in st.session_state:
        st.session_state[amount_key] = 0.0 if won_amount is None else float(won_amount)

    st.markdown(f"**Status:** {phrase}")
    progress_col, result_col, amount_col = st.columns(3)
    with progress_col:
        st.selectbox(
            "Progress Status",
            PROGRESS_OPTIONS,
            key=progress_key,
            on_change=persist_outcome,
            args=(bounty_id,),
        )
    if st.session_state[progress_key] != "Completed":
        return
    with result_col:
        st.selectbox(
            "Result",
            RESULT_OPTIONS,
            key=result_key,
            on_change=persist_outcome,
            args=(bounty_id,),
        )
    if st.session_state[result_key] != "Won":
        return
    with amount_col:
        st.number_input(
            "Won Amount ($)",
            min_value=0.0,
            step=1.0,
            format="%.2f",
            key=amount_key,
            on_change=persist_outcome,
            args=(bounty_id,),
        )


def _participation_badge(bounty: dict, today: date) -> None:
    """All Campaigns label: Won or Lost once decided, Live while the deadline is open, otherwise the submission choice."""
    _progress, result, _amount = outcome_of(bounty)
    if result == "Won":
        st.badge("Won", icon=":material/emoji_events:", color="green")
        return
    if result == "Lost":
        st.badge("Lost", icon=":material/close:", color="red")
        return
    remaining = _deadline_offset(bounty, today)
    if remaining is not None and remaining >= 0:
        st.badge("Live", icon=":material/sensors:", color="orange")
        return
    status, _link = submission_of(bounty)
    if status == "Submitted":
        st.badge("Submitted", icon=":material/task_alt:", color="blue")
        return
    st.badge("Not submitted", icon=":material/pending:", color="gray")


def _result_badge(progress: str, result: str) -> None:
    """Colored status pill for a bounty card."""
    if result == "Won":
        st.badge("Won", icon=":material/emoji_events:", color="green")
    elif result == "Lost":
        st.badge("Lost", icon=":material/close:", color="red")
    elif progress == "Completed":
        st.badge("Result pending", icon=":material/hourglass_empty:", color="orange")
    else:
        st.badge("In progress", icon=":material/progress_activity:", color="gray")


def _deadline_badge(valid: bool, days_left: int, countdown: str, deadline_text: str) -> None:
    """Deadline pill. Color follows how close the date is."""
    if not valid:
        st.badge(deadline_text or "Invalid date", icon=":material/error:", color="red")
        return
    if days_left < 0:
        color, icon = "red", ":material/event_busy:"
    elif days_left <= 3:
        color, icon = "orange", ":material/schedule:"
    elif days_left <= 7:
        color, icon = "yellow", ":material/event:"
    else:
        color, icon = "green", ":material/event_available:"
    st.badge(f"{deadline_text} · {countdown}", icon=icon, color=color)


def _campaign_timing(bounty: dict, today: date) -> tuple[bool, int, str, str, str, str]:
    """Deadline pieces used by cards and filters."""
    deadline_raw = str(bounty.get("deadline") or "")
    try:
        remaining = days_until(deadline_raw, today)
        _emoji, deadline_status = urgency(remaining)
        return True, remaining, days_label(remaining), parse_deadline(deadline_raw).strftime("%b %d, %Y"), _emoji, deadline_status
    except ValueError:
        return False, 0, "Deadline could not be read", deadline_raw or "—", "🔴", "Invalid date"


def _deadline_offset(bounty: dict, today: date) -> int | None:
    """Days until the deadline. None when the date cannot be read."""
    valid, remaining, _countdown, _text, _emoji, _status = _campaign_timing(bounty, today)
    if not valid:
        return None
    return remaining


def _is_active(bounty: dict, today: date) -> bool:
    """Deadline has not passed, and progress is not Completed."""
    progress, _result, _amount = outcome_of(bounty)
    remaining = _deadline_offset(bounty, today)
    return progress != "Completed" and remaining is not None and remaining >= 0


def _is_upcoming(bounty: dict, today: date) -> bool:
    """Active campaigns ending today, or in 1, 2, or 3 days. Submitted ones stay out."""
    status, _link = submission_of(bounty)
    if status == "Submitted":
        return False
    remaining = _deadline_offset(bounty, today)
    return _is_active(bounty, today) and remaining is not None and 0 <= remaining <= 3


def _matches_page(bounty: dict, page: str, today: date) -> bool:
    """Which saved campaigns belong on the current navigation view."""
    if page == "active":
        return _is_active(bounty, today)
    if page == "completed":
        _progress, result, _amount = outcome_of(bounty)
        return result in RESULT_OPTIONS
    if page == "upcoming":
        return _is_upcoming(bounty, today)
    if page == "submitted":
        status, _link = submission_of(bounty)
        _progress, result, _amount = outcome_of(bounty)
        return status == "Submitted" and result not in RESULT_OPTIONS
    if page == "earnings":
        _progress, result, _amount = outcome_of(bounty)
        return result == "Won"
    return True


def _filter_campaigns(bounties: list[dict], today: date, page: str) -> list[dict]:
    """Search, status, content type, and view filters. Sort stays by deadline."""
    query = str(st.session_state.get("campaign_search") or "").strip().lower()
    status_filter = st.session_state.get("campaign_status") or "All"
    type_filter = st.session_state.get("campaign_type") or "All"
    farthest = st.session_state.get("campaign_sort") == "Farthest deadline"
    chosen = []
    for bounty in bounties:
        if page != "overview" and not _matches_page(bounty, page, today):
            continue
        if page == "overview" and not _matches_page(bounty, "upcoming", today):
            continue
        progress, result, _amount = outcome_of(bounty)
        content_type = display_text(bounty.get("content_type"), "Other")
        if _status_filters(status_filter):
            matched_status = (
                ("In Progress" in status_filter and progress == "In Progress")
                or ("Completed" in status_filter and progress == "Completed")
                or ("Won" in status_filter and result == "Won")
                or ("Lost" in status_filter and result == "Lost")
            )
            if not matched_status:
                continue
        if _status_filters(type_filter) and content_type not in type_filter:
            continue
        if query:
            haystack = " ".join(
                display_text(bounty.get(key), "")
                for key in ("project_name", "handle", "notes", "prizes", "content_type")
            ).lower()
            if query not in haystack:
                continue
        chosen.append(bounty)
    if farthest:
        return list(reversed(chosen))
    return chosen


def _persist_dialog_submission(bounty_id: str) -> None:
    """Save submission choices made from the campaign panel."""
    status = st.session_state.get(f"dlg_sub_{bounty_id}", "Not Submitted")
    if status not in SUBMISSION_OPTIONS:
        status = "Not Submitted"
    link_key = f"dlg_link_{bounty_id}"
    if status != "Submitted":
        link = ""
        st.session_state[link_key] = ""
    elif link_key in st.session_state:
        raw_link = str(st.session_state.get(link_key) or "").strip()
        link = http_url(raw_link) or raw_link
    else:
        current = next((item for item in load_bounties() if str(item.get("id")) == bounty_id), None)
        link = submission_of(current or {})[1]
    update_bounty(bounty_id, submission_status=status, my_submission_link=link)
    st.session_state[f"sub_status_{bounty_id}"] = status
    st.session_state[f"sub_link_{bounty_id}"] = link


def _persist_submission(bounty_id: str) -> None:
    """Save the card's Submitted choice and, when present, your submission link."""
    status = st.session_state.get(f"sub_status_{bounty_id}", "Not Submitted")
    if status not in SUBMISSION_OPTIONS:
        status = "Not Submitted"
    raw_link = str(st.session_state.get(f"sub_link_{bounty_id}") or "").strip()
    link = http_url(raw_link) or raw_link
    update_bounty(bounty_id, submission_status=status, my_submission_link=link)


def render_campaign_card(
    bounty: dict,
    today: date,
    show_submission: bool = False,
    show_status: bool = True,
    show_participation: bool = False,
    show_submitted_label: bool = False,
    show_won_headline: bool = False,
) -> None:
    """Compact campaign card. Details stay one click away."""
    bounty_id = str(bounty.get("id") or uuid.uuid4())
    project_name = display_text(bounty.get("project_name"), "Untitled")
    handle = display_text(bounty.get("handle"))
    content_type = display_text(bounty.get("content_type"), "Other")
    prizes = display_text(bounty.get("prizes"))
    valid, remaining, countdown, deadline_text, _emoji, _status = _campaign_timing(bounty, today)
    progress, result, won_amount = outcome_of(bounty)
    submission_status, submission_link = submission_of(bounty)
    icon = CONTENT_ICONS.get(content_type, CONTENT_ICONS["Other"])
    reward = format_money(won_amount) if result == "Won" and won_amount is not None else prizes
    card_key = "campaign_" + "".join(character for character in bounty_id if character.isalnum())
    status_key = f"sub_status_{bounty_id}"
    link_key = f"sub_link_{bounty_id}"
    if show_submission and status_key not in st.session_state:
        st.session_state[status_key] = submission_status
    with st.container(border=True, key=card_key):
        if show_submission:
            st.selectbox(
                "Submission",
                SUBMISSION_OPTIONS,
                key=status_key,
                on_change=_persist_submission,
                args=(bounty_id,),
            )
            if st.session_state.get(status_key) == "Submitted":
                if link_key not in st.session_state:
                    st.session_state[link_key] = submission_link
                st.text_input(
                    "My Submission Link",
                    key=link_key,
                    placeholder="https://your-content-link",
                    on_change=_persist_submission,
                    args=(bounty_id,),
                )
        if show_won_headline and result == "Won":
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(f"**{project_name}**")
                st.badge("Won", icon=":material/emoji_events:", color="green")
            with st.container(key=f"wonamt_{card_key}"):
                st.markdown(format_money(won_amount))
        else:
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(f"**{project_name}**")
                if show_participation:
                    _participation_badge(bounty, today)
                elif show_submitted_label and submission_status == "Submitted":
                    st.badge("Submitted", icon=":material/task_alt:", color="blue")
                elif show_status:
                    _result_badge(progress, result)
        st.caption(handle if handle != "—" else "No handle saved")
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.markdown(f"{icon} {content_type}")
            _deadline_badge(valid, remaining, countdown, deadline_text)
        if show_won_headline and result == "Won":
            st.caption(f"Reward · {prizes}")
        else:
            st.caption(f"Reward · {reward}")
        prize_pool = parse_amount(bounty.get("prize_pool"))
        if prize_pool:
            st.caption(f"Prize pool · {format_money(prize_pool)}")
        if submission_status == "Submitted" and submission_link:
            href = http_url(submission_link)
            if href:
                st.link_button("My Submission Link", href, width="stretch")
            else:
                st.markdown(f"**My Submission Link:** {submission_link}")
        st.button(
            "Manage",
            key=f"manage-{bounty_id}",
            width="stretch",
            on_click=open_campaign,
            args=(bounty_id,),
        )


@st.dialog("Campaign", width="large", position="right")
def campaign_dialog(bounty_id: str) -> None:
    """Status, links, notes, and delete for one saved campaign."""
    bounty = next((item for item in load_bounties() if str(item.get("id")) == bounty_id), None)
    if bounty is None:
        st.warning("This campaign is no longer in the saved file.")
        if st.button("Close", key="close_missing"):
            st.session_state.edit_id = None
            st.rerun()
        return

    today = date.today()
    project_name = display_text(bounty.get("project_name"), "Untitled")
    handle = display_text(bounty.get("handle"))
    content_type = display_text(bounty.get("content_type"), "Other")
    prizes = display_text(bounty.get("prizes"))
    notes = display_text(bounty.get("notes"))
    winners = display_winners(bounty.get("winner_count"))
    contest_href = http_url(bounty.get("contest_link"))
    entry_href = http_url(bounty.get("entry_link"))
    valid, remaining, countdown, deadline_text, emoji, deadline_status = _campaign_timing(bounty, today)
    progress, result, won_amount = outcome_of(bounty)
    phrase = status_phrase(progress, result, won_amount)

    st.markdown(f"### {project_name}")
    page = st.session_state.get("page")
    hide_progress = page == "all"
    if not hide_progress:
        if page != "active":
            _render_outcome_editor(bounty_id, progress, result, won_amount, phrase)
        sub_status, sub_link = submission_of(bounty)
        dlg_status = f"dlg_sub_{bounty_id}"
        dlg_link = f"dlg_link_{bounty_id}"
        if page != "submitted":
            if dlg_status not in st.session_state:
                st.session_state[dlg_status] = sub_status
            st.selectbox(
                "Submission",
                SUBMISSION_OPTIONS,
                key=dlg_status,
                on_change=_persist_dialog_submission,
                args=(bounty_id,),
            )
            if st.session_state.get(dlg_status) == "Submitted":
                if dlg_link not in st.session_state:
                    st.session_state[dlg_link] = sub_link
                st.text_input(
                    "My Submission Link",
                    key=dlg_link,
                    placeholder="https://your-content-link",
                    on_change=_persist_dialog_submission,
                    args=(bounty_id,),
                )
    st.markdown(f"**Deadline:** {emoji} {deadline_text} · {countdown if valid else deadline_status}")
    st.markdown(f"**Handle:** {handle}")
    st.markdown(f"**Content type:** {content_type}")
    st.markdown(f"**Number of winners:** {winners}")
    st.markdown("**Prizes**")
    st.write(prizes)
    prize_pool = parse_amount(bounty.get("prize_pool"))
    st.markdown(f"**Prize Pool:** {format_money(prize_pool) if prize_pool else '—'}")
    if contest_href:
        st.link_button("Contest / Bounty Link", contest_href, width="stretch")
    else:
        st.markdown("**Contest / Bounty Link:** —")
    if entry_href:
        st.link_button("Entry Submission Link", entry_href, width="stretch")
    else:
        st.markdown("**Entry Submission Link:** —")
    saved_status, my_link = submission_of(bounty)
    if page == "submitted":
        shown_status = saved_status
    else:
        shown_status = st.session_state.get(f"dlg_sub_{bounty_id}", saved_status)
        if shown_status != "Submitted":
            my_link = ""
    my_href = http_url(my_link)
    if not hide_progress and shown_status == "Submitted" and my_href:
        st.link_button("My Submission Link", my_href, width="stretch")
    elif not hide_progress and shown_status == "Submitted" and my_link:
        st.markdown(f"**My Submission Link:** {my_link}")
    st.markdown("**Notes / Keywords**")
    st.write(notes)
    if st.button("Delete", key=f"delete-{bounty_id}", type="secondary"):
        delete_bounty(bounty_id)
        st.session_state.edit_id = None
        st.rerun()


def _status_filters(value: object) -> list:
    """Selected filter values. Older single-choice values count as no extra filter."""
    if isinstance(value, list):
        return value
    return []


def _clear_campaign_filters() -> None:
    """Drop every toolbar choice so the section shows its full list again."""
    st.session_state.campaign_search = ""
    st.session_state.campaign_status = []
    st.session_state.campaign_type = []
    st.session_state.campaign_sort = "Nearest deadline"
    st.session_state.campaign_view = "Grid"


def _render_toolbar() -> None:
    """Search stays visible. Status, type, sort, and view stay inside the filter button."""
    if not isinstance(st.session_state.get("campaign_status"), list):
        st.session_state.campaign_status = []
    if not isinstance(st.session_state.get("campaign_type"), list):
        st.session_state.campaign_type = []
    if st.session_state.get("campaign_sort") not in ("Nearest deadline", "Farthest deadline"):
        st.session_state.campaign_sort = "Nearest deadline"
    if st.session_state.get("campaign_view") not in ("Grid", "List"):
        st.session_state.campaign_view = "Grid"
    if "campaign_search" not in st.session_state:
        st.session_state.campaign_search = ""

    chosen = len(st.session_state.campaign_status) + len(st.session_state.campaign_type)
    label = "Filters" if chosen == 0 else f"Filters · {chosen}"
    search_col, filter_col = st.columns([4, 1], vertical_alignment="bottom")
    search_col.text_input("Search campaigns", key="campaign_search", placeholder="Name, handle, notes")
    with filter_col.popover(label, icon=":material/filter_alt:", width="stretch"):
        st.pills(
            "Status",
            ["In Progress", "Completed", "Won", "Lost"],
            selection_mode="multi",
            key="campaign_status",
            width="stretch",
        )
        st.pills(
            "Content type",
            list(CONTENT_TYPES),
            selection_mode="multi",
            key="campaign_type",
            width="stretch",
        )
        st.segmented_control(
            "Sort",
            ["Nearest deadline", "Farthest deadline"],
            key="campaign_sort",
            required=True,
            width="stretch",
        )
        st.segmented_control(
            "View",
            ["Grid", "List"],
            key="campaign_view",
            required=True,
            width="stretch",
        )
        st.button("Clear filters", key="clear_campaign_filters", on_click=_clear_campaign_filters, width="stretch")


def _render_campaigns(bounties: list[dict], today: date, page: str) -> None:
    """Filtered campaign board for the current page."""
    shown = _filter_campaigns(bounties, today, page)
    if not shown:
        with st.container(key="empty_state"):
            st.markdown("**No campaigns to show**")
            if not bounties:
                st.caption("Add a bounty to start the workspace. Nothing is stored until you save.")
            else:
                st.caption("Nothing in this view matches the current search or filters.")
        return
    show_submission = False
    show_status = page not in ("active", "all")
    show_participation = page == "all"
    show_submitted_label = page == "active"
    show_won_headline = page in ("all", "completed")
    if st.session_state.get("campaign_view") == "List":
        for bounty in shown:
            render_campaign_card(
                bounty,
                today,
                show_submission,
                show_status,
                show_participation,
                show_submitted_label,
                show_won_headline,
            )
        return
    with st.grid(3, gap="small"):
        for bounty in shown:
            render_campaign_card(
                bounty,
                today,
                show_submission,
                show_status,
                show_participation,
                show_submitted_label,
                show_won_headline,
            )


def _render_header() -> None:
    """Workspace title, date, and the add action."""
    title_col, action_col = st.columns([4, 1], vertical_alignment="center")
    with title_col:
        with st.container(key="app_header"):
            st.markdown("## Your Campaign Workspace")
            st.caption("Track your campaigns, deadlines, and rewards in one place.")
            st.caption(date.today().strftime("%A, %B %d, %Y"))
    with action_col:
        st.button(
            "Add New Bounty",
            type="primary",
            width="stretch",
            icon=":material/add:",
            key="header_add",
            on_click=open_add_panel,
        )


def main() -> None:
    st.set_page_config(
        page_title="Bounty Tracker",
        page_icon=":material/token:",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    inject_styles()
    render_sidebar()
    run_daily_reminder()
    _render_header()

    if st.session_state.get("just_added"):
        st.success("Saved successfully.")
        st.session_state.just_added = ""

    today = date.today()
    bounties = sort_by_deadline(load_bounties())
    page = st.session_state.get("page", "overview")

    if page == "overview":
        render_dashboard(summarize_bounties(bounties, today))
        st.markdown("#### Upcoming deadlines")
        st.caption("Active campaigns ending today or within the next 3 days. Submitted campaigns are left out.")
        _render_campaigns(bounties, today, "overview")
    elif page == "settings":
        st.markdown("#### Settings")
        render_telegram_settings()
    else:
        titles = {
            "all": "All campaigns",
            "active": "Active campaigns",
            "submitted": "Submitted campaigns",
            "upcoming": "Upcoming deadlines",
            "completed": "Completed campaigns",
            "earnings": "My Total Earning",
        }
        captions = {
            "all": "Won or Lost after you decide the result. A win also shows the amount. Open campaigns show Live. After the deadline, Submitted or Not submitted.",
            "active": "Deadline is today or later, and progress is not Completed.",
            "submitted": "Marked Submitted, until you declare Won or Lost.",
            "upcoming": "Active campaigns ending today or within the next 3 days. Submitted campaigns are left out.",
            "completed": "Shown after you declare Won or Lost.",
            "earnings": "Sum of Won Amount on every campaign marked Won.",
        }
        st.markdown(f"#### {titles.get(page, 'Campaigns')}")
        if page in captions:
            st.caption(captions[page])
        if page == "earnings":
            earned = summarize_bounties(bounties, today)["earnings"]
            _metric_card(
                "stat_earnings_page",
                ":material/account_balance_wallet:",
                "My Total Earning",
                format_money(earned) if earned else "$0",
            )
        _render_toolbar()
        _render_campaigns(bounties, today, page)

    if st.session_state.get("show_add"):
        add_bounty_dialog()
    elif st.session_state.get("edit_id"):
        campaign_dialog(st.session_state.edit_id)


if __name__ == "__main__":
    main()
