"""Unsigned decimal timing literals. Keep spelling until a consumer needs arithmetic."""
import math
import re

# Commas group exactly three digits. Other comma forms require clarification.
INTEGER = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|[0-9]+(?:_[0-9]+)*)"
NUMBER = INTEGER + r"(?:\.[0-9]+)?"
# Do not restart a search inside malformed groups, fractions or exponents.
START = r"(?<![\w.,+−–—/⁄'-])"
UNIT = r"(?!(?-i:mHz))(?:GHz|MHz|kHz|Hz)\b(?![^\S\n]*(?:[/⁄÷∕×^]|\*(?!\*)))"
FREQUENCY = re.compile(START + rf"({NUMBER})\s*({UNIT})", re.I)


def literals(text, pattern=FREQUENCY):
    """Reject a suffix of a space-separated numeral, but allow 'clk2 100 MHz'."""
    for match in pattern.finditer(text):
        end = match.start()
        if text.endswith("**", 0, end) and text.startswith("**", match.end()):
            end -= 2
        while end and (text[end - 1].isspace() or text[end - 1] == "("):
            end -= 1
        # Whitespace cannot turn a signed value or an arithmetic operand
        # into a standalone unsigned constraint.
        if end and text[end - 1] in "+−–—-/⁄÷∕×^*":
            continue
        if end and text[end - 1] in ",.":
            end -= 1
        start = end
        if end and text[end - 1].isdigit():
            # Distinguish an identifier such as ref_2 from grouped digits.
            while start and (text[start - 1].isalnum() or text[start - 1] == "_"):
                start -= 1
        if start == end or not text[start].isdigit():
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
