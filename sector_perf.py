"""產業績效計算模組:依歷史價格計算各產業的 CAGR、月勝率、最大回撤、Sharpe 與近期趨勢。

用法
    python sector_perf.py        下載價格、計算並寫入 data/sector_perf/ 資料夾
    (儀表板側邊欄的「更新產業績效」按鈕會呼叫同一個函式)

方法與限制(請務必閱讀,結果不是官方類股指數)
 1. 每個產業以人工挑選的「代表性成分股」組成等權籃子,每日再平衡。
 2. 成分股是『現在』仍在交易的大型股,存在存活者偏差與選股偏差,報酬會被高估。
 3. 價格為 Yahoo Finance 還原股價(含股利與分割調整),所以是含息報酬;
    大盤 ^TWII 是不含息的價格指數,兩者不可直接比較。
 4. 成分股上市時間不同,籃子在早期只有少數幾檔,期初成分股數會一併記錄。
 5. Sharpe = (年化平均報酬 - 無風險利率) / 年化波動度,無風險利率為假設值 RF_ANNUAL。
 6. 月勝率 = 上漲月份占比(買進持有),不是交易策略勝率。
 7. 單日漲跌超過 MAX_ABS_DAILY_RETURN 的報酬視為資料錯誤並剔除(次數會記錄)。
 8. 同時計算 ETF_CODES 的還原股價報酬(1/3/5 年與全期間),供儀表板與投信公布績效交叉比對。
"""

import json
import logging
import math
import os
import time
from datetime import datetime

import pandas as pd
import yfinance as yf

logger = logging.getLogger("sector_perf")

OUT_DIR = "data/sector_perf"
RF_ANNUAL = 0.015          # 無風險利率假設(年化)
TRADING_DAYS = 252
MAX_ABS_DAILY_RETURN = 0.20
MIN_HISTORY_DAYS = 120
WINDOWS = [("10Y", 10), ("20Y", 20), ("ALL", None)]   # Yahoo 台股資料約從 2000 年起,不計算 30 年期
ETF_WINDOWS = [("1Y", 1), ("3Y", 3), ("5Y", 5), ("ALL", None)]
# 證交所 e添富資產規模排行前段的股票型 ETF(已排除槓桿/反向與債券型),與 etf_reference.py 一致
ETF_CODES = ["0050", "0056", "00878", "00919", "006208", "00981A", "009816"]

# 代表性成分股(人工挑選,代號不含 .TW / .TWO)。名稱需與儀表板的產業名稱完全一致。
SECTOR_BASKETS = {
    "半導體業 (Semiconductor)": ["2330", "2454", "2303", "3711", "3034"],
    "光通訊 / CPO": ["6442", "3450", "4979", "3163"],
    "金融保險業 (Finance)": ["2881", "2882", "2891", "2886", "2884"],
    "電子零組件業 (Components)": ["2308", "2327", "2383", "3037"],
    "綠能重電業 (Green Energy)": ["1519", "1503", "1513", "1504"],
    "民生食品業 (Staple Foods)": ["1216", "1229", "1215", "1201"],
    "電信業 (Telecom)": ["2412", "3045", "4904"],
}

METRIC_COLS = ["sector", "window", "cagr", "win_rate", "mdd", "sharpe", "vol",
               "years", "start_date", "end_date", "n_start"]
TREND_COLS = ["sector", "ret_3m", "bias_200", "dd_52w", "last_date"]
ETF_METRIC_COLS = ["code", "window", "cagr", "total_return", "win_rate", "mdd", "sharpe", "vol",
                   "years", "start_date", "end_date"]


# ───────────────────────── 下載 ─────────────────────────

def _flatten(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    return df


def download_close(code: str):
    """回傳 (還原收盤價 Series, 使用的 Yahoo 代號);先試 .TW 再試 .TWO,都失敗回傳 (None, None)。"""
    for suffix in (".TW", ".TWO"):
        ticker = code + suffix
        try:
            raw = yf.download(ticker, period="max", interval="1d", auto_adjust=True, progress=False)
        except Exception:
            logger.exception("下載 %s 失敗", ticker)
            continue
        if raw is None or raw.empty:
            continue
        raw = _flatten(raw)
        if "Close" not in raw.columns:
            continue
        s = raw["Close"].dropna().astype(float)
        s = s[s > 0]
        if len(s) < MIN_HISTORY_DAYS:
            continue
        idx = pd.DatetimeIndex(s.index)
        if idx.tz is not None:
            idx = idx.tz_localize(None)
        s.index = idx.normalize()
        s = s[~s.index.duplicated(keep="last")].sort_index()
        return s, ticker
    return None, None


# ───────────────────────── 計算 ─────────────────────────

def basket_nav(prices: dict) -> pd.DataFrame:
    """等權、每日再平衡的籃子淨值。回傳 DataFrame(index=日期, 欄位 nav / n);
    n 為當日有報酬的成分股數。被視為資料錯誤而剔除的報酬數存在 attrs['suspect']。"""
    df = pd.concat(prices, axis=1).sort_index()
    rets = df / df.shift(1) - 1
    bad = rets.abs() > MAX_ABS_DAILY_RETURN
    suspect = int(bad.sum().sum())
    rets = rets.mask(bad)
    n = rets.notna().sum(axis=1)
    r = rets.mean(axis=1, skipna=True)
    r = r[n > 0]
    nav = (1 + r).cumprod()
    out = pd.DataFrame({"nav": nav, "n": n.loc[nav.index]})
    out.attrs["suspect"] = suspect
    return out


def window_metrics(nav_df: pd.DataFrame, years):
    """years=None 表示全期間。資料不足(未涵蓋整個期間)時回傳 None。"""
    nav = nav_df["nav"]
    if len(nav) < 60:
        return None
    end = nav.index[-1]
    if years is None:
        sub = nav
    else:
        start = end - pd.DateOffset(years=years)
        if nav.index[0] > start + pd.Timedelta(days=10):
            return None
        sub = nav[nav.index >= start]
    if len(sub) < 60:
        return None
    n_start = int(nav_df["n"].loc[sub.index[0]])
    sub = sub / sub.iloc[0]
    years_eff = (sub.index[-1] - sub.index[0]).days / 365.25
    if years_eff <= 0:
        return None
    cagr = float(sub.iloc[-1] ** (1.0 / years_eff) - 1)
    daily = sub.pct_change().dropna()
    vol = float(daily.std() * math.sqrt(TRADING_DAYS))
    sharpe = float((daily.mean() * TRADING_DAYS - RF_ANNUAL) / vol) if vol > 0 else None
    mdd = float((sub / sub.cummax() - 1).min())
    monthly = sub.groupby(sub.index.to_period("M")).last().to_numpy()
    vals = [1.0] + [float(x) for x in monthly]
    mret = [vals[i + 1] / vals[i] - 1 for i in range(len(vals) - 1)]
    win_rate = float(sum(1 for x in mret if x > 0) / len(mret)) if mret else None
    return {
        "cagr": cagr, "total_return": float(sub.iloc[-1] - 1),
        "win_rate": win_rate, "mdd": mdd, "sharpe": sharpe, "vol": vol,
        "years": round(years_eff, 2),
        "start_date": str(sub.index[0].date()), "end_date": str(sub.index[-1].date()),
        "n_start": n_start,
    }


def trend_metrics(nav_df: pd.DataFrame):
    nav = nav_df["nav"]
    if len(nav) < 252:
        return None
    last = float(nav.iloc[-1])
    ma200 = float(nav.rolling(200).mean().iloc[-1])
    return {
        "ret_3m": last / float(nav.iloc[-64]) - 1,
        "bias_200": last / ma200 - 1,
        "dd_52w": last / float(nav.iloc[-252:].max()) - 1,
        "last_date": str(nav.index[-1].date()),
    }


# ───────────────────────── 建置與存取 ─────────────────────────

def build_sector_performance(progress=None, baskets=None, downloader=None, out_dir=None) -> dict:
    """下載價格、計算指標並寫入 out_dir。progress(done, total, text) 為可選回呼。
    回傳摘要 dict;完全沒有資料時丟出 RuntimeError。"""
    baskets = baskets or SECTOR_BASKETS
    downloader = downloader or download_close
    out_dir = out_dir or OUT_DIR
    total = sum(len(v) for v in baskets.values()) + len(ETF_CODES)
    done = 0
    metric_rows, trend_rows, nav_frames, members = [], [], [], {}
    suspect_total = 0

    for sector, codes in baskets.items():
        prices, used, missing = {}, [], []
        for code in codes:
            if progress:
                progress(done, total, f"下載 {sector.split()[0]} {code}")
            s, ticker = downloader(code)
            done += 1
            if s is None:
                missing.append(code)
                continue
            prices[code] = s
            used.append({"code": code, "ticker": ticker,
                         "first": str(s.index[0].date()), "last": str(s.index[-1].date())})
            time.sleep(0.2)
        members[sector] = {"used": used, "missing": missing}
        if not prices:
            continue
        nav_df = basket_nav(prices)
        suspect_total += nav_df.attrs.get("suspect", 0)
        for label, years in WINDOWS:
            m = window_metrics(nav_df, years)
            if m:
                metric_rows.append({"sector": sector, "window": label, **m})
        tr = trend_metrics(nav_df)
        if tr:
            trend_rows.append({"sector": sector, **tr})
        nf = nav_df.rename_axis("date").reset_index()
        nf["sector"] = sector
        nav_frames.append(nf)

    # ETF:以 Yahoo 還原收盤價(含息)計算各期間報酬
    etf_rows, etf_nav_frames, etf_meta = [], [], {}
    for code in ETF_CODES:
        if progress:
            progress(done, total, f"下載 ETF {code}")
        s, ticker = downloader(code)
        done += 1
        if s is None:
            etf_meta[code] = {"missing": True}
            continue
        nav = s / s.iloc[0]
        nav_df = pd.DataFrame({"nav": nav, "n": 1})
        for label, years in ETF_WINDOWS:
            m = window_metrics(nav_df, years)
            if m:
                etf_rows.append({"code": code, "window": label, **m})
        etf_nav_frames.append(pd.DataFrame({"date": nav.index, "code": code, "nav": nav.values}))
        etf_meta[code] = {"ticker": ticker, "first": str(s.index[0].date()), "last": str(s.index[-1].date())}
        time.sleep(0.2)

    if not nav_frames:
        raise RuntimeError("沒有任何產業成功取得價格資料,請檢查網路或 Yahoo 連線。")

    os.makedirs(out_dir, exist_ok=True)
    pd.DataFrame(metric_rows, columns=METRIC_COLS).to_csv(os.path.join(out_dir, "metrics.csv"), index=False)
    pd.DataFrame(trend_rows, columns=TREND_COLS).to_csv(os.path.join(out_dir, "trend.csv"), index=False)
    pd.concat(nav_frames, ignore_index=True).to_csv(os.path.join(out_dir, "nav.csv"), index=False)
    pd.DataFrame(etf_rows, columns=ETF_METRIC_COLS).to_csv(os.path.join(out_dir, "etf_metrics.csv"), index=False)
    if etf_nav_frames:
        pd.concat(etf_nav_frames, ignore_index=True).to_csv(os.path.join(out_dir, "etf_nav.csv"), index=False)
    else:
        pd.DataFrame(columns=["date", "code", "nav"]).to_csv(os.path.join(out_dir, "etf_nav.csv"), index=False)
    last_date = max((r["last_date"] for r in trend_rows), default=None) or max(
        (m["last"] for v in members.values() for m in v["used"]), default=None
    )
    meta = {
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "last_date": last_date,
        "rf_annual": RF_ANNUAL,
        "suspect_returns": suspect_total,
        "members": members,
        "etf": etf_meta,
    }
    with open(os.path.join(out_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    if progress:
        progress(total, total, "完成")
    return meta


def _read_optional(path, **kwargs):
    try:
        return pd.read_csv(path, **kwargs)
    except FileNotFoundError:
        return None
    except Exception:
        logger.exception("讀取 %s 失敗", path)
        return None


def load_results(out_dir=None):
    """讀取已計算的結果;尚未建立或讀取失敗回傳 None。"""
    out_dir = out_dir or OUT_DIR
    try:
        metrics = pd.read_csv(os.path.join(out_dir, "metrics.csv"))
        trend = pd.read_csv(os.path.join(out_dir, "trend.csv"))
        with open(os.path.join(out_dir, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
    except FileNotFoundError:
        return None
    except Exception:
        logger.exception("讀取產業績效資料失敗")
        return None
    return {
        "metrics": metrics, "trend": trend, "meta": meta,
        # ETF 檔案是新版才有;代號必須以字串讀取,否則 0050 會變成 50
        "etf_metrics": _read_optional(os.path.join(out_dir, "etf_metrics.csv"), dtype={"code": str}),
        "etf_nav": _read_optional(os.path.join(out_dir, "etf_nav.csv"), dtype={"code": str}, parse_dates=["date"]),
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    def _print_progress(done, total, text):
        print(f"[{done}/{total}] {text}")

    result = build_sector_performance(progress=_print_progress)
    print("\n完成。更新時間:", result["built_at"], "｜ 最後價格日:", result["last_date"],
          "｜ 剔除異常報酬:", result["suspect_returns"], "筆")
    for sec, info in result["members"].items():
        used = ", ".join(f"{m['code']}({m['first'][:4]}起)" for m in info["used"]) or "無"
        miss = ", ".join(info["missing"]) or "無"
        print(f"- {sec}\n    成功:{used}\n    失敗:{miss}")