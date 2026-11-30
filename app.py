import os
import sqlite3
import secrets
import time
from flask import Flask, abort, g, render_template, session, redirect, url_for, request, flash
from dotenv import load_dotenv
from werkzeug.security import check_password_hash, generate_password_hash

load_dotenv()

app = Flask(__name__)
DATABASE = "SecureProgramming.db"
app.secret_key = os.environ.get("SECRET_KEY")
if not (app.secret_key or "").strip():
    raise RuntimeError("Set SECRET_KEY in the environment or the project .env file before starting the gallery.")
app.debug = False


@app.after_request
def add_no_cache(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


def get_db():
    db = getattr(g, "_database", None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE)
    return db


@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, "_database", None)
    if db is not None:
        db.close()


def write_audit(db, action, outcome="success", person_id="None"):
    db.execute(
        """INSERT INTO audit_logs (user_id, action, outcome, ip_address, person_id)
           VALUES (?, ?, ?, ?, ?)""",
        (session.get("ID", 0), action, outcome, request.remote_addr, person_id),
    )


def log_activity(action, outcome="success", person_id="None"):
    db = get_db()
    with db:
        write_audit(db, action, outcome, person_id)


def visit_database():
    db = get_db()
    # Existing gallery databases gain this table without rebuilding rooms or audit logs.
    db.execute("""CREATE TABLE IF NOT EXISTS gallery_visits (
        user_id INTEGER PRIMARY KEY,
        room_id INTEGER,
        browser_id TEXT NOT NULL,
        visit_token TEXT NOT NULL
    )""")
    return db


def close_visit(db, room_id):
    """The caller holds the write transaction and has verified the visit."""
    db.execute("DELETE FROM gallery_visits WHERE user_id = ?", (session["ID"],))
    if room_id is None:
        write_audit(db, "leaveLogPage")
    else:
        db.execute(
            "UPDATE rooms SET current_capacity = MAX(0, current_capacity - 1) WHERE room_id = ?",
            (room_id,),
        )
        write_audit(db, f"leaveRoom{room_id}")


def open_visit(db, room_id):
    """Record one active location per account. A refresh gets a fresh exit token."""
    user_id = session["ID"]
    browser_id = session.get("visit_browser")
    if not browser_id:
        browser_id = session["visit_browser"] = secrets.token_urlsafe(24)
    token = secrets.token_urlsafe(32)
    previous = db.execute(
        "SELECT room_id FROM gallery_visits WHERE user_id = ?", (user_id,)
    ).fetchone()
    if previous is None or previous[0] != room_id:
        if previous is not None:
            close_visit(db, previous[0])
        if room_id is None:
            write_audit(db, "EnterLog")
        else:
            added = db.execute(
                """UPDATE rooms SET current_capacity = current_capacity + 1
                   WHERE room_id = ? AND current_capacity < max_capacity""", (room_id,)
            )
            if not added.rowcount:
                abort(409, description="This room is full.")
            write_audit(db, f"EnterRoom{room_id}")
    db.execute(
        """INSERT INTO gallery_visits (user_id, room_id, browser_id, visit_token)
           VALUES (?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET
           room_id = excluded.room_id, browser_id = excluded.browser_id,
           visit_token = excluded.visit_token""",
        (user_id, room_id, browser_id, token),
    )
    return token


def leave_current_page():
    """Normal navigation and logout also clean up when a browser misses pagehide."""
    if "ID" not in session or "visit_browser" not in session:
        return
    db = visit_database()
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT room_id FROM gallery_visits WHERE user_id = ? AND browser_id = ?",
            (session["ID"], session["visit_browser"]),
        ).fetchone()
        if row is not None:
            close_visit(db, row[0])


@app.post("/logPageExit", defaults={"room_id": 1}, endpoint="logPageExit")
@app.post("/logPageExit2", defaults={"room_id": 2}, endpoint="logPageExit2")
@app.post("/logPageExit3", defaults={"room_id": 3}, endpoint="logPageExit3")
@app.post("/logPageExit4", defaults={"room_id": None}, endpoint="logPageExit4")
def leave_visited_page(room_id):
    if "ID" not in session:
        abort(401)
    token = request.form.get("visit_token")
    if token and "visit_browser" in session:
        db = visit_database()
        with db:
            db.execute("BEGIN IMMEDIATE")
            visit = db.execute(
                """SELECT 1 FROM gallery_visits WHERE user_id = ? AND room_id IS ?
                   AND browser_id = ? AND visit_token = ?""",
                (session["ID"], room_id, session["visit_browser"], token),
            ).fetchone()
            if visit:
                close_visit(db, room_id)
    return "", 204


@app.route("/")
def base():

    log_activity("webpageLoad", outcome="success")

    # Check if user is logged in
    if "ID" in session:
        role = session.get("role")
        if role == "guest":
            return redirect(url_for("guest"))
        elif role == "employee":
            return redirect(url_for("employee"))
        elif role == "admin":
            return redirect(url_for("admin"))
        else:
            return redirect(url_for("unsignedIn"))

    else:
        return redirect(url_for("unsignedIn"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html", lockout_remaining=0)

    username = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    if not password:
        return "Password Empty", 400
    now = time.time()

    db = get_db()
    cursor = db.cursor()

    cursor.execute(
        """
        SELECT ID, username, password, name, role,
               failedLogInAttempt, lockoutUntil
        FROM user
        WHERE username = ?
        """,
        (username,),
    )

    user = cursor.fetchone()

    # unknown username
    if not user:
        cursor.close()
        log_activity("loginFailed", outcome="failed")
        flash("Invalid credentials.")
        return redirect(url_for("login"))

    user_id = user[0]
    stored_username = user[1]
    stored_password = user[2]
    name = user[3]
    role = user[4]
    failed_attempts = user[5] or 0
    lockout_until = user[6] or 0

    # check server-side lockout
    if lockout_until > now:
        remaining = int(lockout_until - now) + 1
        cursor.close()
        flash(f"This account is locked. Please wait {remaining} seconds.")
        return redirect(url_for("login"))

    # if the lockout expired, reset the account's counters.
    if lockout_until:
        failed_attempts = 0
        lockout_until = 0

        cursor.execute(
            """
            UPDATE user
            SET failedLogInAttempt = 0,
                lockoutUntil = 0
            WHERE ID = ?
            """,
            (user_id,),
        )
        db.commit()

    if check_password_hash(stored_password, password):
        # successful login - reset failed attempts and lockout.
        cursor.execute(
            """
            UPDATE user
            SET failedLogInAttempt = 0,
                lockoutUntil = 0
            WHERE ID = ?
            """,
            (user_id,),
        )
        db.commit()
        cursor.close()

        leave_current_page()
        session["visit_browser"] = secrets.token_urlsafe(24)
        session["ID"] = user_id
        session["username"] = stored_username
        session["name"] = name
        session["role"] = role

        log_activity("login", outcome="success")

        if role == "guest":
            return redirect(url_for("guest"))
        elif role == "employee":
            return redirect(url_for("employee"))
        elif role == "admin":
            return redirect(url_for("admin"))
        else:
            log_activity("unrecognizedRoleLogin", outcome="failed")
            return "Role not recognized."

    # incorrect password: increment this account's failed attempts.
    failed_attempts += 1

    if failed_attempts >= 5:
        lockout_until = now + 300  # 5 minutes
        message = "Too many failed login attempts. Please wait 5 minutes."
    else:
        lockout_until = 0
        message = f"Invalid credentials. {5 - failed_attempts} attempts left."

    cursor.execute(
        """
        UPDATE user
        SET failedLogInAttempt = ?,
            lockoutUntil = ?
        WHERE ID = ?
        """,
        (failed_attempts, lockout_until, user_id),
    )
    db.commit()
    cursor.close()

    log_activity("loginFailed", outcome="failed")
    flash(message)
    return redirect(url_for("login"))


@app.route("/admin")
def admin():
    if "ID" not in session:
        log_activity("accessFailed", outcome="failed")
        return redirect(url_for("login"))
    
    db = get_db()

    # Only current administrators can view logs
    admin = db.execute(
        "SELECT role FROM user WHERE ID = ?", (session["ID"],)
    ).fetchone()

    if not admin or admin[0] != "admin":
        log_activity("accessFailed", outcome="failed")
        return "Access denied", 403

    leave_current_page()
    cursor = db.cursor()
    cursor.execute("select sum(current_capacity) from rooms")
    total_capacity = cursor.fetchone()[0]

    log_activity("loadAdminPage")

    return render_template("admin/dashboard.html", name="Admin", gallery_capacity=total_capacity)


@app.route("/employee")
def employee():
    if "ID" not in session:
        log_activity("accessFailed", outcome="failed")
        return redirect(url_for("login"))

    if session.get("role") != "employee":
        log_activity("accessFailed", outcome="failed")
        return "Access denied. You do not have permission to access this page."

    user_id = session["ID"]

    leave_current_page()
    log_activity("loadEmployeePage")

    db = get_db()
    cursor = db.cursor()
    cursor.execute("select name from user where ID = ?", (user_id,))
    result = cursor.fetchone()

    cursor.execute("select sum(current_capacity) from rooms")
    total_capacity = cursor.fetchone()[0]

    cursor.close()

    name = result[0]
    return render_template("employee/dashboard.html", name=name, gallery_capacity=total_capacity)


@app.route("/guest")
def guest():
    if "ID" not in session:
        log_activity("accessFailed", outcome="failed")
        return redirect(url_for("login"))

    if session.get("role") != "guest":
        log_activity("accessFailed", outcome="failed")
        return "Access denied. You do not have permission to access this page."

    user_id = session["ID"]

    leave_current_page()
    log_activity("loadGuestPage")

    db = get_db()
    cursor = db.cursor()
    cursor.execute("select name from user where ID = ?", (user_id,))
    result = cursor.fetchone()

    cursor.execute("select sum(current_capacity) from rooms")
    total_capacity = cursor.fetchone()[0]

    cursor.close()

    name = result[0]
    return render_template("guest/dashboard.html", name=name, gallery_capacity=total_capacity)


@app.route("/unsignedIn")
def unsignedIn():

    log_activity("WebpageAccessed-NotLoggedIn", outcome="success")

    db = get_db()
    cursor = db.cursor()
    cursor.execute("select sum(current_capacity) from rooms")
    total_capacity = cursor.fetchone()[0]
    cursor.close()

    return render_template("unsignedIn/dashboard.html", gallery_capacity=total_capacity)


@app.route("/createAccount", methods=["GET", "POST"])
def createAccount():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        name = request.form.get("name", "").strip()
        password = request.form.get("password", "")
        confirmPassword = request.form.get("confirmPassword", "")

        if not username or not name or not password:
            flash("Please fill in all fields.")
            return redirect(url_for("createAccount"))

        if password != confirmPassword:
            flash("Passwords do not match.")
            return redirect(url_for("createAccount"))

        if len(password) < 8:
            flash("Password must be at least 8 characters.")
            return redirect(url_for("createAccount"))

        db = get_db()
        cursor = db.cursor()

        try:
            cursor.execute("SELECT ID FROM user WHERE username = ?", (username,))

            if cursor.fetchone():
                flash("An account with this username already exists.")
                return redirect(url_for("createAccount"))

            hashed_password = generate_password_hash(password)

            cursor.execute(
                """
            INSERT INTO user (username, password, name, role)
            VALUES (?, ?, ?, ?)
            """,
                (username, hashed_password, name, "guest"),
            )

            db.commit()

            flash("Account created successfully! You can now sign in.")
            log_activity("loginCreated", outcome="success")
            return redirect(url_for("login"))

        finally:
            cursor.close()

    return render_template("createAccount.html")


@app.get("/room1", defaults={"room_id": 1}, endpoint="room1")
@app.get("/room2", defaults={"room_id": 2}, endpoint="room2")
@app.get("/room3", defaults={"room_id": 3}, endpoint="room3")
def view_room(room_id):
    if "ID" not in session:
        log_activity("accessFailed", outcome="failed")
        return redirect(url_for("login"))

    db = visit_database()
    with db:
        db.execute("BEGIN IMMEDIATE")
        user = db.execute("SELECT name FROM user WHERE ID = ?", (session["ID"],)).fetchone()
        if user is None:
            abort(401)
        if not db.execute("SELECT 1 FROM rooms WHERE room_id = ?", (room_id,)).fetchone():
            abort(404)
        token = open_visit(db, room_id)
        room = db.execute(
            "SELECT room_name, max_capacity, current_capacity, description FROM rooms WHERE room_id = ?",
            (room_id,),
        ).fetchone()

    return render_template(
        f"room{room_id}.html", name=user[0], room_name=room[0], room_Maxcapacity=room[1],
        room_current_capacity=room[2], room_description=room[3], role=session["role"],
        visit_token=token, exit_url=url_for(("logPageExit", "logPageExit2", "logPageExit3")[room_id - 1]),
    )


@app.route("/log")
def log():
    if "ID" not in session:
        log_activity("accessFailed", outcome="failed")
        return redirect(url_for("login"))

    db = visit_database()
    with db:
        db.execute("BEGIN IMMEDIATE")
        admin = db.execute("SELECT role FROM user WHERE ID = ?", (session["ID"],)).fetchone()
        if not admin or admin[0] != "admin":
            write_audit(db, "accessFailed", outcome="failed")
            return "Access denied", 403
        token = open_visit(db, None)
        logs = db.execute("SELECT * FROM audit_logs").fetchall()
    return render_template("log.html", logs=logs, visit_token=token, exit_url=url_for("logPageExit4"))


@app.route("/manageUsers", methods=["GET", "POST"])
def manage_users():
    if "ID" not in session:
        log_activity("accessFailed", outcome="failed")
        return redirect(url_for("login"))

    db = get_db()

    # Only current administrators can manage users
    admin = db.execute(
        "SELECT role FROM user WHERE ID = ?", (session["ID"],)
    ).fetchone()

    if not admin or admin[0] != "admin":
        log_activity("accessFailed", outcome="failed")
        return "Access denied", 403

    # Protect role changes from forged requests
    if "role_csrf_token" not in session:
        session["role_csrf_token"] = secrets.token_urlsafe(32)

    if request.method == "POST":
        token = request.form.get("csrf_token", "")

        if not secrets.compare_digest(token, session["role_csrf_token"]):
            return "Invalid request", 400

        user_id = request.form.get("user_id", type=int)
        new_role = request.form.get("role", "")

        if user_id is None or new_role not in ("guest", "employee", "admin"):
            flash("Invalid user or role.")
            return redirect(url_for("manage_users"))

        if user_id == int(session["ID"]):
            flash("You cannot change your own role.")
            return redirect(url_for("manage_users"))

        result = db.execute(
            "UPDATE user SET role = ? WHERE ID = ?", (new_role, user_id)
        )
        db.commit()

        if result.rowcount:
            log_activity(f"ChangedRoleOfUser{user_id}To{new_role}")
            flash("User role updated successfully!")
        else:
            flash("User not found.")

        return redirect(url_for("manage_users"))

    users = db.execute(
        "SELECT ID, username, name, role FROM user ORDER BY username"
    ).fetchall()

    return render_template(
        "admin/manage_users.html",
        users=users,
        csrf_token=session["role_csrf_token"],
        current_user_id=session["ID"],
    )


@app.route("/logout")
def logout():
    leave_current_page()
    log_activity("logout", outcome="success")
    session.clear()
    return redirect(url_for("login"))


if __name__ == "__main__":
    app.run(debug=False, ssl_context="adhoc")
