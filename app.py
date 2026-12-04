import os, sqlite3, uuid, re
from functools import wraps
from datetime import datetime, timezone
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, abort
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'dev-only-change-this-secret-key')
app.config['MAX_CONTENT_LENGTH'] = 200 * 1024 * 1024
DB = os.environ.get('DATABASE_PATH', os.path.join(BASE_DIR, 'video_site.db'))
UPLOAD_DIR = os.path.join(BASE_DIR, 'static', 'uploads')
VIDEO_TYPES = {'mp4', 'webm', 'mov'}
IMAGE_TYPES = {'jpg', 'jpeg', 'png', 'webp'}
os.makedirs(UPLOAD_DIR, exist_ok=True)


def now():
    return datetime.now(timezone.utc).isoformat()


def connect():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    return con


def columns(con, table):
    return {r['name'] for r in con.execute(f'PRAGMA table_info({table})')}


def init_db():
    with connect() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
          email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS videos(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
          title TEXT NOT NULL, description TEXT DEFAULT '', category TEXT DEFAULT 'Other',
          filename TEXT NOT NULL, thumbnail TEXT, status TEXT DEFAULT 'published',
          created_at TEXT NOT NULL, FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS likes(
          id INTEGER PRIMARY KEY AUTOINCREMENT, video_id INTEGER NOT NULL,
          user_id INTEGER NOT NULL, UNIQUE(video_id,user_id),
          FOREIGN KEY(video_id) REFERENCES videos(id), FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS comments(
          id INTEGER PRIMARY KEY AUTOINCREMENT, video_id INTEGER NOT NULL,
          user_id INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL,
          FOREIGN KEY(video_id) REFERENCES videos(id), FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS reports(
          id INTEGER PRIMARY KEY AUTOINCREMENT, video_id INTEGER NOT NULL,
          user_id INTEGER NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS follows(
          id INTEGER PRIMARY KEY AUTOINCREMENT, follower_id INTEGER NOT NULL,
          following_id INTEGER NOT NULL, created_at TEXT NOT NULL,
          UNIQUE(follower_id, following_id),
          FOREIGN KEY(follower_id) REFERENCES users(id),
          FOREIGN KEY(following_id) REFERENCES users(id),
          CHECK(follower_id != following_id)
        );
        ''')
        # Safe additive migrations; existing accounts/videos are retained.
        user_cols = columns(con, 'users')
        if 'avatar' not in user_cols: con.execute("ALTER TABLE users ADD COLUMN avatar TEXT")
        if 'bio' not in user_cols: con.execute("ALTER TABLE users ADD COLUMN bio TEXT DEFAULT ''")
        con.execute('CREATE INDEX IF NOT EXISTS idx_videos_user_status ON videos(user_id,status)')
        con.execute('CREATE INDEX IF NOT EXISTS idx_likes_user ON likes(user_id)')
        con.execute('CREATE INDEX IF NOT EXISTS idx_follows_target ON follows(following_id)')
        con.execute('CREATE INDEX IF NOT EXISTS idx_follows_source ON follows(follower_id)')

init_db()


def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get('user_id'):
            return redirect(url_for('login', next=request.path))
        return fn(*args, **kwargs)
    return wrapped


def current_user():
    uid = session.get('user_id')
    if not uid: return None
    with connect() as con:
        return con.execute('SELECT id,username,email,avatar,bio FROM users WHERE id=?', (uid,)).fetchone()


def allowed(file, types):
    return bool(file and file.filename and '.' in file.filename and file.filename.rsplit('.', 1)[1].lower() in types)


def save_upload(file, types, prefix):
    if not allowed(file, types): return None
    ext = file.filename.rsplit('.', 1)[1].lower()
    name = secure_filename(file.filename.rsplit('.', 1)[0])[:45] or 'upload'
    filename = f'{prefix}_{uuid.uuid4().hex}_{name}.{ext}'
    file.save(os.path.join(UPLOAD_DIR, filename))
    return filename


@app.context_processor
def inject_user():
    return {'viewer': current_user()}


@app.route('/')
@login_required
def home():
    q = request.args.get('q', '').strip()[:100]
    category = request.args.get('category', 'All')
    sql = '''SELECT v.*,u.username,u.avatar,
       (SELECT COUNT(*) FROM likes l WHERE l.video_id=v.id) AS likes,
       (SELECT COUNT(*) FROM comments c WHERE c.video_id=v.id) AS comments
       FROM videos v JOIN users u ON u.id=v.user_id WHERE v.status='published' '''
    params = []
    if q:
        sql += ' AND (v.title LIKE ? OR v.description LIKE ? OR u.username LIKE ?)'
        params += [f'%{q}%'] * 3
    if category != 'All':
        sql += ' AND v.category=?'; params.append(category)
    sql += ' ORDER BY v.id DESC'
    with connect() as con: videos = con.execute(sql, params).fetchall()
    return render_template('home.html', videos=videos, q=q, category=category)


@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        age_ok = request.form.get('age_confirm') == 'yes'
        if not re.fullmatch(r'[A-Za-z0-9_.-]{3,30}', username) or not email or len(password) < 8 or not age_ok:
            flash('Choose a 3–30 character username, enter an email, use an 8+ character password and confirm you are 18 or older.')
            return redirect(url_for('signup'))
        try:
            with connect() as con:
                cur = con.execute('INSERT INTO users(username,email,password_hash,created_at) VALUES(?,?,?,?)',
                    (username, email, generate_password_hash(password), now()))
                session.clear(); session['user_id'] = cur.lastrowid
            return redirect(url_for('profile', username=username))
        except sqlite3.IntegrityError:
            flash('That username or email is already registered.')
    return render_template('auth.html', mode='signup')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        identity = request.form.get('identity', '').strip()
        with connect() as con:
            user = con.execute('SELECT * FROM users WHERE username=? OR email=?', (identity, identity.lower())).fetchone()
        if user and check_password_hash(user['password_hash'], request.form.get('password', '')):
            session.clear(); session['user_id'] = user['id']
            return redirect(request.args.get('next') or url_for('home'))
        flash('Incorrect username/email or password.')
    return render_template('auth.html', mode='login')


@app.route('/logout')
@login_required
def logout():
    session.clear(); return redirect(url_for('login'))


@app.route('/upload', methods=['GET', 'POST'])
@login_required
def upload():
    if request.method == 'POST':
        title = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()[:3000]
        category = request.form.get('category', 'Other')[:40]
        consent = request.form.get('rights_confirm') == 'yes'
        age_ok = request.form.get('age_confirm_upload') == 'yes'
        if not consent or not age_ok:
            flash('Confirm that you are 18+ and that you own the rights to lawful, consensual content featuring adults only.')
            return redirect(url_for('upload'))
        video = save_upload(request.files.get('video'), VIDEO_TYPES, 'video')
        if not title or len(title) > 160 or not video:
            flash('Add a title and choose an MP4, WebM or MOV video.')
            return redirect(url_for('upload'))
        thumb = None
        thumb_file = request.files.get('thumbnail')
        if thumb_file and thumb_file.filename:
            thumb = save_upload(thumb_file, IMAGE_TYPES, 'thumb')
            if not thumb:
                os.remove(os.path.join(UPLOAD_DIR, video))
                flash('Thumbnail must be JPG, PNG or WEBP.'); return redirect(url_for('upload'))
        with connect() as con:
            cur = con.execute('''INSERT INTO videos(user_id,title,description,category,filename,thumbnail,created_at)
              VALUES(?,?,?,?,?,?,?)''', (session['user_id'], title, description, category, video, thumb, now()))
            vid = cur.lastrowid
        return redirect(url_for('watch', video_id=vid))
    return render_template('upload.html')


@app.route('/watch/<int:video_id>', methods=['GET', 'POST'])
@login_required
def watch(video_id):
    with connect() as con:
        video = con.execute('''SELECT v.*,u.username,u.avatar,
          (SELECT COUNT(*) FROM likes WHERE video_id=v.id) likes
          FROM videos v JOIN users u ON u.id=v.user_id
          WHERE v.id=? AND v.status='published' ''', (video_id,)).fetchone()
        if not video: abort(404)
        if request.method == 'POST':
            body = request.form.get('comment', '').strip()
            if body and len(body) <= 1000:
                con.execute('INSERT INTO comments(video_id,user_id,body,created_at) VALUES(?,?,?,?)',
                    (video_id, session['user_id'], body, now()))
            return redirect(url_for('watch', video_id=video_id))
        liked = con.execute('SELECT 1 FROM likes WHERE video_id=? AND user_id=?', (video_id, session['user_id'])).fetchone()
        comments = con.execute('''SELECT c.*,u.username FROM comments c JOIN users u ON u.id=c.user_id
          WHERE c.video_id=? ORDER BY c.id DESC''', (video_id,)).fetchall()
    return render_template('watch.html', video=video, liked=bool(liked), comments=comments)


@app.route('/profile/<username>')
@login_required
def profile(username):
    tab = request.args.get('tab', 'videos')
    if tab not in {'videos', 'liked'}: tab = 'videos'
    with connect() as con:
        user = con.execute('SELECT id,username,email,avatar,bio,created_at FROM users WHERE username=?', (username,)).fetchone()
        if not user: abort(404)
        uid, viewer_id = user['id'], session['user_id']
        videos = con.execute('''SELECT v.*,
          (SELECT COUNT(*) FROM likes WHERE video_id=v.id) likes,
          (SELECT COUNT(*) FROM comments WHERE video_id=v.id) comments
          FROM videos v WHERE v.user_id=? AND v.status='published' ORDER BY v.id DESC''', (uid,)).fetchall()
        liked_videos = con.execute('''SELECT v.*,u.username,
          (SELECT COUNT(*) FROM likes WHERE video_id=v.id) likes,
          (SELECT COUNT(*) FROM comments WHERE video_id=v.id) comments
          FROM likes l JOIN videos v ON v.id=l.video_id JOIN users u ON u.id=v.user_id
          WHERE l.user_id=? AND v.status='published' ORDER BY l.id DESC''', (uid,)).fetchall()
        followers = con.execute('SELECT COUNT(*) FROM follows WHERE following_id=?', (uid,)).fetchone()[0]
        following = con.execute('SELECT COUNT(*) FROM follows WHERE follower_id=?', (uid,)).fetchone()[0]
        total_likes = sum(v['likes'] for v in videos)
        is_following = con.execute('SELECT 1 FROM follows WHERE follower_id=? AND following_id=?', (viewer_id, uid)).fetchone()
    return render_template('profile.html', profile_user=user, videos=videos, liked_videos=liked_videos,
        followers=followers, following=following, total_likes=total_likes, is_owner=(uid == viewer_id),
        is_following=bool(is_following), tab=tab)


@app.route('/profile/<username>/followers')
@login_required
def followers_page(username):
    return people_page(username, 'followers')


@app.route('/profile/<username>/following')
@login_required
def following_page(username):
    return people_page(username, 'following')


def people_page(username, mode):
    with connect() as con:
        user = con.execute('SELECT id,username FROM users WHERE username=?', (username,)).fetchone()
        if not user: abort(404)
        if mode == 'followers':
            people = con.execute('''SELECT u.id,u.username,u.avatar,u.bio FROM follows f
                JOIN users u ON u.id=f.follower_id WHERE f.following_id=? ORDER BY f.id DESC''', (user['id'],)).fetchall()
        else:
            people = con.execute('''SELECT u.id,u.username,u.avatar,u.bio FROM follows f
                JOIN users u ON u.id=f.following_id WHERE f.follower_id=? ORDER BY f.id DESC''', (user['id'],)).fetchall()
    return render_template('people.html', profile_user=user, people=people, mode=mode)


@app.route('/follow/<username>', methods=['POST'])
@login_required
def follow_user(username):
    viewer_id = session['user_id']
    with connect() as con:
        target = con.execute('SELECT id FROM users WHERE username=?', (username,)).fetchone()
        if not target: abort(404)
        target_id = target['id']
        if target_id == viewer_id: abort(400)
        exists = con.execute('SELECT id FROM follows WHERE follower_id=? AND following_id=?', (viewer_id, target_id)).fetchone()
        if exists:
            con.execute('DELETE FROM follows WHERE follower_id=? AND following_id=?', (viewer_id, target_id))
        else:
            con.execute('INSERT OR IGNORE INTO follows(follower_id,following_id,created_at) VALUES(?,?,?)', (viewer_id, target_id, now()))
    return redirect(url_for('profile', username=username))


@app.route('/profile/edit', methods=['GET', 'POST'])
@login_required
def edit_profile():
    if request.method == 'POST':
        bio = request.form.get('bio', '').strip()[:300]
        avatar_file = request.files.get('avatar')
        avatar = None
        if avatar_file and avatar_file.filename:
            avatar = save_upload(avatar_file, IMAGE_TYPES, f"avatar{session['user_id']}")
            if not avatar:
                flash('Profile picture must be JPG, PNG or WEBP.'); return redirect(url_for('edit_profile'))
        with connect() as con:
            if avatar:
                old = con.execute('SELECT avatar FROM users WHERE id=?', (session['user_id'],)).fetchone()['avatar']
                con.execute('UPDATE users SET bio=?,avatar=? WHERE id=?', (bio, avatar, session['user_id']))
                if old:
                    try: os.remove(os.path.join(UPLOAD_DIR, old))
                    except OSError: pass
            else:
                con.execute('UPDATE users SET bio=? WHERE id=?', (bio, session['user_id']))
        flash('Profile updated.')
        return redirect(url_for('profile', username=current_user()['username']))
    return render_template('edit_profile.html', user=current_user())


@app.route('/delete-video/<int:video_id>', methods=['POST'])
@login_required
def delete_video(video_id):
    with connect() as con:
        video = con.execute('SELECT * FROM videos WHERE id=?', (video_id,)).fetchone()
        if not video: abort(404)
        if video['user_id'] != session['user_id']: abort(403)
        con.execute('DELETE FROM likes WHERE video_id=?', (video_id,))
        con.execute('DELETE FROM comments WHERE video_id=?', (video_id,))
        con.execute('DELETE FROM reports WHERE video_id=?', (video_id,))
        con.execute('DELETE FROM videos WHERE id=?', (video_id,))
    for filename in (video['filename'], video['thumbnail']):
        if filename:
            try: os.remove(os.path.join(UPLOAD_DIR, filename))
            except OSError: pass
    flash('Your video was deleted.')
    return redirect(url_for('profile', username=current_user()['username']))


@app.route('/api/like/<int:video_id>', methods=['POST'])
@login_required
def like(video_id):
    with connect() as con:
        if not con.execute("SELECT 1 FROM videos WHERE id=? AND status='published'", (video_id,)).fetchone(): abort(404)
        exists = con.execute('SELECT id FROM likes WHERE video_id=? AND user_id=?', (video_id, session['user_id'])).fetchone()
        if exists:
            con.execute('DELETE FROM likes WHERE id=?', (exists['id'],)); liked = False
        else:
            con.execute('INSERT OR IGNORE INTO likes(video_id,user_id) VALUES(?,?)', (video_id, session['user_id'])); liked = True
        count = con.execute('SELECT COUNT(*) n FROM likes WHERE video_id=?', (video_id,)).fetchone()['n']
    return jsonify(liked=liked, count=count)


@app.route('/report/<int:video_id>', methods=['POST'])
@login_required
def report(video_id):
    reason = request.form.get('reason', '').strip()[:500]
    if reason:
        with connect() as con:
            if not con.execute('SELECT 1 FROM videos WHERE id=?', (video_id,)).fetchone(): abort(404)
            con.execute('INSERT INTO reports(video_id,user_id,reason,created_at) VALUES(?,?,?,?)', (video_id, session['user_id'], reason, now()))
        flash('Report submitted for review.')
    return redirect(url_for('watch', video_id=video_id))


@app.errorhandler(413)
def too_large(_):
    return 'File is larger than the 200 MB upload limit.', 413


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 5000)), debug=False)
