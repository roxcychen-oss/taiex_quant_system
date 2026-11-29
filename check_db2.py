import duckdb

conn = duckdb.connect("data/duckdb/taiex_30yr.duckdb", read_only=True)

print(conn.execute("SELECT DISTINCT stock_id FROM daily_quotes").fetchdf())

print(conn.execute("""
SELECT date, close, volume
FROM daily_quotes
ORDER BY date
LIMIT 5
""").fetchdf())

print(conn.execute("""
SELECT date, close, volume
FROM daily_quotes
ORDER BY date DESC
LIMIT 5
""").fetchdf())

print(conn.execute("""
SELECT COUNT(*) AS future_rows
FROM daily_quotes
WHERE date > CURRENT_DATE
""").fetchdf())

print(conn.execute("""
SELECT MIN(close) AS min_close, MAX(close) AS max_close
FROM daily_quotes
""").fetchdf())

conn.close()