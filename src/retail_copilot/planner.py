"""Question to plan. Every meaningful word must be explained, or the copilot asks."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date

from .database import CATEGORIES, REGIONS
from .semantic import Plan

MAX_TOP = 100
PLURAL = r"\b(?:regions|cities|stores|categories|products|months|years)\b"
MONTHS = (
    "january february march april may june july august september october november december".split()
)
METRIC_WORDS = [
    (
        r"\baverage (?:order|sale|sales|basket|bill|ticket)(?: (?:value|size|amount))?\b|\baov\b",
        "average_sale",
    ),
    (r"\bgross (?:revenue|sales)\b", "gross_revenue"),
    (r"\bgross (?:margin|profit)\b|\bmargin\b|\bprofit\b", "gross_margin"),
    (r"\breturn rate\b|\bshare of (?:sales|orders) returned\b", "return_rate"),
    (r"\bnet (?:revenue|sales)\b|\brevenue\b|\bturnover\b", "net_revenue"),
    (r"\bunits(?: sold)?\b|\bitems sold\b|\bquantity(?: sold)?\b", "units"),
    (
        r"\bnumber of (?:orders|sales)\b|\bhow many (?:orders|sales)\b|\border count\b|\borders\b",
        "orders",
    ),
]
AMBIGUOUS = {
    r"\bsales\b": "Do you mean net revenue, units sold or number of orders?",
    r"\b(?:best|top|worst|bottom)\b": "Best or worst by which measure: revenue, units or margin?",
    r"\bperformance\b|\bperforming\b|\bdoing\b": "Which measure: revenue, units, margin or return rate?",
}
DIM_WORDS = {
    "region": r"regions?", "city": r"cit(?:y|ies)|stores?", "category": r"categor(?:y|ies)",
    "product": r"products?", "month": r"months?|monthly", "year": r"years?|yearly|annual",
}  # fmt: skip
FILLER = set(
    "what whats is was were are the a an of for in by per each show me give list please our we did do "
    "total overall how much many and to from during with which had have has across all tell get between "
    "split broken down breakdown on it that sold there their".split()
)


class Ask(Exception):
    """Raised with a question for the user when a single safe reading does not exist."""


def plan(question: str, strict: bool = True) -> Plan:
    """`strict=False` drops the unknown-word check. It exists only for the ablation."""
    left = " " + re.sub(r"[?.,!'\"]", " ", question.lower()) + " "
    out: dict = {"by": [], "regions": [], "cities": [], "categories": []}

    def take(pattern: str) -> re.Match | None:
        nonlocal left
        m = re.search(pattern, left)
        if m:
            left = left[: m.start()] + " " + left[m.end() :]
        return m

    # Time. Quarters and months need a year: "in March" alone has two answers in this data.
    if m := take(r"\bq([1-4]) (?:of )?(20\d\d)\b"):
        q, y = int(m[1]), int(m[2])
        out["start"] = date(y, 3 * q - 2, 1)
        out["end"] = date(y + (q == 4), (3 * q) % 12 + 1, 1)
    elif m := take(
        rf"\b(?:from |between )?({'|'.join(MONTHS)}) (?:to|and|through|till|until) ({'|'.join(MONTHS)}) (20\d\d)\b"
    ):
        first, last, y = MONTHS.index(m[1]) + 1, MONTHS.index(m[2]) + 1, int(m[3])
        if first >= last:
            raise Ask("Which exact period do you mean?")
        if " and " in m[0] and "between" not in m[0] and last - first > 1:
            raise Ask(f"Do you mean {m[1]} and {m[2]} only, or all months between them?")
        out["start"], out["end"] = date(y, first, 1), date(y + last // 12, last % 12 + 1, 1)
    elif m := take(rf"\b({'|'.join(MONTHS)}) (20\d\d)\b"):
        n, y = MONTHS.index(m[1]) + 1, int(m[2])
        out["start"], out["end"] = date(y, n, 1), date(y + n // 12, n % 12 + 1, 1)
    elif m := take(r"\b(20\d\d) (?:and|vs|versus) (20\d\d)\b"):
        first, last = int(m[1]), int(m[2])
        if abs(first - last) != 1:
            raise Ask("Which exact period do you mean?")
        out["start"], out["end"] = date(min(first, last), 1, 1), date(max(first, last) + 1, 1, 1)
        out["by"].append("year")  # two years in one question are meant to be compared
    elif m := take(r"\b(20\d\d)\b"):
        out["start"], out["end"] = date(int(m[1]), 1, 1), date(int(m[1]) + 1, 1, 1)
    elif re.search(rf"\b(?:{'|'.join(x for x in MONTHS if x != 'may')}|q[1-4])\b", left):
        raise Ask("Which year do you mean?")
    if re.search(r"\b(?:last|this|recent|current|past|yesterday|today)\b", left):
        raise Ask("Please give exact dates, for example Q3 2026 or March 2026.")

    # Ranking.
    if m := take(r"\b(top|best|highest|bottom|worst|lowest)\s*(\d+)?\b"):
        out["top"] = int(m[2][:6]) if m[2] else 1
        if not 1 <= out["top"] <= MAX_TOP:
            raise Ask(f"Please ask for between 1 and {MAX_TOP} results.")
        if not m[2] and re.search(PLURAL, left):
            raise Ask(f"How many do you want, for example '{m[1]} 5'?")
        out["lowest_first"] = m[1] in ("bottom", "worst", "lowest")

    for pattern, metric in METRIC_WORDS:
        if take(pattern):
            out["metric"] = metric
            break
    if "metric" not in out:
        for pattern, reply in AMBIGUOUS.items():
            if re.search(pattern, left) or (out.get("top") and "best" in pattern):
                raise Ask(reply)
        raise Ask("Which measure: revenue, units, orders, margin or return rate?")

    without = bool(
        take(r"\b(?:excluding|except(?: for)?|without|other than|apart from|not counting)\b")
    )
    compare = bool(take(r"\b(?:compare|comparison|compared)\b(?: of\b)?"))
    compare = bool(take(r"\b(?:versus|vs|against)\b")) or compare
    if without and compare:
        raise Ask("Please ask for the comparison and the exclusion separately.")

    for region in REGIONS:
        if take(rf"\b{region.lower()}\b(?: region)?"):
            out["regions"].append(region)
    for city in (c for names in REGIONS.values() for c in names):
        if take(rf"\b{city.lower()}\b"):
            out["cities"].append(city)
    for category in CATEGORIES:
        if take(rf"\b{category.lower()}\b(?: categor(?:y|ies))?"):
            out["categories"].append(category)
    for dim, words in DIM_WORDS.items():
        if take(rf"\b(?:{words})\b") and dim not in out["by"]:
            out["by"].append(dim)
    # Columns appear in the order in which the user named them.
    place = {d: re.search(rf"\b(?:{w})\b", question.lower()) for d, w in DIM_WORDS.items()}
    out["by"].sort(key=lambda d: place[d].start() if place[d] else -1)
    named = {
        "region": ("regions", list(REGIONS)),
        "city": ("cities", [c for names in REGIONS.values() for c in names]),
        "category": ("categories", list(CATEGORIES)),
    }
    if without:
        used = [name for name, _ in named.values() if out[name]]
        if len(used) != 1:
            raise Ask("What exactly should I leave out? Please name one kind of thing.")
        name, everything = next(v for v in named.values() if v[0] == used[0])
        out[name] = [x for x in everything if x not in out[name]]
        if not out[name]:
            raise Ask("Nothing would be left. What should I show?")
    if compare and "year" not in out["by"]:
        several = [dim for dim, (name, _) in named.items() if len(out[name]) > 1]
        if len(several) != 1 and not out["by"]:
            raise Ask("What should I compare? For example north and south, or 2025 and 2026.")
        out["by"] += [d for d in several if d not in out["by"]]
    if out.get("top") and not out["by"]:
        raise Ask("Top of what: regions, cities, categories or products?")
    if len(out["by"]) > 2:
        raise Ask("Please choose at most two ways to split the result.")

    # The key check: a word nobody used means part of the question would be silently ignored.
    unknown = [w for w in left.split() if w not in FILLER]
    if unknown and strict:
        raise Ask(f"I don't know how to use: {', '.join(unknown)}. Can you rephrase?")
    return Plan(**out)


def plan_with_help(question: str, model: Callable[[str], Plan]) -> Plan:
    """Rules first. A model is asked only when the rules give up, and its plan is checked.

    If the model cannot answer safely either, the user sees the question from the rules, because
    it names the exact word that was not understood.
    """
    try:
        return plan(question)
    except Ask as unclear:
        try:
            return model(question)
        except Ask:
            raise unclear from None
