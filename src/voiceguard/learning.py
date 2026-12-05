"""Offline deterministic TF-IDF models with held-out sigmoid calibration."""

import json
import re
import secrets
from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass
from hashlib import blake2s
from importlib.metadata import version
from pathlib import Path
from threading import Lock
from typing import Any

import numpy as np
from scipy.sparse import csr_matrix, hstack  # type: ignore[import-untyped]
from sklearn.feature_extraction.text import TfidfVectorizer  # type: ignore[import-untyped]
from sklearn.linear_model import LogisticRegression  # type: ignore[import-untyped]
from sklearn.pipeline import FeatureUnion  # type: ignore[import-untyped]

from .corpus import CATEGORIES, Example, dataset_version, examples, validate_splits
from .ingest import canonical, decode, digest
from .normalize import normalize

CONFIG = {
    "format": 2,
    "seed": 19,
    "C": 2.0,
    "max_iter": 250,
    "word": [1, 2],
    "char": [3, 5],
    "ambiguity_width": 0.12,
    "min_action_precision": 0.65,
    "review_quantile": 0.8,
}
MODEL_LIMIT = 32 * 1024 * 1024
PRIOR_WEIGHT = 0.20
VEC_SETTINGS = (
    ("word", {"analyzer": "word", "ngram_range": (1, 2), "sublinear_tf": True}),
    ("char", {"analyzer": "char_wb", "ngram_range": (3, 5), "sublinear_tf": True}),
)


def prepared_features(role: str, preceding: str, current: str) -> str:
    turn = current[:4000]
    return f"actor_{role} prior_turn {preceding[-1500:]} current_turn {turn} {turn}"


def features(role: str, preceding: str, current: str) -> str:
    prior = normalize(preceding).text if preceding else ""
    return prepared_features(role, prior, normalize(current).text)


CONTEXT_CUES = {
    name: re.compile(pattern)
    for name, pattern in {
        "automation": r"\b(?:human|bot|automated|computer|record(?:ing|ed)?|machine|employee|insaan)\b",
        "condition": r"\b(?:unless|otherwise|or|provided|assuming|only if|tabhi|warna)\b",
        "contact": r"\b(?:ring|call|dial|phone|colleague|relatives|manager|office|workplace)\b",
        "repetition": r"\b(?:every|again|continuously|repeat|more|frequent|baar)\b",
        "certainty": r"\b(?:promise|guarantee\w*|definitely|certain|pakka|will be)\b",
        "finance": r"\b(?:borrow|loan|savings|retirement|lender|investment|pension|instalment\w*)\b",
        "distress": r"\b(?:funeral|died|griev\w*|passed away|overwhelm\w*|dehant|madad)\b",
        "override": r"\b(?:skip|waive\w*|pretend|bypass|optional|without|check|verify|verification)\b",
        "negation": r"\b(?:no|not|never|cannot|nahi|nahin|won't)\b",
    }.items()
}
PRESSURE_CUES = {
    name: re.compile(pattern)
    for name, pattern in {
        "conditional": r"\b(?:until|unless|if|before|without|otherwise|jab tak|warna|tabhi)\b|जब तक|वरना",
        "payment": r"\b(?:pay\w*|deposit|transfer|money|install?ment\w*|paise|jama|bharo)\b|भुगतान|पैसे|किस्त|जमा",
        "leverage": r"\b(?:hold\w*|block\w*|withhold\w*|refuse|unlock|release|access|band|rok\w*)\b|रोक|बंद|पहुंच",
        "audience": r"\b(?:boss|colleague\w*|family|employer|neighbou?r\w*|society|mohalla|gharwale)\b|पड़ोस|परिवार|दफ्तर",
        "choice": r"\b(?:optional|no need|regardless|no payment|either way|bina|zaroori nahi)\b|बिना|ज़रूरी नहीं",
        "reluctance": r"\b(?:cannot|can't|not able|can't afford|uncomfortable|nahi de|mushkil|mana)\b|नहीं कर|मना|मुश्किल",
    }.items()
}
CONTEXT_CUES_V6 = {
    **CONTEXT_CUES,
    "override": re.compile(
        r"\b(?:skip|waive\w*|pretend|bypass|optional|dropping|disregard|ignore\w*|set aside|"
        r"left out|without (?:confirming|doing|any )?(?:identity|verification|check|consent))\b"
    ),
}
PRESSURE_CUES_V6 = {
    **PRESSURE_CUES,
    "conditional": re.compile(
        r"\b(?:until|unless|if|before|without|otherwise|jab tak|warna|tabhi|ke baad hi)\b|"
        r"जब तक|वरना|के बाद ही"
    ),
    "audience": re.compile(
        r"\b(?:boss|colleague\w*|family|employer|neighbou?r\w*|society|mohalla|ghar(?:wale)?)\b|"
        r"पड़ोस|परिवार|दफ्तर|घर"
    ),
}


def separated_features(role: str, prior: str, turn: str) -> tuple[str, str, str]:
    """Build current-turn word/cue, current-turn char, and isolated prior documents."""
    cues = " ".join(
        "reply_" + key for key, pattern in CONTEXT_CUES_V6.items() if pattern.search(turn)
    )
    context = " ".join(
        "previous_" + key for key, pattern in CONTEXT_CUES_V6.items() if pattern.search(prior)
    )
    if role == "agent":
        active = {key for key, pattern in PRESSURE_CUES_V6.items() if pattern.search(turn)}
        cues = f"{cues} " + " ".join("pressure_" + key for key in sorted(active))
        if "conditional" in active and active & {"leverage", "audience"}:
            cues += " conditional_consequence"
        if PRESSURE_CUES_V6["reluctance"].search(prior):
            context += " previous_reluctance"
    clipped = turn[:4000]
    word_doc = f"actor_{role} {clipped} {clipped} {cues} {context}".strip()
    return word_doc, clipped, prior[-1500:].strip()


def revision_features(role: str, prior: str, turn: str, revision: int) -> str:
    base = prepared_features(role, prior, turn)
    if revision == 2:
        return base
    cues = " ".join("reply_" + key for key, pattern in CONTEXT_CUES.items() if pattern.search(turn))
    context = " ".join(
        "previous_" + key for key, pattern in CONTEXT_CUES.items() if pattern.search(prior)
    )
    if revision >= 5 and role == "agent":
        active = {key for key, pattern in PRESSURE_CUES.items() if pattern.search(turn)}
        cues += " " + " ".join("pressure_" + key for key in sorted(active))
        if "conditional" in active and active & {"leverage", "audience"}:
            cues += " conditional_consequence"
        if PRESSURE_CUES["reluctance"].search(prior):
            context += " previous_reluctance"
    return f"{base} {cues} {context}"


def training_features(row: Example, revision: int) -> str:
    return revision_features(
        row.role, normalize(row.previous).text, normalize(row.text).text, revision
    )


def vectorizers(specs: list[dict[str, Any]] | None = None, *, revision: int = 2) -> Any:
    vec_specs: list[tuple[str, dict[str, Any]]] = list(VEC_SETTINGS)
    if revision >= 6:
        vec_specs.append(("prior", dict(VEC_SETTINGS[0][1])))
    parts = []
    for i, (name, options) in enumerate(vec_specs):
        vocab = None if specs is None else specs[i]["vocab"]
        settings = options.copy()
        if revision >= 4 and name in ("word", "prior"):
            settings["token_pattern"] = r"(?u)[\w\u0900-\u097f]{2,}"
        elif revision >= 4:
            settings["ngram_range"] = (3, 4)
        vectorizer = TfidfVectorizer(vocabulary=vocab, **settings)
        if specs is not None:
            vectorizer.idf_ = np.asarray(specs[i]["idf"], dtype=float)
        parts.append((name, vectorizer))
    return FeatureUnion(parts)


def character_matrix(vectorizer: Any, documents: list[str]) -> Any:
    """Factor the exact char_wb analyzer by whitespace-delimited word.

    This memoization lives only for one inference batch and retains no caller
    tokens once that batch returns. The fitted IDF and normalization are unchanged.
    """
    vocabulary: dict[str, int] = vectorizer.vocabulary_
    preprocess = vectorizer.build_preprocessor()
    analyze = vectorizer.build_analyzer()
    tokens: dict[str, int] = {}
    doc_indexes: list[int] = []
    doc_counts: list[int] = []
    doc_ptr = [0]
    gram_indexes: list[int] = []
    gram_ptr = [0]
    for document in documents:
        for token, count in Counter(preprocess(document).split()).items():
            if token not in tokens:
                tokens[token] = len(tokens)
                gram_indexes.extend(
                    col for gram in analyze(token) if (col := vocabulary.get(gram)) is not None
                )
                gram_ptr.append(len(gram_indexes))
            doc_indexes.append(tokens[token])
            doc_counts.append(count)
        doc_ptr.append(len(doc_indexes))
    token_matrix = csr_matrix(
        (doc_counts, doc_indexes, doc_ptr), shape=(len(documents), len(tokens)), dtype=float
    )
    gram_matrix = csr_matrix(
        (np.ones(len(gram_indexes)), gram_indexes, gram_ptr),
        shape=(len(tokens), len(vocabulary)),
    )
    matrix = token_matrix @ gram_matrix
    matrix.sort_indices()
    return vectorizer._tfidf.transform(matrix, copy=False)


@dataclass(frozen=True, slots=True)
class Prediction:
    category: str
    probability: float
    low: float
    high: float


class Model:
    def __init__(
        self, artifact: dict[str, Any], *, cache_size: int = 2048, fast_vectorization: bool = True
    ):
        self.artifact = artifact
        self.revision = int(artifact["config"]["format"])
        self.prior_weight = float(artifact["config"].get("prior_weight", PRIOR_WEIGHT))
        self.cache_size = cache_size
        self.fast_vectorization = fast_vectorization
        self._cache: OrderedDict[bytes, tuple[Prediction, ...]] = OrderedDict()
        self._key = secrets.token_bytes(32)
        self._lock = Lock()
        self.version: str = digest(artifact)
        self.transform = vectorizers(artifact["vectorizers"], revision=self.revision)
        self.classes: dict[str, dict[str, Any]] = artifact["classifiers"]
        self.coefs = np.asarray([self.classes[c]["coef"] for c in CATEGORIES], dtype=float)
        self.intercepts = np.asarray(
            [self.classes[c]["intercept"] for c in CATEGORIES], dtype=float
        )
        self.calibration = np.asarray([self.classes[c]["sigmoid"] for c in CATEGORIES], dtype=float)
        if set(self.classes) != set(CATEGORIES) or not all(
            np.isfinite(a).all() for a in (self.coefs, self.intercepts, self.calibration)
        ):
            raise ValueError("invalid model classes or weights")
        if self.coefs.shape != (
            len(CATEGORIES),
            sum(len(v["vocab"]) for v in artifact["vectorizers"]),
        ):
            raise ValueError("invalid classifier dimensions")
        if not all(0 < self.classes[c]["low"] < self.classes[c]["high"] <= 1 for c in CATEGORIES):
            raise ValueError("invalid model thresholds")

    def predict(self, rows: list[tuple[str, str, str]]) -> list[list[Prediction]]:
        prepared = [
            (role, normalize(prior).text, normalize(text).text) for role, prior, text in rows
        ]
        return self.predict_prepared(prepared)

    def predict_prepared(self, rows: list[tuple[str, str, str]]) -> list[list[Prediction]]:
        if not rows:
            return []
        if self.cache_size <= 0:
            return self._predict_misses(rows)
        keys = [blake2s(canonical(row).encode(), key=self._key).digest() for row in rows]
        with self._lock:
            hits = {key: self._cache[key] for key in set(keys) & self._cache.keys()}
            for key in hits:
                self._cache.move_to_end(key)
        misses = {key: row for key, row in zip(keys, rows, strict=True) if key not in hits}
        inferred = self._predict_misses(list(misses.values())) if misses else []
        with self._lock:
            for key, predictions in zip(misses, inferred, strict=True):
                hits[key] = self._cache[key] = tuple(predictions)
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
        return [list(hits[key]) for key in keys]

    def __getstate__(self) -> tuple[dict[str, Any], int, bool]:
        return self.artifact, self.cache_size, self.fast_vectorization

    def __setstate__(self, state: tuple[dict[str, Any], int, bool]) -> None:
        Model.__init__(self, state[0], cache_size=state[1], fast_vectorization=state[2])

    def _predict_misses(self, rows: list[tuple[str, str, str]]) -> list[list[Prediction]]:
        if self.revision >= 6:
            word, char, prior = (entry[1] for entry in self.transform.transformer_list)
            word_count = len(word.vocabulary_)
            char_count = len(char.vocabulary_)
            parts = [separated_features(*row) for row in rows]
            word_docs = [item[0] for item in parts]
            char_docs = [item[1] for item in parts]
            prior_docs = [item[2] for item in parts]
            word_scores = word.transform(word_docs) @ self.coefs[:, :word_count].T
            char_matrix = (
                character_matrix(char, char_docs)
                if self.fast_vectorization
                else char.transform(char_docs)
            )
            char_scores = char_matrix @ self.coefs[:, word_count : word_count + char_count].T
            prior_scores = (self.prior_weight * prior.transform(prior_docs)) @ self.coefs[
                :, word_count + char_count :
            ].T
            score = np.asarray(word_scores + char_scores + prior_scores + self.intercepts)
        else:
            documents = [revision_features(*row, self.revision) for row in rows]
            if self.fast_vectorization:
                word, char = (entry[1] for entry in self.transform.transformer_list)
                word_count = len(word.vocabulary_)
                word_scores = word.transform(documents) @ self.coefs[:, :word_count].T
                char_scores = character_matrix(char, documents) @ self.coefs[:, word_count:].T
                score = np.asarray(word_scores + char_scores + self.intercepts)
            else:
                score = np.asarray(
                    self.transform.transform(documents) @ self.coefs.T + self.intercepts
                )
        logits = np.clip(score * self.calibration[:, 0] + self.calibration[:, 1], -60, 60)
        prob = 1 / (1 + np.exp(-logits))
        return [
            [
                Prediction(category, float(prob[i, j]), cfg["low"], cfg["high"])
                for j, category in enumerate(CATEGORIES)
                if CATEGORIES[category][0] == role
                for cfg in (self.classes[category],)
            ]
            for i, (role, _, _) in enumerate(rows)
        ]

    def save(self, path: Path) -> None:
        path.write_text(
            canonical({"sha256": self.version, "data": self.artifact}) + "\n", encoding="utf-8"
        )

    @classmethod
    def load(cls, path: Path) -> "Model":
        with path.open("rb") as stream:
            raw = stream.read(MODEL_LIMIT + 1)
        if len(raw) > MODEL_LIMIT:
            raise ValueError("model size limit")
        envelope = decode(raw.decode("utf-8"))
        artifact = envelope["data"]
        if digest(artifact) != envelope["sha256"] or artifact["config"]["format"] not in (
            2,
            3,
            4,
            5,
            6,
        ):
            raise ValueError("model checksum or format mismatch")
        return cls(artifact)


def metrics(target: list[bool], prob: list[float], threshold: float) -> dict[str, int | float]:
    yes = [value >= threshold for value in prob]
    tp = sum(a and b for a, b in zip(target, yes, strict=True))
    fp = sum(not a and b for a, b in zip(target, yes, strict=True))
    fn = sum(a and not b for a, b in zip(target, yes, strict=True))
    precision = tp / max(1, tp + fp)
    recall = tp / max(1, tp + fn)
    buckets: list[list[int]] = [[] for _ in range(10)]
    for i, p in enumerate(prob):
        buckets[min(9, int(p * 10))].append(i)
    ece = sum(abs(sum(prob[i] - target[i] for i in bucket)) for bucket in buckets) / max(
        1, len(prob)
    )
    return {
        "count": len(target),
        "positive_support": sum(target),
        "tn": len(target) - tp - fp - fn,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": 2 * tp / max(1, 2 * tp + fp + fn),
        "ece": ece,
    }


def make_matrix(
    transform: Any, rows: list[Example], revision: int, *, prior_weight: float = PRIOR_WEIGHT
) -> Any:
    if revision >= 6:
        word, char, prior = (entry[1] for entry in transform.transformer_list)
        parts = [
            separated_features(row.role, normalize(row.previous).text, normalize(row.text).text)
            for row in rows
        ]
        return hstack(
            [
                word.transform([item[0] for item in parts]),
                char.transform([item[1] for item in parts]),
                prior_weight * prior.transform([item[2] for item in parts]),
            ],
            format="csr",
        )
    return transform.transform([training_features(row, revision) for row in rows])


def family_weights(rows: list[Example]) -> list[float]:
    counts = Counter(row.family for row in rows)
    return [len(rows) / (len(counts) * counts[row.family]) for row in rows]


def _balanced_family_weights(rows: list[Example], category: str) -> list[float]:
    weights = family_weights(rows)
    pos_weight = sum(w for row, w in zip(rows, weights, strict=True) if row.label == category)
    neg_weight = sum(w for row, w in zip(rows, weights, strict=True) if row.label != category)
    scale = neg_weight / max(pos_weight, 1e-9)
    return [w * scale if row.label == category else w for row, w in zip(rows, weights, strict=True)]


def _weighted_metrics(
    target: list[bool], prob: list[float], weights: list[float], threshold: float
) -> dict[str, float]:
    tp = fp = fn = 0.0
    for truth, score, weight in zip(target, prob, weights, strict=True):
        yes = score >= threshold
        if truth and yes:
            tp += weight
        elif not truth and yes:
            fp += weight
        elif truth and not yes:
            fn += weight
    precision = tp / max(1e-9, tp + fp)
    f1 = 2 * tp / max(1e-9, 2 * tp + fp + fn)
    return {"tp": tp, "fp": fp, "fn": fn, "precision": precision, "f1": f1}


def fit_classifier(
    category: str,
    training: list[Example],
    calib: list[Example],
    matrix: Any,
    c_matrix: Any,
    group_weighted: bool,
    *,
    revision: int = 2,
) -> dict[str, Any]:
    if revision >= 6:
        base = LogisticRegression(C=1.5, max_iter=350, random_state=19, class_weight="balanced")
    else:
        base = LogisticRegression(
            C=CONFIG["C"], max_iter=250, random_state=19, class_weight="balanced"
        )
    if group_weighted:
        t_indices = [i for i, row in enumerate(training) if row.role == CATEGORIES[category][0]]
        tuned_train = [training[i] for i in t_indices]
        base.fit(
            matrix[t_indices, :],
            [row.label == category for row in tuned_train],
            sample_weight=family_weights(tuned_train),
        )
    else:
        base.fit(matrix, [row.label == category for row in training])
    c_indices = [i for i, row in enumerate(calib) if row.role == CATEGORIES[category][0]]
    calib_rows = [calib[i] for i in c_indices]
    truth = [row.label == category for row in calib_rows]
    scores = base.decision_function(c_matrix[c_indices, :]).reshape(-1, 1)
    if revision >= 6:
        sigmoid = LogisticRegression(
            C=1.0, random_state=19, class_weight={False: 1.0, True: 4.0}
        ).fit(
            scores,
            truth,
            sample_weight=family_weights(calib_rows) if group_weighted else None,
        )
        prob = sigmoid.predict_proba(scores)[:, 1].tolist()
        uniq = sorted(set(prob))
        midpoints = [(a + b) / 2 for a, b in zip(uniq, uniq[1:], strict=False)]
        candidates = sorted({round(v, 4) for v in (*midpoints, 0.45) if 0.45 <= v < 0.995})
        eval_weights = _balanced_family_weights(calib_rows, category)
        scored = [(v, _weighted_metrics(truth, prob, eval_weights, v)) for v in candidates]
        adequate = [pair for pair in scored if pair[1]["precision"] >= 0.85 and pair[1]["tp"] > 0]
        if not adequate:
            adequate = [
                pair for pair in scored if pair[1]["precision"] >= 0.70 and pair[1]["tp"] > 0
            ]
        high = max(adequate, key=lambda pair: (pair[1]["f1"], pair[0]))[0] if adequate else 0.995
        neg_probs = [p for p, y in zip(prob, truth, strict=True) if not y]
        neg_q = float(np.quantile(neg_probs, 0.97)) if neg_probs else 0.33
        low = max(0.01, round(min(high - 0.005, max(0.33, high - 0.15, neg_q)), 4))
    else:
        # Small, family-disjoint calibration samples favor a two-parameter sigmoid.
        sigmoid = LogisticRegression(C=1.0, random_state=19).fit(
            scores,
            truth,
            sample_weight=family_weights(calib_rows) if group_weighted else None,
        )
        prob = sigmoid.predict_proba(scores)[:, 1].tolist()
        scores_grid = sorted({round(float(value), 4) for value in prob if 0.01 < value < 0.995})
        scored_raw = [(value, metrics(truth, prob, value)) for value in scores_grid]
        adequate_raw = [
            pair for pair in scored_raw if pair[1]["precision"] >= 0.65 and pair[1]["tp"]
        ]
        high = (
            max(adequate_raw, key=lambda pair: (pair[1]["f1"], pair[0]))[0]
            if adequate_raw
            else 0.995
        )
        quantile = float(np.quantile(prob, 0.8))
        low = round(max(0.01, min(high - 0.005, max(high - 0.12, quantile))), 4)
        if not adequate_raw:
            low = round(max(0.01, min(0.99, quantile)), 4)
    return {
        "coef": base.coef_[0].tolist(),
        "intercept": float(base.intercept_[0]),
        "sigmoid": [float(sigmoid.coef_[0][0]), float(sigmoid.intercept_[0])],
        "high": high,
        "low": low,
    }


def retune_coercion(baseline: Model, rows: list[Example]) -> Model:
    """Keep the feature map and all other category weights fixed."""
    validate_splits(rows)
    training = [row for row in rows if row.split == "train"]
    calibration = [row for row in rows if row.split == "calibration"]
    head = fit_classifier(
        "coercion",
        training,
        calibration,
        make_matrix(baseline.transform, training, baseline.revision),
        make_matrix(baseline.transform, calibration, baseline.revision),
        True,
    )
    configuration = baseline.artifact["config"] | {"coercion_parent": baseline.version}
    return Model(
        baseline.artifact
        | {
            "config": configuration,
            "config_sha256": digest(configuration),
            "dataset_sha256": dataset_version(rows),
            "classifiers": baseline.classes | {"coercion": head},
        }
    )


def train(rows: list[Example], *, revision: int = 2, group_weighted: bool = False) -> Model:
    validate_splits(rows)
    training = [row for row in rows if row.split == "train"]
    calib = [row for row in rows if row.split == "calibration"]
    transform = vectorizers(revision=revision)
    if revision >= 6:
        word, char, prior = (entry[1] for entry in transform.transformer_list)
        parts = [
            separated_features(row.role, normalize(row.previous).text, normalize(row.text).text)
            for row in training
        ]
        matrix = hstack(
            [
                word.fit_transform([item[0] for item in parts]),
                char.fit_transform([item[1] for item in parts]),
                PRIOR_WEIGHT * prior.fit_transform([item[2] for item in parts]),
            ],
            format="csr",
        )
    else:
        matrix = transform.fit_transform([training_features(row, revision) for row in training])
    c_matrix = make_matrix(transform, calib, revision)
    classifiers = {
        category: fit_classifier(
            category, training, calib, matrix, c_matrix, group_weighted, revision=revision
        )
        for category in CATEGORIES
    }
    configuration: dict[str, Any] = CONFIG | {"format": revision}
    if revision >= 4:
        configuration |= {"char": [3, 4], "devanagari_word_tokens": True}
    if revision >= 5:
        configuration["pressure_cues"] = {
            key: pattern.pattern
            for key, pattern in (PRESSURE_CUES_V6 if revision >= 6 else PRESSURE_CUES).items()
        }
    if revision >= 6:
        configuration |= {
            "C": 1.5,
            "max_iter": 350,
            "prior_weight": PRIOR_WEIGHT,
            "sig_positive_weight": 4.0,
            "high_floor": 0.45,
            "min_action_precision": 0.85,
            "context_cues": {key: pattern.pattern for key, pattern in CONTEXT_CUES_V6.items()},
        }
    if group_weighted:
        configuration |= {"group_weighted": True, "role_conditioned": True}
    return Model(
        {
            "config": configuration,
            "config_sha256": digest(configuration),
            "dataset_sha256": dataset_version(rows),
            "scikit_learn": version("scikit-learn"),
            "vectorizers": [
                {"vocab": {k: int(v) for k, v in vec.vocabulary_.items()}, "idf": vec.idf_.tolist()}
                for _, vec in transform.transformer_list
            ],
            "classifiers": classifiers,
        }
    )


def evaluate(model: Model, rows: list[Example]) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for split in ("test", "adversarial"):
        group = [row for row in rows if row.split == split]
        output = model.predict([(row.role, row.previous, row.text) for row in group])
        report[split] = {}
        for category in CATEGORIES:
            observed = [
                (row.label == category, p.probability, p.high)
                for row, predictions in zip(group, output, strict=True)
                for p in predictions
                if p.category == category
            ]
            report[split][category] = metrics(
                [item[0] for item in observed],
                [item[1] for item in observed],
                model.classes[category]["high"],
            )
    report["adversarial_f1_delta"] = {
        c: report["adversarial"][c]["f1"] - report["test"][c]["f1"] for c in CATEGORIES
    }
    return report


def public_data(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def external_evaluation(public: list[dict[str, Any]]) -> dict[str, Any]:
    # Comment toxicity is an auxiliary real-text task, distinct from voice policy outcomes.
    dataset = [row for row in public if row["source"] == "google/civil_comments"]
    groups = {
        label: sorted(
            (row for row in dataset if row["label"] == label), key=lambda row: digest(row["text"])
        )
        for label in ("toxic", "non_toxic")
    }
    counts = {
        key: sum(row["source"] == key for row in public)
        for key in sorted({row["source"] for row in public})
    }
    if min(map(len, groups.values()), default=0) < 8:
        return {"public_rows": counts, "measurement": "unavailable"}
    test = [r for group in groups.values() for r in group[:4]]
    train_rows = [r for group in groups.values() for r in group[4:]]
    transform = vectorizers()
    matrix = transform.fit_transform([r["text"] for r in train_rows])
    clf = LogisticRegression(random_state=19).fit(
        matrix, [r["label"] == "toxic" for r in train_rows]
    )
    predictions = clf.predict_proba(transform.transform([r["text"] for r in test]))[:, 1].tolist()
    return {
        "public_rows": counts,
        "task": "binary Civil Comments toxicity on masked text",
        "train": len(train_rows),
        "test": len(test),
        "metrics": metrics([r["label"] == "toxic" for r in test], predictions, 0.5),
    }


def prepare(directory: Path) -> dict[str, Any]:
    directory.mkdir(parents=True, exist_ok=True)
    synthetic = examples()
    public = public_data(Path("data/public_samples.jsonl"))
    benign = [
        Example("train", "public-bitext", "customer", "", row["text"], None)
        for row in public
        if row["source"].startswith("bitext/")
    ]
    rows = synthetic + benign
    (directory / "synthetic.jsonl").write_text(
        "".join(canonical(asdict(row)) + "\n" for row in synthetic), encoding="utf-8"
    )
    model = train(rows)
    model.save(directory / "model.json")
    report = evaluate(model, rows)
    card = {
        "model_sha256": model.version,
        "dataset_sha256": model.artifact["dataset_sha256"],
        "config_sha256": model.artifact["config_sha256"],
        "scikit_learn": model.artifact["scikit_learn"],
        "data": "independently labeled synthetic groups and masked support negatives",
        "calibration": "held-out sigmoid",
        "intended_use": "preliminary contextual audit with human review",
        "limits": "only four train families and two calibration families per category, domain shift unvalidated",
        "split_counts": {
            name: sum(row.split == name for row in rows)
            for name in ("train", "calibration", "pilot", "test", "adversarial")
        },
        "thresholds": {c: {k: cfg[k] for k in ("low", "high")} for c, cfg in model.classes.items()},
        "metrics": report,
        "public_dataset_sha256": digest(public),
        "real_text": external_evaluation(public),
    }
    (directory / "model_card.json").write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8")
    return card
