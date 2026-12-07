import os
import calendar
import sqlite3
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
TEMPLATE_DIR = os.path.join(BASE_DIR, "templates")
DB_NAME = os.path.join(BASE_DIR, "tracker_v3.db")

app = Flask(__name__, template_folder=TEMPLATE_DIR)

def get_db_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS budget_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            start_date TEXT,
            active_date TEXT,
            month_label TEXT,
            remaining_days INTEGER,
            total_allowance REAL,
            target_savings REAL,
            daily_fare REAL,
            total_fare_reserved REAL,
            flexible_pool REAL,
            initial_daily_limit REAL,
            warning_msg TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT,
            category TEXT,
            description TEXT,
            amount REAL,
            is_fixed INTEGER
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS monthly_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            month_label TEXT,
            total_allowance REAL,
            target_savings REAL,
            total_spent REAL,
            actual_savings REAL,
            status TEXT
        )
    """)
    conn.commit()
    conn.close()

def get_days_in_month(year, month):
    return calendar.monthrange(year, month)[1]

init_db()

@app.route("/", methods=["GET", "POST"])
def index():
    init_db()
    conn = get_db_connection()
    cursor = conn.cursor()

    if request.method == "POST":
        action = request.form.get("action")

        # 1. INITIALIZE NEW MONTH / ALLOWANCE CYCLE
        if action == "initialize":
            date_str = request.form.get("current_date", "").strip()
            if not date_str:
                dt = datetime.now()
                date_str = dt.strftime("%Y-%m-%d")
            else:
                dt = datetime.strptime(date_str, "%Y-%m-%d")

            month_label = dt.strftime("%B %Y")
            total_days = get_days_in_month(dt.year, dt.month)
            remaining_days = (total_days - dt.day) + 1

            total_allowance = max(0.0, float(request.form.get("total_allowance", 0)))
            target_savings = max(0.0, float(request.form.get("target_savings", 0)))
            daily_fare = max(0.0, float(request.form.get("daily_fare", 0)))

            total_fare_reserved = daily_fare * remaining_days
            flexible_pool = total_allowance - target_savings - total_fare_reserved

            warning_msg = ""
            if flexible_pool <= 0:
                warning_msg = "Target savings and fare expenses meet or exceed your allowance! Flexible spending pool adjusted to PHP 0.00."
                flexible_pool = 0.0

            initial_daily_limit = (flexible_pool / remaining_days) if remaining_days > 0 else 0.0

            cursor.execute("DELETE FROM budget_config")
            cursor.execute("DELETE FROM expenses")
            cursor.execute("""
                INSERT INTO budget_config (
                    id, start_date, active_date, month_label, remaining_days,
                    total_allowance, target_savings, daily_fare, total_fare_reserved,
                    flexible_pool, initial_daily_limit, warning_msg
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                date_str, date_str, month_label, remaining_days,
                total_allowance, target_savings, daily_fare, total_fare_reserved,
                flexible_pool, initial_daily_limit, warning_msg
            ))

            if daily_fare > 0:
                cursor.execute("""
                    INSERT INTO expenses (date, category, description, amount, is_fixed)
                    VALUES (?, ?, ?, ?, 1)
                """, (date_str, "Commute", "Fixed Fare (Commute)", daily_fare))

            conn.commit()

        # 2. LOG EXPENSE FOR ANY DATE IN THE MONTH
        elif action == "add_expense":
            config = cursor.execute("SELECT * FROM budget_config WHERE id = 1").fetchone()
            if config:
                exp_date_str = request.form.get("expense_date", "").strip() or config["active_date"]
                exp_dt = datetime.strptime(exp_date_str, "%Y-%m-%d")

                # Recalculate remaining days based on the logged expense's date
                total_days = get_days_in_month(exp_dt.year, exp_dt.month)
                new_remaining_days = max(1, (total_days - exp_dt.day) + 1)

                # Update active tracking date & remaining days
                cursor.execute("""
                    UPDATE budget_config
                    SET active_date = ?, remaining_days = ?
                    WHERE id = 1
                """, (exp_date_str, new_remaining_days))

                # Auto-log fixed commute fare for this new date if not yet logged
                if config["daily_fare"] > 0:
                    existing_fare = cursor.execute("""
                        SELECT id FROM expenses WHERE date = ? AND is_fixed = 1
                    """, (exp_date_str,)).fetchone()
                    if not existing_fare:
                        cursor.execute("""
                            INSERT INTO expenses (date, category, description, amount, is_fixed)
                            VALUES (?, ?, ?, ?, 1)
                        """, (exp_date_str, "Commute", "Fixed Fare (Commute)", config["daily_fare"]))

                category = request.form.get("category", "General")
                description = request.form.get("description", "").strip() or "Uncategorized"
                amount = max(0.0, float(request.form.get("amount", 0)))

                cursor.execute("""
                    INSERT INTO expenses (date, category, description, amount, is_fixed)
                    VALUES (?, ?, ?, ?, 0)
                """, (exp_date_str, category, description, amount))
                conn.commit()

        # 3. ARCHIVE CURRENT MONTH & START NEXT MONTH
        elif action == "archive_month":
            config = cursor.execute("SELECT * FROM budget_config WHERE id = 1").fetchone()
            expenses = cursor.execute("SELECT * FROM expenses").fetchall()
            if config:
                variable_sum = sum(r["amount"] for r in expenses if r["is_fixed"] == 0)
                rem_bal = config["flexible_pool"] - variable_sum
                actual_savings = config["target_savings"] if rem_bal >= 0 else max(0.0, config["target_savings"] + rem_bal)
                total_spent = config["total_allowance"] - actual_savings - max(0.0, rem_bal)
                status = "Target Achieved" if rem_bal >= 0 else "Overspent"

                cursor.execute("""
                    INSERT INTO monthly_history (
                        month_label, total_allowance, target_savings, total_spent, actual_savings, status
                    ) VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    config["month_label"], config["total_allowance"],
                    config["target_savings"], total_spent, actual_savings, status
                ))
                cursor.execute("DELETE FROM budget_config")
                cursor.execute("DELETE FROM expenses")
                conn.commit()

        # 4. DELETE SINGLE EXPENSE
        elif action == "delete_expense":
            expense_id = request.form.get("expense_id")
            cursor.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
            conn.commit()

        # 5. HARD RESET (WITHOUT ARCHIVING)
        elif action == "reset":
            cursor.execute("DELETE FROM budget_config")
            cursor.execute("DELETE FROM expenses")
            conn.commit()

        conn.close()
        return redirect(url_for("index"))

    config = cursor.execute("SELECT * FROM budget_config WHERE id = 1").fetchone()
    expenses = cursor.execute("SELECT * FROM expenses ORDER BY date DESC, id DESC").fetchall()
    history = cursor.execute("SELECT * FROM monthly_history ORDER BY id DESC").fetchall()
    conn.close()

    if not config:
        return render_template("index.html", initialized=False, history=history)

    total_logged_expenses = sum(row["amount"] for row in expenses)
    variable_expenses_sum = sum(row["amount"] for row in expenses if row["is_fixed"] == 0)

    remaining_balance = config["flexible_pool"] - variable_expenses_sum
    rem_days = config["remaining_days"]

    current_daily_limit = (remaining_balance / rem_days) if rem_days > 0 else 0.0
    days_after_today = rem_days - 1
    next_day_limit = (remaining_balance / days_after_today) if days_after_today > 0 else None

    overspending_alert = remaining_balance < 0

    if remaining_balance >= 0:
        protected_savings_actual = config["target_savings"]
    else:
        protected_savings_actual = max(0.0, config["target_savings"] + remaining_balance)

    savings_protection_pct = (
        (protected_savings_actual / config["target_savings"]) * 100
        if config["target_savings"] > 0 else 100.0
    )

    category_totals = {}
    for row in expenses:
        cat = row["category"]
        category_totals[cat] = category_totals.get(cat, 0.0) + row["amount"]

    return render_template(
        "index.html",
        initialized=True,
        config=config,
        expenses=expenses,
        history=history,
        total_logged_expenses=total_logged_expenses,
        variable_expenses_sum=variable_expenses_sum,
        remaining_balance=remaining_balance,
        current_daily_limit=current_daily_limit,
        next_day_limit=next_day_limit,
        overspending_alert=overspending_alert,
        protected_savings_actual=protected_savings_actual,
        savings_protection_pct=savings_protection_pct,
        chart_labels=list(category_totals.keys()),
        chart_values=list(category_totals.values())
    )

if __name__ == "__main__":
    app.run(debug=True)