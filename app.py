"""Student Registry: a small Flask/SQLite application for the AWS Learner Lab."""

import hmac
import os
import re
import secrets
import sqlite3
from pathlib import Path

import click
from flask import (
    Flask, abort, current_app, flash, g, redirect, render_template,
    request, session, url_for,
)

DEPARTMENTS = (
    "Computer Science", "Artificial Intelligence", "Information Systems",
    "Cybersecurity", "Business Informatics",
)
YEARS = (1, 2, 3, 4)
STATUSES = ("Active", "Graduated", "On Leave")
STUDENT_NUMBER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{2,19}$")
EMAIL_RE = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY,
    student_number TEXT NOT NULL COLLATE NOCASE UNIQUE,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL,
    department TEXT NOT NULL,
    year INTEGER NOT NULL CHECK (year BETWEEN 1 AND 4),
    status TEXT NOT NULL CHECK (status IN ('Active', 'Graduated', 'On Leave')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_students_department ON students(department);
"""

DEMO_STUDENTS = (
    ("DEMO-001", "Demo Student One", "student1@example.invalid", "Computer Science", 1, "Active"),
    ("DEMO-002", "Demo Student Two", "student2@example.invalid", "Artificial Intelligence", 3, "Active"),
    ("DEMO-003", "Demo Student Three", "student3@example.invalid", "Information Systems", 4, "Graduated"),
)


def get_db():
    """Open one SQLite connection per request or CLI operation."""
    if "db" not in g:
        path = current_app.config["DATABASE"]
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(path, timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA busy_timeout=10000")
        g.db.executescript(SCHEMA)
    return g.db


def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def csrf_token():
    """Return a random session-bound token for POST forms."""
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_urlsafe(32)
    return session["_csrf_token"]


def read_student_form():
    """Clean and validate user input; return normalized values and errors."""
    student_number = request.form.get("student_number", "").strip().upper()
    full_name = " ".join(request.form.get("full_name", "").split())
    email = request.form.get("email", "").strip().lower()
    department = request.form.get("department", "")
    year_text = request.form.get("year", "")
    status = request.form.get("status", "")

    errors = []
    if not STUDENT_NUMBER_RE.fullmatch(student_number):
        errors.append("Student number must be 3–20 letters, digits or hyphens.")
    if not 2 <= len(full_name) <= 100:
        errors.append("Full name must contain 2–100 characters.")
    if len(email) > 254 or not EMAIL_RE.fullmatch(email):
        errors.append("Enter a valid email address.")
    if department not in DEPARTMENTS:
        errors.append("Choose a valid department.")
    if year_text not in tuple(map(str, YEARS)):
        errors.append("Choose a valid academic year.")
    if status not in STATUSES:
        errors.append("Choose a valid enrollment status.")

    values = (
        student_number, full_name, email, department,
        int(year_text) if year_text in tuple(map(str, YEARS)) else None, status,
    )
    return values, errors


def fetch_student(id):
    student = get_db().execute(
        "SELECT * FROM students WHERE id = ?", (id,)
    ).fetchone()
    if student is None:
        abort(404)
    return student


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        DATABASE=os.environ.get("STUDENT_DB", "/data/students.db"),
        SECRET_KEY=os.environ.get("STUDENT_SECRET_KEY") or secrets.token_hex(32),
        MAX_CONTENT_LENGTH=65536,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if config:
        app.config.update(config)

    app.teardown_appcontext(close_db)
    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def require_csrf():
        if request.method == "POST":
            expected = session.get("_csrf_token")
            provided = request.form.get("csrf_token", "")
            if not expected or not provided.isascii() or not hmac.compare_digest(expected, provided):
                abort(400, description="Invalid form token. Refresh the page and try again.")

    @app.after_request
    def security_headers(response):
        # This is an HTTP-only teaching sandbox, not a production data service.
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    def form_context():
        return {"departments": DEPARTMENTS, "years": YEARS, "statuses": STATUSES}

    def render_index(status_code=200):
        db = get_db()
        q = request.args.get("q", "").strip()[:100]
        department = request.args.get("department", "")
        if department not in DEPARTMENTS:
            department = ""

        conditions, params = [], []
        if q:
            # Literal substring, so percent and underscore aren't wildcard operators.
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            conditions.append("(student_number LIKE ? ESCAPE '\\' OR full_name LIKE ? ESCAPE '\\' OR email LIKE ? ESCAPE '\\')")
            params.extend((like, like, like))
        if department:
            conditions.append("department = ?")
            params.append(department)

        sql = "SELECT * FROM students"
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY id DESC"
        students = db.execute(sql, params).fetchall()
        stats = db.execute("""
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN status = 'Active' THEN 1 ELSE 0 END), 0) AS active,
                   COALESCE(SUM(CASE WHEN status = 'Graduated' THEN 1 ELSE 0 END), 0) AS graduated
            FROM students
        """).fetchone()
        return render_template(
            "index.html", students=students, stats=stats, q=q,
            department=department, **form_context()
        ), status_code

    @app.get("/")
    def index():
        return render_index()

    @app.post("/add")
    def add():
        values, errors = read_student_form()
        if errors:
            for message in errors:
                flash(message, "error")
            return render_index(400)
        db = get_db()
        try:
            db.execute("""
                INSERT INTO students (student_number, full_name, email, department, year, status)
                VALUES (?, ?, ?, ?, ?, ?)
            """, values)
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            flash("That student number is already registered.", "error")
            return render_index(409)
        flash("Student registered successfully.", "success")
        return redirect(url_for("index"), code=303)

    @app.route("/edit/<int:id>", methods=["GET", "POST"])
    def edit(id):
        student = fetch_student(id)
        if request.method == "GET":
            return render_template("edit.html", student=student, **form_context())

        values, errors = read_student_form()
        if errors:
            for message in errors:
                flash(message, "error")
            return render_template("edit.html", student=student, **form_context()), 400
        db = get_db()
        try:
            cursor = db.execute("""
                UPDATE students
                SET student_number = ?, full_name = ?, email = ?, department = ?, year = ?, status = ?
                WHERE id = ?
            """, (*values, id))
            if cursor.rowcount == 0:
                abort(404)
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            flash("That student number is already registered.", "error")
            return render_template("edit.html", student=student, **form_context()), 409
        flash("Student details updated.", "success")
        return redirect(url_for("index"), code=303)

    @app.post("/delete/<int:id>")
    def delete(id):
        db = get_db()
        cursor = db.execute("DELETE FROM students WHERE id = ?", (id,))
        if cursor.rowcount == 0:
            abort(404)
        db.commit()
        flash("Student removed.", "success")
        return redirect(url_for("index"), code=303)

    @app.get("/health")
    def health():
        get_db().execute("SELECT 1").fetchone()
        return {"status": "ok", "database": "reachable"}

    @app.cli.command("seed-demo")
    def seed_demo():
        """Insert three clearly fictitious records; do nothing for existing demo IDs."""
        db = get_db()
        before = db.total_changes
        db.executemany("""
            INSERT OR IGNORE INTO students
            (student_number, full_name, email, department, year, status)
            VALUES (?, ?, ?, ?, ?, ?)
        """, DEMO_STUDENTS)
        db.commit()
        click.echo(f"Inserted {db.total_changes - before} demonstration records.")

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "80")), debug=False)
