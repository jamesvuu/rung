"""Masks patient identifiers before a claim goes to the AI, and puts them back in the reply.

The AI sees placeholders such as [PATIENT_LAST_1] and [ID_1]. The same value always gets the
same placeholder, so the AI can still tell that the ID on a card differs from the one on the
claim. The real values stay in this object's memory and are never sent.

This lowers what is shared. It is not HIPAA de-identification: dates of service, claim IDs,
and free text that matches no pattern (such as a relative's name) are still sent.
"""

import re

PLACEHOLDER = re.compile(r"\[[A-Z_]+_\d+\]")

NAME_FIELDS = {"patient_first": "PATIENT_FIRST", "patient_last": "PATIENT_LAST"}
ID_FIELDS = ("member_id", "prior_auth_number", "referral_number")
TEXT_FIELDS = ("eligibility_note", "attachments", "denial_reason")

# Shapes to mask in free text, even when the value is not on the claim.
PATTERNS = {
    "SSN": r"\d{3}-\d{2}-\d{4}",
    "PHONE": r"(?:\(\d{3}\)\s?|\d{3}[-.\s])\d{3}[-.\s]\d{4}",
    "EMAIL": r"[\w.+-]+@[\w-]+\.[\w.-]*\w",
    # A Medicare ID written with dashes, or 8 or more letters and digits with at least one letter and four digits.
    "ID": r"\d[A-Z][A-Z0-9]\d-[A-Z][A-Z0-9]\d-[A-Z]{2}\d{2}"
          r"|(?=[A-Z0-9]*[A-Z])(?=(?:[A-Z]*\d){4})[A-Z0-9]{8,}",
}  # fmt: skip


def birth_date_forms(born):
    """The ways a birth date is usually written in a note."""
    month, day, year = born.month, born.day, born.year
    return {
        born.isoformat(),
        f"{month}/{day}/{year}", f"{month:02}/{day:02}/{year}",
        f"{month}/{day}/{year % 100:02}", f"{month:02}/{day:02}/{year % 100:02}",
        f"{month}-{day}-{year}", f"{month:02}-{day:02}-{year}",
        f"{born:%B} {day}, {year}", f"{born:%b} {day}, {year}",
    }  # fmt: skip


def age_on(born, day):
    """Age in whole years, with everyone 90 or older grouped together."""
    if not born or not day:
        return ""
    years = day.year - born.year - ((day.month, day.day) < (born.month, born.day))
    return "90+" if years >= 90 else str(years)


class Redactor:
    """Masks one claim. Make a new one for each request."""

    def __init__(self, claim):
        self.claim = claim
        self.placeholders = {}  # (kind, normalized value) -> placeholder
        self.originals = {}  # placeholder -> the value as it was written

        exact = []  # (kind, text), for the values this claim already holds
        for field, kind in NAME_FIELDS.items():
            exact.append((kind, getattr(claim, field)))
        for field in ID_FIELDS:
            exact.append(("ID", getattr(claim, field)))
        if claim.patient_dob:
            exact.extend(("BIRTH_DATE", text) for text in birth_date_forms(claim.patient_dob))

        # Longest first, so a short value never splits a longer one. All in one pattern, so text is scanned once
        # and a placeholder is never masked again.
        exact = sorted(((kind, text.strip()) for kind, text in exact if len(text.strip()) > 1), key=lambda pair: -len(pair[1]))
        self.known = {text.lower(): kind for kind, text in exact}
        known = "|".join(re.escape(text) for _, text in exact) or r"(?!)"
        # Emails go first, or joan@example.com would lose only the name and keep the rest.
        shapes = [f"(?P<{kind}>{pattern})" for kind, pattern in PATTERNS.items()]
        email = shapes.pop(list(PATTERNS).index("EMAIL"))
        self.pattern = re.compile(rf"(?<!\w)(?:{email}|(?P<KNOWN>{known})|{'|'.join(shapes)})(?!\w)", re.IGNORECASE)

    def mask(self, kind, value):
        """The placeholder for one value. Case, spaces, and dashes do not make a value different."""
        if not value:
            return ""
        # A claim has one birth date, however it is written.
        key = (kind, "" if kind == "BIRTH_DATE" else re.sub(r"[\s-]", "", value).upper())
        if key not in self.placeholders:
            number = sum(used == kind for used, _ in self.placeholders) + 1
            self.placeholders[key] = f"[{kind}_{number}]"
            self.originals[self.placeholders[key]] = value
        return self.placeholders[key]

    def text(self, value):
        """Free text with every identifier it can find masked."""

        def swap(match):
            kind = match.lastgroup
            if kind == "KNOWN":
                kind = self.known[match.group().lower()]
            return self.mask(kind, match.group())

        return self.pattern.sub(swap, value or "")

    def claim_block(self, block):
        """The claim fields to send: names and IDs masked, and an age in place of the birth date."""
        safe = dict(block)
        for field, kind in NAME_FIELDS.items():
            safe[field] = self.mask(kind, block[field])
        for field in ID_FIELDS:
            safe[field] = self.mask("ID", block[field])
        for field in TEXT_FIELDS:
            safe[field] = self.text(block[field])
        del safe["patient_dob"]
        safe["patient_age"] = age_on(self.claim.patient_dob, self.claim.date_of_service)
        return safe

    def restore(self, reply):
        """Put the real values back into the AI's reply. Works on nested lists and dicts."""
        if isinstance(reply, str):
            return PLACEHOLDER.sub(lambda match: self.originals.get(match.group(), match.group()), reply)
        if isinstance(reply, list):
            return [self.restore(item) for item in reply]
        if isinstance(reply, dict):
            return {key: self.restore(value) for key, value in reply.items()}
        return reply
