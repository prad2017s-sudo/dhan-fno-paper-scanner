import io
import time
from datetime import time as dt_time

import pandas as pd
import requests
import streamlit as st
import yfinance as yf

st.set_page_config(page_title="NSE 200 EMA Scanner", layout="wide")
st.title("NSE Shares - 200 EMA Daily Scanner")
st.caption(
    "इस महीने Daily candle पर 200 EMA के नीचे से ऊपर पहली बार बंद हुए शेयर"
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
        raise ValueError("NSE CSV में जरूरी SYMBOL / NAME OF COMPANY कॉलम नहीं मिले।")

    stocks["SYMBOL"] = stocks["SYMBOL"].astype(str).str.strip()
    stocks["NAME OF COMPANY"] = stocks["NAME OF COMPANY"].astype(str).str.strip()
    stocks = stocks[
        stocks["SYMBOL"].ne("")
        & stocks["SYMBOL"].ne("nan")
        & stocks["NAME OF COMPANY"].ne("")
    ]
    return stocks.drop_duplicates("SYMBOL")[["SYMBOL", "NAME OF COMPANY"]]


def extract_close(batch_data, ticker):
    """एक ticker का Close series निकालता है; yfinance के दोनों column formats संभालता है."""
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

            if "Close" not in one_stock.columns:
                return None
            close = one_stock["Close"]
        else:
            if "Close" not in batch_data.columns:
                return None
            close = batch_data["Close"]

        close = pd.to_numeric(close, errors="coerce").dropna()
        if close.empty:
            return None

        close.index = pd.to_datetime(close.index)
        if close.index.tz is not None:
            close.index = close.index.tz_localize(None)

        return close.sort_index()
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def last_completed_date():
    """भारतीय बाजार के 15:30 से पहले आज की candle को अधूरा मानकर छोड़ता है."""
    now = pd.Timestamp.now(tz="Asia/Kolkata")
    today = now.normalize()

    if now.time() < dt_time(15, 30):
        return (today - pd.Timedelta(days=1)).date()

    return today.date()


def scan_stocks(stocks, progress_bar, status_text):
    results = []
    failed = []

    symbol_to_name = dict(
        zip(stocks["SYMBOL"], stocks["NAME OF COMPANY"])
    )
    symbols = [f"{symbol}.NS" for symbol in stocks["SYMBOL"].tolist()]

    today_ist = pd.Timestamp.now(tz="Asia/Kolkata")
    month_start = pd.Timestamp(
        year=today_ist.year,
        month=today_ist.month,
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
                close = extract_close(batch_data, ticker)

                if close is None or len(close) < 200:
                    failed.append(symbol)
                    continue

                # केवल पूरी हो चुकी Daily candles रखें
                close = close.loc[
                    [index.date() <= last_date for index in close.index]
                ]

                if len(close) < 200:
                    failed.append(symbol)
                    continue

                ema200 = close.ewm(
                    span=200,
                    adjust=False,
                    min_periods=200,
                ).mean()

                # पिछली candle EMA के बराबर/नीचे और मौजूदा candle EMA के ऊपर
                crossed_up = (close > ema200) & (
                    close.shift(1) <= ema200.shift(1)
                )

                month_crosses = crossed_up.loc[
                    [
                        month_start <= index.date() <= last_date
                        for index in crossed_up.index
                    ]
                ]
                cross_dates = month_crosses[month_crosses].index

                if len(cross_dates) > 0:
                    first_cross = cross_dates[0]
                    results.append(
                        {
                            "NSE Symbol": symbol,
                            "Share Name": symbol_to_name.get(symbol, ""),
                            "Cross Date": first_cross.strftime("%d-%m-%Y"),
                            "Close Price": round(float(close.loc[first_cross]), 2),
                            "200 EMA": round(float(ema200.loc[first_cross]), 2),
                        }
                    )

            except Exception:
                failed.append(symbol)

        progress_bar.progress(batch_number / total_batches)
        time.sleep(1)

    result_df = pd.DataFrame(
        results,
        columns=[
            "NSE Symbol",
            "Share Name",
            "Cross Date",
            "Close Price",
            "200 EMA",
        ],
    )

    if not result_df.empty:
        result_df = result_df.sort_values(
            "Cross Date", ascending=False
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


if "ema_results" in st.session_state:
    results = st.session_state["ema_results"]
    failed_symbols = st.session_state.get("ema_failed", [])

    st.divider()
    st.subheader("इस महीने 200 EMA के ऊपर पहली बार बंद हुए शेयर")
    st.metric("Matching shares", len(results))

    if results.empty:
        st.info("इस महीने कोई शेयर इस शर्त पर नहीं मिला।")
    else:
        st.dataframe(results, use_container_width=True, hide_index=True)

        csv_data = results.to_csv(index=False).encode("utf-8-sig")
        st.download_button(
            "Download CSV (Excel में खुलेगी)",
            data=csv_data,
            file_name="NSE_200_EMA_Monthly_Crossovers.csv",
            mime="text/csv",
        )

    with st.expander(f"Data नहीं मिला / Failed shares ({len(failed_symbols)})"):
        st.write(failed_symbols)
