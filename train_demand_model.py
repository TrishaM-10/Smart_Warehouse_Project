
import pandas as pd
import numpy as np
import joblib
import os

from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error

print("Loading prepared sales dataset...")

# Load dataset
df = pd.read_csv("dataset/m5_foods_sample.csv")

df["date"] = pd.to_datetime(df["date"])

df = df.sort_values(["item_id", "date"]).reset_index(drop=True)

print("Creating ML features...")

# Previous sales
group = df.groupby("item_id")["sales"]

df["lag_1"] = group.shift(1)
df["lag_7"] = group.shift(7)
df["lag_14"] = group.shift(14)

# Average sales over previous days
df["rolling_mean_7"] = df.groupby("item_id")["sales"].transform(
    lambda x: x.shift(1).rolling(7).mean()
)

df["rolling_mean_28"] = df.groupby("item_id")["sales"].transform(
    lambda x: x.shift(1).rolling(28).mean()
)

# Date features
df["day_of_week"] = df["date"].dt.dayofweek
df["month"] = df["date"].dt.month

# Remove rows without sufficient history
df = df.dropna().reset_index(drop=True)

# Use the final 28 days for testing
split_date = df["date"].max() - pd.Timedelta(days=27)

train = df[df["date"] < split_date]
test = df[df["date"] >= split_date]

features = [
    "lag_1",
    "lag_7",
    "lag_14",
    "rolling_mean_7",
    "rolling_mean_28",
    "day_of_week",
    "month"
]

X_train = train[features]
y_train = train["sales"]

X_test = test[features]
y_test = test["sales"]

print("\nTraining Random Forest model...")

model = RandomForestRegressor(
    n_estimators=100,
    random_state=42,
    n_jobs=-1
)

model.fit(X_train, y_train)

print("Model training completed!")

# Evaluate model
predictions = model.predict(X_test)

mae = mean_absolute_error(y_test, predictions)
rmse = np.sqrt(mean_squared_error(y_test, predictions))

wape = (
    np.sum(np.abs(y_test - predictions))
    / np.sum(y_test)
) * 100

# Save model
os.makedirs("ml_model", exist_ok=True)

joblib.dump(model, "ml_model/random_forest_demand_model.pkl")

# Save evaluation results
with open("ml_model/model_metrics.txt", "w") as file:
    file.write(f"MAE: {mae:.2f}\n")
    file.write(f"RMSE: {rmse:.2f}\n")
    file.write(f"WAPE: {wape:.2f}%\n")

print("\n===================================")
print("MODEL EVALUATION RESULTS")
print("===================================")

print(f"Training records: {len(X_train)}")
print(f"Testing records: {len(X_test)}")

print(f"MAE: {mae:.2f}")
print(f"RMSE: {rmse:.2f}")
print(f"WAPE: {wape:.2f}%")

print("\nModel saved successfully!")
print("Location: ml_model/random_forest_demand_model.pkl")
print("Evaluation: ml_model/model_metrics.txt")
