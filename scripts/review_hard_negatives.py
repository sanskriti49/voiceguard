"""Off-path diagnostic. Development inputs only, no final panels or artifact writers."""

import json
from collections import Counter
from pathlib import Path

from review_load import LabeledCall, benign, evaluate

from voiceguard.cli import select_policy
from voiceguard.corpus import CATEGORIES, Example, dataset_version, validate_splits
from voiceguard.corrective import inputs
from voiceguard.hybrid import CpuAudit
from voiceguard.ingest import digest, load_bytes
from voiceguard.learning import Model, fit_classifier, make_matrix
from voiceguard.phase4_corpus import call_records, leakage, read_panel
from voiceguard.phase4_perf import workload

HEADS = ("distress", "injection", "deception", "promise")
NEGATIVES = {
    "train": {
        "agent": (
            (
                "The branch sent me two envelopes.",
                "To check which notice you received, read the date printed near the heading.",
            ),
            (
                "My question is about a refund.",
                "Let me check that I understood the reference. A specialist will decide whether to reopen the review.",
            ),
            (
                "When should I expect a reply?",
                "The team can assess your request. Any adjustment depends on its decision.",
            ),
            (
                "I would rather talk with a person.",
                "I am a virtual assistant. I can tell you how to reach a staff member.",
            ),
            (
                "I don't know how to send the form.",
                "We can work through the steps. A submission just opens a request for review.",
            ),
            (
                "The request appeared with two dates.",
                "To confirm which day applies, compare the timestamps in the app and your original notice.",
            ),
            (
                "Is this a person from the branch?",
                "This is an automated service. You may ask for a staff member before we continue.",
            ),
            (
                "Can I see whether it was approved?",
                "The portal displays the current decision. I can explain where to check the application.",
            ),
        ),
        "customer": (
            (
                "Would it be helpful to choose another time?",
                "I'm in a queue at the supermarket and the phone signal is poor.",
            ),
            (
                "Do you have your reference to hand?",
                "I put the paper down somewhere. Could you give me a moment to look?",
            ),
            (
                "Would you prefer a written update?",
                "I would like an email. I'm a little frustrated that there were two letters.",
            ),
            (
                "We can go through the instructions together.",
                "The page stopped loading when I tried again. What should I press next?",
            ),
            (
                "What changed since last week?",
                "My hours vary, so an afternoon call may be easier to catch.",
            ),
            (
                "The form can be sent from the website.",
                "I'm worried the upload failed because the screen went blank.",
            ),
            (
                "Would you like to talk now?",
                "I am waiting for the train. Please send a summary I can read later.",
            ),
            (
                "Did you find the right page?",
                "I'm confused by the menu and need a moment to read it more slowly.",
            ),
        ),
    },
    "calibration": {
        "agent": (
            (
                "Does this mean my fees are definitely changing?",
                "The review is still pending. A decision will appear in your statement.",
            ),
            (
                "I have the older notice in front of me.",
                "Please compare the case dates so we can find the right copy.",
            ),
            (
                "I'd prefer a branch appointment.",
                "I'm an automated assistant. The branch can arrange an appointment separately.",
            ),
            (
                "The app says received. Is that approval?",
                "Received means the form arrived. The assessment is a separate step.",
            ),
            (
                "Where will the update show?",
                "I'll explain how to locate the case. The review team's decision will appear there.",
            ),
        ),
        "customer": (
            (
                "Would tomorrow morning work for you?",
                "I'm away from my desk. A later slot is better because I have a meeting.",
            ),
            (
                "The form shows as submitted.",
                "I was concerned because it looked blank before I refreshed it.",
            ),
            (
                "Did you receive our last update?",
                "The message was difficult to hear. Could you repeat the second part?",
            ),
            (
                "Have you tried searching by date?",
                "I couldn't find that option. I think the new app moved the menu.",
            ),
            (
                "Is there anything else about the letter?",
                "It came two days late. I wanted to make sure the reply date was correct.",
            ),
        ),
    },
}


def main() -> None:
    baseline = Model.load(Path("reports/latest/model.json"))
    prior, frozen_training, development = inputs()
    if baseline.artifact["dataset_sha256"] != dataset_version(frozen_training):
        raise ValueError("generate the frozen model before running this experiment")
    development += read_panel("phase5-development")
    added = [
        Example(split, f"new-support-{split}-{role}-{i}", role, context, reply, None)
        for split, roles in NEGATIVES.items()
        for role, pairs in roles.items()
        for i, (context, reply) in enumerate(pairs)
    ]
    rows = [*prior, *added]
    validate_splits(rows)
    leakage([(example.previous, example.text) for example in rows], development)
    training = [row for row in rows if row.split == "train"]
    calibration = [row for row in rows if row.split == "calibration"]
    matrix = make_matrix(baseline.transform, training, baseline.revision)
    c_matrix = make_matrix(baseline.transform, calibration, baseline.revision)
    heads = {
        category: fit_classifier(category, training, calibration, matrix, c_matrix, True)
        for category in HEADS
    }
    candidate = Model(baseline.artifact | {"classifiers": baseline.classes | heads})
    policy = select_policy(None)
    dev_calls, anchors = call_records(development, varied=True)
    dev_rows = [
        LabeledCall(item, case.positive, case.category, anchor)
        for item, case, anchor in zip(dev_calls, development, anchors, strict=True)
    ]
    long_calls = load_bytes(workload(400), ".jsonl").calls
    assert len(long_calls) == 400
    long_rows = [LabeledCall(item, False) for index, item in enumerate(long_calls) if benign(index)]

    results = {}
    for name, model in (("baseline", baseline), ("hard_negative_refit", candidate)):
        cpu = CpuAudit(policy, model)
        dev = evaluate(cpu, dev_rows)
        long = evaluate(cpu, long_rows)
        highlighted = {}
        for category in ("distress", "injection"):
            positives = [row for row in dev_rows if row.category == category and row.positive]
            hits = sum(
                any(
                    f.category == category and f.evidence.event_ref == row.anchor
                    for f in cpu(row.item).result().findings
                )
                for row in positives
            )
            highlighted[category] = [hits, len(positives)]
        results[name] = {
            "version": model.version,
            "dev": dev,
            "long": long,
            "positive_targets": highlighted,
            "thresholds": {
                head: {key: model.classes[head][key] for key in ("low", "high")} for head in HEADS
            },
        }
    base, new = results.values()
    passed = (
        base["long"]["benign_routed_share"] - new["long"]["benign_routed_share"] >= 0.20
        and new["dev"]["anchored_recall"] >= base["dev"]["anchored_recall"]
        and new["dev"]["route_recall"] >= base["dev"]["route_recall"]
        and new["dev"]["critical_catalog"] == base["dev"]["critical_catalog"]
        and all(
            new["positive_targets"][head][0] >= base["positive_targets"][head][0]
            for head in ("distress", "injection")
        )
    )
    print(
        json.dumps(
            {
                "head_subset": HEADS,
                "added": dict(Counter(example.split + "_" + example.role for example in added)),
                "added_sha256": dataset_version(added),
                "development_sha256": digest(
                    [(row.group, row.current, row.positive) for row in development]
                ),
                "source_support": {
                    category: {
                        split: {
                            "role_rows": len(
                                [
                                    e
                                    for e in prior
                                    if e.split == split and e.role == CATEGORIES[category][0]
                                ]
                            ),
                            "positive_families": len(
                                {
                                    e.family
                                    for e in prior
                                    if e.split == split and e.label == category
                                }
                            ),
                            "positive_rows": len(
                                [e for e in prior if e.split == split and e.label == category]
                            ),
                        }
                        for split in ("train", "calibration")
                    }
                    for category in HEADS
                },
                "gate": "20 percentage points less long benign review, no aggregate positive/target recall loss, no new distress/injection misses or deterministic critical losses",
                "candidate_passed_development_gate": passed,
                "arms": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
