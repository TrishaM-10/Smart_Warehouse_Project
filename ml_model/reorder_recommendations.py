from flask import Blueprint, render_template
from database.db_connection import get_db_connection
import math

reorder_bp = Blueprint('reorder', __name__)


@reorder_bp.route('/reorder')
def smart_reorder():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:

        # Fetch products, suppliers and historical sales information

        cursor.execute("""
            SELECT
                p.product_id,
                p.product_name,

                COALESCE(p.current_stock, 0) AS current_stock,
                COALESCE(p.minimum_stock, 0) AS minimum_stock,
                COALESCE(p.unit_price, 0) AS unit_price,

                COALESCE(s.supplier_name, 'Not Assigned')
                    AS supplier_name,

                COALESCE(s.phone, 'Not Available') AS phone,

                COALESCE(s.delivery_lead_time, 0)
                    AS delivery_lead_time,

                COALESCE(sd.total_sales, 0) AS total_sales,

                COALESCE(sd.sales_days, 0) AS sales_days,

                COALESCE(sd.history_days, 0) AS history_days

            FROM products p

            LEFT JOIN suppliers s
                ON p.supplier_id = s.supplier_id

            LEFT JOIN (

                SELECT
                    product_id,

                    SUM(quantity_sold) AS total_sales,

                    COUNT(DISTINCT DATE(sale_date)) AS sales_days,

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

        # Initialize summary counters

        order_now = 0
        order_soon = 0
        no_order = 0
        insufficient_count = 0

        total_quantity = 0
        estimated_cost = 0.0

        # Calculate reorder recommendations

        for product in products:

            stock = float(product['current_stock'] or 0)

            minimum_stock = float(product['minimum_stock'] or 0)

            total_sales = float(product['total_sales'] or 0)

            lead_time = int(product['delivery_lead_time'] or 0)

            unit_price = float(product['unit_price'] or 0)

            sales_days = int(product['sales_days'] or 0)

            history_days = int(product['history_days'] or 0)

            # Calculate average daily demand

            if history_days > 0:
                daily_demand = total_sales / history_days
            else:
                daily_demand = 0

            daily_demand = round(daily_demand, 2)

            # Initialize default values

            reorder_point = None
            target_stock = None

            recommended_quantity = 0
            product_cost = 0.0

            # Check availability of historical sales data

            if sales_days == 0 or history_days == 0:

                status = "No Sales History"
                insufficient_count += 1

            elif sales_days < 7 or daily_demand <= 0:

                status = "Insufficient Data"
                insufficient_count += 1

            else:

                # Calculate reorder point
                # Lead time + 3 days of safety stock

                reorder_point = max(
                    minimum_stock,
                    math.ceil(daily_demand * (lead_time + 3))
                )

                # Calculate target stock
                # Lead time + 7 additional days

                target_stock = max(
                    minimum_stock,
                    math.ceil(daily_demand * (lead_time + 7))
                )

                # Calculate recommended purchase quantity

                recommended_quantity = max(
                    0,
                    math.ceil(target_stock - stock)
                )

                # Determine reorder status

                if recommended_quantity == 0:

                    status = "No Reorder Needed"
                    no_order += 1

                elif stock <= reorder_point:

                    status = "Order Now"
                    order_now += 1

                else:

                    status = "Reorder Soon"
                    order_soon += 1

                # Calculate estimated purchase cost

                product_cost = round(
                    recommended_quantity * unit_price,
                    2
                )

                total_quantity += recommended_quantity

                estimated_cost += product_cost

            # Store calculated information

            product.update({

                'daily_demand': daily_demand,

                'sales_days': sales_days,

                'reorder_point': reorder_point,

                'target_stock': target_stock,

                'recommended_quantity': recommended_quantity,

                'estimated_cost': product_cost,

                'status': status

            })

        # Prepare summary information

        reorder_summary = {

            'total_products': len(products),

            'order_now': order_now,

            'order_soon': order_soon,

            'no_order': no_order,

            'insufficient_count': insufficient_count,

            'total_quantity': total_quantity,

            'estimated_cost': round(estimated_cost, 2)

        }

        # Display the reorder page

        return render_template(
            'reorder.html',
            reorder_products=products,
            reorder_summary=reorder_summary
        )

    except Exception as error:

        print("Smart Reorder Error:", repr(error))

        return "Unable to generate smart reorder recommendations."

    finally:

        cursor.close()
        db.close()