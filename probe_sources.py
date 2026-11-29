"""資料來源探測腳本:只讀取、不寫入資料庫,不會改動您的任何檔案。
用途:印出 Yahoo / 臺灣銀行 / 證交所 / 櫃買中心 的真實回應格式,
      讓我依實際格式撰寫正確的解析程式。完整原始回應會存到 probe_out 資料夾。
執行:python probe_sources.py
"""
import http.cookiejar
import json
import os
import ssl
import urllib.request
from datetime import datetime, timedelta

OUT = "probe_out"
os.makedirs(OUT, exist_ok=True)
UA = {"User-Agent": "Mozilla/5.0 (personal research dashboard probe)"}


def fetch(url, opener=None, name=None):
    """回傳 (狀態, 文字)。SSL 驗證失敗時會註明並以『不驗證』重試(僅供探測)。"""
    req = urllib.request.Request(url, headers=UA)
    note = ""
    for verify in (True, False):
        try:
            ctx = None if verify else ssl._create_unverified_context()
            if opener is not None and verify:
                resp = opener.open(req, timeout=15)
            else:
                resp = urllib.request.urlopen(req, timeout=15, context=ctx)
            raw = resp.read()
            code = resp.status
            for enc in ("utf-8-sig", "big5", "cp950"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    text = raw.decode("utf-8", errors="replace")
            if not verify:
                note = " [SSL 驗證失敗,已改用不驗證重試]"
            if name:
                with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
                    f.write(text)
            return f"HTTP {code}{note}", text
        except ssl.SSLError as e:
            note = f" [SSL 錯誤: {e}]"
            continue
        except Exception as e:
            return f"錯誤: {type(e).__name__}: {e}{note}", ""
    return f"失敗{note}", ""


def show(title, status, text, lines=6, width=200):
    print("=" * 70)
    print(title)
    print("狀態:", status, "｜ 長度:", len(text))
    for line in text.splitlines()[:lines]:
        print("  ", line[:width])


def show_json(title, status, text):
    print("=" * 70)
    print(title)
    print("狀態:", status, "｜ 長度:", len(text))
    try:
        data = json.loads(text)
    except Exception:
        print("  (不是 JSON)", text[:200].replace("\n", " "))
        return None
    if isinstance(data, list):
        print("  筆數:", len(data))
        if data:
            print("  第一筆:", json.dumps(data[0], ensure_ascii=False)[:400])
            print("  最後一筆:", json.dumps(data[-1], ensure_ascii=False)[:400])
    else:
        print("  keys:", list(data.keys())[:12])
        print("  內容:", json.dumps(data, ensure_ascii=False)[:500])
    return data


# ── 1. Yahoo:^TWII 最近 5 日(用來診斷漲跌計算) ──
try:
    import yfinance as yf

    df = yf.download("^TWII", period="5d", interval="1d", progress=False, auto_adjust=False)
    if hasattr(df.columns, "get_level_values"):
        df.columns = df.columns.get_level_values(0)
    print("=" * 70)
    print("Yahoo ^TWII 最近 5 日(日期 / 收盤 / 成交量)")
    print(df[["Close", "Volume"]].to_string())
except Exception as e:
    print("Yahoo 失敗:", type(e).__name__, e)

# ── 2. 臺灣銀行 ──
st, tx = fetch("https://rate.bot.com.tw/xrt/flcsv/0/day", name="bot_day.csv")
show("臺銀 今日全幣別 CSV(前 3 行)", st, tx, lines=3)

today = datetime.now().date()
for back in range(0, 8):
    d = today - timedelta(days=back)
    if d.weekday() >= 5:
        continue
    st, tx = fetch(f"https://rate.bot.com.tw/xrt/flcsv/0/{d:%Y-%m-%d}/USD", name=f"bot_usd_{d:%Y%m%d}.csv")
    if tx.strip():
        show(f"臺銀 USD 單日 CSV {d:%Y-%m-%d}(前 4 行)", st, tx, lines=4)
        print("   ...最後 2 行:")
        for line in tx.strip().splitlines()[-2:]:
            print("  ", line[:200])
        break
else:
    print("臺銀 USD 單日 CSV:近 8 天都沒有資料")

for back in range(0, 8):
    d = today - timedelta(days=back)
    if d.weekday() >= 5:
        continue
    st, tx = fetch(f"https://rate.bot.com.tw/gold/chart/{d:%Y-%m-%d}/TWD/", name=f"bot_gold_{d:%Y%m%d}.html")
    import re

    hits = re.findall(r"\d{1,2}:\d{2}[^<]{0,40}", re.sub(r"<[^>]+>", " ", tx))
    if "1公克" in tx:
        print("=" * 70)
        print(f"臺銀 黃金存摺 {d:%Y-%m-%d}:狀態 {st}")
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", tx))
        idx = text.find("1公克")
        print("   片段:", text[max(0, idx - 60): idx + 120])
        break
else:
    print("臺銀黃金:近 8 天都沒有資料")

# ── 3. 證交所 OpenAPI / 櫃買中心 ──
for title, url, name in [
    ("證交所 FMTQIK(每日成交資訊,含大盤收盤與漲跌)", "https://openapi.twse.com.tw/v1/exchangeReport/FMTQIK", "twse_fmtqik.json"),
    ("證交所 MI_5MINS_HIST(加權指數開高低收)", "https://openapi.twse.com.tw/v1/indicesReport/MI_5MINS_HIST", "twse_hist.json"),
    ("證交所 STOCK_DAY_ALL(全部上市股票最新日行情)", "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", "twse_stock_day_all.json"),
    ("櫃買中心 上櫃每日收盤行情", "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes", "tpex_close.json"),
]:
    st, tx = fetch(url, name=name)
    data = show_json(title, st, tx)
    if data and isinstance(data, list) and "STOCK_DAY_ALL" in url:
        hit = [r for r in data if "2330" in json.dumps(r, ensure_ascii=False)][:1]
        print("  2330 範例:", json.dumps(hit, ensure_ascii=False)[:400])
    if data and isinstance(data, list) and "tpex" in url:
        hit = [r for r in data if "3491" in json.dumps(r, ensure_ascii=False)][:1]
        print("  3491 範例:", json.dumps(hit, ensure_ascii=False)[:400])

# ── 4. 證交所即時資訊(MIS,非官方公開 API,需先取得 cookie) ──
try:
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    fetch("https://mis.twse.com.tw/stock/index.jsp", opener=opener)
    st, tx = fetch(
        "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=tse_t00.tw|tse_2330.tw|otc_3491.tw&json=1&delay=0",
        opener=opener,
        name="mis.json",
    )
    show_json("證交所 MIS 即時(加權指數 / 2330 / 3491)", st, tx)
except Exception as e:
    print("MIS 失敗:", type(e).__name__, e)

print("=" * 70)
print("完成。請把以上輸出(可分次截圖)貼給我;完整原始回應在 probe_out 資料夾。")