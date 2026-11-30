from flask import Blueprint, render_template
from database.db_connection import get_db_connection
import traceback

inventory_risk_bp = Blueprint('inventory_risk', __name__)


@inventory_risk_bp.route('/inventory-risk')
def inventory_risk():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = None

    try:
        cursor = db.cursor(dictionary=True)

        cursor.execute("""
            SELECT
                p.product_id,
                p.product_name,
                p.current_stock,
                p.minimum_stock,
                COALESCE(s.supplier_name, 'Not Assigned') AS supplier_name,
                COALESCE(s.delivery_lead_time, 0) AS delivery_lead_time,

                COALESCE(SUM(
                    CASE
                        WHEN sl.sale_date >= DATE_SUB(
                            CURDATE(), INTERVAL 30 DAY
                        )
                        THEN sl.quantity_sold
                        ELSE 0
                    END
                ), 0) AS total_sales,

                COUNT(DISTINCT
                    CASE
                        WHEN sl.sale_date >= DATE_SUB(
                            CURDATE(), INTERVAL 30 DAY
                        )
                        THEN DATE(sl.sale_date)
                        ELSE NULL
                    END
                ) AS sales_days

            FROM products p

            LEFT JOIN suppliers s
                ON p.supplier_id = s.supplier_id

            LEFT JOIN sales sl
                ON p.product_id = sl.product_id

            GROUP BY
                p.product_id,
                p.product_name,
                p.current_stock,
                p.minimum_stock,
                s.supplier_name,
                s.delivery_lead_time

            ORDER BY p.product_name
        """)

        products = cursor.fetchall()

        high_stockout = 0
        medium_stockout = 0
        low_stockout = 0

        high_overstock = 0
        medium_overstock = 0
        low_overstock = 0

        insufficient_count = 0

        for product in products:

            stock = float(product['current_stock'] or 0)
            minimum_stock = float(product['minimum_stock'] or 0)
            total_sales = float(product['total_sales'] or 0)
            lead_time = float(product['delivery_lead_time'] or 0)
            sales_days = int(product['sales_days'] or 0)

            daily_demand = total_sales / 30

            product['daily_demand'] = round(daily_demand, 2)

            if sales_days == 0:
                product['days_of_stock'] = "N/A"
                product['target_stock'] = None
                product['stockout_risk'] = "No Sales History"
                product['overstock_risk'] = "No Sales History"
                insufficient_count += 1
                continue

            if sales_days < 7:
                product['days_of_stock'] = "N/A"
                product['target_stock'] = None
                product['stockout_risk'] = "Insufficient Data"
                product['overstock_risk'] = "Insufficient Data"
                insufficient_count += 1
                continue

            days_of_stock = (
                stock / daily_demand
                if daily_demand > 0 else float('inf')
            )

            if stock <= 0 or days_of_stock <= lead_time:
                stockout_risk = "High"
                high_stockout += 1
            elif days_of_stock <= lead_time + 3:
                stockout_risk = "Medium"
                medium_stockout += 1
            else:
                stockout_risk = "Low"
                low_stockout += 1

            target_stock = max(
                minimum_stock,
                daily_demand * (lead_time + 7),
                1
            )

            excess_ratio = (stock - target_stock) / target_stock

            if excess_ratio >= 1:
                overstock_risk = "High"
                high_overstock += 1
            elif excess_ratio >= 0.25:
                overstock_risk = "Medium"
                medium_overstock += 1
            else:
                overstock_risk = "Low"
                low_overstock += 1

            product['days_of_stock'] = (
                round(days_of_stock, 1)
                if days_of_stock != float('inf')
                else "No recent demand"
            )

            product['target_stock'] = round(target_stock, 2)
            product['stockout_risk'] = stockout_risk
            product['overstock_risk'] = overstock_risk

        return render_template(
            'inventory_risk.html',
            products=products,
            high_stockout=high_stockout,
            medium_stockout=medium_stockout,
            low_stockout=low_stockout,
            high_overstock=high_overstock,
            medium_overstock=medium_overstock,
            low_overstock=low_overstock,
            insufficient_count=insufficient_count
        )

    except Exception as error:
        traceback.print_exc()
        return f"<h2>Inventory Risk Error</h2><pre>{error}</pre>", 500

    finally:
        if cursor:
            cursor.close()
        db.close()