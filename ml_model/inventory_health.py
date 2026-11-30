from flask import Blueprint, render_template
from database.db_connection import get_db_connection

inventory_health_bp = Blueprint('inventory_health', __name__)


@inventory_health_bp.route('/inventory-health')
def inventory_health():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:
        cursor.execute("""
            SELECT
                p.product_id,
                p.product_name,
                p.current_stock,
                p.minimum_stock,
                p.unit_price,

                COALESCE(s.supplier_name, 'Not Assigned')
                AS supplier_name,

                COALESCE(s.delivery_lead_time, 0)
                AS delivery_lead_time,

                COALESCE(
                    SUM(
                        CASE
                            WHEN sl.sale_date >=
                                DATE_SUB(CURDATE(), INTERVAL 30 DAY)
                            THEN sl.quantity_sold
                            ELSE 0
                        END
                    ), 0
                ) AS total_sales,

                COUNT(
                    DISTINCT CASE
                        WHEN sl.sale_date >=
                            DATE_SUB(CURDATE(), INTERVAL 30 DAY)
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
                p.unit_price,
                s.supplier_name,
                s.delivery_lead_time

            ORDER BY p.product_name
        """)

        products = cursor.fetchall()

        total_score = 0
        scored_products = 0

        healthy_count = 0
        moderate_count = 0
        critical_count = 0
        insufficient_count = 0

        for product in products:

            stock = float(product['current_stock'] or 0)
            minimum_stock = float(product['minimum_stock'] or 0)
            total_sales = float(product['total_sales'] or 0)
            lead_time = float(product['delivery_lead_time'] or 0)
            sales_days = int(product['sales_days'] or 0)

            average_daily_demand = total_sales / 30

            product['average_daily_demand'] = round(
                average_daily_demand, 2
            )

            product['required_stock'] = None
            product['health_score'] = None

            # Check whether enough sales history exists
            if sales_days == 0:

                status = "No Sales History"
                insufficient_count += 1

            elif sales_days < 7:

                status = "Insufficient Data"
                insufficient_count += 1

            else:

                required_stock = max(
                    minimum_stock,
                    average_daily_demand * (lead_time + 3),
                    1
                )

                score = min(
                    (stock / required_stock) * 100,
                    100
                )

                score = round(max(0, score), 1)

                product['required_stock'] = round(
                    required_stock, 2
                )

                product['health_score'] = score

                scored_products += 1
                total_score += score

                if score >= 80:
                    status = "Healthy"
                    healthy_count += 1

                elif score >= 50:
                    status = "Moderate"
                    moderate_count += 1

                else:
                    status = "Critical"
                    critical_count += 1

            product['health_status'] = status

        # Overall score uses only products with sufficient data
        overall_score = (
            round(total_score / scored_products, 1)
            if scored_products > 0 else 0
        )

        total_products = len(products)

        return render_template(
            'inventory_health.html',
            products=products,
            overall_score=overall_score,
            total_products=total_products,
            healthy_count=healthy_count,
            moderate_count=moderate_count,
            critical_count=critical_count,
            insufficient_count=insufficient_count,
            scored_products=scored_products
        )

    except Exception as error:
        print("Inventory Health Error:", error)
        return "Unable to calculate inventory health."

    finally:
        cursor.close()
        db.close()