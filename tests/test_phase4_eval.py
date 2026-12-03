import numpy as np
from hypothesis import given, settings
from hypothesis import strategies as st
from sklearn.feature_extraction.text import TfidfVectorizer

from voiceguard.corpus import Example
from voiceguard.learning import character_matrix, family_weights
from voiceguard.phase4_corpus import leakage, read_panel
from voiceguard.phase4_eval import bins, summary


@settings(max_examples=30, deadline=None)
@given(st.lists(st.text(alphabet="abxy  \t\nमेरीबातÅΔ-'", max_size=80), min_size=1, max_size=12))
def test_factored_character_analyzer_matches_fitted_reference(documents):
    base = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)
    base.fit(["a a abxy- AB \nमेरी बात मेरी बात", "Δ Å a'b yxx xy ba"])
    expected = base.transform(documents)
    actual = character_matrix(base, documents)
    np.testing.assert_allclose(actual.toarray(), expected.toarray(), atol=1e-13, rtol=1e-13)


def test_paired_evaluation_SUPPORT_and_intervals():
    standard = read_panel("standard")
    adversarial = read_panel("adversarial")
    dev = read_panel("development")
    assert len(standard) == 140 and len(adversarial) == 112
    assert {case.group for case in standard}.isdisjoint(case.group for case in adversarial)
    leaks = leakage([(case.previous, case.current) for case in dev], standard + adversarial)
    assert leaks["exact_normalized_overlap"] == 0
    measured = summary(standard, [case.positive for case in standard])
    assert measured["paired_family_bootstrap_95"]["macro_f1"] == [1.0, 1.0]
    assert all(
        row["positives"] == row["negatives"] == 10 for row in measured["by_category"].values()
    )
    assert bins([0, 1], [False, True]) == [
        {"bin": 0, "support": 1, "mean_probability": 0, "observed_rate": 0},
        {"bin": 9, "support": 1, "mean_probability": 1, "observed_rate": 1},
    ]


def test_family_calibration_does_not_count_variants_as_independent():
    mono = Example("train", "one", "agent", "", "a", "promise")
    echo = Example("train", "two", "agent", "", "b", None)
    weights = family_weights([mono, *([echo] * 30)])
    np.testing.assert_allclose(weights[0], sum(weights[1:]))
