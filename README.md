# Virtual Cinema 3D — Run in VS Code with SQLite Database

No `pip install` or `npm install` needed — uses Python 3's built-in `sqlite3` database.

## How to Run in VS Code
1. Extract `virtual_cinema_3d.zip` and open the folder in **VS Code**.
2. Open a terminal in VS Code (`Ctrl + ~` / `Terminal -> New Terminal`).
3. Start the server + database:
   - **Mac / Linux:** `python3 server.py`
   - **Windows:** `python server.py`
4. Open **`http://localhost:8000`** in your browser.

> On first run, `server.py` automatically creates:
> - `database.db` (SQLite database with all 8 individual theaters + hashed Admin credentials)
> - `uploads/videos/` (stores each theater's screen video separately)
> - `uploads/posters/` (stores each theater's movie poster separately)

## Admin Login
- **Username:** `admin`
- **Password:** `admin123` (can be changed after login)

## How Per-Theater Video Database Works
- **Only Admin** can upload, change, or reset a theater's video/poster (the server rejects non-admin requests with `401 Unauthorized`).
- **Each theater is isolated** (`ajantha`, `kalaiarangam`, `thinnappa`, `thinnappa_screen2`, `ellora`, `amutha`, `kavithalaya`, `ponamutha`) — uploading a video for one theater updates **only that theater's screen**, never any other theater.
- **Users** can only watch the uploaded video on that theater's 3D screen (on the same computer or any phone on the same Wi-Fi using `http://<your-computer-ip>:8000`).
- Uploaded videos stay saved permanently in `database.db` + `uploads/videos/` even after restarting the server, until Admin changes or resets them.
