"""App Store Review Guideline 2.3.7 metadata and screenshot caption checks.

Apple Guideline 2.3.7 forbids references to pricing—including free or
discounted services—in App Store metadata outside the app description
(name, subtitle, keywords, promotional text, and screenshots).
"""

from __future__ import annotations

import re
import unicodedata

APP_STORE_PRICE_FORBIDDEN_FIELDS = frozenset(
    {"name", "subtitle", "keywords", "promotionalText"}
)

# Hyphens/en-dashes that join compound adjectives (ad-free, ad–free, hands−free);
# excludes em-dash (U+2014) and horizontal bar (U+2015), which separate clauses.
_COMPOUND_HYPHEN_CHARS = r"\-\u2010-\u2013\u2212"
_DASH_CHARS = r"\-\u2010-\u2015\u2212"
_LINE_END_HYPHEN_RE = re.compile(rf"[A-Za-z][{_COMPOUND_HYPHEN_CHARS}]$")
_LINE_START_LETTER_RE = re.compile(r"^[A-Za-z]")
# Enclosed/circled numerals (⓪, ①-⑳, ㉑-㉟, ㊱-㊿) fold into bare digits under NFKC.
_CIRCLED_NUMERAL_RE = re.compile(r"[\u2460-\u2473\u24EA\u3251-\u325F\u32B1-\u32BF]")
_WHITESPACE_RE = re.compile(r"\s+")
_AMOUNT = r"\d+(?:,\d{3})*(?:\.\d+)?"
_CURRENCY_CODES = r"(?:USD|JPY|CNY|TWD|HKD|EUR|GBP)"

APP_STORE_PRICE_REFERENCE_RE = re.compile(
    r"(?:"
    # Japanese free / discount / yen references
    r"無料|無償|(?<![ァ-ヶー])タダ(?![ァ-ヶー])|ゼロ円"
    r"|割引|値引き|値下げ|半額|特価|特別価格|限定価格|キャンペーン価格"
    r"|セール(?![ァ-ヶー])"
    rf"|(?<!\d){_AMOUNT}\s*円"
    # Chinese (Simplified & Traditional) free / discount / yuan references
    r"|免费|免費|限免|免付费|免付費"
    r"|折扣|打折|(?<![\d.])(?:0\.\d|[1-9](?:\.\d|[1-9])?)\s*折(?![りれるっ])"
    r"|优惠价|優惠價|限时优惠|限時優惠|特价|特價|特惠|促销价|促銷價|半价|半價"
    rf"|(?<!\d)(?:{_AMOUNT}|零)\s*元(?!(?:年|旦|素|配置|一次|二次|方程))"
    # English free / discount / sale / zero-cost references
    rf"|(?<![A-Za-z])(?:cost|fee|charge)[{_COMPOUND_HYPHEN_CHARS}\s]+free(?![A-Za-z])"
    rf"|(?<![A-Za-z])(?<![A-Za-z][{_COMPOUND_HYPHEN_CHARS}])free(?![A-Za-z])"
    rf"(?![{_COMPOUND_HYPHEN_CHARS}\s]+(?:form|text|response|hand|standing|flowing)(?![A-Za-z]))"
    r"(?!\s+up(?![A-Za-z])(?!\s+to(?![A-Za-z])))"
    r"|(?<![A-Za-z])free(?:mium|ware)(?![A-Za-z])"
    r"|(?<![A-Za-z])discount(?:ed|s)?(?![A-Za-z])"
    r"|(?<![A-Za-z])(?<!point of )(?<!point-of-)sale(?![A-Za-z])"
    rf"|(?<![A-Za-z])(?:no|zero)[{_COMPOUND_HYPHEN_CHARS}\s]+(?:costs?|charges?|fees?)(?![A-Za-z])"
    # Percent-off discounts (EN & JA; avoids 100% offline / 100%オフライン)
    rf"|(?<![\d.])\d+(?:\.\d+)?\s*%[{_DASH_CHARS}\s]*(?:off(?![A-Za-z])|オフ(?![ァ-ヶー]))"
    # Explicit currency amounts (leading or trailing symbol / ISO code)
    rf"|[¥$€£]\s*(?:{_AMOUNT}|\.\d+)"
    rf"|(?<!\d){_AMOUNT}\s*[¥$€£]"
    rf"|(?<![A-Za-z]){_CURRENCY_CODES}\s*{_AMOUNT}"
    rf"|(?<!\d){_AMOUNT}\s*{_CURRENCY_CODES}(?![A-Za-z])"
    r")",
    re.IGNORECASE,
)


def join_caption_lines(lines: list[str]) -> str:
    """Join multi-line screenshot captions while keeping line-wrapped hyphens intact."""
    parts: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if (
            parts
            and _LINE_END_HYPHEN_RE.search(unicodedata.normalize("NFKC", parts[-1]))
            and _LINE_START_LETTER_RE.match(unicodedata.normalize("NFKC", line))
        ):
            parts[-1] += line
        else:
            parts.append(line)
    return " ".join(parts)


def find_app_store_price_reference(text: str) -> str | None:
    """Return the first Guideline 2.3.7 price/free/discount match in text, or None."""
    cleaned = _CIRCLED_NUMERAL_RE.sub(" ", text)
    normalized = _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFKC", cleaned))
    match = APP_STORE_PRICE_REFERENCE_RE.search(normalized)
    return match.group(0) if match else None
