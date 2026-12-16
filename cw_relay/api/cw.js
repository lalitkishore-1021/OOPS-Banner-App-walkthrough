const CW_BASE = 'https://api.campusweb.in';

const CW_HEADERS = {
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
};

module.exports = async function handler(req, res) {
  if (req.method === 'GET') {
    return res.status(200).json({
      ok: true,
      service: 'srm-student-hub-cw-relay',
      region: process.env.VERCEL_REGION || 'unknown',
    });
  }

  if (req.method !== 'POST') {
    return res.status(405).json({ success: false, error: 'Method not allowed' });
  }

  const expectedSecret = (process.env.CW_RELAY_SECRET || '').trim();
  if (expectedSecret) {
    const gotSecret = (req.headers['x-relay-secret'] || '').trim();
    if (gotSecret !== expectedSecret) {
      return res.status(403).json({ success: false, error: 'Forbidden' });
    }
  }

  let body = req.body;
  if (typeof body === 'string') {
    try {
      body = JSON.parse(body);
    } catch (_) {
      return res.status(400).json({ success: false, error: 'Invalid JSON body' });
    }
  }

  const netId = String((body && body.net_id) || '').split('@')[0].trim().toLowerCase();
  const password = String((body && body.password) || '').trim();
  if (!netId || !password) {
    return res.status(400).json({ success: false, error: 'Missing credentials', reason: 'missing_credentials' });
  }

  const headers = { ...CW_HEADERS, 'X-Net-ID': netId.toUpperCase() };

  try {
    const loginResp = await fetch(`${CW_BASE}/api/student-portal/login`, {
      method: 'POST',
      headers,
      body: JSON.stringify({ net_id: netId, password }),
    });

    if (loginResp.status === 401) {
      return res.status(200).json({
        success: false,
        reason: 'invalid_credentials',
        error: 'Invalid NetID or password.',
      });
    }

    if (loginResp.status !== 200) {
      const snippet = (await loginResp.text()).slice(0, 200);
      return res.status(200).json({
        success: false,
        reason: 'cw_client_blocked',
        status_code: loginResp.status,
        region: process.env.VERCEL_REGION || 'unknown',
        error: `Relay received HTTP ${loginResp.status} from CampusWeb (${process.env.VERCEL_REGION || 'unknown'}): ${snippet}`,
      });
    }

    const loginData = await loginResp.json();
    if (loginData.status !== 'success' || !loginData.session_token) {
      return res.status(200).json({
        success: false,
        reason: 'cw_unavailable',
        error: 'Login response did not include session_token.',
      });
    }

    const authHeaders = {
      ...headers,
      'X-Session-Token': loginData.session_token,
      'X-CSRF-Token': 'sp_session=http_only',
    };
    const credsPayload = JSON.stringify({ net_id: netId, password });

    const [attResp, marksResp] = await Promise.all([
      fetch(`${CW_BASE}/api/student-portal/attendance`, { method: 'POST', headers: authHeaders, body: credsPayload }),
      fetch(`${CW_BASE}/api/student-portal/marks`, { method: 'POST', headers: authHeaders, body: credsPayload }),
    ]);

    const attJson = attResp.ok ? await attResp.json().catch(() => ({})) : {};
    const marksJson = marksResp.ok ? await marksResp.json().catch(() => ({})) : {};

    return res.status(200).json({
      success: true,
      raw_mode: true,
      net_id: netId,
      region: process.env.VERCEL_REGION || 'unknown',
      att_json: attJson,
      marks_json: marksJson,
    });
  } catch (err) {
    return res.status(502).json({
      success: false,
      reason: 'cw_unavailable',
      error: String((err && err.message) || err),
    });
  }
};
