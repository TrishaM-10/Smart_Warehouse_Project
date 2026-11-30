from database.db_connection import get_db_connection
from werkzeug.security import generate_password_hash
from getpass import getpass
import re


print("\n===================================")
print("   SMART WAREHOUSE - ADMIN SETUP")
print("===================================\n")

username = input("Enter Admin username: ").strip()
email = input("Enter Admin email: ").strip()

password = getpass("Create Admin password: ")
confirm_password = getpass("Confirm Admin password: ")

if not username or not email or not password:
    print("\nAll fields are required.")
    raise SystemExit

if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
    print("\nEnter a valid email address.")
    raise SystemExit

if len(password) < 8:
    print("\nPassword must contain at least 8 characters.")
    raise SystemExit

if password != confirm_password:
    print("\nPasswords do not match.")
    raise SystemExit

db = get_db_connection()

if db is None:
    print("\nDatabase connection failed!")
    raise SystemExit

cursor = db.cursor(dictionary=True)

try:

    cursor.execute("""
        SELECT user_id
        FROM users
        WHERE username = %s OR email = %s
    """, (username, email))

    existing_user = cursor.fetchone()

    if existing_user:
        print("\nUsername or email already exists.")
        raise SystemExit

    password_hash = generate_password_hash(password)

    cursor.execute("""
        INSERT INTO users
        (username, email, password_hash, role)
        VALUES (%s, %s, %s, 'Admin')
    """, (
        username,
        email,
        password_hash
    ))

    db.commit()

    print("\n===================================")
    print("ADMIN ACCOUNT CREATED SUCCESSFULLY!")
    print("===================================")
    print("Username:", username)
    print("Role: Admin")
    print("Password: Securely stored")
    print("\nYou can now use this account to log in.")

except Exception as error:

    db.rollback()
    print("\nAdmin creation failed:", error)

finally:

    cursor.close()
    db.close()