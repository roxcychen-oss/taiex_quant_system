import duckdb
import pandas as pd
import yfinance as yf

raw = yf.download("^TWII", period="max", interval="1d",
                  progress=False, auto_adjust=False)
if raw.empty:
    raise SystemExit("下載失敗:yfinance 沒有回傳資料")

if isinstance(raw.columns, pd.MultiIndex):
    raw.columns = raw.columns.get_level_values(0)
raw = raw.reset_index()

res = pd.DataFrame({
    "date": pd.to_datetime(raw["Date"]).dt.date,
    "stock_id": "TAIEX",
    "open": raw["Open"],
    "high": raw["High"],
    "low": raw["Low"],
    "close": raw["Close"],
    "volume": raw["Volume"],
}).dropna(subset=["close"]).sort_values("date")

today = pd.Timestamp.today().date()
print("列數:", len(res))
print("起訖:", res["date"].min(), "~", res["date"].max())
print("未來日期列數:", int((res["date"] > today).sum()))
print("收盤價不同值數量:", res["close"].nunique())
print("收盤價範圍:", round(res["close"].min(), 2), "~", round(res["close"].max(), 2))
print(res.tail(3))

conn = duckdb.connect("data/duckdb/taiex_real.duckdb")
conn.execute("CREATE OR REPLACE TABLE daily_quotes AS SELECT * FROM res")
conn.close()
print("已寫入 data/duckdb/taiex_real.duckdb")