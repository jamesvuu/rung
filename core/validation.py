"""Local checks for fictional RUNG claims. No answer keys or AI calls."""
from django.conf import settings

from .claims import field_label, filing_limits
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
        if value and not (len(value) == 10 and value.isascii() and value.isdigit()):
            flag("format", field, "Check the provider identifier. The demo expects ten digits.")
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
