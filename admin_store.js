// Shared Admin Authentication & Per-Theater Database Store
// Uses the Python SQLite Backend (/api/*) automatically when running via `python3 server.py` / `python server.py`.
// Falls back to browser IndexedDB only if opened via a plain static server (e.g. Live Server without server.py).
(function () {
  const DB_NAME = 'VirtualCinema3D_AdminDB';
  const DB_VERSION = 1;
  const STORE_NAME = 'theaterMedia';
  const TOKEN_KEY = 'vc3d_admin_token_v1';
  const AUTH_KEY = 'vc3d_admin_session_v1';
  const CREDS_KEY = 'vc3d_admin_creds_v1';
  const DEFAULT_CREDS = { username: 'admin', password: 'admin123' };

  if (navigator.storage && typeof navigator.storage.persist === 'function') {
    navigator.storage.persist().catch(() => {});
  }

  let serverMode = null; // null = unknown, true = SQLite backend active, false = static fallback
  let serverCheckPromise = null;

  async function detectServer() {
    if (serverMode !== null) return serverMode;
    if (serverCheckPromise) return serverCheckPromise;
    serverCheckPromise = (async () => {
      try {
        if (location.protocol === 'file:') {
          serverMode = false;
          return false;
        }
        const res = await fetch('/api/me', {
          cache: 'no-store',
          headers: authHeaders()
        });
        const ct = (res.headers.get('content-type') || '').toLowerCase();
        if (res.ok && ct.includes('application/json')) {
          const data = await res.json();
          serverMode = true;
          if (data.isAdmin) {
            localStorage.setItem(AUTH_KEY, 'active');
          } else {
            localStorage.removeItem(AUTH_KEY);
            localStorage.removeItem(TOKEN_KEY);
          }
          window.dispatchEvent(new CustomEvent('vc3d-auth-change', { detail: { isAdmin: !!data.isAdmin } }));
          return true;
        }
      } catch {}
      serverMode = false;
      return false;
    })();
    return serverCheckPromise;
  }

  function getToken() {
    try { return localStorage.getItem(TOKEN_KEY) || ''; } catch { return ''; }
  }

  function authHeaders(extra) {
    const h = Object.assign({}, extra || {});
    const t = getToken();
    if (t) h['Authorization'] = 'Bearer ' + t;
    return h;
  }

  function getCreds() {
    try {
      const raw = localStorage.getItem(CREDS_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && parsed.username && parsed.password) return parsed;
      }
    } catch {}
    return { ...DEFAULT_CREDS };
  }

  function isAdmin() {
    try { return localStorage.getItem(AUTH_KEY) === 'active'; } catch { return false; }
  }

  // Note: supports both async server login and sync UI usage via return object/promise-friendly flow
  async function loginAsync(username, password) {
    const useSrv = await detectServer();
    if (useSrv) {
      const res = await fetch('/api/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: String(username || '').trim(), password: String(password || '') })
      });
      const data = await res.json().catch(() => ({ ok: false, error: 'Login failed.' }));
      if (res.ok && data.ok && data.token) {
        localStorage.setItem(TOKEN_KEY, data.token);
        localStorage.setItem(AUTH_KEY, 'active');
        window.dispatchEvent(new CustomEvent('vc3d-auth-change', { detail: { isAdmin: true } }));
        return { ok: true };
      }
      return { ok: false, error: data.error || 'Invalid admin username or password.' };
    }
    const creds = getCreds();
    const u = String(username || '').trim();
    const p = String(password || '');
    if (u === creds.username && p === creds.password) {
      localStorage.setItem(AUTH_KEY, 'active');
      window.dispatchEvent(new CustomEvent('vc3d-auth-change', { detail: { isAdmin: true } }));
      return { ok: true };
    }
    return { ok: false, error: 'Invalid admin username or password.' };
  }

  // Sync wrapper kept for backwards compatibility
  function login(username, password) {
    if (serverMode === true) {
      // Trigger async login and return pending hint; callers should prefer loginAsync
      return loginAsync(username, password);
    }
    const creds = getCreds();
    const u = String(username || '').trim();
    const p = String(password || '');
    if (u === creds.username && p === creds.password) {
      localStorage.setItem(AUTH_KEY, 'active');
      window.dispatchEvent(new CustomEvent('vc3d-auth-change', { detail: { isAdmin: true } }));
      return { ok: true };
    }
    return { ok: false, error: 'Invalid admin username or password.' };
  }

  async function logout() {
    const t = getToken();
    localStorage.removeItem(AUTH_KEY);
    localStorage.removeItem(TOKEN_KEY);
    window.dispatchEvent(new CustomEvent('vc3d-auth-change', { detail: { isAdmin: false } }));
    try {
      if (await detectServer() && t) {
        await fetch('/api/logout', { method: 'POST', headers: { Authorization: 'Bearer ' + t } });
      }
    } catch {}
  }

  async function changePasswordAsync(currentPass, newPass) {
    if (await detectServer()) {
      const res = await fetch('/api/change-password', {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ currentPassword: currentPass, newPassword: newPass })
      });
      return await res.json().catch(() => ({ ok: false, error: 'Failed to update password.' }));
    }
    if (!isAdmin()) return { ok: false, error: 'Admin login required.' };
    const creds = getCreds();
    if (String(currentPass || '') !== creds.password) return { ok: false, error: 'Current password is incorrect.' };
    const np = String(newPass || '').trim();
    if (np.length < 4) return { ok: false, error: 'New password must be at least 4 characters.' };
    localStorage.setItem(CREDS_KEY, JSON.stringify({ username: creds.username, password: np }));
    return { ok: true };
  }

  function changePassword(currentPass, newPass) {
    return changePasswordAsync(currentPass, newPass);
  }

  // ---------- IndexedDB Fallback ----------
  function openDB() {
    return new Promise((resolve, reject) => {
      if (!window.indexedDB) { reject(new Error('IndexedDB unavailable')); return; }
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) db.createObjectStore(STORE_NAME, { keyPath: 'theaterId' });
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  async function idbGet(theaterId) {
    try {
      const db = await openDB();
      return await new Promise(resolve => {
        const req = db.transaction(STORE_NAME, 'readonly').objectStore(STORE_NAME).get(theaterId);
        req.onsuccess = () => resolve(req.result || { theaterId });
        req.onerror = () => resolve({ theaterId });
      });
    } catch { return { theaterId }; }
  }

  async function idbPut(theaterId, patch) {
    const db = await openDB();
    const cur = await idbGet(theaterId);
    const updated = { ...cur, ...patch, theaterId, updatedAt: Date.now() };
    return await new Promise((resolve, reject) => {
      const req = db.transaction(STORE_NAME, 'readwrite').objectStore(STORE_NAME).put(updated);
      req.onsuccess = () => resolve(updated);
      req.onerror = () => reject(req.error);
    });
  }

  // ---------- Public Per-Theater Media API ----------
  async function getTheaterMedia(theaterId) {
    if (await detectServer()) {
      try {
        const res = await fetch(`/api/theaters/${encodeURIComponent(theaterId)}`, { cache: 'no-store' });
        if (res.ok) {
          const data = await res.json();
          if (data && data.theater) return data.theater;
        }
      } catch {}
    }
    return idbGet(theaterId);
  }

  async function setTheaterPoster(theaterId, posterUrl, movieTitle) {
    if (await detectServer()) {
      const res = await fetch(`/api/theaters/${encodeURIComponent(theaterId)}/poster`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ posterUrl: posterUrl || '', movieTitle: String(movieTitle || '').trim() })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) throw new Error(data.error || 'Only Admin can change posters.');
      window.dispatchEvent(new CustomEvent('vc3d-media-change', { detail: { theaterId } }));
      return data.theater;
    }
    if (!isAdmin()) throw new Error('Only Admin can modify theater media.');
    return idbPut(theaterId, { posterUrl: posterUrl || '', movieTitle: String(movieTitle || '').trim() });
  }

  async function clearTheaterPoster(theaterId) {
    if (!isAdmin()) throw new Error('Only Admin can modify theater media.');
    throw new Error('Posters cannot be deleted. Upload a new poster to replace it.');
  }

  async function setTheaterVideo(theaterId, fileOrBlob, videoName) {
    if (await detectServer()) {
      const fname = videoName || (fileOrBlob && fileOrBlob.name) || 'video.mp4';
      const res = await fetch(`/api/theaters/${encodeURIComponent(theaterId)}/video`, {
        method: 'POST',
        headers: authHeaders({
          'Content-Type': (fileOrBlob && fileOrBlob.type) || 'video/mp4',
          'X-Filename': encodeURIComponent(fname)
        }),
        body: fileOrBlob
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) throw new Error(data.error || 'Only Admin can upload screen videos.');
      window.dispatchEvent(new CustomEvent('vc3d-media-change', { detail: { theaterId } }));
      return data.theater;
    }
    if (!isAdmin()) throw new Error('Only Admin can modify theater media.');
    return idbPut(theaterId, {
      videoBlob: fileOrBlob,
      videoName: videoName || (fileOrBlob && fileOrBlob.name) || 'Custom Video'
    });
  }

  async function clearTheaterVideo(theaterId) {
    if (!isAdmin()) throw new Error('Only Admin can modify theater media.');
    throw new Error('Screen videos cannot be deleted. Upload a new video to replace it.');
  }

  window.VCAdmin = {
    detectServer,
    isServerMode: () => serverMode === true,
    isAdmin,
    login,
    loginAsync,
    logout,
    changePassword,
    changePasswordAsync,
    getTheaterMedia,
    setTheaterPoster,
    clearTheaterPoster,
    setTheaterVideo,
    clearTheaterVideo,
    getDefaultUsername: () => getCreds().username
  };

  // Start backend detection right away
  detectServer();
})();
