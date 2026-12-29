import pandas as pd
import numpy as np

from datetime import date, timedelta

from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error

from database.db_connection import get_db_connection


# =========================================
# 1. FETCH HISTORICAL SALES DATA
# =========================================

def get_sales_data(product_id):

    db = get_db_connection()

    if db is None:
        print("Database connection failed!")
        return pd.DataFrame()

    cursor = None

    try:

        cursor = db.cursor(dictionary=True)

        query = """
            SELECT
                DATE(sale_date) AS sale_date,
                SUM(quantity_sold) AS daily_sales
            FROM sales
            WHERE product_id = %s
              AND sale_date <= CURDATE()
            GROUP BY DATE(sale_date)
            ORDER BY DATE(sale_date)
        """

        cursor.execute(query, (product_id,))

        records = cursor.fetchall()

        df = pd.DataFrame(records)

        if df.empty:
            return df

        df['sale_date'] = pd.to_datetime(
            df['sale_date'],
            errors='coerce'
        )

        df['daily_sales'] = pd.to_numeric(
            df['daily_sales'],
            errors='coerce'
        )

        df = df.dropna(
            subset=['sale_date', 'daily_sales']
        )

        df = df[df['daily_sales'] >= 0]

        df = df.sort_values('sale_date')

        return df.reset_index(drop=True)

    except Exception as error:

        print("Sales Data Error:", repr(error))

        return pd.DataFrame()

    finally:

        if cursor is not None:
            cursor.close()

        db.close()


# =========================================
# 2. PREPARE DATA FOR MACHINE LEARNING
# =========================================

def prepare_data(df):

    df = df.copy()

    df['sale_date'] = pd.to_datetime(df['sale_date'])

    df = df.sort_values('sale_date')

    df = df.set_index('sale_date')

    # Fill missing calendar dates between
    # the first and last recorded sales dates.

    full_dates = pd.date_range(
        start=df.index.min(),
        end=df.index.max(),
        freq='D'
    )

    df = df.reindex(full_dates)

    df.index.name = 'sale_date'

    df['daily_sales'] = df['daily_sales'].fillna(0.0)

    df = df.reset_index()

    # Date features

    df['day'] = df['sale_date'].dt.day

    df['month'] = df['sale_date'].dt.month

    df['day_of_week'] = df['sale_date'].dt.dayofweek

    # Previous-day sales

    df['lag_1'] = df['daily_sales'].shift(1)

    # Sales from seven days earlier

    df['lag_7'] = df['daily_sales'].shift(7)

    # Average sales of previous seven days

    df['rolling_7'] = (
        df['daily_sales']
        .shift(1)
        .rolling(window=7)
        .mean()
    )

    df = df.dropna().reset_index(drop=True)

    return df


# =========================================
# 3. FORECAST PRODUCT DEMAND
# =========================================

def forecast_product(product_id):

    try:

        # Fetch historical sales

        df = get_sales_data(product_id)

        if df.empty:

            return {
                'error': 'No sales history available for this product.'
            }

        today = date.today()

        latest_recorded_date = df['sale_date'].max().date()

        # Check how many recent calendar days
        # have no recorded sales entries.

        missing_recent_days = max(
            0,
            (today - latest_recorded_date).days - 1
        )

        warning = None

        if missing_recent_days > 0:

            warning = (
                f"No sales records were found for the last "
                f"{missing_recent_days} day(s) before today. "
                f"Missing recent values have been estimated "
                f"using historical average sales. "
                f"Forecast reliability may be affected."
            )

        # Prepare machine learning dataset

        prepared_df = prepare_data(df)

        if len(prepared_df) < 10:

            return {
                'error': (
                    'Not enough historical data. '
                    'At least 17 calendar days are required.'
                )
            }

        # Features used by Random Forest

        features = [
            'day',
            'month',
            'day_of_week',
            'lag_1',
            'lag_7',
            'rolling_7'
        ]

        X = prepared_df[features].astype(float)

        y = prepared_df['daily_sales'].astype(float)

        # =====================================
        # 4. CHRONOLOGICAL TRAIN / TEST SPLIT
        # =====================================

        split_index = int(len(prepared_df) * 0.8)

        X_train = X.iloc[:split_index]

        X_test = X.iloc[split_index:]

        y_train = y.iloc[:split_index]

        y_test = y.iloc[split_index:]

        if len(X_train) < 5 or len(X_test) < 1:

            return {
                'error': 'Insufficient data for model evaluation.'
            }

        # =====================================
        # 5. TRAIN RANDOM FOREST MODEL
        # =====================================

        model = RandomForestRegressor(
            n_estimators=100,
            random_state=42,
            max_depth=8,
            min_samples_leaf=1
        )

        model.fit(X_train, y_train)

        # =====================================
        # 6. EVALUATE MODEL
        # =====================================

        test_predictions = model.predict(X_test)

        mae = mean_absolute_error(
            y_test,
            test_predictions
        )

        rmse = np.sqrt(
            mean_squared_error(
                y_test,
                test_predictions
            )
        )

        # =====================================
        # 7. TRAIN FINAL MODEL
        # =====================================

        final_model = RandomForestRegressor(
            n_estimators=100,
            random_state=42,
            max_depth=8,
            min_samples_leaf=1
        )

        # Train using all available prepared data.

        final_model.fit(X, y)

        # =====================================
        # 8. PREPARE FORECAST HISTORY
        # =====================================

        history = df.set_index('sale_date')['daily_sales'].copy()

        history = history.reindex(
            pd.date_range(
                start=history.index.min(),
                end=history.index.max(),
                freq='D'
            ),
            fill_value=0.0
        )

        forecast_history = history.copy()

        # Estimate missing recent days using
        # the average of the previous seven days.

        if missing_recent_days > 0:

            recent_average = float(
                history.tail(7).mean()
            )

            yesterday = pd.Timestamp(
                today - timedelta(days=1)
            )

            missing_dates = pd.date_range(
                start=history.index.max() + timedelta(days=1),
                end=yesterday,
                freq='D'
            )

            for missing_date in missing_dates:

                forecast_history.loc[missing_date] = recent_average

        forecast_history = forecast_history.sort_index()

        last_sales = forecast_history.astype(float).tolist()

        if len(last_sales) < 7:

            return {
                'error': 'Not enough historical sales for forecasting.'
            }

        # =====================================
        # 9. GENERATE NEXT 7 DAYS FORECAST
        # =====================================

        forecast_start = today + timedelta(days=1)

        forecast = []

        for i in range(7):

            next_date = pd.Timestamp(
                forecast_start + timedelta(days=i)
            )

            # Previous-day demand

            lag_1 = float(last_sales[-1])

            # Demand seven days earlier

            lag_7 = float(last_sales[-7])

            # Average demand over previous seven days

            rolling_7 = float(
                np.mean(last_sales[-7:])
            )

            input_data = pd.DataFrame([{

                'day': next_date.day,

                'month': next_date.month,

                'day_of_week': next_date.dayofweek,

                'lag_1': lag_1,

                'lag_7': lag_7,

                'rolling_7': rolling_7

            }])

            predicted_demand = float(
                final_model.predict(
                    input_data[features]
                )[0]
            )

            predicted_demand = max(
                0.0,
                predicted_demand
            )

            forecast.append({

                'date': next_date.strftime('%d-%m-%Y'),

                'predicted_demand': round(
                    predicted_demand,
                    2
                )

            })

            # Add prediction to history for
            # the next forecasting iteration.

            last_sales.append(predicted_demand)

        # =====================================
        # 10. CALCULATE DEMAND TREND
        # =====================================

        previous_average = float(
            forecast_history.tail(7).mean()
        )

        average_demand = float(
            np.mean([
                item['predicted_demand']
                for item in forecast
            ])
        )

        if average_demand > previous_average * 1.05:

            trend = 'Increasing'

        elif average_demand < previous_average * 0.95:

            trend = 'Decreasing'

        else:

            trend = 'Stable'

        # =====================================
        # 11. RETURN RESULTS
        # =====================================

        return {

            'forecast': forecast,

            'average_demand': round(
                average_demand,
                2
            ),

            'previous_average': round(
                previous_average,
                2
            ),

            'trend': trend,

            'mae': round(
                float(mae),
                2
            ),

            'rmse': round(
                float(rmse),
                2
            ),

            'warning': warning

        }

    except Exception as error:

        print("Demand Prediction Error:", repr(error))

        return {
            'error': 'An error occurred while generating the demand forecast.'
        }