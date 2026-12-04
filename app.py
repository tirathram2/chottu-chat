"""RajaView: a small, self-hosted, moderated video catalogue starter.

Run: set APP_SECRET and ADMIN_PASSWORD, then `python app.py`.
This is a starter app, not a replacement for a production security/legal review.
"""
from __future__ import annotations

import os
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from flask import (Flask, abort, flash, g, redirect, render_template_string,
                   request, session, url_for, send_from_directory)

BASE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE / "data"))
UPLOAD_DIR = Path(os.environ.get("UPLOAD_DIR", DATA_DIR / "uploads"))
DB_PATH = Path(os.environ.get("VIDEO_DB", DATA_DIR / "videos.sqlite3"))
ALLOWED_VIDEO_EXTENSIONS = {"mp4", "webm", "ogv", "mov"}
MAX_UPLOAD = 2 * 1024 * 1024 * 1024

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("APP_SECRET", ""),
    MAX_CONTENT_LENGTH=MAX_UPLOAD,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
)

STYLE = """
*{box-sizing:border-box}body{margin:0;background:#101014;color:#f4f4f6;font:15px system-ui,Arial,sans-serif}a{color:inherit;text-decoration:none}header{background:#19191f;position:sticky;top:0;z-index:5;padding:14px max(18px,calc((100% - 1220px)/2));display:flex;gap:18px;align-items:center}.brand{font-size:22px;font-weight:800;color:#f03b61}.search{display:flex;flex:1}.search input{flex:1;min-width:70px}.search input,input,textarea,select{padding:11px;border:1px solid #3a3a45;background:#111116;color:white;border-radius:7px}.search button,.btn,button{background:#ed3158;color:white;border:0;padding:11px 15px;border-radius:7px;cursor:pointer}.search input{border-radius:7px 0 0 7px}.search button{border-radius:0 7px 7px 0}.wrap{max-width:1220px;margin:24px auto;padding:0 18px}.notice{padding:14px;background:#2b2023;border:1px solid #58313b;border-radius:9px;margin-bottom:20px}.notice a{text-decoration:underline}.nav{display:flex;align-items:center;gap:14px;flex-wrap:wrap}.nav a:hover,.tabs a:hover{color:#ff6684}.tabs{display:flex;gap:9px;flex-wrap:wrap;margin:18px 0}.tabs a{background:#22222a;padding:9px 13px;border-radius:20px}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:18px}.card,.panel{background:#1a1a21;border-radius:10px;overflow:hidden}.thumb{width:100%;aspect-ratio:16/9;object-fit:cover;background:#292930}.meta{padding:12px}.muted,small{color:#aaa}.panel{padding:20px;margin:15px 0}.form{max-width:660px}.form input,.form textarea,.form select{display:block;width:100%;margin:10px 0}.form textarea{min-height:110px}.player{width:100%;max-height:72vh;background:#000;border-radius:9px}.actions{display:flex;gap:10px;flex-wrap:wrap;align-items:center}.inline{display:inline}.danger{background:#9e293e}footer{text-align:center;color:#888;padding:40px 15px}.error{color:#ff8398}@media(max-width:650px){header{flex-wrap:wrap}.search{order:3;flex-basis:100%}.grid{grid-template-columns:repeat(auto-fill,minmax(155px,1fr));gap:11px}}
"""

SHELL = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>{{ title }} · RajaView</title><style>""" + STYLE + """</style></head><body>
<header><a class="brand" href="{{ url_for('home') }}">RajaView</a><form class="search" action="{{ url_for('home') }}"><input name="q" value="{{ q|default('') }}" placeholder="Search videos"><button>Search</button></form><nav class="nav"><a href="{{ url_for('submit_video') }}">Submit</a>{% if g.user %}<a href="{{ url_for('account') }}">{{ g.user['username'] }}</a><a href="{{ url_for('logout') }}">Log out</a>{% else %}<a href="{{ url_for('login') }}">Log in</a><a href="{{ url_for('register') }}">Join</a>{% endif %}{% if g.user and g.user['is_admin'] %}<a href="{{ url_for('admin') }}">Admin</a>{% endif %}</nav></header>
<main class="wrap"><div class="notice"><b>Adults only · 18+</b> — For adults only. Upload only content featuring consenting adults that you own or have permission to distribute. No minors, non-consensual content, or unlawful material. <a href="{{ url_for('content_rules') }}">Content rules</a>.</div>{% for message in get_flashed_messages() %}<div class="panel">{{ message }}</div>{% endfor %}{{ body|safe }}</main><footer>RajaView · Adults only · <a href="{{ url_for('content_rules') }}">Safety & content rules</a></footer></body></html>"""

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db

@app.teardown_appcontext
def close_db(_error=None):
    con = g.pop("db", None)
    if con is not None:
        con.close()

def init_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
          password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS videos(
          id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id),
          title TEXT NOT NULL, category TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
          filename TEXT NOT NULL, original_name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
          views INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reports(
          id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
          reason TEXT NOT NULL, reporter TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open',
          created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS videos_status_created ON videos(status,created_at);
        CREATE INDEX IF NOT EXISTS reports_status ON reports(status);
        """)
        admin_name = os.environ.get("ADMIN_USERNAME", "admin").strip()
        admin_password = os.environ.get("ADMIN_PASSWORD", "")
        if admin_password:
            row = con.execute("SELECT id FROM users WHERE username=?", (admin_name,)).fetchone()
            if row:
                con.execute("UPDATE users SET is_admin=1 WHERE id=?", (row[0],))
            else:
                con.execute("INSERT INTO users(username,password_hash,is_admin,created_at) VALUES(?,?,1,?)",
                            (admin_name, generate_password_hash(admin_password), now()))

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def csrf_token():
    token = session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf"] = token
    return token

@app.context_processor
def inject_csrf():
    return {"csrf_token": csrf_token}

@app.before_request
def load_user_and_check_csrf():
    uid = session.get("user_id")
    g.user = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone() if uid else None
    if request.method == "POST":
        supplied = request.form.get("csrf_token", "")
        if not supplied or not secrets.compare_digest(supplied, session.get("csrf", "")):
            abort(400, "Invalid form token. Reload the page and try again.")
    # Put the age check in front of every page, including videos and search.
    if request.endpoint != "age_gate" and not session.get("adult_ok"):
        return redirect(url_for("age_gate", next=request.full_path))

def page(title, body, **context):
    return render_template_string(SHELL, title=title, body=render_template_string(body, **context), **context)

def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not g.user:
            flash("Please log in first.")
            return redirect(url_for("login", next=request.path))
        if not session.get("adult_ok"):
            return redirect(url_for("age_gate", next=request.path))
        return fn(*args, **kwargs)
    return wrapped

def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapped(*args, **kwargs):
        if not g.user["is_admin"]:
            abort(403)
        return fn(*args, **kwargs)
    return wrapped

def valid_next(value):
    return value if value and value.startswith("/") and not value.startswith("//") else url_for("home")

@app.route("/")
def home():
    q = request.args.get("q", "").strip()[:100]
    category = request.args.get("category", "").strip()[:60]
    sql = "SELECT v.*,u.username FROM videos v LEFT JOIN users u ON u.id=v.user_id WHERE v.status='approved'"
    args = []
    if q:
        sql += " AND (v.title LIKE ? OR v.description LIKE ?)"
        args.extend([f"%{q}%", f"%{q}%"])
    if category:
        sql += " AND v.category=?"
        args.append(category)
    sql += " ORDER BY v.created_at DESC LIMIT 100"
    videos = db().execute(sql, args).fetchall()
    categories = db().execute("SELECT DISTINCT category FROM videos WHERE status='approved' ORDER BY category").fetchall()
    body = """<h1>{% if q %}Search results{% else %}Latest videos{% endif %}</h1><nav class=tabs><a href='/'>All</a>{% for c in categories %}<a href='/?category={{ c['category']|urlencode }}'>{{ c['category'] }}</a>{% endfor %}</nav><section class=grid>{% for v in videos %}<a class=card href='{{ url_for('watch',video_id=v['id']) }}'><div class=thumb style='display:grid;place-items:center;color:#aaa'>▶ Video</div><div class=meta><b>{{ v['title'] }}</b><br><small>{{ v['category'] }} · {{ v['views'] }} views</small></div></a>{% else %}<p>No approved videos yet.</p>{% endfor %}</section>"""
    return page("Home", body, videos=videos, categories=categories, q=q)

@app.route("/age", methods=["GET", "POST"])
def age_gate():
    if request.method == "POST":
        if request.form.get("adult") != "yes":
            flash("You must be 18 or older to use this site.")
            return redirect(url_for("home"))
        session["adult_ok"] = True
        return redirect(valid_next(request.form.get("next")))
    body = """<div class=panel><h1>Adults only</h1><p>You must be at least 18 years old (or the age of majority where you live) to continue.</p><form method=post><input type=hidden name=csrf_token value='{{ csrf_token() }}'><input type=hidden name=next value='{{ next }}'><button name=adult value=yes>I confirm I am 18 or older</button> <a class=btn href='/'>Leave</a></form></div>"""
    return page("Age check", body, next=request.args.get("next", "/"))

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not re.fullmatch(r"[A-Za-z0-9_]{3,30}", name) or len(password) < 12:
            flash("Use a 3–30 character username (letters, numbers, underscore) and a password of at least 12 characters.")
        elif request.form.get("adult") != "yes" or request.form.get("rights") != "yes":
            flash("Confirm that you are an adult and agree to the content rules.")
        else:
            try:
                cur = db().execute("INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)", (name, generate_password_hash(password), now()))
                db().commit()
                session.clear(); session["user_id"] = cur.lastrowid; session["adult_ok"] = True
                flash("Account created. Your video submissions will be reviewed before appearing.")
                return redirect(url_for("home"))
            except sqlite3.IntegrityError:
                flash("That username is already taken.")
    body = """<div class='panel form'><h1>Create an account</h1><form method=post><input type=hidden name=csrf_token value='{{ csrf_token() }}'><input name=username minlength=3 maxlength=30 required placeholder='Username'><input type=password name=password minlength=12 required placeholder='Password (12+ characters)'><label><input type=checkbox name=adult value=yes required> I am 18 or older.</label><br><label><input type=checkbox name=rights value=yes required> I agree to the content rules and will only submit legal content I have permission to share.</label><br><button>Create account</button></form></div>"""
    return page("Join", body)

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        row = db().execute("SELECT * FROM users WHERE username=?", (request.form.get("username", "").strip(),)).fetchone()
        if row and check_password_hash(row["password_hash"], request.form.get("password", "")):
            session.clear(); session["user_id"] = row["id"]
            return redirect(url_for("age_gate", next=valid_next(request.form.get("next"))))
        flash("Username or password was not accepted.")
    body = """<div class='panel form'><h1>Log in</h1><form method=post><input type=hidden name=csrf_token value='{{ csrf_token() }}'><input type=hidden name=next value='{{ next }}'><input name=username required placeholder=Username><input type=password name=password required placeholder=Password><button>Log in</button></form></div>"""
    return page("Log in", body, next=request.args.get("next", "/"))

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))

@app.route("/account")
@login_required
def account():
    videos = db().execute("SELECT * FROM videos WHERE user_id=? ORDER BY created_at DESC", (g.user["id"],)).fetchall()
    body = """<h1>Your account</h1><p>Signed in as {{ g.user['username'] }}.</p><h2>Your submissions</h2><div class=panel>{% for v in videos %}<p><b>{{ v['title'] }}</b> — {{ v['status'] }}</p>{% else %}<p>No submissions yet.</p>{% endfor %}</div>"""
    return page("Account", body, videos=videos)

@app.route("/submit", methods=["GET", "POST"])
@login_required
def submit_video():
    if request.method == "POST":
        title = request.form.get("title", "").strip()[:160]
        category = request.form.get("category", "").strip()[:60] or "Other"
        description = request.form.get("description", "").strip()[:3000]
        file = request.files.get("video")
        if not title or not file or not file.filename:
            flash("A title and video file are required.")
        else:
            original = secure_filename(file.filename)
            ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
            if ext not in ALLOWED_VIDEO_EXTENSIONS:
                flash("Use an MP4, WebM, OGV, or MOV video.")
            elif request.form.get("rights") != "yes":
                flash("Confirm you have rights to submit this video.")
            else:
                filename = secrets.token_hex(20) + "." + ext
                file.save(UPLOAD_DIR / filename)
                db().execute("INSERT INTO videos(user_id,title,category,description,filename,original_name,status,created_at) VALUES(?,?,?,?,?,?,?,?)", (g.user["id"], title, category, description, filename, original, "pending", now()))
                db().commit()
                flash("Submitted for admin review. It will appear after approval.")
                return redirect(url_for("account"))
    body = """<div class='panel form'><h1>Submit a video</h1><p>Uploads are private until an admin reviews and approves them. Only submit content featuring consenting adults and that you have the legal right to distribute.</p><form method=post enctype=multipart/form-data><input type=hidden name=csrf_token value='{{ csrf_token() }}'><input name=title maxlength=160 required placeholder='Video title'><input name=category maxlength=60 placeholder='Category'><textarea name=description maxlength=3000 placeholder='Description'></textarea><input type=file name=video accept='.mp4,.webm,.ogv,.mov,video/mp4,video/webm,video/ogg,video/quicktime' required><label><input type=checkbox name=rights value=yes required> I confirm this features consenting adults and I have permission to distribute it.</label><br><button>Submit for review</button></form></div>"""
    return page("Submit video", body)

@app.route("/video/<int:video_id>")
def watch(video_id):
    video = db().execute("SELECT * FROM videos WHERE id=? AND status='approved'", (video_id,)).fetchone()
    if not video:
        abort(404)
    db().execute("UPDATE videos SET views=views+1 WHERE id=?", (video_id,)); db().commit()
    body = """<h1>{{ video['title'] }}</h1><video class=player controls playsinline preload=metadata src='{{ url_for('media',filename=video['filename']) }}'></video><p>{{ video['description'] }}</p><p class=muted>{{ video['category'] }} · {{ video['views'] + 1 }} views</p><form method=post action='{{ url_for('report',video_id=video['id']) }}' class=panel><input type=hidden name=csrf_token value='{{ csrf_token() }}'><label>Report this video <select name=reason><option>Non-consensual content</option><option>Possible minor</option><option>Copyright or rights concern</option><option>Other safety concern</option></select></label> <button class=danger>Report</button></form>"""
    return page(video["title"], body, video=video)

@app.route("/media/<path:filename>")
def media(filename):
    row = db().execute("SELECT id FROM videos WHERE filename=? AND status='approved'", (filename,)).fetchone()
    if not row:
        abort(404)
    return send_from_directory(UPLOAD_DIR, filename, conditional=True, as_attachment=False)

@app.route("/report/<int:video_id>", methods=["POST"])
def report(video_id):
    exists = db().execute("SELECT id FROM videos WHERE id=? AND status='approved'", (video_id,)).fetchone()
    if not exists:
        abort(404)
    db().execute("INSERT INTO reports(video_id,reason,reporter,created_at) VALUES(?,?,?,?)", (video_id, request.form.get("reason", "Other safety concern")[:120], g.user["username"] if g.user else "anonymous", now()))
    db().commit()
    flash("Report received for admin review.")
    return redirect(url_for("watch", video_id=video_id))

@app.route("/admin")
@admin_required
def admin():
    pending = db().execute("SELECT v.*,u.username FROM videos v LEFT JOIN users u ON u.id=v.user_id WHERE v.status='pending' ORDER BY v.created_at").fetchall()
    reports = db().execute("SELECT r.*,v.title FROM reports r JOIN videos v ON v.id=r.video_id WHERE r.status='open' ORDER BY r.created_at").fetchall()
    body = """<h1>Admin dashboard</h1><h2>Pending submissions</h2>{% for v in pending %}<div class=panel><b>{{ v['title'] }}</b> <small>by {{ v['username'] }} · {{ v['category'] }}</small><p>{{ v['description'] }}</p><video controls preload=metadata class=player src='{{ url_for('media_pending',video_id=v['id']) }}'></video><div class=actions>{% for action,label in [('approve','Approve'),('reject','Reject'),('remove','Remove') ] %}<form method=post action='{{ url_for('moderate',video_id=v['id'],action=action) }}'><input type=hidden name=csrf_token value='{{ csrf_token() }}'><button class='{% if action != "approve" %}danger{% endif %}'>{{ label }}</button></form>{% endfor %}</div></div>{% else %}<p>No pending submissions.</p>{% endfor %}<h2>Open reports</h2>{% for r in reports %}<div class=panel><b>{{ r['title'] }}</b> — {{ r['reason'] }} <small>({{ r['reporter'] }})</small><div class=actions><a class=btn href='{{ url_for('watch',video_id=r['video_id']) }}'>View</a><form method=post action='{{ url_for('resolve_report',report_id=r['id']) }}'><input type=hidden name=csrf_token value='{{ csrf_token() }}'><button>Mark reviewed</button></form></div></div>{% else %}<p>No open reports.</p>{% endfor %}"""
    return page("Admin", body, pending=pending, reports=reports)

@app.route("/admin/pending-media/<int:video_id>")
@admin_required
def media_pending(video_id):
    row = db().execute("SELECT filename FROM videos WHERE id=? AND status='pending'", (video_id,)).fetchone()
    if not row:
        abort(404)
    return send_from_directory(UPLOAD_DIR, row["filename"], conditional=True)

@app.route("/admin/video/<int:video_id>/<action>", methods=["POST"])
@admin_required
def moderate(video_id, action):
    if action not in {"approve", "reject", "remove"}:
        abort(404)
    video = db().execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()
    if not video:
        abort(404)
    if action == "approve":
        db().execute("UPDATE videos SET status='approved' WHERE id=?", (video_id,))
    else:
        db().execute("UPDATE videos SET status='removed' WHERE id=?", (video_id,))
    db().commit()
    if action != "approve":
        try:
            (UPLOAD_DIR / video["filename"]).unlink(missing_ok=True)
        except OSError:
            app.logger.exception("Unable to remove video file")
    flash("Submission " + ("approved." if action == "approve" else "removed."))
    return redirect(url_for("admin"))

@app.route("/admin/report/<int:report_id>/resolve", methods=["POST"])
@admin_required
def resolve_report(report_id):
    db().execute("UPDATE reports SET status='reviewed' WHERE id=?", (report_id,)); db().commit()
    flash("Report marked reviewed.")
    return redirect(url_for("admin"))

@app.route("/content-rules")
def content_rules():
    body = """<div class=panel><h1>Safety and content rules</h1><ul><li>Adults only. Everyone depicted must be 18 or older.</li><li>Content must be consensual and lawfully created, and you must have the rights needed to share it.</li><li>No sexual content involving minors, coercion, trafficking, hidden cameras, or intimate content shared without consent.</li><li>Submissions stay private until reviewed. Admins can reject or remove material and respond to reports.</li><li>Report suspected illegal or non-consensual material immediately. Do not download, copy, or redistribute it.</li></ul><p>Operators should provide a working contact and takedown process before making this service public.</p></div>"""
    return page("Content rules", body)

@app.errorhandler(413)
def too_large(_error):
    return "Upload exceeds the 2 GB limit.", 413

if __name__ == "__main__":
    if not app.config["SECRET_KEY"]:
        raise SystemExit("Set APP_SECRET to a long random value before starting the app.")
    init_db()
    if not os.environ.get("ADMIN_PASSWORD"):
        app.logger.warning("ADMIN_PASSWORD is not set: no administrator account was created.")
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "5000")), debug=False)
