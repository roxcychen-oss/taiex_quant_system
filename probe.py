"""臺灣銀行官方開放資料 API 探測(只讀取 API 說明文件,不寫入任何資料庫)。
政府資料開放平臺的臺灣銀行資料集備註載明 API 說明文件位於
https://govdata.bot.com.tw/v3/api-docs ,本腳本列出其中與匯率、黃金相關的端點。
執行:python probe_bot_open_data.py
"""
import json
import os
import urllib.request

OUT = "probe_out"
os.makedirs(OUT, exist_ok=True)
URL = "https://govdata.bot.com.tw/v3/api-docs"
KEYWORDS = ("匯率", "黃金", "牌價", "exchange", "rate", "gold", "xrt", "spot", "close")

req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0 (personal research dashboard probe)"})
try:
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read()
        status = resp.status
except Exception as e:
    raise SystemExit(f"讀取失敗:{type(e).__name__}: {e}")

text = raw.decode("utf-8", errors="replace")
with open(os.path.join(OUT, "bot_api_docs.json"), "w", encoding="utf-8") as f:
    f.write(text)
print("HTTP", status, "長度", len(text))
if "Challenge Validation" in text[:600]:
    raise SystemExit("回應是驗證挑戰頁(Challenge Validation),無法自動讀取;請改用瀏覽器開啟 https://govdata.bot.com.tw/swagger-ui.html 並截圖端點清單。")

try:
    doc = json.loads(text)
except Exception:
    raise SystemExit("回應不是 JSON,開頭內容:" + text[:300].replace("\n", " "))

paths = doc.get("paths", {})
print("端點總數:", len(paths))
hits = []
for path, methods in paths.items():
    for method, info in methods.items():
        if not isinstance(info, dict):
            continue
        blob = (path + " " + str(info.get("summary", "")) + " " + str(info.get("description", ""))).lower()
        if any(k.lower() in blob for k in KEYWORDS):
            params = [p.get("name") for p in info.get("parameters", []) if isinstance(p, dict)]
            hits.append((method.upper(), path, info.get("summary", ""), params))

print("與匯率/黃金相關的端點:", len(hits))
for method, path, summary, params in hits[:40]:
    print(f"  {method} {path}  | {summary} | 參數: {params}")
if not hits:
    print("沒有關鍵字命中,列出前 60 個端點:")
    for path in list(paths)[:60]:
        print("  ", path)
print("完整文件已存到 probe_out/bot_api_docs.json")