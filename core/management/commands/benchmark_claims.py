import json
import os
from pathlib import Path
from time import perf_counter

import httpx
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core import ai, benchmark
from core.claims import claim_from_row


class Command(BaseCommand):
    help = "Benchmark synthetic demo claims locally, or explicitly opt into paid OpenRouter requests."

    def add_arguments(self, parser):
        parser.add_argument("--live", action="store_true", help="Send synthetic examples to OpenRouter")
        parser.add_argument("--limit", type=int, default=500)
        parser.add_argument("--output", type=Path, help="New JSONL file for cases, keys and predictions")

    def handle(self, *, live, limit, output, **options):
        if not 1 <= limit <= 500:
            raise CommandError("Use --limit between 1 and 500.")
        if live and not os.getenv("OPENROUTER_API_KEY"):
            raise CommandError("Set OPENROUTER_API_KEY for live evaluation.")
        try:
            with (output or Path(os.devnull)).open("x" if output else "w", encoding="utf-8") as stream:
                self.evaluate(live, limit, stream)
        except FileExistsError as exc:
            raise CommandError("Choose a new output path.") from exc

    def evaluate(self, live, limit, stream):
        rules, model, hybrid, usage = [], [], [], []
        for i, case in enumerate(benchmark.cases()):
            if i >= limit:
                break
            claim = claim_from_row(case["row"])
            previous = claim_from_row(case["previous"])
            expected = set(case["expected"])
            start = perf_counter()
            local = benchmark.rule_fields(claim, previous, case["limit"])
            elapsed = (perf_counter() - start) * 1000
            rules.append((expected, local, elapsed))
            case.update(rules=sorted(local), rule_ms=elapsed)
            if live:
                start = perf_counter()
                try:
                    data, _ = ai.ask("review_claim", benchmark.blocks(claim, previous, case["limit"]),
                                     record_usage=usage.append)
                    fields = {issue["field"].strip() for issue in ai.clean_review(data)["issues"]}
                except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
                    raise CommandError(f"Stopped at {claim.claim_id}: {type(exc).__name__}. "
                                       "Partial runs are not scored.") from exc
                ai_ms = (perf_counter() - start) * 1000
                model.append((expected, fields, ai_ms))
                start = perf_counter()
                combined = fields | local
                hybrid.append((expected, combined, ai_ms + elapsed + (perf_counter() - start) * 1000))
                case.update(ai=sorted(fields), hybrid=sorted(combined), ai_ms=ai_ms)
            print(json.dumps(case), file=stream, flush=True)
        report = dict(rules=benchmark.metrics(rules), api_cost_usd=0)
        if live:
            costs = [entry.get("cost") for entry in usage]
            cost = sum(costs) if costs and None not in costs else None
            report.update(model=settings.RUNG_MODEL, ai_only=benchmark.metrics(model),
                          hybrid=benchmark.metrics(hybrid), api_cost_usd=cost, responses=len(usage))
        self.stdout.write(json.dumps(report, indent=2))
