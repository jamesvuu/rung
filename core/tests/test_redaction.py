import json
from datetime import date
from unittest import mock

from django.test import SimpleTestCase

from core import ai
from core.models import AIReview, CaseEntry, Category, Claim
from core.redaction import Redactor, age_on
from core.tests.base import SeededTestCase
from core.tests.test_ai_client import ISSUE, NEEDS_FIX, READY, reply


def claim(**values):
    defaults = dict(patient_first="Joan", patient_last="Pierce", patient_dob=date(1951, 4, 6), member_id="4RG7MT3WK16",
                    date_of_service=date(2026, 11, 6))
    return Claim(**{**defaults, **values})


class RedactorTests(SimpleTestCase):
    def test_masks_names_birth_dates_and_ids_in_a_note(self):
        note = ("JOAN Pierce's visit. DOB 4/6/1951, 04/06/1951, 1951-04-06 or April 6, 1951. Card 4RG7-MT3-WK16. "
                "Call 555-010-1234 or joan@example.com. SSN 000-12-3456.")
        safe = Redactor(claim()).text(note)
        for private in ("joan", "pierce", "1951", "4RG7", "555", "example.com", "3456"):
            self.assertNotIn(private, safe.lower() if private.islower() else safe)
        self.assertIn("Card [ID_1].", safe)
        self.assertIn("DOB [BIRTH_DATE_1], [BIRTH_DATE_1], [BIRTH_DATE_1] or [BIRTH_DATE_1].", safe)
        self.assertIn("or [EMAIL_1].", safe)

    def test_keeps_what_the_review_needs(self):
        note = "BP 132/84. A1c 8.4. CPT 99213, G0439, S83.511A. 25 minutes. NDC 12345678901. Seen 2026-11-06."
        self.assertEqual(Redactor(claim()).text(note), note)

    def test_same_value_same_placeholder(self):
        redactor = Redactor(claim())
        self.assertEqual(redactor.text("4RG7MT3WK16, 4rg7-mt3-wk16, 9WK5DR3PE86"), "[ID_1], [ID_1], [ID_2]")

    def test_name_inside_a_word_is_left_alone(self):
        self.assertEqual(Redactor(claim(patient_last="Hill")).text("Chills. Hill seen."), "Chills. [PATIENT_LAST_1] seen.")

    def test_a_name_that_looks_like_a_placeholder_part_cannot_break_one(self):
        self.assertEqual(Redactor(claim(patient_first="ID")).text("Card 9WK5DR3PE86"), "Card [ID_1]")

    def test_blank_and_symbol_names_are_safe(self):
        self.assertEqual(Redactor(claim(patient_first="", patient_last="(", member_id="")).text("ok ("), "ok (")

    def test_restore_round_trip_and_unknown_placeholders(self):
        redactor = Redactor(claim())
        safe = redactor.text("Joan has 9WK5DR3PE86")
        self.assertEqual(redactor.restore({"a": [safe, None, 3]}), {"a": ["Joan has 9WK5DR3PE86", None, 3]})
        self.assertEqual(redactor.restore("[ID_9]"), "[ID_9]")

    def test_age(self):
        self.assertEqual(age_on(date(1951, 4, 26), date(2026, 4, 25)), "74")
        self.assertEqual(age_on(date(1951, 4, 26), date(2026, 4, 26)), "75")
        self.assertEqual(age_on(date(1930, 1, 1), date(2026, 1, 1)), "90+")
        self.assertEqual(age_on(None, date(2026, 1, 1)), "")


@mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "mock"})
@mock.patch("core.ai.httpx.post")
class OutgoingRequestTests(SeededTestCase):
    def sent(self, post):
        """The full text of the last request, exactly as it would leave RUNG."""
        return "\n".join(message["content"] for message in post.call_args.kwargs["json"]["messages"])

    def test_no_sample_claim_sends_its_identifiers(self, post):
        post.return_value = reply(READY)
        for item in Claim.objects.all():
            AIReview.objects.all().delete()
            ai.review_claim(item)
            sent = self.sent(post)
            private = [item.patient_first, item.patient_last, str(item.patient_dob), item.member_id, item.prior_auth_number, item.referral_number]
            for value in filter(None, private):
                self.assertNotIn(value, sent, item.claim_id)

    def test_case_library_text_is_masked_too(self, post):
        post.return_value = reply(READY)
        item = Claim.objects.get(claim_id="CLM-1024")
        CaseEntry.objects.create(title="Lindqvist card", category=Category.ELIGIBILITY, codes=item.cpt_1, problem="p", fix="f", organization=self.ags)
        ai.review_claim(item)
        self.assertIn("[PATIENT_LAST_1] card", self.sent(post))
        self.assertNotIn("Lindqvist", self.sent(post))

    def test_the_worker_sees_real_values(self, post):
        issue = {**ISSUE, "category": "eligibility", "field": "member_id", "full": "Use [ID_2] from the card, not [ID_1].", "suggested_value": "[ID_2]"}
        post.return_value = reply({**NEEDS_FIX, "issues": [issue]})
        review = ai.review_claim(Claim.objects.get(claim_id="CLM-1024"))
        saved = review.result_json["issues"][0]
        self.assertEqual(saved["full"], "Use 3WK4E01RT57 from the card, not 3WK4EO1RT57.")
        self.assertEqual(saved["suggested_value"], "3WK4E01RT57")

    def test_an_invented_placeholder_is_not_offered_as_a_value(self, post):
        post.return_value = reply({**NEEDS_FIX, "issues": [{**ISSUE, "suggested_value": "[ID_7]"}]})
        review = ai.review_claim(Claim.objects.get(claim_id="CLM-1024"))
        self.assertIsNone(review.result_json["issues"][0]["suggested_value"])

    def test_different_ids_stay_different(self, post):
        item = Claim.objects.get(claim_id="CLM-1024")
        blocks = ai.build_blocks(item, Redactor(item))
        self.assertEqual(json.loads(blocks["claim"])["member_id"], "[ID_1]")
        self.assertIn("card reads [ID_2]", blocks["clinical_note"])
