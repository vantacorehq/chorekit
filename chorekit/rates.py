"""Downloads exchange rates from a free public API (no API key needed)."""

import csv
import json
import math
import re
import time
from datetime import datetime, timezone

import requests

API_URL_TEMPLATE = "https://open.er-api.com/v6/latest/{base}"
SOURCE = "https://www.exchangerate-api.com/"
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def fetch_exchange_rates(base_currency: str, timeout: float = 10, retries: int = 3,
                         backoff: float = 1.0, sleep=time.sleep) -> dict:
    """Requests current rates for the base currency.

    Connection errors, timeouts, HTTP 429 and HTTP 5xx are retried up to
    `retries` times, waiting backoff, 2*backoff, 4*backoff, ... seconds.
    Other HTTP errors (for example 404) fail immediately.
    """
    if not isinstance(base_currency, str) or not CURRENCY_RE.fullmatch(base_currency.strip().upper()):
        raise ValueError("base_currency must be a three-letter ISO currency code")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and greater than zero")
    if not isinstance(retries, int) or isinstance(retries, bool) or retries < 0:
        raise ValueError("retries must be a non-negative integer")
    if not isinstance(backoff, (int, float)) or isinstance(backoff, bool) or not math.isfinite(backoff) or backoff < 0:
        raise ValueError("backoff must be finite and non-negative")

    url = API_URL_TEMPLATE.format(base=base_currency.strip().upper())
    last_error = None

    for attempt in range(retries + 1):
        try:
            response = requests.get(url, timeout=timeout)
            if response.status_code == 429 or response.status_code >= 500:
                raise requests.HTTPError(f"HTTP {response.status_code}", response=response)
            response.raise_for_status()
            break
        except (requests.ConnectionError, requests.Timeout) as e:
            last_error = e
        except requests.HTTPError as e:
            status = e.response.status_code if e.response is not None else None
            if status is None or not (status == 429 or status >= 500):
                raise
            last_error = e

        if attempt < retries:
            sleep(backoff * 2 ** attempt)
    else:
        raise last_error

    try:
        data = response.json()
    except ValueError as error:
        raise ValueError("API returned invalid JSON") from error
    if not isinstance(data, dict):
        raise ValueError("API returned an unexpected response shape")
    if data.get("result") != "success":
        raise ValueError(f"API returned an error: {data.get('error-type', 'unknown error')}")
    rates = data.get("rates")
    if not isinstance(rates, dict) or not rates:
        raise ValueError("API response does not contain a valid rates table")
    for code, rate in rates.items():
        if not isinstance(code, str) or not CURRENCY_RE.fullmatch(code):
            raise ValueError("API response contains an invalid currency code")
        if (
            not isinstance(rate, (int, float))
            or isinstance(rate, bool)
            or not math.isfinite(rate)
            or rate <= 0
        ):
            raise ValueError(f"API response contains an invalid rate for {code}")
    return data


def filter_rates(data: dict, symbols: list) -> dict:
    """Returns a copy of the data that keeps only the requested currencies."""
    if not isinstance(data, dict) or not isinstance(data.get("rates"), dict):
        raise ValueError("data must contain a rates mapping")
    if not isinstance(symbols, (list, tuple)) or any(not isinstance(s, str) for s in symbols):
        raise TypeError("symbols must be a list or tuple of currency-code strings")
    rates = data["rates"]
    wanted = [s.strip().upper() for s in symbols if s.strip()]
    if any(not CURRENCY_RE.fullmatch(symbol) for symbol in wanted):
        raise ValueError("symbols must contain three-letter ISO currency codes")
    unknown = [s for s in wanted if s not in rates]
    if unknown:
        raise ValueError(f"Unknown currency code(s): {', '.join(unknown)}")
    filtered = dict(data)
    filtered["rates"] = {s: rates[s] for s in dict.fromkeys(wanted)}
    return filtered


def convert(amount: float, data: dict, target: str) -> float:
    """Converts an amount of the base currency into the target currency."""
    if (
        not isinstance(amount, (int, float))
        or isinstance(amount, bool)
        or not math.isfinite(amount)
    ):
        raise ValueError("amount must be a finite number")
    if not isinstance(data, dict) or not isinstance(data.get("rates"), dict):
        raise ValueError("data must contain a rates mapping")
    if not isinstance(target, str) or not CURRENCY_RE.fullmatch(target.strip().upper()):
        raise ValueError("target must be a three-letter ISO currency code")
    target = target.strip().upper()
    rates = data["rates"]
    if target not in rates:
        raise ValueError(f"Unknown currency code(s): {target}")
    rate = rates[target]
    if (
        not isinstance(rate, (int, float))
        or isinstance(rate, bool)
        or not math.isfinite(rate)
        or rate <= 0
    ):
        raise ValueError(f"Invalid exchange rate for {target}")
    return amount * rate


def save_rates(data: dict, output_path: str, fmt: str = "json") -> None:
    """Saves rates as JSON (with timestamp and source) or as a CSV table."""
    if fmt == "csv":
        with open(output_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["currency", "rate"])
            for currency, rate in sorted(data.get("rates", {}).items()):
                writer.writerow([currency, rate])
        return

    payload = {
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": SOURCE,
        "data": data,
    }
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
