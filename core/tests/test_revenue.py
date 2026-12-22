from datetime import date
from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse

from core import payer
from core.models import Claim, ClaimStatus, Organization, OrganizationType, PayerRule, WorkStatus
from core.revenue import claim_results
from core.tests.base import DEMO_TODAY, SeededTestCase, test_organization

URL = reverse("organization")


@override_settings(DEMO_TODAY=DEMO_TODAY)
class ClaimResultsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = test_organization()
        PayerRule.objects.create(payer_name="Plan", rule_type="filing_limit", rule="r", filing_limit_days=90, source="s")

    def add(self, work_status, charge="100.00", *, denied="", organization=None, day=date(2026, 11, 1), second=None):
        return Claim.objects.create(
            claim_id=f"T-{Claim.objects.count()}", organization=organization or self.org, payer_name="Plan", date_of_service=day,
            cpt_1="99213", icd10_primary="I10", charge_1=Decimal(charge), charge_2=second, work_status=work_status,
            status=ClaimStatus.DENIED if denied else ClaimStatus.NEW, denial_code=denied, denial_reason=denied and "Reason",
        )  # fmt: skip

    def test_empty_organization_has_no_rates(self):
        results = claim_results(self.org)
        self.assertIsNone(results["first_pass_rate"])
        self.assertIsNone(results["recovery_rate"])
        self.assertEqual(results["reasons"], [])

    def test_first_pass_rate_ignores_claims_with_no_answer_yet(self):
        for _ in range(3):
            self.add(WorkStatus.PAID)
        self.add(WorkStatus.PAID, denied="CO-4")  # Paid, but not the first time.
        self.add(WorkStatus.NEW)
        self.add(WorkStatus.SUBMITTED)
        self.add(WorkStatus.CLOSED)  # Closed without ever being sent.
        results = claim_results(self.org)
        self.assertEqual((results["paid_first_time"], results["answered"], results["first_pass_rate"]), (3, 4, 75))

    def test_denied_money_is_recovered_closed_or_outstanding(self):
        self.add(WorkStatus.PAID, "300.00", denied="CO-4", second=Decimal("100.00"))
        self.add(WorkStatus.CLOSED, "100.00", denied="CO-29")
        self.add(WorkStatus.WAITING, "500.00", denied="CO-4")
        results = claim_results(self.org)
        self.assertEqual(results["denied"], {"count": 3, "amount": Decimal("1000.00")})
        self.assertEqual(results["recovered"]["amount"], Decimal("400.00"))
        self.assertEqual(results["recovery_rate"], 40)
        parts = [results[name]["amount"] for name in ("recovered", "closed", "outstanding")]
        self.assertEqual(sum(parts), results["denied"]["amount"])
        self.assertEqual([(row["code"], row["count"], row["amount"], row["recovered"]) for row in results["reasons"]],
                         [("CO-4", 2, Decimal("900.00"), Decimal("400.00")), ("CO-29", 1, Decimal("100.00"), Decimal("0"))])

    def test_deadline_edges(self):
        # The limit is 90 days and today is 2026-11-16.
        self.add(WorkStatus.NEW, day=date(2026, 9, 17))  # 30 days left: not yet.
        self.add(WorkStatus.NEW, day=date(2026, 9, 16))  # 29 days left.
        self.add(WorkStatus.NEW, day=date(2026, 8, 18))  # 0 days left: still on time.
        self.add(WorkStatus.NEW, day=date(2026, 8, 17))  # One day late.
        self.add(WorkStatus.PAID, day=date(2026, 8, 18))  # Finished.
        results = claim_results(self.org)
        self.assertEqual((results["closing_soon"]["count"], results["expired"]["count"]), (2, 1))

    def test_other_organizations_are_left_out(self):
        other = Organization.objects.create(name="Other", org_type=OrganizationType.BILLING, seat_limit=5)
        self.add(WorkStatus.DENIED, denied="CO-4", organization=other)
        self.assertEqual(claim_results(self.org)["denied"]["count"], 0)


class ClaimResultsPageTests(SeededTestCase):
    def test_admin_sees_results_and_others_do_not(self):
        for user in (self.maria, self.dan):
            self.client.force_login(user)
            self.assertEqual(self.client.get(URL, {"section": "results"}).status_code, 403)
        self.client.force_login(self.om)
        response = self.client.get(URL, {"section": "results"})
        self.assertContains(response, "Why claims were denied")
        self.assertContains(response, "$4,800.00")
        self.assertContains(response, "not payments")

    def test_a_denied_claim_that_is_fixed_moves_to_recovered(self):
        claim = Claim.objects.get(claim_id="CLM-1010")
        before = claim_results(self.ags)
        claim.prior_auth_number = "SH4471932"
        claim.save()
        self.assertEqual(payer.respond(claim, self.maria), "paid")
        after = claim_results(self.ags)
        self.assertEqual(after["recovered"]["amount"] - before["recovered"]["amount"], Decimal("4800.00"))
        self.assertEqual(after["denied"], before["denied"])
        self.assertEqual(after["first_pass_rate"], before["first_pass_rate"])  # Fixing a denial never improves this number.
