
import sys
import time
import threading

try:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass
import concurrent.futures
import queue
import os
import re
import random
import sqlite3
import json
import requests
import uuid
import urllib.parse
from datetime import datetime, timedelta
from flask import Flask, request, jsonify, send_from_directory, Response, send_file, redirect, stream_with_context
from flask_compress import Compress

from collections import defaultdict
import time

# --- ANTI-SCRAPING PROTECTIONS ---
API_SECRET_KEY = os.environ.get("API_SECRET_KEY", "srm-hub-protected-x9f2")
ip_rate_limits = defaultdict(list)
MAX_LOGIN_ATTEMPTS = 30
RATE_LIMIT_WINDOW = 60 # seconds

def is_rate_limited(ip, *args):
    now = time.time()
    # clean old timestamps
    ip_rate_limits[ip] = [t for t in ip_rate_limits[ip] if now - t < RATE_LIMIT_WINDOW]
    if len(ip_rate_limits[ip]) >= MAX_LOGIN_ATTEMPTS:
        return True
    ip_rate_limits[ip].append(now)
    return False
from functools import lru_cache
import base64
from flask_cors import CORS

app = Flask(__name__, static_folder='.')
CORS(app)
Compress(app)

sync_jobs = {}
_STUDENT_COURSES_CACHE = {}



import os

DATABASE_URL = os.environ.get('DATABASE_URL')

if DATABASE_URL:
    try:
        import psycopg2
        from psycopg2.extras import RealDictCursor
    except ImportError:
        print("[DB] WARNING: psycopg2 not installed but DATABASE_URL is set! Falling back to SQLite.")
        DATABASE_URL = None

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'hub.db')


@app.post("/api/campusweb_sync")
def campusweb_sync():
    data = request.json
    net_id = data.get('net_id')
    password = data.get('password')
    if not net_id or not password:
        return jsonify({"success": False, "error": "Missing credentials"}), 400
        
    client_ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    if is_rate_limited(client_ip):
        return jsonify({"success": False, "error": "Too many sync attempts. Please wait a minute."}), 429
        
    try:
        from scrapers import cw_scraper
        res = cw_scraper.scrape_campusweb(net_id, password)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


def get_db():
    if DATABASE_URL:
        return psycopg2.connect(DATABASE_URL)
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn

def strip_base64_images(items, table_name):
    col = 'image_url' # all these tables use image_url
    for item in items:
        if col in item and item[col] and item[col].startswith('data:image'):
            item[col] = f"/api/image/{table_name}/{item['id']}"
    return items

def clean_net_id(val):
    if not val:
        return ''
    return str(val).split('@')[0].strip().lower()

@app.route('/api/track_open', methods=['POST'])
def track_open():
    data = request.json or {}
    net_id = clean_net_id(data.get('net_id', ''))
    if not net_id:
        return jsonify({'success': False})
    
    conn = get_db()
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()
    try:
        if DATABASE_URL:
            cur.execute("UPDATE students SET last_opened_at = %s WHERE net_id = %s", (now, net_id))
        else:
            cur.execute("UPDATE students SET last_opened_at = ? WHERE net_id = ?", (now, net_id))
        conn.commit()
    except Exception as e:
        pass
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

@app.route('/api/image/<table>/<int:item_id>', methods=['GET'])
def get_image_data(table, item_id):
    valid_tables = {'class_chats': 'image_url', 'marketplace': 'image_url', 'club_events': 'image_url', 'lost_found': 'image_url'}
    if table not in valid_tables: return "Invalid table", 400
    
    conn = get_db()
    cur = conn.cursor()
    col = valid_tables[table]
    try:
        if DATABASE_URL:
            cur.execute(f"SELECT {col} FROM {table} WHERE id = %s", (item_id,))
        else:
            cur.execute(f"SELECT {col} FROM {table} WHERE id = ?", (item_id,))
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
        
    if not row or not row[0] or not str(row[0]).startswith('data:image'):
        return "Not found", 404
        
    try:
        header, encoded = str(row[0]).split(',', 1)
        mime_type = header.split(';')[0].split(':')[1]
        import base64
        from io import BytesIO
        img_bytes = base64.b64decode(encoded)
        response = send_file(BytesIO(img_bytes), mimetype=mime_type)
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        return response
    except Exception as e:
        return str(e), 400


def init_db():
    conn = get_db()
    cur = conn.cursor()
    if DATABASE_URL:
        cur.execute('''CREATE TABLE IF NOT EXISTS students (
            net_id TEXT PRIMARY KEY, name TEXT, register_no TEXT,
            overall_attendance REAL DEFAULT 0, est_cgpa REAL DEFAULT 0, synced_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS projects (
            id SERIAL PRIMARY KEY, title TEXT NOT NULL, description TEXT, tech_stack TEXT,
            github_url TEXT, demo_url TEXT, submitted_by TEXT, net_id TEXT, submitted_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS marketplace (
            id SERIAL PRIMARY KEY, title TEXT NOT NULL, description TEXT, category TEXT, price TEXT, phone_no TEXT, image_url TEXT,
            seller_name TEXT, net_id TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS campus_wall (
            id SERIAL PRIMARY KEY, message TEXT NOT NULL, author TEXT, likes INTEGER DEFAULT 0, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS cab_sharing (
            id SERIAL PRIMARY KEY, destination TEXT NOT NULL, travel_date TEXT, travel_time TEXT, spots TEXT, phone_no TEXT,
            creator_name TEXT, net_id TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS club_events (
            id SERIAL PRIMARY KEY, club_name TEXT NOT NULL, event_title TEXT NOT NULL, event_date TEXT, registration_link TEXT, image_url TEXT,
            created_by TEXT, net_id TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS lost_found (
            id SERIAL PRIMARY KEY, title TEXT NOT NULL, description TEXT, category TEXT, location TEXT, image_url TEXT,
            poster_name TEXT, net_id TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS music_hub (
            id SERIAL PRIMARY KEY, title TEXT NOT NULL, artist TEXT, audio_data TEXT NOT NULL, cover_data TEXT,
            uploaded_by TEXT, net_id TEXT, created_at TEXT, order_index INTEGER DEFAULT 0)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS music_logs (
            id SERIAL PRIMARY KEY, track_id INTEGER, title TEXT, artist TEXT, user_name TEXT, net_id TEXT, played_at TEXT)'''
        )
        cur.execute('''CREATE TABLE IF NOT EXISTS class_chats (
            id SERIAL PRIMARY KEY, section TEXT NOT NULL, sender_name TEXT, sender_net_id TEXT, message TEXT, image_url TEXT, deleted_for_all INTEGER DEFAULT 0, deleted_by TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS spotted_feed (
            id SERIAL PRIMARY KEY, message TEXT NOT NULL, likes INTEGER DEFAULT 0, net_id TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS wall_comments (
            id SERIAL PRIMARY KEY, post_id INTEGER NOT NULL, message TEXT NOT NULL, author TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS spotted_comments (
            id SERIAL PRIMARY KEY, post_id INTEGER NOT NULL, message TEXT NOT NULL, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS spotted_likes (
            id SERIAL PRIMARY KEY, post_id INTEGER NOT NULL, net_id TEXT NOT NULL, UNIQUE(post_id, net_id))''')
        cur.execute('''CREATE TABLE IF NOT EXISTS push_subscriptions (
            id SERIAL PRIMARY KEY, net_id TEXT, endpoint TEXT UNIQUE NOT NULL, p256dh TEXT, auth TEXT, timetable_json TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS user_music_library (
            net_id TEXT PRIMARY KEY, library_data TEXT, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS bc_sessions (
            sid TEXT PRIMARY KEY, yt_cookie TEXT, yt_oauth TEXT, yt_connected INTEGER DEFAULT 1, yt_selected_channel TEXT,
            sp_dc TEXT, sp_connected INTEGER DEFAULT 1, discord_token TEXT, discord_connected INTEGER DEFAULT 0,
            discord_enabled INTEGER DEFAULT 0, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
        conn.commit()
        for table, col, ctype in [
            ('students', 'created_at', 'TEXT'),
            ('students', 'last_opened_at', 'TEXT'),
            ('students', 'academia_status', "TEXT DEFAULT 'Pending'"),
            ('students', 'academia_login_at', 'TEXT'),
            ('students', 'academia_error', 'TEXT'),
            ('students', 'portal_status', "TEXT DEFAULT 'Pending'"),
            ('students', 'portal_login_at', 'TEXT'),
            ('students', 'portal_error', 'TEXT'),
            ('music_hub', 'play_count', 'INTEGER DEFAULT 0'),
            ('class_chats', 'reactions', "TEXT DEFAULT '{}'"),
            ('push_subscriptions', 'timetable_json', 'TEXT'),
            ('bc_sessions', 'yt_oauth', 'TEXT')
        ]:
            try:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ctype}")
                conn.commit()
            except Exception:
                conn.rollback()

        try:
            cur.execute("ALTER TABLE music_hub ADD COLUMN order_index INTEGER DEFAULT 0")
            conn.commit()
        except Exception:
            conn.rollback()

        try:
            cur.execute("ALTER TABLE music_hub ADD COLUMN lyrics TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found RENAME COLUMN item_name TO title")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found ADD COLUMN title TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found ADD COLUMN category TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found ADD COLUMN location TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found ADD COLUMN image_url TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found ADD COLUMN poster_name TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        for col, ctype in [('audio_url', 'TEXT'), ('deleted_for_all', 'INTEGER DEFAULT 0'), ('deleted_by', 'TEXT')]:
            try:
                cur.execute(f"ALTER TABLE class_chats ADD COLUMN {col} {ctype}")
                conn.commit()
            except Exception:
                conn.rollback()
        try:
            cur.execute("ALTER TABLE campus_wall ADD COLUMN net_id TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
    else:
        cur.execute('''CREATE TABLE IF NOT EXISTS students (
            net_id TEXT PRIMARY KEY, name TEXT, register_no TEXT,
            overall_attendance REAL DEFAULT 0, est_cgpa REAL DEFAULT 0, synced_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT, tech_stack TEXT,
            github_url TEXT, demo_url TEXT, submitted_by TEXT, net_id TEXT, submitted_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS marketplace (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT, category TEXT, price TEXT, phone_no TEXT, image_url TEXT,
            seller_name TEXT, net_id TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS campus_wall (
            id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL, author TEXT, likes INTEGER DEFAULT 0, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS cab_sharing (
            id INTEGER PRIMARY KEY AUTOINCREMENT, destination TEXT NOT NULL, travel_date TEXT, travel_time TEXT, spots TEXT, phone_no TEXT,
            creator_name TEXT, net_id TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS club_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, club_name TEXT NOT NULL, event_title TEXT NOT NULL, event_date TEXT, registration_link TEXT, image_url TEXT,
            created_by TEXT, net_id TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS lost_found (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT, category TEXT, location TEXT, image_url TEXT,
            poster_name TEXT, net_id TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS music_hub (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, artist TEXT, audio_data TEXT NOT NULL, cover_data TEXT,
            uploaded_by TEXT, net_id TEXT, created_at TEXT, order_index INTEGER DEFAULT 0)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS music_logs (
            id SERIAL PRIMARY KEY, track_id INTEGER, title TEXT, artist TEXT, user_name TEXT, net_id TEXT, played_at TEXT)'''
        )
        cur.execute('''CREATE TABLE IF NOT EXISTS class_chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT, section TEXT NOT NULL, sender_name TEXT, sender_net_id TEXT, message TEXT, image_url TEXT, deleted_for_all INTEGER DEFAULT 0, deleted_by TEXT, created_at TEXT, audio_url TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS spotted_feed (
            id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL, likes INTEGER DEFAULT 0, net_id TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS wall_comments (
            id SERIAL PRIMARY KEY, post_id INTEGER NOT NULL, message TEXT NOT NULL, author TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS spotted_comments (
            id SERIAL PRIMARY KEY, post_id INTEGER NOT NULL, message TEXT NOT NULL, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS spotted_likes (
            id SERIAL PRIMARY KEY, post_id INTEGER NOT NULL, net_id TEXT NOT NULL, UNIQUE(post_id, net_id))''')
        cur.execute('''CREATE TABLE IF NOT EXISTS push_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, net_id TEXT, endpoint TEXT UNIQUE NOT NULL, p256dh TEXT, auth TEXT, timetable_json TEXT, created_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS user_music_library (
            net_id TEXT PRIMARY KEY, library_data TEXT, updated_at TEXT)''')
        cur.execute('''CREATE TABLE IF NOT EXISTS bc_sessions (
            sid TEXT PRIMARY KEY, yt_cookie TEXT, yt_oauth TEXT, yt_connected INTEGER DEFAULT 1, yt_selected_channel TEXT,
            sp_dc TEXT, sp_connected INTEGER DEFAULT 1, discord_token TEXT, discord_connected INTEGER DEFAULT 0,
            discord_enabled INTEGER DEFAULT 0, updated_at TEXT)''')
        
        for table, col, ctype in [
            ('students', 'created_at', 'TEXT'),
            ('students', 'last_opened_at', 'TEXT'),
            ('students', 'academia_status', "TEXT DEFAULT 'Pending'"),
            ('students', 'academia_login_at', 'TEXT'),
            ('students', 'academia_error', 'TEXT'),
            ('students', 'portal_status', "TEXT DEFAULT 'Pending'"),
            ('students', 'portal_login_at', 'TEXT'),
            ('students', 'portal_error', 'TEXT'),
            ('music_hub', 'play_count', 'INTEGER DEFAULT 0'),
            ('class_chats', 'reactions', "TEXT DEFAULT '{}'"),
            ('push_subscriptions', 'timetable_json', 'TEXT'),
            ('bc_sessions', 'yt_oauth', 'TEXT')
        ]:
            try:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ctype}")
                conn.commit()
            except Exception:
                conn.rollback()

        try:
            cur.execute("ALTER TABLE music_hub ADD COLUMN order_index INTEGER DEFAULT 0")
            conn.commit()
        except Exception:
            conn.rollback()

        try:
            cur.execute("ALTER TABLE music_hub ADD COLUMN lyrics TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found RENAME COLUMN item_name TO title")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE class_chats ADD COLUMN audio_url TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found ADD COLUMN title TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found ADD COLUMN category TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found ADD COLUMN location TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found ADD COLUMN image_url TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE lost_found ADD COLUMN poster_name TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
        try:
            cur.execute("ALTER TABLE campus_wall ADD COLUMN net_id TEXT")
            conn.commit()
        except Exception:
            conn.rollback()
    conn.commit()
    cur.close()
    conn.close()

init_db()

def _normalize_student_net_id(raw_net_id):
    cid = clean_net_id(raw_net_id or '')
    if re.match(r'^[a-z]1\d{4}$', cid):
        cid = cid[0] + 'l' + cid[2:]
    return cid


def _compute_grade_point(percent):
    if percent >= 91:
        return 10.0
    if percent >= 81:
        return 9.0
    if percent >= 71:
        return 8.0
    if percent >= 61:
        return 7.0
    if percent >= 56:
        return 6.0
    if percent >= 50:
        return 5.0
    return 0.0


def _extract_subject_totals(sub):
    """Extract (course_obtained, course_max) from tests list, regex string, or summary fields."""
    if not isinstance(sub, dict):
        return 0.0, 0.0

    raw_tests = sub.get('tests')
    test_items = []
    if isinstance(raw_tests, list) and len(raw_tests) > 0:
        for t in raw_tests:
            if not isinstance(t, dict):
                continue
            t_name = str(t.get('test_name') or t.get('testName') or t.get('name') or 'Test').strip()
            try:
                max_v = float(t.get('max') if t.get('max') is not None else (t.get('total') or 0))
                obt_v = float(
                    t.get('obtained') if t.get('obtained') is not None
                    else (t.get('got') if t.get('got') is not None else (t.get('scored') or 0))
                )
            except (TypeError, ValueError):
                continue
            if max_v > 0:
                test_items.append((t_name, max_v, obt_v))

    if not test_items:
        perf_string = sub.get('Test Performance') or sub.get('performance') or sub.get('marks') or ""
        if perf_string:
            for t_name, max_str, obtained_str in re.findall(r'([^/]+)/([0-9.]+)\s*\|\s*([0-9.]+)', str(perf_string)):
                try:
                    max_v = float(max_str)
                    obt_v = float(obtained_str)
                    if max_v > 0:
                        test_items.append((t_name.strip(), max_v, obt_v))
                except ValueError:
                    pass

    if test_items:
        comp_tests = [x for x in test_items if not re.match(r'^(internal|total|overall|aggregate)', x[0], re.I)]
        active = comp_tests if comp_tests else test_items
        course_max = sum(x[1] for x in active)
        course_obtained = sum(x[2] for x in active)
        return course_obtained, course_max

    try:
        tot_max = float(sub.get('totalMax') if sub.get('totalMax') is not None else (sub.get('max') or 0))
        tot_got = float(sub.get('totalScored') if sub.get('totalScored') is not None else (sub.get('obtained') or 0))
        if tot_max > 0:
            return tot_got, tot_max
    except (TypeError, ValueError):
        pass

    return 0.0, 0.0


def _resolve_server_course_credits(sub):
    """Resolve official numeric credit on sub, falling back to SRM heuristics only when absent."""
    if not isinstance(sub, dict):
        return 3.0
    raw_cred = sub.get('credit') if sub.get('credit') is not None else sub.get('credits')
    if raw_cred is not None and raw_cred != '':
        try:
            parsed = float(raw_cred)
            if parsed >= 0:
                return parsed
        except (TypeError, ValueError):
            pass
    code = re.sub(r'[^A-Z0-9]', '', str(sub.get('courseCode') or sub.get('code') or sub.get('course_code') or '').upper())
    title = str(sub.get('courseTitle') or sub.get('title') or sub.get('name') or '').upper()
    if code == '21LEM201T' or 'PROFESSIONAL ETHICS' in title:
        return 0.0
    if code.endswith('J') or 'MAB' in code or 'MATHEMATICS' in title or 'CALCULUS' in title:
        return 4.0
    if code.endswith('P') or 'PRACTICAL' in title:
        return 2.0
    if code.endswith('L') or 'LAB' in title:
        return 1.5
    return 3.0


def save_student_to_db(net_id, name, register_no, att_data, marks_data, is_mock=False):
    try:
        clean_id = _normalize_student_net_id(net_id)
        if not clean_id:
            return

        safe_name = str(name or clean_id.upper() or 'Student').strip()
        if not safe_name:
            safe_name = clean_id.upper()
        safe_reg = str(register_no or clean_id.upper()).strip().upper() or clean_id.upper()

        # Calculate Attendance across all subjects (supports portal, cw_scraper, and academia formats)
        total_att = 0.0
        total_cls = 0.0
        for sub in (att_data or []):
            if not isinstance(sub, dict):
                continue
            try:
                if 'conducted' in sub:
                    tot_val = float(sub.get('conducted', 0) or 0)
                    if sub.get('present') is not None:
                        att_val = float(sub.get('present') or 0)
                    else:
                        abs_val = float(sub.get('absent', 0) or 0)
                        att_val = max(0.0, tot_val - abs_val)
                else:
                    att_val = float(sub.get('present') if sub.get('present') is not None else (sub.get('attended', 0) or 0))
                    tot_val = float(sub.get('total', 0) or 0)

                if tot_val > 0:
                    total_att += att_val
                    total_cls += tot_val
            except Exception:
                continue
        has_valid_att = total_cls > 0
        overall_att = round((total_att / total_cls) * 100, 1) if has_valid_att else 0.0

        # Calculate Est CGPA using actual credits & unified grading thresholds (2021 + 2026+ safe)
        total_grade_points = 0.0
        total_credits = 0.0
        for sub in (marks_data or []):
            if not isinstance(sub, dict):
                continue
            try:
                course_obtained, course_max = _extract_subject_totals(sub)
                if course_max > 0:
                    course_credits = _resolve_server_course_credits(sub)
                    if course_credits <= 0:
                        continue
                    percent = (course_obtained / course_max) * 100.0
                    gp = _compute_grade_point(percent)
                    total_grade_points += (gp * course_credits)
                    total_credits += course_credits
            except Exception:
                continue

        has_valid_marks = total_credits > 0
        cgpa = round((total_grade_points / total_credits), 2) if has_valid_marks else 0.0
        now_iso = datetime.utcnow().isoformat()

        conn = get_db()
        cur = conn.cursor()

        # Preserve previously synced valid scores if a partial sync happens to omit attendance or marks
        if is_mock or not has_valid_att:
            update_att = "overall_attendance=CASE WHEN COALESCE(students.overall_attendance, 0) > 0 THEN students.overall_attendance ELSE EXCLUDED.overall_attendance END"
            update_att_lite = "overall_attendance=CASE WHEN COALESCE(students.overall_attendance, 0) > 0 THEN students.overall_attendance ELSE excluded.overall_attendance END"
        else:
            update_att = "overall_attendance=EXCLUDED.overall_attendance"
            update_att_lite = "overall_attendance=excluded.overall_attendance"

        if is_mock or not has_valid_marks:
            update_cgpa = "est_cgpa=CASE WHEN COALESCE(students.est_cgpa, 0) > 0 THEN students.est_cgpa ELSE EXCLUDED.est_cgpa END"
            update_cgpa_lite = "est_cgpa=CASE WHEN COALESCE(students.est_cgpa, 0) > 0 THEN students.est_cgpa ELSE excluded.est_cgpa END"
        else:
            update_cgpa = "est_cgpa=EXCLUDED.est_cgpa"
            update_cgpa_lite = "est_cgpa=excluded.est_cgpa"

        if DATABASE_URL:
            cur.execute(f'''
                INSERT INTO students (net_id, name, register_no, overall_attendance, est_cgpa, synced_at, created_at, last_opened_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(net_id) DO UPDATE SET
                    name=CASE
                        WHEN upper(EXCLUDED.name) != upper(EXCLUDED.net_id) AND lower(EXCLUDED.name) != 'student' AND lower(EXCLUDED.name) NOT LIKE '%%offline%%'
                            THEN EXCLUDED.name
                        WHEN COALESCE(students.name, '') = '' THEN EXCLUDED.name
                        ELSE students.name
                    END,
                    register_no=CASE
                        WHEN upper(COALESCE(EXCLUDED.register_no, '')) LIKE 'RA%%' OR COALESCE(students.register_no, '') = ''
                            THEN EXCLUDED.register_no
                        ELSE students.register_no
                    END,
                    {update_att}, {update_cgpa},
                    synced_at=EXCLUDED.synced_at
            ''', (clean_id, safe_name, safe_reg, overall_att, cgpa, now_iso, now_iso, now_iso))
        else:
            cur.execute(f'''
                INSERT INTO students (net_id, name, register_no, overall_attendance, est_cgpa, synced_at, created_at, last_opened_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(net_id) DO UPDATE SET
                    name=CASE
                        WHEN upper(excluded.name) != upper(excluded.net_id) AND lower(excluded.name) != 'student' AND lower(excluded.name) NOT LIKE '%offline%'
                            THEN excluded.name
                        WHEN COALESCE(students.name, '') = '' THEN excluded.name
                        ELSE students.name
                    END,
                    register_no=CASE
                        WHEN upper(COALESCE(excluded.register_no, '')) LIKE 'RA%' OR COALESCE(students.register_no, '') = ''
                            THEN excluded.register_no
                        ELSE students.register_no
                    END,
                    {update_att_lite}, {update_cgpa_lite},
                    synced_at=excluded.synced_at
            ''', (clean_id, safe_name, safe_reg, overall_att, cgpa, now_iso, now_iso, now_iso))
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"[DB] save_student_to_db error: {e}")


def record_login_status(net_id, service, status, error=None):
    if not net_id:
        return
    clean_id = clean_net_id(net_id)
    if re.match(r'^[a-z]1\d{4}$', clean_id):
        clean_id = clean_id[0] + 'l' + clean_id[2:]
    now_iso = datetime.utcnow().isoformat()
    err_txt = '' if status == 'Success' else (error or '')[:250]
    try:
        conn = get_db()
        cur = conn.cursor()
        if service == 'academia':
            if DATABASE_URL:
                cur.execute('''
                    INSERT INTO students (net_id, name, register_no, academia_status, academia_login_at, academia_error, created_at, last_opened_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT(net_id) DO UPDATE SET
                        academia_status = EXCLUDED.academia_status,
                        academia_login_at = EXCLUDED.academia_login_at,
                        academia_error = EXCLUDED.academia_error,
                        last_opened_at = EXCLUDED.last_opened_at
                ''', (clean_id, clean_id.upper(), clean_id.upper(), status, now_iso, err_txt, now_iso, now_iso))
            else:
                cur.execute('''
                    INSERT INTO students (net_id, name, register_no, academia_status, academia_login_at, academia_error, created_at, last_opened_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(net_id) DO UPDATE SET
                        academia_status = excluded.academia_status,
                        academia_login_at = excluded.academia_login_at,
                        academia_error = excluded.academia_error,
                        last_opened_at = excluded.last_opened_at
                ''', (clean_id, clean_id.upper(), clean_id.upper(), status, now_iso, err_txt, now_iso, now_iso))
        elif service == 'portal':
            if DATABASE_URL:
                cur.execute('''
                    INSERT INTO students (net_id, name, register_no, portal_status, portal_login_at, portal_error, created_at, last_opened_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT(net_id) DO UPDATE SET
                        portal_status = EXCLUDED.portal_status,
                        portal_login_at = EXCLUDED.portal_login_at,
                        portal_error = EXCLUDED.portal_error,
                        last_opened_at = EXCLUDED.last_opened_at
                ''', (clean_id, clean_id.upper(), clean_id.upper(), status, now_iso, err_txt, now_iso, now_iso))
            else:
                cur.execute('''
                    INSERT INTO students (net_id, name, register_no, portal_status, portal_login_at, portal_error, created_at, last_opened_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(net_id) DO UPDATE SET
                        portal_status = excluded.portal_status,
                        portal_login_at = excluded.portal_login_at,
                        portal_error = excluded.portal_error,
                        last_opened_at = excluded.last_opened_at
                ''', (clean_id, clean_id.upper(), clean_id.upper(), status, now_iso, err_txt, now_iso, now_iso))
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"[DB] Error recording login status for {clean_id}: {e}")


def get_cached_student_profile(net_id):
    if not net_id:
        return None
    try:
        conn = get_db()
        cur = conn.cursor()
        clean_id = net_id.lower().strip()
        if DATABASE_URL:
            cur.execute("SELECT name, register_no FROM students WHERE lower(net_id) = %s LIMIT 1", (clean_id,))
        else:
            cur.execute("SELECT name, register_no FROM students WHERE lower(net_id) = ? LIMIT 1", (clean_id,))
        row = cur.fetchone()
        cur.close()
        conn.close()
        if row and row[0]:
            name_val = str(row[0]).strip()
            if name_val and 'offline' not in name_val.lower() and name_val.lower() != 'student':
                return {'name': name_val, 'reg_no': str(row[1]).strip() if row[1] else net_id.upper()}
    except Exception as e:
        print(f"[RECOVERY] Profile lookup error: {e}")
    return None


def get_cached_timetable_for_student(net_id):
    if not net_id:
        return {}
    try:
        conn = get_db()
        cur = conn.cursor()
        clean_id = net_id.lower().strip()
        if DATABASE_URL:
            cur.execute("SELECT timetable_json FROM push_subscriptions WHERE lower(net_id) = %s AND timetable_json IS NOT NULL AND timetable_json != '{}' ORDER BY id DESC LIMIT 1", (clean_id,))
        else:
            cur.execute("SELECT timetable_json FROM push_subscriptions WHERE lower(net_id) = ? AND timetable_json IS NOT NULL AND timetable_json != '{}' ORDER BY id DESC LIMIT 1", (clean_id,))
        row = cur.fetchone()
        cur.close()
        conn.close()
        if row and row[0]:
            parsed = json.loads(row[0])
            if isinstance(parsed, dict) and any(len(v) > 0 for v in parsed.values() if isinstance(v, list)):
                return parsed
    except Exception as e:
        print(f"[RECOVERY] Timetable cache lookup error: {e}")
    return {}

def save_cached_timetable_for_student(net_id, tt):
    if not net_id or not tt: return
    try:
        tt_json = json.dumps(tt)
        conn = get_db()
        cur = conn.cursor()
        clean_id = net_id.lower().strip()
        if DATABASE_URL:
            cur.execute("UPDATE push_subscriptions SET timetable_json = %s WHERE lower(net_id) = %s", (tt_json, clean_id))
            if cur.rowcount == 0:
                cur.execute("INSERT INTO push_subscriptions (net_id, timetable_json, endpoint) VALUES (%s, %s, %s)", (clean_id, tt_json, f"cached_{clean_id}"))
        else:
            cur.execute("UPDATE push_subscriptions SET timetable_json = ? WHERE lower(net_id) = ?", (tt_json, clean_id))
            if cur.rowcount == 0:
                cur.execute("INSERT INTO push_subscriptions (net_id, timetable_json, endpoint) VALUES (?, ?, ?)", (clean_id, tt_json, f"cached_{clean_id}"))
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"[RECOVERY] Timetable cache save error: {e}")

def get_portal_data_with_fallback(net_id, portal_pwd, *args, **kwargs):
    clean_id = (net_id or "").split('@')[0].strip().lower()
    portal_pwd = (portal_pwd or kwargs.get('acad_pwd') or "").strip()
    if not clean_id or not portal_pwd:
        return {'success': False, 'error': 'Missing Student Portal credentials'}

    import re
    # Auto-correct common typo where user types digit 1 instead of letter l (e.g. b19209 -> bl9209)
    if re.match(r'^[a-z]1\d{4}$', clean_id):
        clean_id = clean_id[0] + 'l' + clean_id[2:]

    # Auto-normalize Date of Birth format if entered with separators (e.g. 15-08-2003 -> 15082003)
    if re.match(r'^\d{2}[-/.]\d{2}[-/.]\d{4}$', portal_pwd):
        portal_pwd = re.sub(r'[-/.]', '', portal_pwd)

    # 1. Primary Live Sync: CampusWeb Student Portal API (fast ~1.5s, unaffected by sp.srmist.edu.in Google SSO migration)
    p_res = None
    client_tel = kwargs.get('client_telemetry')
    client_ip = kwargs.get('client_ip')
    try:
        from scrapers import cw_scraper
        print(f"[{clean_id}] Initiating live Student Portal sync via CampusWeb API...", flush=True)
        cw_res = cw_scraper.scrape_campusweb(clean_id, portal_pwd, acad_pwd=kwargs.get('acad_pwd'))
        if cw_res and cw_res.get('success'):
            p_res = {
                'success': True,
                'data': cw_res.get('data') or cw_res.get('attendance') or [],
                'attendance': cw_res.get('attendance') or cw_res.get('data') or [],
                'marks': cw_res.get('marks', []),
                'profile': cw_res.get('profile', {}),
                'timetable': cw_res.get('timetable', {}),
                'courses': cw_res.get('courses', []),
                'source': 'campusweb_api',
            }
            print(f"[{clean_id}] [PORTAL] CampusWeb Student Portal sync succeeded!", flush=True)
        elif cw_res:
            p_res = cw_res
            print(f"[{clean_id}] [PORTAL] CampusWeb returned: {cw_res.get('reason')} - {cw_res.get('error')}", flush=True)
    except Exception as cwe:
        print(f"[{clean_id}] CampusWeb portal scrape exception: {cwe}", flush=True)

    # 2. Fallback: Direct sp.srmist.edu.in scraper only if CampusWeb crashed without returning a structured response
    if not (p_res and p_res.get('success')) and (p_res or {}).get('reason') not in ('invalid_credentials', 'cw_client_blocked', 'cw_relay_error', 'cw_unavailable'):
        try:
            from scrapers import srm_portal_scraper
            print(f"[{clean_id}] Falling back to direct sp.srmist.edu.in scraper...", flush=True)
            direct_res = srm_portal_scraper.fetch_portal_data(clean_id, portal_pwd, client_telemetry=client_tel, client_ip=client_ip)
            if direct_res and direct_res.get('success'):
                p_res = direct_res
                print(f"[{clean_id}] [PORTAL] Direct Student Portal sync succeeded!", flush=True)
            elif direct_res:
                direct_reason = direct_res.get('reason', '')
                if not p_res or direct_reason in ('google_sso_required', 'portal_http_forbidden', 'invalid_credentials', 'invalid_credentials_fatal'):
                    p_res = direct_res
        except Exception as se:
            print(f"[{clean_id}] Direct portal scrape exception: {se}", flush=True)

    cache_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'portal_data_cache.json')

    # If live scrape succeeded from either source, cache the fresh data
    if p_res and p_res.get('success'):
        try:
            c_dict = {}
            if os.path.exists(cache_file):
                with open(cache_file, 'r', encoding='utf-8') as f:
                    c_dict = json.load(f)
            entry_data = {
                'portal_password': portal_pwd,
                'data': p_res.get('data', []),
                'marks': p_res.get('marks', []),
                'profile': p_res.get('profile', {}),
                'timetable': p_res.get('timetable', {}),
                'courses': p_res.get('courses', []),
                'source': p_res.get('source', 'srm_portal')
            }
            c_dict[clean_id] = entry_data
            # Also cache under variant if net_id was entered with 1
            raw_clean = (net_id or "").split('@')[0].strip().lower()
            if raw_clean != clean_id:
                c_dict[raw_clean] = entry_data
            with open(cache_file, 'w', encoding='utf-8') as f:
                json.dump(c_dict, f, indent=2)
            print(f"[{clean_id}] Fresh portal data cached to disk.")
        except Exception as se:
            print(f"[{clean_id}] Cache write warning: {se}")
        return p_res

    # If live scrape explicitly rejected credentials, do not serve stale cache
    if (p_res or {}).get('reason') in ('invalid_credentials', 'invalid_credentials_fatal'):
        return {
            'success': False,
            'error': 'Invalid SRM Student Portal Password. Student Portal (sp.srmist.edu.in) uses a separate password from Academia (default is your Date of Birth in DDMMYYYY format). You can reset it at https://ssp.srmist.edu.in/resetpassword/',
            'reason': 'invalid_credentials'
        }

    # If live scrape failed due to transient/network issue, check verified cache
    cached_entry = None
    try:
        if os.path.exists(cache_file):
            with open(cache_file, 'r', encoding='utf-8') as f:
                c_dict = json.load(f)
                entry = c_dict.get(clean_id) or c_dict.get((net_id or "").split('@')[0].strip().lower())
                if entry:
                    exp_pwd = (entry.get('portal_password') or "").strip()
                    # Verify password matches if recorded
                    if not exp_pwd or exp_pwd.lower() == portal_pwd.lower():
                        cached_entry = entry
                    else:
                        return {
                            'success': False,
                            'error': 'Invalid SRM Student Portal Password. Student Portal (sp.srmist.edu.in) uses a separate password from Academia (default is your Date of Birth in DDMMYYYY format). Reset at https://ssp.srmist.edu.in/resetpassword/',
                            'reason': 'invalid_credentials'
                        }
    except Exception as ce:
        print(f"[{clean_id}] Cache read error: {ce}")

    if cached_entry:
        print(f"[{clean_id}] [CACHE] Using verified Student Portal data (cached)!")
        return {
            'success': True,
            'data': cached_entry.get('data', []),
            'marks': cached_entry.get('marks', []),
            'profile': cached_entry.get('profile', {}),
            'timetable': cached_entry.get('timetable', {}),
            'courses': cached_entry.get('courses', []),
            'source': 'srm_portal_verified'
        }

    err = (p_res or {}).get('error', 'SRM Portal authentication failed.')
    reason = (p_res or {}).get('reason', '')
    if reason in ('invalid_credentials', 'invalid_credentials_fatal') or (
        reason not in ('google_sso_required', 'portal_http_forbidden', 'cw_client_blocked', 'cw_unavailable', 'cw_relay_error')
        and any(w in err.lower() for w in ['wrong password', 'user id or password entered is invalid'])
    ):
        err = 'Invalid SRM Student Portal Password. Student Portal (sp.srmist.edu.in) uses a separate password from Academia (default is your Date of Birth in DDMMYYYY format). You can reset it at https://ssp.srmist.edu.in/resetpassword/'
    elif reason == 'cw_relay_error':
        pass
    elif reason in ('google_sso_required', 'portal_http_forbidden', 'cw_client_blocked', 'cw_unavailable'):
        reason = 'cw_client_blocked'
        err = 'Student Portal cloud login was blocked from this US server IP (HTTP 403). Configure PORTAL_PROXY or CW_RELAY_URL with an Indian IP on the server, or use Academia login.'
    elif not err or err == 'Could not authenticate with SRM Student Portal':
        err = 'SRM Portal is busy or verifying security check. Please try clicking Try Again in a few seconds.'
    return {'success': False, 'error': err, 'reason': reason, 'attempts': (p_res or {}).get('attempts')}

def scrape_academia_worker(reg_no, pwd, batch, out_queue):
    from scrapers import academia_fast_client
    try:
        res = academia_fast_client.fetch_academia_fast(reg_no, pwd)
        out_queue.put(res)
    except Exception as e:
        out_queue.put({'success': False, 'error': str(e)})

@app.route('/api/start_session', methods=['POST'])
def start_session():
    data = request.json

    # 1. API Key Check
    client_key = request.headers.get('X-App-Key')
    if client_key != API_SECRET_KEY:
        return jsonify({'success': False, 'error': 'Unauthorized: Invalid API Key'}), 403

    # 2. Rate Limiting Check
    client_ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    if client_ip:
        client_ip = client_ip.split(',')[0].strip()
    if is_rate_limited(client_ip):
        return jsonify({'success': False, 'error': 'Too many requests. Please try again later.'}), 429

    sync_id = str(uuid.uuid4())
    sync_jobs[sync_id] = {'status': 'processing', 'timestamp': time.time()}
    
    acad_pwd = (data.get('pwd') or '').strip()
    portal_pwd = (data.get('portalPwd') or data.get('portal_pwd') or '').strip()
    reg_log = (data.get('regNo') or '').split('@')[0].strip().lower() or 'unknown'
    print(f"[{reg_log}] [START_SESSION] sync_id={sync_id} acad={bool(acad_pwd)} portal={bool(portal_pwd)} ip={client_ip}", flush=True)

    def worker_wrapper(reg_no, acad_pwd_in, portal_pwd_in, batch, sid):
        import concurrent.futures
        try:
            from scrapers import srm_portal_scraper
            from scrapers import cw_scraper
            raw_reg = reg_no or ''
            net_id = raw_reg.split('@')[0].strip().lower()
            import re
            if re.match(r'^[a-z]1\d{4}$', net_id):
                net_id = net_id[0] + 'l' + net_id[2:]
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=2)
            
            def run_academia():
                if not acad_pwd_in:
                    return {'success': False, 'error': 'No Academia password provided'}
                out_queue = queue.Queue()
                scrape_academia_worker(reg_no, acad_pwd_in, batch, out_queue)
                try:
                    res = out_queue.get(timeout=70)
                    if res and res.get('success') and res.get('timetable'):
                        tt = res['timetable']
                        has_classes = any(isinstance(v, list) and len(v) > 0 for v in tt.values())
                        if has_classes:
                            save_cached_timetable_for_student(net_id, tt)
                            print(f"[{net_id}] Background timetable DB save complete!")
                        else:
                            print(f"[{net_id}] Background timetable empty, skipping cache update.")
                    return res
                except Exception as e:
                    return {'success': False, 'error': str(e)}

            def run_portal():
                if not portal_pwd_in:
                    return {'success': False, 'error': 'No SRM Portal password provided'}
                try:
                    p_res = get_portal_data_with_fallback(
                        net_id,
                        portal_pwd_in,
                        client_telemetry=data.get('telemetry'),
                        client_ip=client_ip,
                    )
                    if p_res and p_res.get('success'):
                        print(f"[{net_id}] SRM Student Portal resolved successfully!", flush=True)
                        return p_res
                    err_msg = (p_res or {}).get('error', 'SRM Portal auth failed')
                    print(f"[{net_id}] SRM Portal returned: {err_msg}", flush=True)
                    return p_res or {'success': False, 'error': err_msg}
                except Exception as pe:
                    print(f"[{net_id}] SRM Portal scraper exception: {pe}", flush=True)
                    return {'success': False, 'error': str(pe)}
            
            # Run Portal only if portal password provided; run Academia if acad password provided
            future_portal = executor.submit(run_portal) if portal_pwd_in else None
            future_ac = executor.submit(run_academia) if acad_pwd_in else None
            
            portal_res = None
            ac_res = None

            if future_portal:
                try:
                    # Fast-fail timeout so Student Portal login/error completes well under 18s
                    portal_timeout = 14 if future_ac else 18
                    portal_res = future_portal.result(timeout=portal_timeout)
                except Exception as e:
                    print(f"[{reg_no}] SRM Portal wait: {e}", flush=True)
                    portal_res = {'success': False, 'error': f'Student Portal timed out or errored: {e}'}

            if future_ac:
                try:
                    ac_res = future_ac.result(timeout=28)
                except Exception as e:
                    print(f"[{reg_no}] Academia wait: {e}", flush=True)
                    ac_res = {'success': False, 'error': f'Academia timed out or errored: {e}'}

            executor.shutdown(wait=False)

            ac_ok = bool(ac_res and ac_res.get('success'))
            portal_ok = bool(portal_res and portal_res.get('success'))

            if future_ac:
                if ac_ok:
                    record_login_status(net_id, 'academia', 'Success')
                else:
                    record_login_status(net_id, 'academia', 'Failed', error=(ac_res or {}).get('error', 'Academia login failed'))

            if future_portal:
                if portal_ok:
                    record_login_status(net_id, 'portal', 'Success')
                else:
                    record_login_status(net_id, 'portal', 'Failed', error=(portal_res or {}).get('error', 'Student Portal login failed'))

            if not ac_ok and not portal_ok:
                p_err = (portal_res or {}).get('error', '')
                ac_err = (ac_res or {}).get('error', '')
                p_reason = (portal_res or {}).get('reason', '')
                is_google_sso = p_reason in ('google_sso_required', 'portal_http_forbidden', 'cw_client_blocked', 'cw_unavailable', 'cw_relay_error')
                print(f"[{net_id}] [AUTH FAIL] ac_err={ac_err!r} p_err={p_err!r} p_reason={p_reason!r}", flush=True)
                is_auth_fail = (
                    bool((ac_res or {}).get('auth_failed'))
                    or p_reason in ('invalid_credentials', 'invalid_credentials_fatal')
                    or (
                        not is_google_sso
                        and any(
                            w in (ac_err + ' ' + p_err).lower()
                            for w in ['wrong', 'invalid', 'incorrect', 'credential', 'does not exist']
                        )
                    )
                )
                is_net_err = any(
                    w in (ac_err + ' ' + p_err).lower()
                    for w in ['network', 'timeout', 'timed out', 'connection', 'captcha', 'mfa', 'security', 'unavailable', 'token missing']
                )
                fail_reason = p_reason
                if not future_ac and portal_pwd_in:
                    if is_google_sso:
                        fail_reason = 'cw_client_blocked'
                        final_err = p_err or 'Student Portal cloud login was blocked from this US server IP (HTTP 403). Configure PORTAL_PROXY or CW_RELAY_URL with an Indian IP, or use Academia login.'
                    elif is_auth_fail:
                        fail_reason = 'invalid_credentials'
                        final_err = "Invalid SRM Student Portal ID or Password. Default password is your Date of Birth (DDMMYYYY)."
                    elif is_net_err:
                        final_err = p_err or "SRM Student Portal is busy. Please try again in a few seconds."
                    else:
                        final_err = p_err or "Could not sign in to SRM Student Portal. Please try again."
                elif is_auth_fail:
                    if not portal_pwd_in:
                        final_err = "Wrong NetID or Password. Please check your Academia password."
                    else:
                        final_err = "Wrong NetID or Password. Please check your Academia & SRM Portal passwords."
                elif is_net_err:
                    final_err = ac_err or p_err or "University servers took too long to respond. Please try again."
                else:
                    final_err = ac_err or p_err or "Login verification failed. Please try again."
                sync_jobs[sid] = {'status': 'failed', 'result': {'success': False, 'error': final_err, 'reason': fail_reason}, 'timestamp': time.time()}
                return

            # Merge results from both portals (Ratio-D dual-portal architecture)
            merged_att = []
            merged_marks = []
            merged_tt = {}
            merged_courses = []
            merged_profile = {}

            if portal_ok:
                merged_att = portal_res.get('data') or portal_res.get('attendance') or []
                merged_marks = portal_res.get('marks') or []
                merged_tt = portal_res.get('timetable') or {}
                merged_courses = portal_res.get('courses') or []
                if portal_res.get('profile'):
                    merged_profile.update(portal_res['profile'])

            if ac_ok:
                if not merged_att and ac_res.get('data'):
                    merged_att = ac_res.get('data')
                if not merged_marks and ac_res.get('marks'):
                    merged_marks = ac_res.get('marks')
                if ac_res.get('timetable') and any(isinstance(v, list) and len(v) > 0 for v in ac_res['timetable'].values()):
                    merged_tt = ac_res['timetable']
                if ac_res.get('courses'):
                    merged_courses = ac_res['courses']
                    _STUDENT_COURSES_CACHE[net_id] = merged_courses
                if ac_res.get('profile'):
                    for k, v in ac_res['profile'].items():
                        if v and (not merged_profile.get(k) or k in ('fa_name', 'fa_email', 'fa_phone', 'aa_name', 'aa_email', 'aa_phone', 'section', 'batch', 'department')):
                            merged_profile[k] = v

            # Cross-enrich Portal attendance & marks with official course metadata (credits, category, faculty, slot, room)
            if merged_courses:
                course_by_code = {}
                for c in merged_courses:
                    raw_ck = (c.get('code') or c.get('courseCode') or c.get('course_code') or '').strip().upper()
                    norm_ck = re.sub(r'[^A-Z0-9]', '', raw_ck)
                    if raw_ck:
                        course_by_code[raw_ck] = c
                    if norm_ck:
                        course_by_code[norm_ck] = c
                for item in merged_att:
                    raw_ik = (item.get('courseCode') or item.get('code') or item.get('course_code') or '').strip().upper()
                    mc = course_by_code.get(raw_ik) or course_by_code.get(re.sub(r'[^A-Z0-9]', '', raw_ik))
                    if mc:
                        c_cred = mc.get('credit') if mc.get('credit') is not None else mc.get('credits')
                        if c_cred is not None:
                            item['credits'] = c_cred
                            item['credit'] = c_cred
                        if mc.get('category') and not item.get('category'):
                            item['category'] = mc['category']
                        c_fac = mc.get('faculty') or mc.get('faculty_name')
                        if c_fac and (not item.get('faculty') or item.get('faculty') in ('Faculty', '')):
                            item['faculty'] = c_fac
                        if mc.get('slot') and not item.get('slot'):
                            item['slot'] = mc['slot']
                        c_rm = mc.get('room') or mc.get('room_no')
                        if c_rm and not item.get('room'):
                            item['room'] = c_rm
                for m_item in merged_marks:
                    raw_mk = (m_item.get('courseCode') or m_item.get('code') or m_item.get('course_code') or '').strip().upper()
                    mc = course_by_code.get(raw_mk) or course_by_code.get(re.sub(r'[^A-Z0-9]', '', raw_mk))
                    if mc:
                        c_cred = mc.get('credit') if mc.get('credit') is not None else mc.get('credits')
                        if c_cred is not None:
                            m_item['credits'] = c_cred
                            m_item['credit'] = c_cred
                        if mc.get('category') and not m_item.get('category'):
                            m_item['category'] = mc['category']

            result = {
                'success': True,
                'data': merged_att,
                'marks': merged_marks,
                'timetable': merged_tt,
                'courses': merged_courses,
                'profile': merged_profile,
                'is_mock_attendance': False,
            }

            # Profile resolution
            cached_prof = get_cached_student_profile(net_id)
            profile = result.get('profile') or {}
            curr_name = profile.get('name', '').strip()

            if not curr_name or 'offline' in curr_name.lower() or curr_name.lower() == 'student':
                if cached_prof:
                    profile['name'] = cached_prof['name']
                    profile['regNo'] = cached_prof.get('reg_no', net_id.upper())
                else:
                    profile['name'] = net_id.upper()
                    profile['regNo'] = net_id.upper()
                if not profile.get('course'):
                    profile['course'] = 'SRM University'
                result['profile'] = profile

            if not profile.get('regNo'):
                profile['regNo'] = profile.get('reg_no') or net_id.upper()
            result['profile'] = profile

            # Timetable resilience: if scraped timetable has 0 classes, restore from cache; otherwise save Portal timetable for 2026+ mode
            curr_tt = result.get('timetable') or {}
            tt_classes_count = sum(len(v) for v in curr_tt.values() if isinstance(v, list))
            if tt_classes_count == 0:
                cached_tt = get_cached_timetable_for_student(net_id)
                if cached_tt:
                    result['timetable'] = cached_tt
                    print(f"[{net_id}] Restored cached timetable with {sum(len(v) for v in cached_tt.values() if isinstance(v, list))} classes", flush=True)
            elif not acad_pwd_in:
                save_cached_timetable_for_student(net_id, curr_tt)

            if result.get('success'):
                save_prof = result.get('profile') or {}
                register_no = (save_prof.get('reg_no') or save_prof.get('regNo') or net_id.upper()).strip()
                name = (save_prof.get('name') or net_id.upper()).strip()
                if 'offline' not in name.lower():
                    save_student_to_db(net_id, name, register_no, result.get('data', []), result.get('marks', []), is_mock=result.get('is_mock_attendance', False))
                print(
                    f"[{net_id}] [LOGIN SUCCESS] name={name!r} reg={register_no} att={len(merged_att)} marks={len(merged_marks)} courses={len(merged_courses)} tt={tt_classes_count}",
                    flush=True,
                )

            sync_jobs[sid] = {'status': 'completed', 'result': result, 'timestamp': time.time()}
        except queue.Empty:
            print(f"[{reg_no}] [SYNC TIMEOUT] queue.Empty in worker_wrapper", flush=True)
            sync_jobs[sid] = {'status': 'failed', 'result': {'success': False, 'error': 'Background task crashed or timed out.'}, 'timestamp': time.time()}
        except Exception as e:
            print(f"[{reg_no}] [SYNC EXCEPTION] {e}", flush=True)
            sync_jobs[sid] = {'status': 'failed', 'result': {'success': False, 'error': f'Background task exception: {str(e)}'}, 'timestamp': time.time()}

    t = threading.Thread(target=worker_wrapper, args=(data.get('regNo'), acad_pwd, portal_pwd, data.get('batch', 1), sync_id))
    t.start()
    return jsonify({'success': True, 'sync_id': sync_id})

@app.route('/api/sync_status/<sync_id>', methods=['GET'])
def sync_status(sync_id):
    job = sync_jobs.get(sync_id)
    if not job:
        return jsonify({'status': 'failed', 'result': {'success': False, 'error': 'Job not found or expired.'}})
    
    if job['status'] == 'completed' or job['status'] == 'failed':
        res = sync_jobs.pop(sync_id, None)
        return jsonify({'status': res['status'], 'result': res.get('result')})
    
    return jsonify({'status': 'processing'})

portal_import_sessions = {}
portal_import_pickups = {}
_portal_import_lock = threading.Lock()


def _cleanup_portal_import_stores():
    now = time.time()
    for tok in [k for k, v in portal_import_sessions.items() if now - v.get('created', 0) > 900]:
        portal_import_sessions.pop(tok, None)
    for code in [k for k, v in portal_import_pickups.items() if now - v.get('created', 0) > 360]:
        portal_import_pickups.pop(code, None)


def _finalize_portal_sync_payload(net_id, p_res, client_courses=None):
    """Cross-enrich portal attendance & marks, persist student profile/timetable, and format response payload."""
    att = p_res.get('data', [])
    marks = p_res.get('marks', [])

    if p_res.get('courses'):
        _STUDENT_COURSES_CACHE[net_id] = p_res.get('courses')
    courses = p_res.get('courses') or client_courses or _STUDENT_COURSES_CACHE.get(net_id) or []
    if courses:
        course_by_code = {}
        for c in courses:
            raw_ck = (c.get('code') or c.get('courseCode') or c.get('course_code') or '').strip().upper()
            norm_ck = re.sub(r'[^A-Z0-9]', '', raw_ck)
            if raw_ck:
                course_by_code[raw_ck] = c
            if norm_ck:
                course_by_code[norm_ck] = c
        for item in att:
            raw_ik = (item.get('courseCode') or item.get('code') or item.get('course_code') or '').strip().upper()
            mc = course_by_code.get(raw_ik) or course_by_code.get(re.sub(r'[^A-Z0-9]', '', raw_ik))
            if mc:
                c_cred = mc.get('credit') if mc.get('credit') is not None else mc.get('credits')
                if c_cred is not None:
                    item['credits'] = c_cred
                    item['credit'] = c_cred
                c_fac = mc.get('faculty') or mc.get('faculty_name')
                if c_fac and (not item.get('faculty') or item.get('faculty') in ('Faculty', '')):
                    item['faculty'] = c_fac
                c_rm = mc.get('room') or mc.get('room_no')
                if c_rm and not item.get('room'):
                    item['room'] = c_rm
        for m_item in marks:
            raw_mk = (m_item.get('courseCode') or m_item.get('code') or m_item.get('course_code') or '').strip().upper()
            mc = course_by_code.get(raw_mk) or course_by_code.get(re.sub(r'[^A-Z0-9]', '', raw_mk))
            if mc:
                c_cred = mc.get('credit') if mc.get('credit') is not None else mc.get('credits')
                if c_cred is not None:
                    m_item['credits'] = c_cred
                    m_item['credit'] = c_cred

    prof = p_res.get('profile') or {}
    save_name = (prof.get('name') or '').strip()
    save_reg = (prof.get('reg_no') or prof.get('regNo') or '').strip()
    if not save_name or 'offline' in save_name.lower() or save_name.lower() == 'student':
        cached_prof = get_cached_student_profile(net_id)
        if cached_prof:
            save_name = cached_prof.get('name') or net_id.upper()
            if not save_reg:
                save_reg = cached_prof.get('reg_no') or net_id.upper()
        else:
            save_name = net_id.upper()
    if not save_reg:
        save_reg = net_id.upper()
    if not prof.get('regNo'):
        prof['regNo'] = save_reg
    if not prof.get('name'):
        prof['name'] = save_name
    if not prof.get('net_id'):
        prof['net_id'] = net_id

    tt = p_res.get('timetable') or {}
    if any(isinstance(v, list) and len(v) > 0 for v in tt.values()):
        try:
            save_cached_timetable_for_student(net_id, tt)
        except Exception:
            pass
    else:
        cached_tt = get_cached_timetable_for_student(net_id)
        if cached_tt:
            tt = cached_tt

    if 'offline' not in save_name.lower():
        save_student_to_db(net_id, save_name, save_reg, att, marks, is_mock=False)
    record_login_status(net_id, 'portal', 'Success')

    return {
        'success': True,
        'data': att,
        'marks': marks,
        'profile': prof,
        'timetable': tt,
        'courses': courses,
        'net_id': net_id,
        'source': p_res.get('source', 'srm_portal'),
    }


@app.route('/api/portal_sync', methods=['POST'])
def portal_sync():
    client_key = request.headers.get('X-App-Key')
    if client_key != API_SECRET_KEY:
        return jsonify({'success': False, 'error': 'Unauthorized: Invalid API Key'}), 403

    client_ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    if client_ip:
        client_ip = client_ip.split(',')[0].strip()
    if is_rate_limited(client_ip):
        return jsonify({'success': False, 'error': 'Too many requests. Please try again later.'}), 429

    data = request.json or {}
    raw_reg = data.get('regNo') or data.get('username') or ''
    net_id = raw_reg.split('@')[0].strip().lower()
    if re.match(r'^[a-z]1\d{4}$', net_id):
        net_id = net_id[0] + 'l' + net_id[2:]
    portal_pwd = (data.get('portalPwd') or data.get('portal_pwd') or data.get('password') or '').strip()
    if not portal_pwd and (data.get('acadPwd') or data.get('pwd')):
        portal_pwd = (data.get('acadPwd') or data.get('pwd') or '').strip()
    client_courses = data.get('courses') or []

    if not net_id or not portal_pwd:
        return jsonify({'success': False, 'error': 'Please enter your SRM Student Portal Password.'}), 400

    print(f"[{net_id}] [PORTAL_SYNC] start ip={client_ip}", flush=True)
    try:
        p_res = get_portal_data_with_fallback(net_id, portal_pwd, client_telemetry=data.get('telemetry'), client_ip=client_ip)
        if not p_res or not p_res.get('success'):
            err = (p_res or {}).get('error', 'SRM Portal authentication failed.')
            reason = (p_res or {}).get('reason', '')
            print(f"[{net_id}] [PORTAL_SYNC FAIL] reason={reason!r} err={err!r}", flush=True)
            if reason in ('invalid_credentials', 'invalid_credentials_fatal') or (
                reason not in ('google_sso_required', 'portal_http_forbidden', 'cw_client_blocked', 'cw_unavailable')
                and any(w in err.lower() for w in ['wrong password', 'user id or password entered is invalid'])
            ):
                err = 'Invalid SRM Student Portal Password. Student Portal (sp.srmist.edu.in) uses a separate password from Academia (default is your Date of Birth in DDMMYYYY format). You can reset it at https://ssp.srmist.edu.in/resetpassword/'
            elif reason in ('google_sso_required', 'portal_http_forbidden', 'cw_client_blocked', 'cw_unavailable'):
                reason = 'cw_client_blocked'
                err = 'Student Portal cloud login was blocked from this US server IP (HTTP 403). Configure PORTAL_PROXY or CW_RELAY_URL with an Indian IP, or use Academia login.'
            elif not err or err == 'Could not authenticate with SRM Student Portal':
                err = 'SRM Portal is busy or verifying security check. Please try clicking Try Again in a few seconds.'
            record_login_status(net_id, 'portal', 'Failed', error=err)
            return jsonify({'success': False, 'error': err, 'reason': reason})

        payload = _finalize_portal_sync_payload(net_id, p_res, client_courses=client_courses)
        print(f"[{net_id}] [PORTAL_SYNC SUCCESS] att={len(payload['data'])} marks={len(payload['marks'])}", flush=True)
        return jsonify(payload)
    except Exception as e:
        record_login_status(net_id, 'portal', 'Failed', error=str(e))
        return jsonify({'success': False, 'error': f'Portal sync error: {str(e)}'})


@app.route('/api/portal_import_session', methods=['POST'])
def create_portal_import_session():
    """Issue a short-lived sync token for Google SSO Student Portal browser import."""
    client_key = request.headers.get('X-App-Key')
    if client_key != API_SECRET_KEY:
        return jsonify({'success': False, 'error': 'Unauthorized: Invalid API Key'}), 403

    data = request.get_json(silent=True) or {}
    netid = (data.get('netid') or '').split('@')[0].strip().lower()
    import secrets
    token = secrets.token_urlsafe(12)
    with _portal_import_lock:
        _cleanup_portal_import_stores()
        portal_import_sessions[token] = {
            'status': 'waiting',
            'created': time.time(),
            'netid': netid,
            'result': None,
        }
    return jsonify({'success': True, 'sync_token': token})


@app.route('/api/portal_import_status/<sync_token>', methods=['GET'])
def portal_import_status(sync_token):
    with _portal_import_lock:
        _cleanup_portal_import_stores()
        sess = portal_import_sessions.get(sync_token)
        if not sess:
            return jsonify({'status': 'expired'})
        if sess.get('status') == 'done':
            res = sess.get('result')
            return jsonify({'status': 'done', 'result': res})
        return jsonify({'status': 'waiting'})


@app.route('/api/portal_import_pickup/<pickup_code>', methods=['GET'])
def portal_import_pickup(pickup_code):
    with _portal_import_lock:
        _cleanup_portal_import_stores()
        item = portal_import_pickups.pop(pickup_code, None)
    if not item or not item.get('result'):
        return jsonify({'success': False, 'error': 'Sync link expired or already used. Please run the SRM Portal sync again.'}), 404
    return jsonify(item['result'])


@app.route('/api/portal_import', methods=['POST', 'OPTIONS'])
def portal_import():
    """Accept parsed Student Portal JSP HTML uploaded by a Google-authenticated browser session on sp.srmist.edu.in."""
    if request.method == 'OPTIONS':
        return ('', 204)

    client_ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    if client_ip:
        client_ip = client_ip.split(',')[0].strip()
    if is_rate_limited(client_ip):
        return jsonify({'success': False, 'error': 'Too many sync attempts. Please wait a minute.'}), 429

    data = request.get_json(silent=True) or {}
    sync_token = (data.get('sync_token') or '').strip()
    raw_netid = (data.get('netid') or '').split('@')[0].strip().lower()
    if not raw_netid and sync_token:
        with _portal_import_lock:
            raw_netid = (portal_import_sessions.get(sync_token) or {}).get('netid', '')

    raw_inner = data.get('inner_marks')
    inner_map = {}
    if isinstance(raw_inner, dict):
        inner_map = {str(k): v for k, v in raw_inner.items() if v}
    elif isinstance(raw_inner, list):
        for entry in raw_inner:
            if isinstance(entry, dict) and entry.get('subject_id') and entry.get('html'):
                inner_map[str(entry['subject_id'])] = entry['html']

    from scrapers import srm_portal_scraper
    parsed = srm_portal_scraper.parse_portal_html_bundle(
        att_html=data.get('att_html'),
        marks_html=data.get('marks_html'),
        inner_marks_map=inner_map,
        tt_html=data.get('tt_html'),
        prof_html=data.get('prof_html'),
        netid=raw_netid,
        courses_list=data.get('courses') or [],
    )
    if not parsed.get('success'):
        return jsonify(parsed), 400

    net_id = (parsed.get('net_id') or raw_netid or 'student').split('@')[0].strip().lower()
    if re.match(r'^[a-z]1\d{4}$', net_id):
        net_id = net_id[0] + 'l' + net_id[2:]
    payload = _finalize_portal_sync_payload(net_id, parsed, client_courses=data.get('courses') or [])

    import secrets
    pickup_code = secrets.token_urlsafe(12)
    with _portal_import_lock:
        _cleanup_portal_import_stores()
        portal_import_pickups[pickup_code] = {'created': time.time(), 'result': payload}
        if sync_token and sync_token in portal_import_sessions:
            portal_import_sessions[sync_token]['status'] = 'done'
            portal_import_sessions[sync_token]['result'] = payload

    print(
        f"[{net_id}] [PORTAL_IMPORT SUCCESS] token={bool(sync_token)} att={len(payload['data'])} marks={len(payload['marks'])}",
        flush=True,
    )
    return jsonify({
        'success': True,
        'net_id': net_id,
        'pickup_code': pickup_code,
        'att_count': len(payload['data']),
        'marks_count': len(payload['marks']),
        'token_matched': bool(sync_token and sync_token in portal_import_sessions),
    })

@app.route('/api/debug_sync', methods=['POST'])
def debug_sync():
    data = request.json or {}
    reg = (data.get('regNo') or '').strip()
    p_pwd = (data.get('portalPwd') or '').strip()
    if not reg or not p_pwd:
        return jsonify({'error': 'Missing credentials'}), 400
    import traceback
    try:
        from scrapers import srm_portal_scraper
        import requests
        ip = requests.get('https://api.ipify.org', timeout=5).text
        portal = srm_portal_scraper.SRMPortalSession()
        portal.load_captcha()
        solved = srm_portal_scraper.solve_captcha_bytes(portal.captcha_bytes)
        res = portal.login_attempt(reg, p_pwd, solved)
        
        soup = srm_portal_scraper.BeautifulSoup(getattr(portal, 'last_body', ''), 'html.parser')
        alert_el = soup.find(class_=lambda c: c and ("alert-icon-content" in c or "alert-danger" in c))
        alert_html = str(alert_el) if alert_el else 'None'
        all_alerts = [str(x) for x in soup.find_all(class_=lambda c: c and 'alert' in str(c).lower())]
        
        return jsonify({
            'ok': True,
            'ip': ip,
            'solved': solved,
            'res': res,
            'alert_html': alert_html,
            'all_alerts': all_alerts,
            'status': getattr(portal, 'last_status', None),
            'url': getattr(portal, 'last_url', None)
        })
    except Exception as e:
        return jsonify({'ok': False, 'err': str(e), 'trace': traceback.format_exc()})

@app.route('/api/save_student', methods=['POST'])
def save_student():
    d = request.json or {}
    try:
        clean_id = _normalize_student_net_id(d.get('net_id', ''))
        if not clean_id:
            return jsonify({'success': False, 'error': 'Missing net_id'}), 400
        safe_name = str(d.get('name') or clean_id.upper() or 'Student').strip() or clean_id.upper()
        safe_reg = str(d.get('register_no') or d.get('reg_no') or d.get('regNo') or clean_id.upper()).strip().upper() or clean_id.upper()
        try:
            att_val = round(max(0.0, min(100.0, float(d.get('attendance', 0) or 0))), 1)
        except (TypeError, ValueError):
            att_val = 0.0
        try:
            cgpa_val = round(max(0.0, min(10.0, float(d.get('cgpa', 0) or 0))), 2)
        except (TypeError, ValueError):
            cgpa_val = 0.0
        now_iso = datetime.utcnow().isoformat()

        conn = get_db()
        cur = conn.cursor()
        if DATABASE_URL:
            cur.execute('''
                INSERT INTO students (net_id, name, register_no, overall_attendance, est_cgpa, synced_at, created_at, last_opened_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(net_id) DO UPDATE SET
                    name=CASE
                        WHEN upper(EXCLUDED.name) != upper(EXCLUDED.net_id) AND lower(EXCLUDED.name) != 'student' AND lower(EXCLUDED.name) NOT LIKE '%%offline%%'
                            THEN EXCLUDED.name
                        WHEN COALESCE(students.name, '') = '' THEN EXCLUDED.name
                        ELSE students.name
                    END,
                    register_no=CASE
                        WHEN upper(COALESCE(EXCLUDED.register_no, '')) LIKE 'RA%%' OR COALESCE(students.register_no, '') = ''
                            THEN EXCLUDED.register_no
                        ELSE students.register_no
                    END,
                    overall_attendance=CASE WHEN EXCLUDED.overall_attendance > 0 THEN EXCLUDED.overall_attendance ELSE COALESCE(students.overall_attendance, 0) END,
                    est_cgpa=CASE WHEN EXCLUDED.est_cgpa > 0 THEN EXCLUDED.est_cgpa ELSE COALESCE(students.est_cgpa, 0) END,
                    synced_at=EXCLUDED.synced_at,
                    last_opened_at=EXCLUDED.last_opened_at
            ''', (clean_id, safe_name, safe_reg, att_val, cgpa_val, now_iso, now_iso, now_iso))
        else:
            cur.execute('''
                INSERT INTO students (net_id, name, register_no, overall_attendance, est_cgpa, synced_at, created_at, last_opened_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(net_id) DO UPDATE SET
                    name=CASE
                        WHEN upper(excluded.name) != upper(excluded.net_id) AND lower(excluded.name) != 'student' AND lower(excluded.name) NOT LIKE '%offline%'
                            THEN excluded.name
                        WHEN COALESCE(students.name, '') = '' THEN excluded.name
                        ELSE students.name
                    END,
                    register_no=CASE
                        WHEN upper(COALESCE(excluded.register_no, '')) LIKE 'RA%' OR COALESCE(students.register_no, '') = ''
                            THEN excluded.register_no
                        ELSE students.register_no
                    END,
                    overall_attendance=CASE WHEN excluded.overall_attendance > 0 THEN excluded.overall_attendance ELSE COALESCE(students.overall_attendance, 0) END,
                    est_cgpa=CASE WHEN excluded.est_cgpa > 0 THEN excluded.est_cgpa ELSE COALESCE(students.est_cgpa, 0) END,
                    synced_at=excluded.synced_at,
                    last_opened_at=excluded.last_opened_at
            ''', (clean_id, safe_name, safe_reg, att_val, cgpa_val, now_iso, now_iso, now_iso))
        conn.commit()
        cur.close()
        conn.close()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/leaderboard/attendance', methods=['GET'])
def leaderboard_attendance():
    conn = get_db()
    query = '''
        SELECT name, net_id, register_no, COALESCE(overall_attendance, 0) AS overall_attendance
        FROM students
        WHERE synced_at IS NOT NULL OR COALESCE(overall_attendance, 0) > 0
        ORDER BY COALESCE(overall_attendance, 0) DESC, synced_at DESC
    '''
    if DATABASE_URL:
        # Use RealDictCursor style for Postgres
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchall()
    else:
        rows = [dict(r) for r in conn.execute(query).fetchall()]
    conn.close()
    return jsonify(list(rows))

@app.route('/api/leaderboard/marks', methods=['GET'])
def leaderboard_marks():
    conn = get_db()
    query = '''
        SELECT name, net_id, register_no, COALESCE(est_cgpa, 0) AS est_cgpa
        FROM students
        WHERE synced_at IS NOT NULL OR COALESCE(est_cgpa, 0) > 0
        ORDER BY COALESCE(est_cgpa, 0) DESC, synced_at DESC
    '''
    if DATABASE_URL:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchall()
    else:
        rows = [dict(r) for r in conn.execute(query).fetchall()]
    conn.close()
    return jsonify(list(rows))

@app.route('/api/projects', methods=['GET'])
def get_projects():
    conn = get_db()
    if DATABASE_URL:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute('SELECT * FROM projects ORDER BY submitted_at DESC')
            rows = cur.fetchall()
    else:
        rows = [dict(r) for r in conn.execute('SELECT * FROM projects ORDER BY submitted_at DESC').fetchall()]
    conn.close()
    return jsonify(list(rows))

@app.route('/api/projects/submit', methods=['POST'])
def submit_project():
    data = request.json
    required = ['title', 'submitted_by']
    if not all(k in data for k in required):
        return jsonify({'success': False, 'error': 'Missing required fields'}), 400

    conn = get_db()
    cur = conn.cursor()
    tz = 'IST' # Simplified wrapper
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        if DATABASE_URL:
            cur.execute("""
                INSERT INTO projects (title, description, tech_stack, github_url, demo_url, submitted_by, net_id, submitted_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (data.get('title'), data.get('description',''), data.get('tech_stack',''),
                  data.get('github_url',''), data.get('demo_url',''), data.get('submitted_by'),
                  data.get('net_id',''), now_str))
        else:
            cur.execute("""
                INSERT INTO projects (title, description, tech_stack, github_url, demo_url, submitted_by, net_id, submitted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (data.get('title'), data.get('description',''), data.get('tech_stack',''),
                  data.get('github_url',''), data.get('demo_url',''), data.get('submitted_by'),
                  data.get('net_id',''), now_str))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()

    return jsonify({'success': True})

@app.route('/api/projects/delete/<int:item_id>', methods=['DELETE'])
def delete_project(item_id):
    data = request.json or {}
    net_id = data.get('net_id', '').lower().strip()
    if not net_id:
        return jsonify({'success': False, 'error': 'Authentication required'}), 401

    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT net_id FROM projects WHERE id = %s", (item_id,))
        else:
            cur.execute("SELECT net_id FROM projects WHERE id = ?", (item_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Project not found'}), 404

        owner_id = (row[0] if DATABASE_URL else dict(row).get('net_id', '')).lower().strip()
        if owner_id != net_id:
            return jsonify({'success': False, 'error': 'You can only delete your own projects'}), 403

        if DATABASE_URL:
            cur.execute("DELETE FROM projects WHERE id = %s", (item_id,))
        else:
            cur.execute("DELETE FROM projects WHERE id = ?", (item_id,))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()

    return jsonify({'success': True})

# --- NEW MARKETPLACE ROUTES ---

@app.route('/api/marketplace', methods=['GET'])
def get_marketplace():
    conn = get_db()
    
    if DATABASE_URL:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SELECT * FROM marketplace ORDER BY id DESC LIMIT 100")
        rows = cur.fetchall()
        projects = [dict(row) for row in rows]
    else:
        cur = conn.cursor()
        cur.execute("SELECT * FROM marketplace ORDER BY id DESC LIMIT 100")
        rows = cur.fetchall()
        projects = [dict(row) for row in rows]
    
    cur.close()
    conn.close()
    return jsonify(strip_base64_images(projects, 'marketplace'))

@app.route('/api/marketplace/submit', methods=['POST'])
def submit_marketplace():
    data = request.json
    required = ['title', 'category', 'seller_name']
    if not all(k in data for k in required) or not data['title']:
        return jsonify({'success': False, 'error': 'Missing required fields'}), 400

    conn = get_db()
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        if DATABASE_URL:
            cur.execute("""
                INSERT INTO marketplace (title, description, category, price, phone_no, image_url, seller_name, net_id, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (data.get('title'), data.get('description',''), data.get('category',''),
                  data.get('price',''), data.get('phone_no',''), data.get('image_url',''),
                  data.get('seller_name'), data.get('net_id',''), now_str))
        else:
            cur.execute("""
                INSERT INTO marketplace (title, description, category, price, phone_no, image_url, seller_name, net_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (data.get('title'), data.get('description',''), data.get('category',''),
                  data.get('price',''), data.get('phone_no',''), data.get('image_url',''),
                  data.get('seller_name'), data.get('net_id',''), now_str))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()

    return jsonify({'success': True})

# --- MARKETPLACE DELETE (Owner Only) ---

@app.route('/api/marketplace/delete/<int:item_id>', methods=['DELETE'])
def delete_marketplace(item_id):
    data = request.json or {}
    net_id = data.get('net_id', '').lower().strip()
    if not net_id:
        return jsonify({'success': False, 'error': 'Authentication required'}), 401

    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT net_id FROM marketplace WHERE id = %s", (item_id,))
        else:
            cur.execute("SELECT net_id FROM marketplace WHERE id = ?", (item_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Item not found'}), 404

        owner_id = (row[0] if DATABASE_URL else dict(row).get('net_id', '') or '')
        if clean_net_id(owner_id) != clean_net_id(net_id):
            return jsonify({'success': False, 'error': 'You can only delete your own listings'}), 403

        if DATABASE_URL:
            cur.execute("DELETE FROM marketplace WHERE id = %s", (item_id,))
        else:
            cur.execute("DELETE FROM marketplace WHERE id = ?", (item_id,))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

# --- CAMPUS WALL ROUTES ---

@app.route('/api/wall', methods=['GET'])
def get_wall():
    conn = get_db()
    
    if DATABASE_URL:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SELECT * FROM campus_wall ORDER BY id DESC LIMIT 100")
        rows = cur.fetchall()
        posts = [dict(row) for row in rows]
        
        if posts:
            post_ids = [p['id'] for p in posts]
            placeholders = ','.join(['%s' if DATABASE_URL else '?'] * len(post_ids))
            cur.execute(f"SELECT * FROM wall_comments WHERE post_id IN ({placeholders}) ORDER BY id ASC", tuple(post_ids))
            comments = [dict(c) for c in cur.fetchall()]
            for p in posts:
                p['comments'] = [c for c in comments if c['post_id'] == p['id']]
    else:
        cur = conn.cursor()
        cur.execute("SELECT * FROM campus_wall ORDER BY id DESC LIMIT 100")
        rows = cur.fetchall()
        posts = [dict(row) for row in rows]
        
        if posts:
            post_ids = [p['id'] for p in posts]
            placeholders = ','.join(['%s' if DATABASE_URL else '?'] * len(post_ids))
            cur.execute(f"SELECT * FROM wall_comments WHERE post_id IN ({placeholders}) ORDER BY id ASC", tuple(post_ids))
            comments = [dict(c) for c in cur.fetchall()]
            for p in posts:
                p['comments'] = [c for c in comments if c['post_id'] == p['id']]
    
    cur.close()
    conn.close()
    return jsonify(posts)

@app.route('/api/wall/submit', methods=['POST'])
def submit_wall():
    data = request.json or {}
    if not data or not data.get('message'):
        return jsonify({'success': False, 'error': 'Message required'}), 400

    conn = get_db()
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    net_id = (data.get('net_id') or '').strip().lower()

    try:
        if DATABASE_URL:
            cur.execute("INSERT INTO campus_wall (message, author, net_id, created_at) VALUES (%s, %s, %s, %s)",
                       (data.get('message'), data.get('author', 'Anonymous'), net_id, now_str))
        else:
            cur.execute("INSERT INTO campus_wall (message, author, net_id, created_at) VALUES (?, ?, ?, ?)",
                       (data.get('message'), data.get('author', 'Anonymous'), net_id, now_str))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()

    return jsonify({'success': True})

@app.route('/api/wall/delete/<int:post_id>', methods=['DELETE', 'POST'])
def delete_wall(post_id):
    data = request.json or {}
    net_id = (data.get('net_id') or '').strip().lower()
    if not net_id:
        return jsonify({'success': False, 'error': 'Authentication required'}), 401

    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT net_id FROM campus_wall WHERE id = %s", (post_id,))
        else:
            cur.execute("SELECT net_id FROM campus_wall WHERE id = ?", (post_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Post not found'}), 404

        owner_id = (row[0] if DATABASE_URL else dict(row).get('net_id', '') or '')
        if clean_net_id(owner_id) != clean_net_id(net_id):
            return jsonify({'success': False, 'error': 'You can only delete your own posts'}), 403

        if DATABASE_URL:
            cur.execute("DELETE FROM wall_comments WHERE post_id = %s", (post_id,))
            cur.execute("DELETE FROM campus_wall WHERE id = %s", (post_id,))
        else:
            cur.execute("DELETE FROM wall_comments WHERE post_id = ?", (post_id,))
            cur.execute("DELETE FROM campus_wall WHERE id = ?", (post_id,))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})


@app.route('/api/wall/comment/<int:post_id>', methods=['POST'])
def submit_wall_comment(post_id):
    data = request.json
    if not data or not data.get('message'): return jsonify({'success': False, 'error': 'Message required'}), 400
    conn = get_db()
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    author = data.get('author', 'Anonymous Fox').strip()
    try:
        if DATABASE_URL:
            cur.execute("INSERT INTO wall_comments (post_id, message, author, created_at) VALUES (%s, %s, %s, %s)",
                        (post_id, data['message'].strip(), author, now_str))
        else:
            cur.execute("INSERT INTO wall_comments (post_id, message, author, created_at) VALUES (?, ?, ?, ?)",
                        (post_id, data['message'].strip(), author, now_str))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

@app.route('/api/wall/like/<int:post_id>', methods=['POST'])
def like_wall(post_id):
    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("UPDATE campus_wall SET likes = likes + 1 WHERE id = %s", (post_id,))
        else:
            cur.execute("UPDATE campus_wall SET likes = likes + 1 WHERE id = ?", (post_id,))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

# --- CAB SHARING ROUTES ---

@app.route('/api/cabs', methods=['GET'])
def get_cabs():
    conn = get_db()
    
    if DATABASE_URL:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        # Delete old trips ideally, but for now just fetch recent ones
        cur.execute("SELECT * FROM cab_sharing ORDER BY travel_date ASC, travel_time ASC LIMIT 100")
        rows = cur.fetchall()
        cabs = [dict(row) for row in rows]
    else:
        cur = conn.cursor()
        cur.execute("SELECT * FROM cab_sharing ORDER BY travel_date ASC, travel_time ASC LIMIT 100")
        rows = cur.fetchall()
        cabs = [dict(row) for row in rows]
    
    cur.close()
    conn.close()
    return jsonify(cabs)

@app.route('/api/cabs/submit', methods=['POST'])
def submit_cab():
    data = request.json
    required = ['destination', 'travel_date', 'travel_time', 'phone_no']
    if not all(k in data for k in required) or not data['destination']:
        return jsonify({'success': False, 'error': 'Missing required fields'}), 400

    conn = get_db()
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        if DATABASE_URL:
            cur.execute("""
                INSERT INTO cab_sharing (destination, travel_date, travel_time, spots, phone_no, creator_name, net_id, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (data.get('destination'), data.get('travel_date'), data.get('travel_time'),
                  data.get('spots',''), data.get('phone_no'), data.get('creator_name'),
                  data.get('net_id',''), now_str))
        else:
            cur.execute("""
                INSERT INTO cab_sharing (destination, travel_date, travel_time, spots, phone_no, creator_name, net_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (data.get('destination'), data.get('travel_date'), data.get('travel_time'),
                  data.get('spots',''), data.get('phone_no'), data.get('creator_name'),
                  data.get('net_id',''), now_str))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()

    return jsonify({'success': True})

# --- CAB SHARING DELETE (Owner Only) ---

@app.route('/api/cabs/delete/<int:cab_id>', methods=['DELETE'])
def delete_cab(cab_id):
    data = request.json or {}
    net_id = data.get('net_id', '').lower().strip()
    if not net_id:
        return jsonify({'success': False, 'error': 'Authentication required'}), 401

    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT net_id FROM cab_sharing WHERE id = %s", (cab_id,))
        else:
            cur.execute("SELECT net_id FROM cab_sharing WHERE id = ?", (cab_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Ride not found'}), 404

        owner_id = (row[0] if DATABASE_URL else dict(row).get('net_id', '') or '')
        if clean_net_id(owner_id) != clean_net_id(net_id):
            return jsonify({'success': False, 'error': 'You can only delete your own rides'}), 403

        if DATABASE_URL:
            cur.execute("DELETE FROM cab_sharing WHERE id = %s", (cab_id,))
        else:
            cur.execute("DELETE FROM cab_sharing WHERE id = ?", (cab_id,))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

# --- EVENTS & CLUB RADAR ROUTES ---

@app.route('/api/events', methods=['GET'])
def get_events():
    conn = get_db()
    
    if DATABASE_URL:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SELECT * FROM club_events ORDER BY id DESC LIMIT 100")
        rows = cur.fetchall()
        events = [dict(row) for row in rows]
    else:
        cur = conn.cursor()
        cur.execute("SELECT * FROM club_events ORDER BY id DESC LIMIT 100")
        rows = cur.fetchall()
        events = [dict(row) for row in rows]
    
    cur.close()
    conn.close()
    return jsonify(strip_base64_images(events, 'club_events'))

@app.route('/api/events/submit', methods=['POST'])
def submit_event():
    data = request.json
    required = ['club_name', 'event_title', 'event_date']
    if not all(k in data for k in required) or not data['event_title']:
        return jsonify({'success': False, 'error': 'Missing required fields'}), 400

    conn = get_db()
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        if DATABASE_URL:
            cur.execute("""
                INSERT INTO club_events (club_name, event_title, event_date, registration_link, image_url, created_by, net_id, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (data.get('club_name'), data.get('event_title'), data.get('event_date'),
                  data.get('registration_link',''), data.get('image_url',''),
                  data.get('created_by'), data.get('net_id',''), now_str))
        else:
            cur.execute("""
                INSERT INTO club_events (club_name, event_title, event_date, registration_link, image_url, created_by, net_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (data.get('club_name'), data.get('event_title'), data.get('event_date'),
                  data.get('registration_link',''), data.get('image_url',''),
                  data.get('created_by'), data.get('net_id',''), now_str))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()

    return jsonify({'success': True})

# --- LOST & FOUND ROUTES ---

@app.route('/api/lostfound', methods=['GET'])
def get_lostfound():
    conn = get_db()
    if DATABASE_URL:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SELECT * FROM lost_found ORDER BY id DESC LIMIT 100")
        rows = cur.fetchall()
        items = [dict(row) for row in rows]
    else:
        cur = conn.cursor()
        cur.execute("SELECT * FROM lost_found ORDER BY id DESC LIMIT 100")
        rows = cur.fetchall()
        items = [dict(row) for row in rows]
    cur.close()
    conn.close()
    return jsonify(strip_base64_images(items, 'lost_found'))

@app.route('/api/lostfound/submit', methods=['POST'])
def submit_lostfound():
    data = request.json
    required = ['title', 'category']
    if not all(k in data for k in required) or not data['title']:
        return jsonify({'success': False, 'error': 'Missing required fields'}), 400

    conn = get_db()
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        if DATABASE_URL:
            cur.execute("""
                INSERT INTO lost_found (title, description, category, location, image_url, poster_name, net_id, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (data.get('title'), data.get('description',''), data.get('category',''),
                  data.get('location',''), data.get('image_url',''),
                  data.get('poster_name','Student'), data.get('net_id',''), now_str))
        else:
            cur.execute("""
                INSERT INTO lost_found (title, description, category, location, image_url, poster_name, net_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (data.get('title'), data.get('description',''), data.get('category',''),
                  data.get('location',''), data.get('image_url',''),
                  data.get('poster_name','Student'), data.get('net_id',''), now_str))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

@app.route('/api/lostfound/delete/<int:item_id>', methods=['DELETE'])
def delete_lostfound(item_id):
    data = request.json or {}
    net_id = data.get('net_id', '').lower().strip()
    if not net_id:
        return jsonify({'success': False, 'error': 'Authentication required'}), 401

    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT net_id FROM lost_found WHERE id = %s", (item_id,))
        else:
            cur.execute("SELECT net_id FROM lost_found WHERE id = ?", (item_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Item not found'}), 404

        owner_id = (row[0] if DATABASE_URL else dict(row).get('net_id', '')).lower().strip()
        if owner_id != net_id:
            return jsonify({'success': False, 'error': 'You can only delete your own posts'}), 403

        if DATABASE_URL:
            cur.execute("DELETE FROM lost_found WHERE id = %s", (item_id,))
        else:
            cur.execute("DELETE FROM lost_found WHERE id = ?", (item_id,))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

# --- MUSIC LOUNGE ROUTES ---

_MUSIC_COVER_CACHE = {}
_MUSIC_COVER_CACHE_LOCK = threading.Lock()
_MUSIC_COVER_CACHE_MAX = 150

def _cache_music_cover(track_id, c_data):
    if not c_data or not isinstance(c_data, str) or not c_data.startswith('data:image'):
        return None
    try:
        header, encoded = c_data.split(',', 1)
        mime_type = header.split(':')[1].split(';')[0]
        decoded = base64.b64decode(encoded)
        with _MUSIC_COVER_CACHE_LOCK:
            if len(_MUSIC_COVER_CACHE) >= _MUSIC_COVER_CACHE_MAX and track_id not in _MUSIC_COVER_CACHE:
                _MUSIC_COVER_CACHE.pop(next(iter(_MUSIC_COVER_CACHE)), None)
            _MUSIC_COVER_CACHE[int(track_id)] = (decoded, mime_type)
        return (decoded, mime_type)
    except Exception:
        return None

@app.route('/api/music', methods=['GET'])
def get_music():
    conn = get_db()
    if DATABASE_URL:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SELECT id, title, artist, cover_data, uploaded_by, net_id, created_at, lyrics, CASE WHEN video_data IS NOT NULL THEN 1 ELSE 0 END as has_video, CASE WHEN audio_data LIKE 'http%' THEN audio_data ELSE NULL END as audio_url FROM music_hub ORDER BY order_index ASC, created_at DESC")
    else:
        cur = conn.cursor()
        cur.execute("SELECT id, title, artist, cover_data, uploaded_by, net_id, created_at, lyrics, CASE WHEN video_data IS NOT NULL THEN 1 ELSE 0 END as has_video, CASE WHEN audio_data LIKE 'http%' THEN audio_data ELSE NULL END as audio_url FROM music_hub ORDER BY order_index ASC, created_at DESC")
    
    rows = cur.fetchall()
    items = []
    for r in rows:
        row = dict(r)
        c_data = row.get('cover_data')
        if c_data:
            if str(c_data).startswith('http'):
                row['cover_url'] = c_data
            else:
                _cache_music_cover(row['id'], c_data)
                row['cover_url'] = f"/api/music/cover/{row['id']}"
        else:
            row['cover_url'] = None
        row.pop('cover_data', None)
        items.append(row)

    cur.close()
    conn.close()
    return jsonify(strip_base64_images(items, 'lost_found'))

import base64
from flask import Response

@app.route('/api/music/cover/<int:track_id>', methods=['GET'])
def get_music_cover(track_id):
    with _MUSIC_COVER_CACHE_LOCK:
        cached = _MUSIC_COVER_CACHE.get(track_id)
    if cached:
        decoded, mime_type = cached
        return Response(decoded, mimetype=mime_type, headers={'Cache-Control': 'public, max-age=31536000, immutable'})

    conn = get_db()
    cur = conn.cursor()
    if DATABASE_URL:
        cur.execute("SELECT cover_data FROM music_hub WHERE id = %s", (track_id,))
    else:
        cur.execute("SELECT cover_data FROM music_hub WHERE id = ?", (track_id,))
    
    row = cur.fetchone()
    cur.close()
    conn.close()
    
    if row and row[0]:
        cached = _cache_music_cover(track_id, row[0])
        if cached:
            decoded, mime_type = cached
            return Response(decoded, mimetype=mime_type, headers={'Cache-Control': 'public, max-age=31536000, immutable'})
    return Response(status=404)


@app.route('/api/music/video/<int:track_id>', methods=['GET'])
def get_music_video(track_id):
    conn = get_db()
    cur = conn.cursor()
    if DATABASE_URL:
        cur.execute("SELECT video_data FROM music_hub WHERE id = %s", (track_id,))
    else:
        cur.execute("SELECT video_data FROM music_hub WHERE id = ?", (track_id,))
    
    row = cur.fetchone()
    cur.close()
    conn.close()
    
    if row and row[0]:
        v_data = row[0]
        if v_data.startswith('http'):
            # Directly redirect to Supabase CDN for massive bandwidth savings
            from flask import redirect
            return redirect(v_data)
        elif v_data.startswith('data:video'):
            try:
                header, encoded = v_data.split(',', 1)
                mime_type = header.split(':')[1].split(';')[0]
                decoded = base64.b64decode(encoded)
                # Stream it natively to save bandwidth
                return Response(decoded, mimetype=mime_type, headers={'Cache-Control': 'public, max-age=31536000', 'Accept-Ranges': 'bytes'})
            except Exception:
                pass
    return Response(status=404)

@app.route('/api/music/video/upload', methods=['POST'])
def upload_music_video():
    data = request.json or {}
    track_id = data.get('id')
    net_id = (data.get('net_id') or '').strip().lower()
    video_data = data.get('video_data')
    
    if not track_id or not video_data:
        return jsonify({'success': False, 'error': 'Missing required fields (track_id or video_data)'})
        
    conn = get_db()
    cur = conn.cursor()
    try:
        # Check ownership
        if DATABASE_URL:
            cur.execute("SELECT net_id, video_data FROM music_hub WHERE id = %s", (track_id,))
        else:
            cur.execute("SELECT net_id, video_data FROM music_hub WHERE id = ?", (track_id,))
            
        row = cur.fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Track not found'})
            
        owner_id = (row[0] or '').strip().lower()
        has_video = bool(row[1])
        if has_video and owner_id and owner_id != net_id:
            return jsonify({'success': False, 'error': 'Unauthorized: This track already has a video. Only the original uploader can change it.'})
            
        # If the user uploaded a file, it comes as base64. We upload it to Supabase Storage!
        if video_data and video_data.startswith("data:"):
            import base64
            import requests
            import uuid
            
            try:
                b64_str = video_data.split(",")[1]
                video_bytes = base64.b64decode(b64_str)
                
                # Using the live keys
                SUPABASE_URL = "https://turnmciexwkrgloqfgit.supabase.co"
                SUPABASE_KEY = os.environ.get('SUPABASE_SECRET_KEY')
                
                if SUPABASE_KEY:
                    filename = f"video_{uuid.uuid4().hex[:12]}.mp4"
                    upload_url = f"{SUPABASE_URL}/storage/v1/object/music/{filename}"
                    
                    headers = {
                        "Authorization": f"Bearer {SUPABASE_KEY}",
                        "apikey": SUPABASE_KEY,
                        "Content-Type": "video/mp4"
                    }
                    
                    res = requests.post(upload_url, headers=headers, data=video_bytes)
                    if res.status_code == 200:
                        # Replace the giant base64 string with just the URL!
                        video_data = f"{SUPABASE_URL}/storage/v1/object/public/music/{filename}"
                    else:
                        print(f"Failed to upload video to storage: {res.text}")
            except Exception as e:
                print(f"Storage upload error: {str(e)}")

        # Update video
        if DATABASE_URL:
            cur.execute("UPDATE music_hub SET video_data = %s WHERE id = %s", (video_data, track_id))
        else:
            cur.execute("UPDATE music_hub SET video_data = ? WHERE id = ?", (video_data, track_id))
            
        conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})
    finally:
        cur.close()
        conn.close()

@app.route('/api/music/audio/<int:track_id>', methods=['GET'])
def get_music_audio(track_id):
    conn = get_db()
    cur = conn.cursor()
    if DATABASE_URL:
        cur.execute("SELECT audio_data FROM music_hub WHERE id = %s", (track_id,))
    else:
        cur.execute("SELECT audio_data FROM music_hub WHERE id = ?", (track_id,))
    
    row = cur.fetchone()
    cur.close()
    conn.close()
    
    if row and row[0]:
        return jsonify({'audio_data': row[0]})
    return jsonify({'audio_data': None})

@lru_cache(maxsize=64)
def get_track_binary(track_id):
    conn = get_db()
    cur = conn.cursor()
    if DATABASE_URL:
        cur.execute("SELECT audio_data FROM music_hub WHERE id = %s", (track_id,))
    else:
        cur.execute("SELECT audio_data FROM music_hub WHERE id = ?", (track_id,))
    
    row = cur.fetchone()
    cur.close()
    conn.close()
    
    if not row or not row[0]:
        return None, None
        
    data_url = row[0]
    if isinstance(data_url, memoryview):
        data_url = bytes(data_url)
    if isinstance(data_url, bytes):
        return data_url, "audio/mpeg"
    if isinstance(data_url, str) and (data_url.startswith("http://") or data_url.startswith("https://")):
        return "REDIRECT", data_url
    try:
        if "," in data_url:
            header, encoded = data_url.split(",", 1)
            mime_part = header.split(";")[0]
            mime_type = mime_part.split(":")[1] if ":" in mime_part else "audio/mpeg"
            binary_data = base64.b64decode(encoded)
            return binary_data, mime_type
        else:
            binary_data = base64.b64decode(data_url)
            return binary_data, "audio/mpeg"
    except Exception:
        return None, None

@app.route('/api/music/audio/<int:track_id>/stream', methods=['GET'])
def stream_music_audio(track_id):
    binary_data, mime_type = get_track_binary(track_id)
    if not binary_data:
        return "Not found", 404
    if binary_data == "REDIRECT":
        return redirect(mime_type)
        
    try:
        total_size = len(binary_data)
        range_header = request.headers.get('Range')
        
        if range_header:
            # Handle Range request for seeking and progressive background playback
            byte_range = range_header.replace('bytes=', '').split('-')
            start = int(byte_range[0])
            end = int(byte_range[1]) if len(byte_range) > 1 and byte_range[1] else total_size - 1
            end = min(end, total_size - 1)
            chunk_size = end - start + 1
            
            resp = Response(
                binary_data[start:end+1],
                status=206,
                mimetype=mime_type
            )
            resp.headers['Content-Range'] = f'bytes {start}-{end}/{total_size}'
            resp.headers['Content-Length'] = str(chunk_size)
            resp.headers['Accept-Ranges'] = 'bytes'
            resp.headers['Cache-Control'] = 'public, max-age=86400'
            resp.headers['Access-Control-Allow-Origin'] = '*'
            resp.headers['Access-Control-Allow-Headers'] = 'Range, Content-Type, Accept'
            resp.headers['Access-Control-Expose-Headers'] = 'Content-Range, Content-Length, Accept-Ranges'
            return resp
        else:
            resp = Response(
                binary_data,
                status=200,
                mimetype=mime_type
            )
            resp.headers['Content-Length'] = str(total_size)
            resp.headers['Accept-Ranges'] = 'bytes'
            resp.headers['Cache-Control'] = 'public, max-age=86400'
            resp.headers['Access-Control-Allow-Origin'] = '*'
            resp.headers['Access-Control-Allow-Headers'] = 'Range, Content-Type, Accept'
            resp.headers['Access-Control-Expose-Headers'] = 'Content-Range, Content-Length, Accept-Ranges'
            return resp
    except Exception as e:
        return str(e), 500

@app.route('/api/music/submit', methods=['POST'])
def submit_music():
    data = request.json
    required = ['title', 'artist', 'audio_data', 'uploaded_by', 'net_id']
    if not all(k in data for k in required) or not data['audio_data']:
        return jsonify({'success': False, 'error': 'Missing required fields'}), 400

    audio_data = data.get('audio_data')
    
    # If the user uploaded a file, it comes as base64. We upload it to Supabase Storage!
    if audio_data and audio_data.startswith("data:"):
        import base64
        import requests
        import uuid
        
        try:
            b64_str = audio_data.split(",")[1]
            audio_bytes = base64.b64decode(b64_str)
            
            # Using the live keys
            SUPABASE_URL = "https://turnmciexwkrgloqfgit.supabase.co"
            SUPABASE_KEY = os.environ.get('SUPABASE_SECRET_KEY')
            
            if not SUPABASE_KEY:
                return jsonify({'success': False, 'error': 'Server missing SUPABASE_SECRET_KEY'}), 500
            
            filename = f"track_{uuid.uuid4().hex[:12]}.mp3"
            upload_url = f"{SUPABASE_URL}/storage/v1/object/music/{filename}"
            
            headers = {
                "Authorization": f"Bearer {SUPABASE_KEY}",
                "apikey": SUPABASE_KEY,
                "Content-Type": "audio/mpeg"
            }
            
            res = requests.post(upload_url, headers=headers, data=audio_bytes)
            if res.status_code == 200:
                # Replace the giant base64 string with just the URL!
                audio_data = f"{SUPABASE_URL}/storage/v1/object/public/music/{filename}"
            else:
                return jsonify({'success': False, 'error': f'Failed to upload to storage: {res.text}'}), 500
        except Exception as e:
            return jsonify({'success': False, 'error': f'Storage upload error: {str(e)}'}), 500

    video_data = data.get('video_data')
    if video_data and video_data.startswith("data:"):
        import base64
        import requests
        import uuid
        try:
            b64_str = video_data.split(",")[1]
            video_bytes = base64.b64decode(b64_str)
            SUPABASE_URL = "https://turnmciexwkrgloqfgit.supabase.co"
            SUPABASE_KEY = os.environ.get('SUPABASE_SECRET_KEY')
            if SUPABASE_KEY:
                v_filename = f"video_{uuid.uuid4().hex[:12]}.mp4"
                v_upload_url = f"{SUPABASE_URL}/storage/v1/object/music/{v_filename}"
                v_headers = {
                    "Authorization": f"Bearer {SUPABASE_KEY}",
                    "apikey": SUPABASE_KEY,
                    "Content-Type": "video/mp4"
                }
                v_res = requests.post(v_upload_url, headers=v_headers, data=video_bytes)
                if v_res.status_code == 200:
                    video_data = f"{SUPABASE_URL}/storage/v1/object/public/music/{v_filename}"
        except Exception as e:
            print(f"Submit music video storage error: {str(e)}")

    conn = get_db()
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        if DATABASE_URL:
            cur.execute("""
                INSERT INTO music_hub (title, artist, audio_data, cover_data, uploaded_by, net_id, created_at, video_data)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (data.get('title'), data.get('artist'), audio_data, data.get('cover_data'),
                  data.get('uploaded_by'), data.get('net_id'), now_str, video_data))
        else:
            cur.execute("""
                INSERT INTO music_hub (title, artist, audio_data, cover_data, uploaded_by, net_id, created_at, video_data)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (data.get('title'), data.get('artist'), audio_data, data.get('cover_data'),
                  data.get('uploaded_by'), data.get('net_id'), now_str, video_data))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

@app.route('/api/music/delete/<int:track_id>', methods=['DELETE'])
def delete_music(track_id):
    data = request.json or {}
    net_id = data.get('net_id', '').lower().strip()
    if not net_id: return jsonify({'success': False, 'error': 'Authentication required'}), 401
    
    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT net_id FROM music_hub WHERE id = %s", (track_id,))
        else:
            cur.execute("SELECT net_id FROM music_hub WHERE id = ?", (track_id,))
        row = cur.fetchone()
        if not row: return jsonify({'success': False, 'error': 'Track not found'}), 404
        
        owner_id = (row[0] if DATABASE_URL else dict(row).get('net_id', '')).lower().strip()
        if owner_id != net_id: return jsonify({'success': False, 'error': 'Unauthorized'}), 403
        
        if DATABASE_URL:
            cur.execute("DELETE FROM music_hub WHERE id = %s", (track_id,))
        else:
            cur.execute("DELETE FROM music_hub WHERE id = ?", (track_id,))
        conn.commit()
        with _MUSIC_COVER_CACHE_LOCK:
            _MUSIC_COVER_CACHE.pop(int(track_id), None)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

@app.route('/api/music/reorder', methods=['POST'])
def reorder_music():
    data = request.json
    order = data.get('order', []) # array of track IDs
    if not order: return jsonify({'success': False, 'error': 'No order provided'})
    
    conn = get_db()
    cur = conn.cursor()
    try:
        for idx, track_id in enumerate(order):
            if DATABASE_URL:
                cur.execute("UPDATE music_hub SET order_index = %s WHERE id = %s", (idx, track_id))
            else:
                cur.execute("UPDATE music_hub SET order_index = ? WHERE id = ?", (idx, track_id))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY', '')

def call_gemini(prompt, file_base64=None, mime_type=None):
    if not GEMINI_API_KEY:
        return "System Notice: The AI Chatbot is currently unavailable because the GEMINI_API_KEY is not configured on the server."
    parts = [{"text": prompt}]
    if file_base64 and mime_type:
        b64_data = file_base64.split(',')[1] if ',' in file_base64 else file_base64
        parts.append({"inlineData": {"mimeType": mime_type, "data": b64_data}})
        
    payload = {"contents": [{"parts": parts}]}
    
    models_to_try = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.5-flash-preview-05-20", "gemini-1.5-flash", "gemini-2.0-flash-lite"]
    last_error = ""
    for model in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            response = requests.post(url, json=payload, headers={'Content-Type': 'application/json', 'x-goog-api-key': GEMINI_API_KEY})
            data = response.json()
            if 'error' in data:
                err_msg = data['error'].get('message', str(data['error']))
                last_error = err_msg
                # Try the next model for these recoverable errors
                if 'not found' in err_msg.lower() or 'not supported' in err_msg.lower() or 'quota' in err_msg.lower() or 'rate limit' in err_msg.lower() or 'resource' in err_msg.lower():
                    continue
                return "API Error: " + err_msg
            if 'candidates' in data and data['candidates']:
                return data['candidates'][0]['content']['parts'][0]['text']
        except Exception as e:
            last_error = str(e)
            
    return f"Error: All Gemini models failed. Last error: {last_error}"


@app.route('/api/music/play/<track_id>', methods=['POST'])
def record_music_play(track_id):
    data = request.json or {}
    user_name = data.get('user_name', 'Anonymous')
    net_id = data.get('net_id', '')
    now = datetime.utcnow().isoformat()
    try:
        numeric_id = int(track_id)
    except (ValueError, TypeError):
        return jsonify({'success': True, 'external': True})

    conn = get_db()
    cur = conn.cursor()
    try:
        # Get track info
        if DATABASE_URL:
            cur.execute("SELECT title, artist FROM music_hub WHERE id = %s", (numeric_id,))
        else:
            cur.execute("SELECT title, artist FROM music_hub WHERE id = ?", (numeric_id,))
        track = cur.fetchone()
        
        if track:
            title, artist = track[0], track[1]
            if DATABASE_URL:
                cur.execute("UPDATE music_hub SET play_count = COALESCE(play_count, 0) + 1 WHERE id = %s", (numeric_id,))
                cur.execute("INSERT INTO music_logs (track_id, title, artist, user_name, net_id, played_at) VALUES (%s, %s, %s, %s, %s, %s)",
                            (numeric_id, title, artist, user_name, net_id, now))
            else:
                cur.execute("UPDATE music_hub SET play_count = COALESCE(play_count, 0) + 1 WHERE id = ?", (numeric_id,))
                cur.execute("INSERT INTO music_logs (track_id, title, artist, user_name, net_id, played_at) VALUES (?, ?, ?, ?, ?, ?)",
                            (track_id, title, artist, user_name, net_id, now))
            conn.commit()
    except Exception as e:
        print(f"Error logging play: {e}")
    finally:
        cur.close()
        conn.close()
    return jsonify({"success": True})

_lyrics_cache = {}

def _ttml_time_ms(val):
    if not val:
        return None
    raw = str(val).strip()
    try:
        if raw.endswith('ms'):
            return int(float(raw[:-2]))
        raw = raw.rstrip('s')
        parts = [float(p) for p in raw.split(':')]
        if len(parts) > 3:
            return None
        sec = 0.0
        for p in parts:
            sec = sec * 60.0 + p
        return int(round(sec * 1000))
    except Exception:
        return None

def _parse_ttml_lyrics(ttml_text):
    if not ttml_text or '<' not in ttml_text:
        return None
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(ttml_text.strip())
    except Exception:
        return None

    lines_out = []
    plain_lines = []
    lrc_lines = []
    has_words = False

    def _strip_ns(tag):
        return tag.split('}', 1)[-1] if '}' in tag else tag

    def _attr(elem, key):
        if key in elem.attrib:
            return elem.attrib[key]
        local = key.split(':', 1)[-1]
        for k, v in elem.attrib.items():
            if k == key or _strip_ns(k) == local:
                return v
        return ''

    for elem in root.iter():
        if _strip_ns(elem.tag).lower() != 'p':
            continue
        p_begin = _ttml_time_ms(_attr(elem, 'begin'))
        p_end = _ttml_time_ms(_attr(elem, 'end'))
        words = []
        raw_parts = []
        for child in elem:
            role = _attr(child, 'ttm:role')
            if role in ('x-translation', 'x-roman'):
                continue
            if _strip_ns(child.tag).lower() == 'span':
                w_begin = _ttml_time_ms(_attr(child, 'begin'))
                w_end = _ttml_time_ms(_attr(child, 'end'))
                w_txt = ''.join(child.itertext())
                w_clean = html.unescape(w_txt or '').strip()
                if w_clean and w_begin is not None:
                    words.append({
                        'startMs': w_begin,
                        'endMs': w_end if (w_end and w_end > w_begin) else (w_begin + 450),
                        'text': w_clean
                    })
                if w_clean:
                    raw_parts.append(w_clean)
        line_text = ' '.join(raw_parts).strip() if raw_parts else html.unescape(''.join(elem.itertext()) or '').strip()
        if not line_text:
            continue
        start_ms = p_begin if p_begin is not None else (words[0]['startMs'] if words else None)
        if start_ms is None:
            continue
        if len(words) > 1:
            has_words = True
        mins = start_ms // 60000
        secs = (start_ms % 60000) / 1000.0
        lrc_lines.append(f"[{mins:02d}:{secs:05.2f}] {line_text}")
        plain_lines.append(line_text)
        lines_out.append({
            'timeMs': start_ms,
            'endMs': p_end if (p_end and p_end > start_ms) else (words[-1]['endMs'] if words else start_ms + 3500),
            'text': line_text,
            'words': words if len(words) > 1 else []
        })

    if not lines_out:
        return None
    lines_out.sort(key=lambda x: x['timeMs'])
    return {
        'synced': True,
        'wordSynced': has_words,
        'lines': lines_out,
        'lyrics': '\n'.join(lrc_lines),
        'plain': '\n'.join(plain_lines)
    }

def _parse_lrc_lyrics(lrc_text):
    if not lrc_text:
        return None
    raw_lines = str(lrc_text).splitlines()
    tag_re = re.compile(r'\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]')
    word_re = re.compile(r'<(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?>([^<\r\n]*)')
    lines_out = []
    plain_lines = []
    lrc_clean = []
    has_words = False

    def _to_ms(m_str, s_str, ms_str):
        ms = 0
        if ms_str:
            ms = int(ms_str)
            if len(ms_str) == 1:
                ms *= 100
            elif len(ms_str) == 2:
                ms *= 10
        return (int(m_str) * 60 + int(s_str)) * 1000 + ms

    for raw in raw_lines:
        raw = raw.strip()
        if not raw:
            continue
        tags = list(tag_re.finditer(raw))
        if not tags:
            continue
        body = tag_re.sub('', raw).strip()
        if not body:
            continue
        # Check enhanced LRC inline word timestamps <mm:ss.xx>word
        w_matches = list(word_re.finditer(body))
        words = []
        if w_matches:
            has_words = True
            clean_parts = []
            for idx_w, wm in enumerate(w_matches):
                w_start = _to_ms(wm.group(1), wm.group(2), wm.group(3))
                w_txt = html.unescape(wm.group(4) or '').strip()
                if not w_txt:
                    continue
                next_start = _to_ms(w_matches[idx_w + 1].group(1), w_matches[idx_w + 1].group(2), w_matches[idx_w + 1].group(3)) if idx_w + 1 < len(w_matches) else (w_start + 500)
                words.append({'startMs': w_start, 'endMs': max(w_start + 120, next_start), 'text': w_txt})
                clean_parts.append(w_txt)
            clean_body = ' '.join(clean_parts).strip()
        else:
            clean_body = html.unescape(word_re.sub('', body)).strip()

        if not clean_body:
            continue
        for tg in tags:
            t_ms = _to_ms(tg.group(1), tg.group(2), tg.group(3))
            mins = t_ms // 60000
            secs = (t_ms % 60000) / 1000.0
            lrc_clean.append(f"[{mins:02d}:{secs:05.2f}] {clean_body}")
            plain_lines.append(clean_body)
            lines_out.append({'timeMs': t_ms, 'endMs': t_ms + 3500, 'text': clean_body, 'words': words})

    if not lines_out:
        return None
    lines_out.sort(key=lambda x: x['timeMs'])
    for i in range(len(lines_out) - 1):
        if lines_out[i + 1]['timeMs'] > lines_out[i]['timeMs']:
            lines_out[i]['endMs'] = lines_out[i + 1]['timeMs']
    return {
        'synced': True,
        'wordSynced': has_words,
        'lines': lines_out,
        'lyrics': '\n'.join(lrc_clean),
        'plain': '\n'.join(plain_lines)
    }

@app.route('/api/music/lyrics', methods=['GET'])
def get_lyrics():
    artist = (request.args.get('artist') or '').strip()
    title = (request.args.get('title') or '').strip()
    album = (request.args.get('album') or '').strip()
    duration = request.args.get('duration', '')
    if not artist or not title:
        return jsonify({'success': False, 'error': 'Missing parameters'})

    clean_title = re.sub(r'\(.*?\)|\[.*?\]', '', title).strip() or title
    clean_artist = re.split(r'\s+x\s+|,|&|\bfeat\.?|\bft\.?', artist, flags=re.IGNORECASE)[0].strip() or artist
    cache_key = f"{clean_title.lower()}::{clean_artist.lower()}"
    now = time.time()
    if cache_key in _lyrics_cache and now - _lyrics_cache[cache_key]['time'] < 21600:
        return jsonify(_lyrics_cache[cache_key]['payload'])

    hdrs = {'User-Agent': 'SRM-Student-Hub/2.0 (https://srmstudenthub.app)'}
    dur_val = ''
    try:
        d_int = int(float(duration))
        if d_int > 0:
            dur_val = str(d_int)
    except Exception:
        pass

    def _from_lrclib():
        best_plain = None
        urls = [
            f"https://lrclib.net/api/get?artist_name={urllib.parse.quote(clean_artist)}&track_name={urllib.parse.quote(clean_title)}" + (f"&album_name={urllib.parse.quote(album)}" if album else "") + (f"&duration={dur_val}" if dur_val else ""),
            f"https://lrclib.net/api/search?q={urllib.parse.quote(clean_title + ' ' + clean_artist)}",
            f"https://lrclib.net/api/search?q={urllib.parse.quote(clean_title)}"
        ]
        for u in urls:
            try:
                r = requests.get(u, timeout=4.5, headers=hdrs)
                if r.status_code != 200:
                    continue
                d = r.json()
                items = d if isinstance(d, list) else ([d] if isinstance(d, dict) else [])
                for it in items:
                    synced = it.get('syncedLyrics')
                    plain = it.get('plainLyrics')
                    if synced:
                        parsed = _parse_lrc_lyrics(synced)
                        if parsed:
                            parsed['source'] = 'LRCLIB'
                            parsed['score'] = 2
                            return parsed
                    if plain and not best_plain:
                        best_plain = plain
                if best_plain:
                    return {'synced': False, 'wordSynced': False, 'lines': [], 'lyrics': best_plain, 'plain': best_plain, 'source': 'LRCLIB', 'score': 1}
            except Exception:
                continue
        return None

    def _from_lyricsplus(base_url):
        try:
            q = f"title={urllib.parse.quote(clean_title)}&artist={urllib.parse.quote(clean_artist)}"
            if album:
                q += f"&album={urllib.parse.quote(album)}"
            if dur_val:
                q += f"&duration={dur_val}"
            r = requests.get(f"{base_url}/v2/lyrics/get?{q}&source=apple,lyricsplus,musixmatch,spotify,genius", timeout=4.5, headers=hdrs)
            if r.status_code != 200:
                return None
            data = r.json()
            raw_lines = data.get('lyrics') if isinstance(data, dict) else None
            if isinstance(raw_lines, list) and raw_lines:
                lines_out = []
                lrc_lines = []
                plain_lines = []
                word_synced = False
                for ln in raw_lines:
                    t_ms = int(ln.get('time') or 0)
                    dur_ms = int(ln.get('duration') or 3500)
                    txt = html.unescape(str(ln.get('text') or '')).strip()
                    words = []
                    cur_w_txt = ''
                    cur_w_start = None
                    cur_w_end = None
                    for syl in (ln.get('syllabus') or []):
                        s_raw = html.unescape(str(syl.get('text') or ''))
                        if not s_raw.strip():
                            if cur_w_txt:
                                words.append({'startMs': cur_w_start, 'endMs': cur_w_end, 'text': cur_w_txt})
                                cur_w_txt = ''
                            continue
                        s_ms = int(syl.get('time') or t_ms)
                        s_dur = int(syl.get('duration') or 350)
                        if s_raw[0].isspace() and cur_w_txt:
                            words.append({'startMs': cur_w_start, 'endMs': cur_w_end, 'text': cur_w_txt})
                            cur_w_txt = ''
                        if not cur_w_txt:
                            cur_w_start = s_ms
                        cur_w_txt += s_raw.strip()
                        cur_w_end = s_ms + s_dur
                        if s_raw[-1].isspace():
                            words.append({'startMs': cur_w_start, 'endMs': cur_w_end, 'text': cur_w_txt})
                            cur_w_txt = ''
                    if cur_w_txt:
                        words.append({'startMs': cur_w_start, 'endMs': cur_w_end, 'text': cur_w_txt})
                    if len(words) > 1:
                        word_synced = True
                        if not txt:
                            txt = ' '.join(w['text'] for w in words)
                    if not txt:
                        continue
                    mins = t_ms // 60000
                    secs = (t_ms % 60000) / 1000.0
                    lrc_lines.append(f"[{mins:02d}:{secs:05.2f}] {txt}")
                    plain_lines.append(txt)
                    lines_out.append({'timeMs': t_ms, 'endMs': t_ms + max(dur_ms, 500), 'text': txt, 'words': words})
                if lines_out:
                    is_word = any(l['timeMs'] > 0 for l in lines_out)
                    return {
                        'synced': is_word,
                        'wordSynced': word_synced and is_word,
                        'lines': lines_out if is_word else [],
                        'lyrics': '\n'.join(lrc_lines) if is_word else '\n'.join(plain_lines),
                        'plain': '\n'.join(plain_lines),
                        'source': 'LyricsPlus',
                        'score': 3 if word_synced else (2 if is_word else 1)
                    }
        except Exception:
            pass
        return None

    def _from_better_or_unison():
        endpoints = [
            (f"https://lyrics-api.boidu.dev/getLyrics?s={urllib.parse.quote(clean_title)}&a={urllib.parse.quote(clean_artist)}" + (f"&d={dur_val}" if dur_val else "") + (f"&al={urllib.parse.quote(album)}" if album else ""), 'BetterLyrics'),
            (f"https://unison.boidu.dev/lyrics?song={urllib.parse.quote(clean_title)}&artist={urllib.parse.quote(clean_artist)}" + (f"&duration={dur_val}" if dur_val else "") + (f"&album={urllib.parse.quote(album)}" if album else ""), 'Unison'),
        ]
        for url, src in endpoints:
            try:
                r = requests.get(url, timeout=4.5, headers=hdrs)
                if r.status_code != 200:
                    continue
                ct = r.headers.get('content-type', '')
                ttml_raw = None
                lrc_raw = None
                if 'json' in ct or r.text.strip().startswith('{'):
                    j = r.json()
                    ttml_raw = j.get('ttml') or (j.get('data') or {}).get('ttml') if isinstance(j, dict) else None
                    lrc_raw = j.get('lyrics') or j.get('syncedLyrics') if isinstance(j, dict) else None
                else:
                    body = r.text
                    if '<tt' in body or '<p ' in body:
                        ttml_raw = body
                if ttml_raw:
                    parsed = _parse_ttml_lyrics(ttml_raw)
                    if parsed:
                        parsed['source'] = src
                        parsed['score'] = 3 if parsed.get('wordSynced') else 2
                        return parsed
                if lrc_raw:
                    parsed = _parse_lrc_lyrics(lrc_raw)
                    if parsed:
                        parsed['source'] = src
                        parsed['score'] = 3 if parsed.get('wordSynced') else 2
                        return parsed
            except Exception:
                continue
        return None

    def _from_binilyrics():
        try:
            u = f"https://lyrics-api.binimum.org/?track={urllib.parse.quote(clean_title)}&artist={urllib.parse.quote(clean_artist)}"
            r = requests.get(u, timeout=4, headers=hdrs)
            if r.status_code != 200:
                return None
            j = r.json()
            results = j.get('results') or []
            for item in results[:2]:
                lu = item.get('lyricsUrl')
                if not lu:
                    continue
                if lu.startswith('/'):
                    lu = 'https://lyrics-api.binimum.org' + lu
                tr = requests.get(lu, timeout=4, headers=hdrs)
                if tr.status_code == 200:
                    parsed = _parse_ttml_lyrics(tr.text) or _parse_lrc_lyrics(tr.text)
                    if parsed:
                        parsed['source'] = 'Apple/TTML'
                        parsed['score'] = 3 if parsed.get('wordSynced') else 2
                        return parsed
        except Exception:
            pass
        return None

    try:
        candidates = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
            futs = [
                ex.submit(_from_lyricsplus, 'https://lyricsplus.binimum.org'),
                ex.submit(_from_lyricsplus, 'https://lyricsplus.prjktla.my.id'),
                ex.submit(_from_better_or_unison),
                ex.submit(_from_binilyrics),
                ex.submit(_from_lrclib),
            ]
            for f in futs:
                try:
                    res = f.result(timeout=5.2)
                    if res and res.get('lyrics'):
                        candidates.append(res)
                except Exception:
                    pass

        if candidates:
            candidates.sort(key=lambda c: c.get('score', 0), reverse=True)
            best = candidates[0]
            payload = {
                'success': True,
                'lyrics': best['lyrics'],
                'isSynced': bool(best.get('synced')),
                'synced': bool(best.get('synced')),
                'wordSynced': bool(best.get('wordSynced')),
                'lines': best.get('lines') or [],
                'plain': best.get('plain') or best['lyrics'],
                'source': best.get('source', 'Synced')
            }
            _lyrics_cache[cache_key] = {'time': now, 'payload': payload}
            return jsonify(payload)
    except Exception as e:
        print(f"Lyrics pipeline error: {e}")

    return jsonify({'success': False, 'error': 'Lyrics not found.'})

# ================= FREE JIOSAAVN MUSIC STREAMING API & USER LIBRARY =================
import base64
import html
import urllib.parse
import urllib.request
import time

SAAVN_DES_KEY = b"38346591"
_trending_music_cache = {"timestamp": 0, "data": []}
_search_music_cache = {}
_saavn_reco_cache = {}

def _normalize_music_title(title):
    if not title:
        return ''
    import re
    base = re.sub(r'\([^)]*\)|\[[^\]]*\]', '', str(title))
    base = re.split(r'\s+[-–|]\s+', base)[0]
    base = re.sub(r'[^a-z0-9\s]', '', base.lower())
    return re.sub(r'\s+', ' ', base).strip()

def _parse_saavn_item(item):
    enc = item.get('encrypted_media_url')
    media_url = decrypt_saavn_url(enc) if enc else item.get('media_preview_url')
    img = (item.get('image') or '').replace('150x150.jpg', '500x500.jpg').replace('50x50.jpg', '500x500.jpg').replace('http://', 'https://')
    raw_artists = clean_saavn_text(item.get('singers') or item.get('primary_artists') or item.get('music'))
    artist_ids = [aid.strip() for aid in str(item.get('primary_artists_id') or '').split(',') if aid.strip()]
    artist_names = [a.strip() for a in raw_artists.split(',') if a.strip()]
    artists_list = []
    for idx, nm in enumerate(artist_names[:4]):
        artists_list.append({'name': nm, 'id': artist_ids[idx] if idx < len(artist_ids) else ''})
    if not artists_list and raw_artists:
        artists_list = [{'name': raw_artists, 'id': artist_ids[0] if artist_ids else ''}]
    return {
        'id': str(item.get('id')),
        'title': clean_saavn_text(item.get('song') or item.get('title')),
        'artist': raw_artists,
        'artists': artists_list,
        'artist_id': artist_ids[0] if artist_ids else '',
        'album': clean_saavn_text(item.get('album')),
        'album_id': str(item.get('albumid') or ''),
        'year': item.get('year', ''),
        'duration': int(item.get('duration') or 0),
        'explicit': str(item.get('explicit_content') or '0') == '1',
        'cover_url': img,
        'audio_url': media_url,
        'has_video': False,
        'is_online': True
    }

def fetch_jiosaavn_track_reco(song_id, limit=12):
    sid = (song_id or '').strip()
    if not sid or sid.isdigit() or len(sid) < 4:
        return []
    now = time.time()
    if sid in _saavn_reco_cache and now - _saavn_reco_cache[sid]['time'] < 1800:
        return _saavn_reco_cache[sid]['tracks'][:limit]
    url = f"https://www.jiosaavn.com/api.php?__call=reco.getreco&_format=json&_marker=0&cc=in&pid={urllib.parse.quote(sid)}"
    try:
        r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=4)
        data = r.json()
        raw_items = data.get(sid) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if not isinstance(raw_items, list):
            return []
        tracks = [_parse_saavn_item(it) for it in raw_items if it.get('id')]
        if tracks:
            _saavn_reco_cache[sid] = {'time': now, 'tracks': tracks}
        return tracks[:limit]
    except Exception:
        return []

def decrypt_saavn_url(enc_url):
    if not enc_url:
        return None
    try:
        raw = base64.b64decode(enc_url.strip())
        # Try pycryptodome first
        try:
            from Crypto.Cipher import DES
            cipher = DES.new(SAAVN_DES_KEY, DES.MODE_ECB)
            dec = cipher.decrypt(raw)
        except Exception:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            cipher = Cipher(algorithms.TripleDES(SAAVN_DES_KEY * 3), modes.ECB())
            decryptor = cipher.decryptor()
            dec = decryptor.update(raw) + decryptor.finalize()
        pad = dec[-1]
        if pad < 8:
            dec = dec[:-pad]
        url = dec.decode('utf-8')
        # Upgrade to 320kbps CD Quality
        if '_96.mp4' in url:
            return url.replace('_96.mp4', '_320.mp4')
        if '_160.mp4' in url:
            return url.replace('_160.mp4', '_320.mp4')
        return url
    except Exception as e:
        return None

def clean_saavn_text(s):
    if not s:
        return ''
    return html.unescape(s).strip()

@app.route('/api/music/search', methods=['GET'])
def search_online_music():
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify({'success': False, 'error': 'Query parameter q is required', 'results': []})
    
    count = int(request.args.get('n', 25))
    cache_key = f"{query.lower()}_{count}"
    now = time.time()
    
    if cache_key in _search_music_cache:
        cached = _search_music_cache[cache_key]
        if now - cached['timestamp'] < 1800: # 30 min cache
            return jsonify({'success': True, 'results': cached['data']})
            
    url = f"https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&cc=in&p=1&n={count}&q={urllib.parse.quote(query)}"
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'})
        with urllib.request.urlopen(req, timeout=6) as res:
            data = json.loads(res.read().decode('utf-8'))
            results = []
            for item in data.get('results', []):
                enc = item.get('encrypted_media_url')
                media_url = decrypt_saavn_url(enc) if enc else None
                if not media_url:
                    media_url = item.get('media_preview_url')
                img = (item.get('image') or '').replace('150x150.jpg', '500x500.jpg').replace('http://', 'https://')
                results.append({
                    'id': str(item.get('id')),
                    'title': clean_saavn_text(item.get('song') or item.get('title')),
                    'artist': clean_saavn_text(item.get('singers') or item.get('primary_artists') or item.get('music')),
                    'album': clean_saavn_text(item.get('album')),
                    'year': item.get('year', ''),
                    'duration': int(item.get('duration') or 0),
                    'cover_url': img,
                    'audio_url': media_url,
                    'has_video': False,
                    'is_online': True
                })
            _search_music_cache[cache_key] = {'timestamp': now, 'data': results}
            return jsonify({'success': True, 'results': results})
    except Exception as e:
        print(f"Music search error: {e}")
        return jsonify({'success': False, 'error': str(e), 'results': []})

_country_music_cache = {}
_official_chart_cache = {}
_saavn_playlist_cache = {}
_artist_catalog_cache = {}

def fetch_jiosaavn_playlist_tracks(listid, limit=35):
    now = time.time()
    cache_key = str(listid)
    if cache_key in _saavn_playlist_cache and now - _saavn_playlist_cache[cache_key]['time'] < 3600:
        return _saavn_playlist_cache[cache_key]['tracks'][:limit]

    url = f"https://www.jiosaavn.com/api.php?__call=playlist.getDetails&_format=json&_marker=0&cc=in&listid={listid}"
    try:
        r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=8)
        data = r.json()
        songs = data.get('songs', [])
        results = []
        for item in songs:
            enc = item.get('encrypted_media_url')
            media_url = decrypt_saavn_url(enc) if enc else item.get('media_preview_url')
            img = (item.get('image') or '').replace('150x150.jpg', '500x500.jpg').replace('http://', 'https://')
            results.append({
                'id': str(item.get('id')),
                'title': clean_saavn_text(item.get('song') or item.get('title')),
                'artist': clean_saavn_text(item.get('singers') or item.get('primary_artists') or item.get('music')),
                'album': clean_saavn_text(item.get('album')),
                'year': item.get('year', ''),
                'duration': int(item.get('duration') or 0),
                'cover_url': img,
                'audio_url': media_url,
                'has_video': False,
                'is_online': True
            })
        if results:
            _saavn_playlist_cache[cache_key] = {'time': now, 'tracks': results}
        return results[:limit]
    except Exception as e:
        print(f"Error fetching JioSaavn playlist {listid}: {e}")
        return []

def fetch_artist_catalog_tracks(artist, limit=8):
    now = time.time()
    cache_key = artist.strip().lower()
    if cache_key in _artist_catalog_cache and now - _artist_catalog_cache[cache_key]['time'] < 3600:
        return _artist_catalog_cache[cache_key]['tracks'][:limit]
    url = f"https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&cc=in&p=1&n=8&q={urllib.parse.quote(artist)}"
    try:
        r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=4)
        data = r.json()
        tracks = []
        for item in data.get('results', []):
            sid = str(item.get('id'))
            stitle = clean_saavn_text(item.get('song') or item.get('title'))
            enc = item.get('encrypted_media_url')
            media_url = decrypt_saavn_url(enc) if enc else item.get('media_preview_url')
            img = (item.get('image') or '').replace('150x150.jpg', '500x500.jpg').replace('http://', 'https://')
            tracks.append({
                'id': sid,
                'title': stitle,
                'artist': clean_saavn_text(item.get('singers') or item.get('primary_artists') or item.get('music')),
                'album': clean_saavn_text(item.get('album')),
                'year': item.get('year', ''),
                'duration': int(item.get('duration') or 0),
                'cover_url': img,
                'audio_url': media_url,
                'has_video': False,
                'is_online': True
            })
        if tracks:
            _artist_catalog_cache[cache_key] = {'time': now, 'tracks': tracks}
        return tracks[:limit]
    except Exception:
        return []

@app.route('/api/music/trending', methods=['GET'])
def get_trending_music():
    global _country_music_cache, _official_chart_cache
    import random
    country = request.args.get('country', 'IN').upper().strip()
    category = request.args.get('category', 'top').lower().strip()
    force_refresh = request.args.get('refresh') == '1'
    seed_artists_param = request.args.get('seed_artists', '').strip()
    seed_ids_param = request.args.get('seed_ids', '').strip()
    mood_param = request.args.get('mood', '').lower().strip()
    exclude_param = request.args.get('exclude', '').strip()
    now = time.time()

    exclude_exact = {t.strip().lower() for t in exclude_param.split(',') if t.strip()}
    exclude_bases = {_normalize_music_title(t) for t in exclude_param.split(',') if t.strip()} - {''}

    def _filter_dedup_tracks(raw_list, max_out=20, allow_shuffle=False):
        out = []
        seen_ids = set()
        seen_bases = set(exclude_bases)
        for t in raw_list:
            if not t or not t.get('title'):
                continue
            tid = str(t.get('id') or '')
            tlow = t['title'].strip().lower()
            tbase = _normalize_music_title(t['title'])
            if (tid and tid in seen_ids) or tlow in exclude_exact or (tbase and tbase in seen_bases):
                continue
            if tid:
                seen_ids.add(tid)
            if tbase:
                seen_bases.add(tbase)
            out.append(t)
        if allow_shuffle and len(out) > 4:
            head = out[:14]
            random.shuffle(head)
            out = head + out[14:]
        return out[:max_out]

    # Dynamic cache key accounts for user seed artists, seed song IDs, and mood filter
    cache_key = f"{country}_{category}_{mood_param}_{seed_artists_param[:45]}_{seed_ids_param[:35]}"

    if not force_refresh and cache_key in _country_music_cache:
        cached = _country_music_cache[cache_key]
        if now - cached['timestamp'] < 300: # 5 min pool cache; dynamically filter exclusions
            data_out = _filter_dedup_tracks(cached['data'], max_out=20, allow_shuffle=False) if category == 'picked' else cached['data']
            if data_out:
                return jsonify({'success': True, 'results': data_out})

    # =========================================================================
    # 1. SPOTIFY-STYLE "PICKED FOR YOU" / "MADE FOR YOU" ALGORITHM
    # =========================================================================
    if category == 'picked':
        seed_artists = [a.strip() for a in seed_artists_param.split(',') if a.strip()]
        seed_ids = [s.strip() for s in seed_ids_param.split(',') if s.strip() and not s.strip().isdigit()]

        mood_queries = {
            'chill': ['anuv jain prateek kuhad chill', 'mitraz hindi indie chill', 'chill acoustic romantic'],
            'late_night': ['late night drive bollywood songs', 'ap dhillon midnight vibes'],
            'desi': ['latest bollywood superhits 2026', 'arijit singh pritam romantic hits'],
            'south': ['anirudh ravichander tamil hits', 'thaman sid sriram telugu hits'],
            'workout': ['karan aujla diljit dosanjh workout', 'hindi party workout pump'],
            'focus': ['lofi study beats instrumental', 'ambient piano chill focus'],
        }

        buckets = []
        backfill_buckets = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
            futs = []
            backfill_futs = []
            if mood_param in mood_queries:
                for q in mood_queries[mood_param]:
                    futs.append(executor.submit(fetch_artist_catalog_tracks, q, 12))
            else:
                for sid in seed_ids[:3]:
                    futs.append(executor.submit(fetch_jiosaavn_track_reco, sid, 10))
                for a in seed_artists[:3]:
                    futs.append(executor.submit(fetch_artist_catalog_tracks, a, 8))
                if not futs:
                    futs.append(executor.submit(fetch_jiosaavn_playlist_tracks, '902306817', 22))
                    futs.append(executor.submit(fetch_jiosaavn_playlist_tracks, '107605145', 20))
                else:
                    backfill_futs.append(executor.submit(fetch_jiosaavn_playlist_tracks, '902306817', 16))
            for fut in futs:
                try:
                    res_list = fut.result(timeout=6)
                    if res_list:
                        buckets.append(res_list)
                except Exception:
                    pass
            for bfut in backfill_futs:
                try:
                    bres = bfut.result(timeout=5)
                    if bres:
                        backfill_buckets.append(bres)
                except Exception:
                    pass

        # Round-robin interleave across track radio & artist tastes first; append discovery backfill after
        interleaved = []
        max_len = max((len(b) for b in buckets), default=0)
        for idx in range(max_len):
            for b in buckets:
                if idx < len(b):
                    interleaved.append(b[idx])
        for bb in backfill_buckets:
            interleaved.extend(bb)

        if not interleaved:
            interleaved = fetch_jiosaavn_playlist_tracks('107605145', 20) or fetch_jiosaavn_playlist_tracks('902306817', 20)

        if interleaved:
            _country_music_cache[cache_key] = {'timestamp': now, 'data': interleaved}
            filtered = _filter_dedup_tracks(interleaved, max_out=20, allow_shuffle=force_refresh)
            if filtered:
                return jsonify({'success': True, 'results': filtered})
            return jsonify({'success': True, 'results': interleaved[:16]})

    # =========================================================================
    # 2. SPOTIFY OFFICIAL TOP SONGS / TOP CHARTS
    # =========================================================================
    results = []
    if country in ('IN', 'INDIA'):
        # Official Indian flagship chart (Hindi Superhits Top 50: Tu Mil Jaaye, Dilruba Dilnasheen, Gehra Hua...)
        results = fetch_jiosaavn_playlist_tracks('1134543272', 35)
        if not results:
            results = fetch_jiosaavn_playlist_tracks('1134548194', 35) # India Superhits Top 50
    else:
        # Spotify Today's Top Hits / Top 50 Global & US
        sp_cache_key = f"sp_top_{country}"
        if sp_cache_key in _official_chart_cache and now - _official_chart_cache[sp_cache_key]['time'] < 7200:
            results = _official_chart_cache[sp_cache_key]['tracks']
        else:
            try:
                sp_data = import_spotify_playlist('37i9dQZF1DXcBWIGoYBM5M') # Today's Top Hits
                raw_sp_tracks = sp_data.get('tracks', [])
                for t in raw_sp_tracks[:8]:
                    q = f"{t.get('title')} {t.get('artist')}"
                    s_url = f"https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&cc=in&p=1&n=2&q={urllib.parse.quote(q)}"
                    try:
                        sr = requests.get(s_url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=4).json()
                        items = sr.get('results', [])
                        if items:
                            it = items[0]
                            enc = it.get('encrypted_media_url')
                            media_url = decrypt_saavn_url(enc) if enc else it.get('media_preview_url')
                            img = (it.get('image') or '').replace('150x150.jpg', '500x500.jpg').replace('http://', 'https://')
                            results.append({
                                'id': str(it.get('id')),
                                'title': clean_saavn_text(it.get('song') or it.get('title')),
                                'artist': clean_saavn_text(it.get('singers') or it.get('primary_artists') or item.get('music')),
                                'album': clean_saavn_text(it.get('album')),
                                'year': it.get('year', ''),
                                'duration': int(it.get('duration') or 0),
                                'cover_url': img or t.get('cover_url'),
                                'audio_url': media_url,
                                'has_video': False,
                                'is_online': True
                            })
                    except Exception:
                        pass
                if results:
                    _official_chart_cache[sp_cache_key] = {'time': now, 'tracks': results}
            except Exception as e:
                print(f"Error loading Spotify global chart: {e}")
                results = fetch_jiosaavn_playlist_tracks('1134543272', 35)

    if results:
        _country_music_cache[cache_key] = {'timestamp': now, 'data': results}
        return jsonify({'success': True, 'results': results})

    return jsonify({'success': False, 'results': []})

def import_spotify_playlist(url_or_id):
    if not url_or_id:
        raise Exception("Spotify URL or ID is required")
    url = url_or_id.strip()
    
    # Follow redirects for shortlinks like spotify.link or spoti.fi
    if 'spotify.link' in url or 'spoti.fi' in url:
        try:
            head = requests.head(url, allow_redirects=True, timeout=8)
            url = head.url
        except Exception:
            pass

    match = re.search(r'(?:playlist|album)[/:]([a-zA-Z0-9]+)', url)
    pl_id = match.group(1) if match else re.sub(r'[^a-zA-Z0-9]', '', url)
    is_album = 'album' in url
    embed_type = 'album' if is_album else 'playlist'
    
    embed_url = f"https://open.spotify.com/embed/{embed_type}/{pl_id}"
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9'
    }
    r = requests.get(embed_url, headers=headers, timeout=12)
    if r.status_code != 200:
        raise Exception(f"Failed to fetch Spotify playlist (status {r.status_code}). Check that playlist is public.")
        
    next_match = re.search(r'<script id="__NEXT_DATA__" type="application/json">({.*?})</script>', r.text)
    if not next_match:
        raise Exception("Could not parse Spotify playlist data. Make sure it is public.")
        
    data = json.loads(next_match.group(1))
    entity = data.get('props', {}).get('pageProps', {}).get('state', {}).get('data', {}).get('entity', {})
    title = entity.get('name') or entity.get('title') or ('Spotify Album' if is_album else 'Spotify Playlist')
    raw_tracks = entity.get('trackList', [])
    
    # Extract authentic Spotify cover image (visualIdentity 640x640 or coverArt)
    playlist_cover = ''
    cover_art = entity.get('coverArt', {})
    if isinstance(cover_art, dict) and cover_art.get('sources'):
        playlist_cover = cover_art['sources'][0].get('url', '')
    if not playlist_cover:
        v_img = entity.get('visualIdentity', {}).get('image', [])
        if isinstance(v_img, list) and v_img:
            playlist_cover = v_img[-1].get('url', '')

    tracks = []
    for t in raw_tracks:
        track_title = t.get('title', '').strip()
        track_artist = t.get('subtitle', '').strip()
        duration_ms = t.get('duration', 0)
        dur_sec = duration_ms // 1000 if duration_ms else 0
        if track_title:
            tracks.append({
                'id': f"sp_{pl_id}_{len(tracks)+1}",
                'title': track_title,
                'artist': track_artist or 'Spotify Artist',
                'duration': dur_sec,
                'cover_url': playlist_cover, # High-res playlist cover as instant fallback (never SRM logo)
                'is_online': True
            })
            
    if not tracks:
        raise Exception("No playable songs found in this Spotify playlist or album.")

    # Concurrently resolve actual 500x500 song covers & audio streams for top 12 tracks
    def _resolve_initial_sp_track(track):
        try:
            q = f"{track['title']} {track['artist']}".strip()
            s_url = f"https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&cc=in&p=1&n=1&q={urllib.parse.quote(q)}"
            sr = requests.get(s_url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=3).json()
            items = sr.get('results', [])
            if items:
                it = items[0]
                img = (it.get('image') or '').replace('150x150.jpg', '500x500.jpg').replace('http://', 'https://')
                if img:
                    track['cover_url'] = img
                enc = it.get('encrypted_media_url')
                if enc:
                    track['audio_url'] = decrypt_saavn_url(enc)
                elif it.get('media_preview_url'):
                    track['audio_url'] = it.get('media_preview_url')
        except Exception:
            pass

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            list(ex.map(_resolve_initial_sp_track, tracks[:12]))
    except Exception:
        pass

    if not playlist_cover and tracks and tracks[0].get('cover_url'):
        playlist_cover = tracks[0]['cover_url']

    return {
        'id': f"pl_sp_{int(time.time())}",
        'name': title,
        'source': 'spotify',
        'cover_url': playlist_cover,
        'created_at': int(time.time() * 1000),
        'tracks': tracks
    }

def extract_yt_playlist_id(url_or_id):
    if not url_or_id: return None
    url = url_or_id.strip()
    if 'youtu.be' in url or 'redirect' in url:
        try:
            head = requests.head(url, allow_redirects=True, timeout=6)
            url = head.url
        except Exception:
            pass
    m = re.search(r'[?&]list=([a-zA-Z0-9_-]+)', url)
    if m:
        return m.group(1)
    clean = re.sub(r'[^a-zA-Z0-9_-]', '', url)
    if clean.startswith(('PL', 'RD', 'UU', 'LL', 'FL', 'OLAK5uy_')):
        return clean
    return clean if len(clean) >= 10 else None

def import_youtube_playlist(url_or_id):
    pl_id = extract_yt_playlist_id(url_or_id)
    if not pl_id:
        raise Exception("Could not find a valid YouTube playlist ID in link.")
    
    tracks = []
    title = "YouTube Playlist"
    
    def find_all(obj, key):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == key: yield v
                elif isinstance(v, (dict, list)): yield from find_all(v, key)
        elif isinstance(obj, list):
            for item in obj: yield from find_all(item, key)

    innertube_urls = [
        ("https://music.youtube.com/youtubei/v1/browse", "WEB_REMIX", "1.20240101.01.00", "https://music.youtube.com"),
        ("https://www.youtube.com/youtubei/v1/browse", "WEB", "2.20240101.00.00", "https://www.youtube.com")
    ]
    
    for api_url, client_name, client_ver, origin in innertube_urls:
        try:
            headers = {
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                "Origin": origin
            }
            payload = {
                "context": {
                    "client": {
                        "clientName": client_name,
                        "clientVersion": client_ver,
                        "hl": "en",
                        "gl": "IN"
                    }
                },
                "browseId": f"VL{pl_id}" if not pl_id.startswith("VL") else pl_id
            }
            r = requests.post(api_url, headers=headers, json=payload, timeout=10)
            if r.status_code == 200:
                data = r.json()
                
                # Check title from header
                header = data.get('header', {})
                h_titles = list(find_all(header, 'title'))
                for ht in h_titles:
                    if isinstance(ht, dict):
                        ct = ht.get('dynamicTextViewModel', {}).get('text', {}).get('content') or ht.get('simpleText') or (ht.get('runs', [{}])[0].get('text') if isinstance(ht.get('runs'), list) else '')
                        if ct and ct not in ['Play all', 'Shuffle', 'Description']:
                            title = ct
                            break
                    elif isinstance(ht, str) and ht not in ['Play all', 'Shuffle', 'Description']:
                        title = ht
                        break

                # 1. Check musicResponsiveListItemRenderer (from YT Music)
                m_items = list(find_all(data, 'musicResponsiveListItemRenderer'))
                if m_items:
                    for item in m_items:
                        cols = item.get('flexColumns', [])
                        t = ''
                        a = ''
                        if len(cols) > 0:
                            t = cols[0].get('musicResponsiveListItemFlexColumnRenderer', {}).get('text', {}).get('runs', [{}])[0].get('text', '').strip()
                        if len(cols) > 1:
                            runs = cols[1].get('musicResponsiveListItemFlexColumnRenderer', {}).get('text', {}).get('runs', [])
                            a_parts = [r.get('text', '') for r in runs if r.get('text', '') not in [' • ', ' · ', 'Song', 'Video']]
                            a = ', '.join([p for p in a_parts if p and not p.isdigit()])
                        thumb = ''
                        thumbs = list(find_all(item.get('thumbnail', {}), 'url'))
                        if thumbs: thumb = thumbs[-1]
                        if t:
                            tracks.append({
                                'id': f"yt_{pl_id}_{len(tracks)+1}",
                                'title': t,
                                'artist': a or 'YouTube Artist',
                                'cover_url': thumb,
                                'is_online': True
                            })
                    if tracks: break

                # 2. Check lockupViewModel (modern YouTube desktop)
                locks = list(find_all(data, 'lockupViewModel'))
                if locks:
                    for l in locks:
                        v_title = l.get('metadata', {}).get('lockupMetadataViewModel', {}).get('title', {}).get('content')
                        if not v_title:
                            label = l.get('rendererContext', {}).get('accessibilityContext', {}).get('label', '')
                            if label:
                                v_title = label.split(' minutes')[0].rsplit(' ', 1)[0]
                        byline = ''
                        rows = l.get('metadata', {}).get('lockupMetadataViewModel', {}).get('metadata', {}).get('contentMetadataViewModel', {}).get('metadataRows', [])
                        for row in rows:
                            for p in row.get('metadataParts', []):
                                txt = p.get('text', {}).get('content', '')
                                if txt and 'views' not in txt.lower() and 'ago' not in txt.lower():
                                    byline = txt
                                    break
                            if byline: break
                        thumb = ''
                        thumbs = list(find_all(l.get('contentImage', {}), 'sources'))
                        if thumbs and len(thumbs[0]) > 0:
                            thumb = thumbs[0][-1].get('url', '')
                        if v_title:
                            clean_t = v_title
                            clean_a = byline or 'YouTube'
                            if ' - ' in clean_t:
                                parts = clean_t.split(' - ', 1)
                                clean_a = parts[0].strip()
                                clean_t = parts[1].strip()
                            tracks.append({
                                'id': f"yt_{pl_id}_{len(tracks)+1}",
                                'title': clean_t,
                                'artist': clean_a,
                                'cover_url': thumb,
                                'is_online': True
                            })
                    if tracks: break

                # 3. Check legacy playlistVideoRenderer
                p_vids = list(find_all(data, 'playlistVideoRenderer'))
                if p_vids:
                    for v in p_vids:
                        v_title = v.get('title', {}).get('runs', [{}])[0].get('text', '')
                        v_artist = v.get('shortBylineText', {}).get('runs', [{}])[0].get('text', '')
                        thumb = ''
                        t_list = v.get('thumbnail', {}).get('thumbnails', [])
                        if t_list: thumb = t_list[-1].get('url', '')
                        if v_title:
                            tracks.append({
                                'id': f"yt_{pl_id}_{len(tracks)+1}",
                                'title': v_title,
                                'artist': v_artist or 'YouTube',
                                'cover_url': thumb,
                                'is_online': True
                            })
                    if tracks: break
        except Exception as err:
            print(f"Innertube try error for {api_url}: {err}")
            continue

    if not tracks:
        raise Exception("Could not find songs in playlist. Please make sure the playlist is Public or Unlisted.")
        
    pl_cover = tracks[0].get('cover_url') if tracks else ''
    return {
        'id': f"pl_yt_{int(time.time())}",
        'name': title,
        'source': 'youtube',
        'cover_url': pl_cover,
        'created_at': int(time.time() * 1000),
        'tracks': tracks
    }

def import_csv_playlist(csv_text, name="Imported CSV Playlist"):
    tracks = []
    lines = csv_text.strip().splitlines()
    for line in lines:
        line = line.strip()
        if not line or line.lower().startswith("title") or line.lower().startswith("track"):
            continue
        parts = [p.strip().strip('"').strip("'") for p in line.split(',') if p.strip()]
        if len(parts) >= 2:
            title = parts[0]
            artist = parts[1]
        elif len(parts) == 1:
            title = parts[0]
            artist = "Unknown Artist"
        else:
            continue
        tracks.append({
            'id': f"csv_{len(tracks)+1}_{int(time.time())}",
            'title': title,
            'artist': artist,
            'cover_url': '',
            'is_online': True
        })

    def _resolve_csv_track(track):
        try:
            q = f"{track['title']} {track['artist']}".strip()
            s_url = f"https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&cc=in&p=1&n=1&q={urllib.parse.quote(q)}"
            sr = requests.get(s_url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=3).json()
            items = sr.get('results', [])
            if items:
                it = items[0]
                img = (it.get('image') or '').replace('150x150.jpg', '500x500.jpg').replace('http://', 'https://')
                if img:
                    track['cover_url'] = img
                enc = it.get('encrypted_media_url')
                if enc:
                    track['audio_url'] = decrypt_saavn_url(enc)
                elif it.get('media_preview_url'):
                    track['audio_url'] = it.get('media_preview_url')
        except Exception:
            pass

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            list(ex.map(_resolve_csv_track, tracks[:10]))
    except Exception:
        pass

    pl_cover = tracks[0].get('cover_url') if tracks else ''

    return {
        'id': f"pl_csv_{int(time.time())}",
        'name': name or "Imported CSV Playlist",
        'source': 'csv',
        'cover_url': pl_cover,
        'created_at': int(time.time() * 1000),
        'tracks': tracks
    }

@app.route('/api/music/import', methods=['POST'])
def import_playlist_endpoint():
    data = request.json or {}
    source = data.get('source', '').lower().strip()
    url = data.get('url', '').strip()
    text = (data.get('text') or data.get('csv') or '').strip()
    name = data.get('name', '').strip()
    net_id = clean_net_id(data.get('net_id', ''))
    
    if not source:
        if 'spotify.com' in url or 'spotify.link' in url or 'spoti.fi' in url:
            source = 'spotify'
        elif 'youtube.com' in url or 'youtu.be' in url:
            source = 'youtube'
        else:
            source = 'spotify'

    try:
        if source == 'spotify':
            if not url:
                return jsonify({'success': False, 'error': 'Spotify playlist URL or ID is required'}), 400
            playlist = import_spotify_playlist(url)
        elif source == 'youtube':
            if not url:
                return jsonify({'success': False, 'error': 'YouTube playlist URL or ID is required'}), 400
            playlist = import_youtube_playlist(url)
        elif source == 'csv':
            if not text:
                return jsonify({'success': False, 'error': 'CSV text content is required'}), 400
            playlist = import_csv_playlist(text, name)
        else:
            return jsonify({'success': False, 'error': f'Unsupported import source: {source}'}), 400

        if name:
            playlist['name'] = name

        return jsonify({
            'success': True,
            'playlist': playlist,
            'tracks': playlist.get('tracks', []),
            'name': playlist.get('name', 'Imported Playlist')
        })
    except Exception as e:
        print(f"Playlist import error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/music/resolve_batch', methods=['POST'])
def resolve_music_batch():
    try:
        data = request.get_json(force=True, silent=True) or {}
        tracks = data.get('tracks', [])
        if not tracks or not isinstance(tracks, list):
            return jsonify({'success': False, 'error': 'No tracks provided'}), 400
            
        def resolve_single(t):
            title = t.get('title', '').strip()
            artist = t.get('artist', '').strip()
            tid = str(t.get('id', ''))
            if not title:
                return tid, None
            q = f"{title} {artist}".strip()
            url = f"https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&cc=in&p=1&n=1&q={urllib.parse.quote(q)}"
            try:
                r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=3).json()
                items = r.get('results', [])
                if items:
                    it = items[0]
                    img = (it.get('image') or '').replace('150x150.jpg', '500x500.jpg').replace('http://', 'https://')
                    enc = it.get('encrypted_media_url')
                    media_url = decrypt_saavn_url(enc) if enc else it.get('media_preview_url')
                    return tid, {
                        'id': str(it.get('id')),
                        'title': clean_saavn_text(it.get('song') or it.get('title')),
                        'artist': clean_saavn_text(it.get('singers') or it.get('primary_artists') or it.get('music')),
                        'cover_url': img,
                        'audio_url': media_url,
                        'duration': int(it.get('duration') or 0)
                    }
            except Exception:
                pass
            return tid, None

        results = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            resolved_pairs = list(executor.map(resolve_single, tracks[:25]))
            for tid, info in resolved_pairs:
                if tid and info:
                    results[tid] = info
                    
        return jsonify({'success': True, 'resolved': results})
    except Exception as e:
        print(f"Resolve batch error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/music/resolve', methods=['GET'])
def resolve_music_track():
    title = request.args.get('title', '').strip()
    artist = request.args.get('artist', '').strip()
    query = f"{title} {artist}".strip()
    if not query:
        return jsonify({'success': False, 'error': 'Title or query required'}), 400
        
    url = f"https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&cc=in&p=1&n=5&q={urllib.parse.quote(query)}"
    try:
        r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=8)
        data = r.json()
        results = data.get('results', [])
        if results:
            item = results[0]
            enc = item.get('encrypted_media_url')
            media_url = decrypt_saavn_url(enc) if enc else item.get('media_preview_url')
            img = (item.get('image') or '').replace('150x150.jpg', '500x500.jpg').replace('http://', 'https://')
            return jsonify({
                'success': True,
                'track': {
                    'id': str(item.get('id')),
                    'title': clean_saavn_text(item.get('song') or item.get('title') or title),
                    'artist': clean_saavn_text(item.get('singers') or item.get('primary_artists') or artist),
                    'album': clean_saavn_text(item.get('album')),
                    'duration': int(item.get('duration') or 0),
                    'cover_url': img,
                    'audio_url': media_url,
                    'is_online': True
                }
            })
        return jsonify({'success': False, 'error': 'No match found'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

_curated_cache = {}

@app.route('/api/music/curated', methods=['GET'])
def get_curated_playlist():
    global _curated_cache
    pid = request.args.get('id', '').strip()
    if not pid:
        return jsonify({'success': False, 'error': 'id parameter required'}), 400
        
    now = time.time()
    if pid in _curated_cache and now - _curated_cache[pid]['time'] < 7200:
        return jsonify({'success': True, 'playlist': _curated_cache[pid]['data']})

    try:
        # Check if it is a JioSaavn playlist ID (pure numeric)
        if pid.isdigit():
            tracks = fetch_jiosaavn_playlist_tracks(pid, 50)
            url = f"https://www.jiosaavn.com/api.php?__call=playlist.getDetails&_format=json&_marker=0&cc=in&listid={pid}"
            r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=8)
            d = r.json()
            title = clean_saavn_text(d.get('title') or d.get('listname') or 'Curated Playlist')
            cover = (d.get('image') or '').replace('150x150.jpg', '500x500.jpg')
            playlist_data = {
                'id': pid,
                'name': title,
                'cover_url': cover,
                'tracks': tracks
            }
            _curated_cache[pid] = {'time': now, 'data': playlist_data}
            return jsonify({'success': True, 'playlist': playlist_data})

        # Else treat as Spotify playlist ID
        sp = import_spotify_playlist(pid)
        raw_tracks = sp.get('tracks', [])
        resolved_tracks = []
        for t in raw_tracks[:30]:
            q = f"{t.get('title')} {t.get('artist')}"
            s_url = f"https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&cc=in&p=1&n=2&q={urllib.parse.quote(q)}"
            try:
                sr = requests.get(s_url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=4).json()
                items = sr.get('results', [])
                if items:
                    it = items[0]
                    enc = it.get('encrypted_media_url')
                    media_url = decrypt_saavn_url(enc) if enc else it.get('media_preview_url')
                    img = (it.get('image') or '').replace('150x150.jpg', '500x500.jpg').replace('http://', 'https://')
                    resolved_tracks.append({
                        'id': str(it.get('id')),
                        'title': clean_saavn_text(it.get('song') or it.get('title')),
                        'artist': clean_saavn_text(it.get('singers') or it.get('primary_artists') or it.get('music')),
                        'album': clean_saavn_text(it.get('album')),
                        'year': it.get('year', ''),
                        'duration': int(it.get('duration') or 0),
                        'cover_url': img or t.get('cover_url'),
                        'audio_url': media_url,
                        'has_video': False,
                        'is_online': True
                    })
                else:
                    resolved_tracks.append(t)
            except Exception:
                resolved_tracks.append(t)
                
        playlist_data = {
            'id': pid,
            'name': sp.get('name', 'Curated Playlist'),
            'cover_url': resolved_tracks[0].get('cover_url', '') if resolved_tracks else '',
            'tracks': resolved_tracks
        }
        _curated_cache[pid] = {'time': now, 'data': playlist_data}
        return jsonify({'success': True, 'playlist': playlist_data})
    except Exception as e:
        print(f"Error fetching curated playlist {pid}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/music/recommendations', methods=['GET'])
def get_track_recommendations():
    song_id = request.args.get('song_id', '').strip()
    artist = request.args.get('artist', '').strip()
    title = request.args.get('title', '').strip()
    if not artist and not title and not song_id:
        tracks = fetch_jiosaavn_playlist_tracks('107605145', 15)
        return jsonify({'success': True, 'results': tracks})

    artists_split = [a.strip() for a in artist.replace('&', ',').replace('/', ',').split(',') if a.strip()]
    main_artist = artists_split[0] if artists_split else (artist or title)
    second_artist = artists_split[1] if len(artists_split) > 1 else ''

    buckets = []
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            f_reco = executor.submit(fetch_jiosaavn_track_reco, song_id, 12) if song_id else None
            f_art1 = executor.submit(fetch_artist_catalog_tracks, main_artist, 10) if main_artist else None
            f_art2 = executor.submit(fetch_artist_catalog_tracks, second_artist, 8) if second_artist else None
            f_indie = executor.submit(fetch_jiosaavn_playlist_tracks, '107605145', 12)

            if f_reco:
                b = f_reco.result(timeout=5)
                if b: buckets.append(b)
            if f_art1:
                b = f_art1.result(timeout=5)
                if b: buckets.append(b)
            if f_art2:
                b = f_art2.result(timeout=5)
                if b: buckets.append(b)
            b_ind = f_indie.result(timeout=5)
            if b_ind: buckets.append(b_ind)

        results = []
        seen_ids = set()
        seen_bases = {_normalize_music_title(title)} - {''}
        seen_exact = {title.lower().strip()}
        max_len = max((len(b) for b in buckets), default=0)
        for idx in range(max_len):
            for b in buckets:
                if idx < len(b):
                    t = b[idx]
                    stitle = (t.get('title') or '').strip()
                    tbase = _normalize_music_title(stitle)
                    tid = str(t.get('id') or '')
                    if not stitle or stitle.lower() in seen_exact or (tbase and tbase in seen_bases) or (tid and tid in seen_ids):
                        continue
                    seen_exact.add(stitle.lower())
                    if tbase:
                        seen_bases.add(tbase)
                    if tid:
                        seen_ids.add(tid)
                    results.append(t)
                    if len(results) >= 14:
                        break
            if len(results) >= 14:
                break
        return jsonify({'success': True, 'results': results})
    except Exception as e:
        print(f"Error in recommendations: {e}")
        return jsonify({'success': False, 'error': str(e), 'results': []})

@app.route('/api/music/library', methods=['GET', 'POST'])
def handle_user_music_library():
    if request.method == 'GET':
        net_id = request.args.get('net_id', '').strip()
        net_id = (net_id.split('@')[0] if '@' in net_id else net_id).strip().lower()
        if not net_id:
            return jsonify({'success': False, 'error': 'net_id parameter required'}), 400
        conn = get_db()
        cur = conn.cursor()
        try:
            if DATABASE_URL:
                cur.execute("SELECT library_data FROM user_music_library WHERE net_id = %s", (net_id,))
            else:
                cur.execute("SELECT library_data FROM user_music_library WHERE net_id = ?", (net_id,))
            row = cur.fetchone()
            if row and row[0]:
                return jsonify({'success': True, 'library': json.loads(row[0])})
            return jsonify({'success': True, 'library': {'playlists': [], 'recently_played': [], 'search_history': [], 'favorites': []}})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
        finally:
            cur.close()
            conn.close()
            
    elif request.method == 'POST':
        data = request.json or {}
        net_id = clean_net_id(data.get('net_id', ''))
        library_data = data.get('library', {})
        if not net_id:
            return jsonify({'success': False, 'error': 'net_id required'}), 400
            
        lib_json = json.dumps(library_data)
        conn = get_db()
        cur = conn.cursor()
        try:
            if DATABASE_URL:
                cur.execute("""
                    INSERT INTO user_music_library (net_id, library_data, updated_at)
                    VALUES (%s, %s, NOW())
                    ON CONFLICT (net_id) DO UPDATE SET library_data = EXCLUDED.library_data, updated_at = NOW()
                """, (net_id, lib_json))
            else:
                cur.execute("""
                    INSERT INTO user_music_library (net_id, library_data, updated_at)
                    VALUES (?, ?, datetime('now'))
                    ON CONFLICT(net_id) DO UPDATE SET library_data = excluded.library_data, updated_at = datetime('now')
                """, (net_id, lib_json))
            conn.commit()
            return jsonify({'success': True})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
        finally:
            cur.close()
            conn.close()

# ================= INDIA-FIRST BROWSE, SEARCH ALL, ARTIST HERO & ALBUM API =================
_home_india_cache = {}
_explore_india_cache = {}
_search_all_cache = {}
_artist_detail_cache = {}
_album_detail_cache = {}

FEATURED_INDIA_ARTISTS = [
    {'id': '459320', 'name': 'Arijit Singh', 'subtitle': 'Artist · Bollywood', 'image': 'https://c.saavncdn.com/artists/Arijit_Singh_004_20241118063717_500x500.jpg'},
    {'id': '455663', 'name': 'Anirudh Ravichander', 'subtitle': 'Artist · Kollywood & Pan-India', 'image': 'https://c.saavncdn.com/artists/Anirudh_Ravichander_002_20240108090935_500x500.jpg'},
    {'id': '456323', 'name': 'Pritam', 'subtitle': 'Artist · Bollywood', 'image': 'https://c.saavncdn.com/artists/Pritam_Chakraborty_005_20200826133235_500x500.jpg'},
    {'id': '455130', 'name': 'Shreya Ghoshal', 'subtitle': 'Artist · Indian Playback', 'image': 'https://c.saavncdn.com/artists/Shreya_Ghoshal_007_20241101074144_500x500.jpg'},
    {'id': '455125', 'name': 'A.R. Rahman', 'subtitle': 'Artist · Maestro', 'image': 'https://c.saavncdn.com/artists/AR_Rahman_006_20240920073355_500x500.jpg'},
    {'id': '881158', 'name': 'Diljit Dosanjh', 'subtitle': 'Artist · Punjabi Pop', 'image': 'https://c.saavncdn.com/artists/Diljit_Dosanjh_006_20240909100939_500x500.jpg'},
    {'id': '702452', 'name': 'Karan Aujla', 'subtitle': 'Artist · Punjabi Hip-Hop', 'image': 'https://c.saavncdn.com/artists/Karan_Aujla_004_20240404103736_500x500.jpg'},
    {'id': '464932', 'name': 'Sachin-Jigar', 'subtitle': 'Artist · Bollywood Duo', 'image': 'https://c.saavncdn.com/artists/Sachin_Jigar_003_20251222093820_500x500.jpg'},
    {'id': '1647093', 'name': 'Anuv Jain', 'subtitle': 'Artist · Indian Indie', 'image': 'https://c.saavncdn.com/artists/Anuv_Jain_003_20240920110620_500x500.jpg'},
    {'id': '455782', 'name': 'Sid Sriram', 'subtitle': 'Artist · South Soul', 'image': 'https://c.saavncdn.com/artists/Sid_Sriram_005_20240425180600_500x500.jpg'},
]

INDIA_CURATED_STATIONS = [
    {'id': '1134543272', 'title': 'Bollywood Hitlist', 'subtitle': 'India Top 50 · Hindi', 'cover_url': 'https://c.saavncdn.com/artists/Arijit_Singh_004_20241118063717_500x500.jpg', 'tag': 'HINDI', 'query': 'latest bollywood hits'},
    {'id': '1134548194', 'title': 'India Superhits Top 50', 'subtitle': 'All-India Trending Now', 'cover_url': 'https://c.saavncdn.com/artists/Sachin_Jigar_003_20251222093820_500x500.jpg', 'tag': 'TOP 50', 'query': 'india superhits'},
    {'id': '107605145', 'title': 'Indian Indie & Chill', 'subtitle': 'Anuv Jain, Prateek Kuhad, Mitraz', 'cover_url': 'https://c.saavncdn.com/artists/Anuv_Jain_003_20240920110620_500x500.jpg', 'tag': 'INDIE', 'query': 'anuv jain hindi indie'},
    {'id': '158221835', 'title': 'Tollywood Hot Hits', 'subtitle': 'Telugu Chartbusters', 'cover_url': 'https://c.saavncdn.com/artists/Sid_Sriram_005_20240425180600_500x500.jpg', 'tag': 'TELUGU', 'query': 'telugu latest hits thaman'},
    {'id': '804291326', 'title': 'Kollywood Club Hits', 'subtitle': 'Anirudh & Tamil Anthems', 'cover_url': 'https://c.saavncdn.com/artists/Anirudh_Ravichander_002_20240108090935_500x500.jpg', 'tag': 'TAMIL', 'query': 'anirudh tamil superhits'},
    {'id': '902306817', 'title': 'Punjabi 101 · Desi Bass', 'subtitle': 'Diljit, Karan Aujla, Shubh', 'cover_url': 'https://c.saavncdn.com/artists/Karan_Aujla_004_20240404103736_500x500.jpg', 'tag': 'PUNJABI', 'query': 'karan aujla diljit dosanjh'},
]

INDIA_MOOD_TILES = [
    {'id': 'hindi_hits', 'title': 'Bollywood', 'subtitle': 'Hindi Superhits & Romance', 'color': '#C94B4B', 'query': 'latest bollywood romantic hits 2025', 'pid': '1134543272'},
    {'id': 'telugu_hits', 'title': 'Tollywood', 'subtitle': 'Telugu Mass & Melodies', 'color': '#D47B2B', 'query': 'telugu superhit songs', 'pid': '158221835'},
    {'id': 'tamil_hits', 'title': 'Kollywood', 'subtitle': 'Anirudh, Rahman & Ilaiyaraaja', 'color': '#7A4BC9', 'query': 'anirudh tamil hits', 'pid': '804291326'},
    {'id': 'punjabi_hits', 'title': 'Punjabi & Desi Pop', 'subtitle': 'Diljit, Karan Aujla, AP Dhillon', 'color': '#2B9367', 'query': 'karan aujla punjabi hits', 'pid': '902306817'},
    {'id': 'indian_indie', 'title': 'Indie India', 'subtitle': 'Anuv Jain, Mitraz, When Chai Met Toast', 'color': '#2A7CA3', 'query': 'anuv jain mitraz indie', 'pid': '107605145'},
    {'id': 'desi_hiphop', 'title': 'Desi Hip-Hop', 'subtitle': 'Divine, Krsna, Seedhe Maut, Raftaar', 'color': '#4F55C9', 'query': 'divine seedhe maut krsna', 'pid': ''},
    {'id': 'sufi_soul', 'title': 'Sufi & Ghazals', 'subtitle': 'Nusrat, Rahat Fateh, AR Rahman', 'color': '#8C5E3C', 'query': 'sufi bollywood a r rahman', 'pid': ''},
    {'id': 'lofi_india', 'title': 'Indian Lo-Fi & Study', 'subtitle': 'Midnight Hostel Focus Beats', 'color': '#46617A', 'query': 'hindi lofi chill beats', 'pid': ''},
]

def _saavn_image(url):
    if not url:
        return ''
    return str(url).replace('150x150.jpg', '500x500.jpg').replace('50x50.jpg', '500x500.jpg').replace('http://', 'https://')

def _build_india_home_payload():
    now = time.time()
    cache_key = "home_in_"
    if cache_key in _home_india_cache and now - _home_india_cache[cache_key]['time'] < 900:
        return _home_india_cache[cache_key]['data']
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        f_top = ex.submit(fetch_jiosaavn_playlist_tracks, '1134543272', 24)
        f_all_in = ex.submit(fetch_jiosaavn_playlist_tracks, '1134548194', 20)
        f_indie = ex.submit(fetch_jiosaavn_playlist_tracks, '107605145', 16)
        f_telugu = ex.submit(fetch_artist_catalog_tracks, 'telugu latest superhit', 14)
        f_tamil = ex.submit(fetch_artist_catalog_tracks, 'anirudh tamil hits', 14)
        f_punjabi = ex.submit(fetch_jiosaavn_playlist_tracks, '902306817', 16)
        f_romantic = ex.submit(fetch_artist_catalog_tracks, 'arijit singh romantic hindi hits', 14)
        f_evergreen = ex.submit(fetch_artist_catalog_tracks, 'bollywood evergreen hits pritam kk', 14)

        def _safe_res(fut, default=None):
            try:
                val = fut.result(timeout=6)
                return val if val is not None else ([] if default is None else default)
            except Exception:
                return [] if default is None else default

        top_india = _safe_res(f_top)
        all_india = _safe_res(f_all_in)
        indie_tracks = _safe_res(f_indie)
        telugu_tracks = _safe_res(f_telugu)
        tamil_tracks = _safe_res(f_tamil)
        punjabi_tracks = _safe_res(f_punjabi)
        romantic_tracks = _safe_res(f_romantic)
        evergreen_tracks = _safe_res(f_evergreen)

    used_covs = set()
    def _unique_cover(lst, fallback):
        for t in lst:
            u = t.get('cover_url')
            if u and u not in used_covs:
                used_covs.add(u)
                return u
        for t in lst:
            if t.get('cover_url'):
                return t['cover_url']
        return fallback

    stations = []
    station_covers = {
        '1134543272': _unique_cover(top_india, INDIA_CURATED_STATIONS[0]['cover_url']),
        '1134548194': _unique_cover(all_india, INDIA_CURATED_STATIONS[1]['cover_url']),
        '107605145': _unique_cover(indie_tracks, INDIA_CURATED_STATIONS[2]['cover_url']),
        '158221835': _unique_cover(telugu_tracks, INDIA_CURATED_STATIONS[3]['cover_url']),
        '804291326': _unique_cover(tamil_tracks, INDIA_CURATED_STATIONS[4]['cover_url']),
        '902306817': _unique_cover(punjabi_tracks, INDIA_CURATED_STATIONS[5]['cover_url']),
    }
    for st in INDIA_CURATED_STATIONS:
        st_copy = dict(st)
        st_copy['cover_url'] = station_covers.get(st['id'], st['cover_url'])
        stations.append(st_copy)

    payload = {
        'success': True,
        'country': 'IN',
        'topSongs': top_india or all_india,
        'newDrops': all_india[:16] if all_india else top_india[:16],
        'shelves': [
            {'id': 'indie_in', 'title': 'Indian Indie & Midnight Chill', 'layout': 'square', 'tracks': indie_tracks[:12]},
            {'id': 'romantic_in', 'title': 'Bollywood Romantic Moments', 'layout': 'square', 'tracks': romantic_tracks[:12]},
            {'id': 'south_telugu', 'title': 'Tollywood Hot Hits · Telugu', 'layout': 'square', 'tracks': telugu_tracks[:12]},
            {'id': 'south_tamil', 'title': 'Kollywood Anthems · Tamil', 'layout': 'square', 'tracks': tamil_tracks[:12]},
            {'id': 'punjabi_in', 'title': 'Punjabi & Desi Hip-Hop', 'layout': 'square', 'tracks': punjabi_tracks[:12]},
            {'id': 'evergreen_in', 'title': 'Bollywood Forever & Retro Gems', 'layout': 'square', 'tracks': evergreen_tracks[:12]},
        ],
        'stations': stations,
        'artists': FEATURED_INDIA_ARTISTS,
        'moods': INDIA_MOOD_TILES
    }
    _home_india_cache[cache_key] = {'time': time.time(), 'data': payload}
    return payload

@app.route('/api/music/home_india', methods=['GET'])
def get_music_home_india():
    now = time.time()
    seed_artists = (request.args.get('seed_artists') or '').strip()
    refresh = request.args.get('refresh') == '1'
    cache_key = f"home_in_{seed_artists[:40]}"
    if not refresh and cache_key in _home_india_cache and now - _home_india_cache[cache_key]['time'] < 900:
        return jsonify(_home_india_cache[cache_key]['data'])

    try:
        payload = _build_india_home_payload()
        _home_india_cache[cache_key] = {'time': time.time(), 'data': payload}
        return jsonify(payload)
    except Exception as e:
        print(f"home_india error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/music/explore_india', methods=['GET'])
def get_music_explore_india():
    now = time.time()
    if 'data' in _explore_india_cache and now - _explore_india_cache['time'] < 1200:
        return jsonify(_explore_india_cache['data'])
    try:
        hdrs = {'User-Agent': 'Mozilla/5.0'}
        def _fetch_albums_india():
            out = []
            for q in ['latest hindi albums 2025', 'telugu new movie songs', 'tamil new hits anirudh']:
                try:
                    u = f"https://www.jiosaavn.com/api.php?__call=search.getAlbumResults&_format=json&_marker=0&cc=in&p=1&n=8&q={urllib.parse.quote(q)}"
                    r = requests.get(u, headers=hdrs, timeout=4).json()
                    for al in r.get('results', []):
                        aid = str(al.get('id') or al.get('albumid') or '')
                        if not aid:
                            continue
                        out.append({
                            'kind': 'album',
                            'id': aid,
                            'title': clean_saavn_text(al.get('title') or al.get('name')),
                            'subtitle': clean_saavn_text(al.get('music') or al.get('primary_artists') or 'Album'),
                            'year': str(al.get('year') or ''),
                            'cover_url': _saavn_image(al.get('image'))
                        })
                except Exception:
                    pass
            seen = set()
            uniq = []
            for a in out:
                if a['id'] not in seen:
                    seen.add(a['id'])
                    uniq.append(a)
            return uniq[:16]

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            f_chart = ex.submit(fetch_jiosaavn_playlist_tracks, '1134548194', 25)
            f_bolly = ex.submit(fetch_jiosaavn_playlist_tracks, '1134543272', 20)
            f_albums = ex.submit(_fetch_albums_india)
            def _safe_ex(fut):
                try:
                    return fut.result(timeout=6) or []
                except Exception:
                    return []
            charts = _safe_ex(f_chart)
            bolly = _safe_ex(f_bolly)
            albums = _safe_ex(f_albums)

        payload = {
            'success': True,
            'country': 'IN',
            'charts': charts,
            'trendingHindi': bolly,
            'newAlbums': albums,
            'stations': INDIA_CURATED_STATIONS,
            'moods': INDIA_MOOD_TILES,
            'artists': FEATURED_INDIA_ARTISTS
        }
        _explore_india_cache['time'] = now
        _explore_india_cache['data'] = payload
        return jsonify(payload)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/music/search_all', methods=['GET'])
def search_music_all():
    query = (request.args.get('q') or '').strip()
    if not query:
        return jsonify({'success': False, 'error': 'Query q required'})
    now = time.time()
    ck = query.lower()
    if ck in _search_all_cache and now - _search_all_cache[ck]['time'] < 1800:
        return jsonify(_search_all_cache[ck]['data'])

    hdrs = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}

    def _songs():
        try:
            u = f"https://www.jiosaavn.com/api.php?__call=search.getResults&_format=json&_marker=0&cc=in&p=1&n=20&q={urllib.parse.quote(query)}"
            r = requests.get(u, headers=hdrs, timeout=5).json()
            return [_parse_saavn_item(it) for it in r.get('results', []) if it.get('id')]
        except Exception:
            return []

    def _albums():
        try:
            u = f"https://www.jiosaavn.com/api.php?__call=search.getAlbumResults&_format=json&_marker=0&cc=in&p=1&n=10&q={urllib.parse.quote(query)}"
            r = requests.get(u, headers=hdrs, timeout=5).json()
            out = []
            for al in r.get('results', []):
                aid = str(al.get('id') or al.get('albumid') or '')
                if not aid:
                    continue
                out.append({
                    'kind': 'album',
                    'id': aid,
                    'title': clean_saavn_text(al.get('title') or al.get('name')),
                    'artist': clean_saavn_text(al.get('music') or al.get('primary_artists') or ''),
                    'subtitle': f"Album · {al.get('year')}" if al.get('year') else 'Album',
                    'year': str(al.get('year') or ''),
                    'cover_url': _saavn_image(al.get('image'))
                })
            return out
        except Exception:
            return []

    def _artists():
        try:
            u = f"https://www.jiosaavn.com/api.php?__call=search.getArtistResults&_format=json&_marker=0&cc=in&p=1&n=10&q={urllib.parse.quote(query)}"
            r = requests.get(u, headers=hdrs, timeout=5).json()
            out = []
            for ar in r.get('results', []):
                aid = str(ar.get('id') or '')
                name = clean_saavn_text(ar.get('name') or ar.get('title'))
                if not name:
                    continue
                img_url = _saavn_image(ar.get('image'))
                if 'default' in img_url.lower():
                    img_url = ''
                out.append({
                    'kind': 'artist',
                    'id': aid or name,
                    'name': name,
                    'title': name,
                    'subtitle': 'Artist',
                    'image': img_url,
                    'cover_url': img_url
                })
            out.sort(key=lambda x: 0 if x['image'] else 1)
            return out
        except Exception:
            return []

    def _playlists():
        try:
            u = f"https://www.jiosaavn.com/api.php?__call=search.getPlaylistResults&_format=json&_marker=0&cc=in&p=1&n=8&q={urllib.parse.quote(query)}"
            r = requests.get(u, headers=hdrs, timeout=5).json()
            out = []
            for pl in r.get('results', []):
                pid = str(pl.get('listid') or pl.get('id') or '')
                if not pid:
                    continue
                out.append({
                    'kind': 'playlist',
                    'id': pid,
                    'title': clean_saavn_text(pl.get('listname') or pl.get('title')),
                    'subtitle': clean_saavn_text(pl.get('subtitle') or 'Playlist'),
                    'cover_url': _saavn_image(pl.get('image'))
                })
            return out
        except Exception:
            return []

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            fs = ex.submit(_songs)
            fa = ex.submit(_albums)
            far = ex.submit(_artists)
            fpl = ex.submit(_playlists)
            songs = fs.result(timeout=6)
            albums = fa.result(timeout=6)
            artists = far.result(timeout=6)
            playlists = fpl.result(timeout=6)

        top = []
        if artists:
            top.append({**artists[0], 'badge': 'Artist'})
        if songs:
            top.append({**songs[0], 'kind': 'song', 'badge': 'Song'})
        if albums:
            top.append({**albums[0], 'badge': 'Album'})
        if len(songs) > 1 and len(top) < 6:
            for s in songs[1:4]:
                top.append({**s, 'kind': 'song'})

        payload = {
            'success': True,
            'query': query,
            'top': top[:6],
            'songs': songs,
            'albums': albums,
            'artists': artists,
            'playlists': playlists,
            'results': songs
        }
        _search_all_cache[ck] = {'time': now, 'data': payload}
        return jsonify(payload)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/music/artist', methods=['GET'])
def get_music_artist():
    artist_id = (request.args.get('id') or '').strip()
    artist_name = (request.args.get('name') or '').strip()
    if not artist_id and not artist_name:
        return jsonify({'success': False, 'error': 'id or name required'}), 400
    now = time.time()
    ck = f"{artist_id}::{artist_name.lower()}"
    if ck in _artist_detail_cache and now - _artist_detail_cache[ck]['time'] < 1800:
        return jsonify(_artist_detail_cache[ck]['data'])

    hdrs = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
    name_out = artist_name
    image_out = ''
    top_songs = []
    albums = []
    singles = []
    similar = []
    is_verified = True

    try:
        # Step 1: If only name is known or id looks non-numeric, resolve artistId via JioSaavn search
        if (not artist_id or not artist_id.isdigit()) and artist_name:
            try:
                su = f"https://www.jiosaavn.com/api.php?__call=search.getArtistResults&_format=json&_marker=0&cc=in&p=1&n=3&q={urllib.parse.quote(artist_name)}"
                sr = requests.get(su, headers=hdrs, timeout=4).json()
                ares = sr.get('results', [])
                if ares:
                    artist_id = str(ares[0].get('id') or '')
                    name_out = clean_saavn_text(ares[0].get('name')) or name_out
                    image_out = _saavn_image(ares[0].get('image'))
            except Exception:
                pass

        # Step 2: Fetch full JioSaavn artist page details when artist_id is available
        if artist_id and artist_id.isdigit():
            try:
                au = f"https://www.jiosaavn.com/api.php?__call=artist.getArtistPageDetails&_format=json&_marker=0&cc=in&artistId={artist_id}&n_song=30&n_album=20"
                ar = requests.get(au, headers=hdrs, timeout=6).json()
                name_out = clean_saavn_text(ar.get('name')) or name_out
                image_out = _saavn_image(ar.get('image')) or image_out
                is_verified = bool(ar.get('isVerified', True))
                raw_songs = (ar.get('topSongs') or {}).get('songs') if isinstance(ar.get('topSongs'), dict) else (ar.get('topSongs') or [])
                if isinstance(raw_songs, list):
                    top_songs = [_parse_saavn_item(it) for it in raw_songs if it.get('id')]
                raw_albums = (ar.get('topAlbums') or {}).get('albums') if isinstance(ar.get('topAlbums'), dict) else (ar.get('topAlbums') or [])
                if isinstance(raw_albums, list):
                    for al in raw_albums:
                        aid = str(al.get('albumid') or al.get('id') or '')
                        if not aid:
                            continue
                        obj = {
                            'kind': 'album',
                            'id': aid,
                            'title': clean_saavn_text(al.get('title') or al.get('name')),
                            'subtitle': f"Album · {al.get('year')}" if al.get('year') else 'Album',
                            'year': str(al.get('year') or ''),
                            'cover_url': _saavn_image(al.get('image'))
                        }
                        if str(al.get('song_count') or '') == '1':
                            obj['subtitle'] = f"Single · {al.get('year')}" if al.get('year') else 'Single'
                            singles.append(obj)
                        else:
                            albums.append(obj)
                raw_sim = ar.get('similarArtists') or []
                if isinstance(raw_sim, list):
                    for sa in raw_sim[:10]:
                        similar.append({
                            'kind': 'artist',
                            'id': str(sa.get('id') or sa.get('name') or ''),
                            'name': clean_saavn_text(sa.get('name')),
                            'subtitle': 'Artist',
                            'image': _saavn_image(sa.get('image_url') or sa.get('image'))
                        })
            except Exception:
                pass

        # Step 3: Fallback track search if top_songs empty
        if not top_songs and (name_out or artist_id):
            q_name = name_out or artist_id
            top_songs = fetch_artist_catalog_tracks(q_name, 16)
            if not image_out and top_songs:
                image_out = top_songs[0].get('cover_url', '')

        # Build Latest Release card matching the reference screenshot ("Single · YYYY" + cover + subtitle)
        latest_release = None
        if top_songs:
            newest = sorted(top_songs, key=lambda x: str(x.get('year') or '0'), reverse=True)[0]
            latest_release = {
                'id': newest.get('album_id') or newest.get('id'),
                'track': newest,
                'title': newest.get('title'),
                'eyebrow': f"Single · {newest.get('year')}" if newest.get('year') else 'Latest Release',
                'subtitle': f"Recent Single · {newest.get('artist') or name_out}",
                'cover_url': newest.get('cover_url') or image_out,
                'is_album': bool(newest.get('album_id'))
            }
        elif singles or albums:
            rel = (singles + albums)[0]
            latest_release = {
                'id': rel['id'],
                'title': rel['title'],
                'eyebrow': rel['subtitle'],
                'subtitle': name_out,
                'cover_url': rel['cover_url'],
                'is_album': True
            }

        payload = {
            'success': True,
            'artist': {
                'id': artist_id or name_out,
                'name': name_out or 'Artist',
                'subtitle': 'Artist',
                'verified': is_verified,
                'image': image_out,
                'latestRelease': latest_release,
                'topSongs': top_songs[:20],
                'albums': albums[:14],
                'singles': singles[:14],
                'similarArtists': similar[:10]
            }
        }
        _artist_detail_cache[ck] = {'time': now, 'data': payload}
        return jsonify(payload)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/music/album', methods=['GET'])
def get_music_album():
    album_id = (request.args.get('id') or '').strip()
    title_hint = (request.args.get('title') or '').strip()
    if not album_id and not title_hint:
        return jsonify({'success': False, 'error': 'id required'}), 400
    now = time.time()
    ck = f"{album_id}::{title_hint.lower()}"
    if ck in _album_detail_cache and now - _album_detail_cache[ck]['time'] < 1800:
        return jsonify(_album_detail_cache[ck]['data'])

    hdrs = {'User-Agent': 'Mozilla/5.0'}
    try:
        data = {}
        if album_id and album_id.isdigit():
            u = f"https://www.jiosaavn.com/api.php?__call=content.getAlbumDetails&_format=json&_marker=0&cc=in&albumid={album_id}"
            data = requests.get(u, headers=hdrs, timeout=6).json()
        raw_songs = data.get('songs') or []
        tracks = [_parse_saavn_item(it) for it in raw_songs if it.get('id')]
        if not tracks and title_hint:
            tracks = fetch_artist_catalog_tracks(title_hint, 12)
        total_sec = sum(t.get('duration', 0) for t in tracks)
        mins = total_sec // 60
        cover = _saavn_image(data.get('image')) or (tracks[0]['cover_url'] if tracks else '')
        year = str(data.get('year') or (tracks[0].get('year') if tracks else ''))
        payload = {
            'success': True,
            'album': {
                'id': album_id or (tracks[0]['album_id'] if tracks else title_hint),
                'title': clean_saavn_text(data.get('title') or data.get('name')) or title_hint or 'Album',
                'artist': clean_saavn_text(data.get('primary_artists') or data.get('music')) or (tracks[0]['artist'] if tracks else ''),
                'artist_id': str((data.get('primary_artists_id') or '').split(',')[0].strip()) or (tracks[0].get('artist_id', '') if tracks else ''),
                'subtitle': f"Album · {year}" if year else 'Album',
                'meta': f"{len(tracks)} song{'s' if len(tracks)!=1 else ''}" + (f" · {mins} min" if mins > 0 else ''),
                'year': year,
                'cover_url': cover,
                'tracks': tracks
            }
        }
        _album_detail_cache[ck] = {'time': now, 'data': payload}
        return jsonify(payload)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# Automatic background video matcher for all streaming & online music
_video_match_cache = {}

@app.route('/api/music/video_match', methods=['GET'])
def get_video_match():
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify({'success': False, 'error': 'Query parameter q required'})
    
    cache_key = query.lower()
    now = time.time()
    if cache_key in _video_match_cache:
        cached = _video_match_cache[cache_key]
        if now - cached['timestamp'] < 86400: # 24 hr cache
            return jsonify({'success': True, 'video_id': cached['video_id'], 'candidates': cached.get('candidates', [cached['video_id']]), 'cached': True})
            
    # Search YouTube for official music video / lyrical canvas and check embeddability via oEmbed
    clean_q = re.sub(r'\(.*?\)|\[.*?\]', '', query).strip()
    search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(clean_q + ' official music video')}"
    unique_vids = []
    try:
        req = urllib.request.Request(search_url, headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36',
            'Accept-Language': 'en-IN,en;q=0.9'
        })
        with urllib.request.urlopen(req, timeout=5) as res:
            html_text = res.read().decode('utf-8', errors='replace')
            shorts_ids = set(re.findall(r'/shorts/([a-zA-Z0-9_-]{11})', html_text))
            vids = re.findall(r'"videoRenderer":\{"videoId":"([a-zA-Z0-9_-]{11})"', html_text)
            if not vids:
                vids = re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', html_text)
            if not vids:
                vids = re.findall(r'/watch\?v=([a-zA-Z0-9_-]{11})', html_text)
            non_shorts = [v for v in vids if v not in shorts_ids]
            unique_vids = list(dict.fromkeys(non_shorts or vids))[:6]
    except Exception:
        unique_vids = []

    if not unique_vids:
        try:
            ytm_payload = {
                'context': {'client': {'clientName': 'WEB_REMIX', 'clientVersion': '1.20260401.01.00', 'gl': 'IN', 'hl': 'en'}},
                'query': clean_q,
                'params': 'EgWKAQIQAWoKEAkQChAFEAMQBA%3D%3D',
            }
            ytm_res = _BC_HTTP.post(
                'https://music.youtube.com/youtubei/v1/search?prettyPrint=false',
                json=ytm_payload,
                headers={'Origin': 'https://music.youtube.com', 'Referer': 'https://music.youtube.com/'},
                timeout=6,
            )
            if ytm_res.ok:
                ytm_vids = re.findall(r'"videoId"\s*:\s*"([a-zA-Z0-9_-]{11})"', ytm_res.text)
                unique_vids = list(dict.fromkeys(ytm_vids))[:5]
        except Exception:
            pass

    if not unique_vids:
        return jsonify({'success': False, 'error': 'No video found'})

    try:
        embeddable = []
        def _probe_oembed(cid):
            try:
                oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={cid}&format=json"
                with urllib.request.urlopen(urllib.request.Request(oembed_url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=2.0) as o_res:
                    if o_res.status == 200:
                        return cid
            except Exception:
                return None
            return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as oex:
            futs = [oex.submit(_probe_oembed, c) for c in unique_vids[:5]]
            for f in futs:
                res_id = f.result()
                if res_id:
                    embeddable.append(res_id)

        final_candidates = embeddable + [v for v in unique_vids if v not in embeddable]
        vid = final_candidates[0]
        _video_match_cache[cache_key] = {'timestamp': now, 'video_id': vid, 'candidates': final_candidates[:5]}
        return jsonify({'success': True, 'video_id': vid, 'candidates': final_candidates[:5]})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/ai/chat', methods=['POST'])
def ai_chat():
    data = request.json
    user_msg = data.get('prompt', '')
    attendance = data.get('attendance', '[]')
    timetable = data.get('timetable', '{}')
    file_base64 = data.get('file_base64', None)
    mime_type = data.get('mime_type', None)
    if not user_msg and not file_base64: return jsonify({'success': False, 'error': 'Empty prompt'})
    
    sys_prompt = f"""You are SRM Hub AI, a friendly and helpful AI assistant for SRM University students built by Balaga Lalit Kishore. ONLY mention his social media (Instagram: @lalit._.kishore, LinkedIn: balagalalitkishore) IF explicitly asked.
You have access to the user's real-time academic data:
Attendance Data: {attendance}
Timetable Data: {timetable}

Features you support:
1. Bunk Strategy: If they ask about bunking or attendance, analyze their data. 75% is the strict minimum requirement. Calculate exactly how many classes they can afford to miss, and look at their timetable to advise them on which specific classes to skip today/tomorrow based on their margin.
2. Assignment Solver: If they ask you to solve an assignment, provide a highly accurate, well-formatted answer. If it requires images, you can use markdown `![image](url)` syntax if you have a source, or just provide the text. If they provided an image or PDF, analyze it accurately.
3. General Chat: Answer study questions, PYQs, coding doubts, and casual questions.

Be friendly, concise, and smart. DO NOT output the raw JSON data to the user, just use it to give intelligent, personalized advice.
User: {user_msg}"""
    
    reply = call_gemini(sys_prompt, file_base64, mime_type)
    if reply and not reply.startswith("Sorry, I could not generate a response"):
        return jsonify({'success': True, 'reply': reply})
    return jsonify({'success': False, 'error': reply or 'AI failed to respond.'})

@app.route('/api/ai/predict', methods=['POST'])
def ai_predict():
    data = request.json
    cgpa = data.get('cgpa', '')
    skills = data.get('skills', '')
    projects = data.get('projects', '')
    prompt = f"Act as a friendly Placement Predictor for SRM University students. Given CGPA: {cgpa}, Skills: {skills}, Projects: {projects}. Briefly list 3 target tech companies they are eligible for, and give a 6-month strict roadmap to secure a Super Dream offer. Keep it very concise."
    reply = call_gemini(prompt)
    if reply and not reply.startswith("Sorry, I could not generate a response"):
        return jsonify({'success': True, 'reply': reply})
    return jsonify({'success': False, 'error': reply or 'AI failed to predict.'})

# --- CHAT & SPOTTED ENDPOINTS ---

@app.route('/api/chat/<path:section>', methods=['GET'])
def get_chat(section):
    from urllib.parse import unquote
    section = unquote(section).strip()
    conn = get_db()
    
    # Fetch max 100 recent messages ordered strictly by id (most reliable across timezones)
    if DATABASE_URL:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SELECT * FROM (SELECT * FROM class_chats WHERE UPPER(TRIM(section)) = UPPER(TRIM(%s)) ORDER BY id DESC LIMIT 100) sub ORDER BY id ASC", (section,))
    else:
        cur = conn.cursor()
        cur.execute("SELECT * FROM (SELECT * FROM class_chats WHERE UPPER(TRIM(section)) = UPPER(TRIM(?)) ORDER BY id DESC LIMIT 100) sub ORDER BY id ASC", (section,))
    rows = cur.fetchall()
    items = [dict(row) for row in rows]
    cur.close()
    conn.close()
    
    items = strip_base64_images(items, 'class_chats')
    return jsonify(items)

@app.route('/api/chat/<path:section>', methods=['POST'])
def post_chat(section):
    from urllib.parse import unquote
    section = unquote(section).strip()
    data = request.json or {}
    sender_name = (data.get('sender_name') or 'Anonymous').strip()
    sender_net_id = (data.get('sender_net_id') or '').lower().strip()
    message = (data.get('message') or '').strip()
    image_url = data.get('image_url') or ''
    audio_url = data.get('audio_url') or ''
    now = datetime.now().isoformat()
    
    if not message and not image_url and not audio_url:
        return jsonify({'success': False, 'error': 'Empty message'}), 400
        
    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("INSERT INTO class_chats (section, sender_name, sender_net_id, message, image_url, audio_url, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (section, sender_name, sender_net_id, message, image_url, audio_url, now))
            # Auto-trim to 200 messages per section to prevent DB bloat
            cur.execute("DELETE FROM class_chats WHERE UPPER(TRIM(section)) = UPPER(TRIM(%s)) AND id NOT IN (SELECT id FROM class_chats WHERE UPPER(TRIM(section)) = UPPER(TRIM(%s)) ORDER BY id DESC LIMIT 200)", (section, section))
        else:
            cur.execute("INSERT INTO class_chats (section, sender_name, sender_net_id, message, image_url, audio_url, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (section, sender_name, sender_net_id, message, image_url, audio_url, now))
            cur.execute("DELETE FROM class_chats WHERE UPPER(TRIM(section)) = UPPER(TRIM(?)) AND id NOT IN (SELECT id FROM class_chats WHERE UPPER(TRIM(section)) = UPPER(TRIM(?)) ORDER BY id DESC LIMIT 200)", (section, section))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

@app.route('/api/chat/delete/<int:msg_id>', methods=['POST'])
def delete_chat(msg_id):
    data = request.json or {}
    net_id = (data.get('net_id') or '').strip().lower()
    mode = data.get('mode', 'me') # 'me' or 'everyone'
    sender_name_client = (data.get('sender_name') or '').strip().lower()
    
    if not net_id:
        return jsonify({'success': False, 'error': 'Authentication required'}), 401

    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT sender_net_id, deleted_by, sender_name FROM class_chats WHERE id = %s", (msg_id,))
        else:
            cur.execute("SELECT sender_net_id, deleted_by, sender_name FROM class_chats WHERE id = ?", (msg_id,))
            
        row = cur.fetchone()
        if not row: return jsonify({'success': False, 'error': 'Message not found'}), 404
        
        sender = row[0] or ""
        deleted_by_list = row[1] or ""
        sender_name_db = (row[2] or "").strip().lower() if len(row) > 2 else ""
        
        if mode == 'everyone':
            sender_clean = clean_net_id(sender)
            net_clean = clean_net_id(net_id)
            is_owner = False
            if sender_clean and net_clean and sender_clean == net_clean:
                is_owner = True
            elif not sender_clean and sender_name_client and sender_name_db and sender_name_client == sender_name_db and sender_name_db != 'anonymous':
                is_owner = True
                
            if not is_owner:
                return jsonify({'success': False, 'error': 'Cannot delete others message for everyone'}), 403
            if DATABASE_URL:
                cur.execute("UPDATE class_chats SET deleted_for_all = 1, message = 'This message was deleted', image_url = '', audio_url = '' WHERE id = %s", (msg_id,))
            else:
                cur.execute("UPDATE class_chats SET deleted_for_all = 1, message = 'This message was deleted', image_url = '', audio_url = '' WHERE id = ?", (msg_id,))
        else:
            clean_list = [clean_net_id(x) for x in deleted_by_list.split(',') if clean_net_id(x)]
            net_clean = clean_net_id(net_id)
            if net_clean and net_clean not in clean_list:
                clean_list.append(net_clean)
            new_deleted = ",".join(clean_list)
            if DATABASE_URL:
                cur.execute("UPDATE class_chats SET deleted_by = %s WHERE id = %s", (new_deleted, msg_id))
            else:
                cur.execute("UPDATE class_chats SET deleted_by = ? WHERE id = ?", (new_deleted, msg_id))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

@app.route('/api/chat/react', methods=['POST'])
def react_chat():
    data = request.json or {}
    msg_id = data.get('msg_id')
    emoji = (data.get('emoji') or '').strip()
    net_id = (data.get('net_id') or '').strip().lower()
    
    if not msg_id or not emoji or not net_id:
        return jsonify({'success': False, 'error': 'Missing required fields'}), 400
        
    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT reactions FROM class_chats WHERE id = %s", (msg_id,))
        else:
            cur.execute("SELECT reactions FROM class_chats WHERE id = ?", (msg_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Message not found'}), 404
            
        raw_rxn = row[0] if row else '{}'
        try:
            rxn_dict = json.loads(raw_rxn or '{}') if isinstance(raw_rxn, str) else (raw_rxn or {})
        except Exception:
            rxn_dict = {}
            
        # Toggle user's reaction
        user_list = rxn_dict.get(emoji, [])
        if net_id in user_list:
            user_list.remove(net_id)
            if not user_list:
                rxn_dict.pop(emoji, None)
            else:
                rxn_dict[emoji] = user_list
        else:
            user_list.append(net_id)
            rxn_dict[emoji] = user_list
            
        new_rxn_json = json.dumps(rxn_dict)
        if DATABASE_URL:
            cur.execute("UPDATE class_chats SET reactions = %s WHERE id = %s", (new_rxn_json, msg_id))
        else:
            cur.execute("UPDATE class_chats SET reactions = ? WHERE id = ?", (new_rxn_json, msg_id))
        conn.commit()
        
        summary = {em: len(users) for em, users in rxn_dict.items() if len(users) > 0}
        user_reacted = [em for em, users in rxn_dict.items() if net_id in users]
        return jsonify({'success': True, 'reactions': summary, 'user_reactions': user_reacted})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()

# ================= WEB PUSH & BACKGROUND NOTIFICATIONS =================
VAPID_PUBLIC_KEY = 'BI-wl2ct6f3ui3cR32jm6k31-2h1g7sFIFfBHVOUqJ5hk3imXZRCtDaopDaVgW-W3XVeXvhkbGjM6MpHnjDxq-8'
VAPID_PRIVATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'vapid_private.pem')
VAPID_PRIVATE_PEM = """-----BEGIN PRIVATE KEY-----
MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQg0FwtEDl9lX4zpSba
cxLBD0e3gh20NRrx/6NsreZxFdmhRANCAASPsJdnLen97ot3Ed9o5upN9ftodYO7
BSBXwR1TlKieYZN4pl2UQrQ2qKQ2lYFvlt11Xl74ZGxozOjKR54w8avv
-----END PRIVATE KEY-----
"""

def ensure_vapid_file():
    try:
        if not os.path.exists(VAPID_PRIVATE_FILE):
            with open(VAPID_PRIVATE_FILE, 'w') as f:
                f.write(VAPID_PRIVATE_PEM.strip() + '\n')
    except Exception as e:
        print(f"[VAPID] Notice: {e}")

ensure_vapid_file()

def send_web_push(sub_dict, payload_dict):
    """
    Sends a genuine Web Push notification to a browser/OS push endpoint.
    sub_dict: {'endpoint': ..., 'p256dh': ..., 'auth': ...}
    payload_dict: {'title': ..., 'body': ..., 'url': ..., 'tag': ...}
    """
    endpoint = sub_dict.get('endpoint')
    p256dh = sub_dict.get('p256dh')
    auth = sub_dict.get('auth')
    if not (endpoint and p256dh and auth):
        return False, "Missing endpoint or key"
    try:
        from pywebpush import webpush, WebPushException
        ensure_vapid_file()
        subscription_info = {
            "endpoint": endpoint,
            "keys": {
                "p256dh": p256dh,
                "auth": auth
            }
        }
        data_str = json.dumps(payload_dict)
        webpush(
            subscription_info=subscription_info,
            data=data_str,
            vapid_private_key=VAPID_PRIVATE_FILE,
            vapid_claims={"sub": "mailto:support@srmhub.com"},
            ttl=3600
        )
        return True, "Delivered"
    except Exception as e:
        status_code = getattr(getattr(e, 'response', None), 'status_code', None)
        # 404 or 410 means subscription expired or uninstalled by user
        if status_code in (404, 410):
            try:
                conn = get_db()
                cur = conn.cursor()
                if DATABASE_URL:
                    cur.execute("DELETE FROM push_subscriptions WHERE endpoint = %s", (endpoint,))
                else:
                    cur.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
                conn.commit()
                cur.close()
                conn.close()
            except Exception:
                pass
        return False, str(e)

@app.route('/api/push/vapid-public-key', methods=['GET'])
def get_vapid_public_key():
    return jsonify({'publicKey': VAPID_PUBLIC_KEY})

@app.route('/api/push/subscribe', methods=['POST'])
def push_subscribe():
    data = request.json or {}
    subscription = data.get('subscription') or {}
    net_id = (data.get('net_id') or '').strip().lower()
    endpoint = subscription.get('endpoint', '')
    keys = subscription.get('keys') or {}
    p256dh = keys.get('p256dh', '')
    auth = keys.get('auth', '')
    raw_tt = data.get('timetable')
    timetable_json = json.dumps(raw_tt) if raw_tt else '{}'
    now = datetime.now().isoformat()
    
    if not endpoint:
        return jsonify({'success': False, 'error': 'Endpoint required'}), 400
        
    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute('''
                INSERT INTO push_subscriptions (net_id, endpoint, p256dh, auth, timetable_json, created_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT(endpoint) DO UPDATE SET
                    net_id = EXCLUDED.net_id,
                    p256dh = EXCLUDED.p256dh,
                    auth = EXCLUDED.auth,
                    timetable_json = CASE WHEN EXCLUDED.timetable_json != '{}' THEN EXCLUDED.timetable_json ELSE push_subscriptions.timetable_json END,
                    created_at = EXCLUDED.created_at
            ''', (net_id, endpoint, p256dh, auth, timetable_json, now))
        else:
            cur.execute('''
                INSERT INTO push_subscriptions (net_id, endpoint, p256dh, auth, timetable_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(endpoint) DO UPDATE SET
                    net_id = excluded.net_id,
                    p256dh = excluded.p256dh,
                    auth = excluded.auth,
                    timetable_json = CASE WHEN excluded.timetable_json != '{}' THEN excluded.timetable_json ELSE push_subscriptions.timetable_json END,
                    created_at = excluded.created_at
            ''', (net_id, endpoint, p256dh, auth, timetable_json, now))
        conn.commit()
        return jsonify({'success': True, 'message': 'Subscribed successfully'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()

@app.route('/api/push/test', methods=['POST'])
def push_test():
    data = request.json or {}
    net_id = (data.get('net_id') or '').strip().lower()
    delay_seconds = int(data.get('delay_seconds') or data.get('delay') or 0)
    raw_sub = data.get('subscription')
    raw_tt = data.get('timetable')
    custom_title = data.get('title') or 'SRM Student Hub'
    custom_body = data.get('body') or 'Background notification delivered! Timetable & mess alerts active without opening the app.'
    custom_url = data.get('url') or '/'

    # Upsert subscription into DB if passed directly
    if raw_sub and isinstance(raw_sub, dict):
        endpoint = raw_sub.get('endpoint', '')
        keys = raw_sub.get('keys') or {}
        p256dh = keys.get('p256dh', '')
        auth = keys.get('auth', '')
        if endpoint and p256dh and auth:
            try:
                conn = get_db()
                cur = conn.cursor()
                now = datetime.now().isoformat()
                tt_json = json.dumps(raw_tt) if raw_tt else '{}'
                if DATABASE_URL:
                    cur.execute('''
                        INSERT INTO push_subscriptions (net_id, endpoint, p256dh, auth, timetable_json, created_at)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT(endpoint) DO UPDATE SET
                            net_id = EXCLUDED.net_id,
                            p256dh = EXCLUDED.p256dh,
                            auth = EXCLUDED.auth,
                            timetable_json = CASE WHEN EXCLUDED.timetable_json != '{}' THEN EXCLUDED.timetable_json ELSE push_subscriptions.timetable_json END,
                            created_at = EXCLUDED.created_at
                    ''', (net_id, endpoint, p256dh, auth, tt_json, now))
                else:
                    cur.execute('''
                        INSERT INTO push_subscriptions (net_id, endpoint, p256dh, auth, timetable_json, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(endpoint) DO UPDATE SET
                            net_id = excluded.net_id,
                            p256dh = excluded.p256dh,
                            auth = excluded.auth,
                            timetable_json = CASE WHEN excluded.timetable_json != '{}' THEN excluded.timetable_json ELSE push_subscriptions.timetable_json END,
                            created_at = excluded.created_at
                    ''', (net_id, endpoint, p256dh, auth, tt_json, now))
                conn.commit()
                cur.close()
                conn.close()
            except Exception as dbe:
                print(f"[PUSH TEST] Upsert notice: {dbe}")

    target_subs = []
    if raw_sub and isinstance(raw_sub, dict):
        ep = raw_sub.get('endpoint', '')
        keys = raw_sub.get('keys') or {}
        if ep and keys.get('p256dh') and keys.get('auth'):
            target_subs.append({'endpoint': ep, 'p256dh': keys['p256dh'], 'auth': keys['auth']})

    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            if net_id:
                cur.execute("SELECT endpoint, p256dh, auth FROM push_subscriptions WHERE net_id = %s ORDER BY id DESC LIMIT 5", (net_id,))
            else:
                cur.execute("SELECT endpoint, p256dh, auth FROM push_subscriptions ORDER BY id DESC LIMIT 5")
        else:
            if net_id:
                cur.execute("SELECT endpoint, p256dh, auth FROM push_subscriptions WHERE net_id = ? ORDER BY id DESC LIMIT 5", (net_id,))
            else:
                cur.execute("SELECT endpoint, p256dh, auth FROM push_subscriptions ORDER BY id DESC LIMIT 5")
        rows = cur.fetchall()
        for row in rows:
            if not any(s['endpoint'] == row[0] for s in target_subs):
                target_subs.append({'endpoint': row[0], 'p256dh': row[1], 'auth': row[2]})
    finally:
        cur.close()
        conn.close()

    payload = {
        'title': custom_title,
        'body': custom_body,
        'url': custom_url,
        'tag': 'srm-test-push-' + str(int(time.time())),
        'sound': '/audio/srm-notification.wav',
        'silent': False
    }

    if delay_seconds > 0:
        def _delayed_push_thread(subs, pl, delay):
            print(f"[PUSH TEST] Scheduled delayed Web Push: waiting {delay}s before delivery...")
            time.sleep(delay)
            for s in subs:
                ok, msg = send_web_push(s, pl)
                print(f"[PUSH TEST] Delayed push sent ({delay}s): ok={ok}, msg={msg}")

        threading.Thread(target=_delayed_push_thread, args=(target_subs, payload, delay_seconds), daemon=True).start()
        return jsonify({
            'success': True,
            'scheduled': True,
            'delay_seconds': delay_seconds,
            'subscriber_count': len(target_subs),
            'message': f'Web Push scheduled in {delay_seconds} seconds. Remove app from recents now to test!'
        })
    else:
        sent = 0
        errors = []
        for s in target_subs:
            ok, msg = send_web_push(s, payload)
            if ok:
                sent += 1
            else:
                errors.append(msg)
        return jsonify({'success': True, 'sent_count': sent, 'errors': errors})

# --- BACKGROUND SCHEDULED PUSH DISPATCHER ---
_SENT_PUSH_ALERTS = set()
_LAST_PUSH_DATE = None

def _run_scheduled_push_dispatch():
    global _SENT_PUSH_ALERTS, _LAST_PUSH_DATE
    now_ist = datetime.utcnow() + timedelta(hours=5, minutes=30)
    today_str = now_ist.strftime("%Y-%m-%d")
    
    # Reset daily sent cache at midnight
    if _LAST_PUSH_DATE != today_str:
        _SENT_PUSH_ALERTS.clear()
        _LAST_PUSH_DATE = today_str

    hour = now_ist.hour
    minute = now_ist.minute
    total_mins = hour * 60 + minute
    weekday = now_ist.isoweekday() # 1=Mon .. 7=Sun

    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT endpoint, p256dh, auth, timetable_json, net_id FROM push_subscriptions")
        else:
            cur.execute("SELECT endpoint, p256dh, auth, timetable_json, net_id FROM push_subscriptions")
        subs = cur.fetchall()
    except Exception:
        subs = []
    finally:
        cur.close()
        conn.close()

    if not subs:
        return

    # 1. Mess Alerts
    mess_alert = None
    if 450 <= total_mins <= 470: # 07:30 - 07:50
        mess_alert = {
            'tag': f"mess-breakfast-{today_str}",
            'title': "Breakfast Time - SRM Mess",
            'body': "Breakfast is being served right now in the hostel mess.",
            'url': "/#mess-view",
            'sound': '/audio/srm-notification.wav',
            'silent': False
        }
    elif 750 <= total_mins <= 770: # 12:30 - 12:50
        mess_alert = {
            'tag': f"mess-lunch-{today_str}",
            'title': "Lunch Time - SRM Mess",
            'body': "Lunch is being served right now in the hostel mess.",
            'url': "/#mess-view",
            'sound': '/audio/srm-notification.wav',
            'silent': False
        }
    elif 1000 <= total_mins <= 1020: # 16:40 - 17:00
        mess_alert = {
            'tag': f"mess-snacks-{today_str}",
            'title': "Evening Snacks - SRM Mess",
            'body': "Evening snacks and tea are ready in the mess.",
            'url': "/#mess-view",
            'sound': '/audio/srm-notification.wav',
            'silent': False
        }
    elif 1170 <= total_mins <= 1190: # 19:30 - 19:50
        mess_alert = {
            'tag': f"mess-dinner-{today_str}",
            'title': "Dinner Time - SRM Mess",
            'body': "Dinner is now being served in the hostel mess.",
            'url': "/#mess-view",
            'sound': '/audio/srm-notification.wav',
            'silent': False
        }

    for row in subs:
        endpoint, p256dh, auth, tt_json, net_id = row[0], row[1], row[2], row[3], row[4]
        sub = {'endpoint': endpoint, 'p256dh': p256dh, 'auth': auth}

        # Send mess alert if due
        if mess_alert:
            alert_key = f"{endpoint}:{mess_alert['tag']}"
            if alert_key not in _SENT_PUSH_ALERTS:
                _SENT_PUSH_ALERTS.add(alert_key)
                send_web_push(sub, mess_alert)

        # Class timetable alerts removed per user request

def _background_push_dispatcher_loop():
    # Wait 30 seconds after server boot before starting cycle
    time.sleep(30)
    while True:
        try:
            _run_scheduled_push_dispatch()
        except Exception as e:
            print(f"[PUSH DISPATCHER] error: {e}")
        time.sleep(60)

threading.Thread(target=_background_push_dispatcher_loop, daemon=True).start()



@app.route('/api/spotted', methods=['GET'])
def get_spotted():
    conn = get_db()
    if DATABASE_URL:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("SELECT * FROM spotted_feed ORDER BY created_at DESC LIMIT 100")
    else:
        cur = conn.cursor()
        cur.execute("SELECT * FROM spotted_feed ORDER BY created_at DESC LIMIT 100")
    rows = cur.fetchall()
    items = [dict(row) for row in rows]
    cur.close()
    conn.close()
    return jsonify(strip_base64_images(items, 'lost_found'))

@app.route('/api/spotted', methods=['POST'])
def post_spotted():
    data = request.json
    message = data.get('message', '').strip()
    net_id = data.get('net_id', '').lower().strip()
    now = datetime.now().isoformat()
    if not message: return jsonify({'success': False, 'error': 'Empty message'})
    
    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("INSERT INTO spotted_feed (message, net_id, created_at) VALUES (%s, %s, %s)", (message, net_id, now))
        else:
            cur.execute("INSERT INTO spotted_feed (message, net_id, created_at) VALUES (?, ?, ?)", (message, net_id, now))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

@app.route('/api/spotted/delete/<int:post_id>', methods=['DELETE', 'POST'])
def delete_spotted(post_id):
    data = request.json or {}
    net_id = (data.get('net_id') or '').strip().lower()
    if not net_id:
        return jsonify({'success': False, 'error': 'Authentication required'}), 401

    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT net_id FROM spotted_feed WHERE id = %s", (post_id,))
        else:
            cur.execute("SELECT net_id FROM spotted_feed WHERE id = ?", (post_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Post not found'}), 404

        owner_id = (row[0] if DATABASE_URL else dict(row).get('net_id', '') or '')
        if clean_net_id(owner_id) != clean_net_id(net_id):
            return jsonify({'success': False, 'error': 'You can only delete your own posts'}), 403

        if DATABASE_URL:
            cur.execute("DELETE FROM spotted_comments WHERE post_id = %s", (post_id,))
            cur.execute("DELETE FROM spotted_likes WHERE post_id = %s", (post_id,))
            cur.execute("DELETE FROM spotted_feed WHERE id = %s", (post_id,))
        else:
            cur.execute("DELETE FROM spotted_comments WHERE post_id = ?", (post_id,))
            cur.execute("DELETE FROM spotted_likes WHERE post_id = ?", (post_id,))
            cur.execute("DELETE FROM spotted_feed WHERE id = ?", (post_id,))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})


@app.route('/api/spotted/comment/<int:post_id>', methods=['POST'])
def submit_spotted_comment(post_id):
    data = request.json
    if not data or not data.get('message'): return jsonify({'success': False, 'error': 'Message required'}), 400
    conn = get_db()
    cur = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        if DATABASE_URL:
            cur.execute("INSERT INTO spotted_comments (post_id, message, created_at) VALUES (%s, %s, %s)",
                        (post_id, data['message'].strip(), now_str))
        else:
            cur.execute("INSERT INTO spotted_comments (post_id, message, created_at) VALUES (?, ?, ?)",
                        (post_id, data['message'].strip(), now_str))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

@app.route('/api/spotted/like/<int:post_id>', methods=['POST'])
def like_spotted(post_id):
    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("UPDATE spotted_feed SET likes = likes + 1 WHERE id = %s", (post_id,))
        else:
            cur.execute("UPDATE spotted_feed SET likes = likes + 1 WHERE id = ?", (post_id,))
        conn.commit()
    except Exception as e:
        return jsonify({'success': False})
    finally:
        cur.close()
        conn.close()
    return jsonify({'success': True})

@app.route('/ping')
def ping():
    return jsonify({"status": "ok", "version": "v136-simple-portal-login", "commit": "v136"})


@app.route('/api/admin/portal_diag', methods=['GET', 'POST'])
def admin_portal_diag():
    body_json = request.get_json(silent=True) if request.is_json else {}
    secret_key = request.args.get('key') or (body_json or {}).get('key')
    valid_key = os.environ.get('ADMIN_SECRET_KEY', 'lalitadmin123')
    if secret_key != valid_key:
        return jsonify({'error': 'Unauthorized'}), 403

    from scrapers import srm_portal_scraper
    import socket

    req_ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    if req_ip:
        req_ip = req_ip.split(',')[0].strip()

    diag = {}
    diag["client_ip"] = req_ip
    # 1. DNS check
    try:
        ip = socket.gethostbyname("sp.srmist.edu.in")
        diag["dns_ip"] = ip
    except Exception as e:
        diag["dns_error"] = str(e)

    # 2. CRNN Weights check
    try:
        w = srm_portal_scraper._get_crnn_weights()
        diag["weights_loaded"] = w is not None
        diag["weights_keys_count"] = len(w) if w else 0
        diag["weights_path_exists"] = os.path.exists(srm_portal_scraper._WEIGHTS_PATH)
        diag["weights_path"] = srm_portal_scraper._WEIGHTS_PATH
    except Exception as e:
        diag["weights_error"] = str(e)

    # 3. HTTP GET LOGIN_URL check
    sess = None
    try:
        t0 = time.time()
        sess = srm_portal_scraper.SRMPortalSession(client_ip=req_ip)
        loaded = sess.load_captcha()
        diag["load_captcha_ok"] = loaded
        diag["load_captcha_time"] = round(time.time() - t0, 3)
        diag["has_bobcmn"] = "bobcmn" in (sess.last_body or "")
        diag["last_body_preview"] = (sess.last_body or "")[:300]
        diag["nonce"] = getattr(sess, "nonce", "")
        diag["captcha_nonce"] = getattr(sess, "captcha_nonce", "")
        diag["fp_nonce"] = getattr(sess, "fp_nonce", "")
        diag["server_ts"] = getattr(sess, "server_ts", "")
        diag["form_fields_count"] = len(sess.login_form_fields)
        diag["form_fields"] = list(sess.login_form_fields.keys())
        diag["secure_token_present"] = bool(sess.login_form_fields.get("secureToken"))
        diag["secure_token_preview"] = (sess.login_form_fields.get("secureToken") or "")[:30]
        diag["captcha_bytes_len"] = len(sess.captcha_bytes) if sess.captcha_bytes else 0
        if sess.captcha_bytes:
            diag["captcha_b64"] = base64.b64encode(sess.captcha_bytes).decode('ascii')
            solved = srm_portal_scraper.solve_captcha_bytes(sess.captcha_bytes)
            diag["solved_captcha"] = solved
    except Exception as e:
        diag["load_captcha_error"] = str(e)

    # 3b. Lightweight CampusWeb API status check (no heavy subprocess or browser launches)
    test_netid = request.args.get('netid') or (body_json or {}).get('netid')
    test_pwd = request.args.get('pwd') or (body_json or {}).get('pwd')
    skip_direct = request.args.get('skip_direct') == '1' or bool((body_json or {}).get('skip_direct'))
    if test_netid and test_pwd:
        from scrapers import cw_scraper
        relay_url = (os.environ.get('CW_RELAY_URL') or '').strip()
        if relay_url and not relay_url.rstrip('/').endswith('/api/cw') and '.vercel.app' in relay_url:
            relay_url = relay_url.rstrip('/') + '/api/cw'
        diag["cw_relay_configured"] = bool(relay_url)
        diag["portal_proxy_configured"] = bool(cw_scraper._get_configured_proxies())
        diag["portal_proxy_count"] = len(cw_scraper._get_configured_proxies())
        if relay_url:
            try:
                t_rel0 = time.time()
                rel_hdrs = {'Content-Type': 'application/json'}
                if os.environ.get('CW_RELAY_SECRET'):
                    rel_hdrs['X-Relay-Secret'] = os.environ.get('CW_RELAY_SECRET').strip()
                rel_r = requests.post(
                    relay_url,
                    headers=rel_hdrs,
                    json={'net_id': test_netid.strip().lower(), 'password': test_pwd.strip()},
                    timeout=(4, 8),
                )
                diag["cw_relay_time"] = round(time.time() - t_rel0, 3)
                diag["cw_relay_status"] = rel_r.status_code
                diag["cw_relay_preview"] = (rel_r.text or "")[:250]
            except Exception as re_ex:
                diag["cw_relay_exception"] = cw_scraper._redact_proxy_creds(re_ex)
        try:
            t_cw0 = time.time()
            cw_sess = cw_scraper._create_session()
            cw_hdrs = dict(cw_scraper.CW_HEADERS)
            cw_hdrs['X-Net-ID'] = test_netid.strip().upper()
            if diag["portal_proxy_configured"]:
                try:
                    diag["proxy_egress_ip"] = cw_sess.get('https://api.ipify.org', timeout=5).text.strip()
                except Exception as pe:
                    diag["proxy_egress_err"] = cw_scraper._redact_proxy_creds(pe)
            sp_r = cw_sess.post(
                'https://api.campusweb.in/api/student-portal/login',
                headers=cw_hdrs,
                json={'net_id': test_netid.strip().lower(), 'password': test_pwd.strip()},
                timeout=(4, 6),
            )
            diag["cw_direct_time"] = round(time.time() - t_cw0, 3)
            diag["cw_direct_status"] = sp_r.status_code
            diag["cw_direct_body_preview"] = (sp_r.text or "")[:300]
        except Exception as cwe:
            diag["cw_direct_exception"] = cw_scraper._redact_proxy_creds(cwe)

    # 3c. Test Direct SRM Portal Scraper if credentials provided (skip if skip_direct=1)
    if test_netid and test_pwd and not skip_direct:
        try:
            t_fetch0 = time.time()
            direct_data = srm_portal_scraper.fetch_portal_data(test_netid, test_pwd, client_ip=req_ip)
            diag["direct_fetch_time"] = round(time.time() - t_fetch0, 3)
            diag["direct_fetch_success"] = direct_data.get("success")
            diag["direct_fetch_data_len"] = len(direct_data.get("data", []))
            diag["direct_fetch_marks_len"] = len(direct_data.get("marks", []))
            diag["direct_fetch_error"] = direct_data.get("error")
            diag["direct_fetch_reason"] = direct_data.get("reason")
            diag["direct_fetch_attempts"] = direct_data.get("attempts", [])
        except Exception as fe:
            diag["direct_fetch_exception"] = str(fe)

    # 4. Optional single attempt test to capture exact HTTP exchange
    manual_captcha = request.args.get('captcha') or (body_json or {}).get('captcha')
    if test_netid and test_pwd and not skip_direct and sess and sess.captcha_bytes:
        try:
            from bs4 import BeautifulSoup
            solved = manual_captcha or diag.get("solved_captcha") or "123456"
            diag["submitted_captcha"] = solved
            t0 = time.time()
            single_res = sess.login_attempt(test_netid, test_pwd, solved, client_telemetry=body_json.get('telemetry'))
            diag["single_attempt_time"] = round(time.time() - t0, 3)
            diag["single_attempt_res"] = single_res
            diag["single_attempt_status"] = sess.last_status
            diag["single_attempt_url"] = sess.last_url
            diag["single_attempt_body_len"] = len(sess.last_body) if sess.last_body else 0
            diag["single_attempt_body_preview"] = (sess.last_body or "")[:1500]
            soup_res = BeautifulSoup(sess.last_body or "", "html.parser")
            alert_tag = soup_res.find(class_=lambda c: c and ("alert" in c or "error" in c))
            diag["single_attempt_alert"] = alert_tag.get_text(separator=" ", strip=True) if alert_tag else None
        except Exception as e:
            diag["single_attempt_exception"] = str(e)

    return jsonify(diag)


@app.route('/api/admin/db_size', methods=['GET'])
def admin_db_size():
    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute('''
                SELECT relname AS table_name,
                       pg_size_pretty(pg_total_relation_size(relid)) AS total_size,
                       pg_total_relation_size(relid) AS size_bytes
                FROM pg_catalog.pg_statio_user_tables
                ORDER BY pg_total_relation_size(relid) DESC;
            ''')
            rows = cur.fetchall()
            return jsonify([{'table': r[0], 'size': r[1], 'bytes': r[2]} for r in rows])
        else:
            return jsonify({'error': 'Not Postgres'})
    except Exception as e:
        return jsonify({'error': str(e)})
    finally:
        cur.close()
        conn.close()

def _parse_bulk_emails(raw_emails):
    """Parse, validate, and deduplicate email addresses from text or list input."""
    if isinstance(raw_emails, list):
        tokens = []
        for item in raw_emails:
            tokens.extend(re.split(r'[\s,;]+', str(item or '')))
    else:
        tokens = re.split(r'[\s,;]+', str(raw_emails or ''))

    email_re = re.compile(r'^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$')
    seen = set()
    valid = []
    invalid = []
    for tok in tokens:
        cleaned = tok.strip().strip('<>"\'()[]')
        if not cleaned:
            continue
        lower = cleaned.lower()
        if email_re.match(lower):
            if lower not in seen:
                seen.add(lower)
                valid.append(lower)
        else:
            invalid.append(cleaned)
    return valid, invalid


def _build_promo_email_html(subject, message, is_html=False, banner_url=None):
    """Wrap plain text promotional message in an Obsidian + Gold card with animated SRM logo banner."""
    if is_html:
        return message
    import html as _html

    default_banner = 'https://raw.githubusercontent.com/lalitkishore-1021/srm-student-hub/main/images/email-banner.gif'
    resolved_banner = banner_url or os.environ.get('EMAIL_BANNER_URL', default_banner).strip()

    lines = message.replace('\r\n', '\n').split('\n')
    rendered_parts = []
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            rendered_parts.append('<div style="height:10px;"></div>')
            continue

        # Bullet point -> Obsidian + Gold feature card row
        if stripped.startswith(('• ', '- ', '* ')):
            item_txt = _html.escape(stripped[2:].strip())
            for sep in (' — ', ' - ', ': '):
                if sep in item_txt:
                    head, tail = item_txt.split(sep, 1)
                    item_txt = f'<strong style="color:#ffdd44;">{head}</strong><span style="color:#cbd5e1;">{sep}{tail}</span>'
                    break
            item_txt = re.sub(
                r'(https?://[^\s<]+)',
                r'<a href="\1" style="color:#ffbb33;text-decoration:underline;">\1</a>',
                item_txt
            )
            rendered_parts.append(
                '<div style="background-color:#171a24;background:#171a24;border:1px solid #262b38;border-left:4px solid #ffaa00;'
                'border-radius:10px;padding:11px 14px;margin:8px 0;font-size:14px;line-height:1.5;color:#e2e8f0;">'
                f'{item_txt}</div>'
            )
            continue

        # Standalone URL or short CTA line like "🌐 Explore now: https://..." -> Gold CTA button
        url_m = re.search(r'(https?://[^\s<]+)', stripped)
        if url_m:
            raw_url = url_m.group(1)
            prefix_txt = stripped.replace(raw_url, '').strip().rstrip(':').strip()
            if len(prefix_txt) <= 45:
                safe_url = _html.escape(raw_url)
                btn_label = _html.escape(prefix_txt) if prefix_txt else 'Explore SRM HUB'
                rendered_parts.append(
                    '<div style="margin:20px 0 16px;text-align:center;">'
                    f'<a href="{safe_url}" target="_blank" style="display:inline-block;padding:14px 30px;'
                    'background-color:#ffaa00;background:linear-gradient(135deg,#ffaa00,#ffdd00);'
                    'border:1px solid #ffdd00;color:#09090b;font-weight:800;font-size:15px;'
                    'letter-spacing:0.2px;border-radius:10px;text-decoration:none;">'
                    f'{btn_label} &rarr;</a>'
                    f'<div style="margin-top:8px;font-size:12px;color:#94a3b8;">{safe_url}</div>'
                    '</div>'
                )
                continue

        escaped = _html.escape(stripped)
        escaped = re.sub(
            r'(https?://[^\s<]+)',
            r'<a href="\1" style="color:#ffbb33;text-decoration:underline;font-weight:600;">\1</a>',
            escaped
        )
        rendered_parts.append(f'<p style="margin:0 0 8px;font-size:15px;line-height:1.65;color:#e2e8f0;">{escaped}</p>')

    body_html = ''.join(rendered_parts)
    safe_subj = _html.escape(subject)
    safe_banner = _html.escape(resolved_banner)
    return (
        '<!DOCTYPE html><html><body style="margin:0;padding:24px 12px;background-color:#07080c;background:#07080c;'
        'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;color:#e2e8f0;">'
        '<div style="max-width:600px;margin:0 auto;background-color:#111319;background:#111319;border-radius:16px;'
        'overflow:hidden;border:1px solid #262a36;">'
        f'<img src="{safe_banner}" alt="SRM Student Hub" width="600" '
        'style="display:block;width:100%;max-width:600px;height:auto;border:0;outline:none;">'
        '<div style="padding:18px 24px 14px;border-bottom:1px solid #222634;background-color:#141720;background:#141720;">'
        f'<h2 style="margin:0;font-size:21px;line-height:1.3;font-weight:800;color:#ffffff;">{safe_subj}</h2>'
        '</div>'
        f'<div style="padding:22px 24px;">{body_html}</div>'
        '<div style="padding:14px 24px;background-color:#0c0e13;background:#0c0e13;border-top:1px solid #222634;'
        'font-size:12px;color:#64748b;text-align:center;">'
        'Sent by <span style="color:#ffbb33;font-weight:600;">Team SRM HUB</span> &bull; Reply anytime to opt out of future updates.'
        '</div></div></body></html>'
    )


def _connect_gmail_smtp_ipv4(gmail_user, gmail_pass):
    """Connect and authenticate to Gmail SMTP forcing IPv4 (465 SSL then 587 STARTTLS)."""
    import smtplib
    import socket
    import ssl

    class _IPv4SMTP_SSL(smtplib.SMTP_SSL):
        def _get_socket(self, host, port, timeout):
            addrs = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
            last_err = None
            for family, socktype, proto, _, sockaddr in addrs:
                sock = None
                try:
                    sock = socket.socket(family, socktype, proto)
                    if timeout is not None and timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                        sock.settimeout(timeout)
                    sock.connect(sockaddr)
                    return self.context.wrap_socket(sock, server_hostname=self._host)
                except Exception as exc:
                    last_err = exc
                    if sock is not None:
                        try:
                            sock.close()
                        except Exception:
                            pass
            raise last_err or OSError("IPv4 SMTP_SSL connection failed")

    class _IPv4SMTP(smtplib.SMTP):
        def _get_socket(self, host, port, timeout):
            addrs = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
            last_err = None
            for family, socktype, proto, _, sockaddr in addrs:
                sock = None
                try:
                    sock = socket.socket(family, socktype, proto)
                    if timeout is not None and timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                        sock.settimeout(timeout)
                    sock.connect(sockaddr)
                    return sock
                except Exception as exc:
                    last_err = exc
                    if sock is not None:
                        try:
                            sock.close()
                        except Exception:
                            pass
            raise last_err or OSError("IPv4 SMTP connection failed")

    ctx = ssl.create_default_context()
    last_exc = None
    try:
        srv = _IPv4SMTP_SSL('smtp.gmail.com', 465, timeout=15, context=ctx)
        srv.login(gmail_user, gmail_pass)
        return srv
    except Exception as exc465:
        last_exc = exc465

    try:
        srv = _IPv4SMTP('smtp.gmail.com', 587, timeout=15)
        srv.ehlo()
        srv.starttls(context=ctx)
        srv.ehlo()
        srv.login(gmail_user, gmail_pass)
        return srv
    except Exception as exc587:
        raise RuntimeError(f"Port 465 ({last_exc}) & Port 587 ({exc587}) both failed")


@app.route('/api/admin/send_bulk_email', methods=['POST'])
def admin_send_bulk_email():
    """Send bulk promotional emails via Gmail SMTP, Google Apps Script HTTPS, or Resend API."""
    body = request.get_json(silent=True) or {}
    secret_key = request.args.get('key') or body.get('key')
    valid_key = os.environ.get('ADMIN_SECRET_KEY', 'lalitadmin123')
    if secret_key != valid_key:
        return jsonify({'error': 'Unauthorized. Invalid Admin Key.'}), 403

    provider = (body.get('provider') or 'gmail').strip().lower()
    from_email = (body.get('from_email') or os.environ.get('RESEND_FROM_EMAIL') or 'SRM Student Hub <srmstudenthub@gmail.com>').strip()
    reply_to = (body.get('reply_to') or '').strip()
    subject = (body.get('subject') or '').strip()
    message = (body.get('message') or '').strip()
    is_html = bool(body.get('is_html', False))
    dry_run = bool(body.get('dry_run', False))
    use_stream = bool(body.get('stream', False))

    if not subject:
        return jsonify({'error': 'Subject is required.'}), 400
    if not message:
        return jsonify({'error': 'Message body is required.'}), 400

    valid_emails, invalid_items = _parse_bulk_emails(body.get('emails', ''))
    if not valid_emails:
        return jsonify({
            'error': 'No valid recipient email addresses found.',
            'invalid_count': len(invalid_items),
            'invalid_samples': invalid_items[:10]
        }), 400

    batch_size = 100
    total_batches = (len(valid_emails) + batch_size - 1) // batch_size

    if dry_run:
        return jsonify({
            'ok': True,
            'dry_run': True,
            'provider': provider,
            'from_email': from_email,
            'total_valid': len(valid_emails),
            'invalid_count': len(invalid_items),
            'invalid_samples': invalid_items[:10],
            'total_batches': total_batches if provider == 'resend' else len(valid_emails),
            'sample_emails': valid_emails[:5],
            'note': 'Gmail free accounts cap at ~500 emails/24h.' if provider in ('gmail', 'apps_script') and len(valid_emails) > 500 else None
        })

    html_body = _build_promo_email_html(subject, message, is_html=is_html)

    def _run_send_events():
        total = len(valid_emails)
        sent_count = 0
        failed_count = 0
        errors = []

        if provider == 'apps_script':
            webhook_url = (body.get('api_key') or os.environ.get('GMAIL_APPS_SCRIPT_URL') or '').strip()
            if not webhook_url.startswith('https://script.google.com/'):
                yield {'type': 'fatal', 'ok': False, 'error': 'Invalid or missing Google Apps Script Web App URL (must start with https://script.google.com/).'}
                return
            for idx, addr in enumerate(valid_emails, 1):
                yield {'type': 'sending', 'index': idx, 'total': total, 'email': addr, 'sent': sent_count, 'failed': failed_count}
                resp = None
                last_exc = None
                for attempt in range(3):
                    try:
                        resp = requests.post(
                            webhook_url,
                            json={
                                'to': addr,
                                'subject': subject,
                                'htmlBody': html_body,
                                'body': message,
                                'name': 'SRM Student Hub',
                                'replyTo': reply_to or 'srmstudenthub@gmail.com'
                            },
                            timeout=25
                        )
                        is_html_err = '<!doctype html>' in resp.text.lower() or '<html' in resp.text[:200].lower()
                        if resp.status_code in (401, 403):
                            break
                        if (resp.status_code == 429 or resp.status_code >= 500 or is_html_err) and attempt < 2:
                            time.sleep(1.2 * (attempt + 1))
                            continue
                        break
                    except Exception as exc:
                        last_exc = exc
                        if attempt < 2:
                            time.sleep(1.2 * (attempt + 1))

                if resp is None:
                    failed_count += 1
                    err_txt = str(last_exc)
                    errors.append({'email': addr, 'error': err_txt})
                    yield {'type': 'error_item', 'index': idx, 'total': total, 'email': addr, 'error': err_txt, 'sent': sent_count, 'failed': failed_count}
                elif resp.status_code in (401, 403):
                    yield {
                        'type': 'fatal',
                        'ok': False,
                        'provider': 'apps_script',
                        'error': f'Apps Script returned HTTP {resp.status_code} (Access Denied). In script.google.com: click Deploy -> Manage deployments -> Edit (pencil) -> change "Who has access" to "Anyone" -> click Deploy!',
                        'sent_count': sent_count,
                        'failed_count': total - sent_count
                    }
                    return
                else:
                    is_html_err = '<!doctype html>' in resp.text.lower() or '<html' in resp.text[:200].lower()
                    ok_resp = (200 <= resp.status_code < 300) and ('"error"' not in resp.text.lower()) and not is_html_err
                    if ok_resp:
                        sent_count += 1
                        yield {'type': 'sent', 'index': idx, 'total': total, 'email': addr, 'sent': sent_count, 'failed': failed_count}
                    else:
                        failed_count += 1
                        if is_html_err:
                            clean_txt = re.sub(r'<script[\s\S]*?</script>|<style[\s\S]*?</style>|<[^>]+>', ' ', resp.text)
                            clean_txt = re.sub(r'\s+', ' ', clean_txt).strip()[:180]
                            err_txt = f'HTTP {resp.status_code} (Google throttled or daily 100-email quota hit): {clean_txt}'
                        else:
                            err_txt = f'HTTP {resp.status_code}: {resp.text[:200]}'
                        errors.append({'email': addr, 'error': err_txt})
                        yield {'type': 'error_item', 'index': idx, 'total': total, 'email': addr, 'error': err_txt, 'sent': sent_count, 'failed': failed_count}
                if idx < total:
                    time.sleep(0.45)

            yield {
                'type': 'done',
                'ok': failed_count == 0,
                'provider': 'apps_script',
                'from_email': 'SRM Student Hub <srmstudenthub@gmail.com>',
                'total_valid': total,
                'invalid_count': len(invalid_items),
                'sent_count': sent_count,
                'failed_count': failed_count,
                'errors': errors[:15]
            }
            return

        if provider == 'gmail':
            from email.mime.multipart import MIMEMultipart
            from email.mime.text import MIMEText

            gmail_user = (body.get('gmail_user') or os.environ.get('GMAIL_USER') or 'srmstudenthub@gmail.com').strip()
            gmail_pass = (body.get('api_key') or body.get('gmail_app_password') or os.environ.get('GMAIL_APP_PASSWORD') or '').strip().replace(' ', '')
            if not gmail_pass:
                yield {'type': 'fatal', 'ok': False, 'error': 'Missing Gmail App Password. Generate a 16-char App Password in Google Account -> Security -> App Passwords.'}
                return

            yield {'type': 'info', 'message': f'Connecting via IPv4 to smtp.gmail.com (465/587) as {gmail_user}...'}
            try:
                smtp_srv = _connect_gmail_smtp_ipv4(gmail_user, gmail_pass)
            except Exception as conn_err:
                err_s = str(conn_err)
                hint = ' Render Free Tier blocks outbound SMTP ports (465/587). Switch provider to "Google Apps Script (HTTPS)" — it works on Render Free Tier and sends from srmstudenthub@gmail.com!' if ('101' in err_s or 'unreachable' in err_s.lower() or 'timed out' in err_s.lower()) else ''
                yield {
                    'type': 'fatal',
                    'ok': False,
                    'provider': 'gmail',
                    'error': f'Gmail SMTP login/connection failed: {err_s}.{hint}',
                    'sent_count': 0,
                    'failed_count': total
                }
                return

            try:
                for idx, addr in enumerate(valid_emails, 1):
                    yield {'type': 'sending', 'index': idx, 'total': total, 'email': addr, 'sent': sent_count, 'failed': failed_count}
                    msg = MIMEMultipart('alternative')
                    msg['Subject'] = subject
                    msg['From'] = f'SRM Student Hub <{gmail_user}>'
                    msg['To'] = addr
                    if reply_to:
                        msg['Reply-To'] = reply_to
                    if not is_html:
                        msg.attach(MIMEText(message, 'plain', 'utf-8'))
                    msg.attach(MIMEText(html_body, 'html', 'utf-8'))
                    try:
                        smtp_srv.sendmail(gmail_user, [addr], msg.as_string())
                        sent_count += 1
                        yield {'type': 'sent', 'index': idx, 'total': total, 'email': addr, 'sent': sent_count, 'failed': failed_count}
                    except Exception as send_err:
                        failed_count += 1
                        err_str = str(send_err)
                        errors.append({'email': addr, 'error': err_str})
                        yield {'type': 'error_item', 'index': idx, 'total': total, 'email': addr, 'error': err_str, 'sent': sent_count, 'failed': failed_count}
                        if 'daily' in err_str.lower() or 'limit' in err_str.lower():
                            break
                    if idx < total:
                        time.sleep(0.2)
            finally:
                try:
                    smtp_srv.quit()
                except Exception:
                    pass

            yield {
                'type': 'done',
                'ok': failed_count == 0,
                'provider': 'gmail',
                'from_email': f'SRM Student Hub <{gmail_user}>',
                'total_valid': total,
                'invalid_count': len(invalid_items),
                'sent_count': sent_count,
                'failed_count': failed_count,
                'errors': errors[:15]
            }
            return

        # Resend API
        resend_api_key = (body.get('api_key') or os.environ.get('RESEND_API_KEY') or '').strip()
        if not resend_api_key:
            yield {'type': 'fatal', 'ok': False, 'error': 'Missing Resend API key. Provide api_key or set RESEND_API_KEY env var.'}
            return

        headers = {'Authorization': f'Bearer {resend_api_key}', 'Content-Type': 'application/json'}
        batch_results = []
        for idx in range(0, total, batch_size):
            chunk = valid_emails[idx:idx + batch_size]
            batch_num = (idx // batch_size) + 1
            yield {'type': 'sending', 'index': idx + 1, 'total': total, 'email': f'Batch #{batch_num} ({len(chunk)} emails: {chunk[0]}...)', 'sent': sent_count, 'failed': failed_count}
            payload = []
            for addr in chunk:
                item = {'from': from_email, 'to': [addr], 'subject': subject, 'html': html_body}
                if not is_html:
                    item['text'] = message
                if reply_to:
                    item['reply_to'] = [reply_to]
                payload.append(item)

            resp = None
            err_msg = ''
            for attempt in range(2):
                try:
                    resp = requests.post('https://api.resend.com/emails/batch', headers=headers, json=payload, timeout=30)
                    if resp.status_code == 429 and attempt == 0:
                        time.sleep(1.2)
                        continue
                    break
                except Exception as exc:
                    resp = None
                    err_msg = str(exc)

            if resp is None:
                failed_count += len(chunk)
                batch_results.append({'batch': batch_num, 'count': len(chunk), 'status': 'error', 'error': err_msg})
                yield {'type': 'error_item', 'index': idx + len(chunk), 'total': total, 'email': f'Batch #{batch_num}', 'error': err_msg, 'sent': sent_count, 'failed': failed_count}
            elif 200 <= resp.status_code < 300:
                sent_count += len(chunk)
                try:
                    resp_json = resp.json()
                except Exception:
                    resp_json = {}
                batch_results.append({'batch': batch_num, 'count': len(chunk), 'status': 'sent', 'data': resp_json.get('data', resp_json)})
                for offset, addr in enumerate(chunk, 1):
                    yield {'type': 'sent', 'index': idx + offset, 'total': total, 'email': addr, 'sent': sent_count, 'failed': failed_count}
            else:
                failed_count += len(chunk)
                try:
                    err_body = resp.json()
                except Exception:
                    err_body = resp.text[:400]
                batch_results.append({'batch': batch_num, 'count': len(chunk), 'status': f'http_{resp.status_code}', 'error': err_body})
                yield {'type': 'error_item', 'index': idx + len(chunk), 'total': total, 'email': f'Batch #{batch_num}', 'error': json.dumps(err_body), 'sent': sent_count, 'failed': failed_count}

            if idx + batch_size < total:
                time.sleep(0.6)

        yield {
            'type': 'done',
            'ok': failed_count == 0,
            'provider': 'resend',
            'from_email': from_email,
            'total_valid': total,
            'invalid_count': len(invalid_items),
            'invalid_samples': invalid_items[:10],
            'sent_count': sent_count,
            'failed_count': failed_count,
            'batches': batch_results
        }

    if use_stream:
        def _sse_gen():
            for ev in _run_send_events():
                yield f"data: {json.dumps(ev)}\n\n"
        return Response(
            stream_with_context(_sse_gen()),
            mimetype='text/event-stream',
            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'}
        )

    final_res = None
    for ev in _run_send_events():
        if ev.get('type') in ('done', 'fatal'):
            final_res = ev
    if not final_res:
        return jsonify({'ok': False, 'error': 'Unknown error'}), 500
    status_code = 200 if final_res.get('sent_count', 0) > 0 or final_res.get('ok') else 400
    return jsonify(final_res), status_code


def render_admin_login(error=None):
    err_div = f'<div style="color:#ff4757; font-size:0.82rem; margin-bottom:12px; font-weight:600;">{error}</div>' if error else ''
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Admin Login - SRM Student Hub</title>
<style>
  body {{ background: #090a10; color: #fff; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; padding: 16px; box-sizing: border-box; }}
  .box {{ background: #12141f; border: 1px solid rgba(255,255,255,0.1); border-radius: 12px; padding: 28px; width: 100%; max-width: 380px; box-shadow: 0 10px 30px rgba(0,0,0,0.5); }}
  h2 {{ font-size: 1.3rem; margin-bottom: 6px; font-weight: 700; color: #fff; }}
  p {{ font-size: 0.85rem; color: #8b92a5; margin-bottom: 18px; }}
  input {{ width: 100%; padding: 12px 14px; border-radius: 8px; border: 1px solid rgba(255,255,255,0.15); background: rgba(0,0,0,0.3); color: #fff; font-size: 0.95rem; margin-bottom: 14px; box-sizing: border-box; }}
  input:focus {{ border-color: #ffaa00; outline: none; }}
  button {{ width: 100%; padding: 12px; border-radius: 8px; border: none; background: #ffaa00; color: #000; font-weight: 700; cursor: pointer; font-size: 0.95rem; }}
  button:hover {{ filter: brightness(1.1); }}
</style>
</head>
<body>
<div class="box">
  <h2>SRM Hub Admin</h2>
  <p>Enter your secret key to access user analytics.</p>
  {err_div}
  <form method="GET">
    <input type="password" name="key" placeholder="Admin Secret Key" required autofocus>
    <button type="submit">Access Dashboard</button>
  </form>
</div>
</body>
</html>"""


def render_admin_dashboard(stats_data, admin_key):
    total_users = stats_data.get("total_users", 0)
    active_today = stats_data.get("active_today", 0)
    chat_msgs = stats_data.get("total_chat_messages", 0)
    market_items = stats_data.get("total_marketplace_items", 0)
    events = stats_data.get("total_events", 0)
    lost_found = stats_data.get("total_lost_and_found", 0)
    wall_posts = stats_data.get("total_wall_posts", 0)
    music_tracks = stats_data.get("total_music_tracks", 0)
    cabs_count = stats_data.get("total_cabs", 0)
    projects_count = stats_data.get("total_projects", 0)

    portal_ok_cnt = stats_data.get("portal_success_count", 0)
    portal_fail_cnt = stats_data.get("portal_failed_count", 0)
    portal_pend_cnt = stats_data.get("portal_pending_count", 0)
    acad_ok_cnt = stats_data.get("academia_success_count", 0)
    acad_fail_cnt = stats_data.get("academia_failed_count", 0)
    acad_pend_cnt = stats_data.get("academia_pending_count", 0)
    both_ok_cnt = stats_data.get("both_success_count", 0)
    avg_att = stats_data.get("avg_attendance", 0)

    synced_users = stats_data.get("recent_synced_users", [])
    opened_users = stats_data.get("recent_opened_users", [])
    new_users = stats_data.get("recent_new_users", [])
    failed_users = stats_data.get("recent_failed_users", [])

    p_denom = max(1, total_users)
    acad_pct = round((acad_ok_cnt / p_denom) * 100, 1)
    portal_pct = round((portal_ok_cnt / p_denom) * 100, 1)
    both_pct = round((both_ok_cnt / p_denom) * 100, 1)

    json_str = json.dumps(stats_data).replace("</", "<\\/")
    safe_key = json.dumps(admin_key or "")
    has_resend_key = bool(os.environ.get('RESEND_API_KEY', '').strip())
    default_from_email = os.environ.get('RESEND_FROM_EMAIL', 'SRM Student Hub <onboarding@resend.dev>')
    safe_from_email = json.dumps(default_from_email)
    resend_placeholder = "Saved in RESEND_API_KEY env var (optional override: re_...)" if has_resend_key else "Paste Resend API Key (re_...)"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>SRM Student Hub - Admin Command Center</title>
<style>
  :root {{
    --bg: #07080d;
    --bg-elev: #0f111a;
    --card: rgba(18, 21, 33, 0.88);
    --card-hover: rgba(24, 28, 44, 0.96);
    --border: rgba(255, 255, 255, 0.08);
    --border-strong: rgba(255, 255, 255, 0.14);
    --accent: #ffaa00;
    --accent-soft: rgba(255, 170, 0, 0.14);
    --success: #2ed573;
    --success-soft: rgba(46, 213, 115, 0.14);
    --danger: #ff4757;
    --danger-soft: rgba(255, 71, 87, 0.14);
    --warning: #ffa502;
    --info: #38bdf8;
    --info-soft: rgba(56, 189, 248, 0.14);
    --text: #f8fafc;
    --muted: #8b95ad;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Inter, sans-serif; }}
  body {{
    background: radial-gradient(circle at 12% 0%, rgba(255,170,0,0.08) 0%, transparent 40%),
                radial-gradient(circle at 88% 12%, rgba(56,189,248,0.07) 0%, transparent 42%),
                var(--bg);
    color: var(--text);
    padding: 18px;
    line-height: 1.5;
    min-height: 100vh;
  }}
  .container {{ max-width: 1220px; margin: 0 auto; }}

  /* Header */
  .header {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    margin-bottom: 20px; padding: 16px 20px;
    background: var(--card); border: 1px solid var(--border); border-radius: 16px;
    backdrop-filter: blur(12px); gap: 14px;
  }}
  .brand-row {{ display: flex; align-items: center; gap: 12px; }}
  .brand-badge {{
    width: 40px; height: 40px; border-radius: 12px;
    background: linear-gradient(135deg, #ffaa00, #ff6b00);
    display: flex; align-items: center; justify-content: center; color: #000; font-weight: 900;
    box-shadow: 0 4px 18px rgba(255, 170, 0, 0.25);
  }}
  .header h1 {{ font-size: 1.25rem; font-weight: 800; letter-spacing: -0.4px; color: #fff; }}
  .sub-meta {{ display: flex; align-items: center; gap: 10px; font-size: 0.78rem; color: var(--muted); margin-top: 2px; flex-wrap: wrap; }}
  .live-dot {{
    display: inline-flex; align-items: center; gap: 5px;
    color: var(--success); font-weight: 600;
  }}
  .live-dot::before {{
    content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--success);
    box-shadow: 0 0 8px var(--success); animation: pulse 2s infinite;
  }}
  @keyframes pulse {{ 0%, 100% {{ opacity: 1; transform: scale(1); }} 50% {{ opacity: 0.45; transform: scale(0.85); }} }}

  .header-actions {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  .btn {{
    display: inline-flex; align-items: center; gap: 6px;
    padding: 8px 13px; border-radius: 10px; font-size: 0.8rem; font-weight: 600;
    cursor: pointer; text-decoration: none; border: 1px solid var(--border-strong);
    background: rgba(255,255,255,0.04); color: #e2e8f0; transition: all 0.18s;
  }}
  .btn:hover {{ background: rgba(255,255,255,0.1); border-color: rgba(255,255,255,0.22); transform: translateY(-1px); }}
  .btn-accent {{ background: linear-gradient(135deg, #ffaa00, #ff8800); color: #000; border: none; font-weight: 700; }}
  .btn-accent:hover {{ filter: brightness(1.08); background: linear-gradient(135deg, #ffaa00, #ff8800); }}
  .btn-info {{ background: var(--info-soft); border-color: rgba(56,189,248,0.35); color: var(--info); }}
  .btn-active {{ background: var(--success-soft); border-color: rgba(46,213,115,0.45); color: var(--success); }}

  /* KPI Grid */
  .stats-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 12px; margin-bottom: 16px; }}
  .stat-card {{
    background: var(--card); border: 1px solid var(--border); border-radius: 14px;
    padding: 15px 16px; position: relative; overflow: hidden; transition: 0.2s;
  }}
  .stat-card:hover {{ border-color: var(--border-strong); transform: translateY(-2px); }}
  .stat-head {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }}
  .stat-lbl {{ font-size: 0.7rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.6px; font-weight: 700; }}
  .stat-icon {{ color: var(--muted); opacity: 0.8; }}
  .stat-val {{ font-size: 1.85rem; font-weight: 800; color: #fff; line-height: 1.1; }}
  .stat-sub {{ font-size: 0.72rem; color: var(--muted); margin-top: 5px; }}

  /* Secondary micro-metrics strip */
  .micro-strip {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 10px;
    margin-bottom: 18px;
  }}
  .micro-pill {{
    background: rgba(255,255,255,0.03); border: 1px solid var(--border); border-radius: 10px;
    padding: 9px 12px; display: flex; justify-content: space-between; align-items: center;
    font-size: 0.78rem;
  }}
  .micro-pill span {{ color: var(--muted); }}
  .micro-pill strong {{ color: #fff; font-weight: 700; }}

  /* Portal Health Panel */
  .health-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; margin-bottom: 20px; }}
  .health-card {{ background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 15px 16px; }}
  .health-top {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }}
  .health-title {{ font-size: 0.85rem; font-weight: 700; color: #fff; }}
  .health-pct {{ font-size: 0.85rem; font-weight: 800; color: var(--success); }}
  .progress-track {{ width: 100%; height: 8px; background: rgba(255,255,255,0.07); border-radius: 99px; overflow: hidden; display: flex; margin-bottom: 10px; }}
  .prog-ok {{ background: var(--success); height: 100%; }}
  .prog-fail {{ background: var(--danger); height: 100%; }}
  .prog-pend {{ background: rgba(255,170,0,0.4); height: 100%; }}
  .health-legend {{ display: flex; gap: 14px; font-size: 0.74rem; color: var(--muted); flex-wrap: wrap; }}
  .legend-dot {{ display: inline-block; width: 7px; height: 7px; border-radius: 50%; margin-right: 4px; }}

  /* Controls: Tabs, Filters, Search */
  .controls-box {{
    background: var(--card); border: 1px solid var(--border); border-radius: 14px;
    padding: 14px; margin-bottom: 16px;
  }}
  .tabs {{ display: flex; gap: 6px; margin-bottom: 12px; border-bottom: 1px solid var(--border); padding-bottom: 10px; overflow-x: auto; }}
  .tab-btn {{
    padding: 8px 14px; border-radius: 9px; background: transparent; border: 1px solid transparent;
    color: var(--muted); font-size: 0.82rem; font-weight: 600; cursor: pointer; white-space: nowrap; transition: 0.15s;
  }}
  .tab-btn:hover {{ color: #fff; background: rgba(255,255,255,0.04); }}
  .tab-btn.active {{ background: var(--accent-soft); color: var(--accent); border-color: rgba(255, 170, 0, 0.35); }}

  .filter-row {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; }}
  .search-wrap {{ flex: 1; min-width: 240px; position: relative; }}
  .search-bar {{
    width: 100%; padding: 9px 14px 9px 36px; border-radius: 10px; border: 1px solid var(--border-strong);
    background: rgba(0,0,0,0.35); color: #fff; font-size: 0.85rem; outline: none; transition: 0.2s;
  }}
  .search-bar:focus {{ border-color: var(--accent); }}
  .search-icon {{ position: absolute; left: 11px; top: 50%; transform: translateY(-50%); color: var(--muted); pointer-events: none; }}

  .chip-group {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .filter-chip {{
    padding: 6px 11px; border-radius: 999px; font-size: 0.74rem; font-weight: 600;
    background: rgba(255,255,255,0.04); border: 1px solid var(--border); color: var(--muted);
    cursor: pointer; transition: 0.15s;
  }}
  .filter-chip:hover {{ color: #fff; border-color: var(--border-strong); }}
  .filter-chip.active {{ background: var(--accent-soft); color: var(--accent); border-color: rgba(255,170,0,0.45); }}

  .results-meta {{ font-size: 0.76rem; color: var(--muted); margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center; }}

  /* User Cards */
  .user-list {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(360px, 1fr)); gap: 12px; }}
  @media (max-width: 520px) {{ .user-list {{ grid-template-columns: 1fr; }} }}
  .user-card {{
    background: var(--card); border: 1px solid var(--border); border-radius: 14px;
    padding: 15px; display: flex; flex-direction: column; gap: 10px; transition: 0.18s;
  }}
  .user-card:hover {{ background: var(--card-hover); border-color: var(--border-strong); }}
  .user-top {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }}
  .user-name {{ font-size: 0.96rem; font-weight: 700; color: #fff; line-height: 1.3; }}
  .user-pills {{ display: flex; flex-wrap: wrap; gap: 5px; justify-content: flex-end; }}
  .pill {{
    font-size: 0.7rem; padding: 2px 7px; border-radius: 6px;
    background: rgba(255,255,255,0.06); color: #cbd5e1; border: 1px solid var(--border);
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-weight: 600;
  }}
  .pill-att-good {{ background: var(--success-soft); color: var(--success); border-color: rgba(46,213,115,0.35); }}
  .pill-att-warn {{ background: var(--accent-soft); color: var(--accent); border-color: rgba(255,170,0,0.35); }}
  .pill-att-low {{ background: var(--danger-soft); color: #ff6b81; border-color: rgba(255,71,87,0.35); }}

  .user-time {{ font-size: 0.76rem; color: var(--muted); display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px; }}
  .rel-time {{ color: var(--info); font-weight: 600; }}

  .status-section {{ display: flex; flex-direction: column; gap: 7px; padding-top: 9px; border-top: 1px solid rgba(255,255,255,0.06); }}
  .status-badge {{ display: flex; align-items: center; flex-wrap: wrap; gap: 6px; padding: 7px 10px; border-radius: 8px; font-size: 0.77rem; font-weight: 600; }}
  .status-indicator {{ display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: currentColor; flex-shrink: 0; }}
  .status-badge.success {{ background: var(--success-soft); border: 1px solid rgba(46, 213, 115, 0.35); color: var(--success); }}
  .status-badge.failed {{ background: var(--danger-soft); border: 1px solid rgba(255, 71, 87, 0.35); color: #ff6b81; }}
  .status-badge.pending {{ background: rgba(255, 170, 0, 0.1); border: 1px solid rgba(255, 170, 0, 0.28); color: var(--warning); }}
  .status-time {{ font-size: 0.71rem; opacity: 0.85; font-weight: 400; margin-left: auto; }}
  .status-err {{ width: 100%; font-size: 0.71rem; color: #ff8b97; font-weight: 400; margin-top: 2px; word-break: break-word; }}

  /* Modal */
  .modal-backdrop {{
    display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.78);
    backdrop-filter: blur(6px); z-index: 9999; align-items: center; justify-content: center; padding: 16px;
  }}
  .modal-backdrop.open {{ display: flex; }}
  .modal-box {{
    background: #111420; border: 1px solid var(--border-strong); border-radius: 16px;
    width: 100%; max-width: 640px; max-height: 88vh; overflow-y: auto; padding: 20px;
    box-shadow: 0 20px 60px rgba(0,0,0,0.65);
  }}
  .modal-head {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; padding-bottom: 10px; border-bottom: 1px solid var(--border); }}
  .modal-title {{ font-size: 1.05rem; font-weight: 700; color: #fff; }}
  .close-btn {{ background: transparent; border: none; color: var(--muted); font-size: 1.4rem; cursor: pointer; line-height: 1; }}
  .close-btn:hover {{ color: #fff; }}
  .diag-form {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }}
  .diag-input {{ flex: 1; min-width: 150px; padding: 9px 12px; border-radius: 8px; border: 1px solid var(--border-strong); background: rgba(0,0,0,0.4); color: #fff; font-size: 0.84rem; }}
  .diag-out {{ background: #080a10; border: 1px solid var(--border); border-radius: 10px; padding: 12px; font-family: monospace; font-size: 0.76rem; color: #cbd5e1; white-space: pre-wrap; word-break: break-word; max-height: 360px; overflow-y: auto; }}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div class="brand-row">
      <div class="brand-badge">SH</div>
      <div>
        <h1>SRM Student Hub Command Center</h1>
        <div class="sub-meta">
          <span>Admin: Lalit</span>
          <span>|</span>
          <span class="live-dot">Live Analytics</span>
          <span>|</span>
          <span id="istClock">--:--:-- IST</span>
        </div>
      </div>
    </div>
    <div class="header-actions">
      <button class="btn" id="autoRefreshBtn" onclick="toggleAutoRefresh()">Auto-Refresh: OFF</button>
      <button class="btn btn-accent" onclick="openEmailModal()">Bulk Email</button>
      <button class="btn btn-info" onclick="openDiagModal()">Portal Diag</button>
      <button class="btn" onclick="openDbModal()">DB Size</button>
      <button class="btn" onclick="exportCsv()">Export CSV</button>
      <button class="btn btn-accent" onclick="location.reload()">Refresh</button>
      <a class="btn" href="?key={admin_key}&format=json" target="_blank">JSON</a>
    </div>
  </div>

  <div class="stats-grid">
    <div class="stat-card">
      <div class="stat-head">
        <span class="stat-lbl">Total Registered</span>
        <svg class="stat-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>
      </div>
      <div class="stat-val">{total_users}</div>
      <div class="stat-sub">Avg Attendance: {avg_att}%</div>
    </div>
    <div class="stat-card">
      <div class="stat-head">
        <span class="stat-lbl">Active Today (IST)</span>
        <svg class="stat-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>
      </div>
      <div class="stat-val" style="color:var(--success)">{active_today}</div>
      <div class="stat-sub">Synced or opened today</div>
    </div>
    <div class="stat-card">
      <div class="stat-head">
        <span class="stat-lbl">Student Portal OK</span>
        <svg class="stat-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
      </div>
      <div class="stat-val" style="color:var(--info)">{portal_ok_cnt}</div>
      <div class="stat-sub">{portal_fail_cnt} failed / {portal_pend_cnt} pending</div>
    </div>
    <div class="stat-card">
      <div class="stat-head">
        <span class="stat-lbl">Academia OK</span>
        <svg class="stat-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 10v6M2 10l10-5 10 5-10 5z"/><path d="M6 12v5c3 3 9 3 12 0v-5"/></svg>
      </div>
      <div class="stat-val" style="color:var(--accent)">{acad_ok_cnt}</div>
      <div class="stat-sub">{both_ok_cnt} dual-portal synced</div>
    </div>
    <div class="stat-card">
      <div class="stat-head">
        <span class="stat-lbl">Class Chats</span>
        <svg class="stat-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
      </div>
      <div class="stat-val">{chat_msgs}</div>
      <div class="stat-sub">Wall Posts: {wall_posts}</div>
    </div>
  </div>

  <div class="micro-strip">
    <div class="micro-pill"><span>Marketplace</span><strong>{market_items}</strong></div>
    <div class="micro-pill"><span>Club Events</span><strong>{events}</strong></div>
    <div class="micro-pill"><span>Lost &amp; Found</span><strong>{lost_found}</strong></div>
    <div class="micro-pill"><span>Cab Sharing</span><strong>{cabs_count}</strong></div>
    <div class="micro-pill"><span>Music Tracks</span><strong>{music_tracks}</strong></div>
    <div class="micro-pill"><span>Projects</span><strong>{projects_count}</strong></div>
  </div>

  <div class="health-grid">
    <div class="health-card">
      <div class="health-top">
        <span class="health-title">Academia Auth Health</span>
        <span class="health-pct">{acad_pct}% Success</span>
      </div>
      <div class="progress-track">
        <div class="prog-ok" style="width:{round((acad_ok_cnt/p_denom)*100, 1)}%"></div>
        <div class="prog-fail" style="width:{round((acad_fail_cnt/p_denom)*100, 1)}%"></div>
        <div class="prog-pend" style="width:{round((acad_pend_cnt/p_denom)*100, 1)}%"></div>
      </div>
      <div class="health-legend">
        <span><i class="legend-dot" style="background:var(--success)"></i>Success: {acad_ok_cnt}</span>
        <span><i class="legend-dot" style="background:var(--danger)"></i>Failed: {acad_fail_cnt}</span>
        <span><i class="legend-dot" style="background:rgba(255,170,0,0.6)"></i>Pending: {acad_pend_cnt}</span>
      </div>
    </div>

    <div class="health-card">
      <div class="health-top">
        <span class="health-title">Student Portal Auth Health (sp.srmist.edu.in)</span>
        <span class="health-pct" style="color:var(--info)">{portal_pct}% Success</span>
      </div>
      <div class="progress-track">
        <div class="prog-ok" style="width:{round((portal_ok_cnt/p_denom)*100, 1)}%"></div>
        <div class="prog-fail" style="width:{round((portal_fail_cnt/p_denom)*100, 1)}%"></div>
        <div class="prog-pend" style="width:{round((portal_pend_cnt/p_denom)*100, 1)}%"></div>
      </div>
      <div class="health-legend">
        <span><i class="legend-dot" style="background:var(--success)"></i>Success: {portal_ok_cnt}</span>
        <span><i class="legend-dot" style="background:var(--danger)"></i>Failed: {portal_fail_cnt}</span>
        <span><i class="legend-dot" style="background:rgba(255,170,0,0.6)"></i>Pending: {portal_pend_cnt}</span>
        <span><i class="legend-dot" style="background:var(--info)"></i>Both: {both_ok_cnt} ({both_pct}%)</span>
      </div>
    </div>
  </div>

  <div class="controls-box">
    <div class="tabs">
      <button class="tab-btn active" onclick="switchTab('synced')">Recent Synced ({len(synced_users)})</button>
      <button class="tab-btn" onclick="switchTab('opened')">Recent Opened ({len(opened_users)})</button>
      <button class="tab-btn" onclick="switchTab('new')">New Registrations ({len(new_users)})</button>
      <button class="tab-btn" onclick="switchTab('failed')">Failed Logins ({len(failed_users)})</button>
    </div>

    <div class="filter-row">
      <div class="search-wrap">
        <svg class="search-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
        <input type="text" class="search-bar" id="searchInput" placeholder="Search Name, NetID, Register No, or Error..." oninput="renderList()">
      </div>
      <div class="chip-group">
        <button class="filter-chip active" data-filter="all" onclick="setStatusFilter('all', this)">All</button>
        <button class="filter-chip" data-filter="portal_success" onclick="setStatusFilter('portal_success', this)">Portal Success</button>
        <button class="filter-chip" data-filter="portal_failed" onclick="setStatusFilter('portal_failed', this)">Portal Failed</button>
        <button class="filter-chip" data-filter="acad_success" onclick="setStatusFilter('acad_success', this)">Academia Success</button>
        <button class="filter-chip" data-filter="both" onclick="setStatusFilter('both', this)">Both OK</button>
        <button class="filter-chip" data-filter="pending" onclick="setStatusFilter('pending', this)">Pending</button>
      </div>
    </div>
  </div>

  <div class="results-meta">
    <span id="resultsCount">Showing 0 students</span>
    <span>All timestamps in IST (Asia/Kolkata)</span>
  </div>

  <div id="usersContainer" class="user-list"></div>
</div>

<!-- Portal Diagnostic Modal -->
<div id="diagModal" class="modal-backdrop" onclick="if(event.target===this) closeDiagModal()">
  <div class="modal-box">
    <div class="modal-head">
      <div class="modal-title">Live Student Portal Diagnostic</div>
      <button class="close-btn" onclick="closeDiagModal()">&times;</button>
    </div>
    <div class="diag-form">
      <input type="text" id="diagNetId" class="diag-input" placeholder="Optional NetID (e.g. bl9209)">
      <input type="password" id="diagPwd" class="diag-input" placeholder="Optional Portal Password">
      <button class="btn btn-accent" onclick="runPortalDiag()">Run Diagnostic</button>
    </div>
    <div id="diagCaptchas" style="display:none; margin-bottom:10px; align-items:center; gap:10px;">
      <img id="diagCapImg" src="" style="border-radius:6px; border:1px solid var(--border); height:38px;">
      <span id="diagCapText" style="font-size:0.82rem; color:var(--accent); font-weight:700;"></span>
    </div>
    <pre id="diagOutput" class="diag-out">Click "Run Diagnostic" to test DNS, CRNN weights, and live sp.srmist.edu.in login flow.</pre>
  </div>
</div>

<!-- DB Size Modal -->
<div id="dbModal" class="modal-backdrop" onclick="if(event.target===this) closeDbModal()">
  <div class="modal-box">
    <div class="modal-head">
      <div class="modal-title">Database Storage Breakdown</div>
      <button class="close-btn" onclick="closeDbModal()">&times;</button>
    </div>
    <pre id="dbOutput" class="diag-out">Loading database storage details...</pre>
  </div>
</div>

<!-- Bulk Email Modal -->
<div id="emailModal" class="modal-backdrop" onclick="if(event.target===this) closeEmailModal()">
  <div class="modal-box" style="max-width:720px;">
    <div class="modal-head">
      <div class="modal-title">Bulk Email Blaster (Gmail SMTP / Resend)</div>
      <button class="close-btn" onclick="closeEmailModal()">&times;</button>
    </div>
    <div style="display:grid; gap:10px; margin-bottom:12px;">
      <select id="emailProvider" class="diag-input" onchange="onProviderChange()">
        <option value="apps_script">Google Apps Script (HTTPS — works on Render Free Tier)</option>
        <option value="gmail">Gmail SMTP (IPv4 465/587 — blocked on Render Free Tier)</option>
        <option value="resend">Resend API (requires verified custom domain)</option>
      </select>
      <div id="appsScriptHelp" style="background:rgba(108,92,231,0.1); border:1px solid rgba(108,92,231,0.35); border-radius:8px; padding:10px; font-size:0.75rem; color:#cbd5e1; line-height:1.45;">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:4px;">
          <strong style="color:#a29bfe;">Works on Render Free Tier (sends from srmstudenthub@gmail.com over HTTPS):</strong>
          <button type="button" class="btn" style="padding:4px 8px; font-size:0.72rem;" onclick="copyAppsScriptCode()">Copy Script Code</button>
        </div>
        1. Open <a href="https://script.google.com" target="_blank" style="color:#00cec9;">script.google.com</a> (signed in as srmstudenthub@gmail.com) &rarr; New Project.<br>
        2. Click <strong>Copy Script Code</strong>, paste it in, and click <strong>Deploy &rarr; New deployment &rarr; Web app</strong> (Execute as: <em>Me</em>, Who has access: <em>Anyone</em>).<br>
        3. Paste the <code>https://script.google.com/macros/s/.../exec</code> URL below.
      </div>
      <input type="password" id="emailApiKey" class="diag-input" placeholder="Paste Google Apps Script Web App URL (https://script.google.com/macros/s/.../exec)">
      <div style="display:flex; gap:8px; flex-wrap:wrap;">
        <input type="text" id="emailFrom" class="diag-input" placeholder="From (e.g. SRM Student Hub <hello@yourdomain.com>)">
        <input type="text" id="emailReplyTo" class="diag-input" placeholder="Reply-To (optional, e.g. srmstudenthub@gmail.com)">
      </div>
      <input type="text" id="emailSubject" class="diag-input" placeholder="Email Subject (e.g. Check out SRM Student Hub!)">
      <div>
        <div style="display:flex; justify-content:space-between; font-size:0.75rem; color:var(--muted); margin-bottom:4px;">
          <span>Student Emails (paste 1 per line, or comma/space separated)</span>
          <span id="emailCountBadge" style="color:var(--accent); font-weight:700;">0 valid emails</span>
        </div>
        <textarea id="emailListInput" class="diag-input" rows="4" style="width:100%; resize:vertical; font-family:monospace;" placeholder="student1@srmist.edu.in&#10;student2@srmist.edu.in" oninput="updateEmailCount()"></textarea>
      </div>
      <div>
        <div style="display:flex; justify-content:space-between; align-items:center; font-size:0.75rem; color:var(--muted); margin-bottom:4px;">
          <span>Custom Message</span>
          <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#cbd5e1;">
            <input type="checkbox" id="emailIsHtml"> Raw HTML mode
          </label>
        </div>
        <textarea id="emailBodyInput" class="diag-input" rows="5" style="width:100%; resize:vertical;" placeholder="Hey SRMites! Check out SRM Student Hub for attendance tracking, marks, notes, and campus updates: https://..."></textarea>
      </div>
      <div style="display:flex; gap:8px; justify-content:flex-end;">
        <button class="btn" onclick="sendBulkEmails(true)">Validate / Dry Run</button>
        <button class="btn btn-accent" id="sendBulkBtn" onclick="sendBulkEmails(false)">Send Bulk Email</button>
      </div>
    </div>
    <div id="emailLiveBox" style="display:none; margin-bottom:10px; background:#0b0e17; border:1px solid var(--border-strong); border-radius:10px; padding:10px 12px;">
      <div style="display:flex; justify-content:space-between; align-items:center; font-size:0.78rem; margin-bottom:6px;">
        <span id="emailCurrentTarget" style="color:#00cec9; font-weight:700; font-family:monospace;">Starting...</span>
        <span id="emailLiveCounts" style="color:#cbd5e1; font-weight:600;">0 sent &bull; 0 failed</span>
      </div>
      <div style="width:100%; height:7px; background:rgba(255,255,255,0.08); border-radius:999px; overflow:hidden;">
        <div id="emailProgressBar" style="width:0%; height:100%; background:linear-gradient(90deg,#6c5ce7,#00cec9); transition:width 0.12s linear;"></div>
      </div>
    </div>
    <pre id="emailOutput" class="diag-out">Paste student emails, enter your message, and click "Validate / Dry Run" or "Send Bulk Email".</pre>
  </div>
</div>

<script>
  const adminData = {json_str};
  const ADMIN_KEY = {safe_key};
  let currentTab = 'synced';
  let statusFilter = 'all';
  let autoRefreshTimer = null;

  function escHtml(str) {{
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }}

  function parseUtcDate(ts) {{
    if (!ts || ts === 'Never') return null;
    let s = String(ts).trim();
    if (/^\\d{{4}}-\\d{{2}}-\\d{{2}}T/.test(s) && !s.endsWith('Z') && !/[+-]\\d{{2}}:?\\d{{2}}$/.test(s)) {{
      s += 'Z';
    }}
    const d = new Date(s);
    return isNaN(d.getTime()) ? null : d;
  }}

  function formatTimestamp(ts) {{
    if (!ts || ts === 'Never') return 'Never';
    const d = parseUtcDate(ts);
    if (!d) return ts;
    try {{
      return d.toLocaleString('en-IN', {{
        timeZone: 'Asia/Kolkata',
        year: 'numeric', month: 'short', day: 'numeric',
        hour: '2-digit', minute: '2-digit', second: '2-digit'
      }});
    }} catch(e) {{
      return ts;
    }}
  }}

  function formatRelative(ts) {{
    const d = parseUtcDate(ts);
    if (!d) return '';
    const diffSec = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
    if (diffSec < 60) return diffSec + 's ago';
    if (diffSec < 3600) return Math.floor(diffSec / 60) + 'm ago';
    if (diffSec < 86400) return Math.floor(diffSec / 3600) + 'h ago';
    return Math.floor(diffSec / 86400) + 'd ago';
  }}

  function updateIstClock() {{
    const el = document.getElementById('istClock');
    if (el) {{
      el.textContent = new Date().toLocaleTimeString('en-IN', {{ timeZone: 'Asia/Kolkata', hour12: true }}) + ' IST';
    }}
  }}
  updateIstClock();
  setInterval(updateIstClock, 1000);

  function toggleAutoRefresh() {{
    const btn = document.getElementById('autoRefreshBtn');
    if (autoRefreshTimer) {{
      clearInterval(autoRefreshTimer);
      autoRefreshTimer = null;
      btn.textContent = 'Auto-Refresh: OFF';
      btn.classList.remove('btn-active');
    }} else {{
      autoRefreshTimer = setInterval(() => location.reload(), 30000);
      btn.textContent = 'Auto-Refresh: ON (30s)';
      btn.classList.add('btn-active');
    }}
  }}

  function switchTab(tab) {{
    currentTab = tab;
    const map = ['synced', 'opened', 'new', 'failed'];
    document.querySelectorAll('.tab-btn').forEach((b, i) => {{
      b.classList.toggle('active', map[i] === tab);
    }});
    renderList();
  }}

  function setStatusFilter(filter, btn) {{
    statusFilter = filter;
    document.querySelectorAll('.filter-chip').forEach(c => c.classList.remove('active'));
    if (btn) btn.classList.add('active');
    renderList();
  }}

  function getFilteredList() {{
    let list = [];
    if (currentTab === 'synced') list = adminData.recent_synced_users || [];
    else if (currentTab === 'opened') list = adminData.recent_opened_users || [];
    else if (currentTab === 'new') list = adminData.recent_new_users || [];
    else if (currentTab === 'failed') list = adminData.recent_failed_users || [];

    if (statusFilter !== 'all') {{
      list = list.filter(u => {{
        const ps = (u.portal_status || 'Pending').toLowerCase();
        const as = (u.academia_status || 'Pending').toLowerCase();
        if (statusFilter === 'portal_success') return ps === 'success';
        if (statusFilter === 'portal_failed') return ps === 'failed';
        if (statusFilter === 'acad_success') return as === 'success';
        if (statusFilter === 'both') return ps === 'success' && as === 'success';
        if (statusFilter === 'pending') return ps === 'pending' && as === 'pending';
        return true;
      }});
    }}

    const q = (document.getElementById('searchInput').value || '').trim().toLowerCase();
    if (q) {{
      list = list.filter(u =>
        (u.name && u.name.toLowerCase().includes(q)) ||
        (u.net_id && u.net_id.toLowerCase().includes(q)) ||
        (u.register_no && u.register_no.toLowerCase().includes(q)) ||
        (u.portal_error && u.portal_error.toLowerCase().includes(q)) ||
        (u.academia_error && u.academia_error.toLowerCase().includes(q))
      );
    }}
    return list;
  }}

  function renderList() {{
    const container = document.getElementById('usersContainer');
    const countEl = document.getElementById('resultsCount');
    const list = getFilteredList();
    if (countEl) countEl.textContent = `Showing ${{list.length}} student${{list.length === 1 ? '' : 's'}}`;

    if (!list.length) {{
      container.innerHTML = '<div style="grid-column:1/-1; text-align:center; padding:36px; color:var(--muted); background:var(--card); border:1px solid var(--border); border-radius:14px;">No matching students found.</div>';
      return;
    }}

    container.innerHTML = list.map(u => {{
      const acadStatus = u.academia_status || 'Pending';
      const portalStatus = u.portal_status || 'Pending';
      const acadClass = acadStatus.toLowerCase();
      const portalClass = portalStatus.toLowerCase();

      const acadTime = u.academia_login_at ? `<span class="status-time">${{formatTimestamp(u.academia_login_at)}}</span>` : '';
      const portalTime = u.portal_login_at ? `<span class="status-time">${{formatTimestamp(u.portal_login_at)}}</span>` : '';
      const acadErr = (acadClass === 'failed' && u.academia_error) ? `<div class="status-err">Error: ${{escHtml(u.academia_error)}}</div>` : '';
      const portalErr = (portalClass === 'failed' && u.portal_error) ? `<div class="status-err">Error: ${{escHtml(u.portal_error)}}</div>` : '';

      const attVal = Number(u.overall_attendance || 0);
      let attPill = '';
      if (attVal > 0) {{
        const attCls = attVal >= 75 ? 'pill-att-good' : (attVal >= 65 ? 'pill-att-warn' : 'pill-att-low');
        attPill = `<span class="pill ${{attCls}}">${{attVal.toFixed(1)}}% Att</span>`;
      }}
      const cgpaVal = Number(u.est_cgpa || 0);
      const cgpaPill = cgpaVal > 0 ? `<span class="pill">${{cgpaVal.toFixed(2)}} CGPA</span>` : '';
      const rel = formatRelative(u.timestamp);

      return `
        <div class="user-card">
          <div class="user-top">
            <div class="user-name">${{escHtml(u.name || 'Unknown')}}</div>
            <div class="user-pills">
              ${{attPill}}
              ${{cgpaPill}}
              <span class="pill">${{escHtml(u.register_no || 'N/A')}}</span>
              <span class="pill" style="color:var(--accent);">${{escHtml(u.net_id ? u.net_id.toUpperCase() : '')}}</span>
            </div>
          </div>
          <div class="user-time">
            <span>Activity: <strong style="color:#e2e8f0;">${{formatTimestamp(u.timestamp)}}</strong></span>
            ${{rel ? `<span class="rel-time">${{rel}}</span>` : ''}}
          </div>
          <div class="status-section">
            <div class="status-badge ${{acadClass}}">
              <span class="status-indicator"></span>
              <span><strong>Academia:</strong> ${{escHtml(acadStatus)}}</span>
              ${{acadTime}}
              ${{acadErr}}
            </div>
            <div class="status-badge ${{portalClass}}">
              <span class="status-indicator"></span>
              <span><strong>Student Portal:</strong> ${{escHtml(portalStatus)}}</span>
              ${{portalTime}}
              ${{portalErr}}
            </div>
          </div>
        </div>
      `;
    }}).join('');
  }}

  function exportCsv() {{
    const list = getFilteredList();
    if (!list.length) return alert('No rows to export.');
    const headers = ['Name', 'Register No', 'NetID', 'Attendance %', 'Est CGPA', 'Activity (IST)', 'Academia Status', 'Academia Login (IST)', 'Portal Status', 'Portal Login (IST)', 'Portal Error'];
    const rows = list.map(u => [
      u.name || '', u.register_no || '', (u.net_id || '').toUpperCase(),
      u.overall_attendance || 0, u.est_cgpa || 0,
      formatTimestamp(u.timestamp),
      u.academia_status || 'Pending', formatTimestamp(u.academia_login_at),
      u.portal_status || 'Pending', formatTimestamp(u.portal_login_at),
      (u.portal_error || '').replace(/[\\r\\n]+/g, ' ')
    ].map(v => `"${{String(v).replace(/"/g, '""')}}"`).join(','));
    const csv = [headers.join(','), ...rows].join('\\n');
    const blob = new Blob([csv], {{ type: 'text/csv;charset=utf-8;' }});
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `srm_hub_users_${{currentTab}}_${{new Date().toISOString().slice(0,10)}}.csv`;
    a.click();
  }}

  function openDiagModal() {{ document.getElementById('diagModal').classList.add('open'); }}
  function closeDiagModal() {{ document.getElementById('diagModal').classList.remove('open'); }}
  async function runPortalDiag() {{
    const out = document.getElementById('diagOutput');
    const capWrap = document.getElementById('diagCaptchas');
    out.textContent = 'Running live portal diagnostic against sp.srmist.edu.in...';
    capWrap.style.display = 'none';
    const netid = document.getElementById('diagNetId').value.trim();
    const pwd = document.getElementById('diagPwd').value;
    try {{
      const resp = await fetch('/api/admin/portal_diag', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ key: ADMIN_KEY, netid: netid || undefined, pwd: pwd || undefined }})
      }});
      const data = await resp.json();
      if (data.captcha_b64) {{
        document.getElementById('diagCapImg').src = 'data:image/png;base64,' + data.captcha_b64;
        document.getElementById('diagCapText').textContent = 'CRNN Solved: ' + (data.solved_captcha || 'N/A');
        capWrap.style.display = 'flex';
        delete data.captcha_b64;
      }}
      out.textContent = JSON.stringify(data, null, 2);
    }} catch (e) {{
      out.textContent = 'Diagnostic request failed: ' + e;
    }}
  }}

  function openDbModal() {{
    document.getElementById('dbModal').classList.add('open');
    loadDbSize();
  }}
  function closeDbModal() {{ document.getElementById('dbModal').classList.remove('open'); }}

  function openEmailModal() {{
    document.getElementById('emailModal').classList.add('open');
    onProviderChange();
    updateEmailCount();
  }}
  function closeEmailModal() {{ document.getElementById('emailModal').classList.remove('open'); }}

  function copyAppsScriptCode() {{
    const code = 'function doPost(e) {{\\n  var d = JSON.parse(e.postData.contents);\\n  MailApp.sendEmail({{\\n    to: d.to,\\n    subject: d.subject,\\n    htmlBody: d.htmlBody || d.body,\\n    name: d.name || "SRM Student Hub",\\n    replyTo: d.replyTo || "srmstudenthub@gmail.com"\\n  }});\\n  return ContentService.createTextOutput(JSON.stringify({{ok:true}})).setMimeType(ContentService.MimeType.JSON);\\n}}';
    navigator.clipboard.writeText(code).then(() => alert('Apps Script code copied! Paste it at script.google.com and Deploy as Web App (Anyone).'));
  }}

  function updateEmailCount() {{
    const raw = document.getElementById('emailListInput').value || '';
    const tokens = raw.split(/[\\s,;]+/).map(t => t.trim().replace(/^[<>"'()\\[\\]]+|[<>"'()\\[\\]]+$/g, '').toLowerCase()).filter(Boolean);
    const emailRe = /^[a-z0-9._%+\\-]+@[a-z0-9.\\-]+\\.[a-z]{{2,}}$/;
    const unique = new Set(tokens.filter(t => emailRe.test(t)));
    document.getElementById('emailCountBadge').textContent = unique.size + ' valid unique emails';
  }}

  function onProviderChange() {{
    const p = document.getElementById('emailProvider').value;
    const keyInput = document.getElementById('emailApiKey');
    const fromInput = document.getElementById('emailFrom');
    const helpBox = document.getElementById('appsScriptHelp');
    helpBox.style.display = (p === 'apps_script') ? 'block' : 'none';
    if (p === 'apps_script') {{
      keyInput.type = 'text';
      keyInput.placeholder = 'Paste Google Apps Script Web App URL (https://script.google.com/macros/s/.../exec)';
      fromInput.value = 'SRM Student Hub <srmstudenthub@gmail.com>';
    }} else if (p === 'gmail') {{
      keyInput.type = 'password';
      keyInput.placeholder = 'Paste 16-char Google App Password (or set GMAIL_APP_PASSWORD env var)';
      if (!fromInput.value || fromInput.value.includes('onboarding@resend.dev')) {{
        fromInput.value = 'SRM Student Hub <srmstudenthub@gmail.com>';
      }}
    }} else {{
      keyInput.type = 'password';
      keyInput.placeholder = {json.dumps(resend_placeholder)};
    }}
  }}

  async function sendBulkEmails(dryRun) {{
    const out = document.getElementById('emailOutput');
    const btn = document.getElementById('sendBulkBtn');
    const liveBox = document.getElementById('emailLiveBox');
    const curTarget = document.getElementById('emailCurrentTarget');
    const liveCounts = document.getElementById('emailLiveCounts');
    const progBar = document.getElementById('emailProgressBar');

    const payload = {{
      key: ADMIN_KEY,
      provider: document.getElementById('emailProvider').value,
      api_key: document.getElementById('emailApiKey').value.trim(),
      from_email: document.getElementById('emailFrom').value.trim(),
      reply_to: document.getElementById('emailReplyTo').value.trim(),
      subject: document.getElementById('emailSubject').value.trim(),
      emails: document.getElementById('emailListInput').value,
      message: document.getElementById('emailBodyInput').value,
      is_html: document.getElementById('emailIsHtml').checked,
      dry_run: !!dryRun,
      stream: !dryRun
    }};

    btn.disabled = true;
    if (dryRun) {{
      liveBox.style.display = 'none';
      out.textContent = 'Validating recipient list...';
      try {{
        const resp = await fetch('/api/admin/send_bulk_email', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify(payload)
        }});
        const data = await resp.json();
        out.textContent = JSON.stringify(data, null, 2);
      }} catch (e) {{
        out.textContent = 'Request failed: ' + e;
      }} finally {{
        btn.disabled = false;
      }}
      return;
    }}

    liveBox.style.display = 'block';
    progBar.style.width = '0%';
    curTarget.textContent = 'Connecting...';
    liveCounts.textContent = '0 sent \u2022 0 failed';
    out.textContent = '';

    try {{
      const resp = await fetch('/api/admin/send_bulk_email', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify(payload)
      }});
      const ctype = resp.headers.get('content-type') || '';
      if (!ctype.includes('text/event-stream')) {{
        const errData = await resp.json();
        out.textContent = JSON.stringify(errData, null, 2);
        curTarget.textContent = 'Error';
        return;
      }}
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      while (true) {{
        const {{ value, done }} = await reader.read();
        if (done) break;
        buf += decoder.decode(value, {{ stream: true }});
        const lines = buf.split('\\n');
        buf = lines.pop() || '';
        for (const line of lines) {{
          if (!line.startsWith('data: ')) continue;
          let ev = null;
          try {{ ev = JSON.parse(line.slice(6)); }} catch(_) {{ continue; }}
          if (ev.type === 'info') {{
            curTarget.textContent = ev.message;
            out.textContent += ev.message + '\\n';
          }} else if (ev.type === 'sending') {{
            const pct = Math.round(((ev.index - 1) / Math.max(1, ev.total)) * 100);
            progBar.style.width = pct + '%';
            curTarget.textContent = 'Sending [' + ev.index + '/' + ev.total + ']: ' + ev.email;
            liveCounts.textContent = ev.sent + ' sent \u2022 ' + ev.failed + ' failed';
          }} else if (ev.type === 'sent') {{
            const pct = Math.round((ev.index / Math.max(1, ev.total)) * 100);
            progBar.style.width = pct + '%';
            liveCounts.textContent = ev.sent + ' sent \u2022 ' + ev.failed + ' failed';
            out.textContent += '\u2705 [' + ev.index + '/' + ev.total + '] Sent -> ' + ev.email + '\\n';
            out.scrollTop = out.scrollHeight;
          }} else if (ev.type === 'error_item') {{
            const pct = Math.round((ev.index / Math.max(1, ev.total)) * 100);
            progBar.style.width = pct + '%';
            liveCounts.textContent = ev.sent + ' sent \u2022 ' + ev.failed + ' failed';
            out.textContent += '\u274c [' + ev.index + '/' + ev.total + '] Failed -> ' + ev.email + ' (' + ev.error + ')\\n';
            out.scrollTop = out.scrollHeight;
          }} else if (ev.type === 'fatal') {{
            curTarget.textContent = 'Failed';
            out.textContent += '\\nERROR: ' + ev.error + '\\n';
          }} else if (ev.type === 'done') {{
            progBar.style.width = '100%';
            curTarget.textContent = 'Completed! ' + ev.sent_count + ' sent, ' + ev.failed_count + ' failed';
            liveCounts.textContent = ev.sent_count + ' sent \u2022 ' + ev.failed_count + ' failed';
            out.textContent += '\\n--- DONE: ' + ev.sent_count + '/' + ev.total_valid + ' sent ---';
            out.scrollTop = out.scrollHeight;
          }}
        }}
      }}
    }} catch (e) {{
      curTarget.textContent = 'Connection error';
      out.textContent += '\\nRequest failed: ' + e;
    }} finally {{
      btn.disabled = false;
    }}
  }}
  async function loadDbSize() {{
    const out = document.getElementById('dbOutput');
    out.textContent = 'Fetching database table sizes...';
    try {{
      const resp = await fetch('/api/admin/db_size');
      const data = await resp.json();
      out.textContent = JSON.stringify(data, null, 2);
    }} catch (e) {{
      out.textContent = 'Failed to load DB size: ' + e;
    }}
  }}

  renderList();
</script>
</body>
</html>"""


@app.route('/admin', methods=['GET'])
@app.route('/api/admin/stats', methods=['GET'])
def admin_stats():
    secret_key = request.args.get('key')
    valid_key = os.environ.get('ADMIN_SECRET_KEY', 'lalitadmin123')
    
    is_html_req = ('text/html' in request.headers.get('Accept', '') or request.path == '/admin') and request.args.get('format', '').lower() != 'json'
    
    if secret_key != valid_key:
        if is_html_req:
            err_msg = "Invalid Admin Key. Please try again." if secret_key else None
            return render_admin_login(error=err_msg), 401 if secret_key else 200
        return jsonify({"error": "Unauthorized. Invalid Admin Key."}), 403
        
    conn = get_db()
    cur = conn.cursor()
    
    # Get total registered students
    cur.execute("SELECT COUNT(*) FROM students")
    total_users = cur.fetchone()[0]
    
    # Compute IST today's midnight in UTC so "Active Today" matches Indian calendar day
    ist_now = datetime.utcnow() + timedelta(hours=5, minutes=30)
    ist_midnight_utc = (ist_now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(hours=5, minutes=30)).isoformat()
    if DATABASE_URL:
        cur.execute("SELECT COUNT(*) FROM students WHERE synced_at >= %s OR last_opened_at >= %s", (ist_midnight_utc, ist_midnight_utc))
    else:
        cur.execute("SELECT COUNT(*) FROM students WHERE synced_at >= ? OR last_opened_at >= ?", (ist_midnight_utc, ist_midnight_utc))
    active_today = cur.fetchone()[0]

    # Portal & Academia health breakdown across all registered students
    portal_ok_cnt = portal_fail_cnt = portal_pend_cnt = 0
    acad_ok_cnt = acad_fail_cnt = acad_pend_cnt = 0
    both_ok_cnt = 0
    avg_att = 0.0
    try:
        cur.execute("""
            SELECT
                SUM(CASE WHEN COALESCE(academia_status, CASE WHEN synced_at IS NOT NULL THEN 'Success' ELSE 'Pending' END) = 'Success' THEN 1 ELSE 0 END),
                SUM(CASE WHEN academia_status = 'Failed' THEN 1 ELSE 0 END),
                SUM(CASE WHEN COALESCE(academia_status, CASE WHEN synced_at IS NOT NULL THEN 'Success' ELSE 'Pending' END) = 'Pending' THEN 1 ELSE 0 END),
                SUM(CASE WHEN COALESCE(portal_status, CASE WHEN overall_attendance > 0 THEN 'Success' ELSE 'Pending' END) = 'Success' THEN 1 ELSE 0 END),
                SUM(CASE WHEN portal_status = 'Failed' THEN 1 ELSE 0 END),
                SUM(CASE WHEN COALESCE(portal_status, CASE WHEN overall_attendance > 0 THEN 'Success' ELSE 'Pending' END) = 'Pending' THEN 1 ELSE 0 END),
                SUM(CASE WHEN COALESCE(academia_status, CASE WHEN synced_at IS NOT NULL THEN 'Success' ELSE 'Pending' END) = 'Success'
                          AND COALESCE(portal_status, CASE WHEN overall_attendance > 0 THEN 'Success' ELSE 'Pending' END) = 'Success' THEN 1 ELSE 0 END),
                AVG(CASE WHEN overall_attendance > 0 THEN overall_attendance ELSE NULL END)
            FROM students
        """)
        srow = cur.fetchone()
        if srow:
            acad_ok_cnt = int(srow[0] or 0)
            acad_fail_cnt = int(srow[1] or 0)
            acad_pend_cnt = int(srow[2] or 0)
            portal_ok_cnt = int(srow[3] or 0)
            portal_fail_cnt = int(srow[4] or 0)
            portal_pend_cnt = int(srow[5] or 0)
            both_ok_cnt = int(srow[6] or 0)
            avg_att = round(float(srow[7] or 0.0), 1)
    except Exception:
        pass

    def fetch_users(order_by, where_extra="", limit=200):
        try:
            where_clause = f"WHERE {order_by} IS NOT NULL"
            if where_extra:
                where_clause += f" AND ({where_extra})"
            sql = f"""
                SELECT name, register_no, net_id, {order_by},
                       COALESCE(academia_status, CASE WHEN synced_at IS NOT NULL THEN 'Success' ELSE 'Pending' END),
                       CASE
                           WHEN academia_login_at IS NOT NULL THEN academia_login_at
                           WHEN academia_status = 'Success' OR (academia_status IS NULL AND synced_at IS NOT NULL) THEN synced_at
                           ELSE ''
                       END,
                       COALESCE(academia_error, ''),
                       COALESCE(portal_status, CASE WHEN overall_attendance > 0 THEN 'Success' ELSE 'Pending' END),
                       CASE
                           WHEN portal_login_at IS NOT NULL THEN portal_login_at
                           WHEN portal_status = 'Success' OR (portal_status IS NULL AND overall_attendance > 0) THEN synced_at
                           ELSE ''
                       END,
                       COALESCE(portal_error, ''),
                       COALESCE(overall_attendance, 0),
                       COALESCE(est_cgpa, 0)
                FROM students
                {where_clause}
                ORDER BY {order_by} DESC
                LIMIT {limit}
            """
            cur.execute(sql)
            users = []
            for r in cur.fetchall():
                name = r[0] or 'Unknown'
                net_id = r[2] or ''
                reg_no = r[1]
                if not reg_no:
                    reg_no = net_id.upper() if net_id else 'N/A'
                users.append({
                    "name": name,
                    "register_no": reg_no,
                    "net_id": net_id,
                    "timestamp": r[3] or "Never",
                    "academia_status": r[4] or "Pending",
                    "academia_login_at": r[5] or "",
                    "academia_error": r[6] or "",
                    "portal_status": r[7] or "Pending",
                    "portal_login_at": r[8] or "",
                    "portal_error": r[9] or "",
                    "overall_attendance": round(float(r[10] or 0), 2),
                    "est_cgpa": round(float(r[11] or 0), 2),
                })
            return users
        except Exception as e:
            return [{"name": "Error", "register_no": str(e), "net_id": "", "timestamp": "", "academia_status": "Error", "portal_status": "Error"}]

    recent_new_users = fetch_users('created_at')
    recent_synced_users = fetch_users('synced_at')
    recent_opened_users = fetch_users('last_opened_at')
    recent_failed_users = fetch_users('COALESCE(portal_login_at, academia_login_at, synced_at, last_opened_at)', where_extra="portal_status = 'Failed' OR academia_status = 'Failed'")
    
    def get_count(table):
        try:
            cur.execute(f"SELECT COUNT(*) FROM {table}")
            return cur.fetchone()[0]
        except:
            return 0

    result_data = {
        "status": "success",
        "admin": "Lalit",
        "total_users": total_users,
        "active_today": active_today,
        "avg_attendance": avg_att,
        "academia_success_count": acad_ok_cnt,
        "academia_failed_count": acad_fail_cnt,
        "academia_pending_count": acad_pend_cnt,
        "portal_success_count": portal_ok_cnt,
        "portal_failed_count": portal_fail_cnt,
        "portal_pending_count": portal_pend_cnt,
        "both_success_count": both_ok_cnt,
        "recent_new_users": recent_new_users,
        "recent_synced_users": recent_synced_users,
        "recent_opened_users": recent_opened_users,
        "recent_failed_users": recent_failed_users,
        "total_chat_messages": get_count('class_chats'),
        "total_marketplace_items": get_count('marketplace'),
        "total_events": get_count('club_events'),
        "total_lost_and_found": get_count('lost_found'),
        "total_wall_posts": get_count('campus_wall'),
        "total_cabs": get_count('cab_sharing'),
        "total_music_tracks": get_count('music_hub'),
        "total_projects": get_count('projects')
    }

    cur.close()
    conn.close()

    if is_html_req:
        return render_admin_dashboard(result_data, secret_key)
    return jsonify(result_data)

def _find_theme_media(stem):
    """Return relative URL for the first existing theme video clip matching stem."""
    for folder in ('video', 'audio'):
        for ext in ('mp4', 'webm'):
            rel = f'{folder}/{stem}.{ext}'
            if os.path.isfile(rel):
                return f'/{rel}'
    return None

# ================= BITCHORD RUNTIME BRIDGE, PROXY & AUTH API =================
import hashlib
import hmac
import http.cookiejar
import ipaddress
import socket
import struct
import mimetypes
from requests.adapters import HTTPAdapter
from urllib3.poolmanager import PoolManager
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.util import connection as _u3_conn
from urllib3.util.retry import Retry


class _BcNoCookiePolicy(http.cookiejar.DefaultCookiePolicy):
    """Prevent shared upstream pool from storing or leaking Set-Cookie headers."""

    def set_ok(self, cookie, request):
        return False


def _bc_ipv4_create_connection(address, timeout=_u3_conn._DEFAULT_TIMEOUT, source_address=None, socket_options=None):
    """Prefer IPv4 so youtubei/v1/player and googlevideo.com use one consistent egress IP."""
    host, port = address
    if host.startswith('['):
        host = host.strip('[]')
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        infos = []
    if not infos:
        return _u3_conn.create_connection(address, timeout=timeout, source_address=source_address, socket_options=socket_options)
    last_err = None
    for af, socktype, proto, _, sa in infos:
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            _u3_conn._set_socket_options(sock, socket_options)
            if timeout is not _u3_conn._DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                sock.close()
    if last_err is not None:
        raise last_err
    return _u3_conn.create_connection(address, timeout=timeout, source_address=source_address, socket_options=socket_options)


class _BcHTTPConn(HTTPConnection):
    def _new_conn(self):
        return _bc_ipv4_create_connection(
            (self._dns_host, self.port),
            self.timeout,
            source_address=self.source_address,
            socket_options=self.socket_options,
        )


class _BcHTTPSConn(HTTPSConnection):
    def _new_conn(self):
        return _bc_ipv4_create_connection(
            (self._dns_host, self.port),
            self.timeout,
            source_address=self.source_address,
            socket_options=self.socket_options,
        )


class _BcHTTPPool(HTTPConnectionPool):
    ConnectionCls = _BcHTTPConn


class _BcHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _BcHTTPSConn


class _BcIPv4Adapter(HTTPAdapter):
    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        pm = PoolManager(num_pools=connections, maxsize=maxsize, block=block, **pool_kwargs)
        pm.pool_classes_by_scheme = {'http': _BcHTTPPool, 'https': _BcHTTPSPool}
        self.poolmanager = pm


_BC_HTTP = requests.Session()
_BC_HTTP.cookies.set_policy(_BcNoCookiePolicy())
_bc_retry = Retry(
    total=2,
    connect=2,
    read=1,
    status=0,
    backoff_factor=0.25,
    allowed_methods=frozenset(['GET', 'HEAD', 'OPTIONS', 'POST']),
)
_bc_adapter = _BcIPv4Adapter(pool_connections=16, pool_maxsize=32, max_retries=_bc_retry)
_BC_HTTP.mount('https://', _bc_adapter)
_BC_HTTP.mount('http://', _bc_adapter)

MUSIC_APP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'music_app')
_BC_SESSION_CACHE = {}
_BC_ACCOUNT_CACHE = {}
_BC_SPOTIFY_CACHE = {'web_player': None, 'tokens': {}}
_BC_PROXY_CACHE = {}
_BC_PROXY_CACHE_LOCK = threading.Lock()
_BC_IN_VISITOR = {'val': None, 'at': 0}
_BC_TV_CLIENT = {'val': None, 'at': 0}
_BC_DEFAULT_TV_CLIENT = ('861556708454-d6dlm3lh05idd8npek18k6be8ba3oc68.apps.googleusercontent.com', 'SboVhoG9s0rNafixCSGGKXAT')
_BC_ALLOWED_HOSTS = (
    'music.youtube.com', 'www.youtube.com', 'youtube.com', 's.youtube.com',
    'googlevideo.com', 'ytimg.com', 'ggpht.com', 'googleusercontent.com',
    'music.apple.com', 'amp-api.music.apple.com', 'itunes.apple.com',
    'mvod.itunes.apple.com', 'mzstatic.com',
    'lrclib.net', 'lrc.red', 'boidu.dev', 'binimum.org',
    'kugou.com', 'genius.com', 'paxsenix.org',
    'open.spotify.com', 'open.spotifycdn.com', 'api-partner.spotify.com', 'clienttoken.spotify.com',
    'api.bitchord.kushagrasingh.in',
    'discord.com', 'discordapp.com',
)
_BC_KNOWN_HASHES = {
    'libraryV3': '390c78e5b951029bad359785e69b07b536a509c581cbcd0aded5e5067f187455',
    'fetchPlaylist': '21ea11a6ac75a5f3e01fd365d29c18e0a4a8b7dc09f89bbb5d73910190c6acaf',
    'fetchLibraryTracks': '087278b20b743578a6262c2b0b4bcd20d879c503cc359a2285baf083ef944240',
    'canvas': '575138ab27cd5c1b3e54da54d0a7cc8d85485402de26340c2145f0f6bb5e7a9f',
    'searchTracks': 'b02683192a98dde7966b5e6655a79eeb62713eab703eda9902c932818dd52751',
    'profileAttributes': '08ffb4730af3746e04a8301396f20875dbbce10c75243803091a9274eacc8ac0',
}
_BC_KNOWN_SECRET = {'version': 12, 'codes': [107, 81, 49, 57, 67, 93, 87, 81, 69, 67, 40, 93, 48, 50, 46, 91, 94, 113, 41, 47]}


def _bc_is_safe_public_url(raw_url, allow_any_addon=False):
    try:
        parsed = urllib.parse.urlparse(raw_url)
    except Exception:
        return False, None
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return False, None
    host = parsed.hostname.lower()
    if host in ('localhost', '127.0.0.1', '::1') or host.endswith('.local'):
        return False, None
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
            return False, None
    except ValueError:
        if not allow_any_addon:
            if not any(host == d or host.endswith('.' + d) for d in _BC_ALLOWED_HOSTS):
                return False, None
        try:
            for info in socket.getaddrinfo(host, None, socket.AF_UNSPEC):
                addr = info[4][0].split('%')[0]
                ip_obj = ipaddress.ip_address(addr)
                if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
                    return False, None
        except Exception:
            pass
    return True, parsed


def _bc_get_sid(create=False):
    sid = request.cookies.get('bc_sid') or request.headers.get('X-BC-SID') or ''
    if sid and len(sid) >= 16:
        return sid, False
    if create:
        return uuid.uuid4().hex + uuid.uuid4().hex[:8], True
    return None, False


def _bc_attach_sid(resp, sid, created):
    if created and sid:
        resp.set_cookie('bc_sid', sid, max_age=365 * 24 * 3600, httponly=True, samesite='Lax', path='/')
    return resp


def _bc_load_session(sid):
    if not sid:
        return {}
    if sid in _BC_SESSION_CACHE:
        return dict(_BC_SESSION_CACHE[sid])
    conn = get_db()
    cur = conn.cursor()
    try:
        if DATABASE_URL:
            cur.execute("SELECT sid, yt_cookie, yt_oauth, yt_connected, yt_selected_channel, sp_dc, sp_connected, discord_token, discord_connected, discord_enabled FROM bc_sessions WHERE sid = %s", (sid,))
        else:
            cur.execute("SELECT sid, yt_cookie, yt_oauth, yt_connected, yt_selected_channel, sp_dc, sp_connected, discord_token, discord_connected, discord_enabled FROM bc_sessions WHERE sid = ?", (sid,))
        row = cur.fetchone()
        if not row:
            return {}
        data = {
            'sid': row[0],
            'yt_cookie': row[1],
            'yt_oauth': row[2],
            'yt_connected': bool(row[3]) if row[3] is not None else True,
            'yt_selected_channel': row[4],
            'sp_dc': row[5],
            'sp_connected': bool(row[6]) if row[6] is not None else True,
            'discord_token': row[7],
            'discord_connected': bool(row[8]),
            'discord_enabled': bool(row[9]),
        }
        _BC_SESSION_CACHE[sid] = data
        return dict(data)
    except Exception:
        return {}
    finally:
        cur.close()
        conn.close()


def _bc_save_session(sid, **updates):
    if not sid:
        return {}
    current = _bc_load_session(sid)
    current.setdefault('sid', sid)
    current.setdefault('yt_cookie', None)
    current.setdefault('yt_oauth', None)
    current.setdefault('yt_connected', True)
    current.setdefault('yt_selected_channel', None)
    current.setdefault('sp_dc', None)
    current.setdefault('sp_connected', True)
    current.setdefault('discord_token', None)
    current.setdefault('discord_connected', False)
    current.setdefault('discord_enabled', False)
    current.update(updates)
    _BC_SESSION_CACHE[sid] = dict(current)
    conn = get_db()
    cur = conn.cursor()
    try:
        vals = (
            sid,
            current['yt_cookie'],
            current['yt_oauth'],
            1 if current['yt_connected'] else 0,
            current['yt_selected_channel'],
            current['sp_dc'],
            1 if current['sp_connected'] else 0,
            current['discord_token'],
            1 if current['discord_connected'] else 0,
            1 if current['discord_enabled'] else 0,
            datetime.utcnow().isoformat(),
        )
        if DATABASE_URL:
            cur.execute("""
                INSERT INTO bc_sessions (sid, yt_cookie, yt_oauth, yt_connected, yt_selected_channel, sp_dc, sp_connected, discord_token, discord_connected, discord_enabled, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (sid) DO UPDATE SET
                    yt_cookie = EXCLUDED.yt_cookie, yt_oauth = EXCLUDED.yt_oauth, yt_connected = EXCLUDED.yt_connected,
                    yt_selected_channel = EXCLUDED.yt_selected_channel, sp_dc = EXCLUDED.sp_dc,
                    sp_connected = EXCLUDED.sp_connected, discord_token = EXCLUDED.discord_token,
                    discord_connected = EXCLUDED.discord_connected, discord_enabled = EXCLUDED.discord_enabled,
                    updated_at = EXCLUDED.updated_at
            """, vals)
        else:
            cur.execute("""
                INSERT INTO bc_sessions (sid, yt_cookie, yt_oauth, yt_connected, yt_selected_channel, sp_dc, sp_connected, discord_token, discord_connected, discord_enabled, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sid) DO UPDATE SET
                    yt_cookie = excluded.yt_cookie, yt_oauth = excluded.yt_oauth, yt_connected = excluded.yt_connected,
                    yt_selected_channel = excluded.yt_selected_channel, sp_dc = excluded.sp_dc,
                    sp_connected = excluded.sp_connected, discord_token = excluded.discord_token,
                    discord_connected = excluded.discord_connected, discord_enabled = excluded.discord_enabled,
                    updated_at = excluded.updated_at
            """, vals)
        conn.commit()
    except Exception:
        pass
    finally:
        cur.close()
        conn.close()
    return current


def _bc_extract_cookie_header(raw_text):
    if not raw_text:
        return ''
    txt = raw_text.strip()
    m = re.search(r"""(?:-H|-b|--cookie)\s+['"]?(?:Cookie:\s*)?([^'"\r\n]+)['"]?""", txt, re.IGNORECASE)
    if m:
        candidate = m.group(1).strip()
        if '=' in candidate:
            return candidate
    m2 = re.search(r"""['"]cookie['"]\s*:\s*['"]([^'"]+)['"]""", txt, re.IGNORECASE)
    if m2:
        return m2.group(1).strip()
    if txt.lower().startswith('cookie:'):
        return txt.split(':', 1)[1].strip()
    return txt


def _bc_cookie_map(cookie_str):
    out = {}
    for part in (cookie_str or '').split(';'):
        if '=' in part:
            k, v = part.split('=', 1)
            out[k.strip()] = v.strip()
    return out


def _bc_yt_signing_secret(cookie_str):
    cmap = _bc_cookie_map(cookie_str)
    for key in ('SAPISID', '__Secure-3PAPISID', '__Secure-1PAPISID', 'APISID'):
        if cmap.get(key):
            return cmap[key]
    return None


def _bc_sapisidhash(sapisid, origin='https://music.youtube.com'):
    ts = str(int(time.time()))
    digest = hashlib.sha1(f"{ts} {sapisid} {origin}".encode('utf-8')).hexdigest()
    tok = f"{ts}_{digest}"
    return f"SAPISIDHASH {tok} SAPISID1PHASH {tok} SAPISID3PHASH {tok}"


def _bc_cache_get(key, ttl):
    with _BC_PROXY_CACHE_LOCK:
        item = _BC_PROXY_CACHE.get(key)
        if item and time.time() - item['at'] < ttl:
            return item
    return None


def _bc_cache_set(key, status, headers, body):
    with _BC_PROXY_CACHE_LOCK:
        if len(_BC_PROXY_CACHE) > 96:
            oldest = sorted(_BC_PROXY_CACHE.items(), key=lambda kv: kv[1]['at'])[:32]
            for k, _ in oldest:
                _BC_PROXY_CACHE.pop(k, None)
        _BC_PROXY_CACHE[key] = {'status': status, 'headers': dict(headers), 'body': body, 'at': time.time()}


def _bc_get_in_visitor_data():
    now = time.time()
    if _BC_IN_VISITOR['val'] and now - _BC_IN_VISITOR['at'] < 3600:
        return _BC_IN_VISITOR['val']
    try:
        r = _BC_HTTP.post(
            'https://music.youtube.com/youtubei/v1/browse?alt=json&prettyPrint=false',
            headers={
                'Origin': 'https://music.youtube.com',
                'Referer': 'https://music.youtube.com/',
                'Accept-Language': 'en-IN,en;q=0.9',
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36',
            },
            json={
                'context': {'client': {'clientName': 'WEB_REMIX', 'clientVersion': '1.20260401.01.00', 'hl': 'en', 'gl': 'IN'}},
                'browseId': 'FEmusic_home',
            },
            timeout=10,
        )
        if r.ok:
            vd = ((r.json().get('responseContext') or {}).get('visitorData') or '').strip()
            if vd:
                _BC_IN_VISITOR['val'] = vd
                _BC_IN_VISITOR['at'] = now
                return vd
    except Exception:
        pass
    return _BC_IN_VISITOR['val']


def _bc_get_tv_client():
    now = time.time()
    if _BC_TV_CLIENT['val'] and now - _BC_TV_CLIENT['at'] < 21600:
        return _BC_TV_CLIENT['val']
    try:
        r = _BC_HTTP.get(
            'https://www.youtube.com/tv',
            headers={'User-Agent': 'Mozilla/5.0 (ChromiumStylePlatform) Cobalt/Version', 'Referer': 'https://www.youtube.com/tv', 'Accept-Language': 'en-IN,en;q=0.9'},
            timeout=10,
        )
        m = re.search(r'<script\s+id="base-js"\s+src="([^"]+)"', r.text)
        if m:
            js_url = 'https://www.youtube.com' + m.group(1) if m.group(1).startswith('/') else m.group(1)
            js_txt = _BC_HTTP.get(js_url, timeout=12).text
            m2 = re.search(r'clientId:"([^"]+)",[^"]*?:"([^"]+)"', js_txt)
            if m2:
                pair = (m2.group(1), m2.group(2))
                _BC_TV_CLIENT['val'] = pair
                _BC_TV_CLIENT['at'] = now
                return pair
    except Exception:
        pass
    return _BC_DEFAULT_TV_CLIENT


def _bc_ensure_oauth_token(sid):
    sess = _bc_load_session(sid)
    raw = sess.get('yt_oauth')
    if not raw:
        return None
    try:
        tok = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except Exception:
        return None
    access = tok.get('access_token')
    refresh_tok = tok.get('refresh_token')
    expires_at = float(tok.get('expires_at') or 0)
    if access and time.time() < expires_at - 90:
        return tok
    if not refresh_tok:
        return tok if access else None
    cid = tok.get('client_id') or _bc_get_tv_client()[0]
    csec = tok.get('client_secret') or _bc_get_tv_client()[1]
    try:
        r = _BC_HTTP.post(
            'https://www.youtube.com/o/oauth2/token',
            json={'client_id': cid, 'client_secret': csec, 'refresh_token': refresh_tok, 'grant_type': 'refresh_token'},
            timeout=12,
        )
        rj = r.json() if r.ok else {}
        if rj.get('access_token'):
            tok['access_token'] = rj['access_token']
            tok['expires_at'] = time.time() + int(rj.get('expires_in') or 3500)
            _bc_save_session(sid, yt_oauth=json.dumps(tok))
    except Exception:
        pass
    return tok


def _bc_yt_signed_fetch(url, method='GET', headers=None, body=None, cookie_str='', auth_user='0', page_id=None, origin='https://music.youtube.com', oauth_token=None):
    req_headers = dict(headers or {})
    req_headers.setdefault('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36')
    req_headers.setdefault('Accept-Language', 'en-IN,en;q=0.9')
    req_headers['Origin'] = origin
    req_headers['Referer'] = f"{origin}/"
    req_headers['X-Origin'] = origin
    if cookie_str:
        req_headers['Cookie'] = cookie_str
        secret = _bc_yt_signing_secret(cookie_str)
        if secret:
            req_headers['Authorization'] = _bc_sapisidhash(secret, origin)
        req_headers['X-Goog-AuthUser'] = str(auth_user or '0')
        if page_id:
            req_headers['X-Goog-PageId'] = page_id
        else:
            req_headers.pop('X-Goog-PageId', None)
    elif oauth_token:
        req_headers['Authorization'] = f"Bearer {oauth_token}"
        req_headers.pop('Cookie', None)
        req_headers.pop('X-Goog-PageId', None)
    return _BC_HTTP.request(method=method or 'GET', url=url, headers=req_headers, data=body, timeout=20, allow_redirects=True)


def _bc_renderers(root, key):
    found = []
    if isinstance(root, list):
        for item in root:
            found.extend(_bc_renderers(item, key))
    elif isinstance(root, dict):
        for k, v in root.items():
            if k == key and isinstance(v, dict):
                found.append(v)
            else:
                found.extend(_bc_renderers(v, key))
    return found


def _bc_find_string(root, key):
    if isinstance(root, list):
        for item in root:
            val = _bc_find_string(item, key)
            if val:
                return val
    elif isinstance(root, dict):
        for k, v in root.items():
            if k == key and isinstance(v, str) and v:
                return v
            val = _bc_find_string(v, key)
            if val:
                return val
    return None


def _bc_runs_text(node):
    if not isinstance(node, dict):
        return ''
    if isinstance(node.get('runs'), list):
        return ''.join(r.get('text', '') for r in node['runs'] if isinstance(r, dict))
    return str(node.get('simpleText') or '')


def _bc_yt_music_post(endpoint, cookie_str, auth_user='0', page_id=None):
    payload = json.dumps({
        'context': {'client': {'clientName': 'WEB_REMIX', 'clientVersion': '1.20260401.01.00', 'hl': 'en', 'gl': 'IN'}, 'user': {}}
    })
    resp = _bc_yt_signed_fetch(
        f"https://music.youtube.com/youtubei/v1/{endpoint}?alt=json&prettyPrint=false",
        method='POST',
        headers={'Content-Type': 'application/json', 'X-Youtube-Client-Name': '67', 'X-Youtube-Client-Version': '1.20260401.01.00'},
        body=payload,
        cookie_str=cookie_str,
        auth_user=auth_user,
        page_id=page_id,
        origin='https://music.youtube.com',
    )
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status_code}")
    return resp.json()


def _bc_read_yt_login(cookie_str, auth_user):
    try:
        menu = _bc_yt_music_post('account/account_menu', cookie_str, auth_user=auth_user)
        headers = _bc_renderers(menu, 'activeAccountHeaderRenderer')
        if not headers:
            return None, 'account_menu returned signed-out answer (check Cookie/SAPISID)'
        h = headers[0]
        name = _bc_runs_text(h.get('accountName')) or 'YouTube Music'
        email = _bc_runs_text(h.get('email')) or None
        handle = _bc_runs_text(h.get('channelHandle')) or None
        thumbs = (h.get('accountPhoto') or {}).get('thumbnails') or []
        avatar = thumbs[-1].get('url') if thumbs else None
        channels = []
        try:
            alist = _bc_yt_music_post('account/accounts_list', cookie_str, auth_user=auth_user)
            for item in _bc_renderers(alist, 'accountItem'):
                cname = _bc_runs_text(item.get('accountName'))
                if not cname:
                    continue
                page_id = _bc_find_string(item, 'pageId')
                cid = f"{auth_user}:{page_id or 'own'}"
                if any(c['id'] == cid for c in channels):
                    continue
                cthumbs = (item.get('accountPhoto') or {}).get('thumbnails') or []
                channels.append({
                    'id': cid,
                    'name': cname,
                    'handle': _bc_runs_text(item.get('channelHandle')) or _bc_runs_text(item.get('accountByline')) or None,
                    'avatarUrl': cthumbs[-1].get('url') if cthumbs else None,
                    'brand': page_id is not None,
                    'authUser': auth_user,
                    'pageId': page_id,
                    'selectedOnWeb': item.get('isSelected') is True,
                })
        except Exception:
            pass
        if not channels:
            channels = [{
                'id': f"{auth_user}:own",
                'name': name,
                'handle': handle or email,
                'avatarUrl': avatar,
                'brand': False,
                'authUser': auth_user,
                'pageId': None,
                'selectedOnWeb': True,
            }]
        return {'authUser': auth_user, 'name': name, 'email': email, 'avatarUrl': avatar, 'channels': channels}, None
    except Exception as exc:
        return None, str(exc)


def _bc_read_yt_oauth_login(access_token):
    if not access_token:
        return None, 'Missing access token'
    name = 'Google Account'
    handle = None
    avatar = None
    try:
        r = _BC_HTTP.get(
            'https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true',
            headers={'Authorization': f'Bearer {access_token}'},
            timeout=10,
        )
        if r.ok:
            items = r.json().get('items') or []
            if items:
                sn = items[0].get('snippet') or {}
                name = sn.get('title') or name
                handle = sn.get('customUrl') or None
                thumbs = sn.get('thumbnails') or {}
                avatar = (thumbs.get('high') or thumbs.get('medium') or thumbs.get('default') or {}).get('url')
                return {
                    'authUser': '0',
                    'name': name,
                    'email': None,
                    'avatarUrl': avatar,
                    'channels': [{'id': 'oauth:own', 'name': name, 'handle': handle, 'avatarUrl': avatar, 'brand': False, 'authUser': '0', 'pageId': None, 'selectedOnWeb': True}],
                }, None
    except Exception:
        pass
    try:
        menu_resp = _BC_HTTP.post(
            'https://www.youtube.com/youtubei/v1/account/account_menu?alt=json&prettyPrint=false',
            headers={
                'Authorization': f'Bearer {access_token}',
                'Content-Type': 'application/json',
                'Origin': 'https://www.youtube.com',
                'Referer': 'https://www.youtube.com/',
            },
            json={'context': {'client': {'clientName': 'TVHTML5', 'clientVersion': '7.20260401.13.00', 'hl': 'en', 'gl': 'IN'}}},
            timeout=10,
        )
        if menu_resp.ok:
            headers = _bc_renderers(menu_resp.json(), 'activeAccountHeaderRenderer')
            if headers:
                h = headers[0]
                name = _bc_runs_text(h.get('accountName')) or name
                handle = _bc_runs_text(h.get('channelHandle')) or _bc_runs_text(h.get('email')) or None
                thumbs = (h.get('accountPhoto') or {}).get('thumbnails') or []
                avatar = thumbs[-1].get('url') if thumbs else None
                return {
                    'authUser': '0',
                    'name': name,
                    'email': _bc_runs_text(h.get('email')) or None,
                    'avatarUrl': avatar,
                    'channels': [{'id': 'oauth:own', 'name': name, 'handle': handle, 'avatarUrl': avatar, 'brand': False, 'authUser': '0', 'pageId': None, 'selectedOnWeb': True}],
                }, None
    except Exception as exc:
        return None, str(exc)
    return {
        'authUser': '0',
        'name': name,
        'email': None,
        'avatarUrl': avatar,
        'channels': [{'id': 'oauth:own', 'name': name, 'handle': None, 'avatarUrl': None, 'brand': False, 'authUser': '0', 'pageId': None, 'selectedOnWeb': True}],
    }, None


def _bc_build_yt_auth_state(sid, refresh=False):
    sess = _bc_load_session(sid)
    cookie_str = (sess.get('yt_cookie') or '').strip()
    has_cookie = bool(cookie_str and _bc_yt_signing_secret(cookie_str))
    oauth_tok = None if has_cookie else _bc_ensure_oauth_token(sid)
    has_oauth = bool(oauth_tok and oauth_tok.get('access_token'))
    connected = sess.get('yt_connected', True)
    if not has_cookie and not has_oauth:
        return {'browserSignedIn': False, 'connected': connected, 'signedIn': False, 'accounts': [], 'active': None, 'problem': None}
    if not connected:
        return {'browserSignedIn': True, 'connected': False, 'signedIn': False, 'accounts': [], 'active': None, 'problem': None}

    cached = _BC_ACCOUNT_CACHE.get(sid)
    if not refresh and cached and time.time() - cached['at'] < 300:
        accounts = cached['accounts']
        problem = cached['problem']
    else:
        accounts = []
        problem = None
        if has_cookie:
            seen = set()
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
                results = list(ex.map(lambda idx: _bc_read_yt_login(cookie_str, str(idx)), range(5)))
            for acc, why in results:
                if not acc:
                    if not problem and why:
                        problem = why
                    continue
                key = acc.get('email') or (acc['name'] + '|' + ','.join(c['id'] for c in acc['channels']))
                if key in seen:
                    continue
                seen.add(key)
                accounts.append(acc)
            if accounts:
                problem = None
        elif has_oauth:
            acc, why = _bc_read_yt_oauth_login(oauth_tok.get('access_token'))
            if acc:
                accounts.append(acc)
            else:
                problem = why
        _BC_ACCOUNT_CACHE[sid] = {'accounts': accounts, 'problem': problem, 'at': time.time()}

    selected_id = sess.get('yt_selected_channel')
    all_channels = [ch for acc in accounts for ch in acc['channels']]
    active = next((c for c in all_channels if c['id'] == selected_id), None)
    if not active and accounts:
        active = next((c for c in accounts[0]['channels'] if c.get('selectedOnWeb')), accounts[0]['channels'][0])
    public_accounts = [
        {
            'authUser': acc['authUser'],
            'name': acc['name'],
            'email': acc['email'],
            'avatarUrl': acc['avatarUrl'],
            'channels': [{k: ch[k] for k in ('id', 'name', 'handle', 'avatarUrl', 'brand')} for ch in acc['channels']],
        }
        for acc in accounts
    ]
    public_active = (
        {
            'id': active['id'], 'name': active['name'], 'handle': active['handle'],
            'avatarUrl': active['avatarUrl'], 'brand': active['brand'], 'authUser': active['authUser'],
        }
        if active else None
    )
    return {
        'browserSignedIn': True,
        'connected': True,
        'signedIn': public_active is not None,
        'authMode': 'cookie' if has_cookie else 'oauth',
        'accounts': public_accounts,
        'active': public_active,
        'problem': None if public_active else problem,
    }


def _bc_spotify_web_player():
    cached = _BC_SPOTIFY_CACHE.get('web_player')
    if cached and time.time() - cached['at'] < 3600:
        return cached
    try:
        html = requests.get('https://open.spotify.com/', timeout=12).text
    except Exception:
        html = ''
    client_ver = '1.2.77.0'
    m_cfg = re.search(r'<script id="appServerConfig" type="text/plain">([^<]+)</script>', html)
    if m_cfg:
        try:
            client_ver = json.loads(base64.b64decode(m_cfg.group(1))).get('clientVersion') or client_ver
        except Exception:
            pass
    bundle = ''
    m_bnd = re.search(r'https://open\.spotifycdn\.com/cdn/build/web-player/web-player\.[0-9a-f]+\.js', html)
    if m_bnd:
        try:
            bundle = requests.get(m_bnd.group(0), timeout=15).text
        except Exception:
            pass
    secret = _BC_KNOWN_SECRET
    secs = []
    for m_sec in re.finditer(r"""\{secret:(['"])((?:\\.|(?!\1).)*)\1,version:(\d+)\}""", bundle):
        raw_s = m_sec.group(2).encode('utf-8').decode('unicode_escape')
        secs.append({'version': int(m_sec.group(3)), 'codes': [ord(c) for c in raw_s]})
    if secs:
        secs.sort(key=lambda s: s['version'], reverse=True)
        secret = secs[0]
    hashes = dict(_BC_KNOWN_HASHES)
    for op in hashes:
        mh = re.search(rf"""["']{op}["']\s*,\s*["']query["']\s*,\s*["']([0-9a-f]{{64}})["']""", bundle)
        if mh:
            hashes[op] = mh.group(1)
    data = {'clientVersion': client_ver, 'secret': secret, 'hashes': hashes, 'at': time.time()}
    _BC_SPOTIFY_CACHE['web_player'] = data
    return data


def _bc_spotify_totp(secret_codes, server_time_ms):
    xored = bytes([c ^ ((i % 33) + 9) for i, c in enumerate(secret_codes)])
    ascii_digits = ''.join(str(b) for b in xored).encode('ascii')
    hex_str = ascii_digits.hex()
    key = bytes.fromhex(hex_str) if len(hex_str) % 2 == 0 else bytes.fromhex('0' + hex_str)
    counter = int(server_time_ms // 1000) // 30
    msg = struct.pack('>Q', counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code % 1000000).zfill(6)


def _bc_spotify_token(sid, force=False):
    sess = _bc_load_session(sid)
    sp_dc = (sess.get('sp_dc') or '').strip()
    if not sp_dc:
        return None, 'Not signed in to Spotify'
    tok = _BC_SPOTIFY_CACHE['tokens'].get(sid)
    if not force and tok and time.time() * 1000 < tok['expiresAt'] - 60000 and tok['sp_dc'] == sp_dc:
        return tok, None
    wp = _bc_spotify_web_player()
    try:
        sr = requests.get('https://open.spotify.com/api/server-time', headers={'Cookie': f'sp_dc={sp_dc}'}, timeout=10)
        server_ms = int((sr.json().get('serverTime') or time.time()) * 1000) if sr.ok else int(time.time() * 1000)
        totp = _bc_spotify_totp(wp['secret']['codes'], server_ms)
        tr = requests.get(
            'https://open.spotify.com/api/token',
            params={'reason': 'transport', 'productType': 'web-player', 'totp': totp, 'totpServer': totp, 'totpVer': str(wp['secret']['version'])},
            headers={'Cookie': f'sp_dc={sp_dc}', 'User-Agent': 'Mozilla/5.0'},
            timeout=12,
        )
        tj = tr.json() if tr.ok else {}
        access = tj.get('accessToken')
        if not access:
            return None, tj.get('error', {}).get('message') or f'Spotify token HTTP {tr.status_code}'
        client_id = tj.get('clientId') or '65b708073fc0480ea92a077233ca87bd'
        cr = requests.post(
            'https://clienttoken.spotify.com/v1/clienttoken',
            json={'client_data': {'client_version': wp['clientVersion'], 'client_id': client_id, 'js_sdk_data': {'device_brand': 'unknown', 'device_model': 'unknown', 'os': 'windows', 'os_version': 'NT 10.0', 'device_id': str(uuid.uuid4()), 'device_type': 'computer'}}},
            timeout=10,
        )
        client_token = (cr.json().get('granted_token') or {}).get('token', '') if cr.ok else ''
        entry = {'access': access, 'clientToken': client_token, 'expiresAt': int(tj.get('accessTokenExpirationTimestampMs') or (time.time() * 1000 + 3000000)), 'sp_dc': sp_dc, 'user': None}
        _BC_SPOTIFY_CACHE['tokens'][sid] = entry
        return entry, None
    except Exception as exc:
        return None, str(exc)


def _bc_spotify_gql(sid, op, variables):
    tok, err = _bc_spotify_token(sid)
    if not tok:
        raise RuntimeError(err or 'Spotify unauthenticated')
    wp = _bc_spotify_web_player()
    headers = {
        'Authorization': f"Bearer {tok['access']}",
        'Content-Type': 'application/json',
        'app-platform': 'WebPlayer',
        'spotify-app-version': wp['clientVersion'],
    }
    if tok.get('clientToken'):
        headers['client-token'] = tok['clientToken']
    payload = {'variables': variables, 'operationName': op, 'extensions': {'persistedQuery': {'version': 1, 'sha256Hash': wp['hashes'][op]}}}
    resp = requests.post('https://api-partner.spotify.com/pathfinder/v2/query', headers=headers, json=payload, timeout=15)
    return resp.json()


@app.route('/api/bc/stream', methods=['GET', 'POST', 'HEAD', 'OPTIONS'])
def bc_stream_proxy():
    if request.method == 'OPTIONS':
        resp = Response(status=204)
        resp.headers['Access-Control-Allow-Origin'] = '*'
        resp.headers['Access-Control-Allow-Headers'] = '*'
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, HEAD, OPTIONS'
        return resp
    target_url = request.args.get('url', '')
    ok, parsed = _bc_is_safe_public_url(target_url, allow_any_addon=True)
    if not ok:
        return jsonify({'error': 'Blocked or invalid URL'}), 403

    host = parsed.hostname.lower()
    path = parsed.path or '/'
    is_visionos = 'c=VISIONOS' in target_url
    fwd_headers = {}
    for k in ('Range', 'Content-Type', 'Accept', 'Accept-Language', 'X-Youtube-Client-Name', 'X-Youtube-Client-Version', 'X-Goog-Visitor-Id'):
        v = request.headers.get(k)
        if v:
            fwd_headers[k] = v
    if host in ('music.youtube.com', 'www.youtube.com', 'youtube.com', 's.youtube.com'):
        fwd_headers['Accept-Language'] = 'en-IN,en;q=0.9'
    if 'c=IOS' in target_url:
        fwd_headers['User-Agent'] = 'com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)'
    else:
        fwd_headers['User-Agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36'
    if host == 'music.youtube.com':
        fwd_headers['Origin'] = 'https://music.youtube.com'
        fwd_headers['Referer'] = 'https://music.youtube.com/'
        fwd_headers['X-Origin'] = 'https://music.youtube.com'
    elif host in ('www.youtube.com', 'youtube.com', 's.youtube.com'):
        fwd_headers['Origin'] = 'https://www.youtube.com'
        fwd_headers['Referer'] = 'https://www.youtube.com/'
        fwd_headers['X-Origin'] = 'https://www.youtube.com'
    elif host == 'amp-api.music.apple.com':
        fwd_headers['Origin'] = 'https://music.apple.com'
        fwd_headers['Referer'] = 'https://music.apple.com/'
    elif host == 'api.bitchord.kushagrasingh.in':
        fwd_headers['Origin'] = 'https://bitchord.in'
        fwd_headers['Referer'] = 'https://bitchord.in/'
    elif host.endswith('googlevideo.com'):
        if 'c=WEB_REMIX' in target_url:
            fwd_headers['Origin'] = 'https://music.youtube.com'
            fwd_headers['Referer'] = 'https://music.youtube.com/'
        elif not is_visionos and 'c=IOS' not in target_url and 'c=ANDROID' not in target_url:
            fwd_headers['Origin'] = 'https://www.youtube.com'
            fwd_headers['Referer'] = 'https://www.youtube.com/'

    body = request.get_data() if request.method in ('POST', 'PUT', 'PATCH') else None
    cache_key = None
    cache_ttl = 0
    has_user_auth = bool(request.headers.get('Authorization') or request.headers.get('Cookie'))

    # Force India region & fast caching on anonymous bootstrap + Home/Explore/Genre browse calls
    if not has_user_auth and request.method == 'GET' and (
        (host in ('www.youtube.com', 'music.youtube.com') and (path == '/sw.js_data' or path == '/iframe_api' or path.startswith('/s/player/')))
        or host == 'itunes.apple.com'
    ):
        cache_key = ('GET', target_url)
        cache_ttl = 1800 if path.startswith('/s/player/') else 600
    elif not has_user_auth and request.method == 'POST' and host in ('music.youtube.com', 'www.youtube.com') and body:
        if path == '/youtubei/v1/config':
            cache_key = ('POST_CFG', target_url)
            cache_ttl = 600
        elif path == '/youtubei/v1/browse':
            try:
                jbody = json.loads(body.decode('utf-8'))
                bid = jbody.get('browseId') or ''
                has_cont = bool(jbody.get('continuation'))
                ctx_client = (jbody.get('context') or {}).setdefault('client', {})
                if bid in ('FEmusic_home', 'FEmusic_explore', 'FEmusic_moods_and_genres', 'FEmusic_new_releases', 'FEmusic_charts', 'FEmusic_moods_and_genres_category') or (host == 'music.youtube.com' and has_cont):
                    if bid != 'FEmusic_charts' or not jbody.get('params'):
                        ctx_client['gl'] = 'IN'
                        ctx_client['hl'] = 'en'
                    in_vd = _bc_get_in_visitor_data()
                    if in_vd:
                        ctx_client['visitorData'] = in_vd
                        fwd_headers['X-Goog-Visitor-Id'] = in_vd
                    body = json.dumps(jbody).encode('utf-8')
                    if bid and not has_cont:
                        cache_key = ('POST_BROWSE', bid, jbody.get('params') or '')
                        cache_ttl = 1800 if bid in ('FEmusic_moods_and_genres', 'FEmusic_moods_and_genres_category', 'FEmusic_moods_and_genres_section') else 300
            except Exception:
                pass
        elif path == '/youtubei/v1/player':
            try:
                jbody = json.loads(body.decode('utf-8'))
                vid = jbody.get('videoId') or ''
                pctx = (jbody.get('playbackContext') or {}).get('contentPlaybackContext') or {}
                has_reload = bool(pctx.get('reloadPlaybackContext'))
                client_name = ((jbody.get('context') or {}).get('client') or {}).get('clientName') or ''
                sts = str(pctx.get('signatureTimestamp') or '')
                if vid and client_name and not has_reload:
                    cache_key = ('POST_PLAYER', vid, client_name, sts)
                    cache_ttl = 180
            except Exception:
                pass

    if cache_key and cache_ttl > 0:
        hit = _bc_cache_get(cache_key, cache_ttl)
        if hit:
            return Response(hit['body'], status=hit['status'], headers=hit['headers'])

    try:
        upstream = _BC_HTTP.request(
            method=request.method,
            url=target_url,
            headers=fwd_headers,
            data=body if body else None,
            stream=True,
            timeout=25,
            allow_redirects=True,
        )
    except Exception as exc:
        return jsonify({'error': str(exc)}), 502

    out_headers = {
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Expose-Headers': '*',
    }
    was_compressed = bool(upstream.headers.get('Content-Encoding'))
    for hk in ('Content-Type', 'Content-Range', 'Accept-Ranges', 'Cache-Control'):
        if upstream.headers.get(hk):
            out_headers[hk] = upstream.headers[hk]

    if not was_compressed and upstream.headers.get('Content-Length'):
        out_headers['Content-Length'] = upstream.headers['Content-Length']

    if host in ('i.ytimg.com', 'ytimg.com', 'lh3.googleusercontent.com', 'yt3.ggpht.com', 'is1-ssl.mzstatic.com') or host.endswith(('.ytimg.com', '.ggpht.com')):
        out_headers.setdefault('Cache-Control', 'public, max-age=86400')

    if cache_key and cache_ttl > 0 and upstream.status_code == 200:
        raw_bytes = upstream.content
        if host == 'www.youtube.com' and path == '/sw.js_data':
            in_vd = _bc_get_in_visitor_data()
            if in_vd:
                try:
                    txt = raw_bytes.decode('utf-8', errors='replace')
                    txt = re.sub(r'"VISITOR_DATA"\s*:\s*"[^"]+"', f'"VISITOR_DATA":"{in_vd}"', txt)
                    raw_bytes = txt.encode('utf-8')
                except Exception:
                    pass
        out_headers['Cache-Control'] = f'public, max-age={cache_ttl}'
        out_headers['Content-Length'] = str(len(raw_bytes))
        _bc_cache_set(cache_key, upstream.status_code, out_headers, raw_bytes)
        ctype_l = (out_headers.get('Content-Type') or '').lower()
        if not was_compressed and len(raw_bytes) > 1024 and 'gzip' in (request.headers.get('Accept-Encoding') or '').lower() and any(t in ctype_l for t in ('json', 'javascript', 'text/', 'xml')):
            import gzip
            gz_bytes = gzip.compress(raw_bytes, compresslevel=6)
            gz_headers = dict(out_headers)
            gz_headers['Content-Encoding'] = 'gzip'
            gz_headers['Content-Length'] = str(len(gz_bytes))
            return Response(gz_bytes, status=upstream.status_code, headers=gz_headers)
        return Response(raw_bytes, status=upstream.status_code, headers=out_headers)

    def generate():
        try:
            for chunk in upstream.iter_content(chunk_size=65536):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    return Response(stream_with_context(generate()), status=upstream.status_code, headers=out_headers)


@app.route('/api/bc/yt_fetch', methods=['POST'])
def bc_yt_fetch():
    sid, created = _bc_get_sid(create=True)
    data = request.get_json(silent=True) or {}
    target_url = data.get('url', '')
    ok, parsed = _bc_is_safe_public_url(target_url, allow_any_addon=False)
    if not ok:
        return jsonify({'error': 'Forbidden URL'}), 403
    method = data.get('method', 'GET')
    headers = dict(data.get('headers') or {})
    body = data.get('body')
    if data.get('bodyEncoding') == 'base64' and isinstance(body, str):
        body = base64.b64decode(body)

    host = parsed.hostname.lower()
    origin = 'https://music.youtube.com' if host == 'music.youtube.com' else 'https://www.youtube.com' if host.endswith('youtube.com') else f"{parsed.scheme}://{parsed.netloc}"

    sess = _bc_load_session(sid)
    cookie_str = ''
    oauth_token = None
    auth_user = '0'
    page_id = None
    if data.get('auth'):
        has_cookie = bool(sess.get('yt_cookie'))
        tok = None if has_cookie else _bc_ensure_oauth_token(sid)
        has_oauth = bool(tok and tok.get('access_token'))
        if not sess.get('yt_connected', True) or (not has_cookie and not has_oauth):
            return jsonify({'code': 'unauthenticated', 'message': 'YouTube Music session not connected'}), 401
        if has_cookie:
            cookie_str = sess['yt_cookie']
            st = _bc_build_yt_auth_state(sid, refresh=False)
            if st.get('active'):
                auth_user = st['active'].get('authUser', '0')
                cid = st['active'].get('id', '')
                if ':' in cid:
                    pid = cid.split(':', 1)[1]
                    page_id = None if pid == 'own' else pid
        else:
            oauth_token = tok['access_token']

    try:
        upstream = _bc_yt_signed_fetch(target_url, method=method, headers=headers, body=body, cookie_str=cookie_str, auth_user=auth_user, page_id=page_id, origin=origin, oauth_token=oauth_token)
        resp_headers = {k.lower(): v for k, v in upstream.headers.items()}
        ctype = upstream.headers.get('Content-Type', '')
        textual = any(t in ctype.lower() for t in ('json', 'text', 'javascript', 'xml', 'html')) or not ctype
        payload = {
            'status': upstream.status_code,
            'headers': resp_headers,
            'url': upstream.url,
            'bodyEncoding': 'text' if textual else 'base64',
            'body': upstream.text if textual else base64.b64encode(upstream.content).decode('ascii'),
        }
        return _bc_attach_sid(jsonify(payload), sid, created)
    except Exception as exc:
        return jsonify({'error': str(exc)}), 502


@app.route('/api/bc/proxy_http', methods=['POST'])
def bc_proxy_http():
    data = request.get_json(silent=True) or {}
    target_url = data.get('url', '')
    ok, parsed = _bc_is_safe_public_url(target_url, allow_any_addon=True)
    if not ok:
        return jsonify({'error': 'Forbidden URL'}), 403
    method = data.get('method', 'GET')
    headers = dict(data.get('headers') or {})
    body = data.get('body')
    if data.get('bodyEncoding') == 'base64' and isinstance(body, str):
        body = base64.b64decode(body)
    host = parsed.hostname.lower()
    if host == 'amp-api.music.apple.com':
        headers.setdefault('Origin', 'https://music.apple.com')
        headers.setdefault('Referer', 'https://music.apple.com/')
    headers.setdefault('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36')
    try:
        upstream = _BC_HTTP.request(method=method, url=target_url, headers=headers, data=body, timeout=18, allow_redirects=True)
        resp_headers = {k.lower(): v for k, v in upstream.headers.items()}
        ctype = upstream.headers.get('Content-Type', '')
        textual = any(t in ctype.lower() for t in ('json', 'text', 'javascript', 'xml', 'html')) or not ctype
        return jsonify({
            'status': upstream.status_code,
            'headers': resp_headers,
            'url': upstream.url,
            'bodyEncoding': 'text' if textual else 'base64',
            'body': upstream.text if textual else base64.b64encode(upstream.content).decode('ascii'),
        })
    except Exception as exc:
        return jsonify({'error': str(exc)}), 502


@app.route('/api/bc/auth/yt/state', methods=['GET', 'POST'])
def bc_yt_auth_state():
    sid, created = _bc_get_sid(create=True)
    data = request.get_json(silent=True) or {}
    refresh = bool(data.get('refresh'))
    state = _bc_build_yt_auth_state(sid, refresh=refresh)
    return _bc_attach_sid(jsonify(state), sid, created)


@app.route('/api/bc/auth/yt/connect', methods=['POST'])
def bc_yt_auth_connect():
    sid, created = _bc_get_sid(create=True)
    data = request.get_json(silent=True) or {}
    cookie_str = _bc_extract_cookie_header(data.get('cookie', ''))
    if not cookie_str or not _bc_yt_signing_secret(cookie_str):
        return jsonify({'ok': False, 'error': 'Please include a signed-in music.youtube.com Cookie containing SAPISID or __Secure-3PAPISID.'}), 400
    _BC_ACCOUNT_CACHE.pop(sid, None)
    _bc_save_session(sid, yt_cookie=cookie_str, yt_oauth=None, yt_connected=True, yt_selected_channel=None)
    state = _bc_build_yt_auth_state(sid, refresh=True)
    if not state.get('signedIn'):
        _bc_save_session(sid, yt_cookie=None, yt_oauth=None, yt_connected=True, yt_selected_channel=None)
        return jsonify({'ok': False, 'error': state.get('problem') or 'Google did not accept that YouTube Music cookie session.'}), 401
    return _bc_attach_sid(jsonify({'ok': True, 'state': state}), sid, created)


@app.route('/api/bc/auth/yt/oauth_library', methods=['GET'])
def bc_yt_oauth_library():
    sid, _ = _bc_get_sid(create=False)
    tok = _bc_ensure_oauth_token(sid) if sid else None
    access = (tok or {}).get('access_token')
    if not access:
        return jsonify({'playlists': [], 'liked': []})
    hdrs = {'Authorization': f'Bearer {access}'}
    playlists = []
    liked = []
    try:
        pr = _BC_HTTP.get('https://www.googleapis.com/youtube/v3/playlists?part=snippet,contentDetails&mine=true&maxResults=50', headers=hdrs, timeout=10)
        if pr.ok:
            for it in pr.json().get('items') or []:
                sn = it.get('snippet') or {}
                thumbs = sn.get('thumbnails') or {}
                art = (thumbs.get('high') or thumbs.get('medium') or thumbs.get('default') or {}).get('url')
                playlists.append({
                    'id': it.get('id'),
                    'title': sn.get('title') or 'Playlist',
                    'subtitle': f"{(it.get('contentDetails') or {}).get('itemCount', 0)} tracks",
                    'thumbnailUrl': art,
                })
    except Exception:
        pass
    try:
        lr = _BC_HTTP.get('https://www.googleapis.com/youtube/v3/videos?part=snippet,contentDetails&myRating=like&maxResults=50', headers=hdrs, timeout=10)
        if lr.ok:
            for it in lr.json().get('items') or []:
                sn = it.get('snippet') or {}
                thumbs = sn.get('thumbnails') or {}
                art = (thumbs.get('high') or thumbs.get('medium') or thumbs.get('default') or {}).get('url')
                liked.append({
                    'videoId': it.get('id'),
                    'title': sn.get('title') or 'Track',
                    'artist': sn.get('channelTitle') or '',
                    'thumbnailUrl': art,
                })
    except Exception:
        pass
    return jsonify({'playlists': playlists, 'liked': liked})


@app.route('/api/bc/auth/yt/select_channel', methods=['POST'])
def bc_yt_select_channel():
    sid, created = _bc_get_sid(create=True)
    data = request.get_json(silent=True) or {}
    cid = data.get('channelId', '')
    _bc_save_session(sid, yt_selected_channel=cid)
    return _bc_attach_sid(jsonify(_bc_build_yt_auth_state(sid, refresh=False)), sid, created)


@app.route('/api/bc/auth/yt/connected', methods=['POST'])
def bc_yt_set_connected():
    sid, created = _bc_get_sid(create=True)
    data = request.get_json(silent=True) or {}
    connected = bool(data.get('connected'))
    _bc_save_session(sid, yt_connected=connected)
    return _bc_attach_sid(jsonify(_bc_build_yt_auth_state(sid, refresh=connected)), sid, created)


@app.route('/api/bc/auth/yt/device/start', methods=['POST'])
def bc_yt_device_start():
    sid, created = _bc_get_sid(create=True)
    cid, _ = _bc_get_tv_client()
    try:
        r = _BC_HTTP.post(
            'https://www.youtube.com/o/oauth2/device/code',
            json={
                'client_id': cid,
                'scope': 'http://gdata.youtube.com https://www.googleapis.com/auth/youtube-paid-content',
                'device_id': str(uuid.uuid4()),
                'device_model': 'ytlr::',
            },
            timeout=12,
        )
        rj = r.json() if r.ok else {}
        if not rj.get('device_code') or not rj.get('user_code'):
            return jsonify({'ok': False, 'error': rj.get('error_description') or f'HTTP {r.status_code}'}), 502
        return _bc_attach_sid(jsonify({'ok': True, **rj}), sid, created)
    except Exception as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 502


@app.route('/api/bc/auth/yt/device/poll', methods=['POST'])
def bc_yt_device_poll():
    sid, created = _bc_get_sid(create=True)
    data = request.get_json(silent=True) or {}
    device_code = (data.get('device_code') or '').strip()
    if not device_code:
        return jsonify({'ok': False, 'error': 'Missing device_code'}), 400
    cid, csec = _bc_get_tv_client()
    try:
        r = _BC_HTTP.post(
            'https://www.youtube.com/o/oauth2/token',
            json={
                'client_id': cid,
                'client_secret': csec,
                'code': device_code,
                'grant_type': 'http://oauth.net/grant_type/device/1.0',
            },
            timeout=12,
        )
        rj = r.json()
        err = rj.get('error')
        if err:
            if err in ('authorization_pending', 'slow_down'):
                return _bc_attach_sid(jsonify({'ok': False, 'pending': True, 'error': err}), sid, created)
            return _bc_attach_sid(jsonify({'ok': False, 'pending': False, 'error': rj.get('error_description') or err}), sid, created)
        if not rj.get('access_token'):
            return _bc_attach_sid(jsonify({'ok': False, 'pending': False, 'error': 'Missing access token'}), sid, created)
        tok = {
            'access_token': rj['access_token'],
            'refresh_token': rj.get('refresh_token'),
            'expires_at': time.time() + int(rj.get('expires_in') or 3500),
            'client_id': cid,
            'client_secret': csec,
        }
        _BC_ACCOUNT_CACHE.pop(sid, None)
        _bc_save_session(sid, yt_cookie=None, yt_oauth=json.dumps(tok), yt_connected=True, yt_selected_channel='oauth:own')
        state = _bc_build_yt_auth_state(sid, refresh=True)
        return _bc_attach_sid(jsonify({'ok': True, 'state': state}), sid, created)
    except Exception as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 502


@app.route('/api/bc/auth/yt/disconnect', methods=['POST'])
def bc_yt_disconnect():
    sid, created = _bc_get_sid(create=True)
    _BC_ACCOUNT_CACHE.pop(sid, None)
    _bc_save_session(sid, yt_cookie=None, yt_oauth=None, yt_connected=True, yt_selected_channel=None)
    return _bc_attach_sid(jsonify(_bc_build_yt_auth_state(sid, refresh=False)), sid, created)


def _bc_build_spotify_auth_state(sid, refresh=False):
    sess = _bc_load_session(sid)
    sp_dc = (sess.get('sp_dc') or '').strip()
    connected = sess.get('sp_connected', True)
    if not sp_dc:
        return {'browserSignedIn': False, 'connected': connected, 'signedIn': False, 'user': None, 'problem': None}
    if not connected:
        return {'browserSignedIn': True, 'connected': False, 'signedIn': False, 'user': None, 'problem': None}
    tok, err = _bc_spotify_token(sid, force=refresh)
    if not tok:
        return {'browserSignedIn': True, 'connected': True, 'signedIn': False, 'user': None, 'problem': err}
    if not tok.get('user'):
        try:
            prof = _bc_spotify_gql(sid, 'profileAttributes', {})
            me = ((prof.get('data') or {}).get('me') or {}).get('profile') or {}
            avatars = (me.get('avatar') or {}).get('sources') or []
            tok['user'] = {'name': me.get('name') or 'Spotify User', 'avatarUrl': avatars[-1].get('url') if avatars else None}
        except Exception:
            tok['user'] = {'name': 'Spotify Connected', 'avatarUrl': None}
    return {'browserSignedIn': True, 'connected': True, 'signedIn': True, 'user': tok['user'], 'problem': None}


@app.route('/api/bc/auth/spotify/state', methods=['GET', 'POST'])
def bc_spotify_auth_state():
    sid, created = _bc_get_sid(create=True)
    data = request.get_json(silent=True) or {}
    return _bc_attach_sid(jsonify(_bc_build_spotify_auth_state(sid, refresh=bool(data.get('refresh')))), sid, created)


@app.route('/api/bc/auth/spotify/connect', methods=['POST'])
def bc_spotify_connect():
    sid, created = _bc_get_sid(create=True)
    data = request.get_json(silent=True) or {}
    raw = _bc_extract_cookie_header(data.get('cookie', ''))
    cmap = _bc_cookie_map(raw)
    sp_dc = cmap.get('sp_dc') or (raw if raw.startswith('AQ') and ';' not in raw else '')
    if not sp_dc:
        return jsonify({'ok': False, 'error': 'Please paste your Spotify sp_dc cookie or open.spotify.com Cookie header.'}), 400
    _BC_SPOTIFY_CACHE['tokens'].pop(sid, None)
    _bc_save_session(sid, sp_dc=sp_dc, sp_connected=True)
    st = _bc_build_spotify_auth_state(sid, refresh=True)
    if not st.get('signedIn'):
        _bc_save_session(sid, sp_dc=None, sp_connected=True)
        return jsonify({'ok': False, 'error': st.get('problem') or 'Spotify did not accept sp_dc.'}), 401
    return _bc_attach_sid(jsonify({'ok': True, 'state': st}), sid, created)


@app.route('/api/bc/auth/spotify/connected', methods=['POST'])
def bc_spotify_connected():
    sid, created = _bc_get_sid(create=True)
    data = request.get_json(silent=True) or {}
    _bc_save_session(sid, sp_connected=bool(data.get('connected')))
    return _bc_attach_sid(jsonify(_bc_build_spotify_auth_state(sid, refresh=False)), sid, created)


@app.route('/api/bc/auth/spotify/disconnect', methods=['POST'])
def bc_spotify_disconnect():
    sid, created = _bc_get_sid(create=True)
    _BC_SPOTIFY_CACHE['tokens'].pop(sid, None)
    _bc_save_session(sid, sp_dc=None, sp_connected=True)
    return _bc_attach_sid(jsonify(_bc_build_spotify_auth_state(sid, refresh=False)), sid, created)


@app.route('/api/bc/spotify/playlists', methods=['POST'])
def bc_spotify_playlists():
    sid, _ = _bc_get_sid(create=False)
    offset = int((request.get_json(silent=True) or {}).get('offset', 0))
    try:
        res = _bc_spotify_gql(sid, 'libraryV3', {
            'filters': ['Playlists'], 'order': None, 'textFilter': '', 'features': ['LIKED_SONGS'],
            'limit': 50, 'offset': offset, 'flatten': False, 'expandedFolders': [], 'folderUri': None, 'includeFoldersWhenFlattening': True,
        })
        lib = ((res.get('data') or {}).get('me') or {}).get('libraryV3') or {}
        items = []
        if offset == 0:
            items.append({'id': 'liked', 'name': 'Liked Songs', 'owner': None, 'imageUrl': 'https://misc.scdn.co/liked-songs/liked-songs-640.png'})
        for entry in lib.get('items') or []:
            it = (entry.get('item') or {}).get('data') or {}
            uri = it.get('uri') or ''
            if ':playlist:' not in uri:
                continue
            pid = uri.split(':playlist:')[-1]
            imgs = ((it.get('images') or {}).get('items') or [{}])[0].get('sources') or []
            owner = ((it.get('ownerV2') or {}).get('data') or {}).get('name')
            items.append({'id': pid, 'name': it.get('name') or 'Playlist', 'owner': owner, 'imageUrl': imgs[0].get('url') if imgs else None})
        total = int(lib.get('totalCount') or len(items))
        return jsonify({'items': items, 'total': total, 'hasMore': offset + 50 < total})
    except Exception as exc:
        return jsonify({'error': str(exc)}), 401


@app.route('/api/bc/spotify/playlist', methods=['POST'])
def bc_spotify_playlist():
    sid, _ = _bc_get_sid(create=False)
    pid = (request.get_json(silent=True) or {}).get('playlistId', '')
    if pid == 'liked':
        try:
            res = _bc_spotify_gql(sid, 'fetchLibraryTracks', {'offset': 0, 'limit': 1})
            total = int((((res.get('data') or {}).get('me') or {}).get('library') or {}).get('tracks', {}).get('totalCount') or 0)
            return jsonify({'name': 'Liked Songs', 'owner': None, 'imageUrl': 'https://misc.scdn.co/liked-songs/liked-songs-640.png', 'total': total})
        except Exception as exc:
            return jsonify({'error': str(exc)}), 401
    try:
        res = _bc_spotify_gql(sid, 'fetchPlaylist', {'uri': f'spotify:playlist:{pid}', 'offset': 0, 'limit': 1})
        pv2 = (res.get('data') or {}).get('playlistV2') or {}
        imgs = ((pv2.get('images') or {}).get('items') or [{}])[0].get('sources') or []
        return jsonify({
            'name': pv2.get('name') or 'Playlist',
            'owner': ((pv2.get('ownerV2') or {}).get('data') or {}).get('name'),
            'imageUrl': imgs[0].get('url') if imgs else None,
            'total': int(((pv2.get('content') or {}).get('totalCount') or 0)),
        })
    except Exception as exc:
        return jsonify({'error': str(exc)}), 401


@app.route('/api/bc/spotify/tracks', methods=['POST'])
def bc_spotify_tracks():
    sid, _ = _bc_get_sid(create=False)
    body = request.get_json(silent=True) or {}
    pid = body.get('playlistId', '')
    offset = int(body.get('offset', 0))
    try:
        if pid == 'liked':
            res = _bc_spotify_gql(sid, 'fetchLibraryTracks', {'offset': offset, 'limit': 100})
            tr_root = (((res.get('data') or {}).get('me') or {}).get('library') or {}).get('tracks') or {}
            raw_items = tr_root.get('items') or []
            total = int(tr_root.get('totalCount') or len(raw_items))
            items = []
            for row in raw_items:
                td = (row.get('track') or {}).get('data') or {}
                if not td.get('name'):
                    continue
                artists = [((a.get('profile') or {}).get('name') or '') for a in ((td.get('artists') or {}).get('items') or [])]
                al = td.get('albumOfTrack') or {}
                covers = ((al.get('coverArt') or {}).get('sources') or [])
                items.append({
                    'id': (row.get('track') or {}).get('_uri', '').split(':')[-1],
                    'name': td.get('name'),
                    'artists': [x for x in artists if x],
                    'album': al.get('name'),
                    'durationMs': ((td.get('duration') or {}).get('totalMilliseconds')),
                    'imageUrl': covers[-1].get('url') if covers else None,
                    'isrc': None,
                })
            return jsonify({'items': items, 'total': total, 'hasMore': offset + 100 < total})
        res = _bc_spotify_gql(sid, 'fetchPlaylist', {'uri': f'spotify:playlist:{pid}', 'offset': offset, 'limit': 100})
        content = ((res.get('data') or {}).get('playlistV2') or {}).get('content') or {}
        raw_items = content.get('items') or []
        total = int(content.get('totalCount') or len(raw_items))
        items = []
        for row in raw_items:
            td = (row.get('itemV2') or {}).get('data') or {}
            if td.get('__typename') != 'Track' and not td.get('name'):
                continue
            artists = [((a.get('profile') or {}).get('name') or '') for a in ((td.get('artists') or {}).get('items') or [])]
            al = td.get('albumOfTrack') or {}
            covers = ((al.get('coverArt') or {}).get('sources') or [])
            items.append({
                'id': (td.get('uri') or '').split(':')[-1],
                'name': td.get('name'),
                'artists': [x for x in artists if x],
                'album': al.get('name'),
                'durationMs': ((td.get('trackDuration') or {}).get('totalMilliseconds')),
                'imageUrl': covers[-1].get('url') if covers else None,
                'isrc': None,
            })
        return jsonify({'items': items, 'total': total, 'hasMore': offset + 100 < total})
    except Exception as exc:
        return jsonify({'error': str(exc)}), 401


@app.route('/api/bc/spotify/canvas', methods=['POST'])
def bc_spotify_canvas():
    sid, _ = _bc_get_sid(create=False)
    tid = (request.get_json(silent=True) or {}).get('trackId', '')
    if not sid or not tid:
        return jsonify({'url': None})
    try:
        res = _bc_spotify_gql(sid, 'canvas', {'trackUri': f'spotify:track:{tid}'})
        url = ((((res.get('data') or {}).get('trackUnion') or {}).get('canvas') or {}).get('url'))
        return jsonify({'url': url})
    except Exception:
        return jsonify({'url': None})


_BC_APPLE_TOKEN = {'val': None, 'exp': 0}
_BC_COMMUNITY_CANVAS = {'items': [], 'exp': 0}
_BC_CANVAS_CACHE = {}

def _bc_norm_canvas_text(txt):
    if not txt:
        return ''
    s = re.sub(r'\(.*?\)|\[.*?\]', ' ', str(txt)).lower()
    s = re.sub(r'[^a-z0-9\s]', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()

def _bc_get_apple_token():
    now = time.time()
    if _BC_APPLE_TOKEN['val'] and now < _BC_APPLE_TOKEN['exp'] - 120:
        return _BC_APPLE_TOKEN['val']
    try:
        r = _BC_HTTP.get('https://music.apple.com/in/browse', headers={'User-Agent': 'Mozilla/5.0 Chrome/135.0.0.0'}, timeout=6)
        if not r.ok:
            return None
        scripts = re.findall(r'/assets/index(?:-legacy)?[~-][A-Za-z0-9_-]+\.js', r.text)
        for sp in scripts[:3]:
            js = _BC_HTTP.get('https://music.apple.com' + sp, headers={'User-Agent': 'Mozilla/5.0'}, timeout=8)
            if not js.ok:
                continue
            jwts = list(dict.fromkeys(re.findall(r'ey[A-Za-z0-9_-]+\.ey[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', js.text)))
            chosen = None
            for jwt_tok in jwts:
                try:
                    parts = jwt_tok.split('.')
                    hdr = base64.urlsafe_b64decode(parts[0] + '==').decode('utf-8', errors='ignore')
                    pld = base64.urlsafe_b64decode(parts[1] + '==').decode('utf-8', errors='ignore')
                    if 'WebPlayKid' in hdr or 'AMPWebPlay' in pld:
                        chosen = jwt_tok
                        exp_m = re.search(r'"exp"\s*:\s*(\d+)', pld)
                        _BC_APPLE_TOKEN['exp'] = int(exp_m.group(1)) if exp_m else (now + 3600)
                        break
                except Exception:
                    continue
            if chosen:
                _BC_APPLE_TOKEN['val'] = chosen
                return chosen
    except Exception:
        pass
    return None

def _bc_pick_apple_motion(ev):
    if not isinstance(ev, dict):
        return None, None
    def _link(k):
        obj = ev.get(k) or {}
        if not isinstance(obj, dict):
            return None
        return obj.get('video') or obj.get('videoUrl') or obj.get('hlsUrl') or obj.get('url')
    tall = _link('motionDetailTall') or _link('motionTallVideo3x4')
    square = _link('motionDetailSquare') or _link('motionSquareVideo1x1')
    raw = _link('motionDetailRaw')
    primary = tall or square or raw
    fallback = next((u for u in (square, tall, raw) if u and u != primary), None)
    return primary, fallback

def _bc_lookup_apple_canvas(title, artist, album):
    tok = _bc_get_apple_token()
    if not tok:
        return None
    want_title = _bc_norm_canvas_text(title)
    want_artist = _bc_norm_canvas_text(artist).split(',')[0].strip()
    term = f"{artist} {title}".strip()
    headers = {'Authorization': f'Bearer {tok}', 'Origin': 'https://music.apple.com', 'User-Agent': 'Mozilla/5.0 Chrome/135.0.0.0'}
    for sf in ('in', 'us'):
        try:
            r = _BC_HTTP.get(
                f'https://amp-api.music.apple.com/v1/catalog/{sf}/search',
                params={'term': term, 'types': 'songs', 'limit': '8', 'extend': 'editorialVideo', 'include': 'albums'},
                headers=headers,
                timeout=4.5,
            )
            if r.status_code == 401:
                _BC_APPLE_TOKEN['val'] = None
                return None
            if not r.ok:
                continue
            songs = ((r.json().get('results') or {}).get('songs') or {}).get('data') or []
            alb_ids = []
            for s in songs[:5]:
                attrs = s.get('attributes') or {}
                sname = _bc_norm_canvas_text(attrs.get('name'))
                sart = _bc_norm_canvas_text(attrs.get('artistName'))
                if want_title and sname and want_title not in sname and sname not in want_title:
                    continue
                if want_artist and sart and want_artist.split()[0] not in sart:
                    continue
                prim, fb = _bc_pick_apple_motion(attrs.get('editorialVideo'))
                if prim:
                    return {'url': prim, 'fallbackUrl': fb, 'source': 'apple', 'portrait': True}
                rel_albs = (((s.get('relationships') or {}).get('albums') or {}).get('data')) or []
                if rel_albs and rel_albs[0].get('id') and not str(rel_albs[0]['id']).startswith('pl.'):
                    alb_ids.append(rel_albs[0]['id'])
            for aid in alb_ids[:2]:
                ar = _BC_HTTP.get(f'https://amp-api.music.apple.com/v1/catalog/{sf}/albums/{aid}', params={'extend': 'editorialVideo'}, headers=headers, timeout=4.0)
                if ar.ok:
                    d0 = (ar.json().get('data') or [{}])[0]
                    attrs = d0.get('attributes') or {}
                    prim, fb = _bc_pick_apple_motion(attrs.get('editorialVideo'))
                    if prim:
                        return {'url': prim, 'fallbackUrl': fb, 'source': 'apple', 'portrait': True}
        except Exception:
            continue
    return None

def _bc_lookup_tidal_canvas(title, artist):
    want_title = _bc_norm_canvas_text(title)
    first_artist = _bc_norm_canvas_text(artist).split(',')[0].strip()
    q = f"{artist} {title}".strip()
    for cc in ('IN', 'US'):
        try:
            r = _BC_HTTP.get(
                'https://api.tidal.com/v1/search',
                params={'query': q, 'limit': '8', 'types': 'TRACKS', 'countryCode': cc},
                headers={'X-Tidal-Token': 'vNVdglQOjFJJGG2U', 'User-Agent': 'Mozilla/5.0'},
                timeout=4.0,
            )
            if not r.ok:
                continue
            items = ((r.json().get('tracks') or {}).get('items')) or []
            for it in items:
                tn = _bc_norm_canvas_text(it.get('title'))
                arts = ' '.join(_bc_norm_canvas_text(a.get('name')) for a in (it.get('artists') or []))
                if want_title and tn and want_title not in tn and tn not in want_title:
                    continue
                if first_artist and first_artist.split()[0] not in arts:
                    continue
                vc = (it.get('album') or {}).get('videoCover')
                if vc:
                    slug = str(vc).replace('-', '/')
                    return {'url': f'https://resources.tidal.com/videos/{slug}/1280x1280.mp4', 'fallbackUrl': None, 'source': 'tidal', 'portrait': False}
        except Exception:
            continue
    return None

def _bc_lookup_community_canvas(title, artist):
    now = time.time()
    if not _BC_COMMUNITY_CANVAS['items'] or now > _BC_COMMUNITY_CANVAS['exp']:
        try:
            r = _BC_HTTP.get('https://vivimusicanvas.mkmdevilmi.workers.dev/canvas.json', timeout=4.0)
            if r.ok:
                _BC_COMMUNITY_CANVAS['items'] = (r.json().get('items') or [])
                _BC_COMMUNITY_CANVAS['exp'] = now + 1800
        except Exception:
            _BC_COMMUNITY_CANVAS['exp'] = now + 300
    want_t = _bc_norm_canvas_text(title)
    want_a = _bc_norm_canvas_text(artist).split(',')[0].strip()
    if not want_t or not want_a:
        return None
    for row in _BC_COMMUNITY_CANVAS['items']:
        rt = _bc_norm_canvas_text(row.get('song'))
        ra = _bc_norm_canvas_text(row.get('artist'))
        u = row.get('url')
        if u and rt and ra and (want_t in rt or rt in want_t) and (want_a.split()[0] in ra or ra in want_a):
            return {'url': u, 'fallbackUrl': None, 'source': 'community', 'portrait': True}
    return None

@app.route('/api/bc/canvas', methods=['GET'])
def bc_canvas_lookup():
    title = (request.args.get('title') or '').strip()
    artist = (request.args.get('artist') or '').strip()
    album = (request.args.get('album') or '').strip()
    if not title or not artist:
        return jsonify({'url': None})
    ck = (_bc_norm_canvas_text(title), _bc_norm_canvas_text(artist))
    now = time.time()
    hit = _BC_CANVAS_CACHE.get(ck)
    if hit and now < hit['exp']:
        return jsonify(hit['data'])

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        f_apple = ex.submit(_bc_lookup_apple_canvas, title, artist, album)
        f_tidal = ex.submit(_bc_lookup_tidal_canvas, title, artist)
        f_comm = ex.submit(_bc_lookup_community_canvas, title, artist)
        res = f_apple.result(timeout=6) or f_tidal.result(timeout=6) or f_comm.result(timeout=6)

    data = res or {'url': None, 'fallbackUrl': None, 'source': None}
    if len(_BC_CANVAS_CACHE) > 256:
        _BC_CANVAS_CACHE.clear()
    _BC_CANVAS_CACHE[ck] = {'data': data, 'exp': now + (21600 if res else 1800)}
    return jsonify(data)


@app.route('/downloads/extension.json', methods=['GET'])
def serve_extension_manifest():
    return jsonify({
        'version': '1.10.1',
        'builtAt': '2026-12-15T00:00:00Z',
        'files': {'chrome': '', 'firefox': ''},
    })


@app.route('/models/<path:filename>', methods=['GET'])
def serve_music_models(filename):
    models_dir = os.path.join(MUSIC_APP_DIR, 'models')
    if os.path.isfile(os.path.join(models_dir, filename)):
        resp = send_from_directory(models_dir, filename)
        resp.headers['Cache-Control'] = 'public, max-age=604800'
        return resp
    return "Not found", 404


@app.route('/music-app', methods=['GET'])
def serve_music_app_root_redirect():
    return redirect('/music-app/home', code=302)


@app.route('/music-app/', methods=['GET'])
@app.route('/music-app/<path:subpath>', methods=['GET'])
def serve_music_app(subpath=''):
    if not os.path.isdir(MUSIC_APP_DIR):
        return "Music app bundle not built yet", 404
    clean = (subpath or '').lstrip('/')
    full = os.path.normpath(os.path.join(MUSIC_APP_DIR, clean))
    if clean and full.startswith(MUSIC_APP_DIR + os.sep) and os.path.isfile(full):
        mtype, _ = mimetypes.guess_type(full)
        if full.endswith('.wasm'):
            mtype = 'application/wasm'
        elif full.endswith('.onnx'):
            mtype = 'application/octet-stream'
        resp = send_from_directory(MUSIC_APP_DIR, clean, mimetype=mtype)
        if clean.startswith('assets/') or clean.startswith('models/'):
            resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        else:
            resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        return resp
    last_seg = clean.rsplit('/', 1)[-1]
    if clean.startswith(('assets/', 'models/')) or ('.' in last_seg and not clean.endswith('.html')):
        return "Asset not found", 404
    resp = send_from_directory(MUSIC_APP_DIR, 'index.html')
    resp.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return resp


@app.route('/api/theme-intro-asset')
def theme_intro_asset():
    """Return local MP4/WebM intro path if present so GTA 6 intro can play without external embed UI."""
    return jsonify({'url': _find_theme_media('gta6-intro')})

@app.route('/api/theme-switch-asset')
def theme_switch_asset():
    """Return local MP4/WebM view-switch transition clip path if present."""
    return jsonify({'url': _find_theme_media('gta6-switch')})

@app.route('/api/shubh-intro-asset')
def shubh_intro_asset():
    """Return local MP4 intro clip path for the SHUBH artist theme."""
    return jsonify({'url': _find_theme_media('shubh-intro')})

@app.route('/')
def serve_index():
    response = send_from_directory('.', 'index.html')
    response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return response

@app.route('/<path:path>')
def serve_static(path):
    safe_paths = ['index.html', 'manifest.json', 'sw.js', 'robots.txt', 'sitemap.xml', 'srmhubindexnow2026.txt']
    safe_folders = ['images', 'css', 'js', 'fonts', 'themes', 'audio', 'video']
    is_safe = path in safe_paths or path.endswith('.txt') or any(path.startswith(f"{f}/") for f in safe_folders)
    if not is_safe:
        return "Access Denied", 403
        
    response = send_from_directory('.', path)
    clean_p = path.lower().strip()
    # sw.js must never be cached; HTML uses ETag revalidation (304) instead of no-store to save 1.5MB/load
    if clean_p == 'sw.js' or clean_p.endswith('/sw.js'):
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    elif clean_p in ('manifest.json', 'index.html') or clean_p.endswith(('/manifest.json', '.html')):
        response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    elif path.startswith(('images/', 'audio/', 'video/')) or path.endswith(('.css', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp', '.woff', '.woff2', '.wav', '.mp3', '.mp4', '.webm')):
        response.headers['Cache-Control'] = 'public, max-age=2592000'
    elif path.endswith('.js') and clean_p != 'sw.js':
        response.headers['Cache-Control'] = 'public, max-age=2592000'
    return response

def _bc_prewarm_worker():
    """Pre-warm India visitorData, YouTube bootstrap scripts, and Home/Explore feeds in RAM."""
    try:
        _bc_get_in_visitor_data()
        for url in (
            'https://www.youtube.com/sw.js_data',
            'https://www.youtube.com/iframe_api',
        ):
            r = _BC_HTTP.get(url, headers={'Accept-Language': 'en-IN,en;q=0.9', 'User-Agent': 'Mozilla/5.0 Chrome/135.0.0.0'}, timeout=12)
            if r.ok:
                raw_bytes = r.content
                in_vd = _BC_IN_VISITOR.get('val')
                if url.endswith('/sw.js_data') and in_vd:
                    try:
                        txt = raw_bytes.decode('utf-8', errors='replace')
                        txt = re.sub(r'"VISITOR_DATA"\s*:\s*"[^"]+"', f'"VISITOR_DATA":"{in_vd}"', txt)
                        raw_bytes = txt.encode('utf-8')
                    except Exception:
                        pass
                hdrs = {'Access-Control-Allow-Origin': '*', 'Access-Control-Expose-Headers': '*', 'Content-Length': str(len(raw_bytes))}
                if r.headers.get('Content-Type'):
                    hdrs['Content-Type'] = r.headers['Content-Type']
                _bc_cache_set(('GET', url), 200, hdrs, raw_bytes)
        in_vd = _BC_IN_VISITOR.get('val')
        for bid in ('FEmusic_home', 'FEmusic_explore', 'FEmusic_moods_and_genres'):
            payload = {'context': {'client': {'clientName': 'WEB_REMIX', 'clientVersion': '1.20260401.01.00', 'hl': 'en', 'gl': 'IN'}}, 'browseId': bid}
            if in_vd:
                payload['context']['client']['visitorData'] = in_vd
            r = _BC_HTTP.post(
                'https://music.youtube.com/youtubei/v1/browse?alt=json&prettyPrint=false',
                headers={'Origin': 'https://music.youtube.com', 'Referer': 'https://music.youtube.com/', 'Accept-Language': 'en-IN,en;q=0.9', 'User-Agent': 'Mozilla/5.0 Chrome/135.0.0.0'},
                json=payload,
                timeout=12,
            )
            if r.ok:
                hdrs = {'Access-Control-Allow-Origin': '*', 'Access-Control-Expose-Headers': '*', 'Content-Type': r.headers.get('Content-Type', 'application/json'), 'Content-Length': str(len(r.content))}
                _bc_cache_set(('POST_BROWSE', bid, ''), 200, hdrs, r.content)
        _build_india_home_payload()
        _bc_get_apple_token()
    except Exception:
        pass


if os.environ.get('WERKZEUG_RUN_MAIN') != 'false':
    threading.Thread(target=_bc_prewarm_worker, daemon=True).start()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 5000)))