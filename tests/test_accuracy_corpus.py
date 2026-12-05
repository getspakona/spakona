"""Small, source-curated association QA; not a live-provider accuracy claim."""

import json
import tempfile
import unittest
from pathlib import Path

from spakona.core import compare_specs, scan_repository

from helpers import HOSTS, write_providers


FIXTURES = Path(__file__).parent / "fixtures"


def evaluate_corpus():
    pairs = {item["provider"]: (item["before"], item["after"])
             for item in json.loads((FIXTURES / "provider-pairs.json").read_text())["cases"]}
    pairs["stripe"] = (
        json.loads((FIXTURES / "stripe-clover-excerpt.json").read_text()),
        json.loads((FIXTURES / "stripe-dahlia-excerpt.json").read_text()),
    )
    cases = json.loads((FIXTURES / "accuracy-cases.json").read_text())["cases"]
    counts = {"tp": 0, "tn": 0, "fp": 0, "fn": 0}
    mismatches = []
    by_provider = {}
    with tempfile.TemporaryDirectory() as directory:
        write_providers(Path(directory), *HOSTS)
        source = Path(directory) / "app.ts"
        for case in cases:
            source.write_text(case["code"])
            inventory = scan_repository(Path(directory))
            before, after = pairs[case["provider"]]
            # Excerpts are distinct from the full, hash-verified provider documents.
            # Synthetic hashes ensure version-specific rules cannot be credited here.
            report = compare_specs(before, after, inventory, "excerpt-before", "excerpt-after")
            observed = {f'{finding["rule"]}|{finding["path"]}': finding
                        for finding in report["findings"]}
            labels = {key: True for key in case["expected_matched"]}
            labels.update({key: False for key in case["expected_unmatched"]})
            if set(observed) != set(labels):
                mismatches.append({"case": case["id"], "expected_keys": sorted(labels), "observed_keys": sorted(observed)})
                continue
            if "expected_coverage" in case and inventory["coverage"] != case["expected_coverage"]:
                mismatches.append({"case": case["id"], "expected_coverage": case["expected_coverage"], "observed_coverage": inventory["coverage"]})
            provider_counts = by_provider.setdefault(case["provider"], {"tp": 0, "tn": 0, "fp": 0, "fn": 0})
            if not labels:
                counts["tn"] += 1
                provider_counts["tn"] += 1
            for key, expected in labels.items():
                found = observed[key]
                actual = bool(found["references"]) and not found["applicability"].startswith("not_applicable")
                bucket = "tp" if actual and expected else "fp" if actual else "fn" if expected else "tn"
                counts[bucket] += 1
                provider_counts[bucket] += 1
    return {"cases": len(cases), "labels": sum(counts.values()), "confusion": counts,
            "precision": counts["tp"] / (counts["tp"] + counts["fp"]) if counts["tp"] + counts["fp"] else None,
            "recall": counts["tp"] / (counts["tp"] + counts["fn"]) if counts["tp"] + counts["fn"] else None,
            "by_provider": by_provider, "mismatches": mismatches}


class AccuracyCorpusTest(unittest.TestCase):
    def test_curated_source_labels(self):
        result = evaluate_corpus()
        self.assertFalse(result["mismatches"], result["mismatches"])
        self.assertEqual(result["confusion"]["fp"], 0, result)
        self.assertEqual(result["confusion"]["fn"], 0, result)


if __name__ == "__main__":
    print(json.dumps(evaluate_corpus(), indent=2))
