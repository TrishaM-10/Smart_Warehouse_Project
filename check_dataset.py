import pandas as pd

file_path = "dataset/sales_train_validation.csv"

print("\nREADING M5 PRODUCT INFORMATION...\n")

df = pd.read_csv(
    file_path,
    usecols=[
        "item_id",
        "dept_id",
        "cat_id",
        "store_id",
        "state_id"
    ]
)

print("Total product-store records:", len(df))

print("\nPRODUCT CATEGORIES:")
print(df["cat_id"].value_counts())

print("\nDEPARTMENTS:")
print(df["dept_id"].value_counts())

print("\nSTORES:")
print(df["store_id"].unique())

print("\nSAMPLE PRODUCTS:")
print(df[["item_id", "dept_id", "cat_id"]].head(10).to_string(index=False))

print("\nINSPECTION COMPLETED!")