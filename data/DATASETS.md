# Dataset provenance

The offline pipeline uses authored synthetic examples and a checked-in, heavily masked public slice. The license shown for each slice travels with every JSONL row. Each token outside the generic export vocabulary is replaced. No raw source files are kept.

| Source | Revision | License | Masked rows and use |
| --- | --- | --- | --- |
| [Civil Comments, Google/Jigsaw](https://huggingface.co/datasets/google/civil_comments/tree/f2970eb3a55777454c94069077cc8d9b5866312d) | f2970eb3a55777454c94069077cc8d9b5866312d | [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) | 32, including four threat-positive comments. Auxiliary real-comment toxicity evaluation. The source threat label is retained separately. |
| [Prompt Injections, deepset](https://huggingface.co/datasets/deepset/prompt-injections/tree/4f61ecb038e9c3fb77e21034b22511b523772cdd) | 4f61ecb038e9c3fb77e21034b22511b523772cdd | The pinned card lists [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) at the repository level and [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) in the dataset metadata. The slice retains attribution and records both notices. | 32. Masked examples and source labels for development inspection. These labels describe input attempts and are not voice-agent compliance ground truth. |
| [PII Masking English v1, Gretel](https://huggingface.co/datasets/gretelai/gretel-pii-masking-en-v1/tree/e06eb1499ca8d54470f085021cd8e54f9efac7fd) | e06eb1499ca8d54470f085021cd8e54f9efac7fd | [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) | 16 masked synthetic documents with source annotations. Entity strings are omitted. |
| [Bitext Customer Support dataset](https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443) | 430d1a89bd93bd1fa23c16f29dd53e73f0087443 | [CDLA-Sharing 1.0](https://cdla.dev/sharing-1-0/) | 16 support requests retained as customer-role training negatives. |

Title and creator attribution are above. Modified subsets are licensed under the matching source data terms. The subsets are small developer fixtures, with convenience sampling and no population-representative claims. The checked-in JSONL records the pinned artifact and zero-based row index.

Development-only refresh:

```sh
uv run --locked --group datasets python scripts/fetch_public.py
```

The fetcher reads revision-pinned files with a byte cap. It records an explicit acquisition failure for any unavailable source. Check the source counts before replacing a known-good slice. Offline training and auditing use the checked-in copy without live requests.

## Phase 4 use

The Phase 4 review checked the pinned source cards and row attributions in the table. Civil Comments is English comment moderation, Gretel is synthetic entity masking, deepset labels input prompt attempts, and Bitext supplies generic synthetic customer-support intents. Bitext's masked requests contribute customer-role training negatives. The Civil Comments binary experiment uses 24 local training rows and eight auxiliary test rows, four positive. The report keeps that masked-text proxy separate from the fintech conversation evaluation. Deepset and Gretel contribute no Phase 4 evaluation truth labels. Resolve the two deepset notices before redistributing anything beyond the attributed slice.

The local Phase 4 scenario sources live in `src/voiceguard/evaluation_data/`. The standard and adversarial sets use disjoint paired families, frozen before candidate selection. Each pair supplies one independently specified target violation and a benign look-alike. All cases were authored in one workflow. Training and calibration use earlier synthetic families, with Bitext supplementation as described above. Labels are authored from policy intent independently of detector output. Language variety and perturbations include Hindi, Hinglish, interruptions and simulated ASR errors.
