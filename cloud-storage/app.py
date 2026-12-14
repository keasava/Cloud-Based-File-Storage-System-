import os, io, time, uuid, secrets, sqlite3, logging, mimetypes
from functools import wraps
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from flask import Flask, g, render_template, request, redirect, url_for, session, flash, abort, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

load_dotenv()
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "instance")
os.makedirs(os.path.join(DATA, "uploads"), exist_ok=True)
BUCKET = os.getenv("S3_BUCKET")  # empty = local disk (for testing)
s3 = None
if BUCKET:
    import boto3
    from botocore.config import Config
    region = os.getenv("AWS_REGION", "ap-south-1")
    # No keys in code: boto3 picks up the EC2 instance's IAM role
    s3 = boto3.client("s3", region_name=region, endpoint_url=f"https://s3.{region}.amazonaws.com",
                      config=Config(signature_version="s3v4"))

app = Flask(__name__)
app.config.update(SECRET_KEY=os.getenv("SECRET_KEY") or secrets.token_hex(32),
                  MAX_CONTENT_LENGTH=100 * 1024 * 1024,
                  SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.getenv("HTTPS") == "1")
ALLOWED = set("pdf png jpg jpeg gif webp txt csv doc docx xls xlsx ppt pptx mp4 mov webm zip".split())
PREVIEW = set("pdf png jpg jpeg gif webp txt mp4 webm".split())

handler = RotatingFileHandler(os.path.join(DATA, "app.log"), maxBytes=5_000_000, backupCount=3)
handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
app.logger.addHandler(handler)
app.logger.setLevel(logging.INFO)

def db():
    if "db" not in g:
        g.db = sqlite3.connect(os.path.join(DATA, "app.db"))
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db

@app.teardown_appcontext
def close(_):
    if "db" in g: g.db.close()

with sqlite3.connect(os.path.join(DATA, "app.db")) as c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, email TEXT UNIQUE, password TEXT);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, key TEXT, size INTEGER, uploaded REAL);
    CREATE TABLE IF NOT EXISTS shares(token TEXT PRIMARY KEY, file_id INTEGER REFERENCES files(id) ON DELETE CASCADE,
      email TEXT, access TEXT, expires REAL);
    """)

def query(sql, *args): return db().execute(sql, args).fetchall()
def run(sql, *args):
    with db(): db().execute(sql, args)

def ext(name): return name.rsplit(".", 1)[-1].lower() if "." in name else ""

@app.template_filter()
def size(n):
    for unit in ("B", "KB", "MB"):
        if n < 1024: return f"{n:.0f} {unit}" if unit != "MB" else f"{n:.1f} MB"
        n /= 1024
    return f"{n:.1f} GB"

@app.template_filter()
def date(ts): return datetime.fromtimestamp(ts).strftime("%b %d, %Y")

@app.before_request
def csrf():
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and request.form.get("csrf") != session["csrf"]:
        abort(400)

def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        rows = query("SELECT * FROM users WHERE id=?", session.get("uid"))
        if not rows: return redirect(url_for("login"))
        g.user = rows[0]
        return view(*a, **kw)
    return wrapped

def own_file(fid):
    rows = query("SELECT * FROM files WHERE id=? AND user_id=?", fid, g.user["id"])
    return rows[0] if rows else abort(404)

def send(f, inline=False):
    inline = inline and ext(f["name"]) in PREVIEW
    if s3:
        disposition = "inline" if inline else f'attachment; filename="{f["name"]}"'
        return redirect(s3.generate_presigned_url("get_object", ExpiresIn=60, Params={
            "Bucket": BUCKET, "Key": f["key"], "ResponseContentDisposition": disposition}))
    path = os.path.join(DATA, f["key"])
    if not os.path.isfile(path):
        abort(404)
    return send_file(path, download_name=f["name"], as_attachment=not inline)

@app.route("/")
@login_required
def dashboard():
    uid = g.user["id"]
    total, used = query("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files WHERE user_id=?", uid)[0]
    shared = query("SELECT COUNT(*) FROM shares s JOIN files f ON f.id=s.file_id WHERE user_id=? AND expires>?", uid, time.time())[0][0]
    return render_template("dashboard.html", total=total, used=used, shared=shared)

@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        name, email = request.form["name"].strip(), request.form["email"].strip().lower()
        pw = request.form["password"]
        if not name or "@" not in email or len(pw) < 8 or pw != request.form["confirm"]:
            flash("Enter your name, a valid email and matching passwords of 8+ characters.")
        else:
            try:
                run("INSERT INTO users(name,email,password) VALUES(?,?,?)", name, email, generate_password_hash(pw))
                flash("Account created. Log in to continue.")
                return redirect(url_for("login"))
            except sqlite3.IntegrityError:
                flash("That email is already registered.")
    return render_template("auth.html", signup=True)

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        rows = query("SELECT * FROM users WHERE email=?", request.form["email"].strip().lower())
        if rows and check_password_hash(rows[0]["password"], request.form["password"]):
            session.clear()
            session["uid"] = rows[0]["id"]
            session.permanent = "remember" in request.form
            return redirect(url_for("dashboard"))
        app.logger.warning("Failed login from %s", request.remote_addr)
        flash("Email or password is incorrect.")
    return render_template("auth.html", signup=False)

@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/upload", methods=["GET", "POST"])
@login_required
def upload():
    if request.method == "POST":
        count = 0
        for item in request.files.getlist("files"):
            name = secure_filename(item.filename or "")
            if ext(name) not in ALLOWED:
                flash(f"Skipped {item.filename or 'empty selection'}: unsupported type.")
                continue
            data = item.read()
            key = f"uploads/{uuid.uuid4().hex}.{ext(name)}"
            try:
                if s3:
                    s3.put_object(Bucket=BUCKET, Key=key, Body=data, ServerSideEncryption="AES256",
                                  ContentType=mimetypes.guess_type(name)[0] or "application/octet-stream")
                else:
                    with open(os.path.join(DATA, key), "wb") as out: out.write(data)
            except Exception:
                app.logger.exception("ERROR upload failed")
                flash(f"Could not upload {name}. Try again.")
                continue
            run("INSERT INTO files(user_id,name,key,size,uploaded) VALUES(?,?,?,?,?)",
                g.user["id"], name, key, len(data), time.time())
            app.logger.info("Uploaded %s (%d bytes)", key, len(data))
            count += 1
        if count:
            flash(f"Uploaded {count} file(s).")
            return redirect(url_for("files"))
    return render_template("upload.html")

@app.route("/files")
@login_required
def files():
    q = request.args.get("q", "")
    rows = query("SELECT * FROM files WHERE user_id=? AND instr(lower(name), lower(?))>0 ORDER BY uploaded DESC",
                 g.user["id"], q) if q else query("SELECT * FROM files WHERE user_id=? ORDER BY uploaded DESC", g.user["id"])
    return render_template("files.html", files=rows, q=q, ext=ext, link=session.pop("link", None))

@app.route("/download/<int:fid>")
@login_required
def download(fid): return send(own_file(fid))

@app.post("/delete/<int:fid>")
@login_required
def delete(fid):
    f = own_file(fid)
    if s3: s3.delete_object(Bucket=BUCKET, Key=f["key"])
    else:
        path = os.path.join(DATA, f["key"])
        if os.path.exists(path): os.remove(path)
    run("DELETE FROM files WHERE id=?", fid)
    app.logger.info("Deleted %s", f["key"])
    flash("File deleted.")
    return redirect(url_for("files"))

@app.post("/share/<int:fid>")
@login_required
def share(fid):
    own_file(fid)
    token = secrets.token_urlsafe(16)
    access = "view" if request.form.get("access") == "view" else "download"
    run("INSERT INTO shares VALUES(?,?,?,?,?)", token, fid, request.form.get("email", "").strip(),
        access, (datetime.now() + timedelta(days=7)).timestamp())
    session["link"] = url_for("shared_link", token=token, _external=True)
    return redirect(url_for("files"))

@app.route("/share/<token>")
def shared_link(token):
    rows = query("SELECT f.*, s.access FROM shares s JOIN files f ON f.id=s.file_id WHERE token=? AND expires>?", token, time.time())
    if not rows: abort(404)
    return send(rows[0], inline=rows[0]["access"] == "view")

@app.route("/shared")
@login_required
def shared():
    rows = query("SELECT s.*, f.name FROM shares s JOIN files f ON f.id=s.file_id WHERE f.user_id=? AND expires>? ORDER BY expires DESC", g.user["id"], time.time())
    return render_template("shared.html", shares=rows)

@app.post("/revoke/<token>")
@login_required
def revoke(token):
    run("DELETE FROM shares WHERE token=? AND file_id IN (SELECT id FROM files WHERE user_id=?)", token, g.user["id"])
    flash("Access revoked.")
    return redirect(url_for("shared"))

@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    if request.method == "POST":
        f, uid = request.form, g.user["id"]
        if f.get("action") == "profile":
            try:
                name = f.get("name", "").strip()
                email = f.get("email", "").strip().lower()
                if not name or "@" not in email: flash("Enter a name and a valid email.")
                else:
                    run("UPDATE users SET name=?, email=? WHERE id=?", name, email, uid)
                    flash("Profile updated.")
            except sqlite3.IntegrityError: flash("That email is already registered.")
        elif check_password_hash(g.user["password"], f.get("current", "")) and len(f.get("new", "")) >= 8:
            run("UPDATE users SET password=? WHERE id=?", generate_password_hash(f["new"]), uid)
            flash("Password changed.")
        else: flash("Check your current password. The new one needs 8+ characters.")
        return redirect(url_for("settings"))
    used = query("SELECT COALESCE(SUM(size),0) FROM files WHERE user_id=?", g.user["id"])[0][0]
    return render_template("settings.html", used=used)

@app.route("/health")
def health(): return {"status": "ok"}

@app.errorhandler(404)
def missing(_): return render_template("404.html"), 404

@app.errorhandler(413)
def too_large(_):
    flash("The upload is too large. Maximum size is 100 MB.")
    return redirect(url_for("upload"))

if __name__ == "__main__":
    app.run(debug=os.getenv("DEBUG") == "1")
