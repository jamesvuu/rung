"""Local checks for fictional RUNG claims. No answer keys or AI calls."""
from django.conf import settings

from .claims import field_label, filing_limits
from .identifiers import TIMED_CODES, eight_minute_units, timed_minutes, valid_mbi, valid_npi
from .models import Category, Claim
from .uploads import REQUIRED_COLUMNS


def duplicate_key(claim):
    keys = ("patient_first", "patient_last", "patient_dob", "date_of_service", "cpt_1")
    values = {key: getattr(claim, key) for key in keys}
    return values if all(values.values()) else None


def has_earlier_duplicate(claim):
    """Match the demo payer's primary service within the same organization."""
    values = duplicate_key(claim)
    if not claim.pk or not claim.organization_id or not values:
        return False
    return Claim.objects.filter(organization_id=claim.organization_id, pk__lt=claim.pk, **values).exists()


def validate(claim, *, today, limit, duplicate):
    """Return current findings, using an injected date, payer limit and history match."""
    issues = []

    def flag(code, field, reason, category=Category.DOCUMENTATION):
        label = field_label(field)
        issues.append(dict(rule=code, category=category, field=field, confidence="high",
                           full=f"{label}: {reason}", minimal=label, escalate=code in ("duplicate", "late")))

    for field in [*REQUIRED_COLUMNS, "member_id"]:
        if not str(getattr(claim, field) or "").strip():
            flag("missing", field, "Required by the demo. Verify the original record.")
    if claim.date_of_service and claim.date_of_service > today:
        flag("future", "date_of_service", "This date is in the future. Check the visit date in the source record.")
    if limit is not None and claim.date_of_service:
        overdue = (today - claim.date_of_service).days - limit
        if overdue > 0:
            flag("late", "date_of_service", f"The {limit}-day demo filing window expired "
                 f"{overdue} day(s) ago. Check for an exception.", Category.FILING_RULES)
    if duplicate:
        flag("duplicate", "cpt_1", "Possible duplicate. Compare the earlier claim for this patient, "
             "service date and primary procedure before submitting.", Category.FILING_RULES)
    for field in ("rendering_npi", "billing_npi"):
        value = getattr(claim, field)
        if value and not valid_npi(value):
            flag("format", field, "This is not a valid NPI. It needs ten digits, and the last one is a check digit "
                 "that catches typing mistakes. Compare it with the provider's record.")
    # Medicare Advantage plans use their own IDs, so this covers Original Medicare only.
    original_medicare = claim.payer_name.startswith("Medicare Part")
    if original_medicare and claim.member_id and not valid_mbi(claim.member_id):
        flag("mbi", "member_id", "This does not match the Medicare ID format: 11 characters in a fixed order of "
             "letters and digits, never S, L, O, I, B, or Z. Compare it with the patient's card.", Category.ELIGIBILITY)
    # With two service lines the minutes must be split between them, so only a single line is checked.
    if original_medicare and claim.cpt_1 in TIMED_CODES and not claim.cpt_2 and claim.units_1:
        minutes = timed_minutes(claim.clinical_note)
        if minutes is not None and claim.units_1 != eight_minute_units(minutes):
            units = eight_minute_units(minutes)
            flag("timed_units", "units_1", f"The note documents {minutes} minutes. Under Medicare's 8 minute rule that is "
                 f"{units} unit{'' if units == 1 else 's'}, not {claim.units_1}.", Category.FILING_RULES)
    for line in (1, 2):
        for prefix in ("charge", "units"):
            field = f"{prefix}_{line}"
            value = getattr(claim, field)
            if value is not None and value <= 0:
                flag("positive", field, "Check the source record. The demo expects a positive value.")
    return issues


def local_issues(claim):
    return validate(claim, today=settings.DEMO_TODAY, limit=filing_limits().get(claim.payer_name),
                    duplicate=has_earlier_duplicate(claim))
