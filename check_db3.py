import duckdb

conn = duckdb.connect("data/duckdb/taiex_real.duckdb", read_only=True)

print(conn.execute("""
SELECT date, close, close / LAG(close) OVER (ORDER BY date) - 1 AS ret
FROM daily_quotes
QUALIFY ABS(close / LAG(close) OVER (ORDER BY date) - 1) > 0.07
ORDER BY date
""").fetchdf())

print(conn.execute("""
SELECT date,
       date - LAG(date) OVER (ORDER BY date) AS gap_days
FROM daily_quotes
QUALIFY date - LAG(date) OVER (ORDER BY date) > 10
ORDER BY gap_days DESC
""").fetchdf())

print(conn.execute("""
SELECT date, close FROM daily_quotes
WHERE date IN ('2008-11-20', '2020-03-19', '2024-08-05')
""").fetchdf())

conn.close()