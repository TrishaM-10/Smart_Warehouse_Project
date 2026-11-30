from flask import (
    Blueprint, render_template, request,
    redirect, url_for, flash, session
)

from database.db_connection import get_db_connection

from werkzeug.security import check_password_hash

from functools import wraps
from datetime import datetime


auth_bp = Blueprint("auth", __name__)

MAX_ATTEMPTS = 5
LOCK_MINUTES = 15


# -----------------------------------------
# LOGIN ACTIVITY
# -----------------------------------------

def record_activity(user_id, username, activity):

    db = get_db_connection()

    if db is None:
        return

    cursor = db.cursor()

    try:

        cursor.execute("""
            INSERT INTO login_activity
            (user_id, username, activity, ip_address)
            VALUES (%s, %s, %s, %s)
        """, (
            user_id,
            username,
            activity,
            request.remote_addr
        ))

        db.commit()

    except Exception as error:

        db.rollback()
        print("Activity Log Error:", error)

    finally:

        cursor.close()
        db.close()


# -----------------------------------------
# LOGIN
# -----------------------------------------

@auth_bp.route("/login", methods=["GET", "POST"])
def login():

    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if not username or not password:

            flash("Please enter username and password.", "error")
            return redirect(url_for("auth.login"))

        db = get_db_connection()

        if db is None:
            flash("Database connection failed.", "error")
            return redirect(url_for("auth.login"))

        cursor = db.cursor(dictionary=True)

        try:

            cursor.execute("""
                SELECT *
                FROM users
                WHERE username = %s
            """, (username,))

            user = cursor.fetchone()

            if not user:

                record_activity(
                    None,
                    username,
                    "Failed login - unknown username"
                )

                flash("Invalid username or password.", "error")
                return redirect(url_for("auth.login"))

            if not user["is_active"]:

                flash("This account has been deactivated.", "error")
                return redirect(url_for("auth.login"))

            # Check account lock

            cursor.execute("""
                SELECT locked_until > NOW() AS is_locked
                FROM users
                WHERE user_id = %s
            """, (user["user_id"],))

            lock_status = cursor.fetchone()

            if lock_status and lock_status["is_locked"]:

                flash(
                    "Account locked. Please try again after 15 minutes.",
                    "error"
                )

                return redirect(url_for("auth.login"))

            # Check password

            if not check_password_hash(
                user["password_hash"],
                password
            ):

                cursor.execute("""
                    UPDATE users
                    SET
                        failed_attempts = failed_attempts + 1,
                        locked_until = CASE
                            WHEN failed_attempts + 1 >= %s
                            THEN DATE_ADD(NOW(), INTERVAL 15 MINUTE)
                            ELSE NULL
                        END
                    WHERE user_id = %s
                """, (
                    MAX_ATTEMPTS,
                    user["user_id"]
                ))

                db.commit()

                record_activity(
                    user["user_id"],
                    username,
                    "Failed login - incorrect password"
                )

                flash("Invalid username or password.", "error")

                return redirect(url_for("auth.login"))

            # Successful password verification

            cursor.execute("""
                UPDATE users
                SET failed_attempts = 0,
                    locked_until = NULL
                WHERE user_id = %s
            """, (user["user_id"],))

            db.commit()

            # Create authenticated session

            session.clear()
            session.permanent = True

            session["user_id"] = user["user_id"]
            session["username"] = user["username"]
            session["role"] = user["role"]
            session["last_activity"] = datetime.now().timestamp()

            record_activity(
                user["user_id"],
                username,
                "Successful login"
            )

            flash("Welcome! Login successful.", "success")

            return redirect(url_for("dashboard"))

        except Exception as error:

            db.rollback()

            print("Login Error:", error)

            flash("Unable to process login.", "error")

            return redirect(url_for("auth.login"))

        finally:

            cursor.close()
            db.close()

    return render_template("login.html")


# -----------------------------------------
# LOGOUT
# -----------------------------------------

@auth_bp.route("/logout", methods=["POST"])
def logout():

    user_id = session.get("user_id")
    username = session.get("username")

    if user_id:

        record_activity(
            user_id,
            username,
            "Logged out"
        )

    session.clear()

    flash("You have been logged out successfully.", "success")

    return redirect(url_for("auth.login"))


# -----------------------------------------
# LOGIN REQUIRED
# -----------------------------------------

def login_required(function):

    @wraps(function)
    def decorated_function(*args, **kwargs):

        if not session.get("user_id"):

            flash("Please login to continue.", "error")

            return redirect(url_for("auth.login"))

        return function(*args, **kwargs)

    return decorated_function


# -----------------------------------------
# ROLE REQUIRED
# -----------------------------------------

def roles_required(*allowed_roles):

    def decorator(function):

        @wraps(function)
        def decorated_function(*args, **kwargs):

            if not session.get("user_id"):

                return redirect(url_for("auth.login"))

            if session.get("role") not in allowed_roles:

                flash(
                    "You do not have permission to access this page.",
                    "error"
                )

                return redirect(url_for("dashboard"))

            return function(*args, **kwargs)

        return decorated_function

    return decorator