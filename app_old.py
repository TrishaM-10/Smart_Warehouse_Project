from flask import (
    Flask, render_template, request, redirect,
    url_for, flash, session
)

from database.db_connection import get_db_connection
from mysql.connector import IntegrityError

from datetime import timedelta, datetime

from auth import auth_bp

from ml_model.prediction_routes import prediction_bp
from ml_model.inventory_health import inventory_health_bp
from ml_model.inventory_risk import inventory_risk_bp
from ml_model.reorder_recommendations import reorder_bp
from ml_model.supplier_risk import supplier_risk_bp
from ml_model.demand_simulation import simulation_bp

from user_management import user_management_bp

import math


# ---------------- FLASK CONFIGURATION ----------------

app = Flask(__name__)

app.secret_key = "warehouse-development-key"

app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(minutes=15)
app.config['SESSION_REFRESH_EACH_REQUEST'] = False


# ---------------- REGISTER BLUEPRINTS ----------------

app.register_blueprint(auth_bp)

app.register_blueprint(prediction_bp)
app.register_blueprint(inventory_health_bp)
app.register_blueprint(inventory_risk_bp)
app.register_blueprint(reorder_bp)
app.register_blueprint(supplier_risk_bp)
app.register_blueprint(simulation_bp)

app.register_blueprint(user_management_bp)


# ---------------- LOGIN AND ROLE SECURITY ----------------

@app.before_request
def protect_website():

    endpoint = request.endpoint

    if endpoint is None:
        return

    if (
        endpoint.startswith('auth.')
        or endpoint == 'static'
    ):
        return

    if not session.get('user_id'):

        flash("Please login to continue.", "error")

        return redirect(url_for('auth.login'))

    last_activity = session.get('last_activity')

    if last_activity:

        elapsed = (
            datetime.now().timestamp() - last_activity
        )

        if elapsed > 15 * 60:

            session.clear()

            flash(
                "Your session expired due to inactivity. Please login again.",
                "error"
            )

            return redirect(url_for('auth.login'))

    session['last_activity'] = datetime.now().timestamp()

    if session.get('role') == 'Staff':

        if request.blueprint is not None:

            flash(
                "This section is available only to Admin.",
                "error"
            )

            return redirect(url_for('dashboard'))

        admin_only_endpoints = [
            'categories',
            'edit_category',
            'delete_category',
            'edit_product',
            'delete_product',
            'edit_supplier',
            'delete_supplier',
            'reports',
            'reorder',
        ]

        if endpoint in admin_only_endpoints:

            flash(
                "Admin permission required.",
                "error"
            )

            return redirect(url_for('dashboard'))

        if endpoint == 'products' and request.method == 'POST':

            flash(
                "Only Admin can add products.",
                "error"
            )

            return redirect(url_for('products'))

        if endpoint == 'suppliers' and request.method == 'POST':

            flash(
                "Only Admin can add suppliers.",
                "error"
            )

            return redirect(url_for('suppliers'))


# ---------------- DASHBOARD ----------------

@app.route('/')
def dashboard():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:
        # Basic product summary
        cursor.execute("SELECT COUNT(*) AS total_products FROM products")
        total_products = cursor.fetchone()['total_products']

        cursor.execute("""
            SELECT COUNT(*) AS low_stock_items
            FROM products
            WHERE current_stock <= minimum_stock
        """)
        low_stock_items = cursor.fetchone()['low_stock_items']

        cursor.execute("""
            SELECT COALESCE(SUM(current_stock), 0) AS total_stock_units
            FROM products
        """)
        total_stock_units = cursor.fetchone()['total_stock_units']

        cursor.execute("""
            SELECT COALESCE(SUM(current_stock * unit_price), 0) AS inventory_value
            FROM products
        """)
        inventory_value = float(cursor.fetchone()['inventory_value'] or 0)

        # Stock movements
        cursor.execute("""
            SELECT COALESCE(SUM(quantity), 0) AS stock_in
            FROM stock_movements WHERE movement_type = 'IN'
        """)
        stock_in = cursor.fetchone()['stock_in']

        cursor.execute("""
            SELECT COALESCE(SUM(quantity), 0) AS stock_out
            FROM stock_movements WHERE movement_type = 'OUT'
        """)
        stock_out = cursor.fetchone()['stock_out']

        # Expiring products
        cursor.execute("""
            SELECT COUNT(DISTINCT product_id) AS expiring_products
            FROM product_batches
            WHERE expiry_date BETWEEN CURDATE()
            AND DATE_ADD(CURDATE(), INTERVAL 30 DAY)
        """)
        expiring_products = cursor.fetchone()['expiring_products']

        reorder_required = low_stock_items

        # Last 30 days' sales data for each product
        cursor.execute("""
            SELECT
                p.product_id,
                p.product_name,
                p.current_stock,
                p.minimum_stock,
                p.unit_price,
                COALESCE(s.delivery_lead_time, 0) AS lead_time,
                COALESCE(sd.total_sales, 0) AS total_sales,
                COALESCE(sd.sales_days, 0) AS sales_days
            FROM products p
            LEFT JOIN suppliers s ON p.supplier_id = s.supplier_id
            LEFT JOIN (
                SELECT
                    product_id,
                    SUM(quantity_sold) AS total_sales,
                    COUNT(DISTINCT DATE(sale_date)) AS sales_days
                FROM sales
                WHERE sale_date >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                GROUP BY product_id
            ) sd ON p.product_id = sd.product_id
        """)
        products = cursor.fetchall()

        total_sales = sum(float(p['total_sales'] or 0) for p in products)
        # Historical estimate, not the Random Forest model forecast
        predicted_demand = round((total_sales / 30) * 7, 2)

        # Recent stock activity
        cursor.execute("""
            SELECT p.product_name, sm.movement_type, sm.quantity, sm.movement_date
            FROM stock_movements sm
            JOIN products p ON sm.product_id = p.product_id
            ORDER BY sm.movement_date DESC, sm.movement_id DESC
            LIMIT 5
        """)
        recent_activities = cursor.fetchall()

        # Inventory alerts
        low_stock_alert = low_stock_items
        cursor.execute("""
            SELECT COUNT(*) AS count
            FROM products
            WHERE current_stock > minimum_stock * 3
        """)
        overstock_alert = cursor.fetchone()['count']
        expiry_alert = expiring_products

        # Inventory health score: only products with at least 7 sales days
        health_scores = []
        for product in products:
            if int(product['sales_days'] or 0) < 7:
                continue
            stock = float(product['current_stock'] or 0)
            minimum = float(product['minimum_stock'] or 0)
            lead_time = float(product['lead_time'] or 0)
            daily_demand = float(product['total_sales'] or 0) / 30
            required_stock = max(minimum, daily_demand * (lead_time + 3), 1)
            health_scores.append(min((stock / required_stock) * 100, 100))

        inventory_health_score = (
            round(sum(health_scores) / len(health_scores), 1)
            if health_scores else 0
        )
        if inventory_health_score >= 80:
            health_status = "Healthy"
        elif inventory_health_score >= 50:
            health_status = "Moderate"
        else:
            health_status = "Critical"

        # Stockout risk
        high_stockout_risk = 0
        medium_stockout_risk = 0
        for product in products:
            if int(product['sales_days'] or 0) < 7:
                continue
            stock = float(product['current_stock'] or 0)
            lead_time = float(product['lead_time'] or 0)
            daily_demand = float(product['total_sales'] or 0) / 30
            if stock <= 0:
                high_stockout_risk += 1
            elif daily_demand > 0:
                days_of_stock = stock / daily_demand
                if days_of_stock <= lead_time:
                    high_stockout_risk += 1
                elif days_of_stock <= lead_time + 3:
                    medium_stockout_risk += 1

        # Smart reorder summary
        reorder_recommended_count = 0
        total_recommended_quantity = 0
        estimated_reorder_cost = 0
        for product in products:
            if int(product['sales_days'] or 0) < 7:
                continue
            stock = float(product['current_stock'] or 0)
            minimum = float(product['minimum_stock'] or 0)
            price = float(product['unit_price'] or 0)
            lead_time = float(product['lead_time'] or 0)
            daily_demand = float(product['total_sales'] or 0) / 30
            reorder_point = max(minimum, math.ceil(daily_demand * (lead_time + 3)))
            target_stock = max(minimum, math.ceil(daily_demand * (lead_time + 7)))
            recommended_quantity = max(0, math.ceil(target_stock - stock))
            if recommended_quantity > 0:
                reorder_recommended_count += 1
                total_recommended_quantity += recommended_quantity
                estimated_reorder_cost += recommended_quantity * price

        estimated_reorder_cost = round(estimated_reorder_cost, 2)

        # Supplier risk: exclude suppliers with no assigned products
        cursor.execute("""
            SELECT s.supplier_id,
                   s.delivery_lead_time,
                   COUNT(DISTINCT p.product_id) AS products_supplied
            FROM suppliers s
            LEFT JOIN products p ON s.supplier_id = p.supplier_id
            GROUP BY s.supplier_id, s.delivery_lead_time
        """)
        supplier_data = cursor.fetchall()
        low_supplier_risk = 0
        medium_supplier_risk = 0
        high_supplier_risk = 0

        assigned_suppliers = [
            supplier for supplier in supplier_data
            if int(supplier['products_supplied'] or 0) > 0
        ]
        for supplier in assigned_suppliers:
            lead_time = int(supplier['delivery_lead_time'] or 0)
            products_supplied = int(supplier['products_supplied'] or 0)
            lead_score = 20 if lead_time <= 3 else 40 if lead_time <= 6 else 70
            dependency_score = 10 if products_supplied <= 1 else 20 if products_supplied <= 3 else 30
            risk_score = lead_score + dependency_score
            if risk_score <= 40:
                low_supplier_risk += 1
            elif risk_score <= 65:
                medium_supplier_risk += 1
            else:
                high_supplier_risk += 1

        total_suppliers = len(assigned_suppliers)

        return render_template(
            'dashboard.html',
            total_products=total_products,
            low_stock_items=low_stock_items,
            predicted_demand=predicted_demand,
            reorder_required=reorder_required,
            total_stock_units=total_stock_units,
            stock_in=stock_in,
            stock_out=stock_out,
            expiring_products=expiring_products,
            inventory_value=inventory_value,
            recent_activities=recent_activities,
            low_stock_alert=low_stock_alert,
            overstock_alert=overstock_alert,
            expiry_alert=expiry_alert,
            inventory_health_score=inventory_health_score,
            health_status=health_status,
            high_stockout_risk=high_stockout_risk,
            medium_stockout_risk=medium_stockout_risk,
            reorder_recommended_count=reorder_recommended_count,
            total_recommended_quantity=total_recommended_quantity,
            estimated_reorder_cost=estimated_reorder_cost,
            total_suppliers=total_suppliers,
            low_supplier_risk=low_supplier_risk,
            medium_supplier_risk=medium_supplier_risk,
            high_supplier_risk=high_supplier_risk
        )

    except Exception as error:
        print("Dashboard Error:", repr(error))
        return "Unable to load dashboard. Check terminal."

    finally:
        cursor.close()
        db.close()


# ---------------- INVENTORY MANAGEMENT ----------------

@app.route('/inventory', methods=['GET', 'POST'])
def inventory():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        try:

            product_id = int(request.form['product_id'])
            movement_type = request.form['movement_type']
            quantity = int(request.form['quantity'])
            remarks = request.form.get('remarks', '')

            if quantity <= 0 or movement_type not in ['IN', 'OUT']:
                raise ValueError("Enter valid stock details.")

            cursor.execute(
                "SELECT current_stock FROM products WHERE product_id=%s",
                (product_id,)
            )

            product = cursor.fetchone()

            if not product:
                raise ValueError("Product not found.")

            current_stock = product['current_stock'] or 0

            if movement_type == 'OUT':

                if quantity > current_stock:
                    raise ValueError("Insufficient stock available!")

                new_stock = current_stock - quantity

            else:

                new_stock = current_stock + quantity

            cursor.execute("""
                UPDATE products
                SET current_stock=%s
                WHERE product_id=%s
            """, (new_stock, product_id))

            cursor.execute("""
                INSERT INTO stock_movements
                (product_id, movement_type, quantity, remarks)
                VALUES (%s, %s, %s, %s)
            """, (product_id, movement_type, quantity, remarks))

            db.commit()

            flash("Stock updated successfully!", "success")

        except ValueError as error:

            db.rollback()
            flash(str(error), "error")

        except Exception as error:

            db.rollback()
            print("Stock Error:", error)
            flash("Unable to update stock.", "error")

        finally:

            cursor.close()
            db.close()

        return redirect(url_for('inventory'))

    cursor.execute("""
        SELECT product_id, product_name, current_stock
        FROM products
        ORDER BY product_name
    """)

    products = cursor.fetchall()

    cursor.execute("""
        SELECT sm.*, p.product_name
        FROM stock_movements sm
        JOIN products p ON sm.product_id=p.product_id
        ORDER BY sm.movement_date DESC
    """)

    movements = cursor.fetchall()

    cursor.close()
    db.close()

    return render_template(
        'inventory.html',
        products=products,
        movements=movements
    )


# ---------------- SALES MANAGEMENT ----------------

@app.route('/sales', methods=['GET', 'POST'])
def sales():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        try:

            product_id = int(request.form['product_id'])
            quantity = int(request.form['quantity'])
            selling_price = float(request.form['selling_price'])
            sale_date = request.form['sale_date']

            if quantity <= 0 or selling_price <= 0:
                raise ValueError("Enter valid quantity and selling price.")

            cursor.execute("""
                SELECT product_name, current_stock
                FROM products
                WHERE product_id=%s
                FOR UPDATE
            """, (product_id,))

            product = cursor.fetchone()

            if not product:
                raise ValueError("Product not found.")

            current_stock = product['current_stock'] or 0

            if quantity > current_stock:

                raise ValueError(
                    f"Insufficient stock! Available quantity: {current_stock}"
                )

            total_amount = quantity * selling_price
            new_stock = current_stock - quantity

            cursor.execute("""
                INSERT INTO sales
                (product_id, quantity_sold, selling_price,
                 total_amount, sale_date)
                VALUES (%s, %s, %s, %s, %s)
            """, (
                product_id, quantity, selling_price,
                total_amount, sale_date
            ))

            cursor.execute("""
                UPDATE products
                SET current_stock=%s
                WHERE product_id=%s
            """, (new_stock, product_id))

            cursor.execute("""
                INSERT INTO stock_movements
                (product_id, movement_type, quantity, remarks)
                VALUES (%s, 'OUT', %s, %s)
            """, (
                product_id,
                quantity,
                "Stock deducted through sales"
            ))

            db.commit()

            flash(
                "Sale recorded and stock updated successfully!",
                "success"
            )

        except ValueError as error:

            db.rollback()
            flash(str(error), "error")

        except Exception as error:

            db.rollback()
            print("Sales Error:", error)
            flash("Unable to record sale.", "error")

        finally:

            cursor.close()
            db.close()

        return redirect(url_for('sales'))

    cursor.execute("""
        SELECT product_id, product_name, current_stock, unit_price
        FROM products
        ORDER BY product_name
    """)

    products = cursor.fetchall()

    cursor.execute("""
        SELECT s.*, p.product_name
        FROM sales s
        JOIN products p ON s.product_id=p.product_id
        ORDER BY s.sale_date DESC, s.sale_id DESC
    """)

    sales_history = cursor.fetchall()

    cursor.execute("""
        SELECT
            COUNT(*) AS total_transactions,
            COALESCE(SUM(quantity_sold), 0) AS total_items_sold,
            COALESCE(SUM(total_amount), 0) AS total_revenue
        FROM sales
    """)

    sales_summary = cursor.fetchone()

    cursor.close()
    db.close()

    return render_template(
        'sales.html',
        products=products,
        sales_history=sales_history,
        sales_summary=sales_summary
    )


# ---------------- REPORTS & ANALYTICS ----------------

@app.route('/reports')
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

        total_products = cursor.fetchone()['total_products']

        cursor.execute("""
            SELECT COALESCE(SUM(quantity_sold), 0) AS total_sales
            FROM sales
        """)

        total_sales = cursor.fetchone()['total_sales']

        cursor.execute("""
            SELECT COALESCE(
                SUM(current_stock * unit_price), 0
            ) AS inventory_value
            FROM products
        """)

        inventory_value = cursor.fetchone()['inventory_value']

        cursor.execute("""
            SELECT COUNT(*) AS reorder_items
            FROM products
            WHERE current_stock <= minimum_stock
        """)

        reorder_items = cursor.fetchone()['reorder_items']

        cursor.execute("""
            SELECT
                p.product_name,
                c.category_name,
                p.current_stock,
                p.minimum_stock,
                p.unit_price,
                (p.current_stock * p.unit_price) AS stock_value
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
            JOIN products p
            ON s.product_id = p.product_id
            ORDER BY s.sale_date DESC, s.sale_id DESC
        """)

        sales_report = cursor.fetchall()

        cursor.execute("""
            SELECT
                p.product_name,
                COALESCE(SUM(s.quantity_sold), 0) AS total_demand
            FROM products p
            LEFT JOIN sales s
            ON p.product_id = s.product_id
            GROUP BY p.product_id, p.product_name
            ORDER BY total_demand DESC
        """)

        demand_report = cursor.fetchall()

        cursor.execute("""
            SELECT
                COUNT(*) AS total_products,

                SUM(
                    CASE
                        WHEN current_stock = 0 THEN 1
                        ELSE 0
                    END
                ) AS out_of_stock,

                SUM(
                    CASE
                        WHEN current_stock > 0
                        AND current_stock <= minimum_stock
                        THEN 1
                        ELSE 0
                    END
                ) AS low_stock,

                SUM(
                    CASE
                        WHEN current_stock > minimum_stock
                        THEN 1
                        ELSE 0
                    END
                ) AS healthy_stock

            FROM products
        """)

        stock_summary = cursor.fetchone()

        inventory_insights = []

        out_of_stock = stock_summary['out_of_stock'] or 0
        low_stock = stock_summary['low_stock'] or 0
        healthy_stock = stock_summary['healthy_stock'] or 0

        if out_of_stock > 0:

            inventory_insights.append({
                'title': 'Out of Stock Alert',
                'message': (
                    f'{out_of_stock} product(s) have completely run out '
                    'of stock. Immediate replenishment is recommended.'
                )
            })

        if low_stock > 0:

            inventory_insights.append({
                'title': 'Low Stock Alert',
                'message': (
                    f'{low_stock} product(s) are at or below their '
                    'minimum stock level.'
                )
            })

        if healthy_stock > 0:

            inventory_insights.append({
                'title': 'Healthy Inventory',
                'message': (
                    f'{healthy_stock} product(s) currently have stock '
                    'above their minimum stock level.'
                )
            })

        if total_products == 0:

            inventory_insights.append({
                'title': 'No Products Found',
                'message': 'Add products to start tracking warehouse performance.'
            })

        return render_template(
            'reports.html',
            total_products=total_products,
            total_sales=total_sales,
            inventory_value=inventory_value,
            reorder_items=reorder_items,
            inventory_report=inventory_report,
            sales_report=sales_report,
            demand_report=demand_report,
            inventory_insights=inventory_insights
        )

    except Exception as error:

        print("Reports Error:", error)

        return "Unable to generate reports."

    finally:

        cursor.close()
        db.close()


# ---------------- PRODUCT MANAGEMENT ----------------

@app.route('/products', methods=['GET', 'POST'])
def products():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        try:

            product_name = request.form.get(
                'product_name', ''
            ).strip()

            if not product_name:

                flash("Product name cannot be empty.", "error")

            else:

                cursor.execute("""
                    SELECT product_id
                    FROM products
                    WHERE LOWER(TRIM(product_name)) = LOWER(TRIM(%s))
                    LIMIT 1
                """, (product_name,))

                existing_product = cursor.fetchone()

                if existing_product:

                    flash(
                        "A product with this name already exists. "
                        "Please use a different name.",
                        "error"
                    )

                else:

                    cursor.execute("""
                        INSERT INTO products
                        (product_name, category_id, supplier_id,
                         unit_price, current_stock, minimum_stock)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (
                        product_name,
                        request.form['category_id'] or None,
                        request.form['supplier_id'] or None,
                        request.form['unit_price'],
                        request.form['current_stock'],
                        request.form['minimum_stock']
                    ))

                    db.commit()

                    flash("Product added successfully!", "success")

        except Exception as error:

            db.rollback()

            print("Product Error:", error)

            flash("Unable to add product.", "error")

        finally:

            cursor.close()
            db.close()

        return redirect(url_for('products'))

    cursor.execute("""
        SELECT p.*, c.category_name, s.supplier_name
        FROM products p
        LEFT JOIN categories c ON p.category_id=c.category_id
        LEFT JOIN suppliers s ON p.supplier_id=s.supplier_id
        ORDER BY p.product_id DESC
    """)

    product_list = cursor.fetchall()

    cursor.execute("""
        SELECT * FROM categories
        ORDER BY category_name
    """)

    categories = cursor.fetchall()

    cursor.execute("""
        SELECT * FROM suppliers
        ORDER BY supplier_name
    """)

    suppliers = cursor.fetchall()

    cursor.close()
    db.close()

    return render_template(
        'products.html',
        products=product_list,
        categories=categories,
        suppliers=suppliers
    )


# ---------------- EDIT PRODUCT ----------------

@app.route('/products/edit/<int:product_id>', methods=['GET', 'POST'])
def edit_product(product_id):

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        try:

            product_name = request.form.get(
                'product_name', ''
            ).strip()

            if not product_name:

                flash("Product name cannot be empty.", "error")

            else:

                cursor.execute("""
                    SELECT product_id
                    FROM products
                    WHERE LOWER(TRIM(product_name)) = LOWER(TRIM(%s))
                    AND product_id != %s
                    LIMIT 1
                """, (product_name, product_id))

                existing_product = cursor.fetchone()

                if existing_product:

                    flash(
                        "Another product with this name already exists.",
                        "error"
                    )

                else:

                    cursor.execute("""
                        UPDATE products
                        SET product_name=%s,
                            category_id=%s,
                            supplier_id=%s,
                            unit_price=%s,
                            current_stock=%s,
                            minimum_stock=%s
                        WHERE product_id=%s
                    """, (
                        product_name,
                        request.form['category_id'] or None,
                        request.form['supplier_id'] or None,
                        request.form['unit_price'],
                        request.form['current_stock'],
                        request.form['minimum_stock'],
                        product_id
                    ))

                    db.commit()

                    flash("Product updated successfully!", "success")

        except Exception as error:

            db.rollback()

            print("Edit Product Error:", error)

            flash("Unable to update product.", "error")

        finally:

            cursor.close()
            db.close()

        return redirect(url_for('products'))

    cursor.execute(
        "SELECT * FROM products WHERE product_id=%s",
        (product_id,)
    )

    product = cursor.fetchone()

    cursor.execute("SELECT * FROM categories")
    categories = cursor.fetchall()

    cursor.execute("SELECT * FROM suppliers")
    suppliers = cursor.fetchall()

    cursor.close()
    db.close()

    if not product:

        flash("Product not found.", "error")

        return redirect(url_for('products'))

    return render_template(
        'edit_product.html',
        product=product,
        categories=categories,
        suppliers=suppliers
    )


# ---------------- DELETE PRODUCT ----------------

@app.route('/products/delete/<int:product_id>', methods=['POST'])
def delete_product(product_id):

    db = get_db_connection()
    cursor = db.cursor()

    try:

        cursor.execute(
            "DELETE FROM products WHERE product_id=%s",
            (product_id,)
        )

        db.commit()

        flash("Product deleted successfully!", "success")

    except IntegrityError:

        db.rollback()

        flash(
            "Cannot delete a product with related records.",
            "error"
        )

    finally:

        cursor.close()
        db.close()

    return redirect(url_for('products'))


# ---------------- CATEGORY MANAGEMENT ----------------

@app.route('/categories', methods=['GET', 'POST'])
def categories():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        cursor.execute("""
            INSERT INTO categories (category_name, description)
            VALUES (%s, %s)
        """, (
            request.form['category_name'],
            request.form['description']
        ))

        db.commit()

        flash("Category added successfully!", "success")

        cursor.close()
        db.close()

        return redirect(url_for('categories'))

    cursor.execute(
        "SELECT * FROM categories ORDER BY category_id DESC"
    )

    category_list = cursor.fetchall()

    cursor.close()
    db.close()

    return render_template(
        'categories.html',
        categories=category_list
    )


@app.route('/categories/edit/<int:category_id>', methods=['GET', 'POST'])
def edit_category(category_id):

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        cursor.execute("""
            UPDATE categories
            SET category_name=%s, description=%s
            WHERE category_id=%s
        """, (
            request.form['category_name'],
            request.form['description'],
            category_id
        ))

        db.commit()

        flash("Category updated successfully!", "success")

        cursor.close()
        db.close()

        return redirect(url_for('categories'))

    cursor.execute(
        "SELECT * FROM categories WHERE category_id=%s",
        (category_id,)
    )

    category = cursor.fetchone()

    cursor.close()
    db.close()

    return render_template(
        'edit_category.html',
        category=category
    )


@app.route('/categories/delete/<int:category_id>', methods=['POST'])
def delete_category(category_id):

    db = get_db_connection()
    cursor = db.cursor()

    try:

        cursor.execute(
            "DELETE FROM categories WHERE category_id=%s",
            (category_id,)
        )

        db.commit()

        flash("Category deleted successfully!", "success")

    except IntegrityError:

        db.rollback()

        flash(
            "Cannot delete a category linked to products.",
            "error"
        )

    finally:

        cursor.close()
        db.close()

    return redirect(url_for('categories'))


# ---------------- SUPPLIER MANAGEMENT ----------------

@app.route('/suppliers', methods=['GET', 'POST'])
def suppliers():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        cursor.execute("""
            INSERT INTO suppliers
            (supplier_name, contact_person, phone, email,
             address, delivery_lead_time)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (
            request.form['supplier_name'],
            request.form['contact_person'],
            request.form['phone'],
            request.form['email'],
            request.form['address'],
            request.form['delivery_lead_time']
        ))

        db.commit()

        flash("Supplier added successfully!", "success")

        cursor.close()
        db.close()

        return redirect(url_for('suppliers'))

    cursor.execute(
        "SELECT * FROM suppliers ORDER BY supplier_id DESC"
    )

    supplier_list = cursor.fetchall()

    cursor.close()
    db.close()

    return render_template(
        'suppliers.html',
        suppliers=supplier_list
    )


@app.route('/suppliers/edit/<int:supplier_id>', methods=['GET', 'POST'])
def edit_supplier(supplier_id):

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        cursor.execute("""
            UPDATE suppliers
            SET supplier_name=%s,
                contact_person=%s,
                phone=%s,
                email=%s,
                address=%s,
                delivery_lead_time=%s
            WHERE supplier_id=%s
        """, (
            request.form['supplier_name'],
            request.form['contact_person'],
            request.form['phone'],
            request.form['email'],
            request.form['address'],
            request.form['delivery_lead_time'],
            supplier_id
        ))

        db.commit()

        flash("Supplier updated successfully!", "success")

        cursor.close()
        db.close()

        return redirect(url_for('suppliers'))

    cursor.execute(
        "SELECT * FROM suppliers WHERE supplier_id=%s",
        (supplier_id,)
    )

    supplier = cursor.fetchone()

    cursor.close()
    db.close()

    return render_template(
        'edit_supplier.html',
        supplier=supplier
    )


@app.route('/suppliers/delete/<int:supplier_id>', methods=['POST'])
def delete_supplier(supplier_id):

    db = get_db_connection()
    cursor = db.cursor()

    try:

        cursor.execute(
            "DELETE FROM suppliers WHERE supplier_id=%s",
            (supplier_id,)
        )

        db.commit()

        flash("Supplier deleted successfully!", "success")

    except IntegrityError:

        db.rollback()

        flash(
            "Cannot delete a supplier linked to products.",
            "error"
        )

    finally:

        cursor.close()
        db.close()

    return redirect(url_ffrom flask import (
    Flask, render_template, request, redirect,
    url_for, flash, session
)

from database.db_connection import get_db_connection
from mysql.connector import IntegrityError

from datetime import timedelta, datetime

from auth import auth_bp

from ml_model.prediction_routes import prediction_bp
from ml_model.inventory_health import inventory_health_bp
from ml_model.inventory_risk import inventory_risk_bp
from ml_model.reorder_recommendations import reorder_bp
from ml_model.supplier_risk import supplier_risk_bp
from ml_model.demand_simulation import simulation_bp

from user_management import user_management_bp

import math


# ---------------- FLASK CONFIGURATION ----------------

app = Flask(__name__)

app.secret_key = "warehouse-development-key"

app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(minutes=15)
app.config['SESSION_REFRESH_EACH_REQUEST'] = False


# ---------------- REGISTER BLUEPRINTS ----------------

app.register_blueprint(auth_bp)

app.register_blueprint(prediction_bp)
app.register_blueprint(inventory_health_bp)
app.register_blueprint(inventory_risk_bp)
app.register_blueprint(reorder_bp)
app.register_blueprint(supplier_risk_bp)
app.register_blueprint(simulation_bp)

app.register_blueprint(user_management_bp)


# ---------------- LOGIN AND ROLE SECURITY ----------------

@app.before_request
def protect_website():

    endpoint = request.endpoint

    if endpoint is None:
        return

    if (
        endpoint.startswith('auth.')
        or endpoint == 'static'
    ):
        return

    if not session.get('user_id'):

        flash("Please login to continue.", "error")

        return redirect(url_for('auth.login'))

    last_activity = session.get('last_activity')

    if last_activity:

        elapsed = (
            datetime.now().timestamp() - last_activity
        )

        if elapsed > 15 * 60:

            session.clear()

            flash(
                "Your session expired due to inactivity. Please login again.",
                "error"
            )

            return redirect(url_for('auth.login'))

    session['last_activity'] = datetime.now().timestamp()

    if session.get('role') == 'Staff':

        if request.blueprint is not None:

            flash(
                "This section is available only to Admin.",
                "error"
            )

            return redirect(url_for('dashboard'))

        admin_only_endpoints = [
            'categories',
            'edit_category',
            'delete_category',
            'edit_product',
            'delete_product',
            'edit_supplier',
            'delete_supplier',
            'reports',
            'reorder',
        ]

        if endpoint in admin_only_endpoints:

            flash(
                "Admin permission required.",
                "error"
            )

            return redirect(url_for('dashboard'))

        if endpoint == 'products' and request.method == 'POST':

            flash(
                "Only Admin can add products.",
                "error"
            )

            return redirect(url_for('products'))

        if endpoint == 'suppliers' and request.method == 'POST':

            flash(
                "Only Admin can add suppliers.",
                "error"
            )

            return redirect(url_for('suppliers'))


# ---------------- DASHBOARD ----------------

@app.route('/')
def dashboard():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:

        # BASIC PRODUCT SUMMARY

        cursor.execute("""
            SELECT COUNT(*) AS total_products
            FROM products
        """)

        total_products = cursor.fetchone()['total_products']

        cursor.execute("""
            SELECT COUNT(*) AS low_stock_items
            FROM products
            WHERE current_stock <= minimum_stock
        """)

        low_stock_items = cursor.fetchone()['low_stock_items']

        cursor.execute("""
            SELECT COALESCE(SUM(current_stock), 0)
            AS total_stock_units
            FROM products
        """)

        total_stock_units = cursor.fetchone()['total_stock_units']

        cursor.execute("""
            SELECT COALESCE(SUM(current_stock * unit_price), 0)
            AS inventory_value
            FROM products
        """)

        inventory_value = float(cursor.fetchone()['inventory_value'] or 0)

        # STOCK MOVEMENTS

        cursor.execute("""
            SELECT COALESCE(SUM(quantity), 0) AS stock_in
            FROM stock_movements
            WHERE movement_type = 'IN'
        """)

        stock_in = cursor.fetchone()['stock_in']

        cursor.execute("""
            SELECT COALESCE(SUM(quantity), 0) AS stock_out
            FROM stock_movements
            WHERE movement_type = 'OUT'
        """)

        stock_out = cursor.fetchone()['stock_out']

        # EXPIRY SUMMARY

        cursor.execute("""
            SELECT COUNT(DISTINCT product_id) AS expiring_products
            FROM product_batches
            WHERE expiry_date BETWEEN CURDATE()
            AND DATE_ADD(CURDATE(), INTERVAL 30 DAY)
        """)

        expiring_products = cursor.fetchone()['expiring_products']

        # REORDER SUMMARY

        cursor.execute("""
            SELECT COUNT(*) AS reorder_required
            FROM products
            WHERE current_stock <= minimum_stock
        """)

        reorder_required = cursor.fetchone()['reorder_required']

        # DEMAND SUMMARY

        cursor.execute("""
            SELECT
                COALESCE(SUM(quantity_sold), 0) AS total_sales,
                COUNT(DISTINCT sale_date) AS sales_days
            FROM sales
            WHERE sale_date >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
        """)

        demand_data = cursor.fetchone()

        total_sales = float(demand_data['total_sales'] or 0)
        sales_days = demand_data['sales_days'] or 0

        predicted_demand = (
            round((total_sales / sales_days) * 7, 2)
            if sales_days > 0 else 0
        )

        # RECENT STOCK ACTIVITY

        cursor.execute("""
            SELECT
                p.product_name,
                sm.movement_type,
                sm.quantity,
                sm.movement_date
            FROM stock_movements sm
            JOIN products p
                ON sm.product_id = p.product_id
            ORDER BY sm.movement_date DESC, sm.movement_id DESC
            LIMIT 5
        """)

        recent_activities = cursor.fetchall()

        # INVENTORY ALERTS

        low_stock_alert = low_stock_items

        cursor.execute("""
            SELECT COUNT(*) AS count
            FROM products
            WHERE current_stock > minimum_stock * 3
        """)

        overstock_alert = cursor.fetchone()['count']

        expiry_alert = expiring_products

        # ---------------- INVENTORY HEALTH SCORE ----------------

        cursor.execute("""
            SELECT
                p.product_id,
                p.current_stock,
                p.minimum_stock,
                COALESCE(s.delivery_lead_time, 0) AS lead_time,
                COALESCE(SUM(
                    CASE
                        WHEN sa.sale_date >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                        THEN sa.quantity_sold
                        ELSE 0
                    END
                ), 0) AS total_sales
            FROM products p
            LEFT JOIN suppliers s
                ON p.supplier_id = s.supplier_id
            LEFT JOIN sales sa
                ON p.product_id = sa.product_id
            GROUP BY
                p.product_id,
                p.current_stock,
                p.minimum_stock,
                s.delivery_lead_time
        """)

        health_products = cursor.fetchall()

        health_scores = []

        for product in health_products:

            stock = float(product['current_stock'] or 0)
            minimum = float(product['minimum_stock'] or 0)
            lead_time = float(product['lead_time'] or 0)

            daily_demand = float(product['total_sales'] or 0) / 30

            required_stock = max(
                minimum,
                daily_demand * (lead_time + 3),
                1
            )

            score = min(
                (stock / required_stock) * 100,
                100
            )

            health_scores.append(score)

        inventory_health_score = (
            round(sum(health_scores) / len(health_scores), 1)
            if health_scores else 0
        )

        # ---------------- STOCKOUT RISK ----------------

        high_stockout_risk = 0
        medium_stockout_risk = 0

        for product in health_products:

            stock = float(product['current_stock'] or 0)
            lead_time = float(product['lead_time'] or 0)

            daily_demand = float(product['total_sales'] or 0) / 30

            if stock <= 0:

                high_stockout_risk += 1

            elif daily_demand > 0:

                days_of_stock = stock / daily_demand

                if days_of_stock <= lead_time:

                    high_stockout_risk += 1

                elif days_of_stock <= lead_time + 3:

                    medium_stockout_risk += 1

        # ---------------- SMART REORDER SUMMARY ----------------

        reorder_recommended_count = 0
        total_recommended_quantity = 0
        estimated_reorder_cost = 0

        cursor.execute("""
            SELECT
                p.current_stock,
                p.minimum_stock,
                p.unit_price,
                COALESCE(s.delivery_lead_time, 0) AS lead_time,
                COALESCE(SUM(
                    CASE
                        WHEN sa.sale_date >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                        THEN sa.quantity_sold
                        ELSE 0
                    END
                ), 0) AS total_sales
            FROM products p
            LEFT JOIN suppliers s
                ON p.supplier_id = s.supplier_id
            LEFT JOIN sales sa
                ON p.product_id = sa.product_id
            GROUP BY
                p.product_id,
                p.current_stock,
                p.minimum_stock,
                p.unit_price,
                s.delivery_lead_time
        """)

        reorder_products = cursor.fetchall()

        for product in reorder_products:

            stock = float(product['current_stock'] or 0)
            minimum = float(product['minimum_stock'] or 0)
            price = float(product['unit_price'] or 0)
            lead_time = float(product['lead_time'] or 0)

            daily_demand = float(product['total_sales'] or 0) / 30

            target_stock = max(
                minimum,
                math.ceil(daily_demand * (lead_time + 7))
            )

            recommended_quantity = max(
                0,
                math.ceil(target_stock - stock)
            )

            if recommended_quantity > 0:

                reorder_recommended_count += 1

                total_recommended_quantity += recommended_quantity

                estimated_reorder_cost += (
                    recommended_quantity * price
                )

        estimated_reorder_cost = round(
            estimated_reorder_cost, 2
        )

        # ---------------- SUPPLIER RISK SUMMARY ----------------

        cursor.execute("""
            SELECT
                s.supplier_id,
                s.delivery_lead_time,
                COUNT(DISTINCT p.product_id) AS products_supplied
            FROM suppliers s
            LEFT JOIN products p
                ON s.supplier_id = p.supplier_id
            GROUP BY
                s.supplier_id,
                s.delivery_lead_time
        """)

        supplier_data = cursor.fetchall()

        low_supplier_risk = 0
        medium_supplier_risk = 0
        high_supplier_risk = 0

        for supplier in supplier_data:

            lead_time = int(supplier['delivery_lead_time'] or 0)
            products_supplied = int(
                supplier['products_supplied'] or 0
            )

            if lead_time <= 3:
                lead_score = 20
            elif lead_time <= 6:
                lead_score = 40
            else:
                lead_score = 70

            if products_supplied <= 1:
                dependency_score = 10
            elif products_supplied <= 3:
                dependency_score = 20
            else:
                dependency_score = 30

            risk_score = lead_score + dependency_score

            if risk_score <= 40:
                low_supplier_risk += 1

            elif risk_score <= 65:
                medium_supplier_risk += 1

            else:
                high_supplier_risk += 1

        total_suppliers = len(supplier_data)

        # ---------------- DASHBOARD INSIGHTS ----------------

        if inventory_health_score >= 80:
            health_status = "Healthy"
        elif inventory_health_score >= 50:
            health_status = "Moderate"
        else:
            health_status = "Critical"

        return render_template(
            'dashboard.html',

            total_products=total_products,
            low_stock_items=low_stock_items,
            predicted_demand=predicted_demand,
            reorder_required=reorder_required,

            total_stock_units=total_stock_units,
            stock_in=stock_in,
            stock_out=stock_out,
            expiring_products=expiring_products,

            inventory_value=inventory_value,

            recent_activities=recent_activities,

            low_stock_alert=low_stock_alert,
            overstock_alert=overstock_alert,
            expiry_alert=expiry_alert,

            inventory_health_score=inventory_health_score,
            health_status=health_status,

            high_stockout_risk=high_stockout_risk,
            medium_stockout_risk=medium_stockout_risk,

            reorder_recommended_count=reorder_recommended_count,
            total_recommended_quantity=total_recommended_quantity,
            estimated_reorder_cost=estimated_reorder_cost,

            total_suppliers=total_suppliers,
            low_supplier_risk=low_supplier_risk,
            medium_supplier_risk=medium_supplier_risk,
            high_supplier_risk=high_supplier_risk
        )

    except Exception as error:

        print("Dashboard Error:", repr(error))

        return "Unable to load dashboard. Check terminal."

    finally:

        cursor.close()
        db.close()


# ---------------- INVENTORY MANAGEMENT ----------------

@app.route('/inventory', methods=['GET', 'POST'])
def inventory():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        try:

            product_id = int(request.form['product_id'])
            movement_type = request.form['movement_type']
            quantity = int(request.form['quantity'])
            remarks = request.form.get('remarks', '')

            if quantity <= 0 or movement_type not in ['IN', 'OUT']:
                raise ValueError("Enter valid stock details.")

            cursor.execute(
                "SELECT current_stock FROM products WHERE product_id=%s",
                (product_id,)
            )

            product = cursor.fetchone()

            if not product:
                raise ValueError("Product not found.")

            current_stock = product['current_stock'] or 0

            if movement_type == 'OUT':

                if quantity > current_stock:
                    raise ValueError("Insufficient stock available!")

                new_stock = current_stock - quantity

            else:

                new_stock = current_stock + quantity

            cursor.execute("""
                UPDATE products
                SET current_stock=%s
                WHERE product_id=%s
            """, (new_stock, product_id))

            cursor.execute("""
                INSERT INTO stock_movements
                (product_id, movement_type, quantity, remarks)
                VALUES (%s, %s, %s, %s)
            """, (product_id, movement_type, quantity, remarks))

            db.commit()

            flash("Stock updated successfully!", "success")

        except ValueError as error:

            db.rollback()
            flash(str(error), "error")

        except Exception as error:

            db.rollback()
            print("Stock Error:", error)
            flash("Unable to update stock.", "error")

        finally:

            cursor.close()
            db.close()

        return redirect(url_for('inventory'))

    cursor.execute("""
        SELECT product_id, product_name, current_stock
        FROM products
        ORDER BY product_name
    """)

    products = cursor.fetchall()

    cursor.execute("""
        SELECT sm.*, p.product_name
        FROM stock_movements sm
        JOIN products p ON sm.product_id=p.product_id
        ORDER BY sm.movement_date DESC
    """)

    movements = cursor.fetchall()

    cursor.close()
    db.close()

    return render_template(
        'inventory.html',
        products=products,
        movements=movements
    )


# ---------------- SALES MANAGEMENT ----------------

@app.route('/sales', methods=['GET', 'POST'])
def sales():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        try:

            product_id = int(request.form['product_id'])
            quantity = int(request.form['quantity'])
            selling_price = float(request.form['selling_price'])
            sale_date = request.form['sale_date']

            if quantity <= 0 or selling_price <= 0:
                raise ValueError("Enter valid quantity and selling price.")

            cursor.execute("""
                SELECT product_name, current_stock
                FROM products
                WHERE product_id=%s
                FOR UPDATE
            """, (product_id,))

            product = cursor.fetchone()

            if not product:
                raise ValueError("Product not found.")

            current_stock = product['current_stock'] or 0

            if quantity > current_stock:

                raise ValueError(
                    f"Insufficient stock! Available quantity: {current_stock}"
                )

            total_amount = quantity * selling_price
            new_stock = current_stock - quantity

            cursor.execute("""
                INSERT INTO sales
                (product_id, quantity_sold, selling_price,
                 total_amount, sale_date)
                VALUES (%s, %s, %s, %s, %s)
            """, (
                product_id, quantity, selling_price,
                total_amount, sale_date
            ))

            cursor.execute("""
                UPDATE products
                SET current_stock=%s
                WHERE product_id=%s
            """, (new_stock, product_id))

            cursor.execute("""
                INSERT INTO stock_movements
                (product_id, movement_type, quantity, remarks)
                VALUES (%s, 'OUT', %s, %s)
            """, (
                product_id,
                quantity,
                "Stock deducted through sales"
            ))

            db.commit()

            flash(
                "Sale recorded and stock updated successfully!",
                "success"
            )

        except ValueError as error:

            db.rollback()
            flash(str(error), "error")

        except Exception as error:

            db.rollback()
            print("Sales Error:", error)
            flash("Unable to record sale.", "error")

        finally:

            cursor.close()
            db.close()

        return redirect(url_for('sales'))

    cursor.execute("""
        SELECT product_id, product_name, current_stock, unit_price
        FROM products
        ORDER BY product_name
    """)

    products = cursor.fetchall()

    cursor.execute("""
        SELECT s.*, p.product_name
        FROM sales s
        JOIN products p ON s.product_id=p.product_id
        ORDER BY s.sale_date DESC, s.sale_id DESC
    """)

    sales_history = cursor.fetchall()

    cursor.execute("""
        SELECT
            COUNT(*) AS total_transactions,
            COALESCE(SUM(quantity_sold), 0) AS total_items_sold,
            COALESCE(SUM(total_amount), 0) AS total_revenue
        FROM sales
    """)

    sales_summary = cursor.fetchone()

    cursor.close()
    db.close()

    return render_template(
        'sales.html',
        products=products,
        sales_history=sales_history,
        sales_summary=sales_summary
    )


# ---------------- REPORTS & ANALYTICS ----------------

@app.route('/reports')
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

        total_products = cursor.fetchone()['total_products']

        cursor.execute("""
            SELECT COALESCE(SUM(quantity_sold), 0) AS total_sales
            FROM sales
        """)

        total_sales = cursor.fetchone()['total_sales']

        cursor.execute("""
            SELECT COALESCE(
                SUM(current_stock * unit_price), 0
            ) AS inventory_value
            FROM products
        """)

        inventory_value = cursor.fetchone()['inventory_value']

        cursor.execute("""
            SELECT COUNT(*) AS reorder_items
            FROM products
            WHERE current_stock <= minimum_stock
        """)

        reorder_items = cursor.fetchone()['reorder_items']

        cursor.execute("""
            SELECT
                p.product_name,
                c.category_name,
                p.current_stock,
                p.minimum_stock,
                p.unit_price,
                (p.current_stock * p.unit_price) AS stock_value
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
            JOIN products p
            ON s.product_id = p.product_id
            ORDER BY s.sale_date DESC, s.sale_id DESC
        """)

        sales_report = cursor.fetchall()

        cursor.execute("""
            SELECT
                p.product_name,
                COALESCE(SUM(s.quantity_sold), 0) AS total_demand
            FROM products p
            LEFT JOIN sales s
            ON p.product_id = s.product_id
            GROUP BY p.product_id, p.product_name
            ORDER BY total_demand DESC
        """)

        demand_report = cursor.fetchall()

        cursor.execute("""
            SELECT
                COUNT(*) AS total_products,

                SUM(
                    CASE
                        WHEN current_stock = 0 THEN 1
                        ELSE 0
                    END
                ) AS out_of_stock,

                SUM(
                    CASE
                        WHEN current_stock > 0
                        AND current_stock <= minimum_stock
                        THEN 1
                        ELSE 0
                    END
                ) AS low_stock,

                SUM(
                    CASE
                        WHEN current_stock > minimum_stock
                        THEN 1
                        ELSE 0
                    END
                ) AS healthy_stock

            FROM products
        """)

        stock_summary = cursor.fetchone()

        inventory_insights = []

        out_of_stock = stock_summary['out_of_stock'] or 0
        low_stock = stock_summary['low_stock'] or 0
        healthy_stock = stock_summary['healthy_stock'] or 0

        if out_of_stock > 0:

            inventory_insights.append({
                'title': 'Out of Stock Alert',
                'message': (
                    f'{out_of_stock} product(s) have completely run out '
                    'of stock. Immediate replenishment is recommended.'
                )
            })

        if low_stock > 0:

            inventory_insights.append({
                'title': 'Low Stock Alert',
                'message': (
                    f'{low_stock} product(s) are at or below their '
                    'minimum stock level.'
                )
            })

        if healthy_stock > 0:

            inventory_insights.append({
                'title': 'Healthy Inventory',
                'message': (
                    f'{healthy_stock} product(s) currently have stock '
                    'above their minimum stock level.'
                )
            })

        if total_products == 0:

            inventory_insights.append({
                'title': 'No Products Found',
                'message': 'Add products to start tracking warehouse performance.'
            })

        return render_template(
            'reports.html',
            total_products=total_products,
            total_sales=total_sales,
            inventory_value=inventory_value,
            reorder_items=reorder_items,
            inventory_report=inventory_report,
            sales_report=sales_report,
            demand_report=demand_report,
            inventory_insights=inventory_insights
        )

    except Exception as error:

        print("Reports Error:", error)

        return "Unable to generate reports."

    finally:

        cursor.close()
        db.close()


# ---------------- PRODUCT MANAGEMENT ----------------

@app.route('/products', methods=['GET', 'POST'])
def products():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        try:

            product_name = request.form.get(
                'product_name', ''
            ).strip()

            if not product_name:

                flash("Product name cannot be empty.", "error")

            else:

                cursor.execute("""
                    SELECT product_id
                    FROM products
                    WHERE LOWER(TRIM(product_name)) = LOWER(TRIM(%s))
                    LIMIT 1
                """, (product_name,))

                existing_product = cursor.fetchone()

                if existing_product:

                    flash(
                        "A product with this name already exists. "
                        "Please use a different name.",
                        "error"
                    )

                else:

                    cursor.execute("""
                        INSERT INTO products
                        (product_name, category_id, supplier_id,
                         unit_price, current_stock, minimum_stock)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (
                        product_name,
                        request.form['category_id'] or None,
                        request.form['supplier_id'] or None,
                        request.form['unit_price'],
                        request.form['current_stock'],
                        request.form['minimum_stock']
                    ))

                    db.commit()

                    flash("Product added successfully!", "success")

        except Exception as error:

            db.rollback()

            print("Product Error:", error)

            flash("Unable to add product.", "error")

        finally:

            cursor.close()
            db.close()

        return redirect(url_for('products'))

    cursor.execute("""
        SELECT p.*, c.category_name, s.supplier_name
        FROM products p
        LEFT JOIN categories c ON p.category_id=c.category_id
        LEFT JOIN suppliers s ON p.supplier_id=s.supplier_id
        ORDER BY p.product_id DESC
    """)

    product_list = cursor.fetchall()

    cursor.execute("""
        SELECT * FROM categories
        ORDER BY category_name
    """)

    categories = cursor.fetchall()

    cursor.execute("""
        SELECT * FROM suppliers
        ORDER BY supplier_name
    """)

    suppliers = cursor.fetchall()

    cursor.close()
    db.close()

    return render_template(
        'products.html',
        products=product_list,
        categories=categories,
        suppliers=suppliers
    )


# ---------------- EDIT PRODUCT ----------------

@app.route('/products/edit/<int:product_id>', methods=['GET', 'POST'])
def edit_product(product_id):

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        try:

            product_name = request.form.get(
                'product_name', ''
            ).strip()

            if not product_name:

                flash("Product name cannot be empty.", "error")

            else:

                cursor.execute("""
                    SELECT product_id
                    FROM products
                    WHERE LOWER(TRIM(product_name)) = LOWER(TRIM(%s))
                    AND product_id != %s
                    LIMIT 1
                """, (product_name, product_id))

                existing_product = cursor.fetchone()

                if existing_product:

                    flash(
                        "Another product with this name already exists.",
                        "error"
                    )

                else:

                    cursor.execute("""
                        UPDATE products
                        SET product_name=%s,
                            category_id=%s,
                            supplier_id=%s,
                            unit_price=%s,
                            current_stock=%s,
                            minimum_stock=%s
                        WHERE product_id=%s
                    """, (
                        product_name,
                        request.form['category_id'] or None,
                        request.form['supplier_id'] or None,
                        request.form['unit_price'],
                        request.form['current_stock'],
                        request.form['minimum_stock'],
                        product_id
                    ))

                    db.commit()

                    flash("Product updated successfully!", "success")

        except Exception as error:

            db.rollback()

            print("Edit Product Error:", error)

            flash("Unable to update product.", "error")

        finally:

            cursor.close()
            db.close()

        return redirect(url_for('products'))

    cursor.execute(
        "SELECT * FROM products WHERE product_id=%s",
        (product_id,)
    )

    product = cursor.fetchone()

    cursor.execute("SELECT * FROM categories")
    categories = cursor.fetchall()

    cursor.execute("SELECT * FROM suppliers")
    suppliers = cursor.fetchall()

    cursor.close()
    db.close()

    if not product:

        flash("Product not found.", "error")

        return redirect(url_for('products'))

    return render_template(
        'edit_product.html',
        product=product,
        categories=categories,
        suppliers=suppliers
    )


# ---------------- DELETE PRODUCT ----------------

@app.route('/products/delete/<int:product_id>', methods=['POST'])
def delete_product(product_id):

    db = get_db_connection()
    cursor = db.cursor()

    try:

        cursor.execute(
            "DELETE FROM products WHERE product_id=%s",
            (product_id,)
        )

        db.commit()

        flash("Product deleted successfully!", "success")

    except IntegrityError:

        db.rollback()

        flash(
            "Cannot delete a product with related records.",
            "error"
        )

    finally:

        cursor.close()
        db.close()

    return redirect(url_for('products'))


# ---------------- CATEGORY MANAGEMENT ----------------

@app.route('/categories', methods=['GET', 'POST'])
def categories():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        cursor.execute("""
            INSERT INTO categories (category_name, description)
            VALUES (%s, %s)
        """, (
            request.form['category_name'],
            request.form['description']
        ))

        db.commit()

        flash("Category added successfully!", "success")

        cursor.close()
        db.close()

        return redirect(url_for('categories'))

    cursor.execute(
        "SELECT * FROM categories ORDER BY category_id DESC"
    )

    category_list = cursor.fetchall()

    cursor.close()
    db.close()

    return render_template(
        'categories.html',
        categories=category_list
    )


@app.route('/categories/edit/<int:category_id>', methods=['GET', 'POST'])
def edit_category(category_id):

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        cursor.execute("""
            UPDATE categories
            SET category_name=%s, description=%s
            WHERE category_id=%s
        """, (
            request.form['category_name'],
            request.form['description'],
            category_id
        ))

        db.commit()

        flash("Category updated successfully!", "success")

        cursor.close()
        db.close()

        return redirect(url_for('categories'))

    cursor.execute(
        "SELECT * FROM categories WHERE category_id=%s",
        (category_id,)
    )

    category = cursor.fetchone()

    cursor.close()
    db.close()

    return render_template(
        'edit_category.html',
        category=category
    )


@app.route('/categories/delete/<int:category_id>', methods=['POST'])
def delete_category(category_id):

    db = get_db_connection()
    cursor = db.cursor()

    try:

        cursor.execute(
            "DELETE FROM categories WHERE category_id=%s",
            (category_id,)
        )

        db.commit()

        flash("Category deleted successfully!", "success")

    except IntegrityError:

        db.rollback()

        flash(
            "Cannot delete a category linked to products.",
            "error"
        )

    finally:

        cursor.close()
        db.close()

    return redirect(url_for('categories'))


# ---------------- SUPPLIER MANAGEMENT ----------------

@app.route('/suppliers', methods=['GET', 'POST'])
def suppliers():

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        cursor.execute("""
            INSERT INTO suppliers
            (supplier_name, contact_person, phone, email,
             address, delivery_lead_time)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (
            request.form['supplier_name'],
            request.form['contact_person'],
            request.form['phone'],
            request.form['email'],
            request.form['address'],
            request.form['delivery_lead_time']
        ))

        db.commit()

        flash("Supplier added successfully!", "success")

        cursor.close()
        db.close()

        return redirect(url_for('suppliers'))

    cursor.execute(
        "SELECT * FROM suppliers ORDER BY supplier_id DESC"
    )

    supplier_list = cursor.fetchall()

    cursor.close()
    db.close()

    return render_template(
        'suppliers.html',
        suppliers=supplier_list
    )


@app.route('/suppliers/edit/<int:supplier_id>', methods=['GET', 'POST'])
def edit_supplier(supplier_id):

    db = get_db_connection()
    cursor = db.cursor(dictionary=True)

    if request.method == 'POST':

        cursor.execute("""
            UPDATE suppliers
            SET supplier_name=%s,
                contact_person=%s,
                phone=%s,
                email=%s,
                address=%s,
                delivery_lead_time=%s
            WHERE supplier_id=%s
        """, (
            request.form['supplier_name'],
            request.form['contact_person'],
            request.form['phone'],
            request.form['email'],
            request.form['address'],
            request.form['delivery_lead_time'],
            supplier_id
        ))

        db.commit()

        flash("Supplier updated successfully!", "success")

        cursor.close()
        db.close()

        return redirect(url_for('suppliers'))

    cursor.execute(
        "SELECT * FROM suppliers WHERE supplier_id=%s",
        (supplier_id,)
    )

    supplier = cursor.fetchone()

    cursor.close()
    db.close()

    return render_template(
        'edit_supplier.html',
        supplier=supplier
    )


@app.route('/suppliers/delete/<int:supplier_id>', methods=['POST'])
def delete_supplier(supplier_id):

    db = get_db_connection()
    cursor = db.cursor()

    try:

        cursor.execute(
            "DELETE FROM suppliers WHERE supplier_id=%s",
            (supplier_id,)
        )

        db.commit()

        flash("Supplier deleted successfully!", "success")

    except IntegrityError:

        db.rollback()

        flash(
            "Cannot delete a supplier linked to products.",
            "error"
        )

    finally:

        cursor.close()
        db.close()

    return redirect(url_for('suppliers'))


# ---------------- RUN APPLICATION ----------------

if __name__ == '__main__':

    app.run(debug=True)or('suppliers'))


# ---------------- RUN APPLICATION ----------------

if __name__ == '__main__':

    app.run(debug=True)