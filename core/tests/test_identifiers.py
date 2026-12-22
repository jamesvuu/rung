from datetime import timedelta

from django.test import SimpleTestCase

from core import benchmark
from core.claims import claim_from_row
from core.identifiers import eight_minute_units, timed_minutes, valid_mbi, valid_npi
from core.models import Claim
from core.tests.base import SeededTestCase
from core.validation import local_issues, validate


class NpiTests(SimpleTestCase):
    def test_check_digit(self):
        self.assertTrue(valid_npi("1234567893"))  # The worked example in the CMS check digit document.
        for wrong_last_digit in "012456789":
            self.assertFalse(valid_npi("123456789" + wrong_last_digit))

    def test_shape(self):
        for value in ("", "123456789", "12345678930", "123456789X", "１２３４５６７８９３"):
            self.assertFalse(valid_npi(value), value)

    def test_every_single_digit_typo_is_caught(self):
        good = "1993012453"
        for place in range(10):
            for digit in "0123456789":
                typo = good[:place] + digit + good[place + 1 :]
                self.assertEqual(valid_npi(typo), typo == good, typo)


class MbiTests(SimpleTestCase):
    def test_format(self):
        for value in ("1EG4TE5MK73", "1EG4-TE5-MK73", "1eg4te5mk73"):
            self.assertTrue(valid_mbi(value), value)
        for value in ("", "3WK4EO1RT57", "0EG4TE5MK73", "1EG4TE5MK7", "1EG4TE5MK733", "SHP448120937"):
            self.assertFalse(valid_mbi(value), value)


class TimedUnitTests(SimpleTestCase):
    def test_eight_minute_rule_edges(self):
        expected = {7: 0, 8: 1, 22: 1, 23: 2, 37: 2, 38: 3, 52: 3, 53: 4}
        self.assertEqual({minutes: eight_minute_units(minutes) for minutes in expected}, expected)

    def test_minutes_are_read_only_when_there_is_one_number(self):
        self.assertEqual(timed_minutes("Manual therapy, 25 minutes total."), 25)
        self.assertIsNone(timed_minutes("Exercise 15 minutes, manual therapy 10 minutes."))
        self.assertIsNone(timed_minutes("Manual therapy."))
        self.assertIsNone(timed_minutes(None))


class RuleTests(SimpleTestCase):
    def rules(self, **changes):
        claim = claim_from_row({**next(benchmark.cases())["row"], **changes})
        return {issue["rule"] for issue in validate(claim, today=benchmark.TODAY, limit=None, duplicate=False)}

    def test_medicare_id_applies_to_original_medicare_only(self):
        self.assertEqual(self.rules(payer_name="Medicare Part B", member_id="3WK4EO1RT57"), {"mbi"})
        self.assertEqual(self.rules(payer_name="Medicare Part B", member_id="3WK4E01RT57"), set())
        self.assertEqual(self.rules(payer_name="Medicare Advantage Plan", member_id="ABC123"), set())

    def test_future_date_of_service(self):
        self.assertEqual(self.rules(date_of_service=str(benchmark.TODAY + timedelta(days=1))), {"future"})
        self.assertEqual(self.rules(date_of_service=str(benchmark.TODAY)), set())

    def test_timed_units(self):
        therapy = {"payer_name": "Medicare Part B", "member_id": "4RG7MT3WK16", "cpt_1": "97140", "clinical_note": "25 minutes."}
        self.assertEqual(self.rules(**therapy, units_1="3"), {"timed_units"})
        self.assertEqual(self.rules(**therapy, units_1="2"), set())
        self.assertEqual(self.rules(**therapy, units_1="3", cpt_2="97110", units_2="1"), set())
        self.assertEqual(self.rules(**{**therapy, "payer_name": "Other"}, units_1="3"), set())


class SampleClaimTests(SeededTestCase):
    def test_new_rules_flag_only_the_two_sample_claims_with_those_errors(self):
        found = {
            (claim.claim_id, issue["rule"], issue["field"])
            for claim in Claim.objects.filter(assigned_to__username__in=["flora", "kaua"])
            for issue in local_issues(claim)
            if issue["rule"] in ("format", "mbi", "future", "timed_units")
        }
        self.assertEqual(found, {("CLM-1024", "mbi", "member_id"), ("CLM-1030", "timed_units", "units_1")})
