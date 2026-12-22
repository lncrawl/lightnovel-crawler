"""Azurro4cielo (azurro4cielo.wordpress.com) — fan translations of Chinese
web/light novels, read through the public WordPress.com API
(``public-api.wordpress.com/rest/v1.1``). The blog host itself may answer the
scraper with a browser check, so all traffic goes to the public API.

Novels are grouped from the site's Index page (a hand-maintained table of
contents): each section is a novel and its chapter links point to WordPress
posts. Chapter post titles are inconsistent across eras (``C-novel:`` prefixes,
acronyms like ``ANSTG``/``TCPW``, or different English names for the same
novel), so a post is matched to a novel by its CJK title in parentheses first,
then by a normalised English title prefix, then by acronym. The Index is the
source of truth for the novel list, reading order and status; a full post scan
(used by the catalog build) fills in chapters that are listed in the Index
without a link. Chapters whose content is password-protected are skipped.

The blog also carries diary/beauty/review posts and a few short original
fiction pieces; those original-fiction entries are exposed only when they
appear as novel sections on the Index with on-site chapter links.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOST = "azurro4cielo.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type"
_POST_FIELDS = "ID,title,URL,slug,content,date,type,categories,has_password"
_MAX_PAGES = 30
# Part of the catalog cache key: bump it when the catalog shape changes.
_CATALOG_VERSION = 2
_MIN_CATALOG = 5

# Status markers on the Index page.
_STATUS_RE = {
    NovelStatus.completed: re.compile(r"\b(?:completed?|done|finished)\b", re.IGNORECASE),
    NovelStatus.cancelled: re.compile(r"\b(?:dropped|cancelled|canceled)\b", re.IGNORECASE),
    NovelStatus.hiatus: re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE),
    NovelStatus.ongoing: re.compile(r"\b(?:ongoing|wip|work\s+in\s+progress)\b", re.IGNORECASE),
}

# Leading prefixes used in post titles before the novel name.
_PREFIX_RE = re.compile(
    r"^(?:"
    r"c\s*[-–—]?\s*novel\s*[:：\-–—]?\s*"
    r"|pilot\s+chapter\s*[:：\-–—]?\s*"
    r"|makeup\s+for\s+general\s*[:：\-–—]?\s*"
    r"|introduce\s+(?:fiction|c-?\s*novel)\s*[:：\-–—]?\s*"
    r"|fiction\s*[:：\-–—]?\s*"
    r"|short\s+story\s*[:：\-–—]?\s*"
    r"|one\s+shot\s+story\s*[:：\-–—]?\s*"
    r"|novel\s*[:：\-–—]?\s*"
    r")\s*",
    re.IGNORECASE,
)

# Trailing chapter/part/volume markers (kept as the chapter label, stripped
# from the novel key). The number may be a range (13 – 14, 123-125).
_CHAPTER_TAIL_RE = re.compile(
    r"(?:"
    r"(?:\b(?:chapter|ch\.?|part|episode|prologue|epilogue|afterword|extra|"
    r"side\s*story|special\s+chapter|finale|end|opening\s+chapter|introduction)"
    r"(?:\s*(?:no\.?|number)?\s*[\dIVX]+(?:[.\-–—]\d+)*(?:\s*[a-dA-D])?"
    r"(?:\s*(?:&|\+|,|/|and|–|-)\s*[\dIVX]+(?:[.\-–—]\d+)*(?:\s*[a-dA-D])?)*)?)"
    r"|(?:\b\d+(?:[.\-–—]\d+)*(?:\s*[a-dA-D])?"
    r"(?:\s*(?:&|\+|,|/|and|–|-)\s*\d+(?:[.\-–—]\d+)*(?:\s*[a-dA-D])?)*)"
    r")\s*$",
    re.IGNORECASE,
)

# CJK in parentheses, e.g. (尔家少主), （尔家少主）.
_CJK_PAREN_RE = re.compile(r"[\(（]([^\)）]*[\u4e00-\u9fff][^\)）]*)[\)）]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff][\u4e00-\u9fff\s·・,，]*[\u4e00-\u9fff]")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_DIGITS_RE = re.compile(r"\b\d+(?:[.\-–—]\d+)*\b")


def _clean(text: str) -> str:
    return " ".join(unescape(text or "").split())


def _norm(text: str) -> str:
    text = _clean(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = re.sub(r"[‐‑‒–—―\-]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _norm_key(text: str) -> str:
    return _NON_ALNUM_RE.sub(" ", _norm(text)).strip()


def _strip_cjk_parens(text: str) -> str:
    return " ".join(_CJK_PAREN_RE.sub(" ", text).split())


def _cjk_key(text: str) -> Optional[str]:
    m = _CJK_PAREN_RE.search(text or "")
    if m:
        # keep only CJK chars for a stable key
        key = "".join(re.findall(r"[\u4e00-\u9fff]", m.group(1)))
        if len(key) >= 2:
            return key
    # fallback: bare CJK sequence
    m2 = _CJK_RE.search(text or "")
    if m2:
        key = "".join(re.findall(r"[\u4e00-\u9fff]", m2.group(0)))
        if len(key) >= 2:
            return key
    return None


def _acronym(text: str) -> str:
    # Build acronym from significant words of the English title.
    stop = {"a", "an", "and", "the", "of", "in", "to", "for", "is", "my", "by"}
    words = [w for w in re.findall(r"[A-Za-z]+", text) if w.lower() not in stop]
    if len(words) < 2:
        return ""
    return "".join(w[0] for w in words).upper()


def _is_post_link(href: str) -> bool:
    return bool(
        re.match(
            r"https?://azurro4cielo\.wordpress\.com/\d{4}/\d{2}/\d{2}/",
            href or "",
        )
    )


def _slug_of(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/").rsplit("/", 1)[-1]


def _url_key(url: str) -> str:
    """Normalized key for dedupe/ownership (case-insensitive percent-encoding)."""
    u = (url or "").strip().split("#")[0].rstrip("/")
    return unquote(u).lower()


def _is_meta_post(url: str = "", title: str = "") -> bool:
    """True for non-story meta/announcement pages that must not become chapters."""
    slug = _slug_of(url).lower()
    t = (title or "").lower()
    if slug.startswith("announcement-"):
        return True
    if "password-chapters-summary" in slug or "password-chapter-summary" in slug:
        return True
    return bool("password chapters summary" in t or "password chapter summary" in t)


def _parse_num_tuple(s: str) -> Optional[Tuple[float, ...]]:
    if not s:
        return None
    parts = re.split(r"[.\-–—]", s.lower().strip())
    out: List[float] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(\d+)([a-z]?)$", part)
        if not m:
            m2 = re.match(r"^(\d+)", part)
            if not m2:
                return None
            out.append(float(m2.group(1)))
            continue
        out.append(float(m.group(1)))
        if m.group(2):
            out.append(ord(m.group(2)) - ord("a") + 0.1)
    return tuple(out) if out else None


_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _photon(url: str) -> str:
    """WordPress.com uploads may 403 on the blog host; Photon serves the same file."""
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _first_img_src(soup: Any) -> Optional[str]:
    # Prefer real content images; skip emoji, gravatar, tracking pixels.
    bad = re.compile(
        r"gravatar|wp\.com/latex|pixel\.wp\.com|emoji|s\.w\.org|"
        r"wpcom-smileys|googleusercontent|stats\.wp\.com|"
        r"[\?&]w=\d{1,2}&|_w=\d{1,2}px",
        re.IGNORECASE,
    )
    for img in soup.find_all("img"):
        src = str(
            img.get("data-orig-file")
            or img.get("data-large-file")
            or img.get("data-src")
            or img.get("src")
            or ""
        ).strip()
        if not src or src.startswith("data:") or bad.search(src):
            continue
        # skip tiny images
        w = str(img.get("width") or "")
        h = str(img.get("height") or "")
        if w.isdigit() and int(w) <= 60:
            continue
        if h.isdigit() and int(h) <= 60:
            continue
        return src
    return None


def _parse_status(text: str) -> Optional[str]:
    for status, rx in _STATUS_RE.items():
        if rx.search(text or ""):
            return status.value
    return None


def _chapterish_from_title(title: str) -> bool:
    t = (title or "").strip().lower()
    if not t:
        return False
    return bool(
        re.search(
            r"\b(?:chapter|ch\.?|part|prologue|epilogue|afterword|extra|side\s*story|"
            r"finale|end|opening\s+chapter|episode)\b|\b\d+(?:[.\-–—]\d+)*\b",
            t,
        )
    )


def is_chapter_line(text: str) -> bool:
    t = (text or "").strip()
    low = t.lower()
    if not t:
        return True
    if re.match(
        r"^(?:chapter|ch\.?|part|prologue|epilogue|finale|extra|afterword|bonus|"
        r"side\s*story|special|summary\s+post|character\s+detail|pass\s+question|"
        r"link for the password|synopsis\s*\+|introduction|opening\s+chapter)\b",
        low,
    ):
        return True
    if re.match(r"^[\d\s/,.\-–—()]+$", t):
        return True
    return bool(re.match(r"^chapters?\s*:", low))


def _extract_lines(html: str) -> List[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote|pre)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    out: List[str] = []
    for raw in unescape(text).split("\n"):
        line = " ".join(raw.split())
        if line:
            out.append(line)
    return out


def _normalize_post_title(title: str) -> str:
    t = _clean(title)
    t = re.sub(r"&#8211;|&#8212;|&ndash;|&mdash;", "-", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


class Azurro4cieloWordpressComCrawler(CrawlerTemplate):
    base_url = ["https://azurro4cielo.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self._catalog_data: Optional[List[Dict[str, Any]]] = None
        self._post_by_url: Dict[str, Dict[str, Any]] = {}

    # -- WordPress.com API ------------------------------------------------ #

    def _get_json_api(self, path: str) -> Any:
        return self.scraper.get_json(_API + path)

    def _fetch_index_html(self) -> str:
        data = self._get_json_api(
            "/posts/slug:index?type=page&fields=ID,title,URL,slug,content,date,type"
        )
        if not isinstance(data, dict) or not data.get("content"):
            raise LNException(f"Index page not found on {self._home}")
        return str(data["content"])

    def _fetch_all_posts_light(self) -> List[Dict[str, Any]]:
        """All posts (no bodies), oldest first. Catalog build only."""
        posts: List[Dict[str, Any]] = []
        seen_ids: Set[Any] = set()
        found = 0
        for page_no in range(1, _MAX_PAGES + 1):
            data = self._get_json_api(
                f"/posts/?number=100&page={page_no}&order=ASC&fields={_SCAN_FIELDS}"
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            found = int((data or {}).get("found") or 0)
            if not batch:
                if page_no == 1:
                    raise LNException(f"No posts returned by {self._home}")
                break
            got = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                pid = item.get("ID")
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                posts.append(item)
                got += 1
            if got == 0 or len(posts) >= found or len(batch) < 100:
                break
        else:
            if found and len(posts) < found:
                raise LNException(
                    f"Post listing hit the cap ({len(posts)}/{found} posts); "
                    "catalog may be incomplete"
                )
        return posts

    def _fetch_post(self, url: str) -> Dict[str, Any]:
        """Fetch one post by slug (cached per instance)."""
        norm = _url_key(url)
        cached = self._post_by_url.get(norm)
        if cached is not None:
            return cached
        slug = _slug_of(url)
        if not slug:
            raise LNException(f"Cannot extract slug from {url}")
        data = self._get_json_api(f"/posts/slug:{quote(slug, safe='')}?fields={_POST_FIELDS}")
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Post not found: {url}")
        self._post_by_url[norm] = data
        return data

    # -- Index parsing ---------------------------------------------------- #

    def _parse_index_sections(self, html: str) -> List[Dict[str, Any]]:
        """Return novel sections from the Index page in document order.

        Each section: {title, title_key, cjk, acronym, status, links: [(text, url)]}
        """
        soup = self.scraper.make_soup(html)
        sections: List[Dict[str, Any]] = []
        current: Optional[Dict[str, Any]] = None

        for el in soup.find_all(True):
            if el.name not in (
                "h1",
                "h2",
                "h3",
                "h4",
                "h5",
                "h6",
                "p",
                "td",
                "th",
                "li",
            ):
                continue
            if el.name == "p" and el.parent and el.parent.name in ("td", "th", "li"):
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue

            if self._is_index_header(el, text):
                header = self._clean_header(text)
                if not header:
                    continue
                cjk = _cjk_key(header)
                eng = self._english_title(header)
                title_key = _norm_key(eng)
                acr = _acronym(eng)
                status = _parse_status(text)
                # Merge with previous section if it's the same novel (split header).
                if current and self._same_section(current, cjk, title_key, acr):
                    # Keep the richer title/status.
                    if len(eng) > len(current.get("eng") or ""):
                        current["title"] = eng
                        current["eng"] = eng
                        current["title_key"] = title_key
                        current["acronym"] = acr or current.get("acronym", "")
                    if status and not current.get("status"):
                        current["status"] = status
                    if cjk and not current.get("cjk"):
                        current["cjk"] = cjk
                else:
                    current = {
                        "title": eng,
                        "eng": eng,
                        "title_key": title_key,
                        "cjk": cjk,
                        "acronym": acr,
                        "status": status,
                        "links": [],
                    }
                    sections.append(current)

            if current is None:
                continue

            for a in el.find_all("a", href=True):
                href = str(a.get("href") or "")
                if not _is_post_link(href):
                    continue
                link_text = " ".join(a.get_text(" ", strip=True).split())
                current["links"].append((link_text, href.rstrip("/")))

        # Dedupe links per section, keep order.
        for sec in sections:
            seen: Set[str] = set()
            uniq: List[Tuple[str, str]] = []
            for lt, u in sec["links"]:
                key = _url_key(u)
                if key in seen:
                    continue
                seen.add(key)
                uniq.append((lt, u))
            sec["links"] = uniq

        # Drop sections with no chapter-like post links.
        out: List[Dict[str, Any]] = []
        for sec in sections:
            if sec["links"]:
                out.append(sec)
        return out

    def _is_index_header(self, el: PageSoup, text: str) -> bool:
        if el.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            if "ALL RIGHTS RESERVED" in text.upper():
                return False
            low = text.lower().strip()
            return not re.match(r"^(?:chapter|part|prologue|epilogue)\b", low)
        if el.name not in ("p", "td", "th"):
            return False
        low = text.lower()
        head = text[:200]
        low_head = head.lower()
        if low_head.startswith(("pass question", "link for the password")):
            return False
        if low_head.startswith(("chapters :", "chapter :")):
            return False
        post_links = [
            a for a in el.find_all("a", href=True) if _is_post_link(str(a.get("href") or ""))
        ]
        if re.search(
            r"\((?:completed?|done)\)|\bcompleted?\b|\bdone\b|\bpilot\s+project\b",
            low_head,
        ) and not re.match(r"^(?:chapter|part|epilogue|prologue)\b", low_head):
            return True
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]{2,}", head))
        if len(post_links) >= 3:
            non_link = text
            for a in el.find_all("a"):
                non_link = non_link.replace(" ".join(a.get_text(" ", strip=True).split()), " ")
            non_link = " ".join(non_link.split()).strip()
            non_link_head = non_link[:200]
            if re.search(r"\((?:completed?|done)\)|\bcompleted?\b", non_link_head.lower()):
                return True
            return bool(
                has_cjk
                and len(non_link_head) < 120
                and not re.match(r"^(?:chapter|part)\b", non_link_head.lower())
            )
        if has_cjk and not re.match(
            r"^(?:chapter|part|prologue|epilogue|summary|character)\b", low_head
        ):
            if low_head.count("chapter") >= 2:
                return True
            if len(post_links) <= 1:
                return True
        if not post_links and len(text) < 80:
            if re.match(
                r"^(?:chapter|part|prologue|epilogue|summary|character|pass|link|aw\d|azurro|discord)\b",
                low,
            ):
                return False
            if re.match(r"^[\d\s/,\.\-–—()]+$", text):
                return False
            if len(text.split()) <= 10:
                return True
        if len(post_links) == 1 and len(text) < 120:
            a_text = " ".join(post_links[0].get_text(" ", strip=True).split())
            if (
                a_text
                and len(text) - len(a_text) < 30
                and not re.match(r"^(?:chapter|part|prologue|epilogue)\b", low)
            ) and not is_chapter_line(a_text):
                return True
        if has_cjk and len(post_links) >= 1 and len(text) > 200:
            m = re.split(
                r"\b(?:Pass\s+Question|Chapter\s+\d|Prologue|Chapters?\s*:|Introduction|Opening)\b",
                head,
                maxsplit=1,
                flags=re.IGNORECASE,
            )
            if m:
                title_part = m[0].strip()
                if 5 < len(title_part) < 150 and re.search(r"[\u4e00-\u9fff]{2,}", title_part):
                    return True
        return False

    def _clean_header(self, text: str) -> str:
        t = _clean(text)
        # Remove trailing "Pass question..." and chapter lists that got merged in.
        t = re.split(
            r"\b(?:Pass\s+Question|Chapters?\s*:|Chapter\s+\d|Prologue\b|Introduction\b|"
            r"Opening\s+Chapter\b|Epilogue\s+\d|Part\s+\d)\b",
            t,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        # Remove status markers in parens/standalone (anywhere in the header).
        t = re.sub(
            r"\s*[\(（]?\s*(?:completed?|done|finished|ongoing|hiatus|dropped|pilot\s+project)\s*[\)）]?\s*",
            " ",
            t,
            flags=re.IGNORECASE,
        ).strip()
        t = re.sub(r"\s+", " ", t).strip(" -–—:")
        return t

    def _english_title(self, text: str) -> str:
        t = _clean(text)
        # Drop leading "C-novel :" / "Fiction :" etc.
        t = _PREFIX_RE.sub("", t)
        # Remove CJK parens but keep English parens like "(Love After Marriage)".
        t = _CJK_PAREN_RE.sub(" ", t)
        # Remove bare CJK runs.
        t = re.sub(r"[\u4e00-\u9fff]+", " ", t)
        t = re.sub(r"\s+", " ", t).strip(" -–—:")
        # Remove empty parens left after CJK removal.
        t = re.sub(r"\(\s*\)", "", t)
        t = re.sub(r"（\s*）", "", t)
        # Collapse duplicated spaces
        t = re.sub(r"\s+", " ", t).strip(" -–—:")
        return t or _clean(text)

    @staticmethod
    def _same_section(
        current: Dict[str, Any], cjk: Optional[str], title_key: str, acr: str
    ) -> bool:
        if cjk and current.get("cjk") and cjk == current["cjk"]:
            return True
        cur_key = str(current.get("title_key") or "")
        if cur_key and title_key:
            if cur_key == title_key:
                return True
            if (cur_key.startswith(title_key) or title_key.startswith(cur_key)) and abs(
                len(cur_key) - len(title_key)
            ) <= 6:
                return True
        # Wolf Husband split: "( 狼竹 马与青梅妻 )" as a separate header
        if cjk and not cur_key and current.get("cjk") == cjk:
            return True
        if not title_key and cjk and current.get("cjk") == cjk:
            return True
        # Acronym match (rare)
        return bool(
            (acr and current.get("acronym") and acr == current["acronym"] and len(acr) >= 4)
            and (not cjk or not current.get("cjk") or cjk == current.get("cjk"))
        )

    # -- Post matching ---------------------------------------------------- #

    def _english_post_key(self, title: str) -> str:
        t = _normalize_post_title(title)
        t = _PREFIX_RE.sub("", t)
        t = _strip_cjk_parens(t)
        t = re.sub(r"[\u4e00-\u9fff]+", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        # Strip trailing chapter/part/number markers.
        # Do it a few times because of patterns like "Edition Part 5".
        for _ in range(3):
            new = _CHAPTER_TAIL_RE.sub("", t).strip(" -–—:()（）")
            new = re.sub(r"\s+", " ", new).strip()
            if new == t:
                break
            t = new
        # Also strip trailing "(Opening)" / "(Extra)" / "(Final)" / "(End)".
        t = re.sub(
            r"\s*[\(（]\s*(?:opening|extra|final|end|last\s+part)\s*[\)）]\s*$",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
        t = re.sub(r"\s+", " ", t).strip(" -–—:()（）")
        return t

    def _post_novel_key(self, title: str) -> Tuple[Optional[str], str, str]:
        """Return (cjk_key, english_key_norm, acronym)."""
        raw = _normalize_post_title(title)
        cjk = _cjk_key(raw)
        eng = self._english_post_key(raw)
        eng_norm = _norm_key(eng)
        acr = _acronym(eng)
        return cjk, eng_norm, acr

    def _match_section(
        self,
        post: Dict[str, Any],
        sections: List[Dict[str, Any]],
        by_cjk: Dict[str, Dict[str, Any]],
        by_key: Dict[str, Dict[str, Any]],
        by_acr: Dict[str, Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        title = str(post.get("title") or "")
        cjk, eng_norm, acr = self._post_novel_key(title)
        # 1) CJK match
        if cjk and cjk in by_cjk:
            return by_cjk[cjk]
        # 2) English key match (exact or prefix)
        if eng_norm:
            if eng_norm in by_key:
                return by_key[eng_norm]
            # prefix match: post key starts with a known novel key
            best: Optional[Dict[str, Any]] = None
            best_len = 0
            for key, sec in by_key.items():
                if not key or len(key) < 4:
                    continue
                if (
                    eng_norm == key
                    or eng_norm.startswith(key + " ")
                    or key.startswith(eng_norm + " ")
                ):
                    if len(key) > best_len:
                        best = sec
                        best_len = len(key)
                elif eng_norm.startswith(key) and len(key) >= 8 and len(key) > best_len:
                    # "naive short tempered girl ya si lan country..." starts with "naive short tempered girl"
                    best = sec
                    best_len = len(key)
            if best is not None:
                return best
        # 3) Acronym match (only for short/acronym-like titles)
        if acr and len(acr) >= 3 and acr in by_acr:
            # Only accept if the post title is acronym-shaped (starts with acronym)
            raw = _normalize_post_title(title)
            raw_stripped = _PREFIX_RE.sub("", raw)
            raw_stripped = raw_stripped.strip()
            if re.match(rf"^{re.escape(acr)}\b", raw_stripped, re.IGNORECASE):
                return by_acr[acr]
            # Also accept if the english part is very short (like "TCPW 1")
            if eng_norm and len(eng_norm) <= len(acr) + 6:
                return by_acr[acr]
        # 4) Slug match fallback
        slug = str(post.get("slug") or "").lower()
        if slug:
            for sec in sections:
                sk = sec.get("slug_key") or ""
                if sk and len(sk) >= 6 and sk in slug:
                    return sec
        return None

    def _build_lookups(
        self, sections: List[Dict[str, Any]]
    ) -> Tuple[
        Dict[str, Dict[str, Any]],
        Dict[str, Dict[str, Any]],
        Dict[str, Dict[str, Any]],
    ]:
        by_cjk: Dict[str, Dict[str, Any]] = {}
        by_key: Dict[str, Dict[str, Any]] = {}
        by_acr: Dict[str, Dict[str, Any]] = {}
        for sec in sections:
            cjk = sec.get("cjk")
            if cjk and cjk not in by_cjk:
                by_cjk[cjk] = sec
            key = str(sec.get("title_key") or "")
            if key and key not in by_key:
                by_key[key] = sec
            # Also register without trailing "pilot project" noise etc. (already cleaned)
            acr = str(sec.get("acronym") or "")
            if acr and len(acr) >= 3 and acr not in by_acr:
                by_acr[acr] = sec
            # Add slug key for fallback matching.
            links = sec.get("links") or []
            if links:
                # derive from first link slug
                first_slug = _slug_of(links[0][1]).lower()
                sk = self._slug_key_from_slug(first_slug)
                sec["slug_key"] = sk
        return by_cjk, by_key, by_acr

    def _slug_key_from_slug(self, slug: str) -> str:
        s = unquote(slug or "").lower()
        s = re.sub(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]+", "", s)
        s = re.sub(r"%[0-9a-f]{2}", "", s, flags=re.IGNORECASE)
        s = s.replace("_", "-")
        s = re.sub(r"-+", "-", s).strip("-")
        s = re.sub(
            r"^(?:c-novel-introduction-|c-novel-|introduce-fiction-|introduce-c-novel-|"
            r"introduce-second-c-novel-translation-project|fiction-|pilot-chapter-|"
            r"makeup-for-general-|short-story-|one-shot-story-)",
            "",
            s,
        )
        # strip trailing chapter markers
        s = re.sub(
            r"-(?:prologue|epilogue|finale|extra|afterword|bonus|side-story|"
            r"character-detail.*|summary-post|opening-chapter|introduction.*|"
            r"synopsis.*|opening|last-part)$",
            "",
            s,
        )
        s = re.sub(
            r"-(?:part-?\d+|chapter-?\d+|\d+(?:[.-]\d+)*[a-z]?)(?:-(?:\d+(?:[.-]\d+)*[a-z]?|part-?\d+|[a-z]))*$",
            "",
            s,
        )
        s = re.sub(r"-+", "-", s).strip("-")
        return s

    # -- Catalog ---------------------------------------------------------- #

    def _build_catalog(self) -> List[Dict[str, Any]]:
        index_html = self._fetch_index_html()
        sections = self._parse_index_sections(index_html)
        if not sections:
            raise LNException(f"No novel sections found in index of {self._home}")

        by_cjk, by_key, by_acr = self._build_lookups(sections)

        posts = self._fetch_all_posts_light()
        if not posts:
            raise LNException(f"No posts returned by {self._home}")

        # Match posts to sections.
        section_posts: Dict[int, List[Dict[str, Any]]] = {id(s): [] for s in sections}
        url_owner: Dict[str, int] = {}
        for post in posts:
            url = str(post.get("URL") or "").rstrip("/")
            if url:
                self._post_by_url.setdefault(_url_key(url), post)
            sec = self._match_section(post, sections, by_cjk, by_key, by_acr)
            if sec is None:
                continue
            section_posts[id(sec)].append(post)
            if url:
                url_owner[_url_key(url)] = id(sec)

        catalog: List[Dict[str, Any]] = []
        for sec in sections:
            matched = section_posts.get(id(sec), [])
            # Fill missing CJK from matched posts (index header may lack it).
            if not sec.get("cjk"):
                for p in matched:
                    ck = _cjk_key(_normalize_post_title(str(p.get("title") or "")))
                    if ck:
                        sec["cjk"] = ck
                        break
            chapters = self._merge_chapters(sec, matched, url_owner, id(sec))
            # Keep only chapters that look like actual chapter/story links.
            # (Intro/summary/character posts that are in the index are kept;
            # they are part of the novel's TOC.)
            if not chapters:
                continue
            title = str(sec.get("title") or "").strip()
            if not title:
                continue
            catalog.append(
                {
                    "title": title,
                    "url": str(sec["links"][0][1]),
                    "cjk": sec.get("cjk"),
                    "status": sec.get("status"),
                    "acronym": sec.get("acronym"),
                    "title_key": sec.get("title_key"),
                    "chapters": chapters,
                }
            )

        if len(catalog) < _MIN_CATALOG:
            raise LNException(
                f"Only {len(catalog)} novels found on {self._home}; catalog may be incomplete"
            )
        return catalog

    def _is_wrong_section_link(
        self,
        sec: Dict[str, Any],
        url: str,
        link_text: str,
        post: Optional[Dict[str, Any]],
    ) -> bool:
        """True for links that must not appear in this section (meta/wrong novel)."""
        title = str(post.get("title") or "") if post else link_text
        if _is_meta_post(url, title) or _is_meta_post(url, link_text):
            return True
        # CJK contradiction: link slug belongs to a different CJK-named novel.
        link_cjk = _cjk_key(_slug_of(url))
        sec_cjk = sec.get("cjk")
        if link_cjk and sec_cjk and link_cjk != sec_cjk:
            # Same novel can appear under a shorter/longer CJK form.
            return link_cjk not in sec_cjk and sec_cjk not in link_cjk
        return False

    @staticmethod
    def _chapter_sort_key(title: str, url: str) -> Optional[Tuple[float, ...]]:
        """Extract a numeric sort key from chapter title or slug, or None."""
        t = (title or "").strip()
        t2 = re.sub(
            r"^(?:chapter|ch\.?|part|episode|book|volume|vol\.?)\s*",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
        m = re.match(r"^(\d+(?:[.\-–—]\d+)*(?:\s*[a-zA-Z])?)", t2)
        if m:
            return _parse_num_tuple(m.group(1))
        slug = _slug_of(url).lower()
        m2 = re.search(r"-(\d+(?:[.-]\d+)*)(?:-\d+(?:[.-]\d+)*)*$", slug)
        if m2:
            return _parse_num_tuple(m2.group(1))
        return None

    def _insert_extra(
        self,
        out: List[Dict[str, str]],
        seen: Set[str],
        item: Dict[str, str],
    ) -> None:
        """Insert an extra chapter by numeric position; append only as fallback."""
        url = str(item.get("url") or "")
        norm = _url_key(url)
        if not norm or norm in seen:
            return
        title = str(item.get("title") or "")
        key = self._chapter_sort_key(title, url)
        if key is not None:
            existing_keys = [
                self._chapter_sort_key(ch.get("title", ""), ch.get("url", "")) for ch in out
            ]
            if key in existing_keys:
                return
            for idx, ek in enumerate(existing_keys):
                if ek is not None and ek > key:
                    out.insert(idx, item)
                    seen.add(norm)
                    return
        else:
            # Non-numeric extras (prologue/epilogue/etc.): skip exact-title duplicates.
            norm_title = _norm_key(title)
            if norm_title and any(_norm_key(ch.get("title", "")) == norm_title for ch in out):
                return
        out.append(item)
        seen.add(norm)

    def _merge_chapters(
        self,
        sec: Dict[str, Any],
        posts: List[Dict[str, Any]],
        url_owner: Dict[str, int],
        sec_id: int,
    ) -> List[Dict[str, str]]:
        """Merge index-linked chapters (ordered) with matched posts (by date)."""
        # Index links define order.
        index_urls: List[str] = []
        index_text: Dict[str, str] = {}
        for lt, url in sec.get("links") or []:
            norm = _url_key(url)
            if norm not in index_text:
                index_urls.append(url.rstrip("/"))
                index_text[norm] = lt

        posts_by_url: Dict[str, Dict[str, Any]] = {}
        posts_by_slug: Dict[str, Dict[str, Any]] = {}
        for p in posts:
            u = str(p.get("URL") or "").rstrip("/")
            if not u:
                continue
            posts_by_url[_url_key(u)] = p
            slug = _slug_of(u).lower()
            if slug:
                posts_by_slug.setdefault(slug, p)

        out: List[Dict[str, str]] = []
        seen: Set[str] = set()
        novel_title = str(sec.get("title") or "")

        for url in index_urls:
            norm = _url_key(url)
            owner = url_owner.get(norm)
            # Skip links that the post-scan assigned to a different novel.
            if owner is not None and owner != sec_id:
                continue
            post = posts_by_url.get(norm)
            # Stale index URL (date mismatch): resolve by slug.
            if post is None:
                slug = _slug_of(url).lower()
                if slug:
                    post = posts_by_slug.get(slug)
            if post is not None:
                canon_url = str(post.get("URL") or "").rstrip("/") or url
                canon_norm = _url_key(canon_url)
                owner2 = url_owner.get(canon_norm)
                if owner2 is not None and owner2 != sec_id:
                    continue
            else:
                canon_url = url
                canon_norm = norm

            if canon_norm in seen or norm in seen:
                continue
            # Skip wrong-novel / meta links that leaked into this section.
            if self._is_wrong_section_link(sec, canon_url, index_text.get(norm, ""), post):
                # Mark seen so a matching post does not get appended as an extra.
                seen.add(norm)
                seen.add(canon_norm)
                continue

            title = self._chapter_title(post, index_text.get(norm, ""), novel_title)
            if canon_norm in seen or norm in seen:
                continue
            out.append({"title": title, "url": canon_url})
            seen.add(norm)
            seen.add(canon_norm)

        # Append matched posts not in index, in chronological order.
        extras: List[Dict[str, Any]] = [
            p for p in posts if _url_key(str(p.get("URL") or "")) not in seen
        ]
        extras.sort(key=lambda p: (str(p.get("date") or ""), str(p.get("ID") or "")))
        for post in extras:
            url = str(post.get("URL") or "").rstrip("/")
            norm = _url_key(url)
            if not url or norm in seen:
                continue
            # Skip obvious non-chapter/meta posts that slipped through matching.
            if not self._looks_like_chapter_post(post, sec):
                continue
            if _is_meta_post(url, str(post.get("title") or "")):
                continue
            title = self._chapter_title(post, "", novel_title)
            self._insert_extra(out, seen, {"title": title, "url": url})

        return out

    def _chapter_title(
        self, post: Optional[Dict[str, Any]], fallback: str, novel_title: str = ""
    ) -> str:
        fb = _clean(fallback)
        fb_dirty = bool(re.search(r"[\u4e00-\u9fff]", fb)) or bool(
            re.match(r"^\s*c\s*[-–—]?\s*novel\s*[:：]", fb, re.IGNORECASE)
        )
        # Prefer the index link text when it's a usable chapter label.
        if fb and not fb_dirty and not self._looks_like_novel_name(fb, novel_title):
            # Normalize bare numbers.
            if re.fullmatch(r"\d+(?:[.\-–—]\d+)*(?:\s*[a-zA-Z])?", fb):
                return f"Chapter {fb}"
            return fb
        if post:
            t = _normalize_post_title(str(post.get("title") or ""))
            if t:
                cleaned = self._clean_chapter_title(t, novel_title)
                if cleaned:
                    return cleaned
        if fb:
            if re.fullmatch(r"\d+(?:[.\-–—]\d+)*(?:\s*[a-zA-Z])?", fb):
                return f"Chapter {fb}"
            cleaned = self._clean_chapter_title(fb, novel_title)
            if cleaned:
                return cleaned
            return fb
        return "Chapter"

    @staticmethod
    def _looks_like_novel_name(text: str, novel_title: str) -> bool:
        if not novel_title:
            return False
        t = _norm_key(_strip_cjk_parens(re.sub(r"[\u4e00-\u9fff]+", " ", text)))
        n = _norm_key(novel_title)
        if not t or not n:
            return False
        if t == n:
            return True
        # Index sometimes uses the novel name as the intro link text.
        return t.startswith(n) and len(t) - len(n) < 15

    def _looks_like_chapter_post(self, post: Dict[str, Any], sec: Dict[str, Any]) -> bool:
        title = _normalize_post_title(str(post.get("title") or ""))
        if not title:
            return False
        # If it matched by CJK, accept it unless it's clearly a non-chapter.
        cjk = _cjk_key(title)
        sec_cjk = sec.get("cjk")
        if cjk and sec_cjk and cjk == sec_cjk:
            # reject obvious non-story posts
            return not re.search(
                r"\b(?:review|song\s+lyric|diary|impression|spoiler|giveaway|"
                r"password\s+and\s+updates|stay\s+tune)\b",
                title,
                re.IGNORECASE,
            )
        # Otherwise require a chapter-ish marker.
        if _chapterish_from_title(title):
            return True
        # Accept if the English key is a strong match.
        _cjk, eng_norm, _acr = self._post_novel_key(title)
        sec_key = str(sec.get("title_key") or "")
        if sec_key and eng_norm and (eng_norm == sec_key or eng_norm.startswith(sec_key + " ")):
            # still needs to look like a chapter-ish thing
            return _chapterish_from_title(title)
        return False

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_data is None:
            self._catalog_data = self._build_catalog()
        if not self._catalog_data:
            raise LNException(f"No novels found on {self._home}. The site layout may have changed.")
        return self._catalog_data

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in _norm(query).split() if t]
        if not terms:
            return []
        results: List[SearchResult] = []
        for item in self._catalog():
            hay = _norm(str(item.get("title") or ""))
            if all(t in hay for t in terms):
                count = len(item.get("chapters") or [])
                results.append(
                    SearchResult(
                        title=str(item.get("title") or ""),
                        url=str(item.get("url") or ""),
                        info=f"{count} chapters",
                    )
                )
        return results[:50]

    # -- Novel info ------------------------------------------------------- #

    def _find_catalog_entry(self, url: str) -> Optional[Dict[str, Any]]:
        # Try the catalog first.
        catalog: Optional[List[Dict[str, Any]]] = self._catalog_data
        if catalog is None:
            try:
                catalog = self._catalog()
            except LNException:
                catalog = None

        norm = _url_key(url)
        if catalog:
            for item in catalog:
                if _url_key(str(item.get("url") or "")) == norm:
                    return item
                for ch in item.get("chapters") or []:
                    if _url_key(str(ch.get("url") or "")) == norm:
                        return item

        # Fallback: parse index and match.
        index_html = self._fetch_index_html()
        sections = self._parse_index_sections(index_html)
        if not sections:
            return None
        # Direct URL match in index links.
        for sec in sections:
            for _lt, link_url in sec.get("links") or []:
                if _url_key(link_url) == norm:
                    return self._section_to_entry(sec, sections)
        # Match by post title.
        try:
            post = self._fetch_post(url)
        except Exception:  # noqa: BLE001 -- best-effort fallback: missing/unreachable post must not block novel resolution
            return None
        by_cjk, by_key, by_acr = self._build_lookups(sections)
        matched = self._match_section(post, sections, by_cjk, by_key, by_acr)
        if matched is None:
            return None
        return self._section_to_entry(matched, sections)

    def _link_owned_by_other(
        self,
        sec: Dict[str, Any],
        link_text: str,
        url: str,
        sections: List[Dict[str, Any]],
        by_cjk: Optional[Dict[str, Dict[str, Any]]],
        by_key: Optional[Dict[str, Dict[str, Any]]],
        by_acr: Optional[Dict[str, Dict[str, Any]]],
    ) -> bool:
        if not sections or by_cjk is None or by_key is None or by_acr is None:
            return False
        fake_post = {"title": link_text, "slug": _slug_of(url), "URL": url}
        matched = self._match_section(fake_post, sections, by_cjk, by_key, by_acr)
        return matched is not None and matched is not sec

    def _section_to_entry(
        self,
        sec: Dict[str, Any],
        sections: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        by_cjk: Optional[Dict[str, Dict[str, Any]]] = None
        by_key: Optional[Dict[str, Dict[str, Any]]] = None
        by_acr: Optional[Dict[str, Dict[str, Any]]] = None
        if sections:
            by_cjk, by_key, by_acr = self._build_lookups(sections)

        novel_title = str(sec.get("title") or "").strip()
        chapters: List[Dict[str, str]] = []
        seen: Set[str] = set()
        for lt, u in sec.get("links") or []:
            norm = _url_key(u)
            if norm in seen:
                continue
            if self._is_wrong_section_link(sec, u, lt, None):
                continue
            if sections and self._link_owned_by_other(sec, lt, u, sections, by_cjk, by_key, by_acr):
                continue
            title = self._chapter_title(None, lt, novel_title)
            chapters.append({"title": title, "url": u})
            seen.add(norm)
        return {
            "title": novel_title,
            "url": str(sec["links"][0][1]) if sec.get("links") else "",
            "cjk": sec.get("cjk"),
            "status": sec.get("status"),
            "acronym": sec.get("acronym"),
            "title_key": sec.get("title_key"),
            "chapters": chapters,
        }

    def read_novel(self, novel: Novel) -> None:
        url = novel.url
        entry = self._find_catalog_entry(url)
        if entry is None:
            raise LNException(f"Could not identify novel for {url}")

        novel.title = str(entry.get("title") or "").strip()
        if not novel.title:
            raise LNException(f"No title found for {url}")

        status = entry.get("status")
        if isinstance(status, str):
            novel.status = status
        else:
            novel.status = NovelStatus.unknown.value

        # Try to get synopsis/cover/author from the intro post (or first post).
        self._enrich_metadata(entry, novel)

        # Chapters.
        for i, ch in enumerate(entry.get("chapters") or [], 1):
            ch_url = str(ch.get("url") or "").rstrip("/")
            if not ch_url:
                continue
            title = _clean(str(ch.get("title") or "")) or f"Chapter {i}"
            # Clean common title noise: strip the novel name prefix.
            title = self._clean_chapter_title(title, novel.title)
            novel.add_chapter(id=i, url=ch_url, title=title)

        if not novel.chapters:
            raise LNException(f"No chapters found for {novel.title}")

        novel.add_volume(id=1, title="Chapters")

    def _clean_chapter_title(self, title: str, novel_title: str) -> str:
        t = _clean(title)
        if not t:
            return t
        # Remove leading "C-novel :" / "Pilot Chapter:" etc.
        t = _PREFIX_RE.sub("", t).strip()
        # Remove CJK parens and bare CJK
        t2 = _strip_cjk_parens(t)
        t2 = re.sub(r"[\u4e00-\u9fff]+", " ", t2)
        t2 = re.sub(r"\s+", " ", t2).strip(" -–—:()（）")
        # Residual C-novel prefix that survived (e.g. "Introduction C-novel : ...").
        t2 = re.sub(
            r"\bC\s*[-–—]?\s*novel\b\s*[:：\-–—]+\s*|\bC\s*[-–—]+\s*novel\b\s*",
            " ",
            t2,
            flags=re.IGNORECASE,
        )
        t2 = re.sub(r"\s+", " ", t2).strip(" -–—:()（）")
        # Normalize spaced decimals like "13. 3" -> "13.3".
        t2 = re.sub(r"(\d)\s*\.\s+(\d)", r"\1.\2", t2)
        t2 = re.sub(r"\s+", " ", t2).strip(" -–—:()（）")
        novel_norm = _norm_key(novel_title)

        def _is_novel_name(s: str) -> bool:
            sn = _norm_key(s)
            if not sn or not novel_norm:
                return False
            return (
                sn == novel_norm
                or (sn.startswith(novel_norm) and len(sn) - len(novel_norm) < 20)
                or (novel_norm.startswith(sn) and len(novel_norm) - len(sn) < 20)
            )

        def _strip_noise(s: str) -> str:
            out = s.strip(" -–—:()（）")
            if not out:
                return out
            if novel_title:
                out2 = re.sub(re.escape(novel_title.strip()), " ", out, flags=re.IGNORECASE)
                out2 = re.sub(r"\s+", " ", out2).strip(" -–—:()（）")
                if out2:
                    out = out2
            out = re.sub(
                r"\bC\s*[-–—]?\s*novel\b\s*[:：\-–—]+\s*|\bC\s*[-–—]+\s*novel\b\s*",
                " ",
                out,
                flags=re.IGNORECASE,
            )
            out = re.sub(r"\s+", " ", out).strip(" -–—:()（）")
            return out

        # If the whole thing is just a number / short marker, return it.
        if re.fullmatch(
            r"\d+(?:[.\-–—]\d+)*(?:\s*[a-zA-Z])?(?:\s*[.\-–—/,&\s]+\d+(?:[.\-–—]\d+)*(?:\s*[a-zA-Z])?)*",
            t2,
        ):
            return f"Chapter {t2}"

        # Try to find chapter marker
        m = re.search(
            r"\b(?:Chapter|Ch\.?|Part|Prologue|Epilogue|Afterword|Extra|Side\s*Story|"
            r"Special\s+Chapter|Finale|Opening(?:\s+Chapter)?|Introduction|Episode|Book)\b",
            t2,
            re.IGNORECASE,
        )
        if m:
            before = t2[: m.start()].strip(" -–—:()（）")
            after = t2[m.start() :].strip(" -–—:()（）")
            before_norm = _norm_key(before)
            if (
                not before_norm
                or _is_novel_name(before)
                or (novel_norm and before_norm in novel_norm)
                or (novel_norm and novel_norm in before_norm)
                or len(before_norm) <= len(novel_norm) + 15
            ):
                cleaned_after = _strip_noise(after)
                return cleaned_after if cleaned_after else t2
            cleaned_after = _strip_noise(after)
            return cleaned_after if cleaned_after else t2

        # No marker - try to strip novel name prefix and keep the rest
        t2_norm = _norm_key(t2)
        if novel_norm and t2_norm.startswith(novel_norm) and len(t2_norm) > len(novel_norm):
            m2 = re.search(
                r"\b(\d+(?:[.\-–—]\d+)*(?:\s*[a-zA-Z])?"
                r"(?:\s*(?:[–—/&,+]|\band\b|-)\s*\d+(?:[.\-–—]\d+)*(?:\s*[a-zA-Z])?)*)\s*$",
                t2,
            )
            if m2:
                num = m2.group(1).strip()
                return (
                    f"Chapter {num}"
                    if re.fullmatch(r"\d+(?:[.\-–—]\d+)*(?:\s*[a-zA-Z])?", num)
                    else num
                )

        # If it's just the novel name, it's an intro/synopsis link.
        if _is_novel_name(t2):
            # Use the slug/title hint
            if re.search(r"\b(?:introduc|synopsis|index)\b", t, re.IGNORECASE):
                return "Introduction"
            return "Introduction"

        # trailing number (or range)
        m2 = re.search(
            r"\b(\d+(?:[.\-–—]\d+)*(?:\s*[a-zA-Z])?"
            r"(?:\s*(?:[–—/&,+]|\band\b|-)\s*\d+(?:[.\-–—]\d+)*(?:\s*[a-zA-Z])?)*)\s*$",
            t2,
        )
        if m2 and len(t2[: m2.start()].strip()) > 5:
            num = m2.group(1).strip()
            return f"Chapter {num}"

        return t2 if t2 else t

    def _enrich_metadata(self, entry: Dict[str, Any], novel: Novel) -> None:
        """Fetch intro/first chapter page to get synopsis, cover, author."""
        chapters = entry.get("chapters") or []
        if not chapters:
            return
        # Prefer an intro/synopsis/prologue page.
        intro_url = None
        for ch in chapters[:5]:
            title = str(ch.get("title") or "").lower()
            url = str(ch.get("url") or "")
            if re.search(r"\b(?:introduction|introduce|synopsis|index)\b", title) or re.search(
                r"\b(?:introduction|introduce|synopsis)\b", _slug_of(url)
            ):
                intro_url = url
                break
        if not intro_url:
            intro_url = str(chapters[0].get("url") or "")

        try:
            post = self._fetch_post(intro_url)
        except Exception:  # noqa: BLE001 -- best-effort metadata probe: intro post failure must not block chapter list
            return

        content = str(post.get("content") or "")
        if not content:
            return
        soup = self.scraper.make_soup(content)

        # Cover: first real image.
        img = _first_img_src(soup)
        if img:
            novel.cover_url = _photon(self.absolute_url(img, page_url=intro_url))

        # Synopsis / author / status from text lines.
        lines = _extract_lines(content)
        synopsis_lines: List[str] = []
        in_synopsis = False
        for line in lines:
            low = line.lower().strip()
            # Author
            m = re.match(
                r"^(?:author|author\s*name|original\s+author)\s*[:：]\s*(.+)$",
                line,
                re.IGNORECASE,
            )
            if m and not novel.author:
                author = m.group(1).strip()
                if author and len(author) < 120:
                    novel.author = author
                continue
            # Status
            m = re.match(r"^(?:status|novel\s+status)\s*[:：]\s*(.+)$", line, re.IGNORECASE)
            if m:
                parsed = _parse_status(m.group(1))
                if parsed:
                    novel.status = parsed
                continue
            # Genre (ignore, not reliably present)
            # Synopsis markers
            if re.match(r"^(?:synopsis|description|summary|blurb)\s*[:：]?\s*$", low):
                in_synopsis = True
                continue
            m = re.match(
                r"^(?:synopsis|description|summary|blurb)\s*[:：]\s*(.+)$",
                line,
                re.IGNORECASE,
            )
            if m:
                in_synopsis = True
                rest = m.group(1).strip()
                if rest:
                    synopsis_lines.append(rest)
                continue
            if in_synopsis:
                # Stop on TOC / chapter / meta markers.
                if re.match(
                    r"^(?:table\s+of\s+contents|toc\b|chapters?\s*:|chapter\s+\d|"
                    r"prologue\b|episode\b|link\b|raws?\b|translator\b|translation\b|"
                    r"notes?\b|disclaimer\b|tags?\b|genre\b|associated\s+names?\b|"
                    r"alternative\s+names?\b|raws?\s*:)",
                    low,
                ):
                    if synopsis_lines:
                        break
                    continue
                if low.startswith("©") or "all rights reserved" in low:
                    continue
                if re.match(r"^https?://", low):
                    continue
                # Skip very short meta-like lines.
                if len(line) > 400:
                    # probably not synopsis
                    if synopsis_lines:
                        break
                    continue
                synopsis_lines.append(line)
                if len(" ".join(synopsis_lines)) > 2000:
                    break

        # Fallback: if no explicit synopsis, use the first paragraph-like block
        # from the intro post, but only for intro/synopsis pages.
        if not synopsis_lines and intro_url:
            is_intro = bool(
                re.search(
                    r"\b(?:introduction|introduce|synopsis)\b",
                    str(post.get("title") or "") + " " + _slug_of(intro_url),
                    re.IGNORECASE,
                )
            )
            if is_intro:
                for line in lines:
                    low = line.lower().strip()
                    if not line or len(line) < 30:
                        continue
                    if low.startswith("©") or "all rights reserved" in low:
                        continue
                    if re.match(
                        r"^(?:title|author|genre|status|translator|raws?|tags?|"
                        r"associated\s+names?|alternative\s+names?|chapters?|"
                        r"table\s+of\s+contents|notes?|disclaimer)\s*[:：]",
                        low,
                    ):
                        continue
                    if re.match(r"^https?://", low):
                        continue
                    if _chapterish_from_title(line) and len(line) < 80:
                        continue
                    synopsis_lines.append(line)
                    if len(" ".join(synopsis_lines)) > 1200:
                        break

        if synopsis_lines:
            # Trim trailing navigation/TOC junk.
            cleaned: List[str] = []
            for line in synopsis_lines:
                low = line.lower().strip()
                if re.match(
                    r"^(?:chapter\s+\d|prologue\b|epilogue\b|table\s+of\s+contents)\b",
                    low,
                ):
                    break
                cleaned.append(line)
            synopsis = "\n".join(cleaned).strip()
            if synopsis:
                novel.synopsis = synopsis[:4000]

    # -- Chapter body ----------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        post = self._fetch_post(chapter.url)
        content = str(post.get("content") or "")
        if not content:
            chapter.body = ""
            return

        # Password-protected posts.
        if post.get("has_password") or "post-password-form" in content:
            raise LNException(f"Password-protected chapter: {chapter.url}")

        soup = self.scraper.make_soup(content)
        # Remove known non-content blocks.
        for sel in (
            ".sharedaddy",
            ".wpcnt",
            ".jp-relatedposts",
            ".post-navigation",
            ".nav-links",
            "#jp-post-flair",
            ".wp-block-buttons",
            "script",
            "style",
            "noscript",
        ):
            for el in soup.select(sel):
                el.decompose()

        # Remove nav paragraphs/links.
        for el in list(soup.find_all(["p", "div", "span"])):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            low = text.lower()
            if low in {"previous", "next", "previous chapter", "next chapter"}:
                parent = el.parent
                el.decompose()
                if parent:
                    ptext = " ".join(parent.get_text(" ", strip=True).split()).lower()
                    if ptext in {
                        "",
                        "previous | next",
                        "previous next",
                        "next | previous",
                    }:
                        parent.decompose()
                continue
            # Pure navigation lines.
            if re.match(
                r"^(?:previous\s*(?:chapter)?\s*[|/]\s*next\s*(?:chapter)?|"
                r"next\s*(?:chapter)?\s*[|/]\s*previous\s*(?:chapter)?|"
                r"previous\s*chapter|next\s*chapter|table\s+of\s+contents|"
                r"index|home)$",
                low,
            ):
                el.decompose()
                continue

        # Remove watermark/copyright lines.
        for el in list(soup.find_all(["p", "div", "span", "small", "em", "strong"])):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if self._is_watermark_line(text):
                # If the element contains other substantial text, only remove this
                # text node-like content by decomposing the whole element when it
                # is short.
                if len(text) < 500:
                    el.decompose()
                continue
            # Inline watermark appended to a paragraph: strip the watermark text
            # but keep the rest.
            if "azurro4cielo" in text.lower() and len(text) < 500:
                # Try to clean the inline watermark.
                cleaned = self._strip_inline_watermark(text)
                if cleaned != text:
                    if cleaned.strip():
                        # Replace element text content with cleaned text.
                        if len(el.find_all()) == 0:
                            el.text = cleaned.strip()
                        else:
                            # complex element; just decompose if mostly watermark
                            if len(cleaned.strip()) < 20:
                                el.decompose()
                    else:
                        el.decompose()

        # Also remove any remaining images that are site badges/logos (rare).
        for img in list(soup.find_all("img")):
            src = str(img.get("src") or "")
            if re.search(r"wpcom-smileys|gravatar|pixel\.wp\.com", src, re.IGNORECASE):
                img.decompose()

        chapter.body = self.cleaner.extract_contents(soup.body or soup)

    @staticmethod
    def _is_watermark_line(text: str) -> bool:
        low = text.lower()
        if "azurro4cielo" in low and (
            "all rights reserved" in low
            or "translated for" in low
            or "posted and translated only for" in low
            or "do not make a copy" in low
            or "not authorized" in low
            or "posted without the permission" in low
            or "translated only for" in low
            or "this translation has been posted" in low
            or re.search(r"^©\s*\d{4}", text)
            or len(text) < 200
        ):
            return True
        if "all rights reserved" in low and "azurro" in low:
            return True
        if re.search(
            r"do not make a copy of (?:the|our) translations.*(?:pdf|distributable)",
            low,
        ):
            return True
        if re.search(r"forms? of reproduction.*not authorized", low):
            return True
        if re.search(r"posted and translated only for\s+azurro", low):
            return True
        if re.search(r"translated (?:by|only for)\s+azurro4cielo", low) and len(text) < 260:
            return True
        # Standalone translator credit line at top.
        return bool(re.match(r"^translator\s*[:：]\s*azurro\s*$", low))

    @staticmethod
    def _strip_inline_watermark(text: str) -> str:
        # Remove "This is translated bu azurro4cielo.wordpress.com" and similar.
        cleaned = re.sub(
            r"\s*This is translated\s+\w+\s+azurro4cielo\.wordpress\.com\.?\s*",
            " ",
            text,
            flags=re.IGNORECASE,
        )
        # Remove trailing/inline "azurro4cielo.wordpress.com" when it's a watermark tag.
        cleaned = re.sub(
            r"\s*azurro4cielo(?:\[dot\]|\.)wordpress(?:\[dot\]|\.)com\.?\s*",
            " ",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned
