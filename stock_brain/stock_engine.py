import os
import re
import time
import logging
import datetime
import threading
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    import yfinance as yf
except ImportError:
    yf = None

logger = logging.getLogger(__name__)

# ==============================================================================
# 📈🇮🇳 UNIVERSAL END-TO-END SELF-HEALING STOCK ENGINE (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE:
# 1. Preserves 100% backward-compatible `get_stock_price(symbol: str) -> str` for `main.py`.
# 2. Smart Alias + Dynamic Search Resolver (65+ Indian NSE/BSE stocks, NIFTY/SENSEX/BANKNIFTY,
#    and US/Global stocks like AAPL, NVDA, TSLA, GOOGL, MSFT).
# 3. 4-Tier Self-Healing Multi-Source Failover with 429 cooldown quarantine:
#    Yahoo Finance v8 Chart REST (query1 & query2 mirrors) -> yfinance (`fast_info` + `5d` history) ->
#    Optional Finnhub API (`FINNHUB_API_KEY`) -> Optional AlphaVantage (`ALPHAVANTAGE_API_KEY`).
# 4. Currency-Aware Formatting (`₹` Indian lakh/crore grouping for NSE/BSE, `$` for US) +
#    Day High/Low + 45s hot / 15m stale cache + `get_stock_quote_universal()` & `get_indian_market_indices()`.
# ==============================================================================

HTTP_TIMEOUT_SEC = 8
QUOTE_FRESH_TTL_SEC = 45
QUOTE_STALE_TTL_SEC = 15 * 60
SEARCH_CACHE_TTL_SEC = 24 * 60 * 60
PROVIDER_429_COOLDOWN_SEC = 180
PROVIDER_ERR_COOLDOWN_SEC = 60

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, */*",
}

CURRENCY_SYMBOLS: Dict[str, str] = {
    "INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "HKD": "HK$", "CAD": "C$",
}

# Popular Indian NSE/BSE Stocks, Indian Indices & Top Global Tech Tickers
STOCK_ALIASES: Dict[str, Tuple[str, str]] = {
    # Indices
    "nifty": ("^NSEI", "NIFTY 50"), "nifty 50": ("^NSEI", "NIFTY 50"), "nifty50": ("^NSEI", "NIFTY 50"),
    "sensex": ("^BSESN", "BSE SENSEX"), "bse sensex": ("^BSESN", "BSE SENSEX"),
    "bank nifty": ("^NSEBANK", "NIFTY Bank"), "banknifty": ("^NSEBANK", "NIFTY Bank"),
    "nifty bank": ("^NSEBANK", "NIFTY Bank"), "nifty it": ("^CNXIT", "NIFTY IT"),
    "india vix": ("^INDIAVIX", "India VIX"),
    # Indian Large-Cap & Popular NSE Stocks
    "reliance": ("RELIANCE.NS", "Reliance Industries"), "ril": ("RELIANCE.NS", "Reliance Industries"),
    "tcs": ("TCS.NS", "Tata Consultancy Services"), "tata consultancy": ("TCS.NS", "Tata Consultancy Services"),
    "infosys": ("INFY.NS", "Infosys"), "infy": ("INFY.NS", "Infosys"),
    "hdfc": ("HDFCBANK.NS", "HDFC Bank"), "hdfc bank": ("HDFCBANK.NS", "HDFC Bank"), "hdfcbank": ("HDFCBANK.NS", "HDFC Bank"),
    "icici": ("ICICIBANK.NS", "ICICI Bank"), "icici bank": ("ICICIBANK.NS", "ICICI Bank"),
    "sbi": ("SBIN.NS", "State Bank of India"), "sbin": ("SBIN.NS", "State Bank of India"), "state bank": ("SBIN.NS", "State Bank of India"),
    "bank of baroda": ("BANKBARODA.NS", "Bank of Baroda"), "bob": ("BANKBARODA.NS", "Bank of Baroda"),
    "axis bank": ("AXISBANK.NS", "Axis Bank"), "kotak": ("KOTAKBANK.NS", "Kotak Mahindra Bank"),
    "kotak bank": ("KOTAKBANK.NS", "Kotak Mahindra Bank"), "indusind": ("INDUSINDBK.NS", "IndusInd Bank"),
    "pnb": ("PNB.NS", "Punjab National Bank"), "yes bank": ("YESBANK.NS", "Yes Bank"),
    "itc": ("ITC.NS", "ITC Ltd"), "hul": ("HINDUNILVR.NS", "Hindustan Unilever"),
    "hindustan unilever": ("HINDUNILVR.NS", "Hindustan Unilever"),
    "tata motors": ("TATAMOTORS.NS", "Tata Motors"), "tatamotors": ("TATAMOTORS.NS", "Tata Motors"),
    "tata steel": ("TATASTEEL.NS", "Tata Steel"), "tatasteel": ("TATASTEEL.NS", "Tata Steel"),
    "tata power": ("TATAPOWER.NS", "Tata Power"), "tatapower": ("TATAPOWER.NS", "Tata Power"),
    "titan": ("TITAN.NS", "Titan Company"), "trent": ("TRENT.NS", "Trent Ltd"),
    "airtel": ("BHARTIARTL.NS", "Bharti Airtel"), "bharti airtel": ("BHARTIARTL.NS", "Bharti Airtel"),
    "jio financial": ("JIOFIN.NS", "Jio Financial Services"), "jiofin": ("JIOFIN.NS", "Jio Financial Services"),
    "wipro": ("WIPRO.NS", "Wipro"), "hcl tech": ("HCLTECH.NS", "HCL Technologies"), "hcltech": ("HCLTECH.NS", "HCL Technologies"),
    "tech mahindra": ("TECHM.NS", "Tech Mahindra"), "l&t": ("LT.NS", "Larsen & Toubro"), "larsen": ("LT.NS", "Larsen & Toubro"),
    "maruti": ("MARUTI.NS", "Maruti Suzuki"), "maruti suzuki": ("MARUTI.NS", "Maruti Suzuki"),
    "mahindra": ("M&M.NS", "Mahindra & Mahindra"), "m&m": ("M&M.NS", "Mahindra & Mahindra"),
    "bajaj finance": ("BAJFINANCE.NS", "Bajaj Finance"), "bajaj finserv": ("BAJAJFINSV.NS", "Bajaj Finserv"),
    "bajaj auto": ("BAJAJ-AUTO.NS", "Bajaj Auto"),
    "adani enterprises": ("ADANIENT.NS", "Adani Enterprises"), "adani ports": ("ADANIPORTS.NS", "Adani Ports"),
    "adani green": ("ADANIGREEN.NS", "Adani Green Energy"), "adani power": ("ADANIPOWER.NS", "Adani Power"),
    "sun pharma": ("SUNPHARMA.NS", "Sun Pharma"), "asian paints": ("ASIANPAINT.NS", "Asian Paints"),
    "ntpc": ("NTPC.NS", "NTPC Ltd"), "ongc": ("ONGC.NS", "ONGC"), "coal india": ("COALINDIA.NS", "Coal India"),
    "power grid": ("POWERGRID.NS", "Power Grid Corp"), "hal": ("HAL.NS", "Hindustan Aeronautics"),
    "bel": ("BEL.NS", "Bharat Electronics"), "irctc": ("IRCTC.NS", "IRCTC"), "rvnl": ("RVNL.NS", "Rail Vikas Nigam"),
    "zomato": ("ETERNAL.NS", "Eternal (Zomato)"), "eternal": ("ETERNAL.NS", "Eternal (Zomato)"),
    "paytm": ("PAYTM.NS", "One97 Communications (Paytm)"), "nykaa": ("NYKAA.NS", "FSN E-Commerce (Nykaa)"),
    "suzlon": ("SUZLON.NS", "Suzlon Energy"), "vedanta": ("VEDL.NS", "Vedanta Ltd"),
    "ultratech": ("ULTRACEMCO.NS", "UltraTech Cement"), "nestle": ("NESTLEIND.NS", "Nestle India"),
    "dmart": ("DMART.NS", "Avenue Supermarts (DMart)"), "swiggy": ("SWIGGY.NS", "Swiggy Ltd"),
    "vodafone idea": ("IDEA.NS", "Vodafone Idea"), "vi": ("IDEA.NS", "Vodafone Idea"),
    # Top US / Global Tech Tickers
    "apple": ("AAPL", "Apple Inc."), "aapl": ("AAPL", "Apple Inc."),
    "google": ("GOOGL", "Alphabet (Google)"), "alphabet": ("GOOGL", "Alphabet (Google)"), "googl": ("GOOGL", "Alphabet (Google)"),
    "microsoft": ("MSFT", "Microsoft"), "msft": ("MSFT", "Microsoft"),
    "nvidia": ("NVDA", "NVIDIA"), "nvda": ("NVDA", "NVIDIA"),
    "tesla": ("TSLA", "Tesla"), "tsla": ("TSLA", "Tesla"),
    "amazon": ("AMZN", "Amazon"), "amzn": ("AMZN", "Amazon"),
    "meta": ("META", "Meta Platforms"), "facebook": ("META", "Meta Platforms"),
    "netflix": ("NFLX", "Netflix"), "amd": ("AMD", "AMD"), "intel": ("INTC", "Intel"),
    "s&p 500": ("^GSPC", "S&P 500"), "nasdaq": ("^IXIC", "NASDAQ Composite"), "dow jones": ("^DJI", "Dow Jones"),
}


def _format_indian_number(value: float, decimals: int = 2) -> str:
    sign = "-" if value < 0 else ""
    fixed = f"{abs(value):.{decimals}f}"
    int_part, dec_part = fixed.split(".", 1) if "." in fixed else (fixed, "")
    if len(int_part) <= 3:
        grouped = int_part
    else:
        last3 = int_part[-3:]
        rest = int_part[:-3]
        chunks = []
        while len(rest) > 2:
            chunks.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            chunks.append(rest)
        chunks.reverse()
        grouped = ",".join(chunks) + "," + last3
    return f"{sign}{grouped}.{dec_part}" if dec_part else f"{sign}{grouped}"


def _format_stock_price(price: float, currency: str) -> str:
    curr = (currency or "INR").upper()
    sym = CURRENCY_SYMBOLS.get(curr, f"{curr} ")
    num_str = _format_indian_number(price, 2) if curr == "INR" else f"{price:,.2f}"
    return f"{sym}{num_str}"


class UniversalStockOrchestrator:
    """Thread-safe, multi-provider Indian (NSE/BSE) & Global stock market intelligence engine."""

    def __init__(self):
        self._lock = threading.Lock()
        self._quote_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._search_cache: Dict[str, Tuple[float, Tuple[str, str]]] = {}
        self._provider_cooldown: Dict[str, float] = {}
        self._metrics: Dict[str, Any] = {
            "total_requests": 0,
            "cache_hits": 0,
            "provider_hits": {},
            "last_provider_used": None,
            "last_error": None,
        }

    def _is_cooling(self, provider: str) -> bool:
        with self._lock:
            until = self._provider_cooldown.get(provider, 0.0)
            if not until:
                return False
            if time.time() >= until:
                self._provider_cooldown.pop(provider, None)
                return False
            return True

    def _cooldown(self, provider: str, is_rate_limit: bool = False):
        sec = PROVIDER_429_COOLDOWN_SEC if is_rate_limit else PROVIDER_ERR_COOLDOWN_SEC
        with self._lock:
            self._provider_cooldown[provider] = time.time() + sec
        logger.warning(f"⏳ [STOCK COOLDOWN] {provider} paused for {sec}s.")

    # --------------------------------------------------------------------------
    # 🔍 SMART TICKER & COMPANY NAME RESOLVER
    # --------------------------------------------------------------------------
    def resolve_symbol(self, raw_input: str) -> Tuple[str, str]:
        cleaned = re.sub(
            r"\b(share|stock|price|rate|ka|ki|ke|value|nse|bse|ltd|limited)\b",
            " ",
            (raw_input or "").strip(),
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned:
            return "RELIANCE.NS", "Reliance Industries"

        low = cleaned.lower()
        if low in STOCK_ALIASES:
            return STOCK_ALIASES[low]

        upper = cleaned.upper()
        if upper.endswith((".NS", ".BO")) or upper.startswith("^"):
            return upper, upper

        # Check cached dynamic Yahoo Finance search
        now = time.time()
        with self._lock:
            cached = self._search_cache.get(low)
            if cached and (now - cached[0]) < SEARCH_CACHE_TTL_SEC:
                return cached[1]

        # Dynamic Yahoo Finance symbol search (prioritizes Indian NSE/BSE matches when available)
        if not self._is_cooling("YAHOO_SEARCH"):
            try:
                q_enc = urllib.parse.quote(cleaned, safe="")
                url = f"https://query2.finance.yahoo.com/v1/finance/search?q={q_enc}&quotesCount=6&newsCount=0"
                resp = requests.get(url, headers=BROWSER_HEADERS, timeout=6)
                if resp.status_code == 200:
                    quotes = [q for q in (resp.json().get("quotes") or []) if isinstance(q, dict) and q.get("symbol")]
                    if quotes:
                        indian = [q for q in quotes if str(q.get("symbol", "")).endswith((".NS", ".BO"))]
                        chosen = indian[0] if indian else quotes[0]
                        sym = str(chosen["symbol"]).upper()
                        name = str(chosen.get("shortname") or chosen.get("longname") or sym).strip()
                        with self._lock:
                            self._search_cache[low] = (now, (sym, name))
                        return sym, name
                elif resp.status_code == 429 or resp.status_code >= 500:
                    self._cooldown("YAHOO_SEARCH", is_rate_limit=(resp.status_code == 429))
            except Exception:
                pass

        # Clean fallback: uppercase ticker + default NSE `.NS` suffix for Indian stock queries
        compact = re.sub(r"[^A-Z0-9&.-]", "", upper)
        if compact and "." not in compact and not compact.startswith("^"):
            return f"{compact}.NS", compact
        return compact or "RELIANCE.NS", cleaned.title()

    # --------------------------------------------------------------------------
    # 📡 MULTI-PROVIDER FETCHERS
    # --------------------------------------------------------------------------
    def _fetch_yahoo_v8_chart(self, symbol: str, display_name: str) -> Optional[Dict[str, Any]]:
        for prov_key, host in (("YAHOO_V8_Q1", "query1.finance.yahoo.com"), ("YAHOO_V8_Q2", "query2.finance.yahoo.com")):
            if self._is_cooling(prov_key):
                continue
            try:
                sym_enc = urllib.parse.quote(symbol, safe="")
                url = f"https://{host}/v8/finance/chart/{sym_enc}?interval=1d&range=5d"
                resp = requests.get(url, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
                if resp.status_code == 200:
                    results = ((resp.json().get("chart") or {}).get("result") or [])
                    if not results or not isinstance(results[0], dict):
                        continue
                    meta = results[0].get("meta") or {}
                    price = meta.get("regularMarketPrice")
                    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
                    if price is None:
                        closes = [
                            c for c in (((results[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or [])
                            if c is not None
                        ]
                        if closes:
                            price = closes[-1]
                            if prev_close is None and len(closes) >= 2:
                                prev_close = closes[-2]
                    if price is not None and float(price) > 0:
                        curr_p = float(price)
                        prev_p = float(prev_close) if prev_close else curr_p
                        return {
                            "symbol": str(meta.get("symbol") or symbol).upper(),
                            "name": str(meta.get("shortName") or meta.get("longName") or display_name),
                            "price": curr_p,
                            "previous_close": prev_p,
                            "day_high": float(meta["regularMarketDayHigh"]) if meta.get("regularMarketDayHigh") else None,
                            "day_low": float(meta["regularMarketDayLow"]) if meta.get("regularMarketDayLow") else None,
                            "currency": str(meta.get("currency") or ("INR" if symbol.endswith((".NS", ".BO")) or symbol.startswith(("^NSE", "^BSE", "^CNX")) else "USD")).upper(),
                            "exchange": str(meta.get("exchangeName") or ("NSE" if symbol.endswith(".NS") else "BSE" if symbol.endswith(".BO") else "GLOBAL")),
                            "provider": "YahooChartV8",
                        }
                elif resp.status_code == 429 or resp.status_code >= 500:
                    self._cooldown(prov_key, is_rate_limit=(resp.status_code == 429))
            except Exception as exc:
                logger.debug(f"{prov_key} fetch error for {symbol}: {exc}")
        return None

    def _fetch_yfinance(self, symbol: str, display_name: str) -> Optional[Dict[str, Any]]:
        if yf is None or self._is_cooling("YFINANCE"):
            return None
        try:
            ticker = yf.Ticker(symbol)
            price: Optional[float] = None
            prev_close: Optional[float] = None
            day_high: Optional[float] = None
            day_low: Optional[float] = None
            currency = "INR" if symbol.endswith((".NS", ".BO")) or symbol.startswith(("^NSE", "^BSE")) else "USD"

            try:
                fi = ticker.fast_info
                if fi:
                    p_val = getattr(fi, "last_price", None) or (fi.get("lastPrice") if hasattr(fi, "get") else None)
                    pc_val = getattr(fi, "previous_close", None) or (fi.get("previousClose") if hasattr(fi, "get") else None)
                    dh_val = getattr(fi, "day_high", None) or (fi.get("dayHigh") if hasattr(fi, "get") else None)
                    dl_val = getattr(fi, "day_low", None) or (fi.get("dayLow") if hasattr(fi, "get") else None)
                    cur_val = getattr(fi, "currency", None) or (fi.get("currency") if hasattr(fi, "get") else None)
                    if p_val:
                        price = float(p_val)
                    if pc_val:
                        prev_close = float(pc_val)
                    if dh_val:
                        day_high = float(dh_val)
                    if dl_val:
                        day_low = float(dl_val)
                    if cur_val:
                        currency = str(cur_val).upper()
            except Exception:
                pass

            if price is None:
                # 5d window ensures valid data on weekends & market holidays
                hist = ticker.history(period="5d")
                if hist is not None and not hist.empty:
                    price = float(hist["Close"].iloc[-1])
                    if prev_close is None:
                        prev_close = float(hist["Close"].iloc[-2]) if len(hist) >= 2 else price
                    if day_high is None and "High" in hist:
                        day_high = float(hist["High"].iloc[-1])
                    if day_low is None and "Low" in hist:
                        day_low = float(hist["Low"].iloc[-1])

            if price is not None and price > 0:
                return {
                    "symbol": symbol.upper(),
                    "name": display_name,
                    "price": price,
                    "previous_close": prev_close or price,
                    "day_high": day_high,
                    "day_low": day_low,
                    "currency": currency,
                    "exchange": "NSE" if symbol.endswith(".NS") else ("BSE" if symbol.endswith(".BO") else "GLOBAL"),
                    "provider": "yfinance",
                }
        except Exception as exc:
            low = str(exc).lower()
            if "429" in low or "too many requests" in low:
                self._cooldown("YFINANCE", is_rate_limit=True)
            logger.debug(f"yfinance error for {symbol}: {exc}")
        return None

    def _fetch_optional_finnhub(self, symbol: str, display_name: str) -> Optional[Dict[str, Any]]:
        api_key = (os.getenv("FINNHUB_API_KEY") or "").strip()
        if not api_key or self._is_cooling("FINNHUB") or symbol.endswith((".NS", ".BO")) or symbol.startswith("^"):
            return None
        try:
            resp = requests.get(
                f"https://finnhub.io/api/v1/quote?symbol={urllib.parse.quote(symbol, safe='')}&token={api_key}",
                timeout=HTTP_TIMEOUT_SEC,
            )
            if resp.status_code == 200:
                d = resp.json()
                c_val = d.get("c")
                if c_val and float(c_val) > 0:
                    return {
                        "symbol": symbol.upper(),
                        "name": display_name,
                        "price": float(c_val),
                        "previous_close": float(d.get("pc") or c_val),
                        "day_high": float(d["h"]) if d.get("h") else None,
                        "day_low": float(d["l"]) if d.get("l") else None,
                        "currency": "USD",
                        "exchange": "US",
                        "provider": "Finnhub",
                    }
            elif resp.status_code == 429 or resp.status_code >= 500:
                self._cooldown("FINNHUB", is_rate_limit=(resp.status_code == 429))
        except Exception:
            pass
        return None

    def _fetch_optional_alphavantage(self, symbol: str, display_name: str) -> Optional[Dict[str, Any]]:
        api_key = (os.getenv("ALPHAVANTAGE_API_KEY") or "").strip()
        if not api_key or self._is_cooling("ALPHAVANTAGE") or symbol.startswith("^"):
            return None
        try:
            av_sym = symbol.replace(".NS", ".NSE").replace(".BO", ".BSE")
            resp = requests.get(
                f"https://www.alphavantage.co/query?function=GLOBAL_QUOTE&symbol={urllib.parse.quote(av_sym, safe='')}&apikey={api_key}",
                timeout=HTTP_TIMEOUT_SEC,
            )
            if resp.status_code == 200:
                q = resp.json().get("Global Quote") or {}
                p_str = q.get("05. price")
                if p_str and float(p_str) > 0:
                    p_val = float(p_str)
                    pc_val = float(q.get("08. previous close") or p_val)
                    return {
                        "symbol": symbol.upper(),
                        "name": display_name,
                        "price": p_val,
                        "previous_close": pc_val,
                        "day_high": float(q["03. high"]) if q.get("03. high") else None,
                        "day_low": float(q["04. low"]) if q.get("04. low") else None,
                        "currency": "INR" if symbol.endswith((".NS", ".BO")) else "USD",
                        "exchange": "NSE" if symbol.endswith(".NS") else ("BSE" if symbol.endswith(".BO") else "GLOBAL"),
                        "provider": "AlphaVantage",
                    }
            elif resp.status_code == 429 or resp.status_code >= 500:
                self._cooldown("ALPHAVANTAGE", is_rate_limit=(resp.status_code == 429))
        except Exception:
            pass
        return None

    # --------------------------------------------------------------------------
    # 🚀 UNIVERSAL QUOTE PIPELINE
    # --------------------------------------------------------------------------
    def get_quote(self, symbol_or_name: str, force_refresh: bool = False) -> Dict[str, Any]:
        raw_query = (symbol_or_name or "").strip()
        if not raw_query:
            return {
                "success": False,
                "error": "Empty symbol",
                "speech": "Boss, kis stock ya index ka live price check karna hai? Naam ya symbol bataiye.",
            }

        resolved_sym, display_name = self.resolve_symbol(raw_query)
        cache_key = resolved_sym.upper()
        now = time.time()

        with self._lock:
            self._metrics["total_requests"] += 1
            cached = self._quote_cache.get(cache_key)
            if not force_refresh and cached and (now - cached[0]) < QUOTE_FRESH_TTL_SEC:
                self._metrics["cache_hits"] += 1
                res_copy = dict(cached[1])
                res_copy["cached"] = True
                return res_copy

        # Try resolved symbol first; if `.NS` misses, automatically retry `.BO` and bare US symbol
        candidate_symbols = [resolved_sym]
        if resolved_sym.endswith(".NS"):
            base = resolved_sym[:-3]
            candidate_symbols.extend([f"{base}.BO", base])

        raw_quote: Optional[Dict[str, Any]] = None
        for cand_sym in candidate_symbols:
            for fetcher in (
                self._fetch_yahoo_v8_chart,
                self._fetch_yfinance,
                self._fetch_optional_finnhub,
                self._fetch_optional_alphavantage,
            ):
                raw_quote = fetcher(cand_sym, display_name)
                if raw_quote is not None:
                    break
            if raw_quote is not None:
                break

        if raw_quote is None:
            with self._lock:
                stale = self._quote_cache.get(cache_key)
                if stale and (now - stale[0]) < QUOTE_STALE_TTL_SEC:
                    stale_res = dict(stale[1])
                    stale_res["cached"] = True
                    stale_res["stale_fallback"] = True
                    return stale_res
                self._metrics["last_error"] = f"No quote for {resolved_sym}"

            return {
                "success": False,
                "query": raw_query,
                "resolved_symbol": resolved_sym,
                "error": "Symbol not found or providers unavailable",
                "speech": f"Boss, mujhe '{raw_query}' ({resolved_sym}) ka live stock data nahi mila. Symbol verify kar lijiye.",
            }

        curr_p = raw_quote["price"]
        prev_p = raw_quote["previous_close"] or curr_p
        change = curr_p - prev_p
        change_pct = ((change / prev_p) * 100.0) if prev_p else 0.0
        currency = raw_quote["currency"]
        formatted = _format_stock_price(curr_p, currency)
        trend = "up 📈" if change > 0 else ("down 📉" if change < 0 else "flat ➖")

        range_note = ""
        if raw_quote.get("day_low") and raw_quote.get("day_high"):
            range_note = (
                f" (Day range: {_format_stock_price(raw_quote['day_low'], currency)} - "
                f"{_format_stock_price(raw_quote['day_high'], currency)})"
            )

        speech = (
            f"Boss, {raw_quote['name']} ({raw_quote['symbol']}) ka current price {formatted} chal raha hai. "
            f"Aaj yeh {abs(change_pct):.2f}% {trend} hai{range_note}."
        )

        payload: Dict[str, Any] = {
            "success": True,
            "symbol": raw_quote["symbol"],
            "name": raw_quote["name"],
            "exchange": raw_quote["exchange"],
            "currency": currency,
            "price": round(curr_p, 4),
            "formatted_price": formatted,
            "previous_close": round(prev_p, 4),
            "change": round(change, 4),
            "change_pct": round(change_pct, 2),
            "day_high": raw_quote.get("day_high"),
            "day_low": raw_quote.get("day_low"),
            "provider": raw_quote["provider"],
            "cached": False,
            "fetched_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "speech": speech,
        }

        with self._lock:
            self._quote_cache[cache_key] = (now, payload)
            hits = self._metrics["provider_hits"]
            prov = raw_quote["provider"]
            hits[prov] = hits.get(prov, 0) + 1
            self._metrics["last_provider_used"] = prov
            self._metrics["last_error"] = None

        logger.info(f"📈 [STOCK OK via {raw_quote['provider']}] {raw_quote['symbol']} = {formatted} ({change_pct:+.2f}%)")
        return payload

    def get_indian_indices(self, force_refresh: bool = False) -> Dict[str, Any]:
        indices = []
        for idx_sym in ("^NSEI", "^BSESN", "^NSEBANK"):
            q = self.get_quote(idx_sym, force_refresh=force_refresh)
            if q.get("success"):
                indices.append({
                    "name": q["name"],
                    "symbol": q["symbol"],
                    "formatted_price": q["formatted_price"],
                    "change_pct": q["change_pct"],
                })
        return {"success": bool(indices), "indices": indices}

    def get_health(self) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            cooling = {k: round(v - now, 1) for k, v in self._provider_cooldown.items() if v > now}
            return {
                "engine": "UniversalStockOrchestrator Mark 53.1",
                "yfinance_available": yf is not None,
                "known_aliases": len(STOCK_ALIASES),
                "cached_quotes": len(self._quote_cache),
                "optional_keys": {
                    "finnhub": bool((os.getenv("FINNHUB_API_KEY") or "").strip()),
                    "alphavantage": bool((os.getenv("ALPHAVANTAGE_API_KEY") or "").strip()),
                },
                "cooling_providers_sec": cooling,
                "metrics": dict(self._metrics),
            }


stock_orchestrator = UniversalStockOrchestrator()


# ==============================================================================
# 🎯 PUBLIC API (100% BACKWARD-COMPATIBLE WITH `main.py`)
# ==============================================================================
def get_stock_price(symbol: str) -> str:
    """
    Universal Multi-Provider Live Stock Price Engine (Indian NSE/BSE + Indices + US/Global).
    100% backward-compatible with `main.py` tool execution.
    """
    try:
        q = stock_orchestrator.get_quote(symbol_or_name=symbol)
        return str(q.get("speech") or "Boss, stock market ka data fetch karne mein issue aa raha hai.")
    except Exception as e:
        logger.error(f"🔴 Stock API Error: {e}")
        return "Boss, stock market ka data fetch karne mein issue aa raha hai."


def get_stock_quote_universal(symbol: str, force_refresh: bool = False) -> Dict[str, Any]:
    """Structured JSON stock quote API for FastAPI endpoints, Android HUD, and n8n market alerts."""
    return stock_orchestrator.get_quote(symbol_or_name=symbol, force_refresh=force_refresh)


def get_indian_market_indices(force_refresh: bool = False) -> Dict[str, Any]:
    """Returns live NIFTY 50, BSE SENSEX, and NIFTY Bank snapshot."""
    return stock_orchestrator.get_indian_indices(force_refresh=force_refresh)


def get_stock_engine_health() -> Dict[str, Any]:
    """Returns live stock engine provider hits, cache stats, and active cooldowns."""
    return stock_orchestrator.get_health()
