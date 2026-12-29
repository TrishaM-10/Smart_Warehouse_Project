import math
import traceback

from flask import Blueprint, render_template, request
from database.db_connection import get_db_connection
from ml_model.prediction import forecast_product


simulation_bp = Blueprint('demand_simulation', __name__)


@simulation_bp.route('/demand-simulation', methods=['GET', 'POST'])
def demand_simulation():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = None

    products = []
    simulation = None
    selected_product = None
    error = None

    try:

        cursor = db.cursor(dictionary=True)

        # FETCH AVAILABLE PRODUCTS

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

        # PROCESS SIMULATION FORM

        if request.method == 'POST':

            # VALIDATE INPUTS

            try:

                product_id = int(
                    request.form.get('product_id', '')
                )

                demand_change = float(
                    request.form.get('demand_change', '')
                )

            except (ValueError, TypeError):

                raise ValueError(
                    "Please select a product and enter a valid demand change."
                )

            if not math.isfinite(demand_change):

                raise ValueError(
                    "Please enter a valid demand percentage."
                )

            if not -50 <= demand_change <= 100:

                raise ValueError(
                    "Demand change must be between -50% and +100%."
                )

            # FIND SELECTED PRODUCT

            selected_product = next(
                (
                    product for product in products
                    if product['product_id'] == product_id
                ),
                None
            )

            if selected_product is None:

                raise ValueError(
                    "Selected product not found."
                )

            # GENERATE ORIGINAL DEMAND FORECAST

            prediction = forecast_product(product_id)

            if not prediction or not isinstance(prediction, dict):

                raise ValueError(
                    "Unable to generate demand forecast for this product."
                )

            if 'error' in prediction:

                raise ValueError(
                    str(prediction['error'])
                )

            forecast = prediction.get('forecast', [])

            if not forecast:

                raise ValueError(
                    "No demand forecast is available for this product."
                )

            # CALCULATE ORIGINAL FORECAST DEMAND

            original_demand = 0

            for day in forecast:

                predicted_value = float(
                    day['predicted_demand']
                )

                if not math.isfinite(predicted_value):

                    raise ValueError(
                        "Invalid demand value returned by prediction model."
                    )

                original_demand += max(
                    0,
                    predicted_value
                )

            # APPLY DEMAND CHANGE

            simulated_demand = (
                original_demand *
                (1 + demand_change / 100)
            )

            # CURRENT INVENTORY DETAILS

            current_stock = float(
                selected_product['current_stock'] or 0
            )

            minimum_stock = float(
                selected_product['minimum_stock'] or 0
            )

            unit_price = float(
                selected_product['unit_price'] or 0
            )

            # PROJECTED INVENTORY AFTER FORECAST PERIOD

            projected_stock = (
                current_stock - simulated_demand
            )

            # RECOMMENDED REORDER QUANTITY
            # Maintains minimum stock after expected demand.

            reorder_quantity = math.ceil(
                max(
                    0,
                    simulated_demand
                    + minimum_stock
                    - current_stock
                )
            )

            # ESTIMATED REORDER COST

            estimated_cost = (
                reorder_quantity * unit_price
            )

            # DETERMINE INVENTORY STATUS

            if projected_stock < 0:

                stock_status = "Stockout Expected"

            elif projected_stock < minimum_stock:

                stock_status = "Low Stock"

            else:

                stock_status = "Sufficient Stock"

            # STORE SIMULATION RESULTS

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

        traceback.print_exc()

        error = (
            "Unable to perform demand simulation. "
            "Please check the prediction model and database."
        )

    finally:

        if cursor:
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