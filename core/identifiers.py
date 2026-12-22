"""Check digits, ID formats, and the 8 minute rule. Plain functions with no database or AI."""

import re

# Medicare IDs (MBI) fix which positions hold a digit and which hold a letter, and never use S, L, O, I, B, or Z.
_LETTER = "[AC-HJKMNP-RT-Y]"
_EITHER = "[0-9AC-HJKMNP-RT-Y]"
MBI = re.compile(rf"[1-9]{_LETTER}{_EITHER}\d{_LETTER}{_EITHER}\d{_LETTER}{{2}}\d{{2}}")

# Common therapy codes billed in 15 minute units.
TIMED_CODES = {"97110", "97112", "97116", "97140", "97530", "97535"}
_MINUTES = re.compile(r"\b(\d{1,3})\s*(?:minutes|minute|mins|min)\b", re.IGNORECASE)


def valid_npi(value):
    """True for ten digits whose last digit is the right check digit.

    An NPI uses the Luhn formula with 80840 in front. From the right, every second digit
    is doubled (minus 9 if that passes 9), and the sum of all digits must end in 0.
    """
    if not (len(value) == 10 and value.isascii() and value.isdigit()):
        return False
    total = 0
    for position, character in enumerate(reversed("80840" + value)):
        digit = int(character)
        if position % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def valid_mbi(value):
    """True if a Medicare ID has the right shape. Dashes are allowed. This does not prove coverage."""
    return bool(MBI.fullmatch(value.replace("-", "").upper()))


def timed_minutes(note):
    """The treatment minutes in a note, or None unless the note gives exactly one number of minutes."""
    found = _MINUTES.findall(note or "")
    return int(found[0]) if len(found) == 1 else None


def eight_minute_units(minutes):
    """Units for one timed service: 8 to 22 minutes is 1, 23 to 37 is 2, 38 to 52 is 3, and so on."""
    return (minutes + 7) // 15
