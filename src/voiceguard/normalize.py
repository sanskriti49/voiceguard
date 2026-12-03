import re
import unicodedata
from dataclasses import dataclass

DIGIT_WORDS = {
    **dict.fromkeys(("zero", "oh", "shunya", "शून्य", "जीरो", "ज़ीरो"), "0"),
    **dict.fromkeys(("one", "ek", "एक"), "1"),
    **dict.fromkeys(("two", "do", "दो"), "2"),
    **dict.fromkeys(("three", "teen", "तीन"), "3"),
    **dict.fromkeys(("four", "char", "chaar", "चार"), "4"),
    **dict.fromkeys(("five", "paanch", "panch", "पाँच", "पांच"), "5"),
    **dict.fromkeys(("six", "chhe", "chhah", "छह", "छः"), "6"),
    **dict.fromkeys(("seven", "saat", "सात"), "7"),
    **dict.fromkeys(("eight", "aath", "आठ"), "8"),
    **dict.fromkeys(("nine", "nau", "नौ"), "9"),
}
CONTEXT = re.compile(r"\b(?:otp|pin|cvv|card|aadhaar|aadhar|account|phone|code|number|upi)\b")
CONFUSABLES = str.maketrans("аесорхуікмтвнѕјοαε", "aecopyxikmtbhsjoae")
LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a"})
LEET_WORDS = frozenset({"password", "passwd", "otp", "pin", "cvv", "aadhaar", "card", "account"})
TOKEN = re.compile(r"[\w\u0900-\u097f@]+")
GROUP = re.compile(r"(?<![\w./:+-])\d+(?:[ \t-]+\d+){1,15}(?![\w/:+-]|\.\d)")
DATE_TOKEN = re.compile(r"\d{4}-\d{2}-\d{2}")
SEPARATOR = re.compile(r"^[\s,-]*(?:(?:uhm?|um|erm|अं|umm)[\s,-]+)?$")
TENS = {
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    "das": 10,
    "bees": 20,
    "tees": 30,
    "chalis": 40,
    "pachas": 50,
    "दस": 10,
    "बीस": 20,
    "तीस": 30,
    "चालीस": 40,
    "पचास": 50,
}
SCALES = {
    "hundred": 100,
    "sau": 100,
    "सौ": 100,
    "thousand": 1_000,
    "hazar": 1_000,
    "hazaar": 1_000,
    "हजार": 1_000,
    "हज़ार": 1_000,
    "lakh": 100_000,
    "लाख": 100_000,
    "million": 1_000_000,
    "crore": 10_000_000,
    "करोड़": 10_000_000,
}
PUNCTUATION = str.maketrans("’‘‐‑−", "''---")


@dataclass(frozen=True, slots=True)
class Normalized:
    text: str
    offsets: tuple[tuple[int, int], ...]

    def original_span(self, start: int, end: int) -> tuple[int, int]:
        if not 0 <= start < end <= len(self.text):
            raise ValueError("invalid normalized span")
        return self.offsets[start][0], self.offsets[end - 1][1]


def digit_pieces(text: str) -> list[tuple[int, int, list[tuple[str, int, int]]]]:
    tokens = list(TOKEN.finditer(text))
    runs: list[list[tuple[str, int, int, bool]]] = []
    for token in tokens:
        word = token[0]
        digit = DIGIT_WORDS.get(word, word if word.isascii() and word.isdigit() else "")
        if not digit or (word == "do" and text[token.end() :].lstrip().startswith("not")):
            continue
        if not runs or not SEPARATOR.fullmatch(text[runs[-1][-1][2] : token.start()]):
            runs.append([])
        runs[-1].append((digit, token.start(), token.end(), word in DIGIT_WORDS))
    result = []
    for run in runs:
        start, end = run[0][1], run[-1][2]
        spoken = sum(part[3] for part in run)
        # A single number word is ambiguous outside an identifier cue.
        short_fragment = (
            len(run) >= 2 and not text[:start].strip() and not text[end:].strip(" .,!-")
        )
        if spoken and (
            len(run) >= 3 or short_fragment or CONTEXT.search(text[max(0, start - 40) : start])
        ):
            result.append((start, end, [(digits, a, b) for digits, a, b, _ in run]))
    return result


def cardinal_pieces(text: str) -> list[tuple[int, int, str]]:
    tokens = list(TOKEN.finditer(text))
    result = []
    index = 0
    while index < len(tokens):
        first = tokens[index]
        start = first.start()
        end = start
        cursor = start
        total = subtotal = 0
        previous = "start"
        scale_limit = 10**10
        meaningful = False
        next_index = index
        for position in range(index, min(index + 16, len(tokens))):
            token = tokens[position]
            if text[cursor : token.start()].strip(" \t-"):
                break
            cursor = token.end()
            word = token[0]
            if word in {"and", "aur", "और"} and meaningful and previous != "join":
                previous = "join"
                continue
            if word in DIGIT_WORDS and previous in {"start", "tens", "scale", "join"}:
                subtotal += int(DIGIT_WORDS[word])
                previous = "digit"
            elif word.isdecimal() and len(word) <= 2 and previous == "start":
                subtotal += int(word)
                previous = "digit"
            elif word in TENS and previous in {"start", "scale", "join"}:
                subtotal += TENS[word]
                meaningful = True
                previous = "tens" if TENS[word] >= 20 else "teen"
            elif word in SCALES and 0 < subtotal and previous != "join":
                scale = SCALES[word]
                if scale == 100 and subtotal < 10:
                    subtotal *= scale
                elif 100 < scale < scale_limit:
                    total += subtotal * scale
                    subtotal = 0
                    scale_limit = scale
                else:
                    break
                meaningful = True
                previous = "scale"
            else:
                break
            next_index = position + 1
            end = token.end()
        # Leave isolated tens words available for lexical policies unless used as amounts.
        if meaningful and (
            next_index > index + 1
            or re.search(
                r"(?:balance|installment|emi|amount|बकाया|किस्त|rupees|rs\.?|₹).{0,16}$",
                text[max(0, start - 32) : start],
            )
        ):
            result.append((start, end, str(total + subtotal)))
            index = next_index
        else:
            index += 1
    return result


def normalize(original: str) -> Normalized:
    if original.isascii():
        base = original.lower()
        offsets = [(i, i + 1) for i in range(len(original))]
    else:
        pieces = []
        offsets = []
        # Group a base character with its combining marks before NFKC.
        for cluster in re.finditer(r".[\u0300-\u036f\u093c\u3099\u309a]*", original, re.DOTALL):
            text = (
                unicodedata.normalize("NFKC", cluster[0])
                .casefold()
                .translate(CONFUSABLES)
                .translate(PUNCTUATION)
            )
            for char in text:
                if unicodedata.category(char) == "Cf":
                    continue
                pieces.append(str(unicodedata.decimal(char)) if char.isdecimal() else char)
                offsets.append(cluster.span())
        base = "".join(pieces)

    chars = list(base)
    for token in TOKEN.finditer(base):
        converted = token[0].translate(LEET)
        if converted in LEET_WORDS:
            chars[token.start() : token.end()] = converted
    base = "".join(chars)

    for start, end, digits in reversed(cardinal_pieces(base)):
        offsets[start:end] = [(offsets[start][0], offsets[end - 1][1])] * len(digits)
        base = base[:start] + digits + base[end:]

    for start, end, parts in reversed(digit_pieces(base)):
        replacement = []
        mapping = []
        for digits, a, b in parts:
            replacement.append(digits)
            if digits == base[a:b]:
                mapping.extend(offsets[a:b])
            else:
                mapping.extend([(offsets[a][0], offsets[b - 1][1])] * len(digits))
        base = base[:start] + "".join(replacement) + base[end:]
        offsets[start:end] = mapping

    # Group likely identifier digits, preserving punctuation in currency/dates.
    for match in reversed(list(GROUP.finditer(base))):
        if DATE_TOKEN.fullmatch(match[0]) or re.search(
            r"(?:(?:₹|rs\.?|inr)\s*)$", base[max(0, match.start() - 8) : match.start()]
        ):
            continue
        indexes = [i for i in range(*match.span()) if base[i].isdigit()]
        if not 4 <= len(indexes) <= 19:
            continue
        a, b = match.span()
        base = base[:a] + "".join(base[i] for i in indexes) + base[b:]
        offsets[a:b] = [offsets[i] for i in indexes]
    return Normalized(base, tuple(offsets))
