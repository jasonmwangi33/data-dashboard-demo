import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
import sqlite3
import json
import time
from datetime import date, datetime, timezone, timedelta
import random
import hashlib
import hmac
import html
import base64
import io
import os
import re
from urllib.parse import urlparse
from gtts import gTTS

# ==========================================
# SECURE HASHING (Standalone for Portfolio)
# ==========================================
def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()

def verify_password(stored_hash: str, password: str) -> bool:
    return hmac.compare_digest(stored_hash, hash_password(password))

# ==========================================
# TIMEZONE HELPER (Kenya / EAT - UTC+3)
# ==========================================
KENYA_TZ = timezone(timedelta(hours=3))

def get_kenya_time_str():
    return datetime.now(KENYA_TZ).strftime("%Y-%m-%d %H:%M:%S")

# ==========================================
# PAGE CONFIGURATION
# ==========================================
st.set_page_config(
    page_title="Reconciliation System Demo", 
    page_icon="🪵", 
    layout="wide",
    initial_sidebar_state="expanded"
)

# ==========================================
# AUTHENTICATION & SECURE SESSION STATE 
# ==========================================
# ANONYMIZED USERS FOR PORTFOLIO DEMO
USERS = {
    "Admin_Demo": {"password_hash": hash_password("demo123"), "role": "Admin"},
    "HQ_Demo": {"password_hash": hash_password("demo123"), "role": "HQ"},
    "Shop_Demo": {"password_hash": hash_password("demo123"), "role": "Shop"}
}

# ANONYMIZED BRANCHES
BRANCHES = [
    {"id": "Branch Alpha", "legacy": "CORP RETAIL"},
    {"id": "Branch Beta", "legacy": "CORP WHOLESALE"},
    {"id": "Branch Gamma", "legacy": "CORP LOGISTICS"},
]
BRANCH_IDS = [b["id"] for b in BRANCHES]
LEGACY_TO_BRANCH = {b["legacy"]: b["id"] for b in BRANCHES}
BRANCH_TO_LEGACY = {b["id"]: b["legacy"] for b in BRANCHES}
ALL_BRANCH_ALIASES = set(BRANCH_IDS) | set(LEGACY_TO_BRANCH.keys())

SHOP_BRANCH_MAPPING = {
    "Shop_Demo": "Branch Alpha"
}

def normalize_branch_id(branch_id):
    if not branch_id:
        return branch_id
    if branch_id in BRANCH_TO_LEGACY:
        return branch_id
    return LEGACY_TO_BRANCH.get(branch_id, branch_id)

def should_show_dual_branch_labels():
    return is_admin_user() and st.session_state.get("god_mode_unlocked")

def display_branch(branch_id):
    norm = normalize_branch_id(branch_id)
    if should_show_dual_branch_labels():
        legacy = BRANCH_TO_LEGACY.get(norm, "")
        return f"{norm} [{legacy}]" if legacy else norm
    return norm

def get_branch_select_options(include_placeholder=False):
    opts = list(BRANCH_IDS)
    if include_placeholder:
        return ["Select Branch..."] + opts
    return opts

def branch_matches(record_branch, filter_branch):
    return normalize_branch_id(record_branch) == normalize_branch_id(filter_branch)

DB_FILE = "portfolio_demo.db"

# ==========================================
# DATABASE INITIALIZATION & DUMMY DATA
# ==========================================
def init_db():
    with sqlite3.connect(DB_FILE) as conn:
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, 
                    entry_date TEXT, 
                    timestamp TEXT, 
                    entered_by TEXT, 
                    branch_id TEXT, 
                    methods_used TEXT, 
                    system_total REAL, 
                    shop_total REAL, 
                    variance REAL, 
                    notes TEXT,
                    breakdown TEXT DEFAULT '{}',
                    status TEXT DEFAULT 'Pending Review',
                    hq_feedback TEXT DEFAULT '',
                    is_voided INTEGER DEFAULT 0
                )''')
        c.execute('''CREATE TABLE IF NOT EXISTS active_sessions (
                    username TEXT, session_token TEXT, expires_at REAL
                )''')
        c.execute('''CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, sender_user TEXT, sender_station TEXT, target_station TEXT, message TEXT, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                )''')
        c.execute('''CREATE TABLE IF NOT EXISTS report_counts (
                    report_date TEXT PRIMARY KEY, count INTEGER
                )''')
        c.execute('''CREATE TABLE IF NOT EXISTS user_profiles (
                    username TEXT PRIMARY KEY, avatar_base64 TEXT
                )''')
        c.execute('''CREATE TABLE IF NOT EXISTS record_chats (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, record_id INTEGER, username TEXT, message TEXT, timestamp TEXT
                )''')
        c.execute('''CREATE TABLE IF NOT EXISTS user_restrictions (
                    username TEXT PRIMARY KEY, can_add_records INTEGER DEFAULT 1, can_edit_records INTEGER DEFAULT 1
                )''')
        
        # INSERT DUMMY DATA FOR PORTFOLIO VIEWERS IF DB IS EMPTY
        c.execute("SELECT COUNT(*) FROM records")
        if c.fetchone()[0] == 0:
            demo_data = [
                ("2026-08-10", "2026-08-10 18:30:00", "Shop_Demo", "Branch Alpha", "Cash, M-Pesa", 15000.0, 15000.0, 0.0, "All balanced.", '{"sys": {"Cash": 5000, "M-Pesa": 10000}, "shop": {"Cash": 5000, "M-Pesa": 10000}}', "Finalized by HQ"),
                ("2026-08-11", "2026-08-11 17:45:00", "Shop_Demo", "Branch Alpha", "Cash, Bank", 22000.0, 21500.0, -500.0, "Missing KSh 500 in cash register.", '{"sys": {"Cash": 12000, "Bank": 10000}, "shop": {"Cash": 11500, "Bank": 10000}}', "Flagged by HQ"),
                ("2026-08-12", "2026-08-12 19:00:00", "Shop_Demo", "Branch Beta", "M-Pesa", 8000.0, 8200.0, 200.0, "Customer overpaid via M-Pesa.", '{"sys": {"M-Pesa": 8000}, "shop": {"M-Pesa": 8200}}', "Pending Review")
            ]
            c.executemany("INSERT INTO records (entry_date, timestamp, entered_by, branch_id, methods_used, system_total, shop_total, variance, notes, breakdown, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", demo_data)
        conn.commit()

init_db()

def run_db_query(query, params=(), fetchone=False, fetchall=False):
    try:
        if is_sandbox_active() and _is_write_query(query):
            return None
        with sqlite3.connect(DB_FILE) as conn:
            c = conn.cursor()
            c.execute(query, params)
            res = None
            if fetchone:
                res = c.fetchone()
            elif fetchall:
                res = c.fetchall()
            conn.commit()
            return res
    except Exception:
        return None

_DATA_CACHE = {"df": None, "version": -1}

def _bump_data_cache():
    _DATA_CACHE["version"] += 1
    _DATA_CACHE["df"] = None

def invalidate_data_cache():
    _bump_data_cache()

def get_next_record_id():
    if is_sandbox_active():
        voided = [abs(r["_sandbox_id"]) for r in st.session_state.sandbox_volatile_records if r.get("_voided") and r.get("_sandbox_id") is not None]
        if voided:
            recycled = min(voided)
            st.session_state.sandbox_volatile_records = [r for r in st.session_state.sandbox_volatile_records if not (r.get("_voided") and abs(r.get("_sandbox_id", 0)) == recycled)]
            return -recycled
        active_ids = [abs(r.get("_sandbox_id", 0)) for r in st.session_state.sandbox_volatile_records if not r.get("_voided")]
        return -(max(active_ids, default=0) + 1)

    voided = run_db_query("SELECT MIN(id) FROM records WHERE is_voided = 1", fetchone=True)
    if voided and voided[0] is not None:
        recycled_id = voided[0]
        run_db_query("DELETE FROM records WHERE id = ? AND is_voided = 1", (recycled_id,))
        return recycled_id
    max_res = run_db_query("SELECT COALESCE(MAX(id), 0) FROM records", fetchone=True)
    return (max_res[0] if max_res else 0) + 1

def get_user_restrictions(username):
    res = run_db_query("SELECT can_add_records, can_edit_records FROM user_restrictions WHERE username = ?", (username,), fetchone=True)
    if res:
        return {"can_add_records": bool(res[0]), "can_edit_records": bool(res[1])}
    return {"can_add_records": True, "can_edit_records": True}

def set_user_restriction(username, can_add=None, can_edit=None):
    current = get_user_restrictions(username)
    add_val = int(can_add if can_add is not None else current["can_add_records"])
    edit_val = int(can_edit if can_edit is not None else current["can_edit_records"])
    existing = run_db_query("SELECT username FROM user_restrictions WHERE username = ?", (username,), fetchone=True)
    if existing:
        run_db_query("UPDATE user_restrictions SET can_add_records = ?, can_edit_records = ? WHERE username = ?", (add_val, edit_val, username))
    else:
        run_db_query("INSERT INTO user_restrictions (username, can_add_records, can_edit_records) VALUES (?, ?, ?)", (username, add_val, edit_val))

def can_user_add_records(username=None):
    if is_limits_exempt():
        return True
    user = username or st.session_state.get("username", "")
    if USERS.get(user, {}).get("role") in ("Admin", "HQ"):
        return True
    return get_user_restrictions(user)["can_add_records"]

def can_user_edit_records(username=None):
    if is_limits_exempt():
        return True
    user = username or st.session_state.get("username", "")
    if USERS.get(user, {}).get("role") in ("Admin", "HQ"):
        return True
    return get_user_restrictions(user)["can_edit_records"]

def load_record_by_id(record_id):
    if is_sandbox_active() and record_id < 0:
        rec = _get_sandbox_record_by_id(record_id)
        if rec:
            return {
                "id": rec.get("_sandbox_id"), "entry_date": rec.get("Date", ""), "timestamp": rec.get("Timestamp", ""),
                "entered_by": rec.get("Entered_By", ""), "branch_id": normalize_branch_id(rec.get("Branch_ID", "")),
                "methods_used": rec.get("Methods_Used", ""), "system_total": rec.get("System_Total", 0.0),
                "shop_total": rec.get("Shop_Total", 0.0), "variance": rec.get("Variance", 0.0), "notes": rec.get("Notes", ""),
                "breakdown": rec.get("Breakdown", "{}"), "status": rec.get("Status", "Pending Review"),
                "hq_feedback": rec.get("HQ_Feedback", ""), "is_voided": 0, "_sandbox": True,
            }
        return None
    row = run_db_query("SELECT id, entry_date, timestamp, entered_by, branch_id, methods_used, system_total, shop_total, variance, notes, breakdown, status, hq_feedback, is_voided FROM records WHERE id = ? AND is_voided = 0", (record_id,), fetchone=True)
    if not row:
        return None
    return {
        "id": row[0], "entry_date": row[1], "timestamp": row[2], "entered_by": row[3], "branch_id": normalize_branch_id(row[4]),
        "methods_used": row[5], "system_total": row[6], "shop_total": row[7], "variance": row[8], "notes": row[9],
        "breakdown": row[10], "status": row[11], "hq_feedback": row[12], "is_voided": row[13],
    }

def load_data(force_refresh=False):
    if not force_refresh and _DATA_CACHE["df"] is not None:
        return _DATA_CACHE["df"].copy()
    with sqlite3.connect(DB_FILE) as conn:
        df = pd.read_sql_query("SELECT * FROM records WHERE is_voided = 0", conn)
    if not df.empty and "branch_id" in df.columns:
        df["branch_id"] = df["branch_id"].apply(normalize_branch_id)
    if is_sandbox_active():
        sandbox_df = _sandbox_records_to_dataframe()
        if not sandbox_df.empty:
            df = pd.concat([df, sandbox_df], ignore_index=True) if not df.empty else sandbox_df
    _DATA_CACHE["df"] = df
    return df.copy()

def load_all_records():
    with sqlite3.connect(DB_FILE) as conn:
        df = pd.read_sql_query("SELECT * FROM records ORDER BY id DESC", conn)
    return df

def _sandbox_records_to_dataframe():
    records = [r for r in st.session_state.sandbox_volatile_records if not r.get("_voided")]
    if not records:
        return pd.DataFrame()
    rows = []
    for i, r in enumerate(records):
        rows.append({
            "id": r.get("_sandbox_id", -(i + 1)), "entry_date": r.get("Date", ""), "timestamp": r.get("Timestamp", ""),
            "entered_by": r.get("Entered_By", ""), "branch_id": normalize_branch_id(r.get("Branch_ID", "")),
            "methods_used": r.get("Methods_Used", ""), "system_total": r.get("System_Total", 0.0),
            "shop_total": r.get("Shop_Total", 0.0), "variance": r.get("Variance", 0.0), "notes": r.get("Notes", ""),
            "breakdown": r.get("Breakdown", "{}"), "status": r.get("Status", "Pending Review"),
            "hq_feedback": r.get("HQ_Feedback", ""), "is_voided": 0, "_sandbox": True,
        })
    return pd.DataFrame(rows)

def format_ksh(amount):
    try:
        return f"KSh {float(amount):,.2f}"
    except (TypeError, ValueError):
        return "KSh 0.00"

def count_active_records_for_date(entry_date):
    res = run_db_query("SELECT COUNT(*) FROM records WHERE entry_date = ? AND is_voided = 0", (entry_date,), fetchone=True)
    db_count = res[0] if res else 0
    if is_sandbox_active():
        sandbox_count = sum(1 for r in st.session_state.sandbox_volatile_records if r.get("Date") == entry_date and not r.get("_voided"))
        return db_count + sandbox_count
    return db_count

def count_active_records_for_branch(entry_date, branch_id):
    norm = normalize_branch_id(branch_id)
    legacy = BRANCH_TO_LEGACY.get(norm, norm)
    res = run_db_query("SELECT COUNT(*) FROM records WHERE entry_date = ? AND branch_id IN (?, ?) AND is_voided = 0", (entry_date, norm, legacy), fetchone=True)
    db_count = res[0] if res else 0
    if is_sandbox_active():
        sandbox_count = sum(1 for r in st.session_state.sandbox_volatile_records if r.get("Date") == entry_date and r.get("Branch_ID") == branch_id and not r.get("_voided"))
        return db_count + sandbox_count
    return db_count

def is_limits_exempt():
    return is_admin_user() or is_sandbox_active()

def restore_record(record_id):
    run_db_query("UPDATE records SET is_voided = 0 WHERE id = ?", (record_id,))
    invalidate_data_cache()

def get_active_sessions():
    rows = run_db_query("SELECT username, session_token, expires_at FROM active_sessions ORDER BY expires_at DESC", fetchall=True)
    return rows if rows else []

def terminate_session(username, session_token=None):
    if session_token:
        run_db_query("DELETE FROM active_sessions WHERE username = ? AND session_token = ?", (username, session_token))
    else:
        run_db_query("DELETE FROM active_sessions WHERE username = ?", (username,))

def get_branch_daily_matrix(entry_date):
    matrix = []
    for branch_id in BRANCH_IDS:
        legacy = BRANCH_TO_LEGACY[branch_id]
        res = run_db_query("""SELECT COALESCE(SUM(system_total), 0), COALESCE(SUM(shop_total), 0), COALESCE(SUM(variance), 0), COUNT(*) FROM records WHERE entry_date = ? AND branch_id IN (?, ?) AND is_voided = 0""", (entry_date, branch_id, legacy), fetchone=True)
        sys_t, shop_t, var_t, cnt = (res[0], res[1], res[2], res[3]) if res else (0, 0, 0, 0)
        if is_sandbox_active():
            for r in st.session_state.sandbox_volatile_records:
                if r.get("Date") == entry_date and normalize_branch_id(r.get("Branch_ID")) == branch_id and not r.get("_voided"):
                    sys_t += r.get("System_Total", 0)
                    shop_t += r.get("Shop_Total", 0)
                    var_t += r.get("Variance", 0)
                    cnt += 1
        matrix.append({
            "Branch": display_branch(branch_id), "Records": cnt, "System Total": sys_t, "Shop Total": shop_t, "Variance": var_t,
        })
    return matrix

# ==========================================
# HELPER FUNCTIONS (TTS & AVATARS)
# ==========================================
def get_audio_html(text):
    try:
        tts = gTTS(text=text, lang='en', tld='com')
        fp = io.BytesIO()
        tts.write_to_fp(fp)
        fp.seek(0)
        b64 = base64.b64encode(fp.read()).decode()
        return f'<audio controls style="height: 35px; width: 100%; margin-top: 10px;"><source src="data:audio/mp3;base64,{b64}" type="audio/mp3"></audio>'
    except Exception:
        return "<p style='color:red; font-size:12px;'>Audio generation temporarily unavailable.</p>"

def load_user_avatar(username):
    res = run_db_query("SELECT avatar_base64 FROM user_profiles WHERE username = ?", (username,), fetchone=True)
    return res[0] if res else None

def save_user_avatar(username, base64_str):
    run_db_query("INSERT INTO user_profiles (username, avatar_base64) VALUES (?, ?) ON CONFLICT (username) DO UPDATE SET avatar_base64 = ?", (username, base64_str, base64_str))

# Session State Init
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
if "username" not in st.session_state:
    st.session_state.username = ""
if "role" not in st.session_state:
    st.session_state.role = ""
if "theme" not in st.session_state:
    st.session_state.theme = "☀️ Light Mode"
if "theme_toggle_count" not in st.session_state:
    st.session_state.theme_toggle_count = 0
if "god_mode_unlocked" not in st.session_state:
    st.session_state.god_mode_unlocked = False
if "nav_view" not in st.session_state:
    st.session_state.nav_view = "main"
if "app_page" not in st.session_state:
    st.session_state.app_page = "main"
if "selected_record_id" not in st.session_state:
    st.session_state.selected_record_id = None
if "sandbox_mode" not in st.session_state:
    st.session_state.sandbox_mode = False
if "sandbox_volatile_records" not in st.session_state:
    st.session_state.sandbox_volatile_records = []
if "edit_record_id" not in st.session_state:
    st.session_state.edit_record_id = None

ADMIN_USERNAMES = ["Admin_Demo"]

def is_admin_user():
    try:
        return st.session_state.get("username", "") in ADMIN_USERNAMES
    except Exception:
        return False

def is_sandbox_active():
    try:
        return bool(st.session_state.get("sandbox_mode", False)) and is_admin_user()
    except Exception:
        return False

def _is_write_query(query):
    try:
        q = query.strip().upper()
        return q.startswith(("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE"))
    except Exception:
        return False

def render_sandbox_banner():
    st.markdown("""<div class="sandbox-warning-banner">⚠️ SANDBOX TESTING ACTIVE — ALL ACTIONS ARE VOLATILE</div>""", unsafe_allow_html=True)

def can_use_read_aloud():
    try:
        return is_admin_user() and st.session_state.get("theme") == "⚡ God Mode"
    except Exception:
        return False

def filter_notes_for_viewer(notes):
    try:
        if not notes:
            return ""
        if is_admin_user():
            return notes
        cleaned = re.sub(r'\[🤖 Background Bot Audit:[^\]]*\]', '', notes).strip()
        cleaned = re.sub(r'\[🤖[^\]]*\]', '', cleaned).strip()
        return cleaned
    except Exception:
        return notes or ""

# ==========================================
# DYNAMIC THEMING
# ==========================================
if st.session_state.theme == "⚡ God Mode":
    css = """<style>
@keyframes slideUpFade { 0% { opacity: 0; transform: translateY(20px); } 100% { opacity: 1; transform: translateY(0); } }
.stMainBlockContainer { animation: slideUpFade 0.6s cubic-bezier(0.2, 0.8, 0.2, 1) forwards !important; background: rgba(20, 20, 35, 0.4) !important; backdrop-filter: blur(16px) !important; border-radius: 16px; padding: 30px !important; box-shadow: 0 8px 32px 0 rgba(0, 0, 0, 0.5) !important; border: 1px solid rgba(0, 243, 255, 0.15) !important; }
@keyframes pulseGlow { 0% { opacity: 1; text-shadow: 0 0 8px #00f3ff; } 50% { opacity: 0.4; text-shadow: none; } 100% { opacity: 1; text-shadow: 0 0 8px #00f3ff; } }
.pulsing-dot { animation: pulseGlow 2s infinite ease-in-out; }
@keyframes gradientShift { 0% { background-position: 0% 50%; } 50% { background-position: 100% 50%; } 100% { background-position: 0% 50%; } }
.stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"], [data-testid="stSidebar"], [data-testid="stSidebarContent"] { background: linear-gradient(135deg, #05050a 0%, #0d0d1a 50%, #080812 100%) !important; background-attachment: fixed !important; }
h1, h2, h3, h4, p, label, li, div[data-testid="stMarkdownContainer"] > p, div[data-baseweb="select"] { color: #e0e6ed !important; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif !important; }
div[data-baseweb="input"], div[data-baseweb="select"], input, select, textarea { background: rgba(10, 10, 15, 0.6) !important; color: #00f3ff !important; border: 1px solid rgba(181, 55, 242, 0.3) !important; border-radius: 8px !important; }
button { background: linear-gradient(90deg, rgba(30,30,45,0.8), rgba(20,20,35,0.8)) !important; color: #00f3ff !important; border: 1px solid rgba(0, 243, 255, 0.4) !important; border-radius: 8px !important; transition: all 0.3s ease-in-out !important; }
button:hover { background: linear-gradient(90deg, rgba(0, 243, 255, 0.1), rgba(181, 55, 242, 0.1)) !important; color: #fff !important; border-color: rgba(0, 243, 255, 0.8) !important; box-shadow: 0 6px 20px rgba(0, 243, 255, 0.4) !important; transform: translateY(-3px); }
.section-header { background: rgba(30, 30, 45, 0.5) !important; padding: 10px 15px !important; border-radius: 8px !important; margin-top: 25px !important; margin-bottom: 15px !important; font-weight: bold !important; border-left: 5px solid #00f3ff !important; color: #00f3ff !important; }
.animated-header-box { background: linear-gradient(270deg, rgba(181, 55, 242, 0.2), rgba(0, 243, 255, 0.2), rgba(181, 55, 242, 0.2)); background-size: 800% 800%; animation: gradientShift 10s ease infinite; border: 1px solid rgba(0, 243, 255, 0.3); padding: 20px; border-radius: 12px; text-align: center; margin-bottom: 25px; }
.summary-card { background: rgba(15, 15, 25, 0.6) !important; border: 1px solid rgba(181, 55, 242, 0.3) !important; border-left: 8px solid #b537f2 !important; padding: 25px !important; border-radius: 12px !important; margin-top: 20px !important; margin-bottom: 20px !important; }
.page-container { padding: 10px 5px 30px 5px; }
.record-list-card { background: rgba(20, 20, 35, 0.5); border: 1px solid rgba(0, 243, 255, 0.2); border-radius: 10px; padding: 14px 18px; margin-bottom: 4px; }
@keyframes sandboxPulse { 0%, 100% { box-shadow: 0 0 12px rgba(255, 193, 7, 0.6); } 50% { box-shadow: 0 0 24px rgba(255, 193, 7, 0.9); } }
.sandbox-warning-banner { background: linear-gradient(90deg, rgba(255, 152, 0, 0.25), rgba(255, 193, 7, 0.35), rgba(255, 152, 0, 0.25)); border: 2px solid #ffc107; color: #fff3cd; text-align: center; font-weight: bold; padding: 14px 20px; border-radius: 10px; margin-bottom: 20px; animation: sandboxPulse 2s infinite ease-in-out; }
</style>"""
elif st.session_state.theme == "☀️ Light Mode":
    css = """<style>
@keyframes slideUpFade { 0% { opacity: 0; transform: translateY(20px); } 100% { opacity: 1; transform: translateY(0); } }
.stMainBlockContainer { animation: slideUpFade 0.6s forwards !important; background-color: #fcf8f2 !important; border-radius: 12px; padding: 30px !important; border: 2px solid #d9c5a0 !important; }
.stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"], [data-testid="stSidebar"], [data-testid="stSidebarContent"] { background-color: #f5eedc !important; background-image: radial-gradient(#e8ddc5 1.5px, transparent 1.5px) !important; background-size: 25px 25px !important; }
h1, h2, h3, h4, p, label, li, div[data-testid="stMarkdownContainer"] > p, div[data-baseweb="select"] { color: #4a3018 !important; font-family: 'Segoe UI', sans-serif !important; }
div[data-baseweb="input"], div[data-baseweb="select"], input, select, textarea { background-color: #ffffff !important; border: 1.5px solid #d9c5a0 !important; border-radius: 6px !important; }
button { background-color: #ebdcb9 !important; color: #4a3018 !important; border: 1px solid #c2a172 !important; border-radius: 6px !important; }
button:hover { background-color: #c9a677 !important; color: #ffffff !important; }
button[kind="primary"] { background-color: #8b5a2b !important; color: #ffffff !important; }
.section-header { background-color: #ebdcb9 !important; padding: 10px 15px !important; border-radius: 6px !important; margin-top: 25px !important; border-left: 6px solid #8b5a2b !important; font-weight: bold !important; color: #4a3018 !important;}
.animated-header-box { background: linear-gradient(270deg, #8b5a2b, #c9a677, #a06b35, #c9a677); background-size: 800% 800%; padding: 20px; border-radius: 10px; text-align: center; margin-bottom: 25px; }
.summary-card { background-color: #fcf8f2 !important; border: 2px solid #d9c5a0 !important; border-left: 8px solid #8b5a2b !important; padding: 25px !important; border-radius: 8px !important; }
.page-container { padding: 10px 5px 30px 5px; }
.record-list-card { background: #fcf8f2; border: 1.5px solid #d9c5a0; border-radius: 8px; padding: 14px 18px; margin-bottom: 4px; }
</style>"""
else:
    css = """<style>
@keyframes slideUpFade { 0% { opacity: 0; transform: translateY(20px); } 100% { opacity: 1; transform: translateY(0); } }
.stMainBlockContainer { animation: slideUpFade 0.6s forwards !important; background-color: #111827 !important; border-radius: 12px; padding: 30px !important; border: 1px solid #1e3a8a !important; }
.stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"], [data-testid="stSidebar"], [data-testid="stSidebarContent"] { background-color: #0b1121 !important; background-image: radial-gradient(#172545 1.5px, transparent 1.5px) !important; background-size: 25px 25px !important; }
h1, h2, h3, h4, p, label, li, div[data-testid="stMarkdownContainer"] > p, div[data-baseweb="select"] { color: #e2e8f0 !important; font-family: 'Segoe UI', sans-serif !important; }
div[data-baseweb="input"], div[data-baseweb="select"], input, select, textarea { background-color: #0f172a !important; color: #93c5fd !important; border: 1.5px solid #3b82f6 !important; border-radius: 6px !important; }
button { background-color: #1e293b !important; color: #93c5fd !important; border: 1px solid #3b82f6 !important; border-radius: 6px !important; }
button:hover { background-color: #3b82f6 !important; color: #ffffff !important; }
button[kind="primary"] { background-color: #2563eb !important; color: #ffffff !important; }
.section-header { background-color: #1e293b !important; padding: 10px 15px !important; border-radius: 6px !important; margin-top: 25px !important; border-left: 5px solid #3b82f6 !important; font-weight: bold !important; color: #e2e8f0 !important;}
.animated-header-box { background: linear-gradient(270deg, #1e3a8a, #3b82f6, #1e40af, #2563eb); background-size: 800% 800%; padding: 20px; border-radius: 10px; text-align: center; margin-bottom: 25px; }
.summary-card { background-color: #111827 !important; border: 2px solid #1e3a8a !important; border-left: 8px solid #3b82f6 !important; padding: 25px !important; border-radius: 8px !important; }
.page-container { padding: 10px 5px 30px 5px; }
.record-list-card { background: #111827; border: 1px solid #1e3a8a; border-radius: 8px; padding: 14px 18px; margin-bottom: 4px; }
</style>"""

st.markdown(css, unsafe_allow_html=True)

def render_header():
    if st.session_state.logged_in:
        role_label = st.session_state.role
        branch_info = f" ({display_branch(SHOP_BRANCH_MAPPING.get(st.session_state.username, ''))})" if role_label == "Shop" else ""
        
        header_html = f"""
        <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(139, 90, 43, 0.15); padding: 10px 15px; border-radius: 8px; border: 1px solid rgba(139, 90, 43, 0.3); font-family: 'Segoe UI', sans-serif; color: #4a3018; font-size: 14px; margin-bottom: 10px;">
            <span>👤 <b>Active User:</b> {st.session_state.username} [{role_label}{branch_info}]</span>
            <span>🟢 <b>Local Time:</b> <span id="eat-timer" style="font-family: monospace; font-weight: bold;">--:--:--</span></span>
        </div>
        """
        components.html(header_html, height=45)

    if st.session_state.theme == "⚡ God Mode":
        st.markdown("""<div class="animated-header-box"><h1 style="color: #ffffff !important; margin: 0; font-size: 2.2em; text-shadow: 0 0 10px rgba(0,243,255,0.8);">⚡ Dashboard Command Center</h1><p style="color: #00f3ff !important; margin: 5px 0 0 0; font-size: 1.1em;">God Mode: Active</p></div>""", unsafe_allow_html=True)
    elif st.session_state.theme == "☀️ Light Mode":
        st.markdown("""<div class="animated-header-box"><h1 style="color: #ffffff !important; margin: 0; font-size: 2.2em; text-shadow: 1px 1px 2px rgba(0,0,0,0.2);">🪵 Portfolio Reconciliation App</h1><p style="color: #f5eedc !important; margin: 5px 0 0 0; font-size: 1.1em;">Interactive Python Demo</p></div>""", unsafe_allow_html=True)
    else:
        st.markdown("""<div class="animated-header-box"><h1 style="color: #ffffff !important; margin: 0; font-size: 2.2em; text-shadow: 1px 1px 2px rgba(0,0,0,0.5);">🌊 Portfolio Reconciliation App</h1><p style="color: #dbeafe !important; margin: 5px 0 0 0; font-size: 1.1em;">Interactive Python Demo</p></div>""", unsafe_allow_html=True)

if not st.session_state.logged_in:
    render_header()
    st.markdown("### 🔐 Demo Sign-In")
    st.info("**For portfolio review, use Username:** `Admin_Demo` **and Password:** `demo123`")
    with st.form("login_form"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submit_login = st.form_submit_button("Access Portal", use_container_width=True)
        if submit_login:
            clean_user = username.strip()
            clean_pass = password.strip()
            matched_user = next((k for k in USERS.keys() if k.lower() == clean_user.lower()), None)
            
            if matched_user and verify_password(USERS[matched_user]["password_hash"], clean_pass):
                st.session_state.logged_in = True
                st.session_state.username = matched_user
                st.session_state.role = USERS[matched_user]["role"]
                st.session_state.theme = "☀️ Light Mode"
                st.session_state.god_mode_unlocked = False
                st.session_state.theme_toggle_count = 0
                if USERS[matched_user]["role"] in ["HQ", "Admin"]:
                    st.session_state.app_page = "hq_operations"
                else:
                    st.session_state.app_page = "daily_entry"
                st.rerun()
            else:
                st.error("❌ Invalid Username or Password.")
    st.stop()

def save_record(data):
    try:
        data["Branch_ID"] = normalize_branch_id(data["Branch_ID"])
        if is_sandbox_active():
            sandbox_id = get_next_record_id()
            record_copy = dict(data)
            record_copy["_sandbox_id"] = sandbox_id
            record_copy["_voided"] = False
            st.session_state.sandbox_volatile_records.append(record_copy)
            invalidate_data_cache()
            return sandbox_id
        bot_audit_msg = ""
        if data["Variance"] != 0:
            bot_audit_msg = f"[🤖 Background Bot Audit: Variance of {format_ksh(data['Variance'])} flagged for review.]"
        data["Notes"] = f"{data['Notes']} {bot_audit_msg}".strip() if data["Notes"] else bot_audit_msg

        new_id = get_next_record_id()
        run_db_query('''INSERT INTO records (id, entry_date, timestamp, entered_by, branch_id, methods_used, system_total, shop_total, variance, notes, breakdown, status, hq_feedback) 
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', 
                  (new_id, data["Date"], data["Timestamp"], data["Entered_By"], data["Branch_ID"], data["Methods_Used"], 
                   data["System_Total"], data["Shop_Total"], data["Variance"], data["Notes"], data.get("Breakdown", "{}"), 
                   data.get("Status", "Pending Review"), data.get("HQ_Feedback", "")))
        invalidate_data_cache()
        return new_id
    except Exception as e:
        st.error(f"Failed to save record: {e}")
        return None

def update_record(record_id, data):
    try:
        data["Branch_ID"] = normalize_branch_id(data["Branch_ID"])
        if is_sandbox_active() and record_id < 0:
            rec = _get_sandbox_record_by_id(record_id)
            if rec:
                rec.update({
                    "Date": data["Date"], "Timestamp": data["Timestamp"], "Entered_By": data["Entered_By"],
                    "Branch_ID": data["Branch_ID"], "Methods_Used": data["Methods_Used"],
                    "System_Total": data["System_Total"], "Shop_Total": data["Shop_Total"],
                    "Variance": data["Variance"], "Notes": data["Notes"],
                    "Breakdown": data.get("Breakdown", "{}"), "Status": data.get("Status", rec.get("Status")),
                    "HQ_Feedback": data.get("HQ_Feedback", rec.get("HQ_Feedback", "")),
                })
                invalidate_data_cache()
            return
        if is_sandbox_active():
            return
        run_db_query('''UPDATE records SET entry_date = ?, timestamp = ?, entered_by = ?, branch_id = ?, methods_used = ?, system_total = ?, shop_total = ?, variance = ?, notes = ?, breakdown = ?, status = ?, hq_feedback = ? WHERE id = ? AND is_voided = 0''', (data["Date"], data["Timestamp"], data["Entered_By"], data["Branch_ID"], data["Methods_Used"], data["System_Total"], data["Shop_Total"], data["Variance"], data["Notes"], data.get("Breakdown", "{}"), data.get("Status", "Pending Review"), data.get("HQ_Feedback", ""), record_id))
        invalidate_data_cache()
    except Exception as e:
        st.error(f"Failed to update record: {e}")

def _get_sandbox_record_by_id(record_id):
    for r in st.session_state.sandbox_volatile_records:
        if r.get("_sandbox_id") == record_id:
            return r
    return None

def update_record_system_side(record_id, sys_vals, shop_vals, total_sys, total_shop, variance, notes):
    try:
        if is_sandbox_active() and record_id < 0:
            rec = _get_sandbox_record_by_id(record_id)
            if rec:
                breakdown = json.loads(rec.get("Breakdown", "{}") or "{}")
                breakdown["sys"] = sys_vals
                breakdown["shop"] = shop_vals
                rec["Breakdown"] = json.dumps(breakdown)
                rec["System_Total"] = total_sys
                rec["Shop_Total"] = total_shop
                rec["Variance"] = variance
                rec["Notes"] = notes
                rec["Status"] = "Finalized by HQ"
            return
        if is_sandbox_active():
            return
        row = run_db_query("SELECT breakdown FROM records WHERE id = ? AND is_voided = 0", (record_id,), fetchone=True)
        if row:
            breakdown = json.loads(row[0]) if row[0] else {}
            breakdown["sys"] = sys_vals
            breakdown["shop"] = shop_vals
            run_db_query('''UPDATE records SET system_total = ?, shop_total = ?, variance = ?, notes = ?, breakdown = ?, status = 'Finalized by HQ' WHERE id = ?''', (total_sys, total_shop, variance, notes, json.dumps(breakdown), record_id))
            invalidate_data_cache()
    except Exception as e:
        st.error(f"Failed to finalize record: {e}")

def flag_record_issue(record_id, feedback_msg):
    try:
        run_db_query('''UPDATE records SET status = 'Flagged by HQ', hq_feedback = ? WHERE id = ?''', (feedback_msg, record_id))
        invalidate_data_cache()
    except Exception:
        pass

def delete_record(record_id):
    try:
        run_db_query("UPDATE records SET is_voided = 1 WHERE id = ?", (record_id,))
        invalidate_data_cache()
    except Exception:
        pass

def _can_delete_record():
    return st.session_state.role in ("Admin", "HQ")

def _can_edit_record(record_branch=None):
    if not can_user_edit_records():
        return False
    if st.session_state.role in ("Admin", "HQ"):
        return True
    if st.session_state.role == "Shop":
        assigned = SHOP_BRANCH_MAPPING.get(st.session_state.username)
        return record_branch is None or branch_matches(record_branch, assigned)
    return False

def _start_edit_record(record_id):
    st.session_state.edit_record_id = record_id
    st.session_state.app_page = "daily_entry"
    st.session_state.selected_record_id = None

def render_detailed_report(sys_totals, shop_totals, total_sys, total_shop, variance, notes="", status="Pending Review", feedback="", record_id=None, record_branch=None):
    st.markdown("<div class='summary-card' style='text-align: left; position: relative;'>", unsafe_allow_html=True)
    if record_id is not None:
        c_head1, c_head2, c_head3 = st.columns([6, 2, 2])
        with c_head1:
            branch_line = f" &nbsp;|&nbsp; 🏪 {display_branch(record_branch)}" if record_branch else ""
            st.markdown(f"<h2 style='margin-top: 0; margin-bottom: 10px;'>📋 Official Reconciliation Report <span style='font-size: 0.6em; color: gray;'>(DB ID: #{record_id})</span>{branch_line}</h2>", unsafe_allow_html=True)
        with c_head2:
            if _can_edit_record(record_branch):
                if st.button("✏️ Edit", key=f"top_edit_{record_id}", use_container_width=True):
                    _start_edit_record(record_id)
                    st.rerun()
        with c_head3:
            if _can_delete_record():
                if st.button("🗑️ Delete", key=f"top_del_{record_id}", use_container_width=True):
                    delete_record(record_id)
                    st.success(f"Record #{record_id} voided.")
                    st.rerun()
    else:
        st.markdown(f"<h2 style='margin-top: 0; margin-bottom: 10px;'>📋 Official Reconciliation Report</h2>", unsafe_allow_html=True)

    st.markdown(f"<p><b>Status:</b> <span style='color: {'#10b981' if status=='Finalized by HQ' else '#ef4444'};'>{status}</span></p>", unsafe_allow_html=True)
    
    if feedback:
        safe_feedback = html.escape(feedback)
        st.markdown(f"<div style='background-color: rgba(239, 68, 68, 0.1); border-left: 4px solid #ef4444; padding: 10px; margin-bottom: 15px;'><b>🚨 HQ Feedback:</b> {safe_feedback}</div>", unsafe_allow_html=True)

    report_text = f"Official Reconciliation Report. Status: {status}. "
    
    if sys_totals:
        st.markdown("#### 🖥️ System Side")
        for k, v in sys_totals.items(): 
            st.markdown(f"- **System {k}:** {format_ksh(v)}")
            report_text += f"System {k} is {v} shillings. "
        st.markdown("<br>", unsafe_allow_html=True)
    
    st.markdown("#### 🏪 Shop Side", unsafe_allow_html=True)
    for k, v in shop_totals.items(): 
        st.markdown(f"- **Shop {k}:** {format_ksh(v)}")
        report_text += f"Shop {k} is {v} shillings. "
    
    if notes: 
        display_notes = filter_notes_for_viewer(notes)
        if display_notes:
            safe_notes = html.escape(display_notes)
            st.markdown(f"<br>**Notes / Audit:** {safe_notes}", unsafe_allow_html=True)
    
    if sys_totals:
        st.markdown("<hr style='border: 1px solid rgba(139, 90, 43, 0.2); margin: 15px 0;'>#### 📊 Breakdown by Method", unsafe_allow_html=True)
        for method in sys_totals.keys():
            sys_val = sys_totals.get(method, 0.0)
            shop_val = shop_totals.get(method, 0.0)
            method_var = shop_val - sys_val
            if method_var > 0: 
                st.markdown(f"<div class='method-breakdown'><b>{method}:</b> <span style='color: #10b981;'>Excess +{format_ksh(method_var)}</span></div>", unsafe_allow_html=True)
            elif method_var < 0: 
                st.markdown(f"<div class='method-breakdown'><b>{method}:</b> <span style='color: #ef4444;'>Short {format_ksh(abs(method_var))}</span></div>", unsafe_allow_html=True)
            else: 
                st.markdown(f"<div class='method-breakdown'><b>{method}:</b> <span style='color: #3b82f6;'>Balanced (KSh 0.00)</span></div>", unsafe_allow_html=True)

    st.markdown("<hr style='border: 1px solid rgba(139, 90, 43, 0.2); margin: 15px 0;'>#### 🏁 Final Overall Status", unsafe_allow_html=True)
    
    col_status, col_pop = st.columns([3, 1])
    with col_status:
        if variance > 0: 
            st.markdown(f"<p class='status-excess' style='margin:0;'>📈 OVERALL EXCESS: +{format_ksh(variance)}</p>", unsafe_allow_html=True)
        elif variance < 0: 
            st.markdown(f"<p class='status-short' style='margin:0;'>📉 OVERALL SHORT: {format_ksh(abs(variance))}</p>", unsafe_allow_html=True)
        else: 
            st.markdown(f"<p class='status-balanced' style='margin:0;'>⚖️ PERFECTLY BALANCED: KSh 0.00</p>", unsafe_allow_html=True)

    if record_id is not None and st.session_state.role in ["Admin", "HQ"]:
        with col_pop:
            with st.popover("🚩 Flag Issue"):
                with st.form(key=f"tiny_flag_{record_id}"):
                    tiny_msg = st.text_input("Issue description for shop:")
                    if st.form_submit_button("Send"):
                        if tiny_msg:
                            flag_record_issue(record_id, tiny_msg)
                            st.success("Flagged sent!")
                            st.rerun()

    st.markdown("<br>", unsafe_allow_html=True)
    if can_use_read_aloud():
        if st.button(f"🔊 Read Out Loud (ID: {random.randint(100,999)})", key=f"audio_btn_{record_id if record_id else random.randint(1,9999)}"):
            st.markdown(get_audio_html(report_text), unsafe_allow_html=True)
        
    st.markdown("</div>", unsafe_allow_html=True)

if st.session_state.nav_view == "edit_profile":
    render_header()
    st.markdown("## 👤 Edit Profile Picture")
    st.write(f"Updating avatar for account: **{st.session_state.username}**")
    
    current_avatar = load_user_avatar(st.session_state.username)
    if current_avatar:
        st.markdown(f'<img src="data:image/png;base64,{current_avatar}" style="width: 120px; height: 120px; border-radius: 50%; border: 3px solid #3b82f6; object-fit: cover; margin-bottom: 15px;">', unsafe_allow_html=True)
    
    uploaded_file = st.file_uploader("Choose new profile photo", type=["jpg", "png", "jpeg"])
    if uploaded_file is not None:
        bytes_data = uploaded_file.getvalue()
        b64_str = base64.b64encode(bytes_data).decode()
        if st.button("Save New Avatar", type="primary"):
            save_user_avatar(st.session_state.username, b64_str)
            st.success("Avatar updated successfully!")
            st.session_state.nav_view = "main"
            st.rerun()
            
    if st.button("⬅️ Back to Dashboard"):
        st.session_state.nav_view = "main"
        st.rerun()
    st.stop()

with st.sidebar:
    st.markdown("""<div style="background-color: rgba(16, 185, 129, 0.1); border: 1px solid rgba(16, 185, 129, 0.3); padding: 8px 12px; border-radius: 8px; margin-bottom: 20px; display: flex; align-items: center; justify-content: center; gap: 8px;"><span class="pulsing-dot" style="color: #10b981; font-size: 14px;">🟢</span><span style="font-size: 0.85em; font-weight: bold; letter-spacing: 0.5px;">DEMO SYSTEM ONLINE</span></div>""", unsafe_allow_html=True)
    
    st.markdown("## 👤 User Profile")
    avatar_b64 = load_user_avatar(st.session_state.username)
    if avatar_b64:
        st.markdown(f'<img src="data:image/png;base64,{avatar_b64}" style="width: 90px; height: 90px; border-radius: 50%; border: 2px solid #3b82f6; object-fit: cover; margin-bottom: 10px;">', unsafe_allow_html=True)
    else:
        st.markdown("*(No avatar uploaded)*")
        
    if st.button("✏️ Edit Profile Photo", use_container_width=True):
        st.session_state.nav_view = "edit_profile"
        st.rerun()

    st.write(f"**Account:** {st.session_state.username}")
    st.write(f"**Role Level:** {st.session_state.role}")
    st.markdown("---")
    st.markdown("## 🧭 Navigation")

    is_admin_unlocked = is_admin_user() and st.session_state.god_mode_unlocked
    nav_items = []
    
    if st.session_state.role in ["Admin", "HQ"] or is_admin_unlocked:
        nav_items.append(("hq_operations", "🏢 HQ Operations"))
        
    if st.session_state.role in ["Admin", "Shop", "HQ"] or is_admin_unlocked:
        nav_items.append(("daily_entry", "📝 Daily Entry"))
        
    nav_items.append(("historical", "🗄️ Historical Records"))
    
    if st.session_state.role in ["Admin", "HQ"] or is_admin_unlocked:
        nav_items.append(("analytics", "📈 Analytics Dashboard"))
        
    if st.session_state.role == "Admin" or is_admin_unlocked:
        nav_items.append(("system_admin", "⚙️ System Admin"))
        
    if is_admin_unlocked:
        nav_items.append(("god_mode", "⚡ God Mode"))

    for page_key, page_label in nav_items:
        is_active = st.session_state.app_page == page_key
        if st.button(page_label, key=f"nav_{page_key}", use_container_width=True, type="primary" if is_active else "secondary"):
            st.session_state.app_page = page_key
            st.session_state.selected_record_id = None
            st.rerun()

    st.markdown("---")
    if st.button("🚪 Log Out", key="logout_btn", use_container_width=True):
        st.session_state.logged_in = False
        st.session_state.username = ""
        st.session_state.role = ""
        st.session_state.app_page = "main"
        st.session_state.selected_record_id = None
        st.rerun()
        
    st.markdown("---")
    st.markdown("## 🎨 Appearance")
    
    is_admin = is_admin_user()
    
    if is_admin and st.session_state.god_mode_unlocked:
        theme_options = ["⚡ God Mode", "🌙 Dark Mode", "☀️ Light Mode"]
    else:
        theme_options = ["☀️ Light Mode", "🌙 Dark Mode"]
        
    current_theme = st.session_state.theme
    if current_theme not in theme_options:
        current_theme = "☀️ Light Mode"
        st.session_state.theme = current_theme
        
    selected_theme = st.radio("Display Theme", theme_options, index=theme_options.index(current_theme))
    
    if selected_theme != st.session_state.theme:
        st.session_state.theme_toggle_count += 1
        st.session_state.theme = selected_theme
        
        if is_admin and not st.session_state.god_mode_unlocked:
            if st.session_state.theme_toggle_count >= 4:
                st.session_state.god_mode_unlocked = True
                st.session_state.theme = "⚡ God Mode"
                st.toast("🔓 Secret God Mode Unlocked!", icon="⚡")
        st.rerun()

render_header()

if st.session_state.app_page == "hq_operations":
    st.markdown("<div class='page-container'>", unsafe_allow_html=True)
    st.subheader("🏢 HQ Operations")
    c_top1, c_top2 = st.columns([4, 1])
    with c_top1:
        st.caption("Review pending shop submissions.")
    with c_top2:
        if st.button("➕ Create New Record", use_container_width=True, type="primary"):
            st.session_state.app_page = "daily_entry"
            st.session_state.edit_record_id = None
            st.rerun()
    st.markdown("---")
    st.markdown("#### ⏳ Pending Shop Submissions")
    
    df_all = load_data()
    pending_df = df_all[df_all['status'] == 'Pending Review'] if not df_all.empty else pd.DataFrame()
    
    if pending_df.empty:
        st.success("✅ All clear! There are no pending records to review right now.")
    else:
        pending_df = pending_df.sort_values(by=["entry_date", "id"], ascending=[False, False])
        for _, row in pending_df.iterrows():
            rec_id = row['id']
            var = row['variance']
            var_color = "#10b981" if var > 0 else ("#ef4444" if var < 0 else "#3b82f6")
            var_label = f"+{format_ksh(var)}" if var > 0 else (format_ksh(var) if var < 0 else "Balanced")
            st.markdown(f"""<div class='record-list-card'><div style='display:flex; justify-content:space-between;'><div><b>Pending DB #{rec_id}</b> &nbsp;|&nbsp; 📅 {row['entry_date']} &nbsp;|&nbsp; 🏪 {display_branch(row.get('branch_id', ''))}</div><div><span style='color:{var_color}; font-weight:bold;'>{var_label}</span></div></div></div>""", unsafe_allow_html=True)
            if st.button(f"🔍 Open for HQ Finalization (DB #{rec_id})", key=f"hq_open_{rec_id}"):
                st.session_state.selected_record_id = rec_id
                st.session_state.app_page = "record_detail"
                st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

elif st.session_state.app_page == "daily_entry":
    st.markdown("<div class='page-container'>", unsafe_allow_html=True)
    edit_id = st.session_state.edit_record_id
    edit_rec = load_record_by_id(edit_id) if edit_id else None
    is_edit_mode = edit_rec is not None

    if is_edit_mode:
        st.subheader(f"✏️ Edit Record (DB #{edit_id})")
    else:
        st.subheader("📝 Daily Reconciliation Entry")

    default_date = date.today()
    default_branch = None
    default_methods = []
    default_sys = {}
    default_shop = {}
    default_notes = ""
    if is_edit_mode:
        try:
            default_date = datetime.strptime(edit_rec["entry_date"], "%Y-%m-%d").date()
        except (ValueError, TypeError):
            default_date = date.today()
        default_branch = edit_rec["branch_id"]
        default_methods = [m.strip() if m.strip() != "Check" else "Cheque" for m in (edit_rec.get("methods_used") or "").split(",") if m.strip()]
        try:
            breakdown = json.loads(edit_rec.get("breakdown") or "{}")
            default_sys = breakdown.get("sys", {})
            default_shop = breakdown.get("shop", {})
        except json.JSONDecodeError:
            pass
        default_notes = filter_notes_for_viewer(edit_rec.get("notes", ""))

    entry_date = st.date_input("📅 Entry Date", value=default_date, key="daily_entry_date")
    
    if st.session_state.role == "Shop":
        branch = SHOP_BRANCH_MAPPING.get(st.session_state.username)
        st.info(f"📍 {display_branch(branch)}")
    else:
        branch_options = get_branch_select_options(include_placeholder=True)
        default_idx = branch_options.index(default_branch) if default_branch in branch_options else 0
        branch = st.selectbox("Select Branch", branch_options, index=default_idx, key="daily_branch_select")

    payment_methods = st.multiselect("Select Payment Methods to Reconcile:", ["Cash", "M-Pesa", "Bank", "Agents", "Cheque"], default=default_methods if default_methods else None)

    if payment_methods:
        with st.form("reconciliation_form"):
            sys_vals = {}
            if st.session_state.role != "Shop":
                st.markdown("### 🖥️ System Side")
                sys_cols = st.columns(len(payment_methods))
                for i, method in enumerate(payment_methods):
                    with sys_cols[i]:
                        sys_vals[method] = st.number_input(f"System {method}", value=float(default_sys.get(method, 0.0)), step=1.0)

            st.markdown("### 🏪 Shop Side")
            shop_vals = {}
            for method in payment_methods:
                shop_vals[method] = st.number_input(f"Shop {method} Total", value=float(default_shop.get(method, 0.0)), step=1.0)

            general_notes = st.text_input("General Notes:", value=default_notes)
            submit_btn = st.form_submit_button("Calculate & Save Record", use_container_width=True)

        if submit_btn:
            total_sys = sum(sys_vals.values()) if sys_vals else 0.0
            total_shop = sum(shop_vals.values())
            variance = total_shop - total_sys if sys_vals else total_shop
            record = {
                "Date": str(entry_date), "Timestamp": get_kenya_time_str(), "Entered_By": st.session_state.username,
                "Branch_ID": branch, "Methods_Used": ", ".join(payment_methods), "System_Total": total_sys,
                "Shop_Total": total_shop, "Variance": variance, "Notes": general_notes,
                "Breakdown": json.dumps({"sys": sys_vals, "shop": shop_vals}),
                "Status": edit_rec.get("status", "Pending Review") if is_edit_mode else ("Finalized by HQ" if st.session_state.role != "Shop" else "Pending Review"),
                "HQ_Feedback": edit_rec.get("hq_feedback", "") if is_edit_mode else ""
            }
            if is_edit_mode:
                update_record(edit_id, record)
                st.success("Updated!")
            else:
                save_record(record)
                st.success("Saved!")
            st.session_state.app_page = "historical"
            st.rerun()

elif st.session_state.app_page == "historical":
    st.markdown("<div class='page-container'>", unsafe_allow_html=True)
    st.subheader("🗄️ Historical Records")
    df_all = load_data()
    
    if not df_all.empty:
        df_all = df_all.sort_values(by=["entry_date", "id"], ascending=[False, False])
        for _, row in df_all.iterrows():
            rec_id = row['id']
            var = row['variance']
            var_color = "#10b981" if var > 0 else ("#ef4444" if var < 0 else "#3b82f6")
            st.markdown(f"""<div class='record-list-card'><div style='display:flex; justify-content:space-between;'><div><b>Report (DB ID: #{rec_id})</b> &nbsp;|&nbsp; 📅 {row['entry_date']} &nbsp;|&nbsp; 🏪 {display_branch(row.get('branch_id', ''))}</div><div><span style='color:{var_color}; font-weight:bold;'>{format_ksh(var)}</span></div></div></div>""", unsafe_allow_html=True)
            if st.button(f"📋 Open Report #{rec_id}", key=f"open_rec_{rec_id}"):
                st.session_state.selected_record_id = rec_id
                st.session_state.app_page = "record_detail"
                st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

elif st.session_state.app_page == "record_detail":
    st.markdown("<div class='page-container'>", unsafe_allow_html=True)
    rec_id = st.session_state.selected_record_id
    if st.button("⬅️ Back"):
        st.session_state.app_page = "historical"
        st.rerun()
    if rec_id:
        row = load_record_by_id(rec_id)
        if row:
            breakdown = json.loads(row.get('breakdown', '{}') or '{}')
            render_detailed_report(breakdown.get("sys", {}), breakdown.get("shop", {}), row['system_total'], row['shop_total'], row['variance'], row['notes'], row.get('status', 'Pending Review'), row.get('hq_feedback', ''), record_id=rec_id, record_branch=row.get('branch_id'))
    st.markdown("</div>", unsafe_allow_html=True)

elif st.session_state.app_page == "analytics":
    st.markdown("<div class='page-container'>", unsafe_allow_html=True)
    st.subheader("📊 Financial Variance Overview")
    df_dash = load_data()
    if not df_dash.empty:
        trend_df = df_dash.groupby('entry_date')['variance'].sum().reset_index()
        st.bar_chart(data=trend_df, x='entry_date', y='variance')
    st.markdown("</div>", unsafe_allow_html=True)

elif st.session_state.app_page == "system_admin":
    st.markdown("<div class='page-container'>", unsafe_allow_html=True)
    st.subheader("⚙️ System Administration")
    st.write("System health monitoring available for Demo Admin.")
    st.markdown("</div>", unsafe_allow_html=True)

elif st.session_state.app_page == "god_mode":
    st.markdown("<div class='page-container'>", unsafe_allow_html=True)
    st.subheader("⚡ God Mode Terminal")
    st.write("Demonstration Mode Active: AI interactions are simulated for this portfolio version.")
    if st.button("Run AI Security Audit Demo"):
        st.success("Simulated AI output: No anomalies detected in the current SQLite database.")
    st.markdown("</div>", unsafe_allow_html=True)
