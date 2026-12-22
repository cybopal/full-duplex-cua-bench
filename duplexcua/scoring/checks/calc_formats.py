"""Number formats of spreadsheet cells: does a format code show an amount in a given currency."""
from __future__ import annotations

import re
from typing import Callable, Mapping

# Codes and signs that make a format another currency than the US dollar.
_OTHER_CURRENCY = re.compile(
    r"(?:\b(?:CAD|AUD|NZD|HKD|SGD|MXN|EUR|GBP|JPY|CNY|RMB|CHF|INR|KRW|BRL|ZAR)\b"
    r"|[€£¥₹₩]|CA\$|AU\$|NZ\$|HK\$|S\$|R\$)",
    re.IGNORECASE,
)
# A dollar sign with a locale tag, as in ``[$$-409]``.
_DOLLAR_LOCALE = re.compile(r"\[\$\$-([0-9A-Fa-f]+)\]")
_US_LOCALE = "409"


def is_us_dollar_format(code: str, decimals: int) -> bool:
    """Whether a number format code shows US dollars with exactly ``decimals`` decimal places.

    A percentage, another currency's code or sign, or a dollar sign tagged with another locale than en-US
    is not one. The decimal places are read from the part of the code for positive numbers.
    """
    if not code:
        return False
    if "%" in code:
        return False
    if _OTHER_CURRENCY.search(code):
        return False
    for tag in _DOLLAR_LOCALE.finditer(code):
        if tag.group(1).lstrip("0").upper() != _US_LOCALE:
            return False
    if "$" not in code and "USD" not in code.upper():
        return False
    positive = code.split(";")[0]
    if decimals == 0:
        return ".0" not in positive
    return "." + "0" * decimals in positive and "." + "0" * (decimals + 1) not in positive


CURRENCY_FORMATS: Mapping[str, Callable[[str, int], bool]] = {"USD": is_us_dollar_format}
