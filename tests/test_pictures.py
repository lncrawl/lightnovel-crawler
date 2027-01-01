"""The pictures of a chapter: emoji that are text, and those that a book leaves out."""

from types import SimpleNamespace

import pytest

from lncrawl.context import ctx
from lncrawl.services.binder.pictures import BookPictures
from lncrawl.utils.safe_html import safe_html

WORDPRESS = "https://s.w.org/images/core/emoji"


@pytest.mark.parametrize(
    ("address", "text"),
    [
        (f"{WORDPRESS}/11/svg/21a9.svg", "\u21a9"),
        (f"{WORDPRESS}/17.0.2/72x72/1f512.png", "\U0001f512"),
        (f"{WORDPRESS}/11/svg/1f468-200d-1f469.svg?ver=1", "\U0001f468\u200d\U0001f469"),
        ("https://s0.wp.com/wpcom-smileys/twemoji/2/svg/a9.svg", "\xa9"),
        ("https://cdn.jsdelivr.net/gh/twitter/twemoji@14.0.2/assets/svg/2764.svg", "\u2764"),
        (f"{WORDPRESS}/11/svg/3c.svg", "&lt;"),
        (f"{WORDPRESS}/11/svg/d83d.svg", "\ufffd"),
    ],
)
def test_the_picture_of_an_emoji_becomes_the_emoji(address, text):
    html = f'<p>Note <img class="emoji" src="{address}" alt=":arrow:"></p>'
    assert safe_html(html) == f"<p>Note {text}</p>"
    assert safe_html(html, images=False) == f"<p>Note {text}</p>"


@pytest.mark.parametrize(
    "address",
    [
        "https://example.com/emoji/2018/2018.png",
        "https://example.com/uploads/svg/21a9.svg",
        "https://example.com/emoji/svg/cover.svg",
        "https://example.com/72x72/1234.png",
    ],
)
def test_any_other_picture_stays(address):
    assert f'src="{address}"' in safe_html(f'<p><img src="{address}"></p>')


@pytest.fixture
def pictures(monkeypatch) -> BookPictures:
    """Those of a novel where `twin` shows the same picture as `here`, and `gone` was not downloaded."""
    found = [
        SimpleNamespace(id="here", url="https://example.com/1.jpg", is_available=True),
        SimpleNamespace(id="twin", url="https://example.com/1.jpg", is_available=False),
        SimpleNamespace(id="gone", url="https://example.com/2.jpg", is_available=False),
    ]
    monkeypatch.setattr(ctx.images, "list", lambda **kwargs: found)
    return BookPictures(SimpleNamespace(novel_id="novel"), None)  # type: ignore[arg-type]


def picture(name: str) -> str:
    return f'<img src="images/{name}.jpg" alt="{name}"/>'


def test_a_book_leaves_out_a_picture_that_was_not_downloaded(pictures):
    text = f"<p>one</p><p> {picture('gone')} </p><p>two {picture('gone')}three</p>"
    assert pictures.point(text) == "<p>one</p><p>two three</p>"


def test_a_book_keeps_every_picture_that_it_has(pictures):
    text = f"<p>{picture('here')}</p><p>{picture('twin')}{picture('gone')}</p>"
    kept = '<img src="images/here.jpg" alt="{}"/>'
    assert pictures.point(text) == f"<p>{kept.format('here')}</p><p>{kept.format('twin')}</p>"
