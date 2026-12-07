import csv
import io
import os
import sqlite3
from datetime import date, datetime
from functools import wraps
from flask import Flask, Response, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "spendwise-dev-secret-2026")
DATABASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "finance.db")

CATEGORIES = [
    "Food & Dining", "Transport", "Bills & Utilities", "Shopping",
    "Health", "Entertainment", "Salary & Freelance", "Other",
]

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(exception):
    db = g.pop("db", None)
    if db is not None:
        db.close()

def init_db():
    db = sqlite3.connect(DATABASE)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            t_type TEXT NOT NULL CHECK(t_type IN ('income', 'expense')),
            category TEXT NOT NULL,
            amount REAL NOT NULL,
            t_date TEXT NOT NULL,
            note TEXT,
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
        CREATE TABLE IF NOT EXISTS budgets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            category TEXT NOT NULL,
            monthly_limit REAL NOT NULL,
            UNIQUE(user_id, category),
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
    """)
    db.commit()
    db.close()

init_db()

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated

@app.context_processor
def inject_user():
    return {"current_user_name": session.get("user_name"), "categories": CATEGORIES}

@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return render_template("index.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not name or not email or len(password) < 4:
            flash("Please fill all fields (password at least 4 characters).", "danger")
            return render_template("register.html")
        db = get_db()
        try:
            cur = db.execute(
                "INSERT INTO users (name, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (name, email, generate_password_hash(password), datetime.now().isoformat(timespec="seconds")),
            )
            db.commit()
            session["user_id"] = cur.lastrowid
            session["user_name"] = name
            flash(f"Welcome to SpendWise, {name}!", "success")
            return redirect(url_for("dashboard"))
        except sqlite3.IntegrityError:
            flash("An account with that email already exists.", "danger")
    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            session["user_name"] = user["name"]
            flash(f"Welcome back, {user['name']}!", "success")
            return redirect(url_for("dashboard"))
        flash("Invalid email or password.", "danger")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out successfully.", "info")
    return redirect(url_for("index"))

@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    uid = session["user_id"]
    filter_type = request.args.get("type", "all")
    filter_cat = request.args.get("category", "all")

    totals = db.execute("""
        SELECT
            COALESCE(SUM(CASE WHEN t_type = 'income' THEN amount ELSE 0 END), 0) AS total_income,
            COALESCE(SUM(CASE WHEN t_type = 'expense' THEN amount ELSE 0 END), 0) AS total_expense
        FROM transactions WHERE user_id = ?
    """, (uid,)).fetchone()

    total_income = totals["total_income"]
    total_expense = totals["total_expense"]
    net_balance = total_income - total_expense

    query = "SELECT * FROM transactions WHERE user_id = ?"
    params = [uid]
    if filter_type in ("income", "expense"):
        query += " AND t_type = ?"
        params.append(filter_type)
    if filter_cat != "all":
        query += " AND category = ?"
        params.append(filter_cat)
    query += " ORDER BY t_date DESC, id DESC"
    transactions = db.execute(query, params).fetchall()

    month_prefix = date.today().strftime("%Y-%m")
    budget_rows = db.execute("""
        SELECT b.category, b.monthly_limit, COALESCE(SUM(t.amount), 0) AS spent
        FROM budgets b
        LEFT JOIN transactions t
          ON t.user_id = b.user_id AND t.category = b.category
         AND t.t_type = 'expense' AND t.t_date LIKE ?
        WHERE b.user_id = ?
        GROUP BY b.category, b.monthly_limit ORDER BY b.category
    """, (f"{month_prefix}%", uid)).fetchall()

    budget_status = []
    for row in budget_rows:
        pct = round((row["spent"] / row["monthly_limit"]) * 100, 1) if row["monthly_limit"] > 0 else 0
        budget_status.append({
            "category": row["category"], "limit": row["monthly_limit"],
            "spent": row["spent"], "pct": min(pct, 100),
            "raw_pct": pct, "over": row["spent"] > row["monthly_limit"],
        })

    return render_template(
        "dashboard.html", total_income=total_income, total_expense=total_expense,
        net_balance=net_balance, transactions=transactions, budget_status=budget_status,
        filter_type=filter_type, filter_cat=filter_cat,
        today=date.today().isoformat(), current_month=date.today().strftime("%B %Y"),
    )

@app.route("/transactions/add", methods=["POST"])
@login_required
def add_transaction():
    t_type = request.form.get("t_type", "expense")
    category = request.form.get("category", "Other")
    note = request.form.get("note", "").strip()
    t_date = request.form.get("t_date") or date.today().isoformat()
    try:
        amount = float(request.form.get("amount", 0))
    except ValueError:
        amount = 0
    if t_type not in ("income", "expense") or amount <= 0:
        flash("Enter a valid positive amount.", "danger")
        return redirect(url_for("dashboard"))
    db = get_db()
    db.execute(
        "INSERT INTO transactions (user_id, t_type, category, amount, t_date, note) VALUES (?, ?, ?, ?, ?, ?)",
        (session["user_id"], t_type, category, round(amount, 2), t_date, note),
    )
    db.commit()
    flash(f"{t_type.capitalize()} of Rs.{amount:,.2f} recorded.", "success")
    return redirect(url_for("dashboard"))

@app.route("/transactions/delete/<int:tx_id>", methods=["POST"])
@login_required
def delete_transaction(tx_id):
    db = get_db()
    db.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (tx_id, session["user_id"]))
    db.commit()
    flash("Transaction deleted.", "info")
    return redirect(url_for("dashboard"))

@app.route("/budgets", methods=["GET", "POST"])
@login_required
def budgets():
    db = get_db()
    uid = session["user_id"]
    if request.method == "POST":
        category = request.form.get("category", "").strip()
        try:
            limit_val = float(request.form.get("monthly_limit", 0))
        except ValueError:
            limit_val = 0
        if not category or limit_val <= 0:
            flash("Select a category and enter a valid monthly limit.", "danger")
        else:
            db.execute("""
                INSERT INTO budgets (user_id, category, monthly_limit) VALUES (?, ?, ?)
                ON CONFLICT(user_id, category) DO UPDATE SET monthly_limit = excluded.monthly_limit
            """, (uid, category, round(limit_val, 2)))
            db.commit()
            flash(f"Monthly budget for {category} set to Rs.{limit_val:,.2f}.", "success")
        return redirect(url_for("budgets"))
    user_budgets = db.execute("SELECT * FROM budgets WHERE user_id = ? ORDER BY category", (uid,)).fetchall()
    return render_template("budgets.html", user_budgets=user_budgets)

@app.route("/budgets/delete/<int:budget_id>", methods=["POST"])
@login_required
def delete_budget(budget_id):
    db = get_db()
    db.execute("DELETE FROM budgets WHERE id = ? AND user_id = ?", (budget_id, session["user_id"]))
    db.commit()
    flash("Budget removed.", "info")
    return redirect(url_for("budgets"))

@app.route("/export/csv")
@login_required
def export_csv():
    db = get_db()
    rows = db.execute(
        "SELECT t_date, t_type, category, amount, note FROM transactions WHERE user_id = ? ORDER BY t_date DESC",
        (session["user_id"],),
    ).fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Date", "Type", "Category", "Amount", "Note"])
    for r in rows:
        writer.writerow([r["t_date"], r["t_type"], r["category"], r["amount"], r["note"] or ""])
    return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=spendwise_transactions.csv"})

if __name__ == "__main__":
    app.run(debug=True)
