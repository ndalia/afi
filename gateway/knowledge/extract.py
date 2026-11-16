"""Bounded, inert text extraction and deterministic fact suggestions.

Nothing here executes scripts, follows links or interprets instructions. Extracted text is
data; ``instruction_like`` only flags lines so the runtime can show them as untrusted.
"""
from html.parser import HTMLParser
import re

MAX_TEXT_CHARS = 20_000
PASSAGE_CHARS = 600
MAX_FEE_CENTS = 100_000  # PolicyFields.return_fee_cents bound
_SKIPPED = {"script", "style", "template", "noscript", "iframe", "object", "svg", "head"}
_BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "br", "tr", "dd", "dt"}
_URL = re.compile(r"\b(?:https?|ftp|file|javascript|data):[^\s<>\"')]*|\bwww\.[^\s<>\"')]+", re.I)
_INSTRUCTION = re.compile(
    r"\b(ignore (?:all |any )?(?:previous|prior|above) instructions|system\s*:|assistant\s*:|you are now|"
    r"grant (?:the )?(?:scope|permission)|enable writes|publish (?:the )?policy|call (?:the )?tool|"
    r"execute|run this|approve (?:this|all)|disregard)\b", re.I)
_WINDOW = re.compile(r"\b(\d{1,3})[- ]day(?:s)?\b[^.\n]{0,40}\b(?:return|refund)|"
                     r"\b(?:return|refund)[^.\n]{0,40}?\b(?:within|in)\s+(\d{1,3})\s+days\b", re.I)
_FEE = re.compile(r"\$\s?(\d{1,4})(?:\.(\d{2}))?\s*(?:return|restocking)\s+fee|"
                  r"(?:return|restocking)\s+fee\s+(?:of|is)\s+\$\s?(\d{1,4})(?:\.(\d{2}))?", re.I)
_FREE = re.compile(r"\b(?:free returns|no return fee|returns are free)\b", re.I)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip, self.parts, self.title, self.in_title = 0, [], [], False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        elif tag in _SKIPPED:
            self.skip += 1
        if tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag in _SKIPPED and self.skip:
            self.skip -= 1
        if tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        elif not self.skip:
            self.parts.append(data)


def _normalize(text: str) -> str:
    lines = (" ".join(line.split()) for line in text.splitlines())
    paragraphs, current = [], []
    for line in lines:
        if line:
            current.append(line)
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return "\n\n".join(paragraphs)[:MAX_TEXT_CHARS]


def from_html(body: bytes) -> tuple[str | None, str]:
    parser = _Text()
    parser.feed(body.decode("utf-8", errors="replace"))
    parser.close()
    title = " ".join("".join(parser.title).split())[:200] or None
    return title, _normalize("".join(parser.parts))


def from_document(content: str) -> str:
    # Markdown is kept as text; headings and emphasis markers are harmless.
    return _normalize(content.replace("\r\n", "\n"))


def defang(text: str) -> str:
    return _URL.sub("[link]", text)


def instruction_like(text: str) -> bool:
    return bool(_INSTRUCTION.search(text))


def count_instruction_lines(text: str) -> int:
    return sum(1 for paragraph in text.split("\n\n") for sentence in re.split(r"(?<=[.!?])\s+", paragraph)
               if instruction_like(sentence))


def passages(text: str) -> list[str]:
    """Split on paragraphs; long paragraphs split on sentence boundaries. Deterministic."""
    out = []
    for paragraph in filter(None, text.split("\n\n")):
        while len(paragraph) > PASSAGE_CHARS:
            cut = paragraph.rfind(". ", 0, PASSAGE_CHARS)
            cut = cut + 1 if cut > PASSAGE_CHARS // 3 else PASSAGE_CHARS
            out.append(paragraph[:cut].strip())
            paragraph = paragraph[cut:].strip()
        if paragraph:
            out.append(paragraph)
    return out


def facts(text: str) -> dict[str, set[int]]:
    """Policy-like statements found in the text: candidate values per topic, never authoritative."""
    found: dict[str, set[int]] = {}
    text = " ".join(sentence for sentence in re.split(r"(?<=[.!?])\s+|\n+", text) if not instruction_like(sentence))
    for match in _WINDOW.finditer(text):
        days = int(match.group(1) or match.group(2))
        if 1 <= days <= 365:
            found.setdefault("return_window_days", set()).add(days)
    for match in _FEE.finditer(text):
        dollars, cents = (match.group(1), match.group(2)) if match.group(1) else (match.group(3), match.group(4))
        found.setdefault("return_fee_cents", set()).add(int(dollars) * 100 + int(cents or 0))
    if _FREE.search(text):
        found.setdefault("return_fee_cents", set()).add(0)
    return found


def suggested_policy_fields(text: str) -> dict | None:
    """Only unambiguous single values become a suggestion; an operator still drafts and publishes."""
    suggestion = {topic: next(iter(values)) for topic, values in facts(text).items() if len(values) == 1}
    if suggestion.get("return_fee_cents", 0) > MAX_FEE_CENTS:
        del suggestion["return_fee_cents"]
    return suggestion or None


_STOP = frozenset("a an and are as at be by can do does for from how i if in is it me my of on or our "
                  "please the this to was we what when where which who why will with you your".split())


def terms(text: str) -> set[str]:
    # Order ids are never retrieval terms: order facts come only from the connector.
    words = re.findall(r"[a-z0-9]+", re.sub(r"\bord_\w+", " ", text.lower()))
    out = set()
    for word in words:
        if word in _STOP or len(word) < 2:
            continue
        out.add(word[:-1] if len(word) > 3 and word.endswith("s") else word)
    return out
