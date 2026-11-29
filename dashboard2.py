"""台灣股市量化研究輔助儀表板 (v2)

相對於舊版 dashboard.py 的主要修改:
  1. 移除所有「靜默假資料」:資料取得失敗時顯示錯誤,不再編造報價、新聞、走勢。
  2. 資料庫改讀 data/duckdb/taiex_real.duckdb(真實大盤日線),Yahoo 只補最近資料。
  3. 產業 CAGR / 月勝率 / MDD / Sharpe 改由代表性成分股的歷史價格計算(sector_perf.py),並標明限制。
  4. 全頁 3 秒重跑改為:只有大盤即時報價小區塊(盤中每 60 秒)更新。
  5. 所有風險與配置文字依實際分數動態產生。
  6. 版面改用 st.container(border=True);圖表與表格改用 width="stretch"。
  7. 時區改用 Asia/Taipei;KD 公式改為台灣常用的 1/3 平滑;.OT 後綴改為 .TWO。
  8. 移除偽造的「買入價/賣出價」價差(原本只是把價格乘上 0.995)。
"""

import csv
import html as html_lib
import http.cookiejar
import io
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import duckdb
import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
import yfinance as yf
from plotly.subplots import make_subplots

import etf_reference
import sector_perf

# 整個頁面唯一的品牌圖標。原本盾牌出現的地方都改用它,且不得與頁面上其他 emoji 重複。
APP_ICON = "⚓\ufe0f"

st.set_page_config(
    page_title="台灣股市量化研究輔助儀表板",
    page_icon=APP_ICON,
    layout="wide",
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("taiex_dashboard")

TZ = ZoneInfo("Asia/Taipei")
DB_PATH = "data/duckdb/taiex_real.duckdb"
SECTOR_KEY = "sector_selectbox_main"

RISK_LOW = 30
RISK_HIGH = 65

# ─────────────────────────── 靜態設定 ───────────────────────────

_STOCKS = {
    "台積電": "2330.TW",
    "聯發科": "2454.TW",
    "鴻海": "2317.TW",
    "日月光投控": "3711.TW",
    "聯電": "2303.TW",
    "聯詠": "3034.TW",
    "台達電": "2308.TW",
    "欣興": "3037.TW",  # 原程式把欣興對應到 3034(聯詠),此處已更正,請再核對
    "昇達科": "3491.TWO",
    "光聖": "6442.TWO",
    "聯鈞": "3450.TWO",
    "華星光": "4979.TWO",
    "波若威": "3163.TWO",
    "富邦金": "2881.TW",
    "國泰金": "2882.TW",
    "中信金": "2891.TW",
    "兆豐金": "2886.TW",
    "玉山金": "2884.TW",
    "台光電": "2383.TW",
    "國巨": "2327.TW",
    "順德": "2351.TW",
    "奇鋐": "3017.TW",
    "華城": "1519.TW",
    "士電": "1503.TW",
    "中興電": "1513.TW",
    "東元": "1504.TW",
    "統一": "1216.TW",
    "聯華": "1229.TW",
    "卜蜂": "1215.TW",
    "味全": "1201.TW",
    "中華電": "2412.TW",
    "台灣大": "3045.TW",
    "遠傳": "4904.TW",
    "元大台灣50": "0050.TW",
    "國泰永續高股息": "00878.TW",
    "元大高股息": "0056.TW",
    "復華台灣科技優息": "00929.TW",
}
STOCK_NAME_CODE_MAP = {}
for _name, _ticker in _STOCKS.items():
    STOCK_NAME_CODE_MAP[_name] = _ticker
    STOCK_NAME_CODE_MAP[_ticker.split(".")[0]] = _ticker

NAME_BY_CODE = {_t.split(".")[0]: _n for _n, _t in _STOCKS.items()}

SECTORS = [
    "半導體業 (Semiconductor)",
    "光通訊 / CPO",
    "金融保險業 (Finance)",
    "電子零組件業 (Components)",
    "綠能重電業 (Green Energy)",
    "民生食品業 (Staple Foods)",
    "電信業 (Telecom)",
]

# 人工設定的產業風險乘數:僅在各產業 10 年波動度資料不足時才使用
SECTOR_RISK_WEIGHTS = {
    "半導體業 (Semiconductor)": 1.1,
    "光通訊 / CPO": 1.4,
    "金融保險業 (Finance)": 0.8,
    "電子零組件業 (Components)": 1.0,
    "綠能重電業 (Green Energy)": 1.2,
    "民生食品業 (Staple Foods)": 0.6,
    "電信業 (Telecom)": 0.7,
}

# 人工撰寫的產業描述(質化說明,不是數據)
SECTOR_NOTES = {
    "半導體業 (Semiconductor)": "AI 晶片、先進製程與 CoWoS 供應鏈動能評估。",
    "光通訊 / CPO": "矽光子技術突破與資料中心高速傳輸需求。",
    "金融保險業 (Finance)": "全球利率循環與金控資本利得表現評估。",
    "電子零組件業 (Components)": "車用電子與伺服器高階板卡庫存與拉貨動能。",
    "綠能重電業 (Green Energy)": "電網強韌化計畫與海外重電設備外銷訂單。",
    "民生食品業 (Staple Foods)": "原物料成本回穩與內需消費現金流防禦力。",
    "電信業 (Telecom)": "5G 滲透率、固網寬頻與企業數位資安收益。",
}

# 各產業的大型股名單(人工維護)。候選標的 = 名單中「市值最大的前 3 檔」,每日重新計算。
# 名稱與市場別以證交所/櫃買中心官方行情為準;查無資料的代號會在畫面上列出。
SECTOR_UNIVERSE = {
    "半導體業 (Semiconductor)": ["2330", "2454", "2303", "3711", "3034", "2379"],
    "光通訊 / CPO": ["6442", "3450", "4979", "3163", "3363", "4977", "3081"],
    "金融保險業 (Finance)": ["2881", "2882", "2891", "2886", "2884", "2885", "2887", "2892"],
    "電子零組件業 (Components)": ["2308", "2327", "2383", "3037", "2368", "3044"],
    "綠能重電業 (Green Energy)": ["1519", "1503", "1513", "1504", "1514", "1609"],
    "民生食品業 (Staple Foods)": ["1216", "1229", "1215", "1201", "1227", "1210"],
    "電信業 (Telecom)": ["2412", "3045", "4904"],
}

TROY_OUNCE_GRAMS = 31.1034768  # 1 金衡盎司 = 31.1034768 公克
MACRO_ASSETS = {
    "美元 / 台幣 (USD/TWD)": ("USDTWD", "新台幣"),
    "日圓 / 台幣 (JPY/TWD)": ("JPYTWD", "新台幣"),
    "黃金 新台幣/公克(國際金價換算)": ("GOLDTWD", "新台幣/公克"),
}
MACRO_HORIZONS = {
    "當天": ("1d", "5m"),
    "1個月": ("1mo", "1d"),
    "1年": ("1y", "1d"),
    "2年": ("2y", "1wk"),
}
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (personal research dashboard)"}

# ─────────────────────────── 共用工具 ───────────────────────────


def now_tw() -> datetime:
    return datetime.now(TZ)


def is_market_open() -> bool:
    """週一到週五 09:00~13:30。注意:未計入國定假日與補班日。"""
    t = now_tw()
    if t.weekday() >= 5:
        return False
    hour = t.hour + t.minute / 60.0
    return 9.0 <= hour <= 13.5


def flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    return df


def naive_dates(index) -> pd.DatetimeIndex:
    idx = pd.DatetimeIndex(pd.to_datetime(index))
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    return idx.normalize()


def safe_md(text: str) -> str:
    for ch in ("[", "]", "*", "`"):
        text = text.replace(ch, "\\" + ch)
    return text


def risk_band(score: float) -> str:
    if score < RISK_LOW:
        return "low"
    if score < RISK_HIGH:
        return "mid"
    return "high"


CANDIDATE_WEIGHTS = [30, 20, 15]  # 候選標的內部比重(人工設定的示意假設值)


def split_allocation(total: float, weights: list) -> list:
    """把股票部位 total(%) 依權重分給各標的,四捨五入到 0.1 且加總必等於 total。"""
    wsum = float(sum(weights))
    raw = [total * w / wsum * 10 for w in weights]
    base = [int(x) for x in raw]
    remain = int(round(total * 10)) - sum(base)
    order = sorted(range(len(raw)), key=lambda i: raw[i] - base[i], reverse=True)
    for i in order[:remain]:
        base[i] += 1
    return [b / 10 for b in base]



# ─────────────────────────── 資料取得(失敗回傳 None,絕不編造) ───────────────────────────


@st.cache_data(ttl=3600, show_spinner=False)
def load_twii_from_db():
    if not os.path.exists(DB_PATH):
        logger.error("找不到資料庫檔案:%s", DB_PATH)
        return None
    conn = None
    try:
        conn = duckdb.connect(DB_PATH, read_only=True)
        df = conn.execute(
            "SELECT date, close FROM daily_quotes "
            "WHERE stock_id = 'TAIEX' ORDER BY date"
        ).fetchdf()
    except Exception:
        logger.exception("讀取 DuckDB 失敗")
        return None
    finally:
        if conn is not None:
            conn.close()
    if df.empty:
        logger.error("DuckDB 內沒有 TAIEX 資料")
        return None
    df["date"] = pd.to_datetime(df["date"])
    df["close"] = df["close"].astype(float)
    return df


@st.cache_data(ttl=300, show_spinner=False)
def fetch_twii_recent():
    try:
        raw = yf.download(
            "^TWII", period="3mo", interval="1d", progress=False, auto_adjust=False
        )
        if raw is None or raw.empty:
            return None
        raw = flatten_columns(raw)
        out = pd.DataFrame({
            "date": naive_dates(raw.index),
            "close": raw["Close"].to_numpy(dtype=float),
        }).dropna()
        return out if not out.empty else None
    except Exception:
        logger.exception("下載 ^TWII 近期資料失敗")
        return None


@st.cache_data(ttl=30, show_spinner=False)
def fetch_twii_latest():
    try:
        raw = yf.download(
            "^TWII", period="5d", interval="1d", progress=False, auto_adjust=False
        )
        if raw is None or raw.empty:
            return None
        raw = flatten_columns(raw)
        closes = raw["Close"].dropna().astype(float)
        if len(closes) < 2:
            return None
        return {
            "last": float(closes.iloc[-1]),
            "prev": float(closes.iloc[-2]),
            "as_of": naive_dates(closes.index)[-1].strftime("%Y-%m-%d"),
        }
    except Exception:
        logger.exception("下載 ^TWII 最新報價失敗")
        return None


@st.cache_data(ttl=120, show_spinner=False)
def fetch_twii_intraday():
    try:
        raw = yf.download(
            "^TWII", period="1d", interval="5m", progress=False, auto_adjust=False
        )
        if raw is None or raw.empty:
            return None
        raw = flatten_columns(raw)
        idx = pd.DatetimeIndex(raw.index)
        if idx.tz is not None:
            idx = idx.tz_convert(TZ).tz_localize(None)
        out = pd.DataFrame({
            "date": idx,
            "close": raw["Close"].to_numpy(dtype=float),
        }).dropna()
        return out if not out.empty else None
    except Exception:
        logger.exception("下載 ^TWII 盤中資料失敗")
        return None


def _roc_to_date(s: str):
    s = str(s).strip()
    return datetime(int(s[:-4]) + 1911, int(s[-4:-2]), int(s[-2:])).date()


def _http_get_json(url: str, timeout: int = 10):
    req = urllib.request.Request(url, headers=HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


@st.cache_data(ttl=600, show_spinner=False)
def fetch_twse_taiex_daily():
    """證交所 OpenAPI 每日成交資訊(當月逐日),取官方加權指數收盤。失敗回傳 None。"""
    try:
        data = _http_get_json("https://openapi.twse.com.tw/v1/exchangeReport/FMTQIK")
        rows = []
        for r in data:
            close = _to_float(r.get("TAIEX"))
            if close is None:
                continue
            rows.append({
                "date": pd.Timestamp(_roc_to_date(r["Date"])),
                "close": close,
                "change": _to_float(r.get("Change")),
            })
        return pd.DataFrame(rows) if rows else None
    except Exception:
        logger.exception("讀取證交所 FMTQIK 失敗")
        return None


MIS_WARMUP_URLS = [
    "https://mis.twse.com.tw/stock/index.jsp",
    "https://mis.twse.com.tw/stock/fibest.jsp?lang=zh_tw",
]
MIS_HEADERS = {
    "User-Agent": HTTP_HEADERS["User-Agent"],
    "Referer": "https://mis.twse.com.tw/stock/fibest.jsp?lang=zh_tw",
    "Accept": "application/json, text/javascript, */*; q=0.01",
}


@st.cache_resource
def _mis_opener():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = list(HTTP_HEADERS.items())
    for url in MIS_WARMUP_URLS:  # 暖機頁面只為取得 cookie,失敗就換下一個,都失敗也繼續
        try:
            opener.open(url, timeout=10).read()
            break
        except Exception as e:
            logger.info("MIS 暖機頁面 %s 讀取失敗:%r", url, e)
    return opener


def _mis_item(it: dict) -> dict:
    return {
        "name": it.get("n"),
        "price": _to_float(it.get("z")),
        "prev": _to_float(it.get("y")),
        "open": _to_float(it.get("o")),
        "high": _to_float(it.get("h")),
        "low": _to_float(it.get("l")),
        "volume_lots": _to_float(it.get("v")),
        "date": it.get("d"),
        "time": it.get("t"),
    }


MIS_FRESH_SEC = 2.5      # 同一檔報價 2.5 秒內視為新鮮,不重複請求
MIS_MIN_GAP_SEC = 1.2    # 兩次 MIS 請求的最小間隔(MIS 有頻率限制)
MIS_COOLDOWN_SEC = 20    # 失敗後冷卻秒數,期間不再請求,避免被封鎖
MIS_MAX_AGE_SEC = 30     # 超過此秒數的舊報價不再使用(改走備援並明確標示)


@st.cache_resource
def _mis_state():
    return {"lock": threading.Lock(), "quotes": {}, "last_call": 0.0, "cooldown_until": 0.0, "last_error": ""}


def _mis_code(ch: str) -> str:
    return ch.split("_", 1)[1].split(".")[0]


def _mis_fetch_json(ex_ch: str):
    """回傳 (資料 dict 或 None, 錯誤說明)。回應不是 JSON 時,重建連線再試一次。"""
    url = (
        "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch="
        + urllib.parse.quote(ex_ch, safe="|_.")
        + f"&json=1&delay=0&_={int(time.time() * 1000)}"
    )
    err = ""
    for _ in range(2):
        opener = _mis_opener()
        req = urllib.request.Request(url, headers=MIS_HEADERS)
        with opener.open(req, timeout=8) as resp:
            text = resp.read().decode("utf-8-sig", errors="replace").strip()
        try:
            return json.loads(text), ""
        except json.JSONDecodeError:
            head = re.sub(r"\s+", " ", text[:30])
            err = f"MIS 非 JSON({len(text)} 字:{head})"
            logger.warning("%s;前 200 字:%r", err, text[:200])
            _mis_opener.clear()
    return None, err


def fetch_mis(ex_ch: str):
    """證交所即時資訊(MIS)。ex_ch 例:'tse_t00.tw|tse_2330.tw|otc_3491.tw'。
    回傳 {代號: 報價};取不到新鮮資料回傳 None。
    所有呼叫共用一份報價表,只對『過期的代號』合併成一次請求,並限制請求頻率與失敗冷卻。"""
    chans = [c for c in ex_ch.split("|") if c]
    if not chans:
        return {}
    state = _mis_state()
    with state["lock"]:
        now = time.time()
        stale = [
            c for c in chans
            if now - state["quotes"].get(_mis_code(c), {}).get("_ts", 0.0) > MIS_FRESH_SEC
        ]
        if stale and now >= state["cooldown_until"]:
            wait = MIS_MIN_GAP_SEC - (now - state["last_call"])
            if wait > 0:
                time.sleep(wait)
            try:
                data, err = _mis_fetch_json("|".join(stale))
                state["last_call"] = time.time()
                if data is None:
                    state["last_error"] = err
                    state["cooldown_until"] = time.time() + MIS_COOLDOWN_SEC
                else:
                    items = data.get("msgArray") or []
                    if not items:
                        state["last_error"] = f"MIS 回傳空資料(rtcode={data.get('rtcode')}, {data.get('rtmessage')})"
                        state["cooldown_until"] = time.time() + 5
                        logger.warning("%s;查詢:%s", state["last_error"], "|".join(stale))
                        _mis_opener.clear()
                    else:
                        state["last_error"] = ""
                        for it in items:
                            code = it.get("c")
                            if code:
                                q = _mis_item(it)
                                q["_ts"] = time.time()
                                state["quotes"][code] = q
            except Exception as e:
                state["last_call"] = time.time()
                state["cooldown_until"] = time.time() + MIS_COOLDOWN_SEC
                if isinstance(e, urllib.error.HTTPError):
                    state["last_error"] = f"MIS HTTP {e.code}"
                else:
                    state["last_error"] = f"MIS {type(e).__name__}"
                logger.warning("MIS 抓取失敗,冷卻 %d 秒:%r", MIS_COOLDOWN_SEC, e)
                _mis_opener.clear()
        now = time.time()
        out = {}
        for c in chans:
            q = state["quotes"].get(_mis_code(c))
            if q and now - q["_ts"] <= MIS_MAX_AGE_SEC:
                out[_mis_code(c)] = q
    return out if out else None


def ex_ch_for(ticker: str) -> str:
    code, _, suffix = ticker.partition(".")
    return f"{'otc' if suffix.upper() == 'TWO' else 'tse'}_{code}.tw"


def apply_live_quote(detail: dict, live) -> dict:
    """以證交所 MIS 即時價覆蓋 Yahoo 報價(KD/MACD 仍以 Yahoo 日線計算)。"""
    d = dict(detail)
    d["source"] = "Yahoo(可能延遲)"
    code = d["ticker"].split(".")[0]
    info = live.get(code) if live else None
    if info and info["price"] is not None and info["prev"]:
        price, prev = info["price"], info["prev"]
        pct = (price - prev) / prev * 100
        d.update(price=price, change_pct=pct, change=f"{pct:+.2f}%", source=f"TWSE 即時 {info['time']}")
        if info["volume_lots"] is not None:
            d["volume"] = int(info["volume_lots"] * 1000)
        if info["date"]:
            d["as_of"] = f"{info['date'][:4]}-{info['date'][4:6]}-{info['date'][6:]}"
        window = d["history_df"]["Close"].astype(float).tail(126)
        d["drawdown_6m"] = (price / max(float(window.max()), price) - 1) * 100
    return d


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_official_quotes():
    """證交所 STOCK_DAY_ALL + 櫃買中心每日收盤行情(官方最近交易日收盤價)。失敗回傳 None。"""
    try:
        twse = _http_get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=20)
        tpex = _http_get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes", timeout=30)
    except Exception:
        logger.exception("讀取官方每日行情失敗")
        return None
    by_code, as_of = {}, None
    for r in twse:
        code, close = r.get("Code"), _to_float(r.get("ClosingPrice"))
        if code and close:
            by_code[code] = {"name": r.get("Name"), "close": close, "market": "TWSE"}
            as_of = as_of or r.get("Date")
    for r in tpex:
        code, close = r.get("SecuritiesCompanyCode"), _to_float(r.get("Close"))
        if code and close:
            by_code.setdefault(code, {"name": r.get("CompanyName"), "close": close, "market": "TPEx"})
    date_txt = None
    if as_of:
        try:
            date_txt = str(_roc_to_date(as_of))
        except Exception:
            date_txt = str(as_of)
    return {"by_code": by_code, "date": date_txt}


@st.cache_data(ttl=21600, show_spinner=False)
def _shares_outstanding(ticker: str) -> float:
    shares = yf.Ticker(ticker).fast_info["shares"]
    if not shares:
        raise ValueError("無已發行股數")
    return float(shares)


def fetch_shares(ticker: str):
    """已發行股數(Yahoo)。失敗回傳 None;失敗不會被快取。"""
    try:
        return _shares_outstanding(ticker)
    except Exception:
        logger.warning("取得 %s 已發行股數失敗", ticker)
        return None


def sector_leaders(sector: str) -> dict:
    """產業影響力前 3 大個股:在人工維護的大型股名單中,以『官方最近收盤價 × 已發行股數』的市值排名。"""
    codes = SECTOR_UNIVERSE.get(sector, [])
    quotes = fetch_official_quotes()
    empty = {"rows": [], "top3": [], "as_of": None, "missing": [], "n_universe": len(codes)}
    if quotes is None:
        return {"error": "官方每日行情(證交所/櫃買中心)取得失敗", **empty}
    rows, missing = [], []
    for code in codes:
        q = quotes["by_code"].get(code)
        if not q:
            missing.append(f"{code}(官方行情查無)")
            continue
        ticker = f"{code}.{'TW' if q['market'] == 'TWSE' else 'TWO'}"
        shares = fetch_shares(ticker)
        if not shares:
            missing.append(f"{code}(無法取得股數)")
            continue
        rows.append({"code": code, "name": q["name"], "ticker": ticker, "close": q["close"],
                     "shares": shares, "mcap": q["close"] * shares})
    if not rows:
        return {"error": "名單內沒有可計算市值的個股", **{**empty, "missing": missing}}
    total = sum(r["mcap"] for r in rows)
    rows.sort(key=lambda r: r["mcap"], reverse=True)
    for i, r in enumerate(rows, 1):
        r["rank"] = i
        r["share_pct"] = r["mcap"] / total * 100
    return {"error": None, "rows": rows, "top3": rows[:3], "as_of": quotes["date"],
            "missing": missing, "n_universe": len(codes)}


def get_stock(query: str):
    raw = fetch_stock_detail(query)
    if raw is None:
        return None
    return apply_live_quote(raw, fetch_mis(ex_ch_for(raw["ticker"])))



def get_twii_history():
    """合併本地資料庫(歷史)、Yahoo(近期)、證交所官方收盤與 MIS 即時價,
    後面的來源優先(同一天以證交所為準)。回傳 (df, notes)。"""
    notes = []
    db = load_twii_from_db()
    recent = fetch_twii_recent()
    official = fetch_twse_taiex_daily()
    frames = []
    if db is not None:
        frames.append(db)
    else:
        notes.append("本地資料庫無法讀取,歷史資料不完整。")
    if recent is not None:
        frames.append(recent)
    else:
        notes.append("Yahoo 最新大盤資料取得失敗,改以其他來源補足。")
    if official is not None:
        frames.append(official[["date", "close"]])
    live = fetch_mis("tse_t00.tw")
    idx = live.get("t00") if live else None
    if idx and idx["price"] is not None and idx["date"]:
        frames.append(pd.DataFrame({
            "date": [pd.Timestamp(datetime.strptime(idx["date"], "%Y%m%d"))],
            "close": [idx["price"]],
        }))
    if not frames:
        return pd.DataFrame(columns=["date", "close"]), notes
    df = pd.concat(frames, ignore_index=True)
    df = df.drop_duplicates("date", keep="last").sort_values("date")
    return df.reset_index(drop=True), notes


@st.cache_data(ttl=300, show_spinner=False)
def fetch_market_factors():
    try:
        vix_df = flatten_columns(
            yf.download("^VIX", period="10d", progress=False, auto_adjust=False)
        )
        sp_df = flatten_columns(
            yf.download("^GSPC", period="10d", progress=False, auto_adjust=False)
        )
        vix_s = vix_df["Close"].dropna().astype(float)
        sp_s = sp_df["Close"].dropna().astype(float)
        if vix_s.empty or len(sp_s) < 2:
            return None
        return {
            "vix": round(float(vix_s.iloc[-1]), 2),
            "vix_date": naive_dates(vix_s.index)[-1].strftime("%Y-%m-%d"),
            "us_change": round(
                (float(sp_s.iloc[-1]) / float(sp_s.iloc[-2]) - 1) * 100, 2
            ),
            "us_date": naive_dates(sp_s.index)[-1].strftime("%Y-%m-%d"),
        }
    except Exception:
        logger.exception("下載 VIX / S&P 500 失敗")
        return None


def resolve_candidates(query: str) -> list:
    q = query.strip()
    if not q:
        return []
    if q in STOCK_NAME_CODE_MAP:
        ticker = STOCK_NAME_CODE_MAP[q]
        if ticker.endswith(".TWO"):
            alt = ticker[:-4] + ".TW"
        elif ticker.endswith(".TW"):
            alt = ticker[:-3] + ".TWO"
        else:
            alt = None
        return [ticker] + ([alt] if alt else [])
    if "." in q:
        return [q.upper()]
    if q.isascii() and q.isalnum():
        return [f"{q}.TW", f"{q}.TWO"]
    return []


def _build_stock_detail(ticker: str, df: pd.DataFrame) -> dict:
    closes = df["Close"].astype(float)
    highs = df["High"].astype(float)
    lows = df["Low"].astype(float)
    vols = df["Volume"].fillna(0)

    curr = float(closes.iloc[-1])
    prev = float(closes.iloc[-2])
    change_pct = (curr - prev) / prev * 100

    # KD:台灣看盤軟體常用 K=2/3*前K+1/3*RSV,D 同理,初始值 50
    low9 = lows.rolling(9, min_periods=9).min()
    high9 = highs.rolling(9, min_periods=9).max()
    denom = (high9 - low9).replace(0, np.nan)
    rsv = ((closes - low9) / denom * 100).fillna(50.0)
    k_series = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    d_series = k_series.ewm(alpha=1 / 3, adjust=False).mean()
    k = float(k_series.iloc[-1])
    d = float(d_series.iloc[-1])

    dif_series = closes.ewm(span=12, adjust=False).mean() - closes.ewm(
        span=26, adjust=False
    ).mean()
    dem_series = dif_series.ewm(span=9, adjust=False).mean()
    dif = float(dif_series.iloc[-1])
    dem = float(dem_series.iloc[-1])

    window = closes.tail(126)
    drawdown_6m = (curr / float(window.max()) - 1) * 100

    return {
        "ticker": ticker,
        "price": curr,
        "volume": int(vols.iloc[-1]),
        "change_pct": change_pct,
        "change": f"{change_pct:+.2f}%",
        "k": round(k, 1),
        "d": round(d, 1),
        "k_desc": "K 高於 D (偏多)" if k > d else "K 低於 D (偏空)",
        "dif": round(dif, 2),
        "dem": round(dem, 2),
        "macd_desc": "DIF 高於 DEM (動能偏多)" if dif > dem else "DIF 低於 DEM (動能偏弱)",
        "drawdown_6m": drawdown_6m,
        "as_of": pd.Timestamp(closes.index[-1]).strftime("%Y-%m-%d"),
        "history_df": df,
    }


@st.cache_data(ttl=300, show_spinner=False)
def fetch_stock_detail(query: str):
    for ticker in resolve_candidates(query):
        try:
            df = yf.download(
                ticker, period="1y", interval="1d", progress=False, auto_adjust=False
            )
        except Exception:
            logger.exception("下載 %s 失敗", ticker)
            continue
        if df is None or df.empty:
            continue
        df = flatten_columns(df).dropna(subset=["Close"])
        if len(df) < 20:
            continue
        return _build_stock_detail(ticker, df)
    return None


@st.cache_data(ttl=600, show_spinner=False)
def fetch_google_news_rss(query: str):
    """回傳新聞清單;None 代表抓取失敗,[] 代表近 3 天沒有符合條件的新聞。"""
    cutoff = now_tw() - timedelta(days=3)
    results = []
    try:
        encoded = urllib.parse.quote(query)
        url = (
            f"https://news.google.com/rss/search?q={encoded}+when:3d"
            "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            root = ET.fromstring(resp.read())
        for item in root.findall(".//item"):
            title = item.findtext("title") or ""
            link = item.findtext("link") or ""
            pub = item.findtext("pubDate") or ""
            if not (title and link and pub):
                continue
            try:
                dt = parsedate_to_datetime(pub).astimezone(TZ)
            except (TypeError, ValueError):
                continue
            if dt < cutoff:
                continue
            results.append(
                {"title": title, "link": link, "date": dt.strftime("%m-%d %H:%M")}
            )
            if len(results) >= 6:
                break
    except Exception:
        logger.exception("抓取新聞失敗:%s", query)
        return None
    return results


def _to_float(text):
    try:
        return float(str(text).replace(",", "").strip())
    except ValueError:
        return None


def _yahoo_close(ticker: str, period: str, interval: str):
    raw = yf.download(ticker, period=period, interval=interval, progress=False, auto_adjust=False)
    if raw is None or raw.empty:
        return None
    raw = flatten_columns(raw)
    closes = raw["Close"].dropna().astype(float)
    if closes.empty:
        return None
    idx = pd.DatetimeIndex(closes.index)
    if idx.tz is not None:
        idx = idx.tz_convert(TZ).tz_localize(None)
    closes.index = idx
    return closes


@st.cache_data(ttl=120, show_spinner=False)
def fetch_macro_series(asset_code: str, horizon: str):
    """Yahoo Finance 市場報價(中間價)。失敗回傳 None,不編造數字。"""
    period, interval = MACRO_HORIZONS[horizon]
    try:
        if asset_code == "JPYTWD":
            twd = _yahoo_close("TWD=X", period, interval)   # 1 美元 = ? 台幣
            jpy = _yahoo_close("JPY=X", period, interval)   # 1 美元 = ? 日圓
            if twd is None or jpy is None:
                return None
            twd, jpy = twd.align(jpy, join="inner")
            series = twd / jpy                               # 1 日圓 = ? 台幣
        elif asset_code == "USDTWD":
            series = _yahoo_close("TWD=X", period, interval)
        elif asset_code == "GOLDTWD":
            gold = _yahoo_close("GC=F", period, interval)    # COMEX 黃金期貨,美元/盎司
            twd = _yahoo_close("TWD=X", period, interval)    # 1 美元 = ? 台幣
            if gold is None or twd is None:
                return None
            merged = pd.concat([gold.rename("g"), twd.rename("t")], axis=1)
            merged["t"] = merged["t"].ffill()
            merged = merged.dropna(subset=["g", "t"])
            series = merged["g"] * merged["t"] / TROY_OUNCE_GRAMS
        else:
            return None
        if series is None or series.empty:
            return None
        return series.rename("Price").rename_axis("時間").reset_index()
    except Exception:
        logger.exception("下載匯率/黃金資料失敗:%s %s", asset_code, horizon)
        return None


# ─────────────────────────── 量化模型 ───────────────────────────


PERF_LABELS = {"10Y": "10 年期", "20Y": "20 年期", "ALL": "全期間"}
TREND_SCORE_WEIGHT = 0.3   # 近 3 個月報酬(%)納入綜合分數的權重(人工設定)
TREND_SCORE_CLIP = 30.0    # 近 3 個月報酬納入分數時的上下限(%)


@st.cache_data(ttl=300, show_spinner=False)
def load_sector_perf():
    """讀取 sector_perf.py 計算好的產業績效;尚未建立回傳 None。"""
    return sector_perf.load_results()


def sector_window(perf, sector: str, window: str = "10Y"):
    """某產業某期間的績效;資料不足(未涵蓋整個期間)回傳 None。"""
    if not perf:
        return None
    m = perf["metrics"]
    row = m[(m["sector"] == sector) & (m["window"] == window)]
    if row.empty:
        return None
    r = row.iloc[0]
    out = {
        k: (None if pd.isna(r[k]) else float(r[k]))
        for k in ("cagr", "win_rate", "mdd", "sharpe", "vol", "years", "n_start")
    }
    out["start_date"], out["end_date"] = str(r["start_date"]), str(r["end_date"])
    return out


def sector_trend(perf, sector: str):
    if not perf:
        return None
    t = perf["trend"]
    row = t[t["sector"] == sector]
    if row.empty:
        return None
    r = row.iloc[0]
    out = {k: (None if pd.isna(r[k]) else float(r[k])) for k in ("ret_3m", "bias_200", "dd_52w")}
    out["last_date"] = str(r["last_date"])
    return out


def risk_multiplier(perf, sector: str):
    """產業風險乘數 = 該產業 10 年年化波動度 ÷ 各產業中位數,限制在 0.6~1.4。
    資料不足(少於 3 個產業有資料)時退回人工設定。回傳 (乘數, 來源說明)。"""
    vols = {}
    for s_ in SECTORS:
        w = sector_window(perf, s_, "10Y")
        if w and w["vol"]:
            vols[s_] = w["vol"]
    if sector in vols and len(vols) >= 3:
        med = float(pd.Series(vols).median())
        return round(min(max(vols[sector] / med, 0.6), 1.4), 2), "依 10 年波動度"
    return SECTOR_RISK_WEIGHTS.get(sector, 1.1), "人工設定(資料不足)"


class QuantEngine:

    def model_01_market_state(self, df: pd.DataFrame, us_change: float) -> str:
        if df is None or len(df) < 240:
            return "資料不足 (需 240 個交易日)"
        df = df.sort_values("date")
        last_close = float(df["close"].iloc[-1])
        ma_20 = float(df["close"].rolling(20).mean().iloc[-1])
        ma_60 = float(df["close"].rolling(60).mean().iloc[-1])
        ma_240 = float(df["close"].rolling(240).mean().iloc[-1])
        bias_240 = (last_close - ma_240) / ma_240 * 100

        if last_close > ma_20 > ma_60 > ma_240 and us_change > -1.0:
            return "強勢多頭 (Strong Bull)"
        if last_close < ma_60 < ma_240:
            return "強勢空頭 (Strong Bear)"
        if bias_240 < -15:
            return "超跌築底 (Bottoming)"
        if bias_240 > 20:
            return "過熱警戒 (Overheated)"
        return "盤整震盪 (Consolidation)"

    def model_02_crash_risk_score_details(
        self, vix: float, us_change: float, sector: str,
        multiplier=None, mult_source: str = "人工設定",
    ) -> dict:
        base_score = 35.0
        vix_adj = (vix - 15.0) * 1.8 if vix > 15.0 else 0.0
        us_adj = -us_change * 3.0 if us_change < 0 else 0.0
        if multiplier is None:
            multiplier = SECTOR_RISK_WEIGHTS.get(sector, 1.1)
        raw_score = (base_score + vix_adj + us_adj) * multiplier
        final_score = round(min(max(raw_score, 10.0), 95.0), 1)
        return {
            "final_score": final_score,
            "base_score": base_score,
            "vix_adj": round(vix_adj, 2),
            "us_adj": round(us_adj, 2),
            "multiplier": multiplier,
            "multiplier_source": mult_source,
            "vix_val": vix,
            "us_change": us_change,
        }

    def model_03_contrarian_value(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy().sort_values("date")
        for ma in (20, 60, 120, 240):
            df[f"MA_{ma}"] = df["close"].rolling(window=ma).mean()
        df["rolling_high_250"] = df["close"].rolling(250).max()
        df["drawdown_from_high"] = (
            (df["close"] - df["rolling_high_250"]) / df["rolling_high_250"] * 100
        )
        return df

    def model_06_asset_allocation(self, risk_score: float) -> dict:
        band = risk_band(risk_score)
        if band == "low":
            return {
                "Risk_Level": "低風險 (Green)",
                "Stock_Allocation": "85%", "Cash_Allocation": "15%", "Stock_Pct": 85, "Cash_Pct": 15,
                "Strategy": "模型配置偏積極,維持較高股票部位。",
            }
        if band == "mid":
            return {
                "Risk_Level": "中度警戒 (Yellow)",
                "Stock_Allocation": "60%", "Cash_Allocation": "40%", "Stock_Pct": 60, "Cash_Pct": 40,
                "Strategy": "模型配置偏平衡,保留流動性,部位分批調整。",
            }
        return {
            "Risk_Level": "高度危險 (Red)",
            "Stock_Allocation": "20%", "Cash_Allocation": "80%", "Stock_Pct": 20, "Cash_Pct": 80,
            "Strategy": "模型配置偏防禦,大幅降低曝險。",
        }

    def evaluate_global_best_sector(self, vix: float, us_change: float, perf):
        """依各產業 10 年期歷史績效、近期趨勢與目前風險評分評比。
        首選須先通過風險門檻(風險評分 < RISK_HIGH);全部不及格時不指定首選(defensive_only)。
        沒有任何產業有 10 年期資料時回傳 None。"""
        scored = []
        for s_ in SECTORS:
            mult, src = risk_multiplier(perf, s_)
            risk = self.model_02_crash_risk_score_details(vix, us_change, s_, mult, src)
            w = sector_window(perf, s_, "10Y")
            tr = sector_trend(perf, s_)
            item = {
                "sector": s_, "risk_score": risk["final_score"], "risk_details": risk,
                "band": risk_band(risk["final_score"]), "window": w, "trend": tr,
                "score": None, "eligible": False,
            }
            if w and None not in (w["sharpe"], w["cagr"], w["mdd"]):
                ret3 = tr["ret_3m"] * 100 if tr and tr["ret_3m"] is not None else 0.0
                trend_term = max(min(ret3, TREND_SCORE_CLIP), -TREND_SCORE_CLIP) * TREND_SCORE_WEIGHT
                item["score"] = round(
                    w["sharpe"] * 35 + w["cagr"] * 100 * 2.5 + w["mdd"] * 100 * 0.5
                    + trend_term - risk["final_score"] * 0.4,
                    2,
                )
                item["eligible"] = risk["final_score"] < RISK_HIGH
            scored.append(item)

        ranked = sorted([x for x in scored if x["score"] is not None], key=lambda x: x["score"], reverse=True)
        nodata = [x for x in scored if x["score"] is None]
        if not ranked:
            return None
        eligible = [x for x in ranked if x["eligible"]]
        defensive_only = not eligible
        best = min(ranked, key=lambda x: x["risk_score"]) if defensive_only else eligible[0]
        excluded = [x for x in ranked if not x["eligible"] and x["score"] > best["score"]]

        head = (
            f"依各產業代表性成分股的歷史價格(10 年期績效)、近期趨勢與最新風險輸入"
            f"(VIX {vix}、S&P 500 最近一日 {us_change:+.2f}%)評分。"
        )
        if defensive_only:
            reason = (
                f"{head}所有產業的風險評分皆 ≥ {RISK_HIGH}(高度危險),沒有產業通過風險門檻。"
                f"風險最低的是【{best['sector']}】(風險評分 {best['risk_score']}),僅供參考;"
                "模型建議以現金為主。"
            )
        else:
            bw = best["window"]
            names = "、".join(f"{x['sector'].split()[0]}({x['risk_score']})" for x in excluded)
            reason = (
                f"{head}首選須先通過風險門檻(風險評分 < {RISK_HIGH}),再比較綜合分數:"
                f"【{best['sector']}】風險評分 {best['risk_score']},綜合分數最高"
                f"(10 年期含息 CAGR {bw['cagr']:.1%}、Sharpe {bw['sharpe']:.2f})。"
                + (f"綜合分數較高、但因風險評分 ≥ {RISK_HIGH} 而被排除:{names}。" if excluded else "")
            )
        if nodata:
            reason += "資料不足 10 年、未納入排名:" + "、".join(x["sector"].split()[0] for x in nodata) + "。"
        return {
            "best_sector": best["sector"],
            "score": best["score"],
            "risk_details": best["risk_details"],
            "defensive_only": defensive_only,
            "excluded": excluded,
            "nodata": nodata,
            "reason": reason,
            "allocation": self.model_06_asset_allocation(best["risk_score"]),
            "ranking": ranked + nodata,
        }


def build_expert_answers(best_sector: str, global_eval: dict, top_stock) -> dict:
    alloc = global_eval["allocation"]
    risk = global_eval["risk_details"]["final_score"]
    band = risk_band(risk)
    band_text = {
        "low": "模型判定風險偏低,配置上限較高,但仍建議分批。",
        "mid": "模型判定需保持警戒,採平衡配置並保留流動性。",
        "high": "模型判定風險偏高,配置以防禦為主。",
    }[band]
    if top_stock:
        price_line = (
            f"首選產業清單首位標的最新價 {top_stock['price']:,.2f} NTD"
            f"({top_stock['change']},資料日 {top_stock['as_of']})。"
        )
    else:
        price_line = "候選標的與即時報價請見「產業與標的」分頁。"
    q1 = (
        f"目前模型風險評分為 **{risk} 分**({alloc['Risk_Level']})。{band_text}"
        f"模型輸出配置為 **{alloc['Stock_Allocation']} 股票 / "
        f"{alloc['Cash_Allocation']} 現金**。{price_line}"
    )
    if global_eval.get("defensive_only"):
        q2 = (
            f"目前所有產業的風險評分皆 ≥ {RISK_HIGH},沒有產業通過風險門檻,模型不指定首選;"
            f"風險最低者為【{best_sector}】,僅供參考。候選標的為人工維護之產業大型股名單中、市值最大的前 3 檔(每日重新計算),不是全市場篩選結果。"
        )
    else:
        q2 = (
            f"依歷史績效、近期趨勢與目前風險評分,在風險評分 < {RISK_HIGH} 的產業中,綜合分數最高的是【{best_sector}】。"
            "候選標的為人工維護之產業大型股名單中、市值最大的前 3 檔(每日重新計算),不是全市場篩選結果。"
        )
    q3 = (
        f"目前風險等級為 **{alloc['Risk_Level']}**。{alloc['Strategy']}"
        f"其中 {alloc['Cash_Allocation']} 現金部位用於因應市場進一步波動。"
    )
    return {"q1": q1, "q2": q2, "q3": q3}


engine = QuantEngine()

# ─────────────────────────── 版面元件(UX 重新整理版) ───────────────────────────
# 版面原則:
#   1. 由上到下依重要性排列:標題 → 關鍵指標列 → 分頁內容。
#   2. 全域控制項(產業選擇)集中在側邊欄,主畫面只放結果。
#   3. 資料日期放在各自的指標卡片內,不需要與側邊欄對照。
#   4. 風險評分與配置一律跟隨「分析產業」,並在卡片標題標明產業。

BAND_ICON = {"low": "🟢", "mid": "🟡", "high": "🔴"}
CANDIDATE_ROLES = [
    ("👑", "產業影響力第 1 名", "市值居產業之首,流動性通常最佳。", "與大盤及產業景氣高度連動,集中度風險較高。"),
    ("🥈", "產業影響力第 2 名", "市值居產業第二,通常是產業重要成員。", "走勢常與第 1 名同步,分散效果有限。"),
    ("🥉", "產業影響力第 3 名", "市值居產業第三,仍屬產業權值股。", "規模與影響力低於前兩名,波動可能較大。"),
]
KPI_HEIGHT = 235


def _select_sector(name):
    st.session_state[SECTOR_KEY] = name


def in_refresh_window() -> bool:
    t = now_tw()
    if t.weekday() >= 5:
        return False
    hour = t.hour + t.minute / 60.0
    return 8.9 <= hour <= 13.6


def _live_quote_yahoo(reason: str):
    q = fetch_twii_latest()
    if q is None:
        st.metric("加權指數 ^TWII", "無資料", help="證交所與 Yahoo 資料來源皆取得失敗,不顯示任何替代數字。")
        st.caption(f"資料來源取得失敗 ｜ {reason}")
        return
    hist, _ = get_twii_history()
    as_of = pd.Timestamp(q["as_of"])
    prev_rows = hist[hist["date"] < as_of] if not hist.empty else hist
    if prev_rows.empty:
        st.metric("加權指數 ^TWII", f"{q['last']:,.2f}", help=f"{reason}。找不到前一個交易日收盤,無法計算漲跌。")
        st.caption(f"⚠️ Yahoo 備援 ｜ {q['as_of'][5:]} 無前一日資料")
        st.caption(f"原因:{reason}")
        return
    prev = float(prev_rows["close"].iloc[-1])
    diff = q["last"] - prev
    pct = diff / prev * 100
    st.metric("加權指數 ^TWII", f"{q['last']:,.2f}", f"{diff:+,.2f} ({pct:+.2f}%)", help=f"{reason}。Yahoo 報價可能延遲。")
    st.caption(f"⚠️ Yahoo 備援 ｜ {q['as_of'][5:]} 對比 {prev_rows['date'].iloc[-1]:%m-%d}")
    st.caption(f"原因:{reason}")


@st.fragment(run_every=3 if in_refresh_window() else None)
def live_twii_quote():
    live = fetch_mis("tse_t00.tw")
    idx = live.get("t00") if live else None
    if idx and idx["price"] is not None and idx["prev"]:
        price, prev = idx["price"], idx["prev"]
        diff = price - prev
        pct = diff / prev * 100
        d = idx["date"] or ""
        date_txt = f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 else "—"
        state = "盤中" if is_market_open() else "休市"
        st.metric(
            "加權指數 ^TWII",
            f"{price:,.2f}",
            f"{diff:+,.2f} ({pct:+.2f}%)",
            help=(
                f"來源:臺灣證券交易所即時資訊(MIS)。漲跌為與昨收 {prev:,.2f} 的差。"
                f"成交時間 {idx['time']};頁面更新 {now_tw():%H:%M:%S}。"
                + ("盤中每 3 秒更新。" if in_refresh_window() else "非交易時段,不自動更新。")
            ),
        )
        st.caption(f"TWSE 即時 {date_txt} {idx['time']} ｜ 昨收 {prev:,.2f} ｜ {state}")
        return

    if idx:
        reason = "MIS 尚無成交價"
    else:
        reason = _mis_state()["last_error"] or "MIS 無回應"

    # 第二順位:證交所官方當日收盤(OpenAPI,收盤後才有)
    off = fetch_twse_taiex_daily()
    if off is not None and not off.empty:
        row = off.iloc[-1]
        if row["date"].date() == now_tw().date() and pd.notna(row["change"]):
            close, chg = float(row["close"]), float(row["change"])
            pct = chg / (close - chg) * 100
            st.metric(
                "加權指數 ^TWII",
                f"{close:,.2f}",
                f"{chg:+,.2f} ({pct:+.2f}%)",
                help=f"來源:臺灣證券交易所 OpenAPI 每日成交資訊(官方收盤)。即時資料暫缺:{reason}。",
            )
            st.caption(f"TWSE 官方收盤 ｜ {row['date']:%m-%d}")
            st.caption(f"即時暫缺:{reason}")
            return
    _live_quote_yahoo(reason)


def render_overview(global_eval, answers, has_twii, df_m3, sel_risk, sector_short):
    if global_eval:
        st.info(f"🎯 **評比依據**:{global_eval['reason']}")
        with st.expander("🏁 七大產業排名(綜合分數,越高越前面)"):
            best_name = global_eval["best_sector"]
            mark = f"{APP_ICON} " if global_eval["defensive_only"] else "⭐ "
            rows = []
            for i, r in enumerate(global_eval["ranking"], 1):
                w, tr = r["window"], r["trend"]
                has = r["score"] is not None
                rows.append({
                    "排名": i if has else None,
                    "產業": (mark if r["sector"] == best_name else "") + r["sector"],
                    "綜合分數": r["score"],
                    "10年 CAGR(含息)": f"{w['cagr']:.1%}" if w and w["cagr"] is not None else "資料不足",
                    "Sharpe": round(w["sharpe"], 2) if w and w["sharpe"] is not None else None,
                    "近3月報酬": f"{tr['ret_3m']:+.1%}" if tr and tr["ret_3m"] is not None else "—",
                    "風險評分": r["risk_score"],
                    "風險等級": BAND_ICON[r["band"]],
                    "通過風險門檻": ("✓" if r["eligible"] else "✗") if has else "—",
                })
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
            st.caption(
                f"首選須先通過風險門檻(風險評分 < {RISK_HIGH}),再比較綜合分數,所以首選不一定是綜合分數第 1 名。"
                "績效依代表性成分股籃子的歷史價格計算,有存活者偏差等限制,僅供研究參考。"
            )

    left, right = st.columns([2, 1], gap="large")
    with left:
        st.markdown("**大盤走勢**")
        rng = st.radio(
            "走勢區間",
            ["當日", "5日", "1個月", "1年", "3年"],
            index=3,
            horizontal=True,
            key="market_range",
            label_visibility="collapsed",
        )
        fig = None
        if rng == "當日":
            intraday = fetch_twii_intraday()
            if intraday is None:
                st.info("目前取不到盤中資料(可能休市或資料來源失敗),請改選其他區間。")
            else:
                st.caption(f"{intraday['date'].iloc[-1]:%Y-%m-%d} 盤中走勢(5 分鐘)")
                fig = px.line(intraday, x="date", y="close")
        elif has_twii:
            days = {"5日": 5, "1個月": 22, "1年": 250, "3年": 750}[rng]
            fig = px.line(df_m3.tail(days), x="date", y=["close", "MA_60", "MA_240"])
        else:
            st.error("無法取得大盤歷史資料,無法繪圖。")
        if fig is not None:
            fig.update_layout(
                height=340,
                margin=dict(l=10, r=10, t=10, b=10),
                legend_title_text="",
                xaxis_title=None,
                yaxis_title=None,
            )
            st.plotly_chart(fig, width="stretch")

    with right:
        if sel_risk:
            score = sel_risk["final_score"]
            band = risk_band(score)

            def add(x):
                return f"+{x}" if x > 0 else "0"

            st.markdown(f"**風險評分拆解 · {sector_short}**")
            st.markdown(
                "| 項目 | 分數 |\n|---|---|\n"
                f"| 基礎風險 | {sel_risk['base_score']:.0f} |\n"
                f"| VIX {sel_risk['vix_val']} | {add(sel_risk['vix_adj'])} |\n"
                f"| S&P 500 {sel_risk['us_change']:+.2f}% | {add(sel_risk['us_adj'])} |\n"
                f"| 產業乘數({sector_short};{sel_risk['multiplier_source']}) | ×{sel_risk['multiplier']} |\n"
                f"| **最終評分** | **{score}** |"
            )
            tiers = [
                ("low", f"< {RISK_LOW}", "85% / 15%", "低風險"),
                ("mid", f"{RISK_LOW}–{RISK_HIGH}", "60% / 40%", "中度警戒"),
                ("high", f"≥ {RISK_HIGH}", "20% / 80%", "高度危險"),
            ]
            rows = []
            for b, rng_txt, alloc_txt, name in tiers:
                text = f"{BAND_ICON[b]} {name}(分數 {rng_txt})→ {alloc_txt}"
                rows.append(f"**{text} ◀ 目前**" if b == band else text)
            st.caption("模型分級(股票 / 現金)")
            st.markdown("  \n".join(rows))
        else:
            st.info("缺少 VIX / S&P 500 資料,無法顯示風險拆解。")

    if global_eval:
        with st.expander("🧭 三大決策問題(以模型首選產業計算的摘要)"):
            a1, a2, a3 = st.columns(3)
            a1.markdown(f"**現在適不適合進場?**\n\n{answers['q1']}")
            a2.markdown(f"**哪些標的值得研究?**\n\n{answers['q2']}")
            a3.markdown(f"**資產應該如何防禦?**\n\n{answers['q3']}")
        with st.expander("📐 評分方法與限制(請先閱讀)"):
            st.markdown(
                "* 產業綜合分數 = Sharpe×35 + 10 年 CAGR×2.5 + MDD×0.5 + 近 3 個月報酬×0.3(上下限 ±30%)− 風險分×0.4。\n"
                f"* **首選須先通過風險門檻(風險評分 < {RISK_HIGH}),再比較綜合分數;若全部產業都 ≥ {RISK_HIGH},不指定首選。**\n"
                "* **權重為人工設定,沒有統計依據。**\n"
                "* CAGR、月勝率、MDD、Sharpe 由各產業代表性成分股(等權、每日再平衡)的**歷史還原股價**計算,不是官方類股指數。\n"
                "* 成分股是人工挑選、**現在仍在交易**的股票,有存活者偏差與選股偏差,報酬會被高估;資料不足 10 年的產業不納入排名。\n"
                "* 產業乘數 = 該產業 10 年年化波動度 ÷ 各產業中位數(限制 0.6~1.4),資料不足時才用人工設定。\n"
                "* 各產業的風險分共用同一組 VIX 與 S&P 500 輸入,只差產業乘數。\n"
                "* VIX 與 S&P 500 反映美股,並不直接等於台股風險。"
            )


def _fmt_pct(x, signed=False):
    if x is None:
        return "—"
    return f"{x:+.1%}" if signed else f"{x:.1%}"


def render_sector_section(selected_sector, perf, sel_risk, sel_alloc, sector_short):
    """只在使用者切到「產業與標的」時才載入候選標的的資料,避免每次操作都重打一堆請求。"""
    leaders = sector_leaders(selected_sector)
    stocks = [{"id": r["code"], "name": r["name"], "ticker": r["ticker"]} for r in leaders["top3"]]
    raw_stocks = {s["id"]: fetch_stock_detail(s["ticker"]) for s in stocks}
    live_map = fetch_mis("|".join(sorted({ex_ch_for(d["ticker"]) for d in raw_stocks.values() if d})))
    stock_data = {k: (apply_live_quote(v, live_map) if v else None) for k, v in raw_stocks.items()}
    render_sector_tab(selected_sector, perf, stocks, stock_data, sel_risk, sel_alloc, sector_short, leaders)


def render_sector_tab(selected_sector, perf, stocks, stock_data, sel_risk, sel_alloc, sector_short, leaders):
    st.markdown(f"**{selected_sector}**:{SECTOR_NOTES.get(selected_sector, '')}")
    if perf is None:
        st.warning(
            "尚未建立產業績效資料。請按側邊欄的「🔄 更新產業績效」,"
            "或在終端機執行 `python sector_perf.py`。"
        )
    else:
        rows = []
        for label in ("10Y", "20Y", "ALL"):
            w = sector_window(perf, selected_sector, label)
            if w is None:
                rows.append({
                    "期間": PERF_LABELS[label], "年化報酬 CAGR(含息)": "資料不足", "月勝率": "—",
                    "最大回撤 MDD": "—", "Sharpe": "—", "年化波動度": "—", "區間": "—", "期初成分股": "—",
                })
            else:
                rows.append({
                    "期間": PERF_LABELS[label],
                    "年化報酬 CAGR(含息)": _fmt_pct(w["cagr"]),
                    "月勝率": _fmt_pct(w["win_rate"]),
                    "最大回撤 MDD": _fmt_pct(w["mdd"]),
                    "Sharpe": f"{w['sharpe']:.2f}" if w["sharpe"] is not None else "—",
                    "年化波動度": _fmt_pct(w["vol"]),
                    "區間": f"{w['start_date']} ~ {w['end_date']}",
                    "期初成分股": f"{int(w['n_start'])} 檔" if w["n_start"] is not None else "—",
                })
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

        tr = sector_trend(perf, selected_sector)
        t1, t2, t3 = st.columns(3)
        t1.metric("近 3 個月報酬", _fmt_pct(tr["ret_3m"], True) if tr else "—")
        t2.metric("與 200 日均線乖離", _fmt_pct(tr["bias_200"], True) if tr else "—")
        t3.metric("距 52 週高點", _fmt_pct(tr["dd_52w"], True) if tr else "—")

        info = perf["meta"].get("members", {}).get(selected_sector, {})
        used = "、".join(
            f"{NAME_BY_CODE.get(m['code'], '')}{m['code']}({m['first'][:4]} 起)" for m in info.get("used", [])
        ) or "無"
        missing = "、".join(info.get("missing", [])) or "無"
        st.caption(
            f"代表性成分股(等權、每日再平衡):{used}。下載失敗:{missing}。"
            f"資料更新 {perf['meta'].get('built_at', '—')},最後價格日 {perf['meta'].get('last_date', '—')}。"
        )
        with st.expander("📖 計算方法與限制"):
            st.markdown(
                "* **不是官方類股指數**:以人工挑選的代表性成分股組成等權籃子,每日再平衡。\n"
                "* **存活者偏差與選股偏差**:成分股是現在仍在交易的大型股,報酬會被高估。\n"
                "* **含息報酬**:使用 Yahoo 還原股價(含股利與分割調整);大盤 ^TWII 是不含息的價格指數,不可直接比較。\n"
                "* **月勝率** = 上漲月份占比(買進持有),不是交易策略勝率。\n"
                f"* **Sharpe** = (年化平均報酬 − 無風險利率 {perf['meta'].get('rf_annual', 0.015):.1%})÷ 年化波動度,無風險利率為假設值。\n"
                f"* 單日漲跌超過 ±{int(sector_perf.MAX_ABS_DAILY_RETURN * 100)}% 的報酬視為資料錯誤而剔除"
                f"(本次剔除 {perf['meta'].get('suspect_returns', 0)} 筆)。\n"
                "* 籃子在早期成分股較少,「期初成分股」欄位可看出該期間的代表性。"
            )

    st.markdown("#### 權值型候選標的(產業影響力前 3 大個股)")
    if leaders["error"]:
        st.warning(f"無法計算產業影響力排名:{leaders['error']}。")
    else:
        rank_rows = [{
            "名次": r["rank"], "代號": r["code"], "名稱": r["name"],
            "市值(億元)": f"{r['mcap'] / 1e8:,.0f}", "占樣本市值": f"{r['share_pct']:.1f}%",
            "官方收盤價": f"{r['close']:,.2f}",
        } for r in leaders["rows"]]
        with st.expander(f"📊 產業影響力排名(樣本 {len(rank_rows)}/{leaders['n_universe']} 檔,依市值,每日重新計算)"):
            st.dataframe(pd.DataFrame(rank_rows), width="stretch", hide_index=True)
            st.caption(
                f"市值 = 官方收盤價({leaders['as_of'] or '—'})× Yahoo 已發行股數,在人工維護的大型股名單中排名;"
                "不是官方類股權重,也未做流通股調整。"
                + (f"未納入:{'、'.join(leaders['missing'])}。" if leaders["missing"] else "")
            )
    if not stocks:
        return

    shares = None
    if sel_alloc and sel_risk:
        shares = split_allocation(sel_alloc["Stock_Pct"], CANDIDATE_WEIGHTS[: len(stocks)])
        st.info(
            f"【{sector_short}】風險評分 {sel_risk['final_score']} 分({sel_alloc['Risk_Level']}):"
            f"模型配置 股票 {sel_alloc['Stock_Pct']}% / 現金 {sel_alloc['Cash_Pct']}%。"
            f"下列 {len(stocks)} 檔合計 {sum(shares):.1f}%(即股票部位),"
            f"加上現金 {sel_alloc['Cash_Pct']}% = 100%。比例為示意假設值。"
        )
    else:
        st.warning("缺少 VIX / S&P 500 資料,無法提供配置比例。")

    cols = st.columns(len(stocks))
    for i, (col, stock) in enumerate(zip(cols, stocks)):
        icon, role, pros, cons = CANDIDATE_ROLES[min(i, len(CANDIDATE_ROLES) - 1)]
        d = stock_data.get(stock["id"])
        with col, st.container(border=True):
            st.markdown(f"**{icon} {role}**  \n{stock['id']} {stock['name']}")
            if d is None:
                st.error("行情取得失敗")
                continue
            st.metric("最新價 (NTD)", f"{d['price']:,.2f}", d["change"])
            st.caption(
                f"近 6 個月高點回檔 {d['drawdown_6m']:.1f}% ｜ K {d['k']} / D {d['d']} ｜ "
                f"成交量 {d['volume'] / 1000:,.0f} 張 ｜ 資料日 {d['as_of']} ｜ {d['source']}"
            )
            share_txt = f"{shares[i]:.1f}%" if shares else "無資料"
            st.caption(f"✅ {pros}  \n❌ {cons}  \n示意配置(佔總資金):**{share_txt}**")


def render_stock_search():
    c_in, _ = st.columns([1, 2])
    with c_in:
        query = st.text_input(
            "台股代號或名稱",
            value="3491",
            key="global_stock_search",
            help="輸入代號(如 3491、2330)或內建對照表中的中文名稱(如 昇達科)。",
        )
    if not query:
        return
    detail = get_stock(query)
    if detail is None:
        tried = ", ".join(resolve_candidates(query)) or "無法辨識"
        st.error(f"查無「{query}」的行情資料(已嘗試:{tried})。中文名稱僅支援內建對照表,其他請輸入股票代號。")
        return
    st.caption(f"代號 {detail['ticker']} ｜ 資料日 {detail['as_of']} ｜ 報價來源:{detail['source']}")
    s1, s2, s3, s4 = st.columns(4)
    s1.metric("最新價 (NTD)", f"{detail['price']:,.2f}", detail["change"])
    s2.metric("成交量", f"{detail['volume'] / 1000:,.0f} 張", f"{detail['volume']:,} 股", delta_color="off")
    s3.metric("日 KD", f"K {detail['k']} | D {detail['d']}", detail["k_desc"], delta_color="off")
    s4.metric("MACD", f"DIF {detail['dif']:+.2f} | DEM {detail['dem']:+.2f}", detail["macd_desc"], delta_color="off")

    hist = detail["history_df"].reset_index()
    date_col = hist.columns[0]
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.05, row_heights=[0.7, 0.3])
    fig.add_trace(go.Scatter(x=hist[date_col], y=hist["Close"], name="收盤價", line=dict(color="#38bdf8", width=2)), row=1, col=1)
    fig.add_trace(go.Bar(x=hist[date_col], y=hist["Volume"], name="成交量", marker_color="#94a3b8"), row=2, col=1)
    fig.update_layout(height=400, margin=dict(l=10, r=10, t=10, b=10), showlegend=False)
    st.plotly_chart(fig, width="stretch")


def render_news(selected_sector):
    kw = selected_sector.split()[0]
    queries = {
        "產業新聞": f"台股 {kw}",
        "匯率與台幣": "台幣 美元 日圓 匯率 走勢",
        "黃金與貴金屬": "黃金 國際金價 貴金屬 避險",
    }
    choice = st.radio("新聞類別", list(queries), horizontal=True, key="news_cat", label_visibility="collapsed")
    st.caption(
        "來源:Google News RSS,近 3 天內最多 6 則,僅依發布時間過濾,未做內容審核。"
        + (f"目前產業關鍵字:{kw}" if choice == "產業新聞" else "")
    )
    items = fetch_google_news_rss(queries[choice])
    if items is None:
        st.error("新聞抓取失敗(網路或來源問題)。")
    elif not items:
        st.info("近 3 天內沒有取得符合條件的新聞。")
    else:
        for i, n in enumerate(items, 1):
            st.markdown(f"**{i}. [{safe_md(n['title'])}]({n['link']})**  \n`{n['date']}`")


def render_macro():
    st.caption("資料來源:Yahoo Finance 市場報價(中間價),可能延遲。**不是臺灣銀行牌告**,沒有買入/賣出價。")
    c1, c2, _ = st.columns([2, 1, 2])
    with c1:
        choice = st.selectbox("指標", list(MACRO_ASSETS.keys()), key="macro_asset")
    with c2:
        horizon = st.selectbox("區間", list(MACRO_HORIZONS.keys()), key="macro_horizon")
    code, unit = MACRO_ASSETS[choice]
    if code == "GOLDTWD":
        st.info(
            "黃金為理論換算價:COMEX 黃金期貨(美元/盎司)× 美元/台幣 ÷ 31.1035 公克。"
            "**不是臺灣銀行黃金存摺牌價**(臺銀牌價另含買賣價差),也不是現貨價。"
        )

    df = fetch_macro_series(code, horizon)
    if df is None:
        st.error("Yahoo 資料取得失敗,不顯示任何替代數字。")
    else:
        digits = 2 if code == "GOLDTWD" else 4
        first, last = float(df["Price"].iloc[0]), float(df["Price"].iloc[-1])
        change = last - first
        pct = change / first * 100 if first else 0.0
        m1, m2, m3 = st.columns(3)
        m1.metric("最新價", f"{last:,.{digits}f}", help=f"資料時間 {df['時間'].iloc[-1]:%Y-%m-%d %H:%M}")
        m2.metric(f"{horizon}漲跌", f"{change:+,.{digits}f}", f"{pct:+.2f}%")
        m3.metric("區間高 / 低", f"{df['Price'].max():,.{digits}f} / {df['Price'].min():,.{digits}f}")
        st.caption(f"單位:{unit} ｜ 最後資料時間 {df['時間'].iloc[-1]:%Y-%m-%d %H:%M}")
        fig = px.line(df, x="時間", y="Price")
        fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), xaxis_title=None, yaxis_title=None)
        st.plotly_chart(fig, width="stretch")

    st.caption("需要臺灣銀行牌告的即期買入/賣出價,請至官網查看(該網站不允許程式自動讀取):")
    b1, b2, _ = st.columns([1, 1, 3])
    b1.link_button("臺灣銀行牌告匯率", "https://rate.bot.com.tw/xrt?Lang=zh-TW")
    b2.link_button("臺灣銀行黃金牌價", "https://rate.bot.com.tw/gold?Lang=zh-TW")


def _fmt_published(v):
    if not v:
        return "未取得"
    kind, val = v
    return f"{val:+.2f}%(累積)" if kind == "cum" else f"{val:+.2f}%(年化)"


def etf_window(perf, code: str, window: str):
    if not perf or perf.get("etf_metrics") is None:
        return None
    m = perf["etf_metrics"]
    row = m[(m["code"] == code) & (m["window"] == window)]
    if row.empty:
        return None
    r = row.iloc[0]
    out = {k: (None if pd.isna(r[k]) else float(r[k])) for k in ("cagr", "total_return", "mdd", "sharpe", "vol", "years")}
    out["start_date"], out["end_date"] = str(r["start_date"]), str(r["end_date"])
    return out


def _etf_ref_info():
    """讀取 etf_reference 模組。檔案是舊版(缺欄位或缺 0052)時回傳警告文字,而不是讓頁面當掉。"""
    refs = list(getattr(etf_reference, "ETF_REFERENCE", []))
    note = getattr(etf_reference, "ETF_EXTRA_NOTE", "")
    rank_src = getattr(etf_reference, "ETF_RANK_SOURCE", "")
    asof = getattr(etf_reference, "ETF_REFERENCE_ASOF", "—")
    warn = None
    if not refs:
        warn = "找不到 ETF 參考資料(etf_reference.py 缺少 ETF_REFERENCE)。"
    elif "0052" not in [r.get("code") for r in refs] or not note:
        warn = (
            "目前載入的 etf_reference.py 不是最新版(缺少 0052 或說明欄位)。請用最新版取代專案根目錄的 "
            "etf_reference.py,然後在終端機按 Ctrl+C 停止 Streamlit 並重新執行。"
        )
    return refs, rank_src, note, asof, warn


def render_etf_tab(perf):
    refs, rank_src, extra_note, ref_asof, ref_warn = _etf_ref_info()
    if ref_warn:
        st.warning(ref_warn)
    if not refs:
        return
    st.markdown("#### ETF 評估(規模最大的 7 檔股票型 ETF,加上 0052)")
    st.caption(
        f"選取依據:{rank_src}。{extra_note + '。' if extra_note else ''}「事實」欄位都標明來源與日期;"
        "「計算」是本系統以 Yahoo 還原股價(含息)自行計算;「專家判斷」是分析意見,不是事實,也不是投資建議。"
    )

    st.markdown("**1. 基本資料(事實)**")
    st.dataframe(pd.DataFrame([{
        "ETF": f"{r['code']} {r['name']}", "發行投信": r["issuer"], "類型": r["kind"],
        "規模(億元)": f"{r['aum_100m']:,.0f}", "上市": r["listed"], "配息": r["payout"],
        "費用": r["fee"] or "未取得", "追蹤標的": r["index"],
    } for r in refs]), width="stretch", hide_index=True)
    st.caption("規模來源:證交所 e添富,2026-11-23。費用等欄位的來源日期見下方各檔說明;「未取得」代表我沒有找到可靠來源。")

    st.markdown("**2. 計算績效(Yahoo 還原股價,含息)**")
    if not perf or perf.get("etf_metrics") is None:
        st.info("尚未建立 ETF 績效資料。請按側邊欄「🔄 更新產業績效」(會一併計算 ETF)。")
    else:
        def pct(x, signed=True):
            return "—" if x is None else (f"{x:+.1%}" if signed else f"{x:.1%}")
        rows = []
        for r in refs:
            c = r["code"]
            w1, w3, w5, wa = (etf_window(perf, c, k) for k in ("1Y", "3Y", "5Y", "ALL"))
            if wa is None:
                rows.append({"ETF": f"{c} {r['name']}", "近1年報酬": "—", "近3年年化": "—", "近5年年化": "—",
                             "全期間": "無資料", "最大回撤": "—", "Sharpe": "—", "年化波動度": "—", "資料起點": "—"})
                continue
            whole = (f"年化 {pct(wa['cagr'])}" if wa["years"] >= 1
                     else f"累積 {pct(wa['total_return'])}(僅 {wa['years']:.1f} 年,未年化)")
            rows.append({
                "ETF": f"{c} {r['name']}",
                "近1年報酬": pct(w1["total_return"]) if w1 else "—",
                "近3年年化": pct(w3["cagr"]) if w3 else "—",
                "近5年年化": pct(w5["cagr"]) if w5 else "—",
                "全期間": whole,
                "最大回撤": pct(wa["mdd"], False),
                "Sharpe": f"{wa['sharpe']:.2f}" if wa["sharpe"] is not None else "—",
                "年化波動度": pct(wa["vol"], False),
                "資料起點": wa["start_date"],
            })
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        st.caption(
            "各檔上市時間不同,全期間不可直接比較;不滿 1 年的 ETF(如 009816)不年化。Sharpe 與最大回撤為全期間數字,"
            f"無風險利率假設 {perf['meta'].get('rf_annual', 0.015):.1%}。"
        )

    st.markdown("**3. 各檔評估(事實、公布績效與專家判斷)**")
    for r in refs:
        ex = r["expert"]
        with st.expander(f"{r['code']} {r['name']} ｜ {ex['role']} ｜ {ex['verdict']}"):
            facts = [f"發行:{r['issuer']};追蹤:{r['index']};配息:{r['payout']}"]
            if r["fee"]:
                facts.append(f"費用:{r['fee']}(來源:{r['fee_src']})")
            if r["holdings_note"]:
                facts.append(f"持股:{r['holdings_note']}")
            pub = r["published"]
            if pub:
                items = [
                    f"{lbl} {_fmt_published(pub[k])}"
                    for k, lbl in (("1Y", "近1年"), ("3Y", "近3年"), ("5Y", "近5年"), ("ALL", "成立以來"))
                    if k in pub
                ]
                facts.append(
                    f"公布績效(資料日 {pub['asof']};{pub['source_type']}:{pub['source']}):" + "、".join(items)
                )
            if r["published_extra"]:
                facts.append(f"其他公布資訊:{r['published_extra']}")
            st.markdown("**事實(含來源)**\n" + "\n".join(f"* {t}" for t in facts))
            st.markdown("**優勢(判斷)**\n" + "\n".join(f"* {t}" for t in ex["pros"]))
            st.markdown("**風險(判斷)**\n" + "\n".join(f"* {t}" for t in ex["risks"]))
    st.caption(
        f"參考資料整理於 {ref_asof},規模、費用與公布績效會隨時間變動,請以發行投信官網為準。"
        "以上為依公開資料所做的分析判斷,不構成投資建議。"
    )


def _run_sector_build():
    bar = st.progress(0.0, text="準備下載…")

    def cb(done, total, text):
        bar.progress(min(done / max(total, 1), 1.0), text=text)

    try:
        meta = sector_perf.build_sector_performance(progress=cb)
    except Exception as e:
        logger.exception("更新產業績效失敗")
        bar.empty()
        st.session_state["perf_build_msg"] = f"更新失敗:{e}"
        return
    missing = [c for v in meta["members"].values() for c in v["missing"]]
    st.session_state["perf_build_msg"] = "更新完成" + (f";下載失敗的成分股:{', '.join(missing)}" if missing else "")
    load_sector_perf.clear()
    st.rerun()


def main():
    # ── 資料準備(只計算,不顯示) ──
    twii_df, twii_notes = get_twii_history()
    has_twii = not twii_df.empty
    factors = fetch_market_factors()
    perf = load_sector_perf()

    global_eval = None
    best_sector_name = SECTORS[0]
    us_change = factors["us_change"] if factors else 0.0
    if factors and perf:
        global_eval = engine.evaluate_global_best_sector(factors["vix"], us_change, perf)
        if global_eval:
            best_sector_name = global_eval["best_sector"]

    if SECTOR_KEY not in st.session_state or st.session_state[SECTOR_KEY] not in SECTORS:
        st.session_state[SECTOR_KEY] = best_sector_name
    selected_sector = st.session_state[SECTOR_KEY]
    sector_short = selected_sector.split()[0]

    # 風險評分與配置一律以「所選產業」計算
    sel_risk, sel_alloc = None, None
    if factors:
        mult, mult_src = risk_multiplier(perf, selected_sector)
        sel_risk = engine.model_02_crash_risk_score_details(
            factors["vix"], us_change, selected_sector, mult, mult_src
        )
        sel_alloc = engine.model_06_asset_allocation(sel_risk["final_score"])

    df_m3, current_state, bias, last_date = None, "無資料", None, None
    if has_twii:
        current_state = engine.model_01_market_state(twii_df, us_change)
        df_m3 = engine.model_03_contrarian_value(twii_df)
        last_date = df_m3["date"].iloc[-1]
        ma240 = df_m3["MA_240"].iloc[-1]
        if pd.notna(ma240):
            bias = (float(df_m3["close"].iloc[-1]) / float(ma240) - 1) * 100

    answers = build_expert_answers(best_sector_name, global_eval, None) if global_eval else None

    # ── 側邊欄:全域控制 ──
    with st.sidebar:
        st.markdown("### 設定")
        star = best_sector_name if global_eval else None
        st.selectbox(
            "分析產業",
            SECTORS,
            key=SECTOR_KEY,
            format_func=lambda x: (
                (f"{APP_ICON} {x}(風險最低,非首選)" if global_eval and global_eval["defensive_only"] else f"⭐ {x}(模型首選)")
                if x == star else x
            ),
            help="預設為模型評比第一名。風險評分、模型配置、候選標的與新聞都會跟著這個選擇。",
        )
        st.markdown(
            "<style>"
            ".block-container, [data-testid='stMainBlockContainer'] {padding-top: 2.5rem !important; padding-bottom: 2rem !important;}"
            "header[data-testid='stHeader'] {height: 2.5rem !important; min-height: 2.5rem !important;}"
            "</style>",
            unsafe_allow_html=True,
        )
        st.markdown("### 產業績效資料")
        if perf:
            st.caption(f"更新:{perf['meta'].get('built_at', '—')} ｜ 最後價格日:{perf['meta'].get('last_date', '—')}")
            ld = perf["meta"].get("last_date")
            if ld and (now_tw().date() - datetime.strptime(ld, "%Y-%m-%d").date()).days > 4:
                st.caption("⚠️ 價格資料已超過 4 天,建議更新。")
        else:
            st.caption("尚未建立")
        if st.button("🔄 更新產業績效(約 1~3 分鐘)", key="btn_build_perf"):
            _run_sector_build()
        if st.session_state.get("perf_build_msg"):
            st.caption(st.session_state["perf_build_msg"])
        st.markdown("### 免責聲明")
        st.caption(
            "本頁為個人研究工具,內容僅供參考,不構成投資建議。報價來自 Yahoo Finance,"
            "可能延遲或有誤差,非官方資料。產業績效由代表性成分股的歷史價格計算,"
            "有存活者偏差等限制,並非官方類股指數。投資風險請自行承擔。"
        )

    # ── 主畫面 ──
    st.markdown(f"## {APP_ICON} 台灣股市量化研究輔助儀表板")
    st.caption("資本保全優先於短期獲利 ｜ ⚠️ 研究參考用,不構成投資建議;產業績效依代表性成分股的歷史價格計算,有存活者偏差等限制")

    if global_eval:
        same = selected_sector == best_sector_name
        b_col, btn_col = st.columns([5, 1], vertical_alignment="center")
        best_risk = global_eval["risk_details"]["final_score"]
        with b_col:
            if global_eval["defensive_only"]:
                st.warning(
                    f"{APP_ICON} **目前沒有產業通過風險門檻**(風險評分皆 ≥ {RISK_HIGH})"
                    f" ｜ 風險最低:{best_sector_name}({best_risk},僅供參考,非首選)"
                    + ("  ｜  目前分析中" if same else f"  ｜  目前分析產業:{selected_sector}")
                )
            else:
                st.success(
                    f"⭐ **模型首選投資產業:{best_sector_name}**"
                    f"(綜合分數 {global_eval['score']}、風險評分 {best_risk},已通過風險門檻)"
                    + ("  ｜  目前分析中" if same else f"  ｜  目前分析產業:{selected_sector}")
                )
        if not same:
            with btn_col:
                st.button(
                    "切換到風險最低產業" if global_eval["defensive_only"] else "切換到首選產業",
                    on_click=_select_sector, args=(best_sector_name,), key="btn_best_sector",
                )

    for note in twii_notes:
        st.warning(f"⚠️ {note}")
    if factors is None:
        st.error("⚠️ 無法取得 VIX / S&P 500 資料,已暫停輸出風險評分、資產配置與產業推薦。")
    if perf is None:
        st.warning("⚠️ 尚未建立產業績效資料,已暫停產業評比與首選推薦。請按側邊欄「🔄 更新產業績效」,或執行 python sector_perf.py。")
    elif factors is not None and global_eval is None:
        st.warning("⚠️ 沒有任何產業有足夠的 10 年期績效資料,已暫停產業評比。請更新產業績效並查看下載失敗的成分股。")
    if has_twii and (now_tw().date() - last_date.date()).days > 5:
        st.warning(f"⚠️ 大盤資料最後日期為 {last_date:%Y-%m-%d},已超過 5 天未更新。")

    k1, k2, k3, k4 = st.columns(4)
    with k1, st.container(border=True, height=KPI_HEIGHT):
        live_twii_quote()
    with k2, st.container(border=True, height=KPI_HEIGHT):
        st.metric(
            "市場多空狀態",
            current_state.split(" ")[0],
            f"與 240 日線乖離 {bias:+.1f}%" if bias is not None else None,
            delta_color="off",
            help=f"{current_state}。依 20/60/240 日均線與 S&P 500 最近一日漲跌判定。",
        )
        st.caption(
            f"大盤資料日 {last_date:%Y-%m-%d} ｜ 20/60/240 日均線" if has_twii else "大盤資料取得失敗"
        )
    with k3, st.container(border=True, height=KPI_HEIGHT):
        if sel_risk:
            st.metric(
                f"崩跌風險評分 · {sector_short}",
                f"{sel_risk['final_score']} / 100",
                f"{BAND_ICON[risk_band(sel_risk['final_score'])]} {sel_alloc['Risk_Level']}",
                delta_color="off",
                help=f"以所選產業【{selected_sector}】計算;產業乘數 ×{sel_risk['multiplier']}。",
            )
            st.caption(f"VIX {factors['vix_date']} ｜ S&P 500 {factors['us_date']}(前一美股交易日)")
        else:
            st.metric("崩跌風險評分", "無資料")
            st.caption("VIX / S&P 500 取得失敗")
    with k4, st.container(border=True, height=KPI_HEIGHT):
        if sel_alloc:
            st.metric(
                f"模型配置 · {sector_short}",
                f"{sel_alloc['Stock_Pct']}% / {sel_alloc['Cash_Pct']}%",
                "股票 / 現金",
                delta_color="off",
                help=sel_alloc["Strategy"],
            )
            st.caption("依左側風險分級,僅供研究參考")
        else:
            st.metric("模型配置", "無資料")
            st.caption("缺少風險評分,暫停輸出")

    sections = ["📊 總覽", "🏢 產業與標的", "💼 ETF 評估", "🔍 個股查詢", "📰 新聞", "💱 匯率與黃金"]
    section = st.segmented_control(
        "區塊", sections, default=sections[0], key="nav_section", label_visibility="collapsed"
    ) or sections[0]
    # 只執行被選到的區塊,其餘區塊的資料請求完全不會發生(頁面互動明顯變快)
    if section == sections[0]:
        render_overview(global_eval, answers, has_twii, df_m3, sel_risk, sector_short)
    elif section == sections[1]:
        render_sector_section(selected_sector, perf, sel_risk, sel_alloc, sector_short)
    elif section == sections[2]:
        render_etf_tab(perf)
    elif section == sections[3]:
        render_stock_search()
    elif section == sections[4]:
        render_news(selected_sector)
    else:
        render_macro()


main()