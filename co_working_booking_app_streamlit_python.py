# co_working_booking_app_streamlit_python.py
# Ezmo International Co-working Space — Streamlit Booking App

import os
import smtplib
import sqlite3
from contextlib import closing
from datetime import datetime, date, time, timedelta
import calendar
import pandas as pd
import streamlit as st
from email.message import EmailMessage

# =========================================================
# ============== AUTH + SECRETS UTILITIES =================
# =========================================================

def _get_secret(path, default=""):
    """
    Read a value from Streamlit secrets using either a flat key ("APP_USER")
    or a "section.key" path ("email.user"). Returns default if not found.
    """
    try:
        if "." in path:
            sect, key = path.split(".", 1)
            return st.secrets[sect][key]
        return st.secrets[path]
    except Exception:
        return default

def auth_gate():
    """
    Simple username/password login screen using Streamlit secrets.
    Required secrets in .streamlit/secrets.toml:
      APP_USER="Ezmo"
      APP_PASS="Safasgm"
    """
    app_user = _get_secret("APP_USER", "")
    app_pass = _get_secret("APP_PASS", "")

    # If not set, allow through (useful for local dev without secrets)
    if not app_user or not app_pass:
        return

    if not st.session_state.get("authed", False):
        st.title("🔒 Login to Ezmo")
        u = st.text_input("Username", key="login_user")
        p = st.text_input("Password", type="password", key="login_pass")
        if st.button("Sign in", key="login_btn"):
            if u == app_user and p == app_pass:
                st.session_state.authed = True
                st.rerun()
            else:
                st.error("Invalid username or password.")
        st.stop()  # Stop rendering the rest until the user logs in

# Twilio (optional, for SMS)
try:
    from twilio.rest import Client as TwilioClient
except Exception:
    TwilioClient = None

# =========================================================
# ======================= SETTINGS ========================
# =========================================================

DB_PATH = "bookings.db"
ROOMS = ["A", "B", "C"]
OPEN_TIME = time(8, 0)
CLOSE_TIME = time(18, 0)
SLOT_MINUTES = 30

# Admin password can come from secrets or fall back to env or default.
ADMIN_PASSWORD = _get_secret("EZMO_ADMIN_PASSWORD", os.getenv("EZMO_ADMIN_PASSWORD", "EZMO2025"))

# ---- Email (SMTP) — from Streamlit secrets (recommended) ----
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = _get_secret("email.user", "")
SMTP_PASS = _get_secret("email.password", "")
SMTP_FROM = f"Ezmo <{SMTP_USER}>" if SMTP_USER else "Ezmo <no-reply@example.com>"

# ---- Twilio (SMS) via env vars (optional) ----
TWILIO_SID = os.getenv("EZMO_TWILIO_SID", "")
TWILIO_TOKEN = os.getenv("EZMO_TWILIO_TOKEN", "")
TWILIO_FROM = os.getenv("EZMO_TWILIO_FROM", "")  # e.g., "+1XXXXXXXXXX"

# =========================================================
# ========================== DB ===========================
# =========================================================

def init_db():
    """Create table if needed and ensure required columns (incl. email) exist."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        with conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bookings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    customer_name TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    email TEXT DEFAULT "",
                    room TEXT NOT NULL,
                    booking_date TEXT NOT NULL,
                    start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
        # Ensure legacy DBs get the 'email' column
        with conn:
            cur = conn.execute("PRAGMA table_info(bookings)")
            cols = [r[1] for r in cur.fetchall()]
            if "email" not in cols:
                conn.execute("ALTER TABLE bookings ADD COLUMN email TEXT DEFAULT ''")

def reset_db():
    with closing(sqlite3.connect(DB_PATH)) as conn:
        with conn:
            conn.execute("DELETE FROM bookings")

def get_conn():
    return sqlite3.connect(DB_PATH, check_same_thread=False)

def load_bookings_for(day: date, room: str) -> pd.DataFrame:
    with closing(get_conn()) as conn:
        return pd.read_sql_query(
            "SELECT * FROM bookings WHERE booking_date=? AND room=? ORDER BY start_time",
            conn, params=[day.isoformat(), room]
        )

def load_bookings_between(start_day: date, end_day: date, room: str | None = None) -> pd.DataFrame:
    sql = "SELECT * FROM bookings WHERE booking_date BETWEEN ? AND ?"
    params = [start_day.isoformat(), end_day.isoformat()]
    if room:
        sql += " AND room=?"
        params.append(room)
    sql += " ORDER BY booking_date, room, start_time"
    with closing(get_conn()) as conn:
        return pd.read_sql_query(sql, conn, params=params)

def insert_booking(customer_name: str, phone: str, email: str, room: str, day: date, start: time, end: time) -> int:
    with closing(get_conn()) as conn:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO bookings (customer_name, phone, email, room, booking_date, start_time, end_time, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    customer_name.strip(), phone.strip(), email.strip(), room,
                    day.isoformat(), start.strftime("%H:%M"), end.strftime("%H:%M"),
                    datetime.utcnow().isoformat(timespec="seconds") + "Z",
                ],
            )
            return cur.lastrowid

def update_booking(booking_id: int, customer_name: str, phone: str, email: str, room: str, day: date, start: time, end: time) -> None:
    with closing(get_conn()) as conn:
        with conn:
            conn.execute(
                """
                UPDATE bookings
                SET customer_name=?, phone=?, email=?, room=?, booking_date=?, start_time=?, end_time=?
                WHERE id=?
                """,
                [
                    customer_name.strip(), phone.strip(), email.strip(), room,
                    day.isoformat(), start.strftime("%H:%M"), end.strftime("%H:%M"),
                    booking_id,
                ],
            )

def delete_booking(booking_id: int) -> None:
    with closing(get_conn()) as conn:
        with conn:
            conn.execute("DELETE FROM bookings WHERE id=?", [booking_id])

# =========================================================
# ======================== HELPERS ========================
# =========================================================

def overlap(a_start: time, a_end: time, b_start: time, b_end: time) -> bool:
    return (a_start < b_end) and (b_start < a_end)

def is_available(room: str, day: date, start: time, end: time, exclude_id: int | None = None) -> bool:
    df = load_bookings_for(day, room)
    for _, row in df.iterrows():
        if exclude_id is not None and int(row["id"]) == exclude_id:
            continue
        r_start = datetime.strptime(row["start_time"], "%H:%M").time()
        r_end = datetime.strptime(row["end_time"], "%H:%M").time()
        if overlap(start, end, r_start, r_end):
            return False
    return True

def week_range(anchor: date) -> tuple[date, date]:
    start = anchor - timedelta(days=anchor.weekday())  # Monday
    end = start + timedelta(days=6)                    # Sunday
    return start, end

def month_range(anchor: date) -> tuple[date, date]:
    first = date(anchor.year, anchor.month, 1)
    last_day = calendar.monthrange(anchor.year, anchor.month)[1]
    last = date(anchor.year, anchor.month, last_day)
    return first, last

def step_month(anchor: date, delta_months: int) -> date:
    m = anchor.month + delta_months
    y = anchor.year + (m - 1) // 12
    m = (m - 1) % 12 + 1
    d = min(anchor.day, calendar.monthrange(y, m)[1])
    return date(y, m, d)

def to_ampm_str(hhmm: str) -> str:
    return datetime.strptime(hhmm, "%H:%M").strftime("%I:%M %p").lstrip("0")

# =========================================================
# ======================== STYLING ========================
# =========================================================

def inject_css():
    st.markdown(
        """
        <style>
        html, body, [class*="css"] { -webkit-font-smoothing: antialiased; }

        /* === 3D bevel base for ALL Streamlit buttons (broad selectors) === */
        .stButton > button,
        button[kind],
        [data-baseweb="button"] button,
        [data-testid="baseButton-primary"],
        [data-testid="baseButton-secondary"] {
          border: 1px solid #666 !important;
          border-radius: 10px !important;
          box-shadow:
            inset 0 2px 0 rgba(255,255,255,.6),
            inset 0 -2px 0 rgba(0,0,0,.08),
            0 2px 4px rgba(0,0,0,.25) !important;
          text-shadow: 0 1px 0 rgba(255,255,255,.6);
        }
        .stButton > button:active,
        button[kind]:active,
        [data-baseweb="button"] button:active,
        [data-testid="baseButton-primary"]:active,
        [data-testid="baseButton-secondary"]:active {
          box-shadow: inset 0 2px 6px rgba(0,0,0,.25) !important;
          transform: translateY(1px);
        }

        /* === Color scopes (apply look & color) === */
        .green-scope .stButton > button,
        .green-scope button[kind],
        .green-scope [data-baseweb="button"] button,
        .green-scope [data-testid="baseButton-primary"] {
          background: linear-gradient(#66bb6a, #43a047) !important;
          color: #fff !important; border-color: #2e7d32 !important;
        }

        .red-scope .stButton > button,
        .red-scope button[kind],
        .red-scope [data-baseweb="button"] button,
        .red-scope [data-testid="baseButton-secondary"] {
          background: linear-gradient(#ef5350, #e53935) !important;
          color: #fff !important; border-color: #b71c1c !important;
        }

        .blue-scope .stButton > button,
        .blue-scope button[kind],
        .blue-scope [data-baseweb="button"] button {
          background: linear-gradient(#64b5f6, #2196f3) !important;
          color: #fff !important; border-color: #1565c0 !important;
        }

        /* === Size helpers === */
        .large-btn .stButton > button,
        .large-btn button[kind],
        .large-btn [data-baseweb="button"] button,
        .large-btn [data-testid="baseButton-primary"],
        .large-btn [data-testid="baseButton-secondary"] {
          width: 100% !important;
          padding: 14px 18px !important;
          font-size: 1.05rem !important;
          border-radius: 12px !important;
        }

        /* === Calendar cells === */
        .cal-cell { border: 1px solid #e0e0e0; border-radius: 12px; padding: 10px; min-height: 136px; background: #fff; }
        .cal-header { font-weight: 700; margin-bottom: 6px; }
        .pill {
          padding: 4px 8px; background: #eef3ff; border-radius: 999px; border: 1px solid #bcd;
          margin: 4px 0; display: inline-block; font-size: 0.8rem;
        }
        .cal-selected { background: #fffde7; border: 1px solid #f7d27f; }
        .booked-red { color: #d32f2f !important; font-weight: 700 !important; }
        </style>
        """,
        unsafe_allow_html=True,
    )

# =========================================================
# ======================= NOTIFY ==========================
# =========================================================

def send_email(to_email: str, subject: str, body: str) -> tuple[bool, str]:
    if not (SMTP_HOST and SMTP_USER and SMTP_PASS and SMTP_FROM):
        return False, "Email not configured."
    try:
        msg = EmailMessage()
        msg["From"] = SMTP_FROM
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASS)
            server.send_message(msg)
        return True, "Email sent"
    except Exception as e:
        return False, f"Email error: {e}"

def send_sms(to_phone: str, body: str) -> tuple[bool, str]:
    if not (TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM):
        return False, "SMS not configured. Set Twilio env vars."
    if TwilioClient is None:
        return False, "Twilio library not available. Run: pip install twilio"
    try:
        client = TwilioClient(TWILIO_SID, TWILIO_TOKEN)
        msg = client.messages.create(to=to_phone, from_=TWILIO_FROM, body=body)
        return True, f"SMS sent (sid {msg.sid[:10]}...)"
    except Exception as e:
        return False, f"SMS error: {e}"

# =========================================================
# ===================== UI HELPERS ========================
# =========================================================

def details_box(row: pd.Series):
    st.subheader(f"Booking Details — ID #{int(row['id'])}")
    c1, c2 = st.columns(2)
    with c1:
        st.markdown(f"**Client:** {row['customer_name']}")
        st.markdown(f"**Phone:** {row['phone']}")
        st.markdown(f"**Email:** {row.get('email', '')}")
        st.markdown(f"**Room:** {row['room']}")
    with c2:
        st.markdown(f"**Date:** {row['booking_date']}")
        st.markdown(f"**Start → End:** {to_ampm_str(row['start_time'])} → {to_ampm_str(row['end_time'])}")
        st.markdown(f"**Created at (UTC):** {row['created_at']}")

def booking_pill(r: pd.Series, key_prefix: str) -> bool:
    label = f"{to_ampm_str(r['start_time'])}–{to_ampm_str(r['end_time'])} • {r['customer_name']} (R{r['room']})"
    return st.button(label, key=f"{key_prefix}_bk_{int(r['id'])}")

def day_cell(day_obj: date, df: pd.DataFrame, key_prefix: str, selected: bool):
    klass = "cal-cell cal-selected" if selected else "cal-cell"
    st.markdown(f"<div class='{klass}'><div class='cal-header'>{day_obj.strftime('%a %d %b')}</div>", unsafe_allow_html=True)
    day_rows = df[df["booking_date"] == day_obj.isoformat()]
    for _, r in day_rows.sort_values(["room", "start_time"]).iterrows():
        if booking_pill(r, key_prefix):
            st.session_state.selected_booking = int(r["id"])
    st.markdown("</div>", unsafe_allow_html=True)

def render_week_calendar(start_day: date, df: pd.DataFrame, anchor_date: date):
    """Render a 7-day week grid beginning at start_day (Monday)."""
    st.markdown(
        f"### Weekly Grid • Week of {start_day.strftime('%b %d, %Y')} — "
        f"Selected: {anchor_date.strftime('%a %b %d, %Y')}"
    )
    days = [start_day + timedelta(days=i) for i in range(7)]
    cols = st.columns(7)
    for i, d in enumerate(days):
        with cols[i]:
            day_cell(d, df, "week", selected=(d == anchor_date))

def render_month_calendar(first: date, df: pd.DataFrame, anchor_date: date):
    """Render a month grid starting at the first day of that month."""
    month_title = first.strftime("%B %Y")
    st.markdown(f"### Monthly Grid • {month_title} — Selected: {anchor_date.strftime('%a %b %d, %Y')}")
    # Weekday headers
    hdr = st.columns(7)
    for i, name in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]):
        with hdr[i]:
            st.markdown(f"**{name}**")
    # Weeks matrix (0 where day not in month)
    weeks = calendar.monthcalendar(first.year, first.month)
    for wk_i, wk in enumerate(weeks):
        row_cols = st.columns(7)
        for i, daynum in enumerate(wk):
            with row_cols[i]:
                if daynum == 0:
                    st.markdown("<div class='cal-cell'>&nbsp;</div>", unsafe_allow_html=True)
                else:
                    the_day = date(first.year, first.month, daynum)
                    day_cell(the_day, df, f"m{wk_i}_{i}", selected=(the_day == anchor_date))

def render_day_status_table(the_day: date, room: str):
    st.markdown(f"### Day View • {the_day.strftime('%A, %b %d, %Y')} • Room {room}")
    hours = [time(h, 0) for h in range(0, 24)]
    rows = []
    todays = load_bookings_for(the_day, room)
    for h in hours:
        label = datetime.strptime(h.strftime("%H:%M"), "%H:%M").strftime("%I:%M %p").lstrip("0")
        status = "Available"
        client = ""
        for _, r in todays.iterrows():
            st_t = datetime.strptime(r["start_time"], "%H:%M").time()
            en_t = datetime.strptime(r["end_time"], "%H:%M").time()
            if (st_t <= h < en_t) or (st_t.hour == h.hour and st_t.minute > 0):
                status = "BOOKED"
                client = r["customer_name"]
                break
        rows.append({"Time": label, "Status": status, "Client": client})
    df = pd.DataFrame(rows)

    def style_red(val):
        return "color: #d32f2f; font-weight:700;" if val == "BOOKED" else ""

    st.dataframe(
        df.style.map(style_red, subset=["Status"]),
        use_container_width=True,
        hide_index=True
    )

# =========================================================
# ==================== BOOKING FORM =======================
# =========================================================

def booking_form(defaults: dict,
                 on_submit_label: str = "Confirm Booking",
                 require_paid: bool = False):
    paid_flag = st.session_state.get("paid", False)

    st.markdown("### New Booking")
    pc1, pc2 = st.columns([1, 3])
    with pc1:
        if not paid_flag:
            if st.button("💳 Paid", key="mark_paid_btn"):
                st.session_state.paid = True
                paid_flag = True
        else:
            st.success("Payment marked: PAID ✓")
    with pc2:
        st.caption("Click **Paid** to enable **Confirm Booking**.")

    with st.form("booking_form", clear_on_submit=False):
        col1, col2 = st.columns(2)
        with col1:
            customer_name = st.text_input("Client Name", value=defaults.get("customer_name", ""), key="form_name")
            phone = st.text_input("Phone", value=defaults.get("phone", ""), key="form_phone", placeholder="e.g., +15875551234")
            email = st.text_input("Email", value=defaults.get("email", ""), key="form_email", placeholder="client@example.com")
            room = st.selectbox("Room", ROOMS, index=ROOMS.index(defaults.get("room", ROOMS[0])), key="form_room")
        with col2:
            day = st.date_input("Date", value=defaults.get("booking_date", date.today()), key="form_date")
            start = st.time_input("Start Time", value=defaults.get("start_time", OPEN_TIME),
                                  step=timedelta(minutes=SLOT_MINUTES), key="form_start")
            end = st.time_input(
                "End Time",
                value=defaults.get("end_time", (datetime.combine(date.today(), OPEN_TIME) + timedelta(minutes=SLOT_MINUTES)).time()),
                step=timedelta(minutes=SLOT_MINUTES),
                key="form_end",
            )
            send_email_chk = st.checkbox("Send confirmation by Email", value=defaults.get("send_email", True), key="form_send_email")
            send_sms_chk = st.checkbox("Send confirmation by SMS", value=defaults.get("send_sms", False), key="form_send_sms")

        # Confirm (green)
        st.markdown('<div class="green-scope">', unsafe_allow_html=True)
        submitted = st.form_submit_button(on_submit_label, type="primary",
                                          disabled=(require_paid and not st.session_state.get("paid", False)))
        st.markdown('</div>', unsafe_allow_html=True)

    return submitted, customer_name, phone, email, room, day, start, end, send_email_chk, send_sms_chk

# =========================================================
# ========================= APP ===========================
# =========================================================

def main():
    st.set_page_config(page_title="Ezmo International Co-working Space", page_icon="📅", layout="wide")

    # 🔐 Block the app until the user logs in
    auth_gate()

    inject_css()
    init_db()

    # ---------- Sidebar ----------
    with st.sidebar:
        st.title("🏠 Ezmo")
        if st.button("Home (Monthly)", type="primary", use_container_width=True, key="sb_home"):
            st.session_state.view_mode = "Month"
            st.session_state.anchor_date = date.today()
            st.rerun()
        st.divider()

        # Start Booking (GREEN)
        st.markdown('<div class="green-scope">', unsafe_allow_html=True)
        st.markdown("### ➕ Start Booking")
        if st.button("Start Booking", key="global_book_btn", use_container_width=True, type="primary"):
            st.session_state.show_form = True
            st.session_state.paid = False
            st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    # ---------- Header ----------
    col_logo, col_title, col_actions = st.columns([1, 3, 2])
    with col_logo:
        st.title("🏢")
    with col_title:
        st.title("Ezmo International Co-working Space")
        st.caption("Rooms A, B, C • 30-minute slots • Easy booking and management")
    with col_actions:
        with st.popover("⚠️ Reset / Wipe Bookings"):
            st.warning("This deletes **ALL** bookings permanently.")
            pwd = st.text_input("Enter admin password to confirm", type="password", key="reset_pwd")
            confirm = st.checkbox("I understand — delete all bookings", key="reset_ck")
            if st.button("Delete All (irreversible)", type="secondary", disabled=not confirm, key="reset_btn"):
                if pwd == ADMIN_PASSWORD:
                    reset_db()
                    st.success("All bookings deleted. Reloading…")
                    st.rerun()
                else:
                    st.error("Incorrect password. Nothing was deleted.")

    # ---------- Session defaults ----------
    if "view_mode" not in st.session_state:
        st.session_state.view_mode = "Month"
    if "anchor_date" not in st.session_state:
        st.session_state.anchor_date = date.today()
    if "show_form" not in st.session_state:
        st.session_state.show_form = False

    # ---------- Top Controls ----------
    colA, colB, colC, colD, colE = st.columns([1, 1, 1, 2, 1])
    with colA:
        view_mode = st.radio(
            "View", ["Day", "Week", "Month"],
            horizontal=True,
            index=["Day", "Week", "Month"].index(st.session_state.view_mode),
            key="ctrl_view"
        )
        st.session_state.view_mode = view_mode

    with colB:
        anchor_date = st.date_input("Date", value=st.session_state.anchor_date, key="ctrl_date")
        st.session_state.anchor_date = anchor_date

    with colC:
        room_filter = st.selectbox("Room", ["All"] + ROOMS, key="ctrl_room")
        room_selected = None if room_filter == "All" else room_filter

    with colD:
        search_q = st.text_input(
            "Search by client name or phone",
            placeholder="e.g., John or +15875551234",
            key="ctrl_search"
        )

    with colE:
        years = list(range(date.today().year, 2051))
        chosen_year = st.selectbox(
            "Year", years,
            index=years.index(st.session_state.anchor_date.year),
            key="ctrl_year"
        )
        if chosen_year != st.session_state.anchor_date.year:
            ad = st.session_state.anchor_date
            new_day = min(ad.day, calendar.monthrange(chosen_year, ad.month)[1])
            st.session_state.anchor_date = date(chosen_year, ad.month, new_day)

    # Navigation arrows
    nav_cols = st.columns([1, 1, 1, 6])
    with nav_cols[0]:
        if st.button("← Prev", key="nav_prev"):
            if st.session_state.view_mode == "Day":
                st.session_state.anchor_date -= timedelta(days=1)
            elif st.session_state.view_mode == "Week":
                st.session_state.anchor_date -= timedelta(weeks=1)
            else:
                st.session_state.anchor_date = step_month(st.session_state.anchor_date, -1)
            st.rerun()
    with nav_cols[1]:
        if st.button("Today", key="nav_today"):
            st.session_state.anchor_date = date.today()
            st.rerun()
    with nav_cols[2]:
        if st.button("Next →", key="nav_next"):
            if st.session_state.view_mode == "Day":
                st.session_state.anchor_date += timedelta(days=1)
            elif st.session_state.view_mode == "Week":
                st.session_state.anchor_date += timedelta(weeks=1)
            else:
                st.session_state.anchor_date = step_month(st.session_state.anchor_date, +1)
            st.rerun()

    # ---------- Booking form AT TOP when active ----------
    if st.session_state.show_form:
        defaults = {
            "customer_name": "",
            "phone": "",
            "email": "",
            "room": ROOMS[0],
            "booking_date": st.session_state.anchor_date,
            "start_time": OPEN_TIME,
            "end_time": (datetime.combine(date.today(), OPEN_TIME) + timedelta(minutes=SLOT_MINUTES)).time(),
            "send_email": True,
            "send_sms": False,
        }
        submitted, name, phone, email, room, day, start, end, send_email_chk, send_sms_chk = booking_form(
            defaults=defaults,
            on_submit_label="Confirm Booking",
            require_paid=True,
        )
        if submitted:
            if end <= start:
                st.error("End time must be after start time")
            elif not is_available(room, day, start, end):
                st.error("Overlap with existing booking")
            else:
                booking_id = insert_booking(name, phone, email, room, day, start, end)
                st.success(f"✅ Booking confirmed (ID #{booking_id})")
                details = (
                    f"Hello {name},\n\nYour Ezmo booking is confirmed.\n"
                    f"Room: {room}\nDate: {day.isoformat()}\n"
                    f"Time: {start.strftime('%I:%M %p')}–{end.strftime('%I:%M %p')}\n"
                    f"Ref: #{booking_id}\n\nThank you!"
                )
                if send_email_chk and email:
                    ok, msg = send_email(email, "Your Ezmo booking confirmation", details)
                    st.toast(msg, icon="📧" if ok else "⚠️")
                if send_sms_chk and phone:
                    ok, msg = send_sms(phone, details)
                    st.toast(msg, icon="📱" if ok else "⚠️")
                st.session_state.show_form = False
                st.session_state.paid = False
                st.session_state.anchor_date = day  # keep UI on booked day
                st.rerun()

    # ---------- Compute period AFTER any changes ----------
    anchor_date = st.session_state.anchor_date
    view_mode = st.session_state.view_mode

    if view_mode == "Day":
        period_start = period_end = anchor_date
    elif view_mode == "Week":
        period_start, period_end = week_range(anchor_date)
    else:
        period_start, period_end = month_range(anchor_date)

    # Data for grids/tables
    df = load_bookings_between(period_start, period_end, None if room_selected is None else room_selected)
    if search_q:
        df = df[(df["customer_name"].str.contains(search_q, case=False, na=False)) |
                (df["phone"].str.contains(search_q, case=False, na=False))]

    # ---------- Render views (ALWAYS show grids) ----------
    if view_mode == "Day":
        sel_room = room_selected or ROOMS[0]
        render_day_status_table(anchor_date, sel_room)

        todays = load_bookings_for(anchor_date, sel_room)
        if not todays.empty:
            st.markdown("**Bookings today (click to open):**")
            for _, r in todays.iterrows():
                if st.button(
                    f"#{int(r['id'])} • {r['customer_name']} • {to_ampm_str(r['start_time'])}–{to_ampm_str(r['end_time'])}",
                    key=f"dsel_{int(r['id'])}"
                ):
                    st.session_state.selected_booking = int(r["id"])
                    st.rerun()
    else:
        # Always render the calendar grid even with zero bookings
        if view_mode == "Week":
            render_week_calendar(period_start, df, anchor_date)
        else:
            first_of_month = date(anchor_date.year, anchor_date.month, 1)
            render_month_calendar(first_of_month, df, anchor_date)

        st.markdown("---")
        if df.empty:
            st.info("No bookings in this period.")
        else:
            desired = ["id", "booking_date", "room", "start_time", "end_time",
                       "customer_name", "phone", "email", "created_at"]
            df_show = df[[c for c in desired if c in df.columns]]
            st.dataframe(df_show, use_container_width=True)

    # ---------- Booking details + Edit/Save/Cancel ----------
    if "selected_booking" in st.session_state and st.session_state.selected_booking:
        all_df = load_bookings_between(period_start, period_end, None)
        sel = all_df[all_df["id"] == st.session_state.selected_booking]
        if not sel.empty:
            row = sel.iloc[0]
            with st.expander("Booking Details", expanded=True):
                details_box(row)
                editing = st.session_state.get("editing_id") == int(row["id"])

                # Edit (blue, large)
                st.markdown('<div class="blue-scope large-btn">', unsafe_allow_html=True)
                edit_clicked = st.button("Edit", key=f"edit_{int(row['id'])}", use_container_width=True)
                st.markdown('</div>', unsafe_allow_html=True)
                if edit_clicked:
                    st.session_state.editing_id = int(row["id"])
                    st.rerun()

                if editing:
                    edit_id = int(row["id"])
                    name_e = st.text_input("Client Name", value=row["customer_name"], key=f"edit_name_{edit_id}")
                    phone_e = st.text_input("Phone", value=row["phone"], key=f"edit_phone_{edit_id}")
                    email_e = st.text_input("Email", value=row.get("email", ""), key=f"edit_email_{edit_id}")
                    room_e = st.selectbox("Room", ROOMS, index=ROOMS.index(row["room"]), key=f"edit_room_{edit_id}")
                    day_e = st.date_input("Date", value=datetime.strptime(row["booking_date"], "%Y-%m-%d").date(),
                                          key=f"edit_date_{edit_id}")
                    start_e = st.time_input("Start", value=datetime.strptime(row["start_time"], "%H:%M").time(),
                                            step=timedelta(minutes=SLOT_MINUTES), key=f"edit_start_{edit_id}")
                    end_e = st.time_input("End", value=datetime.strptime(row["end_time"], "%H:%M").time(),
                                          step=timedelta(minutes=SLOT_MINUTES), key=f"edit_end_{edit_id}")
                    send_email_e = st.checkbox("Send updated confirmation by Email", value=True, key=f"edit_send_email_{edit_id}")
                    send_sms_e = st.checkbox("Send updated confirmation by SMS", value=False, key=f"edit_send_sms_{edit_id}")

                    cols = st.columns(2)
                    # Save (green, large)
                    with cols[0]:
                        st.markdown('<div class="green-scope large-btn">', unsafe_allow_html=True)
                        if st.button("Save", key=f"save_{edit_id}", use_container_width=True):
                            if end_e <= start_e:
                                st.error("End time must be after start time")
                            elif not is_available(room_e, day_e, start_e, end_e, exclude_id=edit_id):
                                st.error("Updated time overlaps with an existing booking.")
                            else:
                                update_booking(edit_id, name_e, phone_e, email_e, room_e, day_e, start_e, end_e)
                                st.success("✅ Booking updated.")
                                details = (
                                    f"Hello {name_e},\n\nYour Ezmo booking was updated.\n"
                                    f"Room: {room_e}\nDate: {day_e.isoformat()}\n"
                                    f"Time: {start_e.strftime('%I:%M %p')}–{end_e.strftime('%I:%M %p')}\n"
                                    f"Ref: #{edit_id}"
                                )
                                if send_email_e and email_e:
                                    ok, msg = send_email(email_e, "Your Ezmo booking was updated", details)
                                    st.toast(msg, icon="📧" if ok else "⚠️")
                                if send_sms_e and phone_e:
                                    ok, msg = send_sms(phone_e, details)
                                    st.toast(msg, icon="📱" if ok else "⚠️")
                                st.session_state.editing_id = None
                                st.rerun()
                        st.markdown('</div>', unsafe_allow_html=True)

                    # Cancel (red, large)
                    with cols[1]:
                        st.markdown('<div class="red-scope large-btn">', unsafe_allow_html=True)
                        if st.button("Cancel", key=f"cancel_{edit_id}", use_container_width=True):
                            delete_booking(edit_id)
                            st.warning("🗑️ Booking cancelled.")
                            details = (
                                f"Hello {row['customer_name']},\n\nYour Ezmo booking was cancelled.\n"
                                f"Room: {row['room']}\nDate: {row['booking_date']}\n"
                                f"Time: {to_ampm_str(row['start_time'])}–{to_ampm_str(row['end_time'])}\n"
                                f"Ref: #{edit_id}"
                            )
                            if row.get("email", ""):
                                ok, msg = send_email(row["email"], "Your Ezmo booking was cancelled", details)
                                st.toast(msg, icon="📧" if ok else "⚠️")
                            if row.get("phone", "") and TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM:
                                ok, msg = send_sms(row["phone"], details)
                                st.toast(msg, icon="📱" if ok else "⚠️")
                            st.session_state.selected_booking = None
                            st.session_state.editing_id = None
                            st.rerun()
                        st.markdown('</div>', unsafe_allow_html=True)

    st.caption("Pick a date to drive Day/Week/Month. Home always shows Month. Start Booking opens the form at the top. Buttons use the same beveled look with your colors.")

if __name__ == "__main__":
    main()
