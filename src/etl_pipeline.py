from datetime import datetime, date
import glob
import os
import duckdb
import pandas as pd

# 定義路徑
DB_PATH = "data/duckdb/taiex_30yr.duckdb"
RAW_DIR = "data/raw/"
PROCESSED_DIR = "data/processed/"


def init_database():
  """自動建立目錄與 DuckDB 資料庫架構"""
  os.makedirs("data/duckdb", exist_ok=True)
  os.makedirs(PROCESSED_DIR, exist_ok=True)

  conn = duckdb.connect(DB_PATH)
  conn.execute("""
        CREATE TABLE IF NOT EXISTS daily_quotes (
            date DATE,
            stock_id VARCHAR,
            stock_name VARCHAR,
            status VARCHAR,
            open DOUBLE,
            high DOUBLE,
            low DOUBLE,
            close DOUBLE,
            volume BIGINT,
            turnover BIGINT,
            adjusted_close DOUBLE,
            foreign_net_buy BIGINT,
            investment_trust_net_buy BIGINT,
            dealer_net_buy BIGINT,
            margin_balance BIGINT,
            short_balance BIGINT,
            PRIMARY KEY (date, stock_id)
        );
    """)
  conn.close()
  print("[INFO] DuckDB 資料庫與資料夾結構已自動建立完成。")


def run_etl_pipeline():
  """批次讀取 data/raw/ 的年度 CSV，自動補齊 16 個標準欄位後匯入 DuckDB"""
  init_database()

  csv_files = glob.glob(os.path.join(RAW_DIR, "taiex_daily_*.csv"))
  if not csv_files:
    print("[WARNING] 找不到任何原始 CSV 檔案，請確認 data/raw/ 內容。")
    return

  conn = duckdb.connect(DB_PATH)

  # 定義資料庫完整的 16 個標準欄位
  expected_columns = [
      "date",
      "stock_id",
      "stock_name",
      "status",
      "open",
      "high",
      "low",
      "close",
      "volume",
      "turnover",
      "adjusted_close",
      "foreign_net_buy",
      "investment_trust_net_buy",
      "dealer_net_buy",
      "margin_balance",
      "short_balance",
  ]

  for file_path in csv_files:
    print(f"[ETL] 正在清洗與對齊檔案: {file_path} ...")
    df = pd.read_csv(file_path)

    # 基礎清洗
    df["date"] = pd.to_datetime(df["date"]).dt.date
    df["stock_id"] = df["stock_id"].astype(str).str.zfill(4)

    # 自動補齊 CSV 中缺少的欄位（防止欄位不匹配錯誤）
    if "stock_name" not in df.columns:
      df["stock_name"] = "台積電"
    if "status" not in df.columns:
      df["status"] = "ACTIVE"

    numeric_cols = [
        "open",
        "high",
        "low",
        "close",
        "volume",
        "turnover",
        "adjusted_close",
        "foreign_net_buy",
        "investment_trust_net_buy",
        "dealer_net_buy",
        "margin_balance",
        "short_balance",
    ]
    for col in numeric_cols:
      if col not in df.columns:
        df[col] = 0
      else:
        df[col] = df[col].fillna(0)

    # 確保 DataFrame 欄位順序與資料庫完全一致
    df = df[expected_columns]

    # 1. 寫入 DuckDB
    conn.register("df_temp", df)
    conn.execute(
        "INSERT OR REPLACE INTO daily_quotes SELECT * FROM df_temp;"
    )
    conn.unregister("df_temp")

    # 2. 存一份 Parquet 壓縮檔至 data/processed/
    year_str = os.path.basename(file_path).replace(".csv", "").split("_")[-1]
    parquet_path = os.path.join(PROCESSED_DIR, f"taiex_clean_{year_str}.parquet")
    df.to_parquet(parquet_path, index=False)

  conn.close()
  print(
      "[SUCCESS] 30年歷史數據 ETL 管線執行完畢！data/duckdb/ 與"
      " data/processed/ 已成功生成。"
  )


if __name__ == "__main__":
  run_etl_pipeline()