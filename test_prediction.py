import pandas as pd
import joblib

print("Loading trained model...")

model = joblib.load(
    "ml_model/random_forest_demand_model.pkl"
)

df = pd.read_csv("dataset/m5_foods_sample.csv")
df["date"] = pd.to_datetime(df["date"])

predictions = []

for item_id, group in df.groupby("item_id"):

    group = group.sort_values("date")
    sales = group["sales"].tolist()

    last_date = group["date"].iloc[-1]
    next_date = last_date + pd.Timedelta(days=1)

    features = pd.DataFrame([{
        "lag_1": sales[-1],
        "lag_7": sales[-7],
        "lag_14": sales[-14],
        "rolling_mean_7": sum(sales[-7:]) / 7,
        "rolling_mean_28": sum(sales[-28:]) / 28,
        "day_of_week": next_date.dayofweek,
        "month": next_date.month
    }])

    predicted_sales = model.predict(features)[0]

    predictions.append({
        "Product": item_id,
        "Predicted Demand": round(max(0, predicted_sales), 2)
    })

result = pd.DataFrame(predictions)

print("\nNEXT DAY DEMAND PREDICTIONS")
print("=" * 45)

print(result.head(10).to_string(index=False))

result.to_csv(
    "ml_model/demand_predictions.csv",
    index=False
)

print("\nPredictions saved successfully!")
