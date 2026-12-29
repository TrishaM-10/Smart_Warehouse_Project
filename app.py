from flask import (
    Flask, render_template, request, redirect,
    url_for, flash, session
)
from database.db_connection import get_db_connection
from mysql.connector import IntegrityError
from datetime import datetime, timedelta
import math
import traceback

from auth import auth_bp
from ml_model.prediction_routes import prediction_bp
from ml_model.inventory_health import inventory_health_bp
from ml_model.inventory_risk import inventory_risk_bp
from ml_model.reorder_recommendations import reorder_bp
from ml_model.supplier_risk import supplier_risk_bp
from ml_model.demand_simulation import simulation_bp
from user_management import user_management_bp


app = Flask(__name__)

app.secret_key = "warehouse-development-key"
app.permanent_session_lifetime = timedelta(minutes=15)


# --------------------------------------------------
# REGISTER BLUEPRINTS
# --------------------------------------------------

app.register_blueprint(auth_bp)
app.register_blueprint(prediction_bp)
app.register_blueprint(inventory_health_bp)
app.register_blueprint(inventory_risk_bp)
app.register_blueprint(reorder_bp)
app.register_blueprint(supplier_risk_bp)
app.register_blueprint(simulation_bp)
app.register_blueprint(user_management_bp)


# --------------------------------------------------
# LOGIN AND ROLE PROTECTION
# --------------------------------------------------

ADMIN_ONLY_ENDPOINTS = {
    "categories",
    "edit_category",
    "delete_category",
    "edit_product",
    "delete_product",
    "edit_supplier",
    "delete_supplier",
    "reports",
    "reorder.smart_reorder",
    "user_management.user_management",
    "user_management.toggle_user"
}


@app.before_request
def protect_pages():

    endpoint = request.endpoint

    if endpoint is None or endpoint.startswith("static"):
        return None

    if endpoint in ("auth.login", "auth.logout"):
        return None

    if "user_id" not in session:
        flash("Please login to continue.", "warning")
        return redirect(url_for("auth.login"))

    session.permanent = True

    if session.get("role") == "Staff":

        if endpoint in ADMIN_ONLY_ENDPOINTS:
            flash("This section is available only to Admin.", "error")
            return redirect(url_for("dashboard"))

        if endpoint == "products" and request.method == "POST":
            flash("Only Admin can add products.", "error")
            return redirect(url_for("products"))

        if endpoint == "suppliers" and request.method == "POST":
            flash("Only Admin can add suppliers.", "error")
            return redirect(url_for("suppliers"))

    return None


# --------------------------------------------------
# DATABASE HELPER
# --------------------------------------------------

def close_database(cursor=None, db=None):

    try:
        if cursor:
            cursor.close()
    except Exception:
        pass

    try:
        if db:
            db.close()
    except Exception:
        pass


# --------------------------------------------------
# DASHBOARD
# --------------------------------------------------

@app.route("/")
def dashboard():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = None

    try:

        cursor = db.cursor(dictionary=True)

        cursor.execute("""
            SELECT
                COUNT(*) AS total_products,
                COALESCE(SUM(current_stock), 0) AS total_stock_units,
                COALESCE(SUM(
                    CASE
                        WHEN current_stock <= minimum_stock
                        THEN 1 ELSE 0
                    END
                ), 0) AS low_stock_items,
                COALESCE(SUM(current_stock * unit_price), 0)
                    AS inventory_value
            FROM products
        """)

        basic = cursor.fetchone()

        total_products = basic["total_products"] or 0
        total_stock_units = basic["total_stock_units"] or 0
        low_stock_items = basic["low_stock_items"] or 0
        inventory_value = float(basic["inventory_value"] or 0)

        cursor.execute("""
            SELECT
                COALESCE(SUM(
                    CASE WHEN movement_type = 'IN'
                    THEN quantity ELSE 0 END
                ), 0) AS stock_in,

                COALESCE(SUM(
                    CASE WHEN movement_type = 'OUT'
                    THEN quantity ELSE 0 END
                ), 0) AS stock_out

            FROM stock_movements
        """)

        movement_data = cursor.fetchone()

        stock_in = movement_data["stock_in"] or 0
        stock_out = movement_data["stock_out"] or 0

        expiring_products = 0

        cursor.execute("""
            SELECT
                p.product_id,
                p.product_name,
                p.current_stock,
                p.minimum_stock,
                p.unit_price,
                COALESCE(s.total_sales, 0) AS total_sales,
                s.first_sale,
                s.last_sale,
                COALESCE(s.sales_days, 0) AS sales_days,
                COALESCE(s.history_days, 0) AS history_days,
                COALESCE(s.operational_days, 0) AS operational_days,
                COALESCE(s.average_daily_demand, 0)
                    AS average_daily_demand,
                COALESCE(s.lead_time, 3) AS lead_time

            FROM products p

            LEFT JOIN (
                SELECT
                    product_id,
                    SUM(quantity_sold) AS total_sales,
                    MIN(DATE(sale_date)) AS first_sale,
                    MAX(DATE(sale_date)) AS last_sale,
                    COUNT(DISTINCT DATE(sale_date)) AS sales_days,

                    DATEDIFF(
                        MAX(DATE(sale_date)),
                        MIN(DATE(sale_date))
                    ) + 1 AS history_days,

                    DATEDIFF(
                        CURDATE(),
                        MIN(DATE(sale_date))
                    ) + 1 AS operational_days,

                    CASE
                        WHEN DATEDIFF(
                            MAX(DATE(sale_date)),
                            MIN(DATE(sale_date))
                        ) >= 1
                        THEN SUM(quantity_sold) /
                            (
                                DATEDIFF(
                                    MAX(DATE(sale_date)),
                                    MIN(DATE(sale_date))
                                ) + 1
                            )
                        ELSE 0
                    END AS average_daily_demand,

                    MAX(3) AS lead_time

                FROM sales
                GROUP BY product_id

            ) s ON p.product_id = s.product_id
        """)

        product_data = cursor.fetchall()

        inventory_health_scores = []

        health_status_counts = {
            "healthy": 0,
            "moderate": 0,
            "critical": 0,
            "insufficient": 0
        }

        high_stockout_risk = 0
        medium_stockout_risk = 0
        reorder_recommended_count = 0
        total_recommended_quantity = 0
        estimated_reorder_cost = 0
        predicted_demand = 0
        overstock_alert = 0

        low_stock_alert = low_stock_items
        expiry_alert = expiring_products

        for product in product_data:

            stock = int(product["current_stock"] or 0)
            minimum = int(product["minimum_stock"] or 0)
            price = float(product["unit_price"] or 0)
            lead_time = int(product["lead_time"] or 3)

            total_sales = float(product["total_sales"] or 0)

            sales_days = int(product["sales_days"] or 0)
            history_days = int(product["history_days"] or 0)
            operational_days = int(
                product["operational_days"] or 0
            )

            daily_demand = float(
                product["average_daily_demand"] or 0
            )

            if operational_days > 0:
                predicted_demand += (
                    total_sales / operational_days
                ) * 7

            if sales_days < 7 or history_days <= 0:

                health_status_counts["insufficient"] += 1

                if minimum > 0 and stock > minimum * 3:
                    overstock_alert += 1

                continue

            required_stock = max(
                minimum,
                math.ceil(daily_demand * (lead_time + 3)),
                1
            )

            health_score = min(
                (stock / required_stock) * 100,
                100
            )

            inventory_health_scores.append(health_score)

            if health_score >= 80:
                health_status_counts["healthy"] += 1

            elif health_score >= 50:
                health_status_counts["moderate"] += 1

            else:
                health_status_counts["critical"] += 1

            days_of_stock = (
                stock / daily_demand
                if daily_demand > 0
                else float("inf")
            )

            if stock <= 0 or days_of_stock <= lead_time:
                high_stockout_risk += 1

            elif days_of_stock <= lead_time + 3:
                medium_stockout_risk += 1

            reorder_point = max(
                minimum,
                math.ceil(daily_demand * (lead_time + 3))
            )

            target_stock = max(
                minimum,
                math.ceil(daily_demand * (lead_time + 7))
            )

            recommended_quantity = max(
                0,
                target_stock - stock
            )

            if stock <= reorder_point and recommended_quantity > 0:

                reorder_recommended_count += 1
                total_recommended_quantity += recommended_quantity
                estimated_reorder_cost += (
                    recommended_quantity * price
                )

            if target_stock > 0:

                excess_ratio = (
                    stock - target_stock
                ) / target_stock

                if excess_ratio >= 0.25:
                    overstock_alert += 1

        if inventory_health_scores:

            inventory_health_score = round(
                sum(inventory_health_scores)
                / len(inventory_health_scores),
                1
            )

        else:
            inventory_health_score = 0

        if inventory_health_score >= 80:
            health_status = "Healthy"

        elif inventory_health_score >= 50:
            health_status = "Moderate"

        else:
            health_status = "Critical"

        cursor.execute("""
            SELECT COUNT(*) AS total_suppliers
            FROM suppliers
        """)

        total_suppliers = (
            cursor.fetchone()["total_suppliers"] or 0
        )

        cursor.execute("""
            SELECT
                CASE
                    WHEN product_count = 0 THEN 'Unassigned'
                    WHEN lead_time <= 3 THEN 'Low'
                    WHEN lead_time <= 6 THEN 'Medium'
                    ELSE 'High'
                END AS risk_level,

                COUNT(*) AS supplier_count

            FROM (
                SELECT
                    s.supplier_id,
                    COALESCE(s.delivery_lead_time, 0) AS lead_time,
                    COUNT(p.product_id) AS product_count

                FROM suppliers s

                LEFT JOIN products p
                    ON s.supplier_id = p.supplier_id

                GROUP BY
                    s.supplier_id,
                    s.delivery_lead_time

            ) supplier_data

            GROUP BY risk_level
        """)

        supplier_risks = cursor.fetchall()

        high_supplier_risk = 0
        medium_supplier_risk = 0

        for supplier in supplier_risks:

            if supplier["risk_level"] == "High":
                high_supplier_risk = supplier["supplier_count"]

            elif supplier["risk_level"] == "Medium":
                medium_supplier_risk = supplier["supplier_count"]

        cursor.execute("""
            SELECT
                sm.movement_type,
                sm.quantity,
                sm.movement_date,
                sm.remarks,
                p.product_name

            FROM stock_movements sm

            LEFT JOIN products p
                ON sm.product_id = p.product_id

            ORDER BY sm.movement_date DESC
            LIMIT 5
        """)

        recent_activities = cursor.fetchall()

        return render_template(
            "dashboard.html",
            total_products=total_products,
            low_stock_items=low_stock_items,
            predicted_demand=round(predicted_demand, 2),
            reorder_required=reorder_recommended_count,
            total_stock_units=total_stock_units,
            stock_in=stock_in,
            stock_out=stock_out,
            inventory_value=round(inventory_value, 2),
            expiring_products=expiring_products,
            inventory_health_score=inventory_health_score,
            health_status=health_status,
            high_stockout_risk=high_stockout_risk,
            medium_stockout_risk=medium_stockout_risk,
            reorder_recommended_count=reorder_recommended_count,
            total_recommended_quantity=total_recommended_quantity,
            high_supplier_risk=high_supplier_risk,
            medium_supplier_risk=medium_supplier_risk,
            total_suppliers=total_suppliers,
            estimated_reorder_cost=round(
                estimated_reorder_cost, 2
            ),
            recent_activities=recent_activities,
            low_stock_alert=low_stock_alert,
            overstock_alert=overstock_alert,
            expiry_alert=expiry_alert
        )

    except Exception:

        error_details = traceback.format_exc()

        print("\n========== DASHBOARD ERROR ==========")
        print(error_details)
        print("=====================================")

        return f"<h2>Dashboard Error</h2><pre>{error_details}</pre>", 500

    finally:
        close_database(cursor, db)


# --------------------------------------------------
# INVENTORY MANAGEMENT
# --------------------------------------------------

@app.route("/inventory", methods=["GET", "POST"])
def inventory():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:

        if request.method == "POST":

            try:
                product_id = int(request.form.get("product_id"))
                quantity = int(request.form.get("quantity"))
                movement_type = request.form.get("movement_type")
                remarks = request.form.get("remarks", "").strip()

                if quantity <= 0 or movement_type not in ("IN", "OUT"):
                    raise ValueError

            except (ValueError, TypeError):
                flash("Please enter valid stock movement details.", "error")
                return redirect(url_for("inventory"))

            cursor.execute("""
                SELECT product_id, current_stock
                FROM products
                WHERE product_id = %s
                FOR UPDATE
            """, (product_id,))

            product = cursor.fetchone()

            if not product:
                db.rollback()
                flash("Selected product was not found.", "error")
                return redirect(url_for("inventory"))

            current_stock = int(product["current_stock"])

            if movement_type == "OUT" and quantity > current_stock:
                db.rollback()
                flash(
                    "Insufficient stock! Available quantity is "
                    + str(current_stock),
                    "error"
                )
                return redirect(url_for("inventory"))

            if movement_type == "IN":
                new_stock = current_stock + quantity
            else:
                new_stock = current_stock - quantity

            cursor.execute("""
                UPDATE products
                SET current_stock = %s
                WHERE product_id = %s
            """, (new_stock, product_id))

            cursor.execute("""
                INSERT INTO stock_movements
                (product_id, movement_type, quantity, movement_date, remarks)
                VALUES (%s, %s, %s, NOW(), %s)
            """, (
                product_id,
                movement_type,
                quantity,
                remarks if remarks else None
            ))

            db.commit()

            flash("Stock updated successfully!", "success")
            return redirect(url_for("inventory"))

        cursor.execute("""
            SELECT product_id, product_name, current_stock,
                   minimum_stock, unit_price
            FROM products
            ORDER BY product_name
        """)

        products = cursor.fetchall()

        cursor.execute("""
            SELECT
                sm.movement_type,
                sm.quantity,
                sm.movement_date,
                sm.remarks,
                p.product_name
            FROM stock_movements sm
            LEFT JOIN products p
                ON sm.product_id = p.product_id
            ORDER BY sm.movement_date DESC
            LIMIT 100
        """)

        movements = cursor.fetchall()

        return render_template(
            "inventory.html",
            products=products,
            movements=movements
        )

    except Exception:

        db.rollback()
        print("INVENTORY ERROR:")
        print(traceback.format_exc())

        return "Error processing inventory. Check the terminal."

    finally:
        close_database(cursor, db)


# --------------------------------------------------
# SALES MANAGEMENT
# --------------------------------------------------

@app.route("/sales", methods=["GET", "POST"])
def sales():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:

        if request.method == "POST":

            product_id = request.form.get("product_id")
            quantity = request.form.get("quantity")
            selling_price = request.form.get("selling_price")
            sale_date = request.form.get("sale_date")

            try:

                product_id = int(product_id)
                quantity = int(quantity)
                selling_price = float(selling_price)

                if quantity <= 0 or selling_price <= 0:
                    raise ValueError

                selected_date = datetime.strptime(
                    sale_date, "%Y-%m-%d"
                ).date()

                if selected_date > datetime.today().date():

                    flash(
                        "Sale date cannot be in the future.",
                        "error"
                    )

                    return redirect(url_for("sales"))

            except (ValueError, TypeError):

                flash("Please enter valid sales details.", "error")
                return redirect(url_for("sales"))

            cursor.execute("""
                SELECT current_stock
                FROM products
                WHERE product_id = %s
                FOR UPDATE
            """, (product_id,))

            product = cursor.fetchone()

            if not product:
                flash("Product not found.", "error")
                return redirect(url_for("sales"))

            if product["current_stock"] < quantity:
                flash("Insufficient stock available.", "error")
                return redirect(url_for("sales"))

            total_amount = quantity * selling_price

            cursor.execute("""
                INSERT INTO sales (
                    product_id,
                    quantity_sold,
                    selling_price,
                    total_amount,
                    sale_date
                )
                VALUES (%s, %s, %s, %s, %s)
            """, (
                product_id,
                quantity,
                selling_price,
                total_amount,
                sale_date
            ))

            cursor.execute("""
                UPDATE products
                SET current_stock = current_stock - %s
                WHERE product_id = %s
            """, (quantity, product_id))

            cursor.execute("""
                INSERT INTO stock_movements (
                    product_id,
                    movement_type,
                    quantity,
                    movement_date,
                    remarks
                )
                VALUES (%s, 'OUT', %s, %s, %s)
            """, (
                product_id,
                quantity,
                sale_date,
                "Stock reduced through sales"
            ))

            db.commit()

            flash("Sale recorded successfully!", "success")
            return redirect(url_for("sales"))

        cursor.execute("""
            SELECT product_id, product_name, current_stock
            FROM products
            ORDER BY product_name
        """)

        products = cursor.fetchall()

        cursor.execute("""
            SELECT
                COUNT(*) AS total_transactions,
                COALESCE(SUM(quantity_sold), 0) AS total_items_sold,
                COALESCE(SUM(total_amount), 0) AS total_revenue
            FROM sales
        """)

        sales_summary = cursor.fetchone()

        cursor.execute("""
            SELECT
                s.sale_id,
                p.product_name,
                s.quantity_sold,
                s.selling_price,
                s.total_amount,
                s.sale_date
            FROM sales s
            JOIN products p
                ON s.product_id = p.product_id
            ORDER BY s.sale_date DESC, s.sale_id DESC
            LIMIT 100
        """)

        sales_history = cursor.fetchall()

        return render_template(
            "sales.html",
            products=products,
            sales_summary=sales_summary,
            sales_history=sales_history,
            now_date=datetime.today().strftime("%Y-%m-%d")
        )

    except Exception:

        db.rollback()
        print("Sales Error:", traceback.format_exc())
        return "Error processing sales. Check the terminal."

    finally:
        close_database(cursor, db)


# --------------------------------------------------
# REPORTS AND ANALYTICS
# --------------------------------------------------

@app.route("/reports")
def reports():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:

        cursor.execute("""
            SELECT COUNT(*) AS total_products
            FROM products
        """)

        total_products = cursor.fetchone()["total_products"] or 0

        cursor.execute("""
            SELECT COALESCE(SUM(quantity_sold), 0) AS total_sales
            FROM sales
        """)

        total_sales = cursor.fetchone()["total_sales"] or 0

        cursor.execute("""
            SELECT COALESCE(
                SUM(current_stock * unit_price), 0
            ) AS inventory_value
            FROM products
        """)

        inventory_value = float(
            cursor.fetchone()["inventory_value"] or 0
        )

        cursor.execute("""
            SELECT COUNT(*) AS reorder_items
            FROM products
            WHERE current_stock <= minimum_stock
        """)

        reorder_items = cursor.fetchone()["reorder_items"] or 0

        cursor.execute("""
            SELECT
                p.product_name,
                p.current_stock,
                p.minimum_stock,
                p.unit_price,
                (p.current_stock * p.unit_price) AS stock_value,
                c.category_name
            FROM products p
            LEFT JOIN categories c
                ON p.category_id = c.category_id
            ORDER BY p.product_name
        """)

        inventory_report = cursor.fetchall()

        cursor.execute("""
            SELECT
                s.sale_date,
                p.product_name,
                s.quantity_sold,
                s.selling_price,
                s.total_amount
            FROM sales s
            LEFT JOIN products p
                ON s.product_id = p.product_id
            ORDER BY s.sale_date DESC
        """)

        sales_report = cursor.fetchall()

        cursor.execute("""
            SELECT
                p.product_name,
                COALESCE(SUM(s.quantity_sold), 0)
                    AS total_demand
            FROM products p
            LEFT JOIN sales s
                ON p.product_id = s.product_id
            GROUP BY
                p.product_id,
                p.product_name
            ORDER BY total_demand DESC
        """)

        demand_report = cursor.fetchall()

        inventory_insights = []

        for product in inventory_report:

            stock = int(product["current_stock"] or 0)
            minimum = int(product["minimum_stock"] or 0)

            if stock == 0:

                inventory_insights.append({
                    "title": "Out of Stock",
                    "message": (
                        product["product_name"]
                        + " is currently out of stock."
                    )
                })

            elif stock <= minimum:

                inventory_insights.append({
                    "title": "Low Stock Alert",
                    "message": (
                        product["product_name"]
                        + " has reached its minimum stock level."
                    )
                })

            else:

                inventory_insights.append({
                    "title": "Healthy Inventory",
                    "message": (
                        product["product_name"]
                        + " has sufficient stock available."
                    )
                })

        return render_template(
            "reports.html",
            total_products=total_products,
            total_sales=total_sales,
            inventory_value=inventory_value,
            reorder_items=reorder_items,
            inventory_report=inventory_report,
            sales_report=sales_report,
            demand_report=demand_report,
            inventory_insights=inventory_insights
        )

    except Exception:

        print("Reports Error:", traceback.format_exc())
        return "Error loading reports. Check the terminal."

    finally:
        close_database(cursor, db)


# --------------------------------------------------
# PRODUCT MANAGEMENT
# --------------------------------------------------

@app.route("/products", methods=["GET", "POST"])
def products():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:

        if request.method == "POST":

            product_name = request.form.get("product_name")
            category_id = request.form.get("category_id") or None
            supplier_id = request.form.get("supplier_id") or None
            unit_price = request.form.get("unit_price")
            current_stock = request.form.get("current_stock")
            minimum_stock = request.form.get("minimum_stock")

            try:

                unit_price = float(unit_price)
                current_stock = int(current_stock)
                minimum_stock = int(minimum_stock)

                if (
                    not product_name
                    or unit_price < 0
                    or current_stock < 0
                    or minimum_stock < 0
                ):
                    raise ValueError

            except (ValueError, TypeError):

                flash("Please enter valid product details.", "error")
                return redirect(url_for("products"))

            cursor.execute("""
                INSERT INTO products (
                    product_name,
                    category_id,
                    supplier_id,
                    unit_price,
                    current_stock,
                    minimum_stock
                )
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (
                product_name,
                category_id,
                supplier_id,
                unit_price,
                current_stock,
                minimum_stock
            ))

            db.commit()

            flash("Product added successfully!", "success")
            return redirect(url_for("products"))

        cursor.execute("""
            SELECT
                p.*,
                c.category_name,
                s.supplier_name
            FROM products p
            LEFT JOIN categories c
                ON p.category_id = c.category_id
            LEFT JOIN suppliers s
                ON p.supplier_id = s.supplier_id
            ORDER BY p.product_id DESC
        """)

        product_list = cursor.fetchall()

        cursor.execute("""
            SELECT *
            FROM categories
            ORDER BY category_name
        """)

        categories = cursor.fetchall()

        cursor.execute("""
            SELECT *
            FROM suppliers
            ORDER BY supplier_name
        """)

        suppliers = cursor.fetchall()

        return render_template(
            "products.html",
            products=product_list,
            categories=categories,
            suppliers=suppliers
        )

    except IntegrityError:

        db.rollback()
        flash(
            "Product could not be added. Check the selected category or supplier.",
            "error"
        )

        return redirect(url_for("products"))

    except Exception:

        db.rollback()
        print("Product Error:", traceback.format_exc())
        return "Error loading product management."

    finally:
        close_database(cursor, db)


# --------------------------------------------------
# EDIT PRODUCT
# --------------------------------------------------

@app.route("/products/edit/<int:product_id>", methods=["GET", "POST"])
def edit_product(product_id):

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:

        if request.method == "POST":

            product_name = request.form.get("product_name")
            category_id = request.form.get("category_id") or None
            supplier_id = request.form.get("supplier_id") or None

            try:

                unit_price = float(request.form.get("unit_price"))
                current_stock = int(request.form.get("current_stock"))
                minimum_stock = int(request.form.get("minimum_stock"))

                if (
                    not product_name
                    or unit_price < 0
                    or current_stock < 0
                    or minimum_stock < 0
                ):
                    raise ValueError

            except (ValueError, TypeError):

                flash("Please enter valid product details.", "error")

                return redirect(
                    url_for("edit_product", product_id=product_id)
                )

            cursor.execute("""
                UPDATE products
                SET
                    product_name = %s,
                    category_id = %s,
                    supplier_id = %s,
                    unit_price = %s,
                    current_stock = %s,
                    minimum_stock = %s
                WHERE product_id = %s
            """, (
                product_name,
                category_id,
                supplier_id,
                unit_price,
                current_stock,
                minimum_stock,
                product_id
            ))

            db.commit()

            flash("Product updated successfully!", "success")
            return redirect(url_for("products"))

        cursor.execute("""
            SELECT *
            FROM products
            WHERE product_id = %s
        """, (product_id,))

        product = cursor.fetchone()

        if not product:
            flash("Product not found.", "error")
            return redirect(url_for("products"))

        cursor.execute("SELECT * FROM categories ORDER BY category_name")
        categories = cursor.fetchall()

        cursor.execute("SELECT * FROM suppliers ORDER BY supplier_name")
        suppliers = cursor.fetchall()

        return render_template(
            "edit_product.html",
            product=product,
            categories=categories,
            suppliers=suppliers
        )

    except Exception:

        db.rollback()
        print("Edit Product Error:", traceback.format_exc())
        return "Error editing product."

    finally:
        close_database(cursor, db)


# --------------------------------------------------
# DELETE PRODUCT
# --------------------------------------------------

@app.route(
    "/products/delete/<int:product_id>",
    methods=["POST"]
)
def delete_product(product_id):

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor()

    try:

        cursor.execute("""
            DELETE FROM products
            WHERE product_id = %s
        """, (product_id,))

        db.commit()

        flash("Product deleted successfully!", "success")

    except IntegrityError:

        db.rollback()

        flash(
            "This product cannot be deleted because it has related records.",
            "error"
        )

    except Exception:

        db.rollback()
        print("Delete Product Error:", traceback.format_exc())
        flash("Unable to delete product.", "error")

    finally:
        close_database(cursor, db)

    return redirect(url_for("products"))


# --------------------------------------------------
# CATEGORY MANAGEMENT
# --------------------------------------------------

@app.route("/categories", methods=["GET", "POST"])
def categories():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = None

    try:

        cursor = db.cursor(dictionary=True)

        if request.method == "POST":

            category_name = request.form.get(
                "category_name", ""
            ).strip()

            description = request.form.get(
                "description", ""
            ).strip()

            if not category_name:
                flash("Category name is required!", "error")
                return redirect(url_for("categories"))

            cursor.execute("""
                INSERT INTO categories (
                    category_name,
                    description
                )
                VALUES (%s, %s)
            """, (
                category_name,
                description
            ))

            db.commit()

            flash("Category added successfully!", "success")
            return redirect(url_for("categories"))

        cursor.execute("""
            SELECT
                category_id,
                category_name,
                description
            FROM categories
            ORDER BY category_id DESC
        """)

        categories_list = cursor.fetchall()

        return render_template(
            "categories.html",
            categories=categories_list
        )

    except Exception as e:

        db.rollback()
        print("CATEGORY ERROR:", traceback.format_exc())

        flash("Category operation failed: " + str(e), "error")
        return redirect(url_for("categories"))

    finally:
        close_database(cursor, db)


# --------------------------------------------------
# EDIT CATEGORY
# --------------------------------------------------

@app.route(
    "/categories/edit/<int:category_id>",
    methods=["GET", "POST"]
)
def edit_category(category_id):

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = None

    try:

        cursor = db.cursor(dictionary=True)

        if request.method == "POST":

            category_name = request.form.get(
                "category_name", ""
            ).strip()

            description = request.form.get(
                "description", ""
            ).strip()

            if not category_name:
                flash("Category name is required!", "error")
                return redirect(url_for(
                    "edit_category",
                    category_id=category_id
                ))

            cursor.execute("""
                UPDATE categories
                SET
                    category_name = %s,
                    description = %s
                WHERE category_id = %s
            """, (
                category_name,
                description,
                category_id
            ))

            db.commit()

            flash("Category updated successfully!", "success")
            return redirect(url_for("categories"))

        cursor.execute("""
            SELECT *
            FROM categories
            WHERE category_id = %s
        """, (category_id,))

        category = cursor.fetchone()

        if not category:
            flash("Category not found!", "error")
            return redirect(url_for("categories"))

        return render_template(
            "edit_category.html",
            category=category
        )

    except Exception as e:

        db.rollback()
        print("EDIT CATEGORY ERROR:", traceback.format_exc())

        flash("Unable to update category: " + str(e), "error")
        return redirect(url_for("categories"))

    finally:
        close_database(cursor, db)


# --------------------------------------------------
# DELETE CATEGORY
# --------------------------------------------------

@app.route(
    "/categories/delete/<int:category_id>",
    methods=["POST"]
)
def delete_category(category_id):

    db = get_db_connection()

    if db is None:
        flash("Database connection failed!", "error")
        return redirect(url_for("categories"))

    cursor = None

    try:

        cursor = db.cursor()

        cursor.execute("""
            DELETE FROM categories
            WHERE category_id = %s
        """, (category_id,))

        if cursor.rowcount == 0:
            db.rollback()
            flash("Category not found!", "error")
        else:
            db.commit()
            flash("Category deleted successfully!", "success")

    except IntegrityError:

        db.rollback()

        flash(
            "This category is linked to existing products and cannot be deleted.",
            "error"
        )

    except Exception as e:

        db.rollback()
        print("DELETE CATEGORY ERROR:", traceback.format_exc())

        flash("Unable to delete category: " + str(e), "error")

    finally:
        close_database(cursor, db)

    return redirect(url_for("categories"))


# --------------------------------------------------
# SUPPLIER MANAGEMENT
# --------------------------------------------------

@app.route("/suppliers", methods=["GET", "POST"])
def suppliers():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:

        if request.method == "POST":

            supplier_name = request.form.get("supplier_name")
            contact_person = request.form.get("contact_person")
            phone = request.form.get("phone")
            email = request.form.get("email")
            address = request.form.get("address")

            delivery_lead_time = request.form.get(
                "delivery_lead_time"
            )

            try:

                delivery_lead_time = int(delivery_lead_time)

                if not supplier_name or delivery_lead_time < 0:
                    raise ValueError

            except (ValueError, TypeError):

                flash("Please enter valid supplier details.", "error")
                return redirect(url_for("suppliers"))

            cursor.execute("""
                INSERT INTO suppliers (
                    supplier_name,
                    contact_person,
                    phone,
                    email,
                    address,
                    delivery_lead_time
                )
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (
                supplier_name,
                contact_person,
                phone,
                email,
                address,
                delivery_lead_time
            ))

            db.commit()

            flash("Supplier added successfully!", "success")
            return redirect(url_for("suppliers"))

        cursor.execute("""
            SELECT *
            FROM suppliers
            ORDER BY supplier_id DESC
        """)

        supplier_list = cursor.fetchall()

        return render_template(
            "suppliers.html",
            suppliers=supplier_list
        )

    except IntegrityError:

        db.rollback()
        flash("Supplier details already exist.", "error")
        return redirect(url_for("suppliers"))

    except Exception:

        db.rollback()
        print("Supplier Error:", traceback.format_exc())
        return "Error loading suppliers."

    finally:
        close_database(cursor, db)


# --------------------------------------------------
# EDIT SUPPLIER
# --------------------------------------------------

@app.route(
    "/suppliers/edit/<int:supplier_id>",
    methods=["GET", "POST"]
)
def edit_supplier(supplier_id):

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:

        if request.method == "POST":

            supplier_name = request.form.get("supplier_name")
            contact_person = request.form.get("contact_person")
            phone = request.form.get("phone")
            email = request.form.get("email")
            address = request.form.get("address")

            try:

                delivery_lead_time = int(
                    request.form.get("delivery_lead_time")
                )

                if not supplier_name or delivery_lead_time < 0:
                    raise ValueError

            except (ValueError, TypeError):

                flash("Please enter valid supplier details.", "error")

                return redirect(
                    url_for("edit_supplier", supplier_id=supplier_id)
                )

            cursor.execute("""
                UPDATE suppliers
                SET
                    supplier_name = %s,
                    contact_person = %s,
                    phone = %s,
                    email = %s,
                    address = %s,
                    delivery_lead_time = %s
                WHERE supplier_id = %s
            """, (
                supplier_name,
                contact_person,
                phone,
                email,
                address,
                delivery_lead_time,
                supplier_id
            ))

            db.commit()

            flash("Supplier updated successfully!", "success")
            return redirect(url_for("suppliers"))

        cursor.execute("""
            SELECT *
            FROM suppliers
            WHERE supplier_id = %s
        """, (supplier_id,))

        supplier = cursor.fetchone()

        if not supplier:
            flash("Supplier not found.", "error")
            return redirect(url_for("suppliers"))

        return render_template(
            "edit_supplier.html",
            supplier=supplier
        )

    except Exception:

        db.rollback()
        print("Edit Supplier Error:", traceback.format_exc())
        return "Error editing supplier."

    finally:
        close_database(cursor, db)


# --------------------------------------------------
# DELETE SUPPLIER
# --------------------------------------------------

@app.route(
    "/suppliers/delete/<int:supplier_id>",
    methods=["POST"]
)
def delete_supplier(supplier_id):

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor()

    try:

        cursor.execute("""
            DELETE FROM suppliers
            WHERE supplier_id = %s
        """, (supplier_id,))

        db.commit()

        flash("Supplier deleted successfully!", "success")

    except IntegrityError:

        db.rollback()

        flash(
            "This supplier is assigned to products and cannot be deleted.",
            "error"
        )

    except Exception:

        db.rollback()
        print("Delete Supplier Error:", traceback.format_exc())
        flash("Unable to delete supplier.", "error")

    finally:
        close_database(cursor, db)

    return redirect(url_for("suppliers"))


# --------------------------------------------------
# RUN APPLICATION
# --------------------------------------------------

if __name__ == "__main__":
    app.run(debug=True)