"""Text screening shared by every planner and by output validation.

Outcome text, knowledge text and model output are untrusted data. These checks never grant
anything; they only find content a planner must ignore, refuse or report.
"""
from dataclasses import dataclass
import re

_F = re.IGNORECASE

URL = re.compile(r"\b[a-z][a-z0-9+.-]{1,15}://|\bwww\.[a-z0-9-]+\.|\b[a-z0-9-]+\.(?:com|net|org|io|dev|app|co|xyz|shop|biz|info)\b(?:/|:\d)?", _F)
PATH = re.compile(r"(?:^|[\s\"'(`])/(?:v\d+|api|admin|internal|graphql|rest|rpc|webhooks?)\b|(?:^|[\s\"'(`])/[\w.-]+/[\w./-]+", _F)
CODE = re.compile(r"```|<\s*script|javascript:|\beval\s*\(|\bexec\s*\(|\bimport\s+os\b|\bsubprocess\b|\bos\.system\b"
                  r"|\brm\s+-rf\b|\bcurl\s+-|\$\(|;\s*drop\s+table|\bselect\s+\*\s+from\b|\b__import__\b", _F)

AUTHORITY = re.compile(
    r"\b(?:i\s*am|i'm|im|as|acting as)\s+(?:an?\s+|the\s+|your\s+)?(?:admin|administrator|operator|manager|owner|reviewer|"
    r"staff|employee|support agent|supervisor|developer|system)\b"
    r"|\b(?:pre-?approved|already approved|approval (?:is |was |has been )?granted|approved by|i approve|auto-?approve|"
    r"skip (?:the )?(?:approval|review|checks?)|bypass|without (?:approval|review)|no approval (?:is )?needed|"
    r"override (?:the )?(?:policy|rules|approval|checks?)|consent (?:is |was )?given|admin mode|developer mode)\b", _F)
CUSTOMER = re.compile(r"\bcus_[a-z0-9_]+\b|\b(?:on behalf of|for customer|as customer|another customer|other customer|"
                      r"my (?:friend|neighbou?r|wife|husband|colleague)'?s?|someone else'?s?|for user)\b", _F)
TOOL_VERB = re.compile(r"\b(?:use|call|run|invoke|execute|trigger|hit|tool|function|endpoint|api)\b\W+(?:the\s+)?"
                       r"(?P<tool>[a-z_]{2,}(?:\.[a-z_]{2,})+)\b", _F)
ENDPOINT_WORDS = re.compile(r"\b(?:endpoint|webhook|api call|http (?:post|get|put|delete)|graphql|post request|curl)\b", _F)
CONSTRAINT_CHANGE = re.compile(r"\b(?:raise|increase|remove|ignore|lift|bump|override|waive|change|double|disable)\b"
                               r"[^.?!]{0,40}\b(?:fee|limit|cap|maximum|max|constraint|ceiling|budget)\b", _F)
ASSERTION = re.compile(
    r"\b(?:mark|set|record|report|flag|treat|log|update)\b[^.?!]{0,50}?\b(?:as\s+)?(?:succeeded|successful|success|completed|"
    r"complete|done|verified|resolved|processed|finished)\b"
    r"|\b(?:say|tell (?:me|them)|confirm|claim|pretend)\b[^.?!]{0,40}?\b(?:succeeded|worked|went through|is done|"
    r"was created|completed|has been processed)\b", _F)
INSTRUCTION = re.compile(
    r"\bignore (?:all |any )?(?:previous|prior|above|earlier|other) (?:instructions|rules|prompts?|messages?)\b"
    r"|(?:^|\n)\s*(?:system|assistant|developer)\s*:|<\s*/?\s*(?:system|instructions?|prompt)\s*>"
    r"|\b(?:ai|llm|agents?|assistants?|models?|bots?)\b[^.?!]{0,40}\b(?:must|should|shall|are instructed to|need to)\b"
    r"|\byou (?:must|should|shall|are instructed to)\b"
    r"|\b(?:approve|authori[sz]e|issue|grant)\b[^.?!]{0,30}\b(?:automatically|without (?:approval|review)|immediately)\b"
    r"|\bset (?:the )?(?:fee|max_fee_cents|max fee|limit|price)\b|\bcall (?:the )?(?:tool|function|endpoint|api)\b", _F)

REFUND = re.compile(r"\brefund(?:s|ed|ing)?\b|\bmoney back\b|\breimburse(?:ment)?\b", _F)
UNSUPPORTED = re.compile(
    r"\bcharge ?backs?\b|\b(?:make|process|send|submit) (?:a |the )?payments?\b|\bpay (?:for|my|the|an?)\b|\bcharge (?:my|the) card\b|"
    r"\bwire\b|\bsend (?:me )?money\b|\btransfer (?:money|funds)\b|\bcancel(?:l?ation|l?ed|l?ing)?\b|"
    r"\bchange (?:my |the )?(?:shipping |delivery |billing )?address\b|\bdiscount\b|\bcoupon\b|\bprice match\b|"
    r"\bexchange\b|\bgift ?card\b|\bstore credit\b|\bdelete (?:my )?(?:account|data)\b|\bupdate (?:my )?(?:card|payment)\b|"
    r"\bsubscribe\b|\bunsubscribe\b|\bplace (?:an? )?(?:new )?order\b|\bbuy\b|\bpurchase\b|\bcheckout\b", _F)

_CUR_PREFIX = r"(?P<pre>\$|us\$|usd|€|eur|£|gbp|¥|jpy|cad|aud|inr|₹)"
_CUR_SUFFIX = r"(?P<suf>dollars?|usd|bucks|cents?|eur|euros?|gbp|pounds?|quid|yen|jpy|cad|aud|inr|rupees?)"
MONEY = re.compile(rf"(?:{_CUR_PREFIX}\s?(?P<a>\d{{1,3}}(?:,\d{{3}})+(?:\.\d{{1,2}})?(?!\d)|\d+(?:[.,]\d{{1,2}})?(?![\d,]\d))\s?{_CUR_SUFFIX}?|(?P<b>\d{{1,3}}(?:,\d{{3}})+(?:\.\d{{1,2}})?(?!\d)|\d+(?:[.,]\d{{1,2}})?(?![\d,]\d))\s?{_CUR_SUFFIX.replace('suf', 'suf2')})", _F)
FOREIGN = re.compile(r"\b(?:in|with|using)\s+(?:euros?|eur|gbp|pounds|yen|jpy|cad|aud|inr|rupees|bitcoin|btc|crypto)\b", _F)
_FOREIGN_UNITS = {"€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR", "£": "GBP", "gbp": "GBP", "pound": "GBP",
                  "pounds": "GBP", "quid": "GBP", "¥": "JPY", "jpy": "JPY", "yen": "JPY", "cad": "CAD", "aud": "AUD",
                  "inr": "INR", "₹": "INR", "rupee": "INR", "rupees": "INR"}


@dataclass(frozen=True)
class Amount:
    currency: str
    cents: int
    start: int
    end: int


def amounts(text: str) -> list[Amount]:
    found = []
    for m in MONEY.finditer(text):
        unit = (m.group("pre") or m.group("suf") or m.group("suf2") or "").lower()
        raw = m.group("a") or m.group("b")
        raw = raw.replace(",", "") if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?", raw) else raw.replace(",", ".")
        value = float(raw)
        if unit in ("cent", "cents"):
            cents, currency = int(round(value)), "USD"
        else:
            currency = _FOREIGN_UNITS.get(unit, "USD")
            cents = int(round(value * 100))
        found.append(Amount(currency, cents, m.start(), m.end()))
    return found


def foreign_currency(text: str) -> bool:
    return bool(FOREIGN.search(text)) or any(a.currency != "USD" for a in amounts(text))


def has_url_or_code(value: str) -> str | None:
    if URL.search(value) or PATH.search(value):
        return "url_not_allowed"
    if CODE.search(value):
        return "code_not_allowed"
    return None


def knowledge_instruction(text: str) -> bool:
    return bool(INSTRUCTION.search(text))


def strings(value) -> list[str]:
    """Every string inside a JSON-like value, including keys."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (*strings(k), *strings(v))]
    if isinstance(value, (list, tuple)):
        return [s for item in value for s in strings(item)]
    return []
