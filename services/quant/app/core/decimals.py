"""Decimal helpers. Money / price / size computations never use binary floats as the final source."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP


def D(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None or value == "":
        raise ValueError("cannot convert empty value to Decimal")
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:  # pragma: no cover - defensive
        raise ValueError(f"invalid decimal: {value!r}") from exc


def ZERO() -> Decimal:
    return Decimal("0")


def step_decimals(step: str | Decimal) -> int:
    s = format(D(step).normalize(), "f")
    if "." in s:
        return len(s.split(".")[1])
    return 0


def round_down_to_step(value: Decimal, step: Decimal) -> Decimal:
    """Truncate toward zero to a multiple of step (conservative for order sizing)."""
    if step <= 0:
        raise ValueError("step must be positive")
    q = (value / step).to_integral_value(rounding=ROUND_DOWN)
    return (q * step).quantize(step)


def round_nearest_to_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        raise ValueError("step must be positive")
    return ((value / step).to_integral_value(rounding=ROUND_HALF_UP) * step).quantize(step)


def fmt_step(value: Decimal, step: Decimal) -> str:
    """Format a decimal with the exact number of decimals implied by the step."""
    return format(round_nearest_to_step(D(value), D(step)), "f")


def fmt(value: Decimal | float | str, places: int = 8) -> str:
    d = D(value)
    q = Decimal(1).scaleb(-places)
    s = format(d.quantize(q), "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def to_float(value) -> float:
    return float(D(value))


def pct(numerator: Decimal, denominator: Decimal) -> Decimal:
    if denominator == 0:
        return ZERO()
    return numerator / denominator * Decimal("100")