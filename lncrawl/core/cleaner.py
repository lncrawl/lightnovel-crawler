import itertools
import re
import sys
from typing import Any, TypeVar
import unicodedata

from bs4 import Comment, Tag
from scraper import PageSoup

T = TypeVar("T")

_RE_LINE_BREAK = re.compile(r"\s*[\t\n\v\f\r\x85\u2028\u2029]\s*")


class TextCleaner:
    def __init__(self) -> None:
        self.line_separator = "<br>"
        self.invisible_chars = [
            code
            for code in range(sys.maxunicode)
            if unicodedata.category(chr(code)) in {"Cf", "Cc"}
        ]
        self.unprintable_chars = itertools.chain(
            range(0x00, 0x20),
            range(0x7F, 0xA0),
            self.invisible_chars,
        )
        self.nonprintable_mapping = dict.fromkeys(self.unprintable_chars)
        self.bad_text_replacement = "\u2423"

        self.bad_text_regex: set[str | re.Pattern[str]] = set()
        self.bad_tag_text_pairs: dict[str, str | re.Pattern[str] | list[Any]] = {
            # a { tag-name: string or regex pattern } to remove.
            # the tag will be removed if the text inside contains the pattern
        }

        self.bad_tags: set[str] = {
            # tag names to remove
            "address",
            "amp-auto-ads",
            "audio",
            "button",
            "figcaption",
            "footer",
            "form",
            "header",
            "iframe",
            "input",
            "ins",
            "map",
            "nav",
            "noscript",
            "object",
            "output",
            "pirate",
            "script",
            "select",
            "source",
            "style",
            "textarea",
            "tfoot",
            "video",
        }
        self.bad_css: set[str] = {
            # css selector to select and remove tags
            ".adblock-service",
            ".sharedaddy",
            ".saboxplugin-wrap",
            ".adbox",
            ".ads-middle",
            ".ads",
            ".adsbygoogle",
            ".adsense-code",
            ".cb_p6_patreon_button",
            ".code-block",
            ".ezoic-ad-adaptive",
            ".ezoic-ad",
            ".ezoic-adpicker-ad",
            ".googlepublisherads",
            ".inline-ad-slot",
            ".jp-relatedposts",
            ".wp-post-navigation",
            "a[href*='patreon.com']",
            "a[href*='paypal.me']",
        }
        self.p_block_tags: set[str] = {
            # tags that can be used as paragraph break
            "article",
            "aside",
            "div",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "main",
            "p",
            "section",
        }
        self.unchanged_tags: set[str] = {
            # tags to keep unchanged with text and attributes
            "canvas",
            "img",
            "pre",
        }
        self.plain_text_tags: set[str] = {
            # tags that will be joined together in a paragraph
            "a",
            "abbr",
            "acronym",
            "label",
            "span",
            "time",
        }
        self.substitutions: dict[str, str] = {
            # replace one string with another one
            # "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
            r"\u003c": "&lt;",
            r"\u003e": "&gt;",
            # '"s': "'s",
            # "“s": "'s",
            # "”s": "'s",
        }
        self.whitelist_attributes: set[str] = {
            # the attributes to keep while cleaning a tag
            "src",
            "style",
            # table and table children attributes
            "colspan",
            "rowspan",
            "headers",
            "scope",
            "axis",
            "id",  # id required for headers ref
        }
        self.whitelist_css_property: set[str] = {
            # the css styles to keep while cleaning style tag
            "font-style",
            "font-weight",
        }
        self.image_src_attributes: set[str] = {
            "data-lazy-src",
            "data-src",
            "src",
        }

    def extract_contents(self, tag: Tag | PageSoup | None) -> str:
        if isinstance(tag, PageSoup):
            tag = tag.tag
        if not isinstance(tag, Tag):
            return ""
        self.clean_contents(tag)
        body = self.extract_paragraphs(tag)
        paragraphs = " ".join(body).split(self.line_separator)
        combined = "".join([f"<p>{p.strip()}</p>" for p in paragraphs if p.strip()])
        return self.remove_bad_texts(combined)

    def clean_contents(self, div: T) -> T:
        if isinstance(div, PageSoup):
            tag = self.clean_contents(div.tag)
            return PageSoup(tag)  # type: ignore[return-value]

        if not isinstance(div, Tag):
            return div

        if self.bad_css:
            for bad in div.select(",".join(self.bad_css)):
                bad.extract()

        if self.bad_tag_text_pairs:
            for tag in div.select(",".join(self.bad_tag_text_pairs.keys())):
                if self.tag_contains_bad_text(tag):
                    tag.extract()

        for tag in div.find_all(True):
            if isinstance(tag, Comment):
                tag.extract()  # Remove comments
                continue
            if not isinstance(tag, Tag):
                continue  # Skip elements that are not a Tag
            if tag.name in self.bad_tags:
                tag.extract()  # Remove bad tags
            elif tag.name in ["br", "hr"]:
                self.extract_on_duplicate_sibling(tag)
            elif tag.name == "img":
                self.clean_image(tag)
            else:
                self.clean_attributes(tag)

        self.clean_attributes(div)
        return div  # type:ignore

    def clean_text(self, text) -> str:
        # A line break in the source of a page is only a space, and dropping it joins two words.
        text = _RE_LINE_BREAK.sub(" ", str(text)).strip()
        text = text.translate(self.nonprintable_mapping)
        if not self.substitutions:
            return text
        if not hasattr(self, "_subs_"):
            # Where two keys differ only in case, the lowercase one wins.
            self._subs_map_ = {
                **{k.lower(): v for k, v in self.substitutions.items()},
                **self.substitutions,
            }
            self._subs_ = re.compile(
                "|".join(re.escape(x) for x in self.substitutions),
                flags=re.IGNORECASE,
            )
        # The pattern also matches letters that lower() leaves as they are, such as the dotless i.
        text = self._subs_.sub(lambda m: self._subs_map_.get(m.group(0).lower(), m.group(0)), text)
        return text

    def extract_on_duplicate_sibling(self, tag: Tag):
        next_tag = tag.next_sibling
        if not isinstance(next_tag, Tag):
            return
        if next_tag.name == tag.name:
            tag.extract()

    def clean_attributes(self, tag: Tag):
        attrs = {}
        for name, value in tag.attrs.items():
            if name not in self.whitelist_attributes:
                continue
            if name == "style":
                value = self.clean_style_value(str(value))
            if value:
                attrs[name] = value
        tag.attrs = attrs

    def tag_contains_bad_text(self, tag: Tag) -> bool:
        pattern = self.bad_tag_text_pairs.get(tag.name)
        if not tag.text:
            return True
        if not pattern:
            return False
        if isinstance(pattern, list):
            pattern = "|".join([f"({x})" for x in pattern if x])
        if not isinstance(pattern, re.Pattern):
            pattern = re.compile(pattern, re.M)
            self.bad_tag_text_pairs[tag.name] = pattern
        return bool(pattern.search(tag.text))

    def clean_image(self, tag: Tag):
        src = None
        for name in self.image_src_attributes:
            src = tag.get(name)
            if src:
                break
        if not src:
            tag.extract()
        else:
            tag.attrs = {"src": src}

    def clean_style_value(self, style: str) -> str:
        clean_css = []
        css = {
            item[0].strip().lower(): item[1].strip()
            for item in [x.split(":", 1) for x in style.split(";")]
            if len(item) == 2 and item[0].strip()
        }
        for name in self.whitelist_css_property:
            value = css.get(name)
            if value:
                clean_css.append(f"{name}:{value}")
        return ";".join(clean_css)

    def extract_paragraphs(self, tag) -> list:
        if not isinstance(tag, Tag):
            return []

        body = []
        for elem in tag.contents:
            if isinstance(elem, Comment):
                continue
            if not isinstance(elem, Tag):
                body.append(self.clean_text(elem))
                continue
            if elem.name in self.unchanged_tags:
                body.append(str(elem))
                continue
            if elem.name == "hr":
                body.append(self.line_separator)
                continue
            if elem.name == "br":
                body.append(self.line_separator)
                continue

            is_block = elem.name in self.p_block_tags
            is_plain = elem.name in self.plain_text_tags
            content = " ".join(self.extract_paragraphs(elem))

            if is_block:
                body.append(self.line_separator)

            for line in content.split(self.line_separator):
                line = line.strip()
                if not line:
                    continue
                if not (is_plain or is_block):
                    line = f"<{elem.name}>{line}</{elem.name}>"
                body.append(line)
                body.append(self.line_separator)

            if body and body[-1] == self.line_separator and not is_block:
                body.pop()

        return [x.strip() for x in body if x.strip()]

    def remove_bad_texts(self, text: str) -> str:
        text = str(text or "").strip()
        if not (text and self.bad_text_regex):
            return text
        if not hasattr(self, "__blacklist__"):
            pattern = re.compile("|".join([f"({r})" for r in self.bad_text_regex]))
            self.__blacklist__ = pattern
        return self.__blacklist__.sub(self.bad_text_replacement, text)
