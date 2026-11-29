import duckdb

conn = duckdb.connect("data/duckdb/taiex_30yr.duckdb", read_only=True)
print(conn.execute("""
SELECT COUNT(DISTINCT stock_id) AS stocks,
       MIN(date) AS first_date,
       MAX(date) AS last_date,
       COUNT(*) AS rows
FROM daily_quotes
""").fetchdf())
conn.close()