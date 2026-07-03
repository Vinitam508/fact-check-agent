from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Any

from composer import compose
from dataset.generate_dataset import (
    SEED,
    expand_customers,
    expand_merchants,
    expand_triggers,
    load_seeds,
)


ROOT = Path(__file__).resolve().parent
DATASET_DIR = ROOT / "dataset"
DEFAULT_OUTPUT = ROOT / "submission.jsonl"
SUBMISSION_FIELDS = {
    "test_id",
    "body",
    "cta",
    "send_as",
    "suppression_key",
    "rationale",
}


def canonical_pairs(triggers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mirror dataset.generate_dataset.write_test_pairs without filesystem I/O."""
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for trigger in triggers:
        by_kind.setdefault(trigger["kind"], []).append(trigger)

    pairs: list[dict[str, Any]] = []
    for kind in sorted(by_kind):
        for trigger in by_kind[kind][:2]:
            pairs.append(
                {
                    "test_id": f"T{len(pairs) + 1:02d}",
                    "trigger_id": trigger["id"],
                    "merchant_id": trigger["merchant_id"],
                    "customer_id": trigger.get("customer_id"),
                }
            )
            if len(pairs) == 30:
                return pairs
    return pairs


def build_submission() -> list[dict[str, Any]]:
    categories, merchant_seeds, customer_seeds, trigger_seeds = load_seeds(
        DATASET_DIR
    )
    randomizer = random.Random(SEED)
    merchants = expand_merchants(merchant_seeds, randomizer)
    customers = expand_customers(customer_seeds, merchants, randomizer)
    triggers = expand_triggers(trigger_seeds, merchants, customers, randomizer)

    merchant_map = {merchant["merchant_id"]: merchant for merchant in merchants}
    customer_map = {customer["customer_id"]: customer for customer in customers}
    trigger_map = {trigger["id"]: trigger for trigger in triggers}

    submission: list[dict[str, Any]] = []
    for pair in canonical_pairs(triggers):
        trigger = trigger_map[pair["trigger_id"]]
        merchant = merchant_map[pair["merchant_id"]]
        customer = customer_map.get(pair["customer_id"])
        category = categories[merchant["category_slug"]]
        composed = compose(category, merchant, trigger, customer)
        row = {
            "test_id": pair["test_id"],
            "body": composed["body"],
            "cta": composed["cta"],
            "send_as": composed["send_as"],
            "suppression_key": composed["suppression_key"],
            "rationale": composed["rationale"],
        }
        if set(row) != SUBMISSION_FIELDS:
            raise RuntimeError(f"invalid submission fields for {pair['test_id']}")
        submission.append(row)

    if len(submission) != 30:
        raise RuntimeError(f"expected 30 submission rows, got {len(submission)}")
    return submission


def render_submission() -> str:
    rows = build_submission()
    return "".join(
        json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
        for row in rows
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate the deterministic 30-row challenge submission."
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if the existing output differs from regenerated content.",
    )
    args = parser.parse_args()

    rendered = render_submission()
    output = args.output.resolve()
    if args.check:
        if not output.exists() or output.read_text(encoding="utf-8") != rendered:
            print(f"Submission is stale: {output}")
            return 1
        print(f"Submission is current: {output}")
        return 0

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"Wrote 30 rows to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

