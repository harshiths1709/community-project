import os
import sqlite3
import time
import uuid
from datetime import datetime
from flask import (Flask, render_template, request, redirect, session, flash,
                   send_from_directory)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)

# Needed by Flask to keep the login session safe. Change it to any random text.
app.secret_key = "change-this-to-any-random-text"

# Biggest photo allowed (16 MB)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024

# Database and photos are saved next to app.py
BASE_FOLDER = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(BASE_FOLDER, "waste.db")
UPLOAD_FOLDER = os.path.join(BASE_FOLDER, "uploads")
ALLOWED_PHOTOS = [".jpg", ".jpeg", ".png", ".gif", ".webp"]

# Default admin account (created automatically the first time the app runs)
ADMIN_NAME = "Administrator"
ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "admin123"

# ---------- Dustbin list ----------

BINS = [
    ("DB1", "Main Gate",   True,  None),
    ("DB2", "Canteen",     False, 20),
    ("DB3", "Library",     False, 40),
    ("DB4", "Hostel",      False, 60),
    ("DB5", "Playground",  False, 80),
]

OFFLINE_AFTER_SECONDS = 120  # real bin is "Offline" if Arduino sent nothing for this long

# Problems a user can choose from when reporting a dustbin
REPORT_PROBLEMS = ["Overflowing", "Bad smell", "Damaged dustbin", "Other"]


# ---------- Database ----------
def get_db():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row   # lets us use row["username"]
    return conn


def add_column_if_missing(conn, table, column, definition):
    # lets an older waste.db get the new columns without deleting it
    columns = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db():
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    conn = get_db()

    # users table (role: user, admin or cleaner)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            username  TEXT NOT NULL UNIQUE,
            password  TEXT NOT NULL,
            role      TEXT NOT NULL
        )
    """)

    # dustbins table (level is the fill percentage, updated is the time in seconds)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bins (
            bin_id   TEXT PRIMARY KEY,
            location TEXT NOT NULL,
            level    INTEGER,
            updated  INTEGER NOT NULL DEFAULT 0
        )
    """)

    # reports from users
    # status: Pending, Rejected, Forwarded to cleaner, Cleaned (older reports may also say Accepted)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS reports (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            bin_id      TEXT NOT NULL,
            problem     TEXT NOT NULL,
            details     TEXT,
            user_id     INTEGER NOT NULL,
            status      TEXT NOT NULL DEFAULT 'Pending',
            created     INTEGER NOT NULL,
            updated     INTEGER NOT NULL,
            cleaner_id  INTEGER,
            clean_photo TEXT,
            clean_note  TEXT,
            cleaned     INTEGER
        )
    """)
    # for an older waste.db that does not have the cleaner columns yet
    add_column_if_missing(conn, "reports", "cleaner_id", "INTEGER")
    add_column_if_missing(conn, "reports", "clean_photo", "TEXT")
    add_column_if_missing(conn, "reports", "clean_note", "TEXT")
    add_column_if_missing(conn, "reports", "cleaned", "INTEGER")

    # cleaning updates sent by cleaners on their own (status: Submitted or Verified)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cleanings (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            bin_id     TEXT NOT NULL,
            cleaner_id INTEGER NOT NULL,
            photo      TEXT NOT NULL,
            note       TEXT,
            status     TEXT NOT NULL DEFAULT 'Submitted',
            created    INTEGER NOT NULL
        )
    """)

    # set up the bins from the BINS list above
    now = int(time.time())
    for bin_id, location, is_real, demo_level in BINS:
        conn.execute(
            "INSERT OR IGNORE INTO bins (bin_id, location, level, updated) VALUES (?, ?, NULL, 0)",
            (bin_id, location)
        )
        if is_real:
            # forget any old test value, the Arduino will send a fresh one
            conn.execute(
                "UPDATE bins SET location = ?, level = NULL, updated = 0 WHERE bin_id = ?",
                (location, bin_id)
            )
        else:
            # dummy bin: fixed value from the list above
            conn.execute(
                "UPDATE bins SET location = ?, level = ?, updated = ? WHERE bin_id = ?",
                (location, demo_level, now, bin_id)
            )

    # create the admin if there is none
    admin = conn.execute("SELECT id FROM users WHERE role = 'admin'").fetchone()
    if admin is None:
        conn.execute(
            "INSERT INTO users (full_name, username, password, role) VALUES (?, ?, ?, ?)",
            (ADMIN_NAME, ADMIN_USERNAME, generate_password_hash(ADMIN_PASSWORD), "admin")
        )

    conn.commit()
    conn.close()


# ---------- Helper functions ----------
def format_time(seconds):
    if not seconds:
        return "-"
    return datetime.fromtimestamp(seconds).strftime("%d %b %Y, %I:%M:%S %p")


def get_status(level):
    if level < 40:
        return "Low"
    if level < 80:
        return "Medium"
    return "Full"


def get_all_bins():
    # returns a list of dustbins with level and status, ready to show on a page
    conn = get_db()
    rows = conn.execute("SELECT * FROM bins ORDER BY bin_id").fetchall()
    conn.close()

    real_ids = [b[0] for b in BINS if b[2]]
    now = int(time.time())
    result = []

    for row in rows:
        is_real = row["bin_id"] in real_ids
        level = row["level"]

        if is_real:
            if level is None:
                status = "No data yet"
            elif now - row["updated"] > OFFLINE_AFTER_SECONDS:
                status = "Offline"
                level = None          # old value is not shown, only "--"
            else:
                status = get_status(level)
        else:
            status = get_status(level)

        result.append({
            "id": row["bin_id"],
            "location": row["location"],
            "level": level,
            "status": status,
            "last_update": format_time(row["updated"]),
            "is_real": is_real,
        })

    return result


def get_reports(user_id=None, cleaner_id=None):
    # user_id given: only that user's reports. cleaner_id given: only that cleaner's tasks.
    # nothing given: all reports (for admin)
    sql = """
        SELECT r.*, b.location, u.full_name AS reporter, c.full_name AS cleaner
        FROM reports r
        JOIN bins b  ON r.bin_id  = b.bin_id
        JOIN users u ON r.user_id = u.id
        LEFT JOIN users c ON r.cleaner_id = c.id
    """
    params = ()
    if user_id is not None:
        sql += " WHERE r.user_id = ?"
        params = (user_id,)
    elif cleaner_id is not None:
        sql += " WHERE r.cleaner_id = ?"
        params = (cleaner_id,)
    sql += " ORDER BY r.id DESC"

    conn = get_db()
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    reports = []
    for row in rows:
        report = dict(row)
        report["time"] = format_time(row["created"])
        report["cleaned_time"] = format_time(row["cleaned"])
        reports.append(report)
    return reports


def get_cleanings(cleaner_id=None):
    # cleaning updates sent by cleaners (all of them, or only one cleaner's)
    sql = """
        SELECT k.*, b.location, u.full_name AS cleaner
        FROM cleanings k
        JOIN bins b  ON k.bin_id = b.bin_id
        JOIN users u ON k.cleaner_id = u.id
    """
    params = ()
    if cleaner_id is not None:
        sql += " WHERE k.cleaner_id = ?"
        params = (cleaner_id,)
    sql += " ORDER BY k.id DESC"

    conn = get_db()
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    cleanings = []
    for row in rows:
        item = dict(row)
        item["time"] = format_time(row["created"])
        cleanings.append(item)
    return cleanings


def get_cleaners():
    conn = get_db()
    rows = conn.execute("""
        SELECT u.id, u.full_name, u.username,
               (SELECT COUNT(*) FROM reports r
                WHERE r.cleaner_id = u.id AND r.status = 'Forwarded to cleaner') AS open_tasks
        FROM users u
        WHERE u.role = 'cleaner'
        ORDER BY u.full_name
    """).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def save_photo(file):
    # saves an uploaded photo in the uploads folder and returns its new file name
    # returns None if there is no photo or it is not an image
    if file is None or file.filename == "":
        return None
    extension = os.path.splitext(file.filename)[1].lower()
    if extension not in ALLOWED_PHOTOS:
        return None
    name = uuid.uuid4().hex + extension
    file.save(os.path.join(UPLOAD_FOLDER, name))
    return name


# This sends the small numbers shown in the menu (pending reports etc.) to every page
@app.context_processor
def add_menu_counts():
    role = session.get("role")
    if role == "admin":
        conn = get_db()
        pending = conn.execute("SELECT COUNT(*) FROM reports WHERE status = 'Pending'").fetchone()[0]
        submitted = conn.execute("SELECT COUNT(*) FROM cleanings WHERE status = 'Submitted'").fetchone()[0]
        conn.close()
        return {"pending_count": pending, "submitted_count": submitted}
    if role == "cleaner":
        conn = get_db()
        tasks = conn.execute(
            "SELECT COUNT(*) FROM reports WHERE cleaner_id = ? AND status = 'Forwarded to cleaner'",
            (session["user_id"],)
        ).fetchone()[0]
        conn.close()
        return {"task_count": tasks}
    return {}


@app.errorhandler(413)
def photo_too_large(error):
    flash("The photo is too large. The limit is 16 MB.", "error")
    return redirect(request.referrer or "/")


# ---------- Arduino sends data here ----------
# Example:  http://<laptop-ip>:5000/update?id=DB1&level=30
@app.route("/update", methods=["GET", "POST"])
def update_bin():
    bin_id = request.values.get("id", "").strip().upper()
    level_text = request.values.get("level", "").strip()

    real_ids = [b[0] for b in BINS if b[2]]

    if bin_id not in real_ids:
        return "Unknown bin id", 400

    if not level_text.isdigit():
        return "Level must be a whole number", 400

    level = int(level_text)
    if level > 100:
        return "Level must be between 0 and 100", 400

    conn = get_db()
    conn.execute(
        "UPDATE bins SET level = ?, updated = ? WHERE bin_id = ?",
        (level, int(time.time()), bin_id)
    )
    conn.commit()
    conn.close()

    return "OK"


# ---------- Photos (only for logged-in people) ----------
@app.route("/photo/<filename>")
def photo(filename):
    if "role" not in session:
        return redirect("/")
    return send_from_directory(UPLOAD_FOLDER, filename)


# ---------- Login page ----------
@app.route("/")
def home():
    # already logged in? send to the right dashboard
    role = session.get("role")
    if role == "admin":
        return redirect("/admin")
    if role == "cleaner":
        return redirect("/cleaner")
    if role == "user":
        return redirect("/user")
    return render_template("index.html")


# ---------- Register (users only) ----------
@app.route("/register", methods=["POST"])
def register():
    full_name = request.form["full_name"].strip()
    username = request.form["username"].strip()
    password = request.form["password"]
    confirm = request.form["confirm_password"]

    # checks
    if password != confirm:
        flash("Passwords do not match.", "error")
        return render_template("index.html", active_tab="register")

    if len(password) < 6:
        flash("Password must be at least 6 characters.", "error")
        return render_template("index.html", active_tab="register")

    conn = get_db()
    exists = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()

    if exists:
        conn.close()
        flash("Username already taken. Try another one.", "error")
        return render_template("index.html", active_tab="register")

    # save the new user (password is saved as a hash, never as plain text)
    conn.execute(
        "INSERT INTO users (full_name, username, password, role) VALUES (?, ?, ?, ?)",
        (full_name, username, generate_password_hash(password), "user")
    )
    conn.commit()
    conn.close()

    flash("Account created. You can login now.", "success")
    return render_template("index.html", active_tab="login")


# ---------- Login (user, admin or cleaner) ----------
@app.route("/login", methods=["POST"])
def login():
    role = request.form["role"]
    username = request.form["username"].strip()
    password = request.form["password"]

    conn = get_db()
    user = conn.execute(
        "SELECT * FROM users WHERE username = ? AND role = ?", (username, role)
    ).fetchone()
    conn.close()

    if user is None or not check_password_hash(user["password"], password):
        flash("Wrong username or password.", "error")
        return render_template("index.html", active_tab="login")

    # login success: remember the person in the session
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["full_name"] = user["full_name"]
    session["role"] = user["role"]

    return redirect("/")


# ---------- User pages ----------
@app.route("/user")
def user_dashboard():
    if session.get("role") != "user":
        return redirect("/")
    return render_template("user_dashboard.html", bins=get_all_bins(), page="bins")


@app.route("/report", methods=["GET", "POST"])
def report():
    if session.get("role") != "user":
        return redirect("/")

    if request.method == "POST":
        bin_id = request.form["bin_id"]
        problem = request.form["problem"]
        details = request.form.get("details", "").strip()[:300]

        valid_bins = [b[0] for b in BINS]
        if bin_id not in valid_bins or problem not in REPORT_PROBLEMS:
            flash("Please choose a valid dustbin and problem.", "error")
            return redirect("/report")

        now = int(time.time())
        conn = get_db()
        conn.execute(
            "INSERT INTO reports (bin_id, problem, details, user_id, status, created, updated) "
            "VALUES (?, ?, ?, ?, 'Pending', ?, ?)",
            (bin_id, problem, details, session["user_id"], now, now)
        )
        conn.commit()
        conn.close()

        flash("Report submitted. The admin will check it soon.", "success")
        return redirect("/report")

    return render_template(
        "report.html",
        bins=get_all_bins(),
        problems=REPORT_PROBLEMS,
        reports=get_reports(user_id=session["user_id"]),
        page="reports"
    )


# ---------- Admin pages ----------
@app.route("/admin")
def admin_dashboard():
    if session.get("role") != "admin":
        return redirect("/")

    bins = get_all_bins()
    full_count = sum(1 for b in bins if b["status"] == "Full")
    return render_template("admin_dashboard.html", bins=bins, full_count=full_count, page="bins")


@app.route("/admin/reports")
def admin_reports():
    if session.get("role") != "admin":
        return redirect("/")
    return render_template(
        "admin_reports.html",
        reports=get_reports(),
        cleaners=get_cleaners(),
        page="reports"
    )


@app.route("/admin/reports/<int:report_id>/<action>", methods=["POST"])
def report_action(report_id, action):
    if session.get("role") != "admin":
        return redirect("/")

    conn = get_db()
    row = conn.execute("SELECT status, cleaner_id FROM reports WHERE id = ?", (report_id,)).fetchone()

    new_status = None
    cleaner = None
    error = "This action is not possible for this report."

    if row is not None:
        if action == "reject" and row["status"] in ("Pending", "Accepted"):
            # the report is not valid (wrong, fake or already solved)
            new_status = "Rejected"

        elif action == "forward" and (
                row["status"] in ("Pending", "Accepted")
                or (row["status"] == "Forwarded to cleaner" and row["cleaner_id"] is None)):
            # the last case is an old report that was forwarded before cleaners existed
            cleaner_id = request.form.get("cleaner_id", "")
            if cleaner_id.isdigit():
                cleaner = conn.execute(
                    "SELECT id, full_name FROM users WHERE id = ? AND role = 'cleaner'",
                    (int(cleaner_id),)
                ).fetchone()
            if cleaner is None:
                error = "Please choose a cleaner. Add one in the Cleaners page if the list is empty."
            else:
                new_status = "Forwarded to cleaner"

    if new_status is None:
        flash(error, "error")
    else:
        now = int(time.time())
        if cleaner is None:
            conn.execute("UPDATE reports SET status = ?, updated = ? WHERE id = ?",
                         (new_status, now, report_id))
            flash(f"Report {report_id} was rejected and marked as invalid.", "success")
        else:
            conn.execute("UPDATE reports SET status = ?, cleaner_id = ?, updated = ? WHERE id = ?",
                         (new_status, cleaner["id"], now, report_id))
            flash(f"Report {report_id} was sent to {cleaner['full_name']}.", "success")
        conn.commit()

    conn.close()
    return redirect("/admin/reports")


@app.route("/admin/cleanings")
def admin_cleanings():
    if session.get("role") != "admin":
        return redirect("/")
    return render_template("admin_cleanings.html", cleanings=get_cleanings(), page="cleanings")


@app.route("/admin/cleanings/<int:cleaning_id>/verify", methods=["POST"])
def verify_cleaning(cleaning_id):
    if session.get("role") != "admin":
        return redirect("/")

    conn = get_db()
    conn.execute(
        "UPDATE cleanings SET status = 'Verified' WHERE id = ? AND status = 'Submitted'",
        (cleaning_id,)
    )
    conn.commit()
    conn.close()

    flash("Cleaning update verified.", "success")
    return redirect("/admin/cleanings")


@app.route("/admin/cleaners", methods=["GET", "POST"])
def admin_cleaners():
    if session.get("role") != "admin":
        return redirect("/")

    if request.method == "POST":
        full_name = request.form["full_name"].strip()
        username = request.form["username"].strip()
        password = request.form["password"]

        conn = get_db()
        exists = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()

        if not full_name or not username:
            flash("Please fill in the name and the username.", "error")
        elif len(password) < 6:
            flash("Password must be at least 6 characters.", "error")
        elif exists:
            flash("This username is already taken. Try another one.", "error")
        else:
            conn.execute(
                "INSERT INTO users (full_name, username, password, role) VALUES (?, ?, ?, ?)",
                (full_name, username, generate_password_hash(password), "cleaner")
            )
            conn.commit()
            flash(f"Cleaner account created. Give the username '{username}' and the password to {full_name}.",
                  "success")
        conn.close()
        return redirect("/admin/cleaners")

    return render_template("admin_cleaners.html", cleaners=get_cleaners(), page="cleaners")


# ---------- Cleaner pages ----------
@app.route("/cleaner")
def cleaner_tasks():
    if session.get("role") != "cleaner":
        return redirect("/")

    tasks = get_reports(cleaner_id=session["user_id"])
    open_tasks = [t for t in tasks if t["status"] == "Forwarded to cleaner"]
    done_tasks = [t for t in tasks if t["status"] == "Cleaned"]
    return render_template("cleaner_tasks.html", open_tasks=open_tasks, done_tasks=done_tasks, page="tasks")


@app.route("/cleaner/tasks/<int:report_id>/done", methods=["POST"])
def task_done(report_id):
    if session.get("role") != "cleaner":
        return redirect("/")

    conn = get_db()
    task = conn.execute(
        "SELECT id FROM reports WHERE id = ? AND cleaner_id = ? AND status = 'Forwarded to cleaner'",
        (report_id, session["user_id"])
    ).fetchone()

    if task is None:
        conn.close()
        flash("This task is not available.", "error")
        return redirect("/cleaner")

    photo_name = save_photo(request.files.get("photo"))
    if photo_name is None:
        conn.close()
        flash("Please choose a photo (jpg, png, gif or webp).", "error")
        return redirect("/cleaner")

    note = request.form.get("note", "").strip()[:300]
    now = int(time.time())
    conn.execute(
        "UPDATE reports SET status = 'Cleaned', clean_photo = ?, clean_note = ?, cleaned = ?, updated = ? "
        "WHERE id = ?",
        (photo_name, note, now, now, report_id)
    )
    conn.commit()
    conn.close()

    flash("Task marked as cleaned. The user and the admin can see your photo.", "success")
    return redirect("/cleaner")


@app.route("/cleaner/dustbins")
def cleaner_dustbins():
    if session.get("role") != "cleaner":
        return redirect("/")
    return render_template("cleaner_dustbins.html", bins=get_all_bins(), page="bins")


@app.route("/cleaner/cleaned", methods=["GET", "POST"])
def cleaner_cleaned():
    if session.get("role") != "cleaner":
        return redirect("/")

    if request.method == "POST":
        bin_id = request.form["bin_id"]
        note = request.form.get("note", "").strip()[:300]

        if bin_id not in [b[0] for b in BINS]:
            flash("Please choose a valid dustbin.", "error")
            return redirect("/cleaner/cleaned")

        photo_name = save_photo(request.files.get("photo"))
        if photo_name is None:
            flash("Please choose a photo (jpg, png, gif or webp).", "error")
            return redirect("/cleaner/cleaned")

        conn = get_db()
        conn.execute(
            "INSERT INTO cleanings (bin_id, cleaner_id, photo, note, status, created) "
            "VALUES (?, ?, ?, ?, 'Submitted', ?)",
            (bin_id, session["user_id"], photo_name, note, int(time.time()))
        )
        conn.commit()
        conn.close()

        flash("Cleaning update sent to the admin.", "success")
        return redirect("/cleaner/cleaned")

    return render_template(
        "cleaner_cleaned.html",
        bins=get_all_bins(),
        cleanings=get_cleanings(cleaner_id=session["user_id"]),
        page="cleaned"
    )


# ---------- Logout ----------
@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


# ---------- Run ----------
if __name__ == "__main__":
    init_db()
    # host 0.0.0.0 lets your phone and the Arduino reach the server on the same WiFi
    app.run(host="0.0.0.0", port=5000, debug=True)