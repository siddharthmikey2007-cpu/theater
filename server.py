#!/usr/bin/env python3
"""
Virtual Cinema 3D — Local SQLite Database & Media Server
Zero external dependencies (uses Python 3 built-in sqlite3 + http.server).

Run inside the project folder (VS Code terminal):
  python3 server.py        (Mac / Linux)
  python server.py         (Windows)

Then open: http://localhost:8000
Default Admin login: admin / admin123
"""

import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import time
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "database.db")
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
VIDEO_DIR = os.path.join(UPLOAD_DIR, "videos")
POSTER_DIR = os.path.join(UPLOAD_DIR, "posters")

PORT = int(os.environ.get("PORT", "8000"))

THEATERS = [
    ("ajantha", "Ajantha Theater"),
    ("kalaiarangam", "Kalaiarangam Theatre"),
    ("thinnappa", "Thinnappa Theatre"),
    ("thinnappa_screen2", "Thinnappa Screen 2"),
    ("ellora", "Ellora Theatre"),
    ("amutha", "Amutha Theatre"),
    ("kavithalaya", "Kavithalaya Theatre"),
    ("ponamutha", "Ponamutha Theatre"),
]
VALID_THEATER_IDS = {tid for tid, _ in THEATERS}

ALLOWED_VIDEO_EXT = {".mp4", ".webm", ".mov", ".m4v", ".ogv", ".ogg", ".mkv"}
ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_VIDEO_BYTES = 1024 * 1024 * 1024  # 1 GB
MAX_POSTER_BYTES = 20 * 1024 * 1024   # 20 MB


def ensure_dirs():
    os.makedirs(VIDEO_DIR, exist_ok=True)
    os.makedirs(POSTER_DIR, exist_ok=True)


def hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    if salt_hex is None:
        salt_hex = secrets.token_hex(16)
    salt = bytes.fromhex(salt_hex)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return dk.hex(), salt_hex


def verify_password(password: str, stored_hash: str, salt_hex: str) -> bool:
    calc, _ = hash_password(password, salt_hex)
    return hmac.compare_digest(calc, stored_hash)


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    ensure_dirs()
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS theaters (
                theater_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                movie_title TEXT NOT NULL DEFAULT '',
                poster_filename TEXT NOT NULL DEFAULT '',
                poster_mime TEXT NOT NULL DEFAULT '',
                video_filename TEXT NOT NULL DEFAULT '',
                video_original_name TEXT NOT NULL DEFAULT '',
                video_mime TEXT NOT NULL DEFAULT '',
                video_size INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        # Seed default admin if none exists
        row = conn.execute("SELECT id FROM admin_users LIMIT 1").fetchone()
        if not row:
            pw_hash, salt = hash_password("admin123")
            conn.execute(
                "INSERT INTO admin_users (username, password_hash, salt, updated_at) VALUES (?, ?, ?, ?)",
                ("admin", pw_hash, salt, int(time.time() * 1000)),
            )
        # Seed all 8 theaters individually
        now = int(time.time() * 1000)
        for tid, name in THEATERS:
            conn.execute(
                """
                INSERT OR IGNORE INTO theaters (theater_id, display_name, updated_at)
                VALUES (?, ?, ?)
                """,
                (tid, name, now),
            )
        conn.commit()


def sanitize_filename(name: str, fallback: str) -> str:
    base = os.path.basename(name or "").strip()
    base = re.sub(r"[^A-Za-z0-9._ -]+", "_", base)
    return base or fallback


def theater_row_to_dict(row: sqlite3.Row) -> dict:
    tid = row["theater_id"]
    ts = row["updated_at"] or 0
    has_video = bool(row["video_filename"]) and os.path.isfile(os.path.join(VIDEO_DIR, row["video_filename"]))
    has_poster = bool(row["poster_filename"]) and os.path.isfile(os.path.join(POSTER_DIR, row["poster_filename"]))
    return {
        "theaterId": tid,
        "displayName": row["display_name"],
        "movieTitle": row["movie_title"] or "",
        "hasPoster": has_poster,
        "posterUrl": f"/media/poster/{tid}?v={ts}" if has_poster else "",
        "hasVideo": has_video,
        "videoUrl": f"/media/video/{tid}?v={ts}" if has_video else "",
        "videoName": row["video_original_name"] or row["video_filename"] if has_video else "",
        "videoMime": row["video_mime"] if has_video else "",
        "videoSize": row["video_size"] if has_video else 0,
        "updatedAt": ts,
    }


def remove_file_quiet(folder: str, filename: str):
    if not filename:
        return
    path = os.path.join(folder, os.path.basename(filename))
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


class CinemaRequestHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def log_message(self, format, *args):
        sys.stderr.write(f"[VC3D] {self.address_string()} - {format % args}\n")

    def send_json(self, payload: dict, status: int = 200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0 or length > MAX_POSTER_BYTES + 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def get_auth_token(self) -> str:
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return ""

    def get_admin_user(self) -> str | None:
        token = self.get_auth_token()
        if not token:
            return None
        with get_db() as conn:
            row = conn.execute(
                "SELECT username FROM sessions WHERE token = ?", (token,)
            ).fetchone()
            return row["username"] if row else None

    def require_admin(self) -> str | None:
        user = self.get_admin_user()
        if not user:
            self.send_json({"ok": False, "error": "Admin login required."}, status=401)
            return None
        return user

    # ---------- HTTP METHODS ----------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path == "/api/me":
            user = self.get_admin_user()
            return self.send_json({"ok": True, "isAdmin": bool(user), "username": user or ""})

        if path == "/api/theaters":
            with get_db() as conn:
                rows = conn.execute("SELECT * FROM theaters").fetchall()
            data = {r["theater_id"]: theater_row_to_dict(r) for r in rows}
            return self.send_json({"ok": True, "theaters": data})

        m = re.fullmatch(r"/api/theaters/([a-z0-9_]+)", path)
        if m:
            tid = m.group(1)
            if tid not in VALID_THEATER_IDS:
                return self.send_json({"ok": False, "error": "Unknown theater."}, status=404)
            with get_db() as conn:
                row = conn.execute("SELECT * FROM theaters WHERE theater_id = ?", (tid,)).fetchone()
            if not row:
                return self.send_json({"ok": False, "error": "Not found."}, status=404)
            return self.send_json({"ok": True, "theater": theater_row_to_dict(row)})

        m = re.fullmatch(r"/media/video/([a-z0-9_]+)", path)
        if m:
            return self.serve_theater_media(m.group(1), kind="video")

        m = re.fullmatch(r"/media/poster/([a-z0-9_]+)", path)
        if m:
            return self.serve_theater_media(m.group(1), kind="poster")

        # Prevent downloading database.db or server.py directly
        if path.lower().endswith((".db", ".sqlite", ".sqlite3")) or path.lower() == "/server.py":
            return self.send_json({"ok": False, "error": "Forbidden"}, status=403)

        return super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path == "/api/login":
            return self.handle_login()
        if path == "/api/logout":
            return self.handle_logout()
        if path == "/api/change-password":
            return self.handle_change_password()

        m = re.fullmatch(r"/api/theaters/([a-z0-9_]+)/video", path)
        if m:
            return self.handle_upload_video(m.group(1))

        m = re.fullmatch(r"/api/theaters/([a-z0-9_]+)/poster", path)
        if m:
            return self.handle_update_poster(m.group(1))

        return self.send_json({"ok": False, "error": "Endpoint not found."}, status=404)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        m = re.fullmatch(r"/api/theaters/([a-z0-9_]+)/video", path)
        if m:
            return self.send_json(
                {"ok": False, "error": "Screen videos cannot be deleted. Only Admin can replace them."},
                status=403,
            )

        m = re.fullmatch(r"/api/theaters/([a-z0-9_]+)/poster", path)
        if m:
            return self.send_json(
                {"ok": False, "error": "Posters cannot be deleted. Only Admin can replace them."},
                status=403,
            )

        return self.send_json({"ok": False, "error": "Endpoint not found."}, status=404)

    # ---------- AUTH HANDLERS ----------
    def handle_login(self):
        try:
            data = self.read_json_body()
        except Exception:
            return self.send_json({"ok": False, "error": "Invalid JSON body."}, status=400)
        username = str(data.get("username", "")).strip()
        password = str(data.get("password", ""))
        with get_db() as conn:
            row = conn.execute(
                "SELECT username, password_hash, salt FROM admin_users WHERE username = ?",
                (username,),
            ).fetchone()
            if not row or not verify_password(password, row["password_hash"], row["salt"]):
                return self.send_json({"ok": False, "error": "Invalid admin username or password."}, status=401)
            token = secrets.token_hex(32)
            conn.execute(
                "INSERT INTO sessions (token, username, created_at) VALUES (?, ?, ?)",
                (token, row["username"], int(time.time() * 1000)),
            )
            conn.commit()
        return self.send_json({"ok": True, "token": token, "username": row["username"]})

    def handle_logout(self):
        token = self.get_auth_token()
        if token:
            with get_db() as conn:
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                conn.commit()
        return self.send_json({"ok": True})

    def handle_change_password(self):
        user = self.require_admin()
        if not user:
            return
        try:
            data = self.read_json_body()
        except Exception:
            return self.send_json({"ok": False, "error": "Invalid JSON body."}, status=400)
        cur_pw = str(data.get("currentPassword", ""))
        new_pw = str(data.get("newPassword", "")).strip()
        if len(new_pw) < 4:
            return self.send_json({"ok": False, "error": "New password must be at least 4 characters."}, status=400)
        with get_db() as conn:
            row = conn.execute(
                "SELECT password_hash, salt FROM admin_users WHERE username = ?", (user,)
            ).fetchone()
            if not row or not verify_password(cur_pw, row["password_hash"], row["salt"]):
                return self.send_json({"ok": False, "error": "Current password is incorrect."}, status=403)
            new_hash, new_salt = hash_password(new_pw)
            conn.execute(
                "UPDATE admin_users SET password_hash = ?, salt = ?, updated_at = ? WHERE username = ?",
                (new_hash, new_salt, int(time.time() * 1000), user),
            )
            conn.commit()
        return self.send_json({"ok": True})

    # ---------- VIDEO UPLOAD / DELETE (PER-THEATER, ADMIN ONLY) ----------
    def handle_upload_video(self, tid: str):
        if not self.require_admin():
            return
        if tid not in VALID_THEATER_IDS:
            return self.send_json({"ok": False, "error": "Unknown theater ID."}, status=404)

        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return self.send_json({"ok": False, "error": "Empty video upload."}, status=400)
        if length > MAX_VIDEO_BYTES:
            return self.send_json({"ok": False, "error": "Video exceeds 1 GB limit."}, status=413)

        orig_name = unquote(self.headers.get("X-Filename", "video.mp4"))
        safe_orig = sanitize_filename(orig_name, "video.mp4")
        ext = os.path.splitext(safe_orig)[1].lower()
        if ext not in ALLOWED_VIDEO_EXT:
            ext = ".mp4"
        content_type = self.headers.get("Content-Type", "").split(";")[0].strip()
        if not content_type or not content_type.startswith("video/"):
            guessed, _ = mimetypes.guess_type(safe_orig)
            content_type = guessed if (guessed and guessed.startswith("video/")) else "video/mp4"

        new_filename = f"{tid}_{int(time.time() * 1000)}{ext}"
        dest_path = os.path.join(VIDEO_DIR, new_filename)
        remaining = length
        try:
            with open(dest_path, "wb") as out:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 256, remaining))
                    if not chunk:
                        break
                    out.write(chunk)
                    remaining -= len(chunk)
        except Exception as exc:
            remove_file_quiet(VIDEO_DIR, new_filename)
            return self.send_json({"ok": False, "error": f"Upload failed: {exc}"}, status=500)

        actual_size = os.path.getsize(dest_path)
        now = int(time.time() * 1000)
        with get_db() as conn:
            old = conn.execute("SELECT video_filename FROM theaters WHERE theater_id = ?", (tid,)).fetchone()
            conn.execute(
                """
                UPDATE theaters
                SET video_filename = ?, video_original_name = ?, video_mime = ?, video_size = ?, updated_at = ?
                WHERE theater_id = ?
                """,
                (new_filename, safe_orig, content_type, actual_size, now, tid),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM theaters WHERE theater_id = ?", (tid,)).fetchone()

        if old and old["video_filename"] and old["video_filename"] != new_filename:
            remove_file_quiet(VIDEO_DIR, old["video_filename"])

        return self.send_json({"ok": True, "theater": theater_row_to_dict(row)})

    def handle_delete_video(self, tid: str):
        if not self.require_admin():
            return
        if tid not in VALID_THEATER_IDS:
            return self.send_json({"ok": False, "error": "Unknown theater ID."}, status=404)
        now = int(time.time() * 1000)
        with get_db() as conn:
            old = conn.execute("SELECT video_filename FROM theaters WHERE theater_id = ?", (tid,)).fetchone()
            conn.execute(
                """
                UPDATE theaters
                SET video_filename = '', video_original_name = '', video_mime = '', video_size = 0, updated_at = ?
                WHERE theater_id = ?
                """,
                (now, tid),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM theaters WHERE theater_id = ?", (tid,)).fetchone()
        if old and old["video_filename"]:
            remove_file_quiet(VIDEO_DIR, old["video_filename"])
        return self.send_json({"ok": True, "theater": theater_row_to_dict(row)})

    # ---------- POSTER / TITLE UPDATE (PER-THEATER, ADMIN ONLY) ----------
    def handle_update_poster(self, tid: str):
        if not self.require_admin():
            return
        if tid not in VALID_THEATER_IDS:
            return self.send_json({"ok": False, "error": "Unknown theater ID."}, status=404)
        try:
            data = self.read_json_body()
        except Exception:
            return self.send_json({"ok": False, "error": "Invalid JSON body."}, status=400)

        movie_title = str(data.get("movieTitle", "")).strip()
        poster_data_url = data.get("posterUrl")  # optional data:image/...;base64,...
        now = int(time.time() * 1000)

        with get_db() as conn:
            old = conn.execute(
                "SELECT poster_filename, poster_mime FROM theaters WHERE theater_id = ?", (tid,)
            ).fetchone()
            new_filename = old["poster_filename"] if old else ""
            new_mime = old["poster_mime"] if old else ""

            if isinstance(poster_data_url, str) and poster_data_url.startswith("data:image/"):
                header, _, b64 = poster_data_url.partition(",")
                mime_match = re.match(r"data:(image/[a-zA-Z0-9.+-]+);base64", header)
                mime = mime_match.group(1) if mime_match else "image/jpeg"
                ext = mimetypes.guess_extension(mime) or ".jpg"
                if ext == ".jpe":
                    ext = ".jpg"
                if ext not in ALLOWED_IMAGE_EXT:
                    ext = ".jpg"
                raw = base64.b64decode(b64)
                if len(raw) > MAX_POSTER_BYTES:
                    return self.send_json({"ok": False, "error": "Poster image too large."}, status=413)
                new_filename = f"{tid}_{now}{ext}"
                new_mime = mime
                with open(os.path.join(POSTER_DIR, new_filename), "wb") as f:
                    f.write(raw)
                if old and old["poster_filename"] and old["poster_filename"] != new_filename:
                    remove_file_quiet(POSTER_DIR, old["poster_filename"])

            conn.execute(
                """
                UPDATE theaters
                SET movie_title = ?, poster_filename = ?, poster_mime = ?, updated_at = ?
                WHERE theater_id = ?
                """,
                (movie_title, new_filename, new_mime, now, tid),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM theaters WHERE theater_id = ?", (tid,)).fetchone()
        return self.send_json({"ok": True, "theater": theater_row_to_dict(row)})

    def handle_delete_poster(self, tid: str):
        if not self.require_admin():
            return
        if tid not in VALID_THEATER_IDS:
            return self.send_json({"ok": False, "error": "Unknown theater ID."}, status=404)
        now = int(time.time() * 1000)
        with get_db() as conn:
            old = conn.execute("SELECT poster_filename FROM theaters WHERE theater_id = ?", (tid,)).fetchone()
            conn.execute(
                """
                UPDATE theaters
                SET movie_title = '', poster_filename = '', poster_mime = '', updated_at = ?
                WHERE theater_id = ?
                """,
                (now, tid),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM theaters WHERE theater_id = ?", (tid,)).fetchone()
        if old and old["poster_filename"]:
            remove_file_quiet(POSTER_DIR, old["poster_filename"])
        return self.send_json({"ok": True, "theater": theater_row_to_dict(row)})

    # ---------- MEDIA STREAMING (WITH HTTP RANGE 206 FOR <video>) ----------
    def serve_theater_media(self, tid: str, kind: str):
        if tid not in VALID_THEATER_IDS:
            return self.send_error(HTTPStatus.NOT_FOUND)
        with get_db() as conn:
            row = conn.execute("SELECT * FROM theaters WHERE theater_id = ?", (tid,)).fetchone()
        if not row:
            return self.send_error(HTTPStatus.NOT_FOUND)

        if kind == "video":
            fname = row["video_filename"]
            folder = VIDEO_DIR
            mime = row["video_mime"] or "video/mp4"
        else:
            fname = row["poster_filename"]
            folder = POSTER_DIR
            mime = row["poster_mime"] or "image/jpeg"

        if not fname:
            return self.send_error(HTTPStatus.NOT_FOUND)
        fpath = os.path.join(folder, os.path.basename(fname))
        if not os.path.isfile(fpath):
            return self.send_error(HTTPStatus.NOT_FOUND)

        file_size = os.path.getsize(fpath)
        range_header = self.headers.get("Range")
        if kind == "video" and range_header and range_header.startswith("bytes="):
            m = re.match(r"bytes=(\d*)-(\d*)", range_header)
            if m:
                start = int(m.group(1)) if m.group(1) else 0
                end = int(m.group(2)) if m.group(2) else file_size - 1
                end = min(end, file_size - 1)
                if start <= end < file_size:
                    length = end - start + 1
                    self.send_response(HTTPStatus.PARTIAL_CONTENT)
                    self.send_header("Content-Type", mime)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                    self.send_header("Content-Length", str(length))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    with open(fpath, "rb") as f:
                        f.seek(start)
                        rem = length
                        while rem > 0:
                            chunk = f.read(min(1024 * 256, rem))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            rem -= len(chunk)
                    return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(file_size))
        if kind == "video":
            self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with open(fpath, "rb") as f:
            while True:
                chunk = f.read(1024 * 256)
                if not chunk:
                    break
                self.wfile.write(chunk)


def main():
    init_db()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), CinemaRequestHandler)
    print(f"========================================================")
    print(f" Virtual Cinema 3D Server + SQLite Database RUNNING!")
    print(f" URL:       http://localhost:{PORT}")
    print(f" Database:  {DB_PATH}")
    print(f" Uploads:   {UPLOAD_DIR}")
    print(f" Admin:     admin / admin123")
    print(f"========================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
        server.server_close()


if __name__ == "__main__":
    main()
