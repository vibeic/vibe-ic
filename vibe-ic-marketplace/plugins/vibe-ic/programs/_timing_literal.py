"""Unsigned decimal timing literals. Keep spelling until a consumer needs arithmetic."""
import math
import re

# Commas group exactly three digits. Other comma forms require clarification.
INTEGER = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|[0-9]+(?:_[0-9]+)*)"
NUMBER = INTEGER + r"(?:\.[0-9]+)?"
# Do not restart a search inside malformed groups, fractions or exponents.
START = r"(?<![\w.,+−–—/⁄'-])"
UNIT = r"(?!(?-i:mHz))(?:GHz|MHz|kHz|Hz)\b(?!/\w)"
FREQUENCY = re.compile(START + rf"({NUMBER})\s*({UNIT})", re.I)


def literals(text, pattern=FREQUENCY):
    """Reject a suffix of a space-separated numeral, but allow 'clk2 100 MHz'."""
    for match in pattern.finditer(text):
        end = match.start()
        while end and text[end - 1] in " \t\u00a0\u202f":
            end -= 1
        if end and text[end - 1] in ",.":
            end -= 1
        start = end
        while start and text[start - 1].isdigit():
            start -= 1
        if start == end or (start and text[start - 1].isalpha()):
            yield match


def digits(token):
    return token.replace(",", "").replace("_", "")


def value(token, scale=1):
    number = float(digits(token)) * scale
    if not math.isfinite(number):
        raise ValueError("Timing literal out of range")
    return number


def mhz(token, unit):
    scale = {"ghz": 1e3, "mhz": 1, "khz": 1e-3, "hz": 1e-6}
    return value(token, scale[unit.lower()])
