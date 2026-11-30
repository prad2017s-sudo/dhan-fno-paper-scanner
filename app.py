import io
import time
from datetime import time as dt_time

import pandas as pd
import requests
import streamlit as st
import yfinance as yf

st.set_page_config(page_title="NSE 200 EMA Green-Red Scanner", layout="wide")
st.title("NSE Shares - 200 EMA Green/Red Daily Scanner")
st.caption(
    "इस महीने 200 EMA के ऊपर आने के बाद 1 से 5 Green candles "
    "और फिर पहली Red candle बंद होने पर शेयर दिखेंगे।"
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
        ohlc["Open"] = pd.to_numeric(ohlc["Open"], errors="coerce")
        ohlc["Close"] = pd.to_numeric(ohlc["Close"], errors="coerce")
        ohlc["Volume"] = pd.to_numeric(ohlc["Volume"], errors="coerce")
        ohlc = ohlc.dropna()

        if ohlc.empty:
            return None

        ohlc.index = pd.to_datetime(ohlc.index)
        if ohlc.index.tz is not None:
            ohlc.index = ohlc.index.tz_localize(None)

        return ohlc.sort_index()

    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def last_completed_date():
    """भारत में 15:30 से पहले आज की Daily candle को अधूरा मानें."""
    now = pd.Timestamp.now(tz="Asia/Kolkata")
    if now.time() < dt_time(15, 30):
        return (now.normalize() - pd.Timedelta(days=1)).date()
    return now.date()


def find_signal(ohlc, month_start, last_date):
    """
    इस महीने EMA के नीचे/बराबर से ऊपर crossover खोजें।
    Crossover candle सहित 1-5 लगातार green candles के बाद
    पहली red candle चाहिए। Red candle का close भी EMA के ऊपर हो।
    """
    if ohlc is None or len(ohlc) < 200:
        return None

    ohlc = ohlc.loc[
        [index.date() <= last_date for index in ohlc.index]
    ].copy()

    if len(ohlc) < 200:
        return None

    close = ohlc["Close"]
    open_price = ohlc["Open"]
    volume = ohlc["Volume"]

    # Latest completed daily candle का volume कम-से-कम 1 लाख होना चाहिए.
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

            # First Red candle after 1-5 green candles
            elif candle_close < candle_open:
                if 1 <= green_count <= 5:
                    price = float(candle_close)

                    if 100 < price < 2000:
                        # Signal ke baad agar kisi bhi completed candle ka
                        # close 200 EMA ke neeche/ बराबर चला गया, तो यह setup
                        # invalid है और stock list में नहीं दिखेगा.
                        later_closes = close.iloc[i + 1:]
                        later_emas = ema200.iloc[i + 1:]

                        if (later_closes <= later_emas).any():
                            break

                        # Signal red candle ke baad bhi latest completed
                        # candle 200 EMA ke upar rehni chahiye.
                        return {
                            "Cross Date": ohlc.index[cross_i].strftime("%d-%m-%Y"),
                            "Signal Date": ohlc.index[i].strftime("%d-%m-%Y"),
                            "Green Candles": green_count,
                            "Close Price": round(price, 2),
                            "200 EMA": round(float(candle_ema), 2),
                            "Latest Daily Volume": int(volume.iloc[-1]),
                        }
                break

            # Doji candle: sequence ends
            else:
                break

    return None


def scan_stocks(stocks, progress_bar, status_text):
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
    last_date = last_completed_date()

    batch_size = 35
    total_batches = (len(symbols) + batch_size - 1) // batch_size

    for batch_number, start in enumerate(
        range(0, len(symbols), batch_size), start=1
    ):
        batch = symbols[start : start + batch_size]
        status_text.info(
            f"Scanning batch {batch_number}/{total_batches} "
            f"({len(batch)} shares)"
        )

        try:
            batch_data = yf.download(
                tickers=batch,
                period="2y",
                interval="1d",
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
                signal = find_signal(ohlc, month_start, last_date)

                if signal is not None:
                    results.append(
                        {
                            "NSE Symbol": symbol,
                            "Share Name": name_map.get(symbol, ""),
                            **signal,
                        }
                    )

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
        "Latest Daily Volume",
    ]
    result_df = pd.DataFrame(results, columns=columns)

    if not result_df.empty:
        result_df = result_df.sort_values(
            "Signal Date", ascending=False
        ).reset_index(drop=True)

    return result_df, sorted(set(failed))


# ---------------- Main screen ----------------

if st.button("SCAN ALL NSE SHARES", type="primary"):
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
        )

        st.session_state["ema_results"] = results
        st.session_state["ema_failed"] = failed_symbols
        status.success("Scanning पूरी हो गई।")

    except Exception as error:
        st.error(f"स्कैन शुरू नहीं हो पाया: {error}")



# ---------------- 1-Hour / 30-Day Close Price History ----------------

st.divider()
st.subheader("किसी शेयर का पिछले 30 दिनों का 1-Hour Close Price")
st.caption("NSE Symbol डालें, जैसे RELIANCE, TCS, INFY आदि।")

hourly_symbol = st.text_input(
    "NSE Symbol",
    value="",
    placeholder="उदाहरण: RELIANCE",
    key="hourly_symbol_input",
).strip().upper()

if st.button("GET 30 DAYS HOURLY DATA"):
    if not hourly_symbol:
        st.warning("पहले NSE Symbol डालें।")
    else:
        ticker = hourly_symbol if hourly_symbol.endswith(".NS") else f"{hourly_symbol}.NS"
        try:
            with st.spinner(f"{ticker} का 1-Hour डेटा डाउनलोड हो रहा है..."):
                hourly_data = yf.download(
                    tickers=ticker,
                    period="30d",
                    interval="1h",
                    auto_adjust=False,
                    progress=False,
                    threads=False,
                )

            if hourly_data is None or hourly_data.empty:
                st.error("इस Symbol का 1-Hour डेटा नहीं मिला। Symbol जाँचें।")
            else:
                if isinstance(hourly_data.columns, pd.MultiIndex):
                    if ticker in hourly_data.columns.get_level_values(0):
                        hourly_data = hourly_data[ticker]
                    elif ticker in hourly_data.columns.get_level_values(1):
                        hourly_data = hourly_data.xs(ticker, axis=1, level=1)

                if "Close" not in hourly_data.columns:
                    st.error("डाउनलोड किए गए डेटा में Close Price उपलब्ध नहीं है।")
                else:
                    hourly_result = pd.DataFrame({
                        "Date": pd.to_datetime(hourly_data.index).strftime("%d-%m-%Y"),
                        "Time": pd.to_datetime(hourly_data.index).strftime("%H:%M"),
                        "Close Price": pd.to_numeric(
                            hourly_data["Close"], errors="coerce"
                        ).values,
                    }).dropna(subset=["Close Price"])

                    hourly_result["Close Price"] = hourly_result["Close Price"].round(2)
                    st.success(
                        f"{hourly_symbol}: {len(hourly_result)} hourly candles मिलीं।"
                    )
                    st.dataframe(hourly_result, use_container_width=True, hide_index=True)

                    hourly_csv = hourly_result.to_csv(index=False).encode("utf-8-sig")
                    st.download_button(
                        "Download 1-Hour Close Price CSV",
                        data=hourly_csv,
                        file_name=f"{hourly_symbol}_30_Days_1H_Close.csv",
                        mime="text/csv",
                    )
        except Exception as error:
            st.error(f"Hourly डेटा डाउनलोड नहीं हो पाया: {error}")

if "ema_results" in st.session_state:
    results = st.session_state["ema_results"]
    failed_symbols = st.session_state.get("ema_failed", [])

    st.divider()
    st.subheader("200 EMA Green/Red Signal Shares")
    st.metric("Matching shares", len(results))

    if results.empty:
        st.info("अभी इस महीने आपकी सभी शर्तों से मेल खाता शेयर नहीं मिला।")
    else:
        st.dataframe(results, use_container_width=True, hide_index=True)

        csv_data = results.to_csv(index=False).encode("utf-8-sig")
        st.download_button(
            "Download CSV (Excel में खुलेगी)",
            data=csv_data,
            file_name="NSE_200_EMA_Green_Red_Scanner.csv",
            mime="text/csv",
        )

    with st.expander(f"Data नहीं मिला / Failed shares ({len(failed_symbols)})"):
        st.write(failed_symbols)
