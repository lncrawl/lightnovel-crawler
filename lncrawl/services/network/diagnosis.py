"""What a scraper failure means *here*, in terms an operator can act on.

The scraper says what happened, and what is left that could change it. Neither knows what this
application can offer, so neither can finish the thought, and "what would help" is the only part
of a diagnosis a person can act on. That is the split: :mod:`scraper.failure` owns the objective
half, and every string below names something lncrawl actually has (a setting of the browser, a
proxy list, the site logins). A library asserting them would be wrong for the next consumer.

Prose and fields are apart on purpose. :func:`describe` is for a person, and
:func:`diagnosis_extra` for the API, which would otherwise re-derive structure by parsing an
English sentence.
"""

from collections.abc import Callable, Iterator
from typing import Any

from scraper import (
    LAYERS,
    Layer,
    Remedy,
    blocking_layer,
    failure_kind,
    is_permanent,
    remedies,
    status_code,
    status_note,
    summarise,
)
from scraper.browser import SolverUnavailable
from scraper.failure import HTTP_ERROR, RENDER_FAILED, SOLVE_FAILED

from ...exceptions import LNException, ScraperErrorGroup

# Where lncrawl reads more into a status code than a library may. The scraper states the code
# plainly, and this replaces the whole sentence rather than appending to it. Keyed off
# `status_note` rather than its text: if the scraper rephrases, the override still lands, and
# lncrawl's wording is meant to win either way.
_STATUS_INFERENCE = {
    404: (
        "The page is not there. The site has removed it, or has moved it to an address that this"
        " source does not know yet."
    ),
}

# What to do about a failure that no remedy is known for, because the site did not cause it.
_ADVICE = {
    RENDER_FAILED: (
        "The site may have changed since this source was written, or this page is of another kind"
        " than the source expects."
    ),
    SOLVE_FAILED: (
        "The fault is in the browser where lncrawl runs, not in the site. Try again, and check the"
        " browser settings if it happens again."
    ),
}

_REMEDY = {
    Remedy.BROWSER: "A browser may get past this, and this request was made without one.",
    Remedy.PERSON: (
        "A person may get past the check in a browser window. One opens when Browser Window is set"
        " to auto in the browser settings and lncrawl runs on a computer with a screen."
    ),
    Remedy.ADDRESS: (
        "Another IP address may get past this. Add a proxy under Proxies in the settings, best a"
        " residential or a mobile one."
    ),
    Remedy.PAUSE: "Try again later.",
    Remedy.ACCOUNT: (
        "Only an account at the site opens this page. If the site is listed under Site Logins, save"
        " your login there."
    ),
    Remedy.SIGNATURE: "No setting here changes that.",
    Remedy.SERVICE: "If that does not help, lncrawl cannot read this site.",
}

_NO_REMEDY = (
    "No setting here changes that. If the site opens in your own browser, please report this error."
)


#: Says what helps on this server, given a remedy and whether the browser that is set up here could
#: not be used. Nothing where the words above will do. `ScraperService.advice` is the one there is.
Advise = Callable[[Remedy, bool], str]


def describe(error: BaseException, *, opening: str = "", advise: Advise | None = None) -> str:
    """One legible paragraph: what happened, what caused it, what would help.

    *opening* takes the place of the first sentence, and says when to try again if that is what
    helps.
    """
    parts = summarise(error)
    if opening:
        parts[0] = opening

    code = status_code(error)
    inference = _STATUS_INFERENCE.get(code) if code is not None else None
    if inference:
        note = status_note(code)
        parts = [inference if part == note else part for part in parts]

    parts.extend(_advice(error, advise, bool(opening)))
    return "\n".join(parts)


def _advice(error: BaseException, advise: Advise | None, time_is_said: bool) -> Iterator[str]:
    left = remedies(error)
    for remedy in left:
        if remedy is Remedy.PAUSE and time_is_said:
            continue
        here = advise(remedy, isinstance(error, SolverUnavailable)) if advise else ""
        yield here or _REMEDY[remedy]
    if left:
        return
    if blocking_layer(error) is not None:
        yield _NO_REMEDY
    elif advice := _ADVICE.get(failure_kind(error)):
        yield advice


def explain(error: BaseException, *, advise: Advise | None = None) -> str:
    """The words for a failure that somebody anticipated, and nothing for any other."""
    if isinstance(error, ScraperErrorGroup):
        return describe(error, advise=advise)
    if isinstance(error, LNException):
        from ...exceptions import ServerError

        return error.plain() if isinstance(error, ServerError) else str(error)
    return ""


def over_limit(error: BaseException) -> BaseException | None:
    """The refusal in *error* or behind it that is for how much the site was asked, if any.

    A hook raises the same error where the site says so in a page that only its definition reads.
    """
    return next((e for e in _behind(error) if blocking_layer(e) is Layer.BEHAVIOURAL), None)


def answer_behind(error: BaseException) -> Exception | None:
    """What the site did, where *error* is only what a source definition made of it.

    A definition that knows several addresses for a page has what became of each as the cause of
    its own error. A refusal says the most of them, and a page that is not there the least: the
    first address may be one that this novel never had.
    """

    def tells(answer: BaseException) -> tuple[bool, bool, bool]:
        layer = blocking_layer(answer)
        return layer is Layer.BEHAVIOURAL, layer is not None, failure_kind(answer) != HTTP_ERROR

    found = [e for e in _behind(error) if isinstance(e, ScraperErrorGroup)]
    return max(found, key=tells, default=None)


def _behind(error: BaseException) -> Iterator[BaseException]:
    """*error* and its causes, down to what has a layer, which is the answer of the site."""
    yield error
    if blocking_layer(error) is not None:
        return
    if isinstance(error, BaseExceptionGroup):
        causes = error.exceptions
    else:
        causes = (error.__cause__,) if error.__cause__ else ()
    for cause in causes:
        yield from _behind(cause)


def diagnosis_extra(error: BaseException) -> dict[str, Any]:
    """Structured fields for `Job.extra`, so nothing has to parse the prose.

    Each is also in `_OUTCOME_KEYS` of the job service, or a replay starts with the old one.
    """
    layer = blocking_layer(error)
    facts = LAYERS.get(layer) if layer is not None else None
    response = getattr(error, "response", None)
    return {
        "failure_kind": failure_kind(error),
        "failure_detail": getattr(error, "detail", "") or str(error),
        "failure_url": getattr(error, "url", "") or getattr(response, "url", "") or "",
        "status_code": status_code(error),
        "is_permanent": is_permanent(error),
        "remedies": [remedy.value for remedy in remedies(error)],
        "blocking_layer": int(layer) if layer is not None else None,
        "blocking_layer_name": str(layer) if layer is not None else None,
        "reads": facts.trait.value if facts is not None else None,
        "stance": facts.stance.value if facts is not None else None,
    }
