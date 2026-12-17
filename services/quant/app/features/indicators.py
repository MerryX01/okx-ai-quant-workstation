"""Technical indicators implemented with NumPy. Inputs are float lists/np arrays; outputs align to input length with NaN warm-up."""
from __future__ import annotations

import numpy as np


def _arr(x) -> np.ndarray:
    return np.asarray(x, dtype=float)


def sma(values, period: int) -> np.ndarray:
    a = _arr(values)
    out = np.full(len(a), np.nan)
    if period <= 0 or len(a) < period:
        return out
    cs = np.cumsum(np.insert(a, 0, 0.0))
    out[period - 1:] = (cs[period:] - cs[:-period]) / period
    return out


def ema(values, period: int) -> np.ndarray:
    a = _arr(values)
    out = np.full(len(a), np.nan)
    if period <= 0 or len(a) < period:
        return out
    out[period - 1] = np.mean(a[:period])
    k = 2.0 / (period + 1)
    for i in range(period, len(a)):
        out[i] = a[i] * k + out[i - 1] * (1 - k)
    return out


def rsi(values, period: int = 14) -> np.ndarray:
    a = _arr(values)
    out = np.full(len(a), np.nan)
    if len(a) <= period:
        return out
    delta = np.diff(a)
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    avg_g = np.mean(gain[:period])
    avg_l = np.mean(loss[:period])
    out[period] = 100.0 if avg_l == 0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    for i in range(period + 1, len(a)):
        avg_g = (avg_g * (period - 1) + gain[i - 1]) / period
        avg_l = (avg_l * (period - 1) + loss[i - 1]) / period
        out[i] = 100.0 if avg_l == 0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    return out


def macd(values, fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    a = _arr(values)
    ef, es = ema(a, fast), ema(a, slow)
    line = ef - es
    sig = np.full(len(a), np.nan)
    hist = np.full(len(a), np.nan)
    start = slow - 1
    if len(a) >= start + signal:
        sub = line[start:]
        s = ema(sub, signal)
        sig[start:] = s
        hist[start:] = sub - s
    return line, sig, hist


def true_range(high, low, close) -> np.ndarray:
    h, l, c = _arr(high), _arr(low), _arr(close)
    n = len(c)
    tr = np.full(n, np.nan)
    if n == 0:
        return tr
    tr[0] = h[0] - l[0]
    for i in range(1, n):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    return tr


def atr(high, low, close, period: int = 14) -> np.ndarray:
    tr = true_range(high, low, close)
    out = np.full(len(tr), np.nan)
    if len(tr) < period or period <= 0:
        return out
    out[period - 1] = np.mean(tr[:period])
    for i in range(period, len(tr)):
        out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def bollinger(values, period: int = 20, mult: float = 2.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    a = _arr(values)
    mid = sma(a, period)
    std = np.full(len(a), np.nan)
    for i in range(period - 1, len(a)):
        std[i] = np.std(a[i - period + 1: i + 1])
    return mid, mid + mult * std, mid - mult * std


def roc(values, period: int = 12) -> np.ndarray:
    a = _arr(values)
    out = np.full(len(a), np.nan)
    if len(a) <= period:
        return out
    prev = a[:-period]
    out[period:] = np.where(prev != 0, (a[period:] - prev) / prev * 100.0, np.nan)
    return out


def momentum(values, period: int = 10) -> np.ndarray:
    a = _arr(values)
    out = np.full(len(a), np.nan)
    if len(a) <= period:
        return out
    out[period:] = a[period:] - a[:-period]
    return out


def adx(high, low, close, period: int = 14) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Returns (adx, plus_di, minus_di) aligned to input length."""
    h, l, c = _arr(high), _arr(low), _arr(close)
    n = len(c)
    plus_di = np.full(n, np.nan)
    minus_di = np.full(n, np.nan)
    adx_arr = np.full(n, np.nan)
    if n <= period + 1:
        return adx_arr, plus_di, minus_di
    tr = true_range(h, l, c)
    up = np.zeros(n)
    dn = np.zeros(n)
    up[1:] = h[1:] - h[:-1]
    dn[1:] = l[:-1] - l[1:]
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    # Wilder smoothing starting at index `period`
    tr_s = np.full(n, np.nan)
    p_s = np.full(n, np.nan)
    m_s = np.full(n, np.nan)
    tr_s[period] = np.sum(tr[1:period + 1])
    p_s[period] = np.sum(plus_dm[1:period + 1])
    m_s[period] = np.sum(minus_dm[1:period + 1])
    for i in range(period + 1, n):
        tr_s[i] = tr_s[i - 1] - tr_s[i - 1] / period + tr[i]
        p_s[i] = p_s[i - 1] - p_s[i - 1] / period + plus_dm[i]
        m_s[i] = m_s[i - 1] - m_s[i - 1] / period + minus_dm[i]
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = np.where(tr_s > 0, 100.0 * p_s / tr_s, np.nan)
        mdi = np.where(tr_s > 0, 100.0 * m_s / tr_s, np.nan)
    plus_di[period:] = pdi[period:]
    minus_di[period:] = mdi[period:]
    dx = np.where((pdi + mdi) > 0, 100.0 * np.abs(pdi - mdi) / (pdi + mdi), np.nan)
    first = 2 * period - 1
    if first < n:
        adx_arr[first] = np.nanmean(dx[period:first + 1])
        for i in range(first + 1, n):
            adx_arr[i] = (adx_arr[i - 1] * (period - 1) + dx[i]) / period
    return adx_arr, plus_di, minus_di


def last_valid(arr: np.ndarray, offset: int = 1) -> float | None:
    """Return arr[-offset] as float or None if NaN/out of range."""
    if len(arr) < offset:
        return None
    v = arr[-offset]
    if v is None or (isinstance(v, float) and (np.isnan(v) or np.isinf(v))):
        return None
    return float(v)


def rnd(v: float | None, places: int = 6) -> float | None:
    if v is None:
        return None
    try:
        if np.isnan(v) or np.isinf(v):
            return None
    except TypeError:
        return None
    return round(float(v), places)