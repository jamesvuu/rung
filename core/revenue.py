"""Claim results for the Organization Admin: what was paid first time, denied, and recovered.

Amounts are billed charges. RUNG does not know what a payer actually pays, which is usually less.
"""

from decimal import Decimal

from .claims import days_left_to_file, filing_limits
from .models import DONE_STATUSES, Claim, ClaimStatus, WorkStatus

CLOSING_SOON_DAYS = 30


def billed(claim):
    """The claim's total charge: both service lines added together."""
    return (claim.charge_1 or Decimal(0)) + (claim.charge_2 or Decimal(0))


def bucket(claims):
    """How many claims, and their total charge."""
    return {"count": len(claims), "amount": sum((billed(claim) for claim in claims), Decimal(0))}


def percent(part, whole):
    return round(100 * part / whole) if whole else None


def was_denied(claim):
    """A claim keeps the Denied arrival status and its denial code even after it is fixed and paid."""
    return claim.status == ClaimStatus.DENIED


def claim_results(organization):
    """Everything the Claim results section shows, for one organization only."""
    claims = list(
        Claim.objects.filter(organization=organization).only(
            "status", "work_status", "charge_1", "charge_2", "denial_code", "denial_reason", "payer_name", "date_of_service"
        )
    )
    denied = [claim for claim in claims if was_denied(claim)]
    recovered = [claim for claim in denied if claim.work_status == WorkStatus.PAID]
    closed = [claim for claim in denied if claim.work_status == WorkStatus.CLOSED]
    outstanding = [claim for claim in denied if claim.work_status not in (WorkStatus.PAID, WorkStatus.CLOSED)]
    paid_first_time = [claim for claim in claims if claim.work_status == WorkStatus.PAID and not was_denied(claim)]
    answered = len(paid_first_time) + len(denied)

    limits = filing_limits()
    closing_soon, expired = [], []
    for claim in claims:
        if claim.work_status in DONE_STATUSES:
            continue
        days = days_left_to_file(claim, limits)
        if days is None:
            continue
        if days < 0:
            expired.append(claim)
        elif days < CLOSING_SOON_DAYS:
            closing_soon.append(claim)

    by_code = {}
    for claim in denied:
        by_code.setdefault(claim.denial_code or "No code", []).append(claim)
    reasons = [
        {
            "code": code,
            "reason": group[0].denial_reason,
            **bucket(group),
            "recovered": bucket([claim for claim in group if claim.work_status == WorkStatus.PAID])["amount"],
        }
        for code, group in by_code.items()
    ]
    reasons.sort(key=lambda row: (-row["amount"], row["code"]))
    largest = reasons[0]["amount"] if reasons else 0
    for row in reasons:
        row["share"] = percent(row["amount"], largest) or 0

    return {
        "answered": answered,
        "paid_first_time": len(paid_first_time),
        "first_pass_rate": percent(len(paid_first_time), answered),
        "denied": bucket(denied),
        "recovered": bucket(recovered),
        "outstanding": bucket(outstanding),
        "closed": bucket(closed),
        "recovery_rate": percent(bucket(recovered)["amount"], bucket(denied)["amount"]),
        "closing_soon": bucket(closing_soon),
        "expired": bucket(expired),
        "closing_soon_days": CLOSING_SOON_DAYS,
        "reasons": reasons,
    }
