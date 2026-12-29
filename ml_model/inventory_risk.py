from flask import Blueprint, render_template
from database.db_connection import get_db_connection
import traceback
import math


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

                COALESCE(s.supplier_name, 'Not Assigned')
                    AS supplier_name,

                COALESCE(s.delivery_lead_time, 0)
                    AS delivery_lead_time,

                COALESCE(sd.total_sales, 0)
                    AS total_sales,

                COALESCE(sd.sales_days, 0)
                    AS sales_days,

                COALESCE(sd.history_days, 0)
                    AS history_days

            FROM products p

            LEFT JOIN suppliers s
                ON p.supplier_id = s.supplier_id

            LEFT JOIN (
                SELECT
                    product_id,

                    SUM(quantity_sold) AS total_sales,

                    COUNT(DISTINCT DATE(sale_date))
                        AS sales_days,

                    DATEDIFF(
                        MAX(sale_date),
                        MIN(sale_date)
                    ) + 1 AS history_days

                FROM sales

                WHERE sale_date <= CURDATE()

                GROUP BY product_id

            ) sd
                ON p.product_id = sd.product_id

            ORDER BY p.product_name
        """)

        products = cursor.fetchall()

        # STOCKOUT SUMMARY

        high_stockout = 0
        medium_stockout = 0
        low_stockout = 0

        # OVERSTOCK SUMMARY

        high_overstock = 0
        medium_overstock = 0
        low_overstock = 0

        insufficient_count = 0

        for product in products:

            stock = float(product['current_stock'] or 0)

            minimum_stock = float(
                product['minimum_stock'] or 0
            )

            total_sales = float(
                product['total_sales'] or 0
            )

            lead_time = float(
                product['delivery_lead_time'] or 0
            )

            sales_days = int(
                product['sales_days'] or 0
            )

            history_days = int(
                product['history_days'] or 0
            )

            # AVERAGE DAILY DEMAND

            daily_demand = (
                total_sales / history_days
                if history_days > 0 else 0
            )

            product['daily_demand'] = round(
                daily_demand, 2
            )

            # CHECK SALES HISTORY

            if sales_days == 0 or history_days == 0:

                product['days_of_stock'] = "N/A"
                product['target_stock'] = None

                product['stockout_risk'] = "No Sales History"
                product['overstock_risk'] = "No Sales History"

                insufficient_count += 1

                continue

            if sales_days < 7 or daily_demand <= 0:

                product['days_of_stock'] = "N/A"
                product['target_stock'] = None

                product['stockout_risk'] = "Insufficient Data"
                product['overstock_risk'] = "Insufficient Data"

                insufficient_count += 1

                continue

            # DAYS OF AVAILABLE STOCK

            days_of_stock = stock / daily_demand

            product['days_of_stock'] = round(
                days_of_stock, 1
            )

            # STOCKOUT RISK CALCULATION

            if stock <= 0 or days_of_stock <= lead_time:

                stockout_risk = "High"
                high_stockout += 1

            elif days_of_stock <= lead_time + 3:

                stockout_risk = "Medium"
                medium_stockout += 1

            else:

                stockout_risk = "Low"
                low_stockout += 1

            # TARGET STOCK CALCULATION
            # Covers supplier lead time + 7 additional days.

            target_stock = max(
                minimum_stock,
                math.ceil(daily_demand * (lead_time + 7)),
                1
            )

            product['target_stock'] = target_stock

            # OVERSTOCK RISK CALCULATION

            excess_ratio = (
                (stock - target_stock) / target_stock
                if target_stock > 0 else 0
            )

            if excess_ratio >= 1:

                overstock_risk = "High"
                high_overstock += 1

            elif excess_ratio >= 0.25:

                overstock_risk = "Medium"
                medium_overstock += 1

            else:

                overstock_risk = "Low"
                low_overstock += 1

            # STORE RESULTS

            product['stockout_risk'] = stockout_risk

            product['overstock_risk'] = overstock_risk

        # DISPLAY INVENTORY RISK PAGE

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

        return (
            f"<h2>Inventory Risk Error</h2><pre>{error}</pre>",
            500
        )

    finally:

        if cursor:
            cursor.close()

        db.close()