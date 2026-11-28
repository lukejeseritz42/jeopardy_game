"""
Qt-free helpers for Final Jeopardy:

  * parse_final_sheet()  - reads the optional "Final Jeopardy" worksheet
  * grade_answer()       - fuzzy-grades a contestant's written response

Grading uses rapidfuzz when it's installed (pip install rapidfuzz) and
falls back to the standard library's difflib if it isn't, so the game
still runs either way.
"""

import re
import unicodedata
from difflib import SequenceMatcher

from clue_media import media_from_row

try:
    from rapidfuzz import fuzz

    def _ratio(a, b):
        return fuzz.ratio(a, b)

    def _token_sort(a, b):
        return fuzz.token_sort_ratio(a, b)

except ImportError:

    def _ratio(a, b):
        return SequenceMatcher(None, a, b).ratio() * 100

    def _token_sort(a, b):
        return _ratio(" ".join(sorted(a.split())), " ".join(sorted(b.split())))


# ----------------------------------------------------------------------
# Reading the Final Jeopardy sheet
# ----------------------------------------------------------------------

FINAL_COLUMNS = ("category", "question", "answer")


def _blank(value):
    return value is None or (isinstance(value, float) and value != value)


def _cell_text(value):
    if _blank(value):
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def parse_final_sheet(frame, base_dir=""):
    """Returns (data, problem). `data` is a dict with category, question,
    answer, alternates and media (the optional picture columns), or None
    if the sheet isn't usable (in which case `problem` says why)."""

    columns = {str(c).strip().lower(): c for c in frame.columns}

    missing = [name for name in FINAL_COLUMNS if name not in columns]

    if missing:
        return None, (
            "The Final Jeopardy sheet is missing these column(s): "
            + ", ".join(m.title() for m in missing)
            + "."
        )

    for _, row in frame.iterrows():

        question = _cell_text(row[columns["question"]])
        answer = _cell_text(row[columns["answer"]])
        media = media_from_row(row, base_dir)

        # The question text is optional when there's a picture.
        if not answer or not (question or media["image_name"]):
            continue

        category = _cell_text(row[columns["category"]]) or "Final Jeopardy"

        alternates = []

        if "alternates" in columns:
            alternates = [
                a.strip()
                for a in _cell_text(row[columns["alternates"]]).split("|")
                if a.strip()
            ]

        return {
            "category": category,
            "question": question,
            "answer": answer,
            "alternates": alternates,
            "media": media,
        }, None

    return None, (
        "The Final Jeopardy sheet has no row with an Answer and a Question (or Image)."
    )


# ----------------------------------------------------------------------
# Grading
# ----------------------------------------------------------------------

_LEAD_IN = re.compile(r"^(?:what|who|where|when|why|how)(?: is| are| was| were| s)?\s+")
_ARTICLE = re.compile(r"^(?:the|a|an)\s+")


def normalize(text):
    """Lowercase, strip accents/punctuation, and drop Jeopardy-style lead-ins
    ("What is...", "Who are...") and leading articles."""

    text = unicodedata.normalize("NFKD", str(text))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower().replace("&", " and ")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)     # 1,000 -> 1000
    text = re.sub(r"[^\w\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = _LEAD_IN.sub("", text)
    text = _ARTICLE.sub("", text)

    return text.strip()


def grade_answer(response, accepted, threshold=80):
    """Grade a written response against the accepted answers.

    Returns (is_correct, similarity) where similarity is 0-100. This is a
    best guess -- the host always gets the final say.
    """

    resp = normalize(response or "")

    if not resp:
        return False, 0.0

    best = 0.0

    for answer in accepted:

        target = normalize(answer)

        if not target:
            continue

        if resp == target or resp.replace(" ", "") == target.replace(" ", ""):
            return True, 100.0

        score = max(_ratio(resp, target), _token_sort(resp, target))

        # A surname / key word on its own: "Lincoln" for "Abraham Lincoln".
        resp_words = set(resp.split())
        target_words = target.split()

        if (
            len(target_words) > 1
            and target_words[-1] in resp_words
            and resp_words < set(target_words)
        ):
            score = max(score, 90.0)

        # Very short answers (names, years, "Rome") must match exactly --
        # one wrong letter or digit is a different answer.
        if score >= threshold and len(target) >= 5:
            return True, score

        best = max(best, score)

    return False, best
