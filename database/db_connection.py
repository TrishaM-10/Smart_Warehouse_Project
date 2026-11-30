import mysql.connector
import os
from dotenv import load_dotenv

# Load .env from the project root
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(BASE_DIR, ".env")

load_dotenv(ENV_PATH, override=True)


def get_db_connection():
    try:
        connection = mysql.connector.connect(
            host="127.0.0.1",
            user="root",
            password="",
            database="smart_warehouse",
            port=3306
        )

        return connection

    except mysql.connector.Error as error:
        print("Database Connection Error:", error)
        return None


# Test database connection
if __name__ == "__main__":

    print("Testing MySQL connection...")

    db = get_db_connection()

    if db:
        print("MySQL Database Connected Successfully!")
        print("Database: smart_warehouse")

        cursor = db.cursor()
        cursor.execute("SELECT DATABASE()")
        print("Connected Database:", cursor.fetchone()[0])

        cursor.close()
        db.close()

        print("Connection Closed.")

    else:
        print("Database Connection Failed!")