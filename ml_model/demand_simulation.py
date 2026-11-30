import math

from flask import Blueprint, render_template, request
from database.db_connection import get_db_connection
from ml_model.prediction import forecast_product


simulation_bp = Blueprint('demand_simulation', __name__)


@simulation_bp.route('/demand-simulation', methods=['GET', 'POST'])
def demand_simulation():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    products = []
    simulation = None
    selected_product = None
    error = None

    try:

        # Fetch all available products
        cursor.execute("""
            SELECT
                product_id,
                product_name,
                current_stock,
                minimum_stock,
                unit_price
            FROM products
            ORDER BY product_name
        """)

        products = cursor.fetchall()

        if request.method == 'POST':

            # Validate form inputs
            try:
                product_id = int(request.form.get('product_id', ''))
                demand_change = float(
                    request.form.get('demand_change', '')
                )

            except (ValueError, TypeError):
                raise ValueError(
                    "Please select a product and enter a valid demand change."
                )

            if not math.isfinite(demand_change):
                raise ValueError("Enter a valid demand percentage.")

            if not -50 <= demand_change <= 100:
                raise ValueError(
                    "Demand change must be between -50% and +100%."
                )

            # Find selected product
            selected_product = next(
                (
                    product for product in products
                    if product['product_id'] == product_id
                ),
                None
            )

            if selected_product is None:
                raise ValueError("Selected product not found.")

            # Generate 7-day demand forecast
            prediction = forecast_product(product_id)

            if not prediction or 'error' in prediction:

                error = (
                    prediction.get('error', 'Unable to generate demand forecast.')
                    if prediction else
                    "Unable to generate demand forecast."
                )

            else:

                forecast = prediction.get('forecast', [])

                if not forecast:
                    raise ValueError(
                        "No demand forecast is available for this product."
                    )

                # Calculate original forecast demand
                original_demand = sum(
                    max(0, float(day['predicted_demand']))
                    for day in forecast
                )

                # Apply demand percentage change
                simulated_demand = (
                    original_demand * (1 + demand_change / 100)
                )

                # Get current inventory details
                current_stock = float(
                    selected_product['current_stock'] or 0
                )

                minimum_stock = float(
                    selected_product['minimum_stock'] or 0
                )

                unit_price = float(
                    selected_product['unit_price'] or 0
                )

                # Calculate expected remaining stock
                projected_stock = current_stock - simulated_demand

                # Calculate recommended reorder quantity
                reorder_quantity = math.ceil(
                    max(
                        0,
                        simulated_demand
                        + minimum_stock
                        - current_stock
                    )
                )

                # Calculate estimated purchase cost
                estimated_cost = reorder_quantity * unit_price

                # Determine inventory status
                if projected_stock < 0:

                    stock_status = "Stockout Expected"

                elif projected_stock < minimum_stock:

                    stock_status = "Low Stock"

                else:

                    stock_status = "Sufficient Stock"

                # Prepare simulation results
                simulation = {

                    'original_demand': round(
                        original_demand, 2
                    ),

                    'simulated_demand': round(
                        simulated_demand, 2
                    ),

                    'demand_change': demand_change,

                    'current_stock': current_stock,

                    'projected_stock': round(
                        projected_stock, 2
                    ),

                    'minimum_stock': minimum_stock,

                    'reorder_quantity': reorder_quantity,

                    'estimated_cost': round(
                        estimated_cost, 2
                    ),

                    'stock_status': stock_status,

                    'forecast': forecast

                }

    except (ValueError, TypeError, KeyError) as exception:

        error = str(exception)

    except Exception as exception:

        print(
            "Demand Simulation Error:",
            repr(exception)
        )

        error = "Unable to perform demand simulation. Check the terminal."

    finally:

        cursor.close()
        db.close()

    return render_template(
        'demand_simulation.html',
        products=products,
        simulation=simulation,
        selected_product=selected_product,
        error=error
    )


if __name__ == '__main__':
    print("Demand Simulation Blueprint Ready")