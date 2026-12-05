"""Downloads exchange rates from a free public API (no API key needed)."""

import csv
import json
import math
import os
import re
import tempfile
import time
from pathlib import Path
from datetime import datetime, timezone

import requests

API_URL_TEMPLATE = "https://open.er-api.com/v6/latest/{base}"
SOURCE = "https://www.exchangerate-api.com/"
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def fetch_exchange_rates(base_currency: str, timeout: float = 10, retries: int = 3,
                         backoff: float = 1.0, sleep=time.sleep) -> dict:
    """Request current rates and close every HTTP response on every path.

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
    data = None

    for attempt in range(retries + 1):
        response = None
        try:
            response = requests.get(url, timeout=timeout)
            if response.status_code == 429 or response.status_code >= 500:
                raise requests.HTTPError(f"HTTP {response.status_code}", response=response)
            response.raise_for_status()
            try:
                data = response.json()
            except ValueError as error:
                raise ValueError("API returned invalid JSON") from error
            break
        except (requests.ConnectionError, requests.Timeout) as error:
            last_error = error
        except requests.HTTPError as error:
            status = error.response.status_code if error.response is not None else None
            if status is None or not (status == 429 or status >= 500):
                raise
            last_error = error
        finally:
            if response is not None:
                response.close()

        if attempt < retries:
            sleep(backoff * 2 ** attempt)
    else:
        raise last_error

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
    result = amount * rate
    if not math.isfinite(result):
        raise ValueError("converted amount is outside the finite numeric range")
    return result


def save_rates(data: dict, output_path: str, fmt: str = "json") -> None:
    """Atomically saves validated rates as JSON (with metadata) or CSV."""
    if fmt not in ("json", "csv"):
        raise ValueError("fmt must be 'json' or 'csv'")
    if not isinstance(data, dict) or not isinstance(data.get("rates"), dict) or not data["rates"]:
        raise ValueError("data must contain a non-empty rates mapping")
    for currency, rate in data["rates"].items():
        if (
            not isinstance(currency, str)
            or not CURRENCY_RE.fullmatch(currency)
            or not isinstance(rate, (int, float))
            or isinstance(rate, bool)
            or not math.isfinite(rate)
            or rate <= 0
        ):
            raise ValueError("data contains an invalid currency rate")

    output = Path(output_path).expanduser()
    parent = output.parent.resolve(strict=True)
    if not parent.is_dir():
        raise NotADirectoryError(parent)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=parent
    )
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as stream:
            if fmt == "csv":
                writer = csv.writer(stream)
                writer.writerow(["currency", "rate"])
                for currency, rate in sorted(data["rates"].items()):
                    writer.writerow([currency, rate])
            else:
                payload = {
                    "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "source": SOURCE,
                    "data": data,
                }
                json.dump(payload, stream, indent=2, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, output)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise
