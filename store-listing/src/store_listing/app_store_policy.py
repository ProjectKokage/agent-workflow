"""App Store Review Guideline 2.3.7 metadata and screenshot caption checks.

Apple Guideline 2.3.7 forbids references to pricing—including free or
discounted services—in App Store metadata outside the app description
(name, subtitle, keywords, promotional text, and screenshots).
"""

from __future__ import annotations

import re

APP_STORE_PRICE_FORBIDDEN_FIELDS = frozenset(
    {"name", "subtitle", "keywords", "promotionalText"}
)

APP_STORE_PRICE_REFERENCE_RE = re.compile(
    r"(?:"
    # Japanese free / discount / yen references
    r"無料|(?<![ァ-ヶー])タダ(?![ァ-ヶー])|割引|値引き|半額|セール(?![ァ-ヶー])|キャンペーン価格"
    r"|\d+(?:[,，]\d{3})*(?:\.\d+)?\s*円"
    # Chinese (Simplified & Traditional) free / discount / zero-yuan references
    r"|免费|免費|限免|免付费|免付費|折扣|打折|优惠价|優惠價|特价|特價|促销价|促銷價|半价|半價|[0０零]\s*元"
    # English free / discount / sale references (allows hyphenated -free compounds such as ad-free, hands-free)
    r"|(?<![A-Za-z\-\u2010\u2011])free(?![A-Za-z])"
    r"|(?<![A-Za-z])discount(?:ed|s)?(?![A-Za-z])"
    r"|(?<![A-Za-z])(?:on|for)\s+sale(?![A-Za-z])"
    r"|(?<![A-Za-z])(?:no|zero)\s+cost(?![A-Za-z])"
    # Percent-off discounts (EN & JA; avoids 100% offline / 100%オフライン)
    r"|\d+\s*[%％]\s*(?:off(?![A-Za-z])|オフ(?![ァ-ヶー]))"
    # Explicit currency amounts
    r"|[¥￥$€£]\s*\d"
    r"|(?<![A-Za-z])(?:USD|JPY|CNY|TWD|HKD|EUR|GBP)\s*\d"
    r"|\d+(?:[,，]\d{3})*(?:\.\d+)?\s*(?:USD|JPY|CNY|TWD|HKD|EUR|GBP)(?![A-Za-z])"
    r")",
    re.IGNORECASE,
)


def find_app_store_price_reference(text: str) -> str | None:
    """Return the first Guideline 2.3.7 price/free/discount match in text, or None."""
    match = APP_STORE_PRICE_REFERENCE_RE.search(text)
    return match.group(0) if match else None
