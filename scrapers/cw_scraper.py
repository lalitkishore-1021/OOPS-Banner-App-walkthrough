import concurrent.futures
import json
import os
import re
import socket
import urllib3.util.connection as urllib3_cn

# Force IPv4 socket resolution to prevent Cloudflare IPv6 handshake timeouts on Windows/Linux
try:
    urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
    urllib3_cn.HAS_IPV6 = False
except Exception:
    pass

import requests

from scrapers.academia_direct_scraper import calculate_bunk_margin_and_needed, get_course_credit

CW_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Origin': 'https://campusweb.in',
    'Referer': 'https://campusweb.in/',
    'X-Client': 'web',
    'X-Device-Platform': 'Windows',
    'X-Device-Name': 'Chrome',
    'X-Device-Model': 'Chrome 131.0.0.0',
    'X-App-Version': '2026.10.08-sessions.3',
    'Accept': 'application/json, text/plain, */*',
    'Content-Type': 'application/json',
    'Sec-Fetch-Site': 'same-site',
    'Sec-Fetch-Mode': 'cors',
    'Sec-Fetch-Dest': 'empty',
    'Accept-Language': 'en-US,en;q=0.9',
}


import urllib.parse


def _redact_proxy_creds(text: str) -> str:
    """Mask embedded proxy credentials before logging or returning diagnostics."""
    return re.sub(r'://[^/\s@]+@', '://***:***@', str(text or ''))


def _normalize_proxy_url(raw: str) -> str:
    """Normalize common proxy formats (URL, host:port, host:port:user:pass) into a requests proxy URL."""
    val = (raw or '').strip()
    if not val:
        return ''
    if '://' in val:
        return val
    parts = val.split(':')
    if len(parts) == 2 and parts[1].isdigit():
        return f"http://{parts[0].strip()}:{parts[1].strip()}"
    if len(parts) == 4 and parts[1].isdigit():
        host, port, user, pwd = (p.strip() for p in parts)
        u_enc = urllib.parse.quote(user, safe='')
        p_enc = urllib.parse.quote(pwd, safe='')
        return f"http://{u_enc}:{p_enc}@{host}:{port}"
    return f"http://{val}"


def _get_configured_proxies():
    """Return normalized proxy list from PORTAL_PROXY / CW_PROXY env vars."""
    raw = (os.environ.get('PORTAL_PROXY') or os.environ.get('CW_PROXY') or '').strip()
    if not raw:
        return []
    out = []
    for item in re.split(r'[,\r\n]+', raw):
        norm = _normalize_proxy_url(item)
        if norm and norm not in out:
            out.append(norm)
    return out


def _create_session(proxy_url: str = None):
    """
    Creates a resilient HTTP session with browser headers, optional proxy, and IPv4 enforcement.
    Uses cloudscraper to bypass Cloudflare anti-bot checks on datacenter IPs.
    """
    try:
        import cloudscraper
        s = cloudscraper.create_scraper(
            browser={
                'browser': 'chrome',
                'platform': 'windows',
                'desktop': True
            }
        )
    except Exception:
        s = requests.Session()
    resolved_proxy = _normalize_proxy_url(proxy_url) if proxy_url is not None else (_get_configured_proxies()[0] if _get_configured_proxies() else '')
    if resolved_proxy:
        s.proxies.update({'http': resolved_proxy, 'https': resolved_proxy})
    s.headers.update(CW_HEADERS)
    return s


def scrape_campusweb(netid: str, portal_pwd: str = "", acad_pwd: str = None):
    """
    Scrapes live SRM Student Portal attendance and internal marks via CampusWeb API (campusweb.in).
    Supports authentication via Student Portal credentials, Academia credentials, or both,
    plus optional PORTAL_PROXY / CW_RELAY_URL routing when cloud datacenter IPs are blocked.
    """
    clean_id = (netid or "").strip()
    if '@' in clean_id:
        clean_id = clean_id.split('@')[0].strip().lower()
    else:
        clean_id = clean_id.lower()

    portal_pwd = (portal_pwd or "").strip()
    acad_pwd = (acad_pwd or "").strip()

    if not clean_id or (not portal_pwd and not acad_pwd):
        return {'success': False, 'error': 'Missing credentials for CampusWeb sync', 'reason': 'missing_credentials'}

    cand_ids = [clean_id]
    if re.match(r'^[a-z]1\d{4}$', clean_id):
        # Auto-correct common typo where student types digit 1 instead of letter l (e.g. b19209 -> bl9209)
        cand_ids.insert(0, clean_id[0] + 'l' + clean_id[2:])

    relay_url = (os.environ.get('CW_RELAY_URL') or '').strip()
    if relay_url and not relay_url.rstrip('/').endswith('/api/cw') and '.vercel.app' in relay_url:
        relay_url = relay_url.rstrip('/') + '/api/cw'
    if relay_url:
        try:
            relay_headers = {'Content-Type': 'application/json'}
            relay_secret = (os.environ.get('CW_RELAY_SECRET') or '').strip()
            if relay_secret:
                relay_headers['X-Relay-Secret'] = relay_secret
            relay_resp = requests.post(
                relay_url,
                headers=relay_headers,
                json={'net_id': cand_ids[0], 'password': portal_pwd, 'acad_pwd': acad_pwd},
                timeout=(4, 8),
            )
            if relay_resp.status_code == 200:
                relay_data = relay_resp.json()
                if relay_data.get('raw_mode') and relay_data.get('success'):
                    return _build_cw_result(
                        relay_data.get('net_id') or cand_ids[0],
                        relay_data.get('att_json') or {},
                        relay_data.get('marks_json') or {},
                    )
                if relay_data.get('success') or relay_data.get('reason') == 'invalid_credentials':
                    return relay_data
                if relay_data.get('reason') == 'cw_client_blocked':
                    print(f"[{clean_id}] CampusWeb relay blocked at region={relay_data.get('region')}: status={relay_data.get('status_code')}")
            else:
                print(f"[{clean_id}] CampusWeb relay returned HTTP {relay_resp.status_code}: {(relay_resp.text or '')[:150]}")
                if not _get_configured_proxies():
                    return {
                        'success': False,
                        'error': f'Student Portal relay error (HTTP {relay_resp.status_code}). Check CW_RELAY_URL and CW_RELAY_SECRET on Render.',
                        'reason': 'cw_relay_error',
                    }
        except Exception as re_err:
            print(f"[{clean_id}] CampusWeb relay notice: {_redact_proxy_creds(re_err)}")
            if not _get_configured_proxies():
                return {
                    'success': False,
                    'error': 'Student Portal relay timed out or unreachable. Check CW_RELAY_URL on Render.',
                    'reason': 'cw_relay_error',
                }

    proxy_candidates = _get_configured_proxies() or [None]
    session = _create_session(proxy_candidates[0])
    has_auth = False
    working_portal_pwd = None
    active_id = clean_id
    headers = dict(CW_HEADERS)
    portal_explicit_reject = False
    portal_blocked = False
    portal_block_status = None
    acad_explicit_reject = False

    for proxy_idx, proxy_url in enumerate(proxy_candidates):
        if proxy_idx > 0:
            session = _create_session(proxy_url)

        for cid in cand_ids:
            headers['X-Net-ID'] = cid.upper()

            # Step 1: Direct Student Portal authentication (candidates)
            cand_portal_pwds = []
            if portal_pwd:
                cand_portal_pwds.append(portal_pwd)
            if acad_pwd and acad_pwd not in cand_portal_pwds:
                cand_portal_pwds.append(acad_pwd)

            for cand_pwd in cand_portal_pwds:
                try:
                    sp_res = session.post(
                        'https://api.campusweb.in/api/student-portal/login',
                        headers=headers,
                        json={'net_id': cid, 'password': cand_pwd},
                        timeout=(4, 6),
                    )
                    resp_snippet = (sp_res.text or "").strip()[:150]
                    print(f"[{cid}] CampusWeb direct Student Portal login attempt: status={sp_res.status_code}, resp={resp_snippet}")
                    if sp_res.status_code == 200:
                        sp_data = sp_res.json()
                        if sp_data.get('status') == 'success' and sp_data.get('session_token'):
                            headers['X-Session-Token'] = sp_data['session_token']
                            headers['X-CSRF-Token'] = 'sp_session=http_only'
                            has_auth = True
                            working_portal_pwd = cand_pwd
                            active_id = cid
                            print(f"[{cid}] CampusWeb direct Student Portal login succeeded!")
                            break
                    elif sp_res.status_code == 401:
                        portal_explicit_reject = True
                    elif sp_res.status_code in (403, 429) or sp_res.status_code >= 500:
                        portal_blocked = True
                        portal_block_status = sp_res.status_code
                        break
                except Exception as e:
                    print(f"[{cid}] CampusWeb direct portal login notice: {_redact_proxy_creds(e)}")

            if has_auth or portal_explicit_reject or portal_blocked:
                break

            # Step 2: Academia authentication via /api/auth/login (only test actual acad_pwd, or portal_pwd if not blocked)
            cand_acad_pwds = []
            if acad_pwd:
                cand_acad_pwds.append(acad_pwd)
            if portal_pwd and portal_pwd not in cand_acad_pwds and not portal_blocked:
                cand_acad_pwds.append(portal_pwd)

            if (not has_auth or not working_portal_pwd) and cand_acad_pwds:
                for cand_pwd in cand_acad_pwds:
                    try:
                        auth_res = session.post(
                            'https://api.campusweb.in/api/auth/login',
                            headers=headers,
                            json={'username': f'{cid}@srmist.edu.in', 'password': cand_pwd},
                            timeout=15,
                        )
                        resp_snippet = (auth_res.text or "").strip()[:150]
                        print(f"[{cid}] CampusWeb Academia auth attempt: status={auth_res.status_code}, resp={resp_snippet}")
                        if auth_res.status_code == 200:
                            auth_data = auth_res.json()
                            if auth_data.get('Status') == 'success':
                                session_token = auth_data.get('sessionToken')
                                cookies_str = auth_data.get('Cookies')
                                if cookies_str:
                                    headers['X-CSRF-Token'] = cookies_str
                                if session_token:
                                    headers['X-Session-Token'] = session_token
                                has_auth = True
                                active_id = cid
                                print(f"[{cid}] CampusWeb Academia auth succeeded!")
                                break
                        elif auth_res.status_code == 401 and acad_pwd and cand_pwd == acad_pwd:
                            acad_explicit_reject = True
                        elif auth_res.status_code in (403, 429) or auth_res.status_code >= 500:
                            portal_blocked = True
                            portal_block_status = portal_block_status or auth_res.status_code
                    except Exception as ae:
                        print(f"[{cid}] CampusWeb Academia auth notice: {_redact_proxy_creds(ae)}")

            if has_auth or portal_explicit_reject:
                break

        if has_auth or portal_explicit_reject:
            break

    if not has_auth:
        if portal_explicit_reject or (not portal_pwd and acad_explicit_reject):
            return {
                'success': False,
                'error': 'Invalid NetID or password. You can reset your password at https://ssp.srmist.edu.in/resetpassword/',
                'reason': 'invalid_credentials'
            }
        if portal_blocked:
            return {
                'success': False,
                'error': f'Student Portal cloud login was blocked from this US server IP (HTTP {portal_block_status or 403}). Configure PORTAL_PROXY or CW_RELAY_URL with an Indian IP on the server, or use Academia login.',
                'reason': 'cw_client_blocked',
                'status_code': portal_block_status or 403,
            }
        return {
            'success': False,
            'error': 'Student Portal login is unreachable via proxy/cloud. Check PORTAL_PROXY on the server or try Academia login.',
            'reason': 'cw_unavailable'
        }

    # Step 3: Fetch Attendance & Marks concurrently (parallel thread pool, 10s timeout)
    payload_with_pwd = {'net_id': active_id, 'password': working_portal_pwd or portal_pwd or acad_pwd}
    payload_no_pwd = {'net_id': active_id}

    att_payloads = [payload_with_pwd] if working_portal_pwd else [payload_no_pwd, payload_with_pwd]
    marks_payloads = [payload_with_pwd] if working_portal_pwd else [payload_no_pwd, payload_with_pwd]

    def _fetch_att():
        for p in att_payloads:
            try:
                r = session.post(
                    'https://api.campusweb.in/api/student-portal/attendance',
                    headers=headers,
                    json=p,
                    timeout=15,
                )
                print(f"[{active_id}] [CAMPUSWEB] Attendance attempt with {list(p.keys())}: status={r.status_code}, len={len(r.text)}")
                if r.status_code == 200:
                    res_j = r.json()
                    if res_j.get('attendance') or res_j.get('data'):
                        return res_j
            except Exception as e:
                print(f"[{active_id}] CampusWeb att fetch notice: {e}")
        return {}

    def _fetch_marks():
        for p in marks_payloads:
            try:
                r = session.post(
                    'https://api.campusweb.in/api/student-portal/marks',
                    headers=headers,
                    json=p,
                    timeout=15,
                )
                print(f"[{active_id}] [CAMPUSWEB] Marks attempt with {list(p.keys())}: status={r.status_code}, len={len(r.text)}")
                if r.status_code == 200:
                    res_j = r.json()
                    if res_j.get('testPerformances') or res_j.get('status') == 'success':
                        return res_j
            except Exception as e:
                print(f"[{active_id}] CampusWeb marks fetch notice: {e}")
        return {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        f_att = ex.submit(_fetch_att)
        f_marks = ex.submit(_fetch_marks)
        att_json = f_att.result()
        marks_json = f_marks.result()

    return _build_cw_result(clean_id, att_json, marks_json)


def _build_cw_result(clean_id: str, att_json: dict, marks_json: dict):
    """Parse raw CampusWeb attendance and marks payloads into normalized hub objects."""
    raw_att_list = []
    if isinstance(att_json, dict):
        raw_att_list = att_json.get('attendance') or att_json.get('data') or []

    # 4. Parse Attendance with Ratio-D metrics
    att_data = []
    for item in raw_att_list:
        code = (item.get('subjectcode', '') or '').strip().upper()
        title = (item.get('subjectdesc', '') or '').strip().upper()
        conducted = int(float(item.get('total', 0)))
        absent = int(float(item.get('absent', 0)))
        present = int(float(item.get('present', conducted - absent)))
        percent = float(item.get('presentpercentage', 0))
        safe_margin, classes_needed, status_badge = calculate_bunk_margin_and_needed(percent, conducted, absent)
        credit = get_course_credit(code, title)

        att_data.append({
            "courseTitle": item.get('subjectdesc', ''),
            "courseCode": code,
            "category": "THEORY",
            "faculty": "",
            "slot": "",
            "room": "",
            "conducted": conducted,
            "absent": absent,
            "present": present,
            "attended": percent,
            "credit": credit,
            "credits": credit,
            "bunk_margin": safe_margin,
            "classes_needed": classes_needed,
            "status_badge": status_badge,
            "classes_per_cycle": 1,
        })

    # 5. Parse Marks with exact test breakdowns
    marks_data = []
    marked_courses = set()
    if isinstance(marks_json, dict) and (marks_json.get('status') == 'success' or marks_json.get('testPerformances')):
        for item in marks_json.get('testPerformances', []):
            ccode = (item.get('courseCode', '') or '').strip().upper()
            marked_courses.add(ccode)

            tests_dict = item.get('tests', {}) if isinstance(item.get('tests'), dict) else {}
            test_list = []
            perf_parts = []
            for test_name, test_info in tests_dict.items():
                if not isinstance(test_info, dict):
                    continue
                scored = float(test_info.get('got', 0) if test_info.get('got') is not None else (test_info.get('scored', 0) or 0))
                max_marks = float(test_info.get('total', 0) if test_info.get('total') is not None else (test_info.get('max', 0) or 0))
                pct = float(test_info.get('percentage', 0) or 0)
                test_list.append({
                    'name': test_name,
                    'test_name': test_name,
                    'testName': test_name,
                    'scored': round(scored, 2),
                    'obtained': round(scored, 2),
                    'got': round(scored, 2),
                    'max': round(max_marks, 2),
                    'total': round(max_marks, 2),
                    'percentage': round(pct, 2)
                })
                if max_marks > 0:
                    perf_parts.append(f"{test_name}/{round(max_marks, 2)} | {round(scored, 2)}")

            total_got = float(item.get('totalMarkGot', 0) if item.get('totalMarkGot') is not None else (item.get('totalScored', 0) or 0))
            total_max = float(item.get('totalMarks', 0) if item.get('totalMarks') is not None else (item.get('totalMax', 0) or 0))
            ctitle = (item.get('courseName') or item.get('courseTitle') or ccode).strip()
            perf_formatted = " \n ".join(perf_parts)

            marks_data.append({
                'courseCode': ccode,
                'courseTitle': ctitle,
                'performance': perf_formatted,
                'Test Performance': perf_formatted,
                'tests': test_list,
                'totalScored': round(total_got, 2),
                'totalMax': round(total_max, 2),
                'credit': get_course_credit(ccode, ctitle),
            })

    # Add entries for attendance courses that do not yet have tests
    for a_item in att_data:
        ac = (a_item.get('courseCode') or '').strip().upper()
        if ac and ac not in marked_courses:
            marks_data.append({
                'courseCode': ac,
                'courseTitle': a_item.get('courseTitle', ac),
                'tests': [],
                'totalScored': 0.0,
                'totalMax': 0.0,
                'credit': a_item.get('credit', 0),
            })

    if not att_data and not marks_data:
        return {'success': False, 'error': 'No academic records found for this account', 'reason': 'empty_data'}

    print(f"[{clean_id}] [CAMPUSWEB] Scraped: {len(att_data)} attendance, {len(marks_data)} marks")
    return {
        'success': True,
        'data': att_data,
        'attendance': att_data,
        'marks': marks_data,
        'profile': {},
        'source': 'campusweb_api',
    }
