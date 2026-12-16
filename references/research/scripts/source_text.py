import difflib
import hashlib
import importlib.util
import re
import shutil
import subprocess
import unicodedata
from html.parser import HTMLParser


class VisibleText(HTMLParser):
    hidden = {"script", "style", "template", "noscript", "head"}
    blocks = {"p", "div", "li", "br", "tr", "td", "th", "section", "article", "h1", "h2", "h3"}

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden:
            self.depth += 1
        if tag in self.blocks:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self.hidden and self.depth:
            self.depth -= 1
        if tag in self.blocks:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.depth:
            self.parts.append(data)


def pdf_backend():
    try:
        from pypdf import PdfReader
        return PdfReader
    except ImportError:
        if shutil.which("pdftotext"):
            return None
        raise ValueError("当前环境缺少 PDF 提取工具，请改用装有 pypdf 的解释器或安装 pdftotext") from None


def pdf_environment():
    try:
        backend = "pypdf" if pdf_backend() else "pdftotext"
    except ValueError as error:
        return False, str(error)
    testing = "可运行" if importlib.util.find_spec("reportlab") else "缺少测试专用的 reportlab"
    return True, f"PDF 提取使用 {backend}，PDF 集成测试{testing}"


def extract_pages(path):
    extension = path.suffix.lower()
    if extension == ".pdf":
        reader = pdf_backend()
        if reader is None:
            result = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"], capture_output=True,
                                    check=True, timeout=90)
            return result.stdout.decode().removesuffix("\f").split("\f")
        return [page.extract_text() or "" for page in reader(path).pages]
    if extension in {".txt", ".md"}:
        return path.read_text(encoding="utf-8-sig").split("\f")
    if extension in {".html", ".htm"}:
        parser = VisibleText()
        parser.feed(path.read_text(encoding="utf-8-sig"))
        parser.close()
        return ["".join(parser.parts)]
    raise ValueError("支持 PDF、HTML、TXT 和 Markdown 原文")


def normalize(text, join_words=False):
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "").replace("\u200b", "")
    text = text.translate(str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "–": "—"}))
    if join_words:
        text = re.sub(r"(?<=[A-Za-z])-[ \t]*[\r\n]+[ \t]*(?=[a-z])", "", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    return " ".join(text.split())


def suggest_location(quote, text):
    if len(quote) < 12 or len(quote) > 2000:
        return ""
    normalized = normalize(text, True)
    matcher = difflib.SequenceMatcher(None, normalized, quote)
    match = matcher.find_longest_match(0, len(normalized), 0, len(quote))
    if match.size < max(8, len(quote) // 3):
        return ""
    return f"，相似片段位于规范化文本第 {match.a + 1} 字符附近（仅供定位）"


def unquote(text):
    if len(text) >= 2 and (text[0], text[-1]) in [('"', '"'), ("'", "'"), ('「', '」'), ('『', '』')]:
        return text[1:-1].strip()
    return text


def find_quote(needle, text):
    prefix = r"(?<![a-zA-Z0-9])" if needle[0].isascii() and needle[0].isalnum() else ""
    suffix = r"(?![a-zA-Z0-9])" if needle[-1].isascii() and needle[-1].isalnum() else ""
    return re.search(prefix + re.escape(needle) + suffix, text)


def contains_quote(needle, text):
    return find_quote(needle, text) is not None


def use_text(claim):
    """引用序号的规范写法：3 或 1,3。"""
    use = claim.get("use", 1)
    return ",".join(map(str, use)) if isinstance(use, list) else str(use)


def locate(claim, pages):
    """在登记页中定位摘录，返回 (规范化页文本, 起点, 终点)，找不到时返回 None。"""
    page = claim.get("page", 1)
    target = claim.get("context") or claim.get("support") or ""
    if type(page) is not int or not 1 <= page <= len(pages) or not isinstance(target, str) or not target.strip():
        return None
    for join_words in (False, True):
        text = normalize(pages[page - 1], join_words)
        needle = unquote(normalize(target, join_words))
        match = find_quote(needle, text) if needle else None
        if match:
            return text, match.start(), match.end()
    return None


def window(text, start, end, chars):
    """摘录前后各取 chars 个字符，摘录本身用【】标出。"""
    left, right = max(0, start - chars), min(len(text), end + chars)
    return (("…" if left else "") + text[left:start] + "【" + text[start:end] + "】" + text[end:right] +
            ("…" if right < len(text) else ""))


def enough_context(text):
    han = re.findall(r"[\u3400-\u9fff]", text)
    words = re.findall(r"[^\W_\u3400-\u9fff]+", text)
    return len(han) >= 8 or (len(words) + len(han) >= 3 and sum(map(len, words)) + len(han) >= 10)


def check_quote(claim, pages, record):
    page = claim.get("page", 1)
    if type(page) is not int or not 1 <= page <= len(pages):
        return "页码超出原文范围", False
    text = pages[page - 1]
    quote = unquote(normalize(claim["support"], True))
    if not quote or not any(char.isalnum() for char in quote):
        return "缺少可核对的原文文字", False
    context = claim.get("context", "")
    if not isinstance(context, str):
        return "context 必须为连续的原文文字", False
    if context:
        excerpt = unquote(normalize(context, True))
        if not contains_quote(quote, excerpt):
            return "context 必须包含原摘录", False
        quote = excerpt
    if not enough_context(quote):
        return "摘录过短，请补充原句，表格、公式或专名可用 context 补齐包含摘录的连续原文", False
    for join_words in (False, True):
        needle = unquote(normalize(context or claim["support"], join_words))
        if contains_quote(needle, normalize(text, join_words)):
            if "manual_quote" in claim:
                return "已自动匹配，请移除多余的 manual_quote", False
            return "", False
    hint = suggest_location(quote, text)
    if not record["file"].lower().endswith(".pdf"):
        return f"摘录未匹配{hint}，请核对版本和位置", False
    fields = (record["sha256"], record["bib"], record["version"], claim["key"], use_text(claim),
              str(page), claim["where"], claim["claim"], claim["support"], context)
    token = hashlib.sha256("\0".join(fields).encode()).hexdigest()
    manual = claim.get("manual_quote")
    if isinstance(manual, dict) and manual.get("token") == token and all(
            isinstance(manual.get(name), str) and manual[name].strip() for name in ("reason", "checked_by")):
        return "", True
    message = "摘录未匹配" if text.strip() else "该页无可提取文字"
    return f"{message}{hint}，请核对版本和位置。仅扫描、公式等提取异常可人工复核，凭据 token={token}", False
