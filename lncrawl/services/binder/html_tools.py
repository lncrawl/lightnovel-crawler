import re

from bs4 import BeautifulSoup

from ...utils.platforms import Platform

_RE_SPACES = re.compile(r"\s+")
_LINE_TAGS = [
    *("p", "div", "section", "article", "blockquote", "pre", "ul", "ol", "li", "dt", "dd"),
    *("h1", "h2", "h3", "h4", "h5", "h6", "table", "tr", "td", "th", "br", "hr"),
]


def extract_text(html: str) -> str:
    """The text of *html*, with a line for every paragraph and line break."""
    soup = BeautifulSoup(html, "lxml")
    for text in soup.find_all(string=True):
        if not text.find_parent("pre"):
            text.replace_with(_RE_SPACES.sub(" ", text))
    for tag in soup.find_all(_LINE_TAGS):
        tag.insert_before("\n")
        tag.insert_after("\n")
    lines = (line.strip() for line in soup.get_text().splitlines())
    return ("\n" if Platform.posix else "\n\n").join(line for line in lines if line)
