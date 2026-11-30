import pandas as pd
import os

DATASET_PATH = "dataset"

sales_file = os.path.join(
    DATASET_PATH,
    "sales_train_validation.csv"
)

calendar_file = os.path.join(
    DATASET_PATH,
    "calendar.csv"
)

print("Preparing M5 food sales dataset...")

# Read column names
columns = pd.read_csv(sales_file, nrows=0).columns.tolist()

# Select the latest 365 days
day_columns = [
    col for col in columns
    if col.startswith("d_")
]

selected_days = day_columns[-365:]

print("Loading sales data...")

# Load only required columns
use_columns = ["item_id", "cat_id"] + selected_days

df = pd.read_csv(
    sales_file,
    usecols=use_columns
)

# Keep only food products
df = df[df["cat_id"] == "FOODS"].copy()

print("Food product-store records:", len(df))

# Combine sales across all stores
daily_sales = df.groupby("item_id")[selected_days].sum()

# Select top 100 products by total sales
top_products = (
    daily_sales.sum(axis=1)
    .nlargest(100)
    .index
)

daily_sales = daily_sales.loc[top_products]

# Convert into daily records
daily_sales = daily_sales.reset_index()

long_df = daily_sales.melt(
    id_vars="item_id",
    var_name="day",
    value_name="sales"
)

# Load calendar
calendar = pd.read_csv(calendar_file)

# Match day IDs with actual dates
long_df = long_df.merge(
    calendar[["d", "date"]],
    left_on="day",
    right_on="d",
    how="left"
)

long_df["date"] = pd.to_datetime(long_df["date"])

# Sort records
long_df = long_df.sort_values(
    ["item_id", "date"]
)

# Save processed dataset
output_file = os.path.join(
    DATASET_PATH,
    "m5_foods_sample.csv"
)

long_df[
    ["item_id", "date", "sales"]
].to_csv(output_file, index=False)

print("\n" + "=" * 45)
print("DATASET PREPARATION COMPLETED!")
print("=" * 45)

print("Selected products:", long_df["item_id"].nunique())
print("Total daily records:", len(long_df))
print("Saved to:", output_file)

print("\nSample records:")
print(long_df.head(10).to_string(index=False))
