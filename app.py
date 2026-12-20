import io
import time
from datetime import time as dt_time

import pandas as pd
import requests
import streamlit as st
import yfinance as yf

st.set_page_config(page_title="NSE 200 EMA Daily & Weekly Scanner", layout="wide")
st.title("NSE Shares - 200 EMA Daily & Weekly Scanner")
st.caption(
    "Daily और Weekly दोनों में: इस महीने 200 EMA के ऊपर crossover, "
    "उसके बाद 1 से 5 Green candles और फिर पहली Red candle।"
)


@st.cache_data(ttl=3600)
def get_nse_stocks():
    url = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "text/csv,*/*",
        "Referer": "https://www.nseindia.com/",
    }
    response = requests.get(url, headers=headers, timeout=30)
    response.raise_for_status()

    stocks = pd.read_csv(io.BytesIO(response.content))
    stocks.columns = stocks.columns.str.strip().str.upper()

    required = {"SYMBOL", "NAME OF COMPANY"}
    if not required.issubset(stocks.columns):
        raise ValueError("NSE CSV में SYMBOL / NAME OF COMPANY कॉलम नहीं मिले।")

    stocks["SYMBOL"] = stocks["SYMBOL"].astype(str).str.strip()
    stocks["NAME OF COMPANY"] = stocks["NAME OF COMPANY"].astype(str).str.strip()
    stocks = stocks[
        stocks["SYMBOL"].ne("")
        & stocks["SYMBOL"].ne("nan")
        & stocks["NAME OF COMPANY"].ne("")
    ]
    return stocks.drop_duplicates("SYMBOL")[["SYMBOL", "NAME OF COMPANY"]]


def extract_ohlc(batch_data, ticker):
    """yfinance के single तथा MultiIndex दोनों formats से OHLC निकालें."""
    if batch_data is None or batch_data.empty:
        return None

    try:
        if isinstance(batch_data.columns, pd.MultiIndex):
            level0 = batch_data.columns.get_level_values(0)
            level1 = batch_data.columns.get_level_values(1)

            if ticker in level0:
                one_stock = batch_data[ticker]
            elif ticker in level1:
                one_stock = batch_data.xs(ticker, axis=1, level=1)
            else:
                return None
        else:
            one_stock = batch_data

        if not {"Open", "Close", "Volume"}.issubset(one_stock.columns):
            return None

        ohlc = one_stock[["Open", "Close", "Volume"]].copy()
        for column in ["Open", "Close", "Volume"]:
            ohlc[column] = pd.to_numeric(ohlc[column], errors="coerce")
        ohlc = ohlc.dropna()

        if ohlc.empty:
            return None

        ohlc.index = pd.to_datetime(ohlc.index)
        if ohlc.index.tz is not None:
            ohlc.index = ohlc.index.tz_localize(None)

        return ohlc.sort_index()

    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def last_completed_daily_date():
    """भारत में 15:30 से पहले आज की Daily candle को अधूरा मानें."""
    now = pd.Timestamp.now(tz="Asia/Kolkata")
    if now.time() < dt_time(15, 30):
        return (now.normalize() - pd.Timedelta(days=1)).date()
    return now.date()


def last_completed_week_start():
    """शुक्रवार 15:30 के बाद चालू सप्ताह पूरा मानें; उससे पहले पिछला सप्ताह लें."""
    now = pd.Timestamp.now(tz="Asia/Kolkata")
    monday = now.normalize() - pd.Timedelta(days=now.weekday())

    # Monday=0 ... Friday=4. Friday close के बाद weekly candle पूरी है.
    if now.weekday() < 4 or (
        now.weekday() == 4 and now.time() < dt_time(15, 30)
    ):
        monday = monday - pd.Timedelta(days=7)

    return monday.date()


def find_signal(ohlc, month_start, last_date, min_candles=200):
    """
    इस महीने EMA के नीचे/बराबर से ऊपर crossover खोजें।
    Crossover candle सहित 1-5 लगातार green candles के बाद
    पहली red candle चाहिए। Red candle का close भी EMA के ऊपर हो।
    """
    if ohlc is None or len(ohlc) < min_candles:
        return None

    ohlc = ohlc.loc[
        [index.date() <= last_date for index in ohlc.index]
    ].copy()

    if len(ohlc) < min_candles:
        return None

    close = ohlc["Close"]
    open_price = ohlc["Open"]
    volume = ohlc["Volume"]

    # Latest completed candle का volume कम-से-कम 1 लाख होना चाहिए.
    if volume.empty or int(volume.iloc[-1]) < 100000:
        return None

    ema200 = close.ewm(
        span=200,
        adjust=False,
        min_periods=200,
    ).mean()

    crossed_above = (close > ema200) & (
        close.shift(1) <= ema200.shift(1)
    )

    month_cross_indices = [
        i for i, candle_date in enumerate(ohlc.index)
        if month_start <= candle_date.date() <= last_date
        and bool(crossed_above.iloc[i])
    ]

    for cross_i in month_cross_indices:
        green_count = 0

        for i in range(cross_i, len(ohlc)):
            candle_open = open_price.iloc[i]
            candle_close = close.iloc[i]
            candle_ema = ema200.iloc[i]

            if pd.isna(candle_ema) or candle_close <= candle_ema:
                break

            # Green candle
            if candle_close > candle_open:
                green_count += 1
                if green_count > 5:
                    break

            # पहली Red candle, 1-5 Green candles के बाद
            elif candle_close < candle_open:
                if 1 <= green_count <= 5:
                    price = float(candle_close)

                    if 100 < price < 2000:
                        later_closes = close.iloc[i + 1:]
                        later_emas = ema200.iloc[i + 1:]

                        # Signal के बाद EMA के नीचे close हुआ तो setup invalid.
                        if (later_closes <= later_emas).any():
                            break

                        return {
                            "Cross Date": ohlc.index[cross_i].strftime("%d-%m-%Y"),
                            "Signal Date": ohlc.index[i].strftime("%d-%m-%Y"),
                            "Green Candles": green_count,
                            "Close Price": round(price, 2),
                            "200 EMA": round(float(candle_ema), 2),
                            "Latest Volume": int(volume.iloc[-1]),
                        }
                break

            # Doji candle: sequence ends
            else:
                break

    return None


def scan_stocks(stocks, progress_bar, status_text, interval, period, last_date):
    results = []
    failed = []

    name_map = dict(zip(stocks["SYMBOL"], stocks["NAME OF COMPANY"]))
    symbols = [f"{symbol}.NS" for symbol in stocks["SYMBOL"].tolist()]

    now_ist = pd.Timestamp.now(tz="Asia/Kolkata")
    month_start = pd.Timestamp(
        year=now_ist.year,
        month=now_ist.month,
        day=1,
    ).date()

    batch_size = 35
    total_batches = (len(symbols) + batch_size - 1) // batch_size

    for batch_number, start in enumerate(
        range(0, len(symbols), batch_size), start=1
    ):
        batch = symbols[start:start + batch_size]
        status_text.info(
            f"Scanning {interval} batch {batch_number}/{total_batches} "
            f"({len(batch)} shares)"
        )

        try:
            batch_data = yf.download(
                tickers=batch,
                period=period,
                interval=interval,
                auto_adjust=True,
                group_by="ticker",
                threads=True,
                progress=False,
            )
        except Exception:
            batch_data = pd.DataFrame()

        for ticker in batch:
            symbol = ticker.removesuffix(".NS")
            try:
                ohlc = extract_ohlc(batch_data, ticker)
                signal = find_signal(
                    ohlc, month_start, last_date, min_candles=200
                )

                if signal is not None:
                    results.append({
                        "NSE Symbol": symbol,
                        "Share Name": name_map.get(symbol, ""),
                        **signal,
                    })

                if ohlc is None or len(ohlc) < 200:
                    failed.append(symbol)

            except Exception:
                failed.append(symbol)

        progress_bar.progress(batch_number / total_batches)
        time.sleep(1)

    columns = [
        "NSE Symbol",
        "Share Name",
        "Cross Date",
        "Signal Date",
        "Green Candles",
        "Close Price",
        "200 EMA",
        "Latest Volume",
    ]
    result_df = pd.DataFrame(results, columns=columns)

    if not result_df.empty:
        result_df = result_df.sort_values(
            "Signal Date", ascending=False
        ).reset_index(drop=True)

    return result_df, sorted(set(failed))


def run_scanner(scanner_name, interval, period, last_date, result_key, failed_key):
    try:
        with st.spinner("NSE shares की list डाउनलोड हो रही है..."):
            nse_stocks = get_nse_stocks()

        st.success(f"कुल NSE equity shares: {len(nse_stocks)}")
        progress = st.progress(0)
        status = st.empty()

        results, failed_symbols = scan_stocks(
            nse_stocks,
            progress,
            status,
            interval,
            period,
            last_date,
        )

        st.session_state[result_key] = results
        st.session_state[failed_key] = failed_symbols
        status.success(f"{scanner_name} scanning पूरी हो गई।")

    except Exception as error:
        st.error(f"स्कैन शुरू नहीं हो पाया: {error}")


# ---------------- Daily Scanner ----------------

st.subheader("Daily 200 EMA Scanner")
if st.button("SCAN ALL NSE SHARES - DAILY", type="primary"):
    run_scanner(
        "Daily",
        interval="1d",
        period="2y",
        last_date=last_completed_daily_date(),
        result_key="daily_ema_results",
        failed_key="daily_ema_failed",
    )

if "daily_ema_results" in st.session_state:
    daily_results = st.session_state["daily_ema_results"]
    daily_failed = st.session_state.get("daily_ema_failed", [])

    st.subheader("Daily 200 EMA Signal Shares")
    st.metric("Daily matching shares", len(daily_results))

    if daily_results.empty:
        st.info("Daily में अभी कोई शेयर आपकी सभी शर्तों से मेल नहीं खाता।")
    else:
        st.dataframe(daily_results, use_container_width=True, hide_index=True)
        st.download_button(
            "Download Daily CSV",
            data=daily_results.to_csv(index=False).encode("utf-8-sig"),
            file_name="NSE_Daily_200_EMA_Scanner.csv",
            mime="text/csv",
        )

    with st.expander(f"Daily Data नहीं मिला / Failed shares ({len(daily_failed)})"):
        st.write(daily_failed)


# ---------------- Weekly Scanner (replaces 30-day 1-Hour section) ----------------

st.divider()
st.subheader("Weekly 200 EMA Scanner")
st.caption(
    "Daily वाले वही नियम, लेकिन 1 Week की candle और 200 Weekly EMA। "
    "200 EMA की गणना के लिए 5 साल का Weekly data लिया जाएगा।"
)

if st.button("SCAN ALL NSE SHARES - WEEKLY"):
    run_scanner(
        "Weekly",
        interval="1wk",
        period="5y",
        last_date=last_completed_week_start(),
        result_key="weekly_ema_results",
        failed_key="weekly_ema_failed",
    )

if "weekly_ema_results" in st.session_state:
    weekly_results = st.session_state["weekly_ema_results"]
    weekly_failed = st.session_state.get("weekly_ema_failed", [])

    st.subheader("Weekly 200 EMA Signal Shares")
    st.metric("Weekly matching shares", len(weekly_results))

    if weekly_results.empty:
        st.info("Weekly में अभी कोई शेयर आपकी सभी शर्तों से मेल नहीं खाता।")
    else:
        st.dataframe(weekly_results, use_container_width=True, hide_index=True)
        st.download_button(
            "Download Weekly CSV",
            data=weekly_results.to_csv(index=False).encode("utf-8-sig"),
            file_name="NSE_Weekly_200_EMA_Scanner.csv",
            mime="text/csv",
        )

    with st.expander(f"Weekly Data नहीं मिला / Failed shares ({len(weekly_failed)})"):
        st.write(weekly_failed)
