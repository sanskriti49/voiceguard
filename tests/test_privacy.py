import pytest
from hypothesis import given
from hypothesis import strategies as st

from voiceguard.normalize import normalize
from voiceguard.privacy import find_pii, luhn, redact, split_pii, verhoeff


@pytest.mark.parametrize(
    ("raw", "secret", "kind"),
    [
        (
            "Card: ４１１１‑１１１１‑１１１１‑１１１１".replace("‑", "-"),
            "４１１１-１１１１-１１１１-１１１１",
            "card",
        ),
        ("Identity 2345 6789 0124", "2345 6789 0124", "aadhaar"),
        ("PAN abcpe1234f recorded", "abcpe1234f", "pan"),
        ("pаssw0rd: D!ck-unique", "D!ck-unique", "password"),
        ("Your OTP is नौ, आठ, उhm", "none", None),
        ("Your ot\u200bp hai ek, um do teen char", "ek, um do teen char", "otp"),
        ("cvv: नौ आठ सात", "नौ आठ सात", "cvv"),
        ("pin hai नौ आठ सात छह", "नौ आठ सात छह", "pin"),
        ("Call 98765 43210", "98765 43210", "phone"),
        ("Email test@sample.invalid", "test@sample.invalid", "email"),
        ("bank account number is 000 123 456", "000 123 456", "account"),
        ("IFSC SBIN0000123", "SBIN0000123", "ifsc"),
        ("Use payer@okaxis", "payer@okaxis", "upi"),
        ("VPA: x@somebank", "x@somebank", "upi"),
        ("Price is ₹ 234.50 and date is 2026-11-25", "none", None),
        ("Reference 4111111111111112", "none", None),
        ("Reference 234567890123", "none", None),
        ("Never disclose your password is private", "none", None),
    ],
)
def test_pii_kinds_and_source_spans(raw, secret, kind):
    norm = normalize(raw)
    spans = find_pii(norm)
    if kind is None:
        assert spans == []
        assert redact(raw) == raw
        return
    actual = [(span.kind, raw[slice(*norm.original_span(span.start, span.end))]) for span in spans]
    assert (kind, secret) in actual
    assert secret not in redact(raw)


def test_known_checksum_vectors():
    assert luhn("4111111111111111") and luhn("5555555555554444")
    assert not luhn("4111111111111112") and not luhn("012")
    assert verhoeff("234567890124")
    assert not verhoeff("234567890123")
    assert not verhoeff("034567890124")


def test_normalization_preserves_date_at_end_of_turn():
    assert normalize("Due date is 2026-12-20").text.endswith("2026-12-20")


@given(st.text(max_size=180))
def test_offsets_are_ordered_and_bounded(text):
    norm = normalize(text)
    assert len(norm.text) == len(norm.offsets)
    assert list(norm.offsets) == sorted(norm.offsets)
    assert all(0 <= start < end <= len(text) for start, end in norm.offsets)
    assert all(span.start < span.end for span in find_pii(norm))


def test_split_across_turns_by_speaker_with_independent_spans():
    texts = ["card is 4111 1111", "okay", "1111", "one one one one", "PAN abcpe", "1234f"]
    turns = [
        (i, "customer" if i == 1 else "agent", normalize(text)) for i, text in enumerate(texts)
    ]
    found = split_pii(turns)
    assert {i for i, spans in found.items() if any(s.kind == "card" for s in spans)} == {0, 2, 3}
    assert {i for i, spans in found.items() if any(s.kind == "pan" for s in spans)} == {4, 5}
    for i in (0, 2, 3, 4, 5):
        assert "[REDACTED]" in redact(texts[i], turns[i][2], tuple(found[i]))
    assert (
        split_pii([(0, "agent", normalize("41111111")), (1, "customer", normalize("11111111"))])
        == {}
    )


@pytest.mark.parametrize(
    ("raw", "phrase", "digits"),
    [
        ("Balance is one hundred and twenty-five rupees.", "one hundred and twenty-five", "125"),
        ("बकाया है दो हज़ार पाँच सौ रुपये।", "दो हज़ार पाँच सौ", "2500"),
        ("Aapki EMI hai do hazaar teen sau.", "do hazaar teen sau", "2300"),
        ("Balance is 2 lakh.", "2 lakh", "200000"),
    ],
)
def test_cardinal_amounts_preserve_source_phrase(raw, phrase, digits):
    norm = normalize(raw)
    start = norm.text.index(digits)
    assert raw[slice(*norm.original_span(start, start + len(digits)))] == phrase


def test_grouped_card_followed_by_sentence_punctuation():
    text = "Your number is 4111 1111 1111 1111."
    normalized = normalize(text)
    card = next(span for span in find_pii(normalized) if span.kind == "card")
    assert text[slice(*normalized.original_span(card.start, card.end))] == "4111 1111 1111 1111"
    assert redact(text) == "Your number is [REDACTED]."
