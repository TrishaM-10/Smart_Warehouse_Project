from flask import Blueprint, render_template
from database.db_connection import get_db_connection


supplier_risk_bp = Blueprint('supplier_risk', __name__)


@supplier_risk_bp.route('/supplier-risk')
def supplier_risk():

    db = get_db_connection()

    if db is None:
        return "Database connection failed!"

    cursor = db.cursor(dictionary=True)

    try:

        cursor.execute("""
            SELECT
                s.supplier_id,
                s.supplier_name,
                s.contact_person,
                s.phone,
                s.delivery_lead_time,
                COUNT(DISTINCT p.product_id) AS products_supplied

            FROM suppliers s

            LEFT JOIN products p
                ON s.supplier_id = p.supplier_id

            GROUP BY
                s.supplier_id,
                s.supplier_name,
                s.contact_person,
                s.phone,
                s.delivery_lead_time

            ORDER BY s.supplier_name
        """)

        suppliers = cursor.fetchall()

        low_risk = 0
        medium_risk = 0
        high_risk = 0
        unassigned_count = 0

        for supplier in suppliers:

            lead_time = int(supplier['delivery_lead_time'] or 0)
            products = int(supplier['products_supplied'] or 0)

            risk_reasons = []

            # Handle suppliers without assigned products

            if products == 0:

                supplier['risk_score'] = None
                supplier['risk_level'] = "Unassigned"

                supplier['risk_reasons'] = [
                    "No products are currently assigned to this supplier."
                ]

                unassigned_count += 1
                continue

            # 1. Delivery lead-time risk

            if lead_time <= 3:

                lead_score = 20

            elif lead_time <= 6:

                lead_score = 40
                risk_reasons.append(
                    "Moderate delivery lead time"
                )

            else:

                lead_score = 70
                risk_reasons.append(
                    "Long delivery lead time"
                )

            # 2. Product dependency risk

            if products <= 1:

                dependency_score = 10

            elif products <= 3:

                dependency_score = 20

            else:

                dependency_score = 30
                risk_reasons.append(
                    "High product dependency"
                )

            # 3. Calculate overall risk score

            risk_score = min(
                lead_score + dependency_score,
                100
            )

            # 4. Classify supplier risk

            if risk_score <= 40:

                risk_level = "Low"
                low_risk += 1

                if not risk_reasons:
                    risk_reasons.append(
                        "Short delivery lead time and low product dependency"
                    )

            elif risk_score <= 65:

                risk_level = "Medium"
                medium_risk += 1

                if not risk_reasons:
                    risk_reasons.append(
                        "Moderate supplier dependency"
                    )

            else:

                risk_level = "High"
                high_risk += 1

                if not risk_reasons:
                    risk_reasons.append(
                        "High combined supplier risk"
                    )

            # Store results for the HTML page

            supplier['risk_score'] = risk_score
            supplier['risk_level'] = risk_level
            supplier['risk_reasons'] = risk_reasons

        # Summary statistics

        summary = {
            'total_suppliers': len(suppliers),
            'low_risk': low_risk,
            'medium_risk': medium_risk,
            'high_risk': high_risk,
            'unassigned_count': unassigned_count
        }

        return render_template(
            'supplier_risk.html',
            suppliers=suppliers,
            summary=summary
        )

    except Exception as error:

        print("Supplier Risk Error:", repr(error))

        return "Unable to calculate supplier risk."

    finally:

        cursor.close()
        db.close()