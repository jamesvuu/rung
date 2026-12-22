"""Reproducible field-detection benchmark. No application database access."""
import json
import math
import random
from datetime import date, timedelta
from statistics import mean

from .ai import claim_block
from .redaction import Redactor
from .validation import duplicate_key, validate

TODAY = date(2026, 11, 16)
SCENARIOS = {
    "clean": (),
    "boundary": (),
    "late": ("date_of_service",),
    "duplicate": ("cpt_1",),
    "missing": ("member_id",),
    "format": ("rendering_npi",),
    "charge": ("charge_1",),
    "units": ("units_1",),
    "note": ("units_1",),
    "mixed": ("member_id", "date_of_service", "cpt_1"),
}


def cases():
    rng = random.Random(2026)
    ids = rng.sample(range(10000, 99999), 500)
    for index, i in enumerate(ids):
        scenario = list(SCENARIOS)[index % len(SCENARIOS)]
        limit = rng.choice([90, 120, 180, 365])
        days = rng.randint(1, limit - 1)
        if scenario == "boundary":
            days = limit
        if scenario in ("late", "mixed"):
            days = limit + rng.choice([1, 2, 15, 34])
        service = TODAY - timedelta(days=days)
        row = dict(claim_id=f"SYN-{i:04}", patient_first="Demo", patient_last=f"Person{i}",
                   patient_dob=f"{rng.randint(1950, 2000)}-06-12", patient_sex="F",
                   payer_name=f"Fictional Plan {limit}", payer_type="Commercial",
                   member_id=f"DEMO{i:06}", rendering_npi="1234567893", billing_npi="1234567893",
                   date_of_service=str(service), rendering_provider="Demo Provider", place_of_service="11",
                   eligibility_note="Active", cpt_1="99213", units_1="1", charge_1=str(rng.randint(50, 250)),
                   icd10_primary="I10", clinical_note="Established patient. Hypertension follow-up. "
                   "One office visit, 20 minutes. Continue current medication.")
        if scenario in ("missing", "mixed"):
            row["member_id"] = ""
        if scenario == "format":
            row["rendering_npi"] = rng.choice(["123456789", "123456789X", "1243567893"])  # The last has two digits swapped.
        if scenario == "charge":
            row["charge_1"] = rng.choice(["0", "-1"])
        if scenario == "units":
            row["units_1"] = "0"
        if scenario == "note":
            row["units_1"] = "2"
        previous = dict(row, claim_id=f"OLD-{i}", date_of_service=str(service - timedelta(days=1)))
        if scenario in ("duplicate", "mixed"):
            previous["date_of_service"] = str(service)
        elif i % 3 == 0:
            previous.update(date_of_service=str(service), cpt_1="99214")
        yield dict(row=row, limit=limit, previous=previous, scenario=scenario,
                   expected=list(SCENARIOS[scenario]))


def rule_fields(claim, previous, limit):
    key = duplicate_key(claim)
    duplicate = key is not None and key == duplicate_key(previous)
    issues = validate(claim, today=TODAY, limit=limit, duplicate=duplicate)
    return {issue["field"] for issue in issues}


def blocks(claim, previous, limit):
    """Only visible fields and prior service context cross the model boundary."""
    history = dict(claim_id=previous.claim_id, date_of_service=str(previous.date_of_service),
                   cpt_codes=[previous.cpt_1], status="Paid")
    redactor = Redactor(claim)  # Masked the same way as a real review.
    return dict(today=str(TODAY), claim=json.dumps(redactor.claim_block(claim_block(claim))),
                clinical_note=redactor.text(claim.clinical_note), patient_claims=json.dumps([history]),
                similar_cases="none", payer_rules=(
                    f"Demo policy: file within {limit} days inclusive. Flag late filing on date_of_service, "
                    "same-day duplicate procedures on cpt_1, missing member ID on member_id. "
                    "Provider identifiers must have ten digits and a valid check digit. Units and charges must be positive. "
                    "Units must match the visit count documented in the note. "
                    "Return one exact field per issue."))


def metrics(rows):
    tp = fp = fn = 0
    times = []
    for expected, predicted, ms in rows:
        tp += len(expected & predicted)
        fp += len(predicted - expected)
        fn += len(expected - predicted)
        times.append(ms)
    return dict(claims=len(rows), tp=tp, fp=fp, fn=fn,
                precision=tp / (tp + fp) if tp + fp else None,
                recall=tp / (tp + fn) if tp + fn else None,
                mean_ms=round(mean(times), 5), p95_ms=round(sorted(times)[math.ceil(.95 * len(times)) - 1], 5))
