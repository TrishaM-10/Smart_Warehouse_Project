from flask import Blueprint, render_template, request, flash
from database.db_connection import get_db_connection
from ml_model.prediction import forecast_product

prediction_bp = Blueprint('prediction_module', __name__)


@prediction_bp.route('/prediction', methods=['GET', 'POST'])
def prediction_page():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    try:
        cursor = db.cursor(dictionary=True)

        cursor.execute("""
            SELECT product_id, product_name
            FROM products
            ORDER BY product_name
        """)

        products = cursor.fetchall()

    except Exception as error:
        print("Prediction Page Error:", error)
        return "Unable to load products."

    finally:
        if db:
            db.close()

    prediction = None
    selected_product = None

    if request.method == 'POST':

        try:
            product_id = request.form.get('product_id')

            if not product_id:
                flash("Please select a product.", "error")

            else:
                selected_product = int(product_id)

                valid_product_ids = {
                    product['product_id'] for product in products
                }

                if selected_product not in valid_product_ids:
                    flash("Please select a valid product.", "error")
                    selected_product = None

                else:
                    prediction = forecast_product(selected_product)

                    if prediction is None:
                        flash(
                            "Unable to generate demand prediction.",
                            "error"
                        )

                    elif prediction.get('error'):
                        flash(prediction['error'], "error")
                        prediction = None

        except (ValueError, TypeError):
            selected_product = None
            flash("Invalid product selection.", "error")

        except Exception as error:
            print("Forecasting Error:", error)
            prediction = None
            flash(
                "Something went wrong while generating the prediction.",
                "error"
            )

    return render_template(
        'prediction.html',
        products=products,
        prediction=prediction,
        selected_product=selected_product
    )