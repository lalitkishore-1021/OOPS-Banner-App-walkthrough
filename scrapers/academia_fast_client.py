"""
Academia Direct Fast Client
===========================
Direct HTTP client for academia.srmist.edu.in using Zoho signin.ac endpoint:
- Instant login (~1.6s)
- Fast failure detection on wrong credentials (~1.5s)
- Decodes Zoho HTML to parse:
  * Registered Courses (Code, Title, Credits, Faculty, Slot, Room)
  * Student Profile & Advisors
  * 5-day Timetable mapped from Unified Grid
- Total elapsed time: ~2.5 - 3.5s!
"""

import html
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional
from bs4 import BeautifulSoup
import requests

SRM_PERIOD_TIMES = [
    {"period": 1, "start": "08:00", "end": "08:50", "time": "08:00 - 08:50"},
    {"period": 2, "start": "08:50", "end": "09:40", "time": "08:50 - 09:40"},
    {"period": 3, "start": "09:45", "end": "10:35", "time": "09:45 - 10:35"},
    {"period": 4, "start": "10:40", "end": "11:30", "time": "10:40 - 11:30"},
    {"period": 5, "start": "11:35", "end": "12:25", "time": "11:35 - 12:25"},
    {"period": 6, "start": "01:25", "end": "02:15", "time": "01:25 - 02:15"},
    {"period": 7, "start": "02:20", "end": "03:10", "time": "02:20 - 03:10"},
    {"period": 8, "start": "03:15", "end": "04:05", "time": "03:15 - 04:05"},
    {"period": 9, "start": "04:05", "end": "04:55", "time": "04:05 - 04:55"},
    {"period": 10, "start": "04:55", "end": "05:45", "time": "04:55 - 05:45"},
]

def clean_text(text: Any) -> str:
    if not text:
        return ""
    return re.sub(r'\s+', ' ', str(text)).strip()

def smart_extract_zoho(raw_html: str) -> Optional[str]:
    if not raw_html:
        return None
    m = re.search(r"sanitize\(['\"](.+?)['\"]\)", raw_html, re.DOTALL)
    if m:
        content = m.group(1)
        content = re.sub(r'\\x([0-9a-fA-F]{2})', lambda match: chr(int(match.group(1), 16)), content)
        try:
            content = content.encode('utf-8').decode('unicode_escape')
        except Exception:
            pass
        return content.replace(r'\/', '/').replace(r'\-', '-').replace(r"\'", "'").replace(r'\"', '"').replace(r'\\', '\\')
    soup = BeautifulSoup(raw_html, 'html.parser')
    hidden = soup.find('div', class_='zc-pb-embed-placeholder-content')
    if hidden and hidden.has_attr('zmlvalue'):
        return html.unescape(hidden['zmlvalue']).replace(r'\-', '-').replace(r'\/', '/')
    return None

def _terminate_academia_sessions(
    session: requests.Session,
    redirect_uri: str,
    uri_prefix: str,
    service_url: str,
    base_url: str,
    nav_headers: Dict[str, str],
    api_headers: Dict[str, str],
    clean_user: str,
) -> None:
    """Clear Zoho concurrent session blocks/reminders when Academia hits active-session limit."""
    print(f"[{clean_user}] Handling Academia session limit prompt ({redirect_uri.split('?')[0]})...", flush=True)
    try:
        session.get(redirect_uri, headers=nav_headers, timeout=10)
    except Exception:
        pass
    fresh_csr = session.cookies.get('iamcsr', '')
    term_headers = {
        **api_headers,
        'Referer': redirect_uri,
        **({'X-ZCSRF-TOKEN': f'iamcsrcoo={fresh_csr}'} if fresh_csr else {}),
    }
    if 'block-sessions' in redirect_uri:
        try:
            del_r = session.delete(f'{base_url}{uri_prefix}/webclient/v1/announcement/pre/blocksessions', headers=term_headers, timeout=10)
            print(f"[{clean_user}] Blocked sessions cleared (HTTP {del_r.status_code})", flush=True)
        except Exception as e:
            print(f"[{clean_user}] Warning clearing blocked sessions: {e}", flush=True)
    else:
        try:
            del_r = session.delete(f'{base_url}{uri_prefix}/webclient/v1/account/self/user/self/activesessions', headers=term_headers, timeout=10)
            print(f"[{clean_user}] Active sessions cleared (HTTP {del_r.status_code})", flush=True)
        except Exception as e:
            print(f"[{clean_user}] Warning clearing active sessions: {e}", flush=True)
        try:
            session.get(
                f'{base_url}{uri_prefix}/announcement/sessions-reminder/next',
                params={'status': '2', 'serviceurl': service_url, 'service_language': 'en', 'orgtype': '40'},
                headers={**nav_headers, 'Referer': redirect_uri},
                allow_redirects=True,
                timeout=12,
            )
        except Exception as e:
            print(f"[{clean_user}] Warning confirming session closure: {e}", flush=True)


def _login_academia_v2(session: requests.Session, clean_user: str, password: str, t0: float) -> Optional[Dict[str, Any]]:
    """
    Authenticate with Academia via Zoho IAM v2 (lookup -> primary/password -> redirect).
    Returns None when session cookies are ready, or an error dict on failure.
    """
    base_url = 'https://academia.srmist.edu.in'
    service_url = f'{base_url}/portal/academia-academic-services/redirectFromLogin'
    ua = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
    nav_headers = {
        'User-Agent': ua,
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9',
    }

    encoded_service = urllib.parse.quote(service_url, safe='')
    default_signin = (
        f'{base_url}/accounts/p/40-10002227248/signin'
        f'?hide_fp=true&orgtype=40&service_language=en&servicename=ZohoCreator'
        f'&serviceurl={encoded_service}'
        '&css_url=/49910842/academia-academic-services/downloadPortalCustomCss/login&dcc=true'
    )
    signin_url = default_signin
    uri_prefix = '/accounts/p/40-10002227248'
    try:
        r_signin = session.get(signin_url, headers={**nav_headers, 'Referer': f'{base_url}/'}, timeout=12)
        m_prefix = re.search(r"uriPrefix\s*=\s*['\"]([^'\"]+)['\"]", r_signin.text)
        if m_prefix:
            uri_prefix = m_prefix.group(1).strip()
    except Exception as e_direct:
        print(f"[{clean_user}] Direct signin retry via home ({e_direct})", flush=True)
        r_signin = None

    # Fallback: fetch landing page to discover iframe signin URL if direct signin didn't yield iamcsr
    if not session.cookies.get('iamcsr'):
        try:
            r_home = session.get(f'{base_url}/', headers=nav_headers, timeout=12)
            m_iframe = re.search(r'https://academia\.srmist\.edu\.in/accounts/p/[^\s"\'<>]+signin[^\s"\'<>]*', r_home.text)
            if m_iframe:
                signin_url = html.unescape(m_iframe.group(0))
            r_signin = session.get(signin_url, headers={**nav_headers, 'Referer': f'{base_url}/'}, timeout=12)
            m_prefix = re.search(r"uriPrefix\s*=\s*['\"]([^'\"]+)['\"]", r_signin.text)
            if m_prefix:
                uri_prefix = m_prefix.group(1).strip()
        except Exception as e2:
            return {'success': False, 'error': f'Network error loading Academia login frame: {str(e2)}'}

    iamcsr = session.cookies.get('iamcsr', '')
    if not iamcsr:
        print(f"[{clean_user}] Missing iamcsr cookie (cookies={list(session.cookies.keys())})", flush=True)
        return {'success': False, 'error': 'Academia login security token missing. Please try again.'}

    api_headers = {
        'User-Agent': ua,
        'Accept': '*/*',
        'Origin': base_url,
        'Referer': signin_url,
        'X-ZCSRF-TOKEN': f'iamcsrcoo={iamcsr}',
    }
    cli_time = str(int(time.time() * 1000))
    lookup_url = f'{base_url}{uri_prefix}/signin/v2/lookup/{urllib.parse.quote(clean_user, safe="")}'
    try:
        r_lookup = session.post(
            lookup_url,
            data={
                'mode': 'primary',
                'cli_time': cli_time,
                'orgtype': '40',
                'service_language': 'en',
                'serviceurl': service_url,
            },
            headers={**api_headers, 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8'},
            timeout=12,
        )
        lj = r_lookup.json()
    except Exception as e:
        print(f"[{clean_user}] Academia lookup error: {e}", flush=True)
        return {'success': False, 'error': f'Academia lookup failed: {str(e)}'}

    lookup_obj = lj.get('lookup') if isinstance(lj, dict) else None
    if not isinstance(lookup_obj, dict) or not lookup_obj.get('identifier') or not lookup_obj.get('digest'):
        l_msg = (lj.get('localized_message') or lj.get('message') or 'Account lookup failed.') if isinstance(lj, dict) else 'Invalid lookup response.'
        l_codes = ({e.get('code') for e in (lj.get('errors') or []) if isinstance(e, dict)} | ({lj.get('code')} if lj.get('code') else set())) if isinstance(lj, dict) else set()
        print(f"[{clean_user}] Lookup failed: codes={l_codes} msg={l_msg}", flush=True)
        if any('HIP' in str(c) or 'CAP' in str(c) for c in l_codes) or 'captcha' in l_msg.lower():
            return {'success': False, 'error': 'Academia security check (CAPTCHA) required. Please try again in 1 minute.'}
        return {'success': False, 'auth_failed': True, 'error': 'Wrong NetID/Email or Academia account does not exist.'}

    zuid = lookup_obj['identifier']
    digest = lookup_obj['digest']
    pwd_url = f'{base_url}{uri_prefix}/signin/v2/primary/{zuid}/password'
    try:
        r_pwd = session.post(
            pwd_url,
            params={
                'digest': digest,
                'cli_time': cli_time,
                'orgtype': '40',
                'service_language': 'en',
                'serviceurl': service_url,
            },
            json={'passwordauth': {'password': password}},
            headers={**api_headers, 'Content-Type': 'application/json;charset=UTF-8'},
            timeout=12,
        )
        pj = r_pwd.json()
    except Exception as e:
        print(f"[{clean_user}] Academia password auth response error: {e}", flush=True)
        return {'success': False, 'error': f'Academia password verification failed: {str(e)}'}

    st_code = pj.get('status_code')
    code = pj.get('code')
    err_codes = {e.get('code') for e in (pj.get('errors') or []) if isinstance(e, dict)} | ({code} if code else set())
    if not (isinstance(st_code, int) and 200 <= st_code <= 299) or pj.get('errors'):
        loc_msg = pj.get('localized_message') or pj.get('message') or 'Invalid Academia credentials.'
        print(f"[{clean_user}] Password auth rejected: status={st_code} codes={err_codes} msg={loc_msg}", flush=True)
        if 'IN102' in err_codes or 'IN101' in err_codes or any(w in loc_msg.lower() for w in ('password', 'incorrect', 'invalid', 'mismatch')):
            return {'success': False, 'auth_failed': True, 'error': f"{loc_msg.rstrip('.')}. Make sure this is your Academia password!"}
        if any('HIP' in str(c) or 'CAP' in str(c) for c in err_codes) or 'captcha' in loc_msg.lower():
            return {'success': False, 'error': 'Academia security check (CAPTCHA) required. Please try again in 1 minute.'}
        return {'success': False, 'error': loc_msg}

    if code == 'MFA302':
        print(f"[{clean_user}] Academia MFA prompt detected", flush=True)
        return {'success': False, 'error': 'Two-factor authentication (MFA) is enabled on your Academia account.'}

    res_name = pj.get('resource_name') or 'passwordauth'
    auth_obj = pj.get(res_name) if isinstance(pj.get(res_name), dict) else (pj.get('passwordauth') or {})
    redirect_uri = auth_obj.get('redirect_uri') if isinstance(auth_obj, dict) else None
    finalized = False
    if redirect_uri:
        if redirect_uri.startswith('/'):
            redirect_uri = base_url + redirect_uri
        if 'block-sessions' in redirect_uri or 'sessions-reminder' in redirect_uri:
            _terminate_academia_sessions(session, redirect_uri, uri_prefix, service_url, base_url, nav_headers, api_headers, clean_user)
        else:
            try:
                r_red = session.get(redirect_uri, headers={**nav_headers, 'Referer': signin_url}, allow_redirects=True, timeout=12)
                if 'block-sessions' in (r_red.url or '') or 'sessions-reminder' in (r_red.url or ''):
                    _terminate_academia_sessions(session, r_red.url, uri_prefix, service_url, base_url, nav_headers, api_headers, clean_user)
                else:
                    red_urls = [r_red.url or ''] + [getattr(h, 'url', '') for h in (r_red.history or [])]
                    if any('academia-academic-services' in u or 'redirectFromLogin' in u for u in red_urls) and 'signin' not in (r_red.url or '').lower():
                        finalized = True
            except Exception as e:
                print(f"[{clean_user}] Redirect follow warning: {e}", flush=True)

    # Ensure Zoho Creator portal session cookies are finalized on academia-academic-services only if not reached via redirect
    if not finalized:
        try:
            session.get(service_url, headers=nav_headers, allow_redirects=True, timeout=10)
        except Exception:
            pass

    print(f"[{clean_user}] Logged into Academia (IAM v2) in {time.time()-t0:.2f}s!", flush=True)
    return None


def fetch_academia_fast(email: str, password: str, batch_override: Optional[Any] = None) -> Dict[str, Any]:
    t0 = time.time()
    clean_user = email.strip()
    if '@' not in clean_user:
        clean_user += '@srmist.edu.in'

    session = requests.Session()
    try:
        from requests.adapters import HTTPAdapter
        adapter = HTTPAdapter(pool_connections=12, pool_maxsize=12)
        session.mount('https://', adapter)
        session.mount('http://', adapter)
    except Exception:
        pass
    headers = {
        'Origin': 'https://academia.srmist.edu.in',
        'Referer': 'https://academia.srmist.edu.in/',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
    }

    auth_err = _login_academia_v2(session, clean_user, password, t0)
    if auth_err is not None:
        return auth_err

    # 1. Fetch ALL My_Time_Table, My_Attendance, and Unified_Time_Table Batch 1/2 pages in parallel
    import concurrent.futures

    def fetch_page_candidate(page_name: str) -> Optional[str]:
        u = f'https://academia.srmist.edu.in/srm_university/academia-academic-services/page/{page_name}'
        try:
            r = session.get(u, headers=headers, timeout=10)
            if r.status_code == 200 and len(r.text) > 100:
                ext = smart_extract_zoho(r.text)
                if ext and len(ext) > 100:
                    return ext
        except Exception:
            pass
        return None

    def resolve_priority(futs: List[concurrent.futures.Future], required_keywords: List[str]) -> Optional[str]:
        for fut in futs:
            try:
                h = fut.result(timeout=18)
                if h and any(k.lower() in h.lower() for k in required_keywords):
                    return h
            except Exception:
                pass
        return None

    tt_candidates = ['My_Time_Table_2024_25', 'My_Time_Table_2025_26', 'My_Time_Table_2023_24', 'My_Time_Table']
    att_candidates = ['My_Attendance_2024_25', 'My_Attendance', 'My_Attendance_2025_26', 'My_Attendance_2023_24', 'Attendance']

    prof_html = None
    att_html = None

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=12)
    tt_futs = [executor.submit(fetch_page_candidate, c) for c in tt_candidates]
    att_futs = [executor.submit(fetch_page_candidate, c) for c in att_candidates]
    grid_futs = {
        '1': executor.submit(fetch_page_candidate, 'Unified_Time_Table_2025_Batch_1'),
        '2': executor.submit(fetch_page_candidate, 'Unified_Time_Table_2025_Batch_2'),
    }

    res_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    f_tt = res_pool.submit(
        resolve_priority,
        tt_futs,
        ['Course Code', 'Faculty Advisor', 'Academic Advisor', 'Student Name', 'Registration Number']
    )
    f_att = res_pool.submit(
        resolve_priority,
        att_futs,
        ['Hours Conducted', 'Attn %', 'Attendance %', 'Course Code', 'Test Performance']
    )
    try:
        prof_html = f_tt.result(timeout=25)
    except Exception as e:
        print(f"[{clean_user}] Timetable page fetch error: {e}", flush=True)
    try:
        att_html = f_att.result(timeout=25)
    except Exception as e:
        print(f"[{clean_user}] Attendance page fetch error: {e}", flush=True)
    res_pool.shutdown(wait=False)
    executor.shutdown(wait=False)

    if not prof_html and not att_html:
        print(f"[{clean_user}] Page extraction failed: prof_html=None att_html=None (status/auth cookie issue)", flush=True)
        return {'success': False, 'error': 'Could not extract academic data from Academia.'}

    soup_p = BeautifulSoup(prof_html or att_html, 'html.parser')
    tables = soup_p.find_all('table')

    clean_net_id = clean_user.split('@')[0].upper()
    clean_net_id_lower = clean_user.split('@')[0].lower()
    clean_email = clean_user if '@' in clean_user else f"{clean_user}@srmist.edu.in"
    profile = {
        'name': '',
        'reg_no': clean_net_id,
        'net_id': clean_net_id_lower,
        'email': clean_email,
        'program': '',
        'department': '',
        'semester': '',
        'batch': '1',
        'section': '',
        'fa_name': '',
        'fa_email': '',
        'fa_phone': '',
        'aa_name': '',
        'aa_email': '',
        'aa_phone': ''
    }

    def get_element_by_label(label_text):
        label_node = soup_p.find(string=lambda text: text and label_text.lower() in text.lower())
        if label_node:
            label_td = label_node.find_parent("td")
            if label_td:
                value_td = label_td.find_next_sibling("td")
                if value_td:
                    found = value_td.find("strong") or value_td.find("div")
                    return found if found else value_td
        return None

    el = get_element_by_label("Registration Number") or get_element_by_label("Register No")
    if el: profile["reg_no"] = clean_text(el.get_text())

    el = get_element_by_label("Student Name") or get_element_by_label("Name")
    if el: profile["name"] = clean_text(el.get_text())

    el = get_element_by_label("Program")
    if el: profile["program"] = clean_text(el.get_text())

    el = get_element_by_label("Semester")
    if el: profile["semester"] = clean_text(el.get_text())

    el = get_element_by_label("Combo / Batch") or get_element_by_label("Batch")
    if el:
        val = clean_text(el.get_text())
        m_batch_explicit = re.search(r'batch\D*([12])', val, re.I)
        if m_batch_explicit:
            profile["batch"] = m_batch_explicit.group(1)
        elif '/' in val:
            after_slash = val.split('/')[-1].strip()
            m_slash = re.search(r'\b([12])\b', after_slash)
            if m_slash:
                profile["batch"] = m_slash.group(1)
        else:
            m_b = re.search(r'\b([12])\b', val)
            if m_b:
                profile["batch"] = m_b.group(1)

    el = get_element_by_label("Department") or get_element_by_label("Institution")
    if el:
        full = clean_text(el.get_text())
        profile["department"] = full
        font = el.find("font")
        if font:
            sec = clean_text(font.get_text())
            profile["section"] = sec
            profile["department"] = full.replace(sec, "").rstrip("-").strip()

    # Parse Advisors
    for td in soup_p.find_all('td'):
        txt = td.get_text(separator='\n')
        if 'Faculty Advisor' in txt:
            lines = [l.strip() for l in txt.split('\n') if l.strip()]
            for i, l in enumerate(lines):
                if 'Faculty Advisor' in l and i > 0:
                    profile['fa_name'] = lines[i-1]
            em = re.search(r'[\w\.-]+@srmist\.edu\.in', txt)
            if em: profile['fa_email'] = em.group(0)
            ph = re.search(r'\b\d{10}\b', txt)
            if ph: profile['fa_phone'] = ph.group(0)

        if 'Academic Advisor' in txt:
            lines = [l.strip() for l in txt.split('\n') if l.strip()]
            for i, l in enumerate(lines):
                if 'Academic Advisor' in l and i > 0:
                    profile['aa_name'] = lines[i-1]
            em = re.search(r'[\w\.-]+@srmist\.edu\.in', txt)
            if em: profile['aa_email'] = em.group(0)
            ph = re.search(r'\b\d{10}\b', txt)
            if ph: profile['aa_phone'] = ph.group(0)

    # Parse Registered Courses
    course_map = {}
    registered_courses = []
    course_table = None
    for t in tables:
        if "Course Code" in t.get_text():
            course_table = t
            break

    if course_table:
        all_cells = course_table.find_all('td')
        COL_COUNT = 11
        start_index = 0
        for i, cell in enumerate(all_cells):
            txt = clean_text(cell.get_text())
            if txt == "1":
                if i+1 < len(all_cells):
                    next_txt = clean_text(all_cells[i+1].get_text())
                    if re.match(r'^\d+', next_txt) or len(next_txt) > 4:
                        start_index = i
                        break
        curr = start_index
        while curr + 10 < len(all_cells):
            try:
                cols = all_cells[curr: curr + COL_COUNT]
                c_code = clean_text(cols[1].get_text())
                c_name = clean_text(cols[2].get_text())
                c_credits = clean_text(cols[3].get_text())
                c_type_raw = clean_text(cols[6].get_text())
                c_faculty = clean_text(cols[7].get_text())
                c_slot_raw = clean_text(cols[8].get_text())
                c_room = clean_text(cols[9].get_text())

                if not c_code or len(c_code) < 3:
                    curr += COL_COUNT
                    continue
                if "Lab Based" in c_faculty:
                    c_faculty = "Unknown"

                credit_val = float(c_credits) if c_credits and c_credits.replace('.','',1).isdigit() else 3.0
                c_data = {
                    "code": c_code,
                    "course_code": c_code,
                    "title": c_name,
                    "course_title": c_name,
                    "credit": credit_val,
                    "credits": credit_val,
                    "type": c_type_raw,
                    "faculty": c_faculty,
                    "room": c_room,
                    "slot": c_slot_raw
                }
                registered_courses.append(c_data)

                clean_slots = [s.strip() for s in c_slot_raw.replace('-', ' ').replace('/', ' ').replace(',', ' ').replace('+', ' ').split() if s.strip()]
                for s in clean_slots:
                    if s:
                        is_prac = s.upper().startswith('P') or s.upper().startswith('L') or s.upper() == 'LAB'
                        fd = c_data.copy()
                        fd["type"] = "Practical" if is_prac else "Theory"
                        course_map[s] = fd

                curr += COL_COUNT
            except IndexError:
                break

    # 2. Fetch Unified Timetable Grid for student's batch
    # Auto-detect batch from lab slots
    # SRM Batch 1 Lab Slots: Day 1: P6-P10, Day 2: P11-P15, Day 3: P26-P30, Day 4: P31-P35, Day 5: P46-P50
    # SRM Batch 2 Lab Slots: Day 1: P1-P5, Day 2: P16-P20, Day 3: P21-P25, Day 4: P36-P40, Day 5: P41-P45
    B1_LAB_NUMS = set(range(6, 11)) | set(range(11, 16)) | set(range(26, 31)) | set(range(31, 36)) | set(range(46, 51))
    B2_LAB_NUMS = set(range(1, 6)) | set(range(16, 21)) | set(range(21, 26)) | set(range(36, 41)) | set(range(41, 46))

    b1_hits, b2_hits = 0, 0
    for c in registered_courses:
        slot_raw = str(c.get("slot", "")).upper()
        for m_slot in re.finditer(r'P(\d+)(?:\s*-\s*P?(\d+))?', slot_raw):
            start_num = int(m_slot.group(1))
            end_num = int(m_slot.group(2)) if m_slot.group(2) else start_num
            for p_num in range(start_num, end_num + 1):
                if p_num in B1_LAB_NUMS:
                    b1_hits += 1
                if p_num in B2_LAB_NUMS:
                    b2_hits += 1

    if b1_hits > b2_hits:
        batch_num = "1"
    elif b2_hits > b1_hits:
        batch_num = "2"
    elif batch_override and str(batch_override) in ("1", "2"):
        batch_num = str(batch_override)
    else:
        batch_num = profile.get("batch", "1")
        if batch_num not in ("1", "2"):
            batch_num = "1"

    profile["batch"] = batch_num

    grid_html = None
    f_grid = grid_futs.get(batch_num)
    if f_grid is not None:
        try:
            grid_html = f_grid.result(timeout=12)
        except Exception:
            grid_html = None

    if not grid_html:
        grid_url = f"https://academia.srmist.edu.in/srm_university/academia-academic-services/page/Unified_Time_Table_2025_Batch_{batch_num}"
        try:
            r_grid = session.get(grid_url, headers=headers, timeout=10)
            grid_html = smart_extract_zoho(r_grid.text)
        except Exception:
            pass

    if not grid_html:
        try:
            grid_url = f"https://academia.srmist.edu.in/srm_university/academia-academic-services/page/Unified_Time_Table_2025_batch_{batch_num}"
            r_grid = session.get(grid_url, headers=headers, timeout=8)
            grid_html = smart_extract_zoho(r_grid.text)
        except Exception:
            pass

    final_tt = {"1": [], "2": [], "3": [], "4": [], "5": []}
    if grid_html and course_map:
        soup_g = BeautifulSoup(grid_html, 'html.parser')
        grid_table = None
        for t in soup_g.find_all('table'):
            txt = t.get_text().lower()
            if "day 1" in txt and ("08:00" in txt or "from" in txt):
                grid_table = t
                break

        if grid_table:
            rows = grid_table.find_all('tr')
            time_headers = []
            for row in rows:
                row_txt = clean_text(row.get_text())
                if 'FROM' in row_txt.upper() or '08:00' in row_txt:
                    cells = row.find_all(['td', 'th'])
                    for c in cells[1:]:
                        t_txt = clean_text(c.get_text())
                        if ':' in t_txt and 'day' not in t_txt.lower():
                            time_headers.append(t_txt)
                    if time_headers:
                        break

            if not time_headers or len(time_headers) < 10:
                time_headers = [
                    "08:00 - 08:50", "08:50 - 09:40", "09:45 - 10:35", "10:40 - 11:30",
                    "11:35 - 12:25", "12:25 - 01:25", "01:25 - 02:15", "02:20 - 03:10",
                    "03:15 - 04:05", "04:05 - 04:55", "04:55 - 05:45", "05:45 - 06:30"
                ]

            for row in rows:
                cols = row.find_all('td')
                if not cols:
                    continue
                day_text = clean_text(cols[0].get_text())
                day_match = re.search(r'Day\s*(\d+)', day_text, re.I)
                if not day_match:
                    continue
                day_num = day_match.group(1)
                if day_num not in final_tt:
                    continue

                for i, cell in enumerate(cols[1:]):
                    if i >= len(time_headers):
                        break
                    raw_slot = clean_text(cell.get_text())
                    slot_code = raw_slot.split('/')[0].strip()
                    if not slot_code or slot_code in ("-", "X", "LUNCH"):
                        continue
                    if slot_code not in course_map:
                        continue

                    details = course_map[slot_code]
                    time_header = time_headers[i]
                    times = [t.strip() for t in time_header.split('-')]
                    t_from = times[0] if len(times) > 0 else ''
                    t_to = times[1] if len(times) > 1 else ''

                    entry = {
                        "time": time_header,
                        "time_from": t_from,
                        "time_to": t_to,
                        "subject": f"{details['title']} ({details['code']})",
                        "code": details['code'],
                        "room": details.get('room', 'TBA'),
                        "faculty": details.get('faculty', ''),
                        "type": details.get('type', 'Theory'),
                        "slot": slot_code,
                        "period": i + 1,
                        "period_end": i + 1
                    }

                    last = final_tt[day_num][-1] if final_tt[day_num] else None
                    if last and last["code"] == entry["code"] and last["room"] == entry["room"] and last["period_end"] + 1 == entry["period"]:
                        last["time"] = f"{last['time_from']} - {entry['time_to']}"
                        last["time_to"] = entry["time_to"]
                        last["period_end"] = entry["period"]
                        last["slot"] = f"{last['slot']}, {entry['slot']}"
                    else:
                        final_tt[day_num].append(entry)

    attendance_data = []
    marks_data = []
    if att_html:
        try:
            from scrapers.academia_direct_scraper import parse_attendance_and_marks
            att_soup = BeautifulSoup(att_html, 'html.parser')
            attendance_data, marks_data = parse_attendance_and_marks(att_soup, registered_courses)
            if not attendance_data:
                attendance_data, marks_data = _parse_ratio_attendance_and_marks(att_html, registered_courses)
            print(f"[{clean_user}] Scraped from Academia: {len(attendance_data)} attendance courses, {len(marks_data)} marks subjects in {time.time()-t0:.2f}s!", flush=True)
        except Exception as ae:
            print(f"[{clean_user}] Academia attendance/marks parse error: {ae}", flush=True)

    total_classes = sum(len(v) for v in final_tt.values() if isinstance(v, list))
    final_tt["batch"] = str(batch_num)
    print(f"[{clean_user}] Timetable extracted: {total_classes} classes across 5 days in {time.time()-t0:.2f}s!", flush=True)

    return {
        'success': True,
        'profile': profile,
        'timetable': final_tt,
        'courses': registered_courses,
        'data': attendance_data,
        'marks': marks_data,
        'day_order': 1,
        'elapsed': time.time() - t0
    }

def _parse_ratio_attendance_and_marks(att_html: str, registered_courses: List[Dict[str, Any]]):
    from scrapers.academia_direct_scraper import calculate_bunk_margin_and_needed, get_course_credit
    soup = BeautifulSoup(att_html, 'html.parser')
    att_list = []
    marks_list = []

    for row in soup.find_all('tr'):
        cols = row.find_all('td')
        if len(cols) >= 9:
            code_text = cols[0].get_text(strip=True)
            m = re.match(r"^([A-Z0-9]{6,12})", code_text)
            if m and not any(w in code_text.lower() for w in ['course', 'code', 'total']):
                raw_code = m.group(1)
                clean_code = re.sub(r'(Regular|Theory|Practical|Lab)$', '', raw_code, flags=re.I).strip()
                title = cols[1].get_text(strip=True)
                category = cols[2].get_text(strip=True)
                slot = cols[4].get_text(strip=True) if len(cols) > 4 else ""
                faculty = cols[3].get_text(strip=True) if len(cols) > 3 else ""
                room = cols[5].get_text(strip=True) if len(cols) > 5 else ""

                try:
                    cond_m = re.search(r'\d+', cols[6].get_text(strip=True))
                    abs_m = re.search(r'\d+', cols[7].get_text(strip=True))
                    conducted = int(cond_m.group(0)) if cond_m else 0
                    absent = int(abs_m.group(0)) if abs_m else 0
                    present = max(0, conducted - absent)
                    
                    pct_m = re.search(r'[\d.]+', cols[8].get_text(strip=True))
                    percent = float(pct_m.group(0)) if pct_m else (round((present / conducted) * 100.0, 2) if conducted > 0 else 100.0)
                except Exception:
                    continue

                if conducted > 0 or absent > 0:
                    credit = get_course_credit(clean_code, title, registered_courses)
                    margin, needed, badge = calculate_bunk_margin_and_needed(percent, conducted, absent)
                    att_list.append({
                        "courseTitle": title,
                        "courseCode": clean_code,
                        "category": category or "Theory",
                        "faculty": faculty,
                        "slot": slot,
                        "room": room,
                        "conducted": conducted,
                        "absent": absent,
                        "present": present,
                        "attended": percent,
                        "credit": credit,
                        "credits": credit,
                        "bunk_margin": margin,
                        "classes_needed": needed,
                        "status_badge": badge,
                        "classes_per_cycle": 1
                    })

    for row in soup.find_all('tr'):
        cols = row.find_all('td')
        if len(cols) >= 3:
            code_text = cols[0].get_text(strip=True)
            m = re.match(r"^([A-Z0-9]{6,12})", code_text)
            if not m or any(w in code_text.lower() for w in ['course', 'code', 'total']):
                continue
            c_code = re.sub(r'(Regular|Theory|Practical|Lab)$', '', m.group(1), flags=re.I).strip()
            c_type = cols[1].get_text(strip=True)
            perf_cell = cols[2]

            tests = []
            perf_strings = []
            nested_table = perf_cell.find('table')
            if nested_table:
                for td in nested_table.find_all('td'):
                    parts = [s.strip() for s in td.get_text(separator='\n', strip=True).split('\n') if s.strip()]
                    if len(parts) >= 2 and '/' in parts[0]:
                        h_parts = parts[0].split('/', 1)
                        t_name = h_parts[0].strip()
                        try:
                            max_v = float(h_parts[1].strip())
                            got_v = float(parts[1].strip())
                            tests.append({
                                "test_name": t_name,
                                "max": max_v,
                                "obtained": got_v
                            })
                            perf_strings.append(f"{t_name}/{max_v:.2f} | {got_v:.2f}")
                        except ValueError:
                            pass

            if tests:
                title = c_code
                for rc in registered_courses:
                    if (rc.get('code') or '').upper() == c_code.upper():
                        title = rc.get('title') or rc.get('name') or c_code
                        break
                credit = get_course_credit(c_code, title, registered_courses)
                perf_formatted = "   ".join(perf_strings)
                marks_list.append({
                    "courseTitle": title,
                    "courseCode": c_code,
                    "courseType": c_type or "Theory",
                    "performance": perf_formatted,
                    "Test Performance": perf_formatted,
                    "tests": tests,
                    "credit": credit,
                    "credits": credit
                })

    return att_list, marks_list
