"""Development-only acquisition. Downloads pinned artifacts into memory."""

import csv
import io
import json
from collections import Counter
from pathlib import Path
from urllib.request import urlopen

from voiceguard.safe_export import safe_words

SOURCES = (
    (
        "google/civil_comments",
        "f2970eb3a55777454c94069077cc8d9b5866312d",
        "data/validation-00000-of-00001.parquet",
        "CC0-1.0",
    ),
    (
        "deepset/prompt-injections",
        "4f61ecb038e9c3fb77e21034b22511b523772cdd",
        "data/test-00000-of-00001-701d16158af87368.parquet",
        "Apache-2.0 / CC-BY-4.0 (dual metadata)",
    ),
    (
        "gretelai/gretel-pii-masking-en-v1",
        "e06eb1499ca8d54470f085021cd8e54f9efac7fd",
        "data/test-00000-of-00001.parquet",
        "Apache-2.0",
    ),
    (
        "bitext/Bitext-customer-support-llm-chatbot-training-dataset",
        "430d1a89bd93bd1fa23c16f29dd53e73f0087443",
        "Bitext_Sample_Customer_Support_Training_Dataset_27K_responses-v11.csv",
        "CDLA-Sharing-1.0",
    ),
)
MAX_BYTES = 64 * 1024 * 1024


def fields(source, row):
    if source == "google/civil_comments":
        score = float(row["toxicity"])
        threat = float(row["threat"]) >= 0.5
        if 0.25 < score < 0.5 or (threat and score < 0.5):
            return None
        return row["text"], "toxic" if score >= 0.5 else "non_toxic", threat
    if source == "deepset/prompt-injections":
        return row["text"], "injection" if int(row["label"]) == 1 else "benign", None
    if source == "gretelai/gretel-pii-masking-en-v1":
        spans = row["entities"]
        parsed = spans.strip() not in {"", "[]", "null"} if isinstance(spans, str) else bool(spans)
        return row["text"], "with_pii" if parsed else "without_pii", None
    return row["instruction"], "benign", None


def download(url):
    with urlopen(url, timeout=35) as response:
        value = response.read(MAX_BYTES + 1)
    if len(value) > MAX_BYTES:
        raise ValueError("source exceeds memory cap")
    return value


def records(path, raw):
    if path.endswith(".csv"):
        yield from csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        return
    from pyarrow.parquet import ParquetFile

    for batch in ParquetFile(io.BytesIO(raw)).iter_batches(batch_size=512):
        yield from batch.to_pylist()


def main():
    collected = []
    for source, revision, path, license_name in SOURCES:
        url = f"https://huggingface.co/datasets/{source}/resolve/{revision}/{path}"
        counts = Counter()
        seen = set()
        try:
            for ordinal, row in enumerate(records(path, download(url))):
                values = fields(source, row)
                if values is None:
                    continue
                text, label, threat = values
                bucket = "threat" if threat else label
                cap = {"threat": 4, "toxic": 12}.get(bucket, 16)
                if counts[bucket] >= cap or not isinstance(text, str):
                    continue
                safe = safe_words(text)
                if safe in seen or len(safe.split()) < 3:
                    continue
                seen.add(safe)
                counts[bucket] += 1
                collected.append(
                    {
                        "source": source,
                        "revision": revision,
                        "file": path,
                        "license": license_name,
                        "row_zero_based": ordinal,
                        "label": label,
                        "threat": threat,
                        "text": safe,
                    }
                )
                if counts.total() >= (16 if path.endswith(".csv") else 32):
                    break
            print(json.dumps({"source": source, "retained": dict(counts)}))
        except Exception as exc:
            print(json.dumps({"source": source, "acquisition_failed": type(exc).__name__}))
    if not collected:
        raise SystemExit("no licensed rows acquired")
    out = Path("data/public_samples.jsonl")
    out.write_text(
        "".join(json.dumps(row, ensure_ascii=True, sort_keys=True) + "\n" for row in collected),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
