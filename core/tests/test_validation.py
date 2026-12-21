import json
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase
from django.urls import reverse

from core import benchmark
from core.claims import claim_from_row
from core.models import Claim, WorkStatus
from core.tests.base import SeededTestCase
from core.tests.test_ai_client import READY, reply
from core.validation import has_earlier_duplicate, validate


class ValidationTests(SimpleTestCase):
    def test_missing_and_format(self):
        claim = claim_from_row(next(benchmark.cases())["row"])
        claim.patient_first = " "
        claim.cpt_1 = ""
        claim.billing_npi = "12345ABCDE"
        claim.charge_2 = -1
        claim.units_2 = 0
        issues = validate(claim, today=benchmark.TODAY, limit=None, duplicate=False)
        self.assertEqual({x["field"] for x in issues},
                         {"patient_first", "cpt_1", "billing_npi", "charge_2", "units_2"})

    def test_independent_keys_and_boundaries(self):
        ids = set()
        for case in benchmark.cases():
            claim = claim_from_row(case["row"])
            ids.add(claim.claim_id)
            prior = claim_from_row(case["previous"])
            fields = benchmark.rule_fields(claim, prior, case["limit"])
            self.assertEqual(fields, set() if case["scenario"] == "note" else set(case["expected"]))
            payload = json.dumps(benchmark.blocks(claim, prior, case["limit"]))
            self.assertNotIn("expected", payload)
            self.assertNotIn("scenario", payload)
        self.assertEqual(len(ids), 500)

    def test_offline(self):
        output = StringIO()
        with patch("core.ai.ask") as ask:
            call_command("benchmark_claims", stdout=output)
            ask.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertEqual(result["rules"]["fn"], 50)
        self.assertEqual(result["rules"]["tp"], 450)
        self.assertEqual(result["rules"]["fp"], 0)
        self.assertEqual(result["api_cost_usd"], 0)

    @patch.dict("os.environ", OPENROUTER_API_KEY="mock")
    @patch("core.ai.httpx.post")
    def test_paired_comparison_counts_retries_once(self, post):
        def response(data):
            item = reply(data)
            item.json.return_value["usage"]["cost"] = .01
            return item
        post.side_effect = [response("invalid")] + [response(READY) for _ in range(10)]
        output = StringIO()
        call_command("benchmark_claims", live=True, limit=10, stdout=output)
        result = json.loads(output.getvalue())
        self.assertEqual(result["responses"], 11)
        self.assertAlmostEqual(result["api_cost_usd"], .11)
        self.assertEqual(result["ai_only"]["recall"], 0)
        self.assertEqual(result["hybrid"]["recall"], .9)

    def test_false_positives(self):
        score = benchmark.metrics([({"a"}, {"a", "b"}, 1), ({"b"}, set(), 2)])
        self.assertEqual((score["precision"], score["recall"]), (.5, .5))


class WorkspaceValidationTests(SeededTestCase):
    def test_duplicate_scope(self):
        claim = Claim.objects.get(claim_id="CLM-1029")
        self.assertTrue(has_earlier_duplicate(claim))
        self.assertFalse(has_earlier_duplicate(Claim.objects.get(claim_id="CLM-1005")))
        claim.organization = self.summit
        self.assertFalse(has_earlier_duplicate(claim))

    @patch("core.ai.ask", side_effect=ValueError)
    def test_offline_duplicate(self, ask):
        claim = Claim.objects.get(claim_id="CLM-1029")
        response = self.client.get(reverse("claim_review", args=[claim.pk]))
        self.assertContains(response, "Possible duplicate")
        self.assertContains(response, "Try again")

    @patch("core.ai.ask", return_value=(READY, {}))
    def test_rule_overrides_ready_message(self, ask):
        claim = Claim.objects.get(claim_id="CLM-1028")
        response = self.client.get(reverse("claim_review", args=[claim.pk]))
        self.assertContains(response, "filing window expired")
        self.assertNotContains(response, "ready to submit")
        claim.refresh_from_db()
        self.assertEqual(claim.work_status, WorkStatus.NEEDS_FIX)
