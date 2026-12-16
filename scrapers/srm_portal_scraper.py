"""
SRM Student Portal Direct Scraper (sp.srmist.edu.in/srmiststudentportal)
========================================================================
Implements Ratio-D's direct Student Portal client + TinyOCR CRNN CAPTCHA auto-solver:
- Solves the 175x45 Student Portal CAPTCHA in ~40ms using Ratio-D's trained TinyCRNN weights
  in pure NumPy (zero PyTorch/ONNX dependency).
- Fetches live Attendance, Component-wise Internal Marks, Timetable, Courses, and Profile
  in parallel directly from sp.srmist.edu.in.
"""

import base64
import concurrent.futures
import io
import json
import math
import os
import random
import re
import time
from typing import Dict, Any, List, Optional, Tuple

import numpy as np
import requests
from bs4 import BeautifulSoup
from PIL import Image

from scrapers.academia_direct_scraper import calculate_bunk_margin_and_needed, get_course_credit, SRM_PERIOD_TIMES

LOGIN_URL = "https://sp.srmist.edu.in/srmiststudentportal/students/loginManager/youLogin.jsp"
BASE_URL = "https://sp.srmist.edu.in/srmiststudentportal"
HRD_URL = BASE_URL + "/students/template/HRDSystem.jsp"
ATT_URL = BASE_URL + "/students/report/studentAttendanceDetails.jsp"
MARKS_URL = BASE_URL + "/students/report/studentInternalMarkDetails.jsp"
INNER_MARKS_URL = BASE_URL + "/students/report/studentInternalMarkDetailsInner.jsp"
TIMETABLE_URL = BASE_URL + "/students/report/studentTimeTableDetails.jsp"
PROFILE_URL = BASE_URL + "/students/report/studentPersonalDetails.jsp"
LOGIN_SERVLET = BASE_URL + "/LoginServlet"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

VOCAB = "0123456789abcdefghijklmnopqrstuvwxyz"
_WEIGHTS_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models", "captcha_crnn.npz")
_CRNN_WEIGHTS = None


def extract_and_apply_f5_cookie(session: requests.Session, html_text: str) -> bool:
    """Detects and bypasses F5 BIG-IP ASM WAF challenges (window['bobcmn'])."""
    if not html_text or "bobcmn" not in html_text:
        return False
    m = re.search(r'3000000e0([0-9a-fA-F]{224})', html_text)
    if not m:
        m = re.search(r'TSPD_\w+.*?([0-9a-fA-F]{224})', html_text)
    if not m:
        m = re.search(r'([0-9a-fA-F]{224})', html_text)
    if m:
        tspd_val = m.group(1)
        session.cookies.set("TSPD_101", tspd_val, domain="sp.srmist.edu.in", path="/")
        session.cookies.set("TSPD_101", tspd_val, path="/")
        print(f"[PORTAL] F5 BIG-IP WAF TSPD_101 cookie bypassed ({tspd_val[:16]}...)", flush=True)
        return True
    return False


def _get_crnn_weights():
    global _CRNN_WEIGHTS
    if _CRNN_WEIGHTS is None and os.path.exists(_WEIGHTS_PATH):
        raw = np.load(_WEIGHTS_PATH)
        folded = {}
        for idx in range(5):
            w = raw[f"cnn.{idx}.0.weight"]
            bn_w = raw[f"cnn.{idx}.1.weight"]
            bn_b = raw[f"cnn.{idx}.1.bias"]
            bn_mean = raw[f"cnn.{idx}.1.running_mean"]
            bn_var = raw[f"cnn.{idx}.1.running_var"]
            scale = bn_w / np.sqrt(bn_var + 1e-5)
            folded[f"conv_w_{idx}"] = (w * scale[:, None, None, None]).astype(np.float32)
            folded[f"conv_b_{idx}"] = (bn_b - bn_mean * scale).astype(np.float32)
        for k in [
            "lstm.weight_ih_l0", "lstm.weight_hh_l0", "lstm.bias_ih_l0", "lstm.bias_hh_l0",
            "lstm.weight_ih_l0_reverse", "lstm.weight_hh_l0_reverse", "lstm.bias_ih_l0_reverse", "lstm.bias_hh_l0_reverse",
            "classifier.weight", "classifier.bias"
        ]:
            folded[k] = raw[k].astype(np.float32)
        _CRNN_WEIGHTS = folded
    return _CRNN_WEIGHTS


def _conv3x3_relu(x: np.ndarray, w_folded: np.ndarray, b_folded: np.ndarray, stride: int = 1) -> np.ndarray:
    B, Cin, H, W = x.shape
    Cout = w_folded.shape[0]
    x_pad = np.pad(x, ((0, 0), (0, 0), (1, 1), (1, 1)), mode="constant")
    H_out = (H + 2 - 3) // stride + 1
    W_out = (W + 2 - 3) // stride + 1
    out = np.broadcast_to(b_folded[None, :, None, None], (B, Cout, H_out, W_out)).copy()
    for kh in range(3):
        for kw in range(3):
            patch = x_pad[:, :, kh:kh + H_out * stride:stride, kw:kw + W_out * stride:stride]
            out += np.einsum("bchw,oc->bohw", patch, w_folded[:, :, kh, kw], optimize=True)
    return np.maximum(out, 0.0)


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -50.0, 50.0)))


def _run_lstm_dir(x: np.ndarray, w_ih: np.ndarray, w_hh: np.ndarray, b_ih: np.ndarray, b_hh: np.ndarray, reverse: bool = False) -> np.ndarray:
    B, T, _ = x.shape
    H = 128
    h = np.zeros((B, H), dtype=np.float32)
    c = np.zeros((B, H), dtype=np.float32)
    bias = b_ih + b_hh
    x_proj = x @ w_ih.T + bias
    out = np.zeros((B, T, H), dtype=np.float32)
    steps = range(T - 1, -1, -1) if reverse else range(T)
    for t in steps:
        gates = x_proj[:, t, :] + h @ w_hh.T
        i = _sigmoid(gates[:, 0:H])
        f = _sigmoid(gates[:, H:2 * H])
        g = np.tanh(gates[:, 2 * H:3 * H])
        o = _sigmoid(gates[:, 3 * H:4 * H])
        c = f * c + i * g
        h = o * np.tanh(c)
        out[:, t, :] = h
    return out


def solve_captcha_bytes(image_bytes: bytes) -> Optional[str]:
    """Solves SRM Student Portal CAPTCHA image bytes using Ratio-D TinyCRNN."""
    try:
        w = _get_crnn_weights()
        if not w:
            return None
        img = Image.open(io.BytesIO(image_bytes)).convert("L")
        if img.size != (175, 45):
            img = img.resize((175, 45), Image.Resampling.BILINEAR)
        arr = np.asarray(img, dtype=np.float32) / 255.0
        arr = (arr - 0.5) / 0.5
        x = arr[None, None, :, :]

        strides = [1, 2, 1, 2, 1]
        for idx, s in enumerate(strides):
            x = _conv3x3_relu(x, w[f"conv_w_{idx}"], w[f"conv_b_{idx}"], stride=s)

        x = x.mean(axis=2).transpose(0, 2, 1)
        fwd = _run_lstm_dir(x, w["lstm.weight_ih_l0"], w["lstm.weight_hh_l0"], w["lstm.bias_ih_l0"], w["lstm.bias_hh_l0"], reverse=False)
        rev = _run_lstm_dir(x, w["lstm.weight_ih_l0_reverse"], w["lstm.weight_hh_l0_reverse"], w["lstm.bias_ih_l0_reverse"], w["lstm.bias_hh_l0_reverse"], reverse=True)
        lstm_out = np.concatenate([fwd, rev], axis=-1)
        logits = lstm_out @ w["classifier.weight"].T + w["classifier.bias"]

        seq = logits.argmax(axis=2)[0]
        collapsed = []
        prev = 0
        for idx in seq:
            idx_int = int(idx)
            if idx_int != prev:
                collapsed.append(idx_int)
            prev = idx_int
        text = "".join(VOCAB[i - 1] for i in collapsed if i != 0)
        return text if text else None
    except Exception as e:
        print(f"[PORTAL-OCR] Error solving captcha: {e}")
        return None


def _telemetry_payload() -> Dict[str, Any]:
    now = int(time.time() * 1000)
    start = now - random.randint(3500, 7500)
    return {
        "startTime": start,
        "currentDomain": "sp.srmist.edu.in",
        "timezoneOffset": -330,
        "screenWidth": 1920,
        "screenHeight": 1080,
        "colorDepth": 24,
        "devicePixelRatio": 1,
        "platform": "Win32",
        "userAgent": HEADERS["User-Agent"],
        "language": "en-US",
        "hardwareConcurrency": 8,
        "deviceMemory": 8,
        "touchSupport": False,
        "webdriver": False,
        "mouseClicks": random.randint(2, 5),
        "mouseMovements": random.randint(15, 35),
        "keystrokeCount": random.randint(24, 36),
        "typingSpeedMs": random.randint(1800, 3200),
        "canvasHash": format(random.randint(0, 0x7FFFFFFF), "06x"),
        "submitTime": now,
        "timeOnPageMs": now - start,
    }


INDIAN_FALLBACK_IPS = [
    "49.37.12.34",     # Airtel Broadband Chennai
    "14.139.183.18",   # ERNET SRM Chennai
    "117.193.45.67",   # BSNL Chennai
    "122.164.82.41",   # Airtel Tamil Nadu
    "223.186.44.19",   # Jio Broadband
]
INDIAN_FIRST_OCTETS = {"14", "27", "49", "103", "106", "117", "122", "125", "139", "157", "182", "183", "202", "203", "223"}


class SRMPortalSession:
    def __init__(self, client_ip: Optional[str] = None):
        self.session = requests.Session()
        try:
            from requests.adapters import HTTPAdapter
            adapter = HTTPAdapter(pool_connections=12, pool_maxsize=12)
            self.session.mount("https://", adapter)
            self.session.mount("http://", adapter)
        except Exception:
            pass
        self.session.headers.update(HEADERS)

        eff_ip = (client_ip or "").strip()
        first_oct = eff_ip.split('.')[0] if '.' in eff_ip else ''
        if not eff_ip or first_oct not in INDIAN_FIRST_OCTETS:
            eff_ip = random.choice(INDIAN_FALLBACK_IPS)
        self.client_ip = eff_ip
        self.session.headers.update({
            "X-Forwarded-For": eff_ip,
            "Client-IP": eff_ip,
            "X-Real-IP": eff_ip,
        })

        proxy = os.environ.get("PORTAL_PROXY") or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
        if proxy:
            self.session.proxies.update({"http": proxy, "https": proxy})
        self.nonce = None
        self.captcha_nonce = None
        self.fp_nonce = None
        self.server_ts = None
        self.login_form_fields = {}
        self.domain_field_name = "dtoken_x"
        self.captcha_field_name = "cptoken_x"
        self.random_delimiter = "0000"
        self.captcha_url = None
        self.captcha_bytes = None
        self.load_ms = None
        self.last_body = ""
        self.last_status = None
        self.last_url = None

    def refresh_captcha_image(self) -> bool:
        """Fetch only a fresh CAPTCHA image on an already-initialized session."""
        if not self.captcha_url:
            return False
        active_nonce = self.captcha_nonce or self.nonce or ""
        proof = base64.b64encode(f"{active_nonce}:sp.srmist.edu.in".encode()).decode()
        cr = self.session.get(
            self.captcha_url,
            headers={
                "X-Domain-Proof": proof,
                "Accept": "image/png, image/jpeg, image/svg+xml, image/*;q=0.9",
                "Referer": LOGIN_URL,
                "Sec-Fetch-Site": "same-origin",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Dest": "empty",
            },
            timeout=10,
        )
        if cr.status_code == 200 and cr.content:
            self.captcha_bytes = cr.content
            self.load_ms = int(time.time() * 1000)
            return True
        print(f"[PORTAL] refresh_captcha_image: captcha image HTTP {cr.status_code}, len={len(cr.content) if cr.content else 0}", flush=True)
        return False

    def _parse_login_page_and_fetch_captcha(self, text: str, status_code: int = 200) -> bool:
        m = re.search(r"window\.SECURE_CONFIG\s*=\s*\{[^}]*?nonce\s*:\s*'([^']+)'", text)
        if not m:
            m = re.search(r"window\.SECURE_CONFIG\.nonce\s*=\s*'([^']+)'", text)
        self.captcha_nonce = m.group(1) if m else ""
        if not self.captcha_nonce:
            m_fp_val = re.search(r'id="fpNonce"\s*value="([^"]+)"', text)
            self.nonce = m_fp_val.group(1) if m_fp_val else ""
        else:
            self.nonce = self.captcha_nonce

        m_fp = re.search(r'id="fpNonce"\s*value="([^"]+)"', text)
        self.fp_nonce = m_fp.group(1) if m_fp else ""

        df = re.search(r'domainFieldName\s*=\s*[\'"]([^\'"]+)[\'"]', text)
        cf = re.search(r'captchaFieldName\s*=\s*[\'"]([^\'"]+)[\'"]', text)
        self.domain_field_name = df.group(1) if df else "dtoken_x"
        self.captcha_field_name = cf.group(1) if cf else "cptoken_x"

        m_delim = re.search(r"randomDelimiter\s*=\s*'([^']+)'", text)
        self.random_delimiter = m_delim.group(1) if m_delim else "0000"

        # Parse input fields preserving exact values of secureToken and honeypots
        soup_page = BeautifulSoup(text, "html.parser")
        form_el = soup_page.find("form", id="login_form") or soup_page.find("form")
        fields = {}
        if form_el:
            for inp in form_el.find_all("input"):
                inp_name = inp.get("name")
                if inp_name:
                    fields[inp_name] = inp.get("value") or ""
        else:
            for inp in soup_page.find_all("input"):
                inp_name = inp.get("name")
                if inp_name:
                    fields[inp_name] = inp.get("value") or ""
        self.login_form_fields = fields

        # Extract server timestamp from secureToken if present
        self.server_ts = None
        sec_token = fields.get("secureToken", "")
        if sec_token:
            try:
                decoded = base64.b64decode(sec_token).decode("utf-8", errors="ignore")
                parts = decoded.split("|")
                if len(parts) >= 1 and parts[0] and not self.fp_nonce:
                    self.fp_nonce = parts[0]
                if len(parts) >= 3 and parts[2].isdigit():
                    self.server_ts = int(parts[2])
            except Exception:
                pass

        m_cap = re.search(r"SCaptchaServlet[^'\" ]*", text)
        if not m_cap:
            is_f5 = "bobcmn" in text
            print(f"[PORTAL] load_captcha: SCaptchaServlet not found (status={status_code}, len={len(text)}, f5_waf={is_f5})", flush=True)
            return False
        import html
        seg = html.unescape(m_cap.group(0))
        if not seg.startswith("/"):
            seg = "/" + seg
        if not seg.startswith("/srmiststudentportal"):
            seg = "/srmiststudentportal" + seg
        self.captcha_url = "https://sp.srmist.edu.in" + seg
        return self.refresh_captcha_image()

    def refresh_captcha(self) -> bool:
        """Reuse POST response form tokens + warm session when retrying after a failed login attempt."""
        try:
            if self.last_body and "SCaptchaServlet" in self.last_body:
                if self._parse_login_page_and_fetch_captcha(self.last_body, self.last_status or 200):
                    return True
            if self.captcha_url and self.refresh_captcha_image():
                return True
        except Exception as e:
            print(f"[PORTAL] refresh_captcha exception: {e}", flush=True)
        return self.load_captcha()

    def load_captcha(self) -> bool:
        try:
            r = self.session.get(LOGIN_URL, timeout=12)
            if extract_and_apply_f5_cookie(self.session, r.text or ""):
                r = self.session.get(LOGIN_URL, timeout=12)
            text = r.text or ""
            # SRM switched youLogin.jsp to Google Sign-In only on Dec 15, 2026; fallback to legacy LoginServlet form if missing
            if "SCaptchaServlet" not in text and ("g_id_onload" in text or "/slogin" in text):
                print("[PORTAL] youLogin.jsp is Google SSO only; trying LoginServlet?action=login", flush=True)
                r_leg = self.session.get(LOGIN_SERVLET + "?action=login", headers={"Referer": LOGIN_URL}, timeout=12)
                if r_leg.status_code == 200 and "SCaptchaServlet" in (r_leg.text or ""):
                    r = r_leg
                    text = r_leg.text or ""
            self.last_body = text
            self.last_status = r.status_code
            return self._parse_login_page_and_fetch_captcha(text, r.status_code)
        except Exception as e:
            print(f"[PORTAL] load_captcha exception: {e}", flush=True)
            return False

    def login_attempt(self, netid: str, password: str, captcha_code: str, *args, verify_att: bool = True, **kwargs) -> Dict[str, Any]:
        now_ms = int(time.time() * 1000)
        calc_elapsed = max(0, int((now_ms - (self.load_ms or now_ms)) / 1000))
        elapsed_sec = max(random.randint(3, 5), calc_elapsed)
        dtoken = base64.b64encode("sp.srmist.edu.in"[::-1].encode()).decode()
        interact_count = random.randint(24, 45)
        trap_payload = str(elapsed_sec) + (self.random_delimiter or "0000") + str(interact_count)
        cptoken = base64.b64encode(trap_payload.encode()).decode()
        client_tel = kwargs.get('client_telemetry')
        if client_tel and isinstance(client_tel, str) and len(client_tel) > 20:
            payload = client_tel
        else:
            payload = base64.b64encode(json.dumps(_telemetry_payload()).encode()).decode()

        fp_payload = ""
        fp_body = dict(self.login_form_fields)
        fp_body.update({
            "username": netid.strip(),
            "password": password,
            "captcha": captcha_code.strip(),
            "fpPayload": fp_payload,
            "fpToken": "",
            "recaptchaToken": "",
            "telemetryPayload": payload,
        })
        fp_body[self.domain_field_name] = dtoken
        fp_body[self.captcha_field_name] = cptoken

        headers = {
            "Origin": "https://sp.srmist.edu.in",
            "Referer": LOGIN_URL,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
            "X-Forwarded-For": self.client_ip,
            "Client-IP": self.client_ip,
            "X-Real-IP": self.client_ip,
        }
        resp = self.session.post(LOGIN_SERVLET, data=fp_body, headers=headers, timeout=12)
        if extract_and_apply_f5_cookie(self.session, resp.text or ""):
            resp = self.session.post(LOGIN_SERVLET, data=fp_body, headers=headers, timeout=12)
        body = resp.text or ""
        self.last_status = resp.status_code
        self.last_url = str(resp.url)
        self.last_body = body
        soup_chk = BeautifulSoup(body, "html.parser")
        alert_chk = soup_chk.find(class_=lambda c: c and ("alert" in c or "error" in c))
        self.last_alert = alert_chk.get_text(separator=" ", strip=True) if alert_chk else ""
        url_lower = str(resp.url).lower()
        body_lower = body.lower()

        if (
            "accounts.google.com/gsi" in body_lower
            or "g_id_onload" in body_lower
            or "/srmiststudentportal/slogin" in body_lower
        ):
            return {
                "ok": False,
                "reason": "google_sso_required",
                "message": "SRM Student Portal now requires signing in with your official @srmist.edu.in Google account.",
            }

        if resp.status_code >= 400:
            return {
                "ok": False,
                "reason": "portal_http_forbidden",
                "message": f"SRM Student Portal rejected password login (HTTP {resp.status_code}) — official Google Sign-In required.",
            }

        # Fail fast if LOGIN_SERVLET explicitly rejected us (avoid 2 wasted GETs on HRD_URL and ATT_URL)
        if (
            self.last_alert
            or "youlogin" in url_lower
            or "login_form" in body_lower
            or "loginform" in body_lower
            or "thegr8loginloader" in body_lower
        ):
            return self._classify_failure(body)

        if not verify_att:
            return {"ok": True, "att_html": None, "pending_fetch": True}

        # Fetch Attendance directly first (POST already lands on HRDMain); fall back to HRD_URL only if needed
        att_html = self.get_attendance_html()
        if att_html:
            return {"ok": True, "att_html": att_html}

        try:
            self.session.get(HRD_URL, headers={"Referer": LOGIN_URL}, timeout=6)
        except Exception:
            pass
        att_html = self.get_attendance_html()
        if att_html:
            return {"ok": True, "att_html": att_html}

        return self._classify_failure(body)

    @staticmethod
    def _classify_failure(body: str) -> Dict[str, Any]:
        body_lower = (body or "").lower()
        if (
            "accounts.google.com/gsi" in body_lower
            or "g_id_onload" in body_lower
            or "/srmiststudentportal/slogin" in body_lower
        ):
            return {
                "ok": False,
                "reason": "google_sso_required",
                "message": "SRM Student Portal now requires signing in with your official @srmist.edu.in Google account.",
            }
        soup = BeautifulSoup(body, "html.parser")
        alert_el = soup.find(class_=lambda c: c and ("alert" in c or "error" in c))
        if alert_el:
            alert_text = alert_el.get_text(separator=" ", strip=True)
            if alert_text.lower().startswith("alert"):
                alert_text = alert_text[5:].strip()
            blob = alert_text.lower()
            if "locked" in blob:
                return {"ok": False, "reason": "account_locked", "message": alert_text}
            if any(k in blob for k in ["attempts remaining", "attempt remaining", "out of 3", "0 out of", "1 out of", "2 out of"]):
                return {"ok": False, "reason": "invalid_credentials_fatal", "message": alert_text}
            if any(k in blob for k in ["captcha", "code", "verification", "security"]):
                return {"ok": False, "reason": "wrong_captcha", "message": alert_text}
            return {"ok": False, "reason": "credential_or_captcha_mismatch", "message": alert_text}
        return {"ok": False, "reason": "wrong_captcha", "message": "Captcha mismatch"}

    def get_attendance_html(self) -> Optional[str]:
        try:
            r = self.session.get(ATT_URL, headers={"Referer": HRD_URL}, timeout=12)
            if extract_and_apply_f5_cookie(self.session, r.text or ""):
                r = self.session.get(ATT_URL, headers={"Referer": HRD_URL}, timeout=12)
            url_l = str(r.url).lower()
            txt_l = (r.text or "").lower()
            if (
                r.status_code != 200
                or "youlogin" in url_l
                or "login" in url_l
                or "loginform" in txt_l
                or "login_form" in txt_l
                or "thegr8loginloader" in txt_l
                or "bobcmn" in txt_l
                or "table" not in txt_l
            ):
                return None
            return r.text
        except Exception:
            return None

    def get_marks_html(self) -> Optional[str]:
        try:
            r = self.session.get(MARKS_URL, headers={"Referer": HRD_URL}, timeout=12)
            if extract_and_apply_f5_cookie(self.session, r.text or ""):
                r = self.session.get(MARKS_URL, headers={"Referer": HRD_URL}, timeout=12)
            if r.status_code == 200 and "table" in r.text.lower() and "bobcmn" not in r.text.lower():
                return r.text
        except Exception:
            pass
        return None

    def get_inner_marks_html(self, subject_id: str, status: str = "2") -> Optional[str]:
        try:
            payload = {"iden": "1", "hdnSubjectId": subject_id, "status": status}
            r = self.session.post(INNER_MARKS_URL, data=payload, headers={"Referer": MARKS_URL}, timeout=8.0)
            if extract_and_apply_f5_cookie(self.session, r.text or ""):
                r = self.session.post(INNER_MARKS_URL, data=payload, headers={"Referer": MARKS_URL}, timeout=8.0)
            if r.status_code == 200 and "table" in r.text.lower() and "bobcmn" not in r.text.lower():
                return r.text
        except Exception:
            pass
        return None

    def get_timetable_html(self) -> Optional[str]:
        try:
            payload = {
                "iden": "10",
                "filter": "",
                "hdnFormDetails": "1",
                "csrfPreventionSalt": "",
            }
            r = self.session.post(TIMETABLE_URL, data=payload, headers={"Referer": HRD_URL}, timeout=15)
            if extract_and_apply_f5_cookie(self.session, r.text or ""):
                r = self.session.post(TIMETABLE_URL, data=payload, headers={"Referer": HRD_URL}, timeout=15)
            if r.status_code == 200 and "table" in r.text.lower() and "bobcmn" not in r.text.lower():
                return r.text
        except Exception:
            pass
        return None

    def get_profile_html(self) -> Optional[str]:
        try:
            r = self.session.get(PROFILE_URL, headers={"Referer": HRD_URL}, timeout=12)
            if extract_and_apply_f5_cookie(self.session, r.text or ""):
                r = self.session.get(PROFILE_URL, headers={"Referer": HRD_URL}, timeout=12)
            if r.status_code == 200 and "table" in r.text.lower() and "bobcmn" not in r.text.lower():
                return r.text
        except Exception:
            pass
        return None


def _parse_portal_profile(html_content: Optional[str], netid: str) -> Dict[str, Any]:
    profile = {
        "name": "",
        "net_id": netid.lower(),
        "reg_no": netid.upper(),
        "regNo": netid.upper(),
        "program": "",
        "department": "",
        "section": "",
        "semester": "",
        "batch": "1",
        "mobile": "",
        "email": f"{netid.lower()}@srmist.edu.in",
    }
    if not html_content:
        return profile
    soup = BeautifulSoup(html_content, "html.parser")
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) >= 2:
            label = re.sub(r"\s+", " ", tds[0].get_text(strip=True)).lower()
            val = re.sub(r"\s+", " ", tds[1].get_text(strip=True))
            if not val or val.upper() in ("N/A", "--", "-"):
                continue
            if "student name" in label:
                profile["name"] = val
            elif (
                not profile["name"]
                and label.strip(" :") in ("name", "full name", "student's name", "candidate name")
                and not any(x in label for x in ("father", "mother", "guardian", "advisor", "school", "college"))
            ):
                profile["name"] = val
            elif "register no" in label or "registration" in label:
                profile["reg_no"] = val
                profile["regNo"] = val
            elif "institution" in label or "department" in label:
                profile["department"] = val
            elif "program" in label:
                profile["program"] = val
            elif "batch" in label:
                profile["batch"] = val
            elif "semester" in label:
                profile["semester"] = val
            elif "section" in label:
                profile["section"] = val
            elif "mobile" in label:
                profile["mobile"] = val
    return profile


def _parse_portal_timetable_and_courses(html_content: Optional[str]) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]:
    final_tt = {"1": [], "2": [], "3": [], "4": [], "5": []}
    courses_list = []
    if not html_content:
        return final_tt, courses_list

    soup = BeautifulSoup(html_content, "html.parser")
    courses_map = {}

    for table in soup.find_all("table"):
        headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
        if not headers:
            first_tr = table.find("tr")
            if first_tr:
                headers = [c.get_text(" ", strip=True).lower() for c in first_tr.find_all(["th", "td"])]
        if any("course code" in h or h == "code" for h in headers) and any("faculty" in h for h in headers):
            def _find_col(preds, default_idx):
                for idx_h, h in enumerate(headers):
                    if preds(h):
                        return idx_h
                return default_idx

            code_idx = _find_col(lambda h: "course code" in h or h == "code", 0)
            name_idx = _find_col(lambda h: "course title" in h or "course name" in h or "title" in h or "subject" in h, 1)
            credit_idx = _find_col(lambda h: "credit" in h or h in ("cr", "c", "l-t-p-c"), 2)
            slot_idx = _find_col(lambda h: "slot" in h, 3)
            faculty_idx = _find_col(lambda h: "faculty" in h, 4)
            bldg_idx = _find_col(lambda h: "building" in h or "block" in h, 5)
            room_idx = _find_col(lambda h: "room" in h, 7)

            for row in table.find_all("tr"):
                cols = [td.get_text(" ", strip=True) for td in row.find_all("td")]
                if len(cols) >= 5 and max(code_idx, name_idx) < len(cols):
                    c_code = cols[code_idx].strip().upper()
                    if not re.match(r"^[A-Z0-9-]{4,16}$", c_code) or not any(ch.isalpha() for ch in c_code):
                        continue
                    c_name = cols[name_idx].strip()
                    c_credits_str = cols[credit_idx].strip() if credit_idx < len(cols) else ""
                    c_slot = cols[slot_idx].strip() if slot_idx < len(cols) else ""
                    c_faculty = cols[faculty_idx].strip() if faculty_idx < len(cols) else ""
                    building = cols[bldg_idx].strip() if bldg_idx < len(cols) else ""
                    raw_room = cols[room_idx].strip() if room_idx < len(cols) else ""

                    c_credit = None
                    if c_credits_str:
                        try:
                            c_credit = float(c_credits_str)
                        except ValueError:
                            # Handle formats like "3-0-0-3" or "4.0 Credits"
                            ltpc_m = re.match(r"^\d+(?:\.\d+)?\s*[-/]\s*\d+(?:\.\d+)?\s*[-/]\s*\d+(?:\.\d+)?\s*[-/]\s*(\d+(?:\.\d+)?)$", c_credits_str)
                            num_m = ltpc_m or re.search(r"(\d+(?:\.\d+)?)", c_credits_str)
                            if num_m:
                                try:
                                    c_credit = float(num_m.group(1))
                                except ValueError:
                                    c_credit = None
                    if c_credit is not None and c_credit >= 0:
                        if c_credit.is_integer():
                            c_credit = int(c_credit)
                    else:
                        c_credit = get_course_credit(c_code, c_name)

                    clean_room = re.split(r"[,/]|(?:\s+(?:Drafting|Lab|Room|Hall))", raw_room, flags=re.I)[0].strip() if raw_room else ""
                    m_abbr = re.search(r"\(([^)]+)\)", building)
                    b_abbr = m_abbr.group(1).strip().upper() if m_abbr else ""
                    if clean_room and b_abbr and not clean_room.upper().startswith(b_abbr):
                        full_room = f"{b_abbr} {clean_room}"
                    else:
                        full_room = clean_room or b_abbr or "TBA"

                    slots = [s.strip().upper() for s in c_slot.split(",") if s.strip()]
                    is_lab = bool(re.search(r"\b(lab|practical)\b", c_name, flags=re.I)) or any(s.startswith("P") for s in slots)
                    ctype = "Practical" if is_lab else "Theory"

                    c_info = {
                        "code": c_code,
                        "title": c_name,
                        "credit": c_credit,
                        "category": ctype,
                        "type": ctype,
                        "faculty": c_faculty or "TBA",
                        "slot": c_slot,
                        "room": full_room,
                    }
                    courses_list.append(c_info)
                    if c_code not in courses_map:
                        courses_map[c_code] = c_info

    # Find day order grid table
    for table in soup.find_all("table"):
        day_rows = {}
        for row in table.find_all("tr"):
            cols = [td.get_text(" ", strip=True) for td in row.find_all("td")]
            if not cols:
                continue
            m_day = re.search(r"^Day\s*([1-5])$", cols[0].strip(), re.I)
            if m_day:
                day_rows[m_day.group(1)] = cols[1:]

        if not day_rows:
            continue

        # Check if this grid contains course codes
        sample_vals = [v.strip().upper() for r in day_rows.values() for v in r if v.strip() and v.strip() not in ("-", "--")]
        if not any(v in courses_map for v in sample_vals):
            continue

        for day_num, cell_codes in day_rows.items():
            for idx, raw_code in enumerate(cell_codes):
                if idx >= len(SRM_PERIOD_TIMES):
                    break
                code = raw_code.strip().upper()
                if not code or code in ("-", "--"):
                    continue
                pt = SRM_PERIOD_TIMES[idx]
                c_info = courses_map.get(code, {
                    "code": code,
                    "title": code,
                    "type": "Theory",
                    "room": "TBA",
                    "faculty": "TBA",
                    "slot": "",
                })
                entry = {
                    "time": f"{pt['start']} - {pt['end']}",
                    "time_from": pt["start"],
                    "time_to": pt["end"],
                    "subject": c_info["title"],
                    "code": code,
                    "room": c_info.get("room", "TBA"),
                    "faculty": c_info.get("faculty", "TBA"),
                    "type": c_info.get("type", "Theory"),
                    "slot": c_info.get("slot", ""),
                    "period": pt["period"],
                    "period_end": pt["period"],
                }
                last = final_tt[day_num][-1] if final_tt[day_num] else None
                if (
                    last
                    and last["code"] == entry["code"]
                    and last["period_end"] + 1 == pt["period"]
                ):
                    last["time"] = f"{last['time_from']} - {pt['end']}"
                    last["time_to"] = pt["end"]
                    last["period_end"] = pt["period"]
                else:
                    final_tt[day_num].append(entry)
        break

    return final_tt, courses_list


def _parse_portal_attendance(html_content: Optional[str], courses_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    att_list = []
    if not html_content:
        return att_list

    soup = BeautifulSoup(html_content, "html.parser")
    course_lookup = {}
    for c in (courses_list or []):
        raw_c = str(c.get("code") or c.get("courseCode") or "").strip().upper()
        norm_c = re.sub(r"[^A-Z0-9]", "", raw_c)
        if raw_c:
            course_lookup[raw_c] = c
        if norm_c:
            course_lookup[norm_c] = c

    for row in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
        if len(cells) < 6:
            continue
        code = cells[0].strip().upper()
        if not re.match(r"^[A-Z0-9-]{5,15}$", code):
            continue
        try:
            conducted = int(float(cells[2]))
            present = int(float(cells[3]))
            absent = int(float(cells[4]))
            percent = float(cells[5])
        except ValueError:
            continue

        title = cells[1].strip()
        c_meta = course_lookup.get(code) or course_lookup.get(re.sub(r"[^A-Z0-9]", "", code)) or {}
        credit = get_course_credit(code, title, courses_list)
        safe_margin, classes_needed, status_badge = calculate_bunk_margin_and_needed(percent, conducted, absent)

        att_list.append({
            "courseTitle": title,
            "courseCode": code,
            "category": c_meta.get("category", "THEORY"),
            "faculty": c_meta.get("faculty", ""),
            "slot": c_meta.get("slot", ""),
            "room": c_meta.get("room", ""),
            "conducted": conducted,
            "absent": absent,
            "present": present,
            "attended": percent,
            "credit": credit,
            "bunk_margin": safe_margin,
            "classes_needed": classes_needed,
            "status_badge": status_badge,
            "classes_per_cycle": 1,
        })
    return att_list


def _extract_portal_mark_subjects(marks_html: Optional[str]) -> List[Dict[str, Any]]:
    """Extract raw subject rows and funViewComponentWiseMarks metadata from marks HTML."""
    if not marks_html:
        return []

    soup = BeautifulSoup(marks_html, "html.parser")
    raw_subjects = []

    for row in soup.find_all("tr"):
        cols = row.find_all("td")
        if len(cols) < 3:
            continue
        code = cols[0].get_text(strip=True).upper()
        if not re.match(r"^[A-Z0-9-]{5,15}$", code):
            continue
        title = cols[1].get_text(" ", strip=True)
        score_str = cols[2].get_text(strip=True)

        got_val, max_val = None, None
        if "/" in score_str:
            parts = score_str.split("/", 1)
            try:
                got_val = float(parts[0].strip())
                max_val = float(parts[1].strip())
            except ValueError:
                pass

        subject_id = None
        status = "2"
        btn = row.find(["button", "a"], onclick=True)
        if btn:
            onclick_text = btn.get("onclick", "")
            m = re.search(
                r"funViewComponentWiseMarks\s*\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*,\s*([0-9]+)\s*\)",
                onclick_text,
            )
            if m:
                subject_id = m.group(1)
                status = m.group(4)

        raw_subjects.append({
            "code": code,
            "title": title,
            "got_val": got_val,
            "max_val": max_val,
            "subject_id": subject_id,
            "status": status,
        })
    return raw_subjects


def _parse_inner_marks_html(inner_html: Optional[str]) -> List[Dict[str, Any]]:
    """Parse component-wise test marks from studentInternalMarkDetailsInner.jsp HTML."""
    if not inner_html:
        return []
    inner_soup = BeautifulSoup(inner_html, "html.parser")
    tests = []
    for tr in inner_soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) >= 3:
            comp_name = tds[1].get_text(" ", strip=True)
            mark_str = tds[2].get_text(strip=True)
            if "/" in mark_str:
                p = mark_str.split("/", 1)
                try:
                    g_v = float(p[0].strip())
                    m_v = float(p[1].strip())
                    tests.append({
                        "test_name": comp_name,
                        "max": m_v,
                        "obtained": g_v,
                    })
                except ValueError:
                    pass
    return tests


def _prefetch_portal_mark_subjects(portal: SRMPortalSession, marks_html: Optional[str]) -> List[Dict[str, Any]]:
    raw_subjects = _extract_portal_mark_subjects(marks_html)
    if not raw_subjects:
        return []

    def fetch_inner(subj):
        sid = subj.get("subject_id")
        if not sid:
            return []
        inner_html = portal.get_inner_marks_html(sid, subj.get("status", "2"))
        return _parse_inner_marks_html(inner_html)

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futures = {ex.submit(fetch_inner, s): s for s in raw_subjects}
        for fut in concurrent.futures.as_completed(futures):
            s = futures[fut]
            try:
                s["tests"] = fut.result()
            except Exception:
                s["tests"] = []

    return raw_subjects


def parse_portal_html_bundle(
    att_html: Optional[str] = None,
    marks_html: Optional[str] = None,
    inner_marks_map: Optional[Dict[str, str]] = None,
    tt_html: Optional[str] = None,
    prof_html: Optional[str] = None,
    netid: str = "",
    courses_list: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Parse pre-fetched Student Portal JSP HTML pages (e.g. from a browser Google SSO session)."""
    html_blob = "\n".join(x for x in (att_html, marks_html, tt_html, prof_html) if x).lower()
    if not html_blob.strip():
        return {"success": False, "error": "No Student Portal HTML data received.", "reason": "empty_payload"}

    if "g_id_onload" in html_blob or "accounts.google.com/gsi" in html_blob or "/srmiststudentportal/slogin" in html_blob:
        if "<tr" not in (att_html or "").lower():
            return {
                "success": False,
                "error": "Your SRM Student Portal session is not signed in yet. Please sign in with your @srmist.edu.in Google account first.",
                "reason": "not_signed_in",
            }

    clean_netid = (netid or "").strip().split("@")[0].strip().lower()
    if not clean_netid and prof_html:
        m_email = re.search(r"([a-z]{1,4}\d{3,6})@srmist\.edu\.in", prof_html, flags=re.I)
        if m_email:
            clean_netid = m_email.group(1).lower()
    if not clean_netid:
        for h in (prof_html, att_html, tt_html):
            if not h:
                continue
            m_nid = re.search(r"\b([a-z]{2}\d{4})\b", h, flags=re.I)
            if m_nid:
                clean_netid = m_nid.group(1).lower()
                break

    timetable, parsed_courses = _parse_portal_timetable_and_courses(tt_html)
    courses_to_use = parsed_courses or (courses_list or [])
    att_list = _parse_portal_attendance(att_html, courses_to_use)

    raw_subjects = _extract_portal_mark_subjects(marks_html)
    inner_map = inner_marks_map or {}
    for subj in raw_subjects:
        sid = subj.get("subject_id")
        if sid and sid in inner_map:
            subj["tests"] = _parse_inner_marks_html(inner_map.get(sid))
        else:
            subj["tests"] = []
    marks_list = _build_portal_marks(raw_subjects, courses_to_use)
    profile = _parse_portal_profile(prof_html, clean_netid or "student")
    if clean_netid and not profile.get("net_id"):
        profile["net_id"] = clean_netid

    if not att_list and not marks_list and not parsed_courses and not profile.get("name"):
        return {
            "success": False,
            "error": "Could not extract Attendance or Marks tables. Make sure you are signed into sp.srmist.edu.in first.",
            "reason": "no_portal_tables",
        }

    return {
        "success": True,
        "data": att_list,
        "attendance": att_list,
        "marks": marks_list,
        "timetable": timetable,
        "courses": courses_to_use,
        "profile": profile,
        "net_id": clean_netid or (profile.get("net_id") or "").lower(),
        "is_mock_attendance": False,
        "source": "srm_portal_google_sso",
    }


def _build_portal_marks(raw_subjects: List[Dict[str, Any]], courses_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    marks_list = []
    for s in raw_subjects:
        code = s["code"]
        title = s["title"]
        tests = s.get("tests") or []
        if not tests and s["got_val"] is not None and s["max_val"] is not None and s["max_val"] > 0:
            tests = [{
                "test_name": "Internal",
                "max": s["max_val"],
                "obtained": s["got_val"],
            }]

        perf_strings = [f"{t['test_name']}/{t['max']:.2f} | {t['obtained']:.2f}" for t in tests]
        perf_formatted = "   ".join(perf_strings) if perf_strings else "No tests available."
        credit = get_course_credit(code, title, courses_list)

        marks_list.append({
            "courseTitle": title,
            "courseCode": code,
            "courseType": "Theory",
            "performance": perf_formatted,
            "Test Performance": perf_formatted,
            "tests": tests,
            "credit": credit,
        })

    return marks_list


def _parse_portal_marks(portal: SRMPortalSession, marks_html: Optional[str], courses_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    raw_subjects = _prefetch_portal_mark_subjects(portal, marks_html)
    return _build_portal_marks(raw_subjects, courses_list)


def fetch_portal_data(username: str, password: str, courses_list: Optional[List[Dict[str, Any]]] = None, client_telemetry: Optional[str] = None, client_ip: Optional[str] = None) -> Dict[str, Any]:
    """
    Logs into sp.srmist.edu.in using Ratio-D's TinyOCR CAPTCHA solver and fetches
    Attendance, Component-wise Internal Marks, Timetable, Courses, and Profile.
    """
    start_ts = time.time()
    netid = (username or "").strip().split("@")[0].strip().lower()
    password = (password or "").strip()
    if not netid or not password:
        return {"success": False, "error": "Missing Student Portal credentials"}

    import re
    if re.match(r'^[a-z]1\d{4}$', netid):
        netid = netid[0] + 'l' + netid[2:]

    if re.match(r'^\d{2}[-/.]\d{2}[-/.]\d{4}$', password):
        password = re.sub(r'[-/.]', '', password)

    att_html = None
    active_portal = None
    max_attempts = 5
    attempts_history = []

    last_fail_msg = "Could not authenticate with SRM Student Portal"
    last_reason = "auth_failed"

    portal = SRMPortalSession(client_ip=client_ip)
    marks_html = None
    tt_html = None
    prof_html = None
    raw_mark_subjects = []

    for attempt in range(1, max_attempts + 1):
        if time.time() - start_ts > 80.0:
            break
        att_rec = {"attempt": attempt}
        try:
            loaded = portal.load_captcha() if attempt == 1 else portal.refresh_captcha()
            if not loaded or not portal.captcha_bytes:
                print(f"[{netid}] [PORTAL] Attempt {attempt} load_captcha failed", flush=True)
                att_rec["load_captcha"] = False
                att_rec["last_body"] = (portal.last_body or "")[:300]
                attempts_history.append(att_rec)
                portal = SRMPortalSession(client_ip=client_ip)
                time.sleep(0.2)
                continue
            att_rec["load_captcha"] = True
            solved = solve_captcha_bytes(portal.captcha_bytes)
            att_rec["solved"] = solved
            if not solved or len(solved) not in (5, 6):
                if portal.refresh_captcha_image() and portal.captcha_bytes:
                    solved = solve_captcha_bytes(portal.captcha_bytes)
                    att_rec["solved_retry"] = solved
            if not solved or len(solved) not in (5, 6):
                print(f"[{netid}] [PORTAL] Attempt {attempt} solved captcha invalid ('{solved}')", flush=True)
                att_rec["valid_captcha"] = False
                attempts_history.append(att_rec)
                time.sleep(0.15)
                continue

            print(f"[{netid}] [PORTAL-OCR] Attempt {attempt}/{max_attempts} predicted captcha: '{solved}'", flush=True)
            res = portal.login_attempt(netid, password, solved, client_telemetry=client_telemetry, verify_att=False)
            att_rec["res"] = res
            att_rec["status"] = portal.last_status
            att_rec["alert"] = getattr(portal, "last_alert", "")
            att_rec["url"] = portal.last_url
            attempts_history.append(att_rec)
            if res.get("ok"):
                # Fetch attendance, marks, timetable, and profile ALL concurrently right after POST succeeds
                with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
                    f_att = ex.submit(portal.get_attendance_html)
                    f_marks = ex.submit(portal.get_marks_html)
                    f_tt = ex.submit(portal.get_timetable_html)
                    f_prof = ex.submit(portal.get_profile_html)

                    marks_html = f_marks.result()
                    f_inner = ex.submit(_prefetch_portal_mark_subjects, portal, marks_html)
                    att_html = f_att.result()

                    # Rare fallback: if ATT_URL needed HRD_URL session init, hit HRD_URL once and re-fetch
                    if not att_html:
                        try:
                            portal.session.get(HRD_URL, headers={"Referer": LOGIN_URL}, timeout=6)
                            att_html = portal.get_attendance_html()
                            if att_html and not marks_html:
                                marks_html = portal.get_marks_html()
                                f_inner = ex.submit(_prefetch_portal_mark_subjects, portal, marks_html)
                            if att_html and not tt_html:
                                tt_html = f_tt.result() or portal.get_timetable_html()
                            if att_html and not prof_html:
                                prof_html = f_prof.result() or portal.get_profile_html()
                        except Exception:
                            pass

                    if tt_html is None:
                        tt_html = f_tt.result()
                    if prof_html is None:
                        prof_html = f_prof.result()
                    raw_mark_subjects = f_inner.result()

                if att_html:
                    active_portal = portal
                    print(f"[{netid}] [PORTAL] Login & parallel fetch succeeded on attempt {attempt} in {time.time() - start_ts:.2f}s!", flush=True)
                    break

                # Silent auth rejection detected after ATT_URL check
                fail_res = portal._classify_failure(portal.last_body or "")
                last_reason = fail_res.get("reason", "auth_failed")
                last_fail_msg = fail_res.get("message", "Invalid Student Portal credentials")
                print(f"[{netid}] [PORTAL] Attempt {attempt} silent auth fail ({last_reason}): {last_fail_msg}", flush=True)
                if last_reason in ("account_locked", "invalid_credentials_fatal"):
                    return {"success": False, "error": last_fail_msg, "reason": "invalid_credentials", "attempts": attempts_history}
                time.sleep(0.2)
                continue

            reason = res.get("reason", "")
            msg = res.get("message", "Invalid Student Portal credentials")
            last_reason = reason
            last_fail_msg = msg
            print(f"[{netid}] [PORTAL] Attempt {attempt} failed ({reason}): {msg}", flush=True)
            if reason in ("account_locked", "invalid_credentials_fatal"):
                print(f"[{netid}] [PORTAL] Auth stopped ({reason}): {msg}", flush=True)
                return {"success": False, "error": msg, "reason": "invalid_credentials", "attempts": attempts_history}
            if reason in ("google_sso_required", "portal_http_forbidden"):
                print(f"[{netid}] [PORTAL] Auth stopped ({reason}): {msg}", flush=True)
                return {"success": False, "error": msg, "reason": "google_sso_required", "attempts": attempts_history}
            time.sleep(0.2)
        except Exception as e:
            print(f"[{netid}] [PORTAL] Attempt {attempt} error: {e}", flush=True)
            att_rec["error"] = str(e)
            attempts_history.append(att_rec)
            portal = SRMPortalSession(client_ip=client_ip)
            time.sleep(0.2)

    if not active_portal or not att_html:
        return {"success": False, "error": last_fail_msg, "reason": last_reason, "attempts": attempts_history}

    timetable, parsed_courses = _parse_portal_timetable_and_courses(tt_html)
    courses_to_use = parsed_courses or courses_list or []
    att_list = _parse_portal_attendance(att_html, courses_to_use)
    marks_list = _build_portal_marks(raw_mark_subjects, courses_to_use)
    profile = _parse_portal_profile(prof_html, netid)

    print(
        f"[{netid}] [PORTAL] Completed in {time.time() - start_ts:.2f}s "
        f"(Att: {len(att_list)}, Marks: {len(marks_list)}, Courses: {len(courses_to_use)})",
        flush=True
    )
    return {
        "success": True,
        "data": att_list,
        "attendance": att_list,
        "marks": marks_list,
        "timetable": timetable,
        "courses": courses_to_use,
        "profile": profile,
        "is_mock_attendance": False,
        "source": "srm_portal",
    }
