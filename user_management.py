from flask import Blueprint, render_template, request, redirect, url_for, flash
from database.db_connection import get_db_connection
from werkzeug.security import generate_password_hash
from auth import roles_required
import mysql.connector


user_management_bp = Blueprint("user_management", __name__)


# ==========================================
# USER MANAGEMENT
# ==========================================

@user_management_bp.route("/user-management", methods=["GET", "POST"])
@roles_required("Admin")
def user_management():

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    if request.method == "POST":

        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")

        if not username or not email or not password:
            flash("Please fill in all fields.", "error")

        elif len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")

        else:
            try:
                password_hash = generate_password_hash(password)

                cursor.execute("""
                    INSERT INTO users
                    (username, email, password_hash, role, is_active)
                    VALUES (%s, %s, %s, 'Staff', TRUE)
                """, (username, email, password_hash))

                connection.commit()

                flash(
                    f"Staff account created successfully! "
                    f"Username: {username} | Temporary Password: {password}",
                    "success"
                )

            except mysql.connector.IntegrityError:
                connection.rollback()
                flash("Username or email already exists.", "error")

            except Exception as e:
                connection.rollback()
                print("User creation error:", e)
                flash("Unable to create staff account.", "error")

    cursor.execute("""
        SELECT
            user_id,
            username,
            email,
            role,
            is_active,
            created_at
        FROM users
        ORDER BY created_at DESC
    """)

    users = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template(
        "user_management.html",
        users=users
    )


# ==========================================
# ACTIVATE / DEACTIVATE STAFF
# ==========================================

@user_management_bp.route(
    "/user-management/toggle/<int:user_id>",
    methods=["POST"]
)
@roles_required("Admin")
def toggle_user(user_id):

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute("""
            SELECT user_id, role, is_active
            FROM users
            WHERE user_id = %s
        """, (user_id,))

        user = cursor.fetchone()

        if not user:
            flash("User account not found.", "error")

        elif user["role"] != "Staff":
            flash("Admin accounts are protected.", "error")

        else:
            new_status = not bool(user["is_active"])

            cursor.execute("""
                UPDATE users
                SET
                    is_active = %s,
                    failed_attempts = 0,
                    locked_until = NULL
                WHERE user_id = %s
                  AND role = 'Staff'
            """, (new_status, user_id))

            connection.commit()

            if new_status:
                flash("Staff account activated successfully.", "success")
            else:
                flash("Staff account deactivated successfully.", "success")

    except Exception as e:
        connection.rollback()
        print("User status update error:", e)
        flash("Unable to update user status.", "error")

    finally:
        cursor.close()
        connection.close()

    return redirect(url_for("user_management.user_management"))