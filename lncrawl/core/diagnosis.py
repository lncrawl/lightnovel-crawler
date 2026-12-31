"""What a scraper failure means *here*, in terms an operator can act on.

The scraper says what happened and what the binding detection layer reads. Neither
sentence knows what this application can offer, so neither can finish the thought, and
"what would help" is the only part of a diagnosis a person can act on. That is the split:
:mod:`scraper.failure` owns the objective half, and every string below names something
lncrawl actually has (a crawler setting, a proxy list, a browser toggle). A library
asserting them would be wrong for the next consumer.

Two functions rather than one on purpose. :func:`describe` is prose for a person,
:func:`diagnosis_extra` is fields for the API, and folding them together would leave the
endpoint re-deriving structure by parsing an English sentence.
"""

from typing import Any

from scraper import (
    LAYERS,
    Layer,
    Stance,
    blocking_layer,
    failure_kind,
    is_permanent,
    reads,
    status_code,
    status_note,
    summarise,
)
from scraper.failure import RENDER_FAILED, SOLVE_FAILED

# Where lncrawl reads more into a status code than a library may. That a 404 means a
# source's URL scheme has changed is true of a novel site and not of the web, so the
# scraper states the code plainly and this replaces the whole sentence rather than
# appending to it. Keyed off `status_note` rather than its text: if the scraper rephrases,
# the override still lands, and lncrawl's wording is meant to win either way.
_STATUS_INFERENCE = {
    404: "The page is not there. This source's URLs have almost certainly changed.",
}

# What to do about a failure the layer model has nothing to say about, because the site
# did not cause it. Keyed by kind rather than by stance for exactly that reason: our own
# browser came back empty-handed, and no amount of knowing what the site reads helps.
_ADVICE = {
    RENDER_FAILED: (
        "Either the element this source waits for never appears, or the page needs longer"
        " than the render timeout allows. A selector that matches the page shell rather"
        " than its content is the usual cause."
    ),
    SOLVE_FAILED: (
        "Check that a browser is installed and able to open a window, and that the solve"
        " timeout leaves it enough time. This is a problem on this machine, not the site"
        " refusing us."
    ),
}

_REMEDY = {
    Stance.SATISFY: (
        "the way the scraper sends requests has to change. That is the scraper's own work,"
        " not a setting here"
    ),
    Stance.LEASE: (
        "only a better address helps, such as a proxy or a tor-pool added under Proxies in the settings"
    ),
    Stance.ACCUMULATE: (
        "a slower rate limit for this source helps. Changing address does not, because"
        " that throws away the history the site is measuring"
    ),
    Stance.SOLVE: "a real browser clears this once per site",
    Stance.AVOID: (
        "there is nothing to get past, and the source should stop requesting whatever set it off"
    ),
    Stance.DELEGATE: (
        "the only thing left is a paid per-request service, which lncrawl does not support."
        " There is nothing to configure here, and this source is beyond what lncrawl can reach"
    ),
    Stance.REFUSE: (
        "there is no way around it. This content needs valid credentials or a registered"
        " signing key"
    ),
}


def describe(error: BaseException, *, url: str = "", no_browser: str = "") -> str:
    """One legible paragraph: what happened, what caused it, what would help.

    *no_browser* is why this installation has no browser to use, and is said only where a
    browser is what would have helped.
    """
    parts = summarise(error, url=url)

    code = status_code(error)
    inference = _STATUS_INFERENCE.get(code) if code is not None else None
    if inference:
        note = status_note(code)
        parts = [inference if part == note else part for part in parts]

    layer = blocking_layer(error)
    facts = LAYERS.get(layer) if layer is not None else None
    if facts is not None:
        parts.append(f"It reads {reads(facts.trait)}, so {_REMEDY[facts.stance]}.")
        if facts.stance is Stance.SOLVE and no_browser:
            parts.append(no_browser)

    advice = _ADVICE.get(failure_kind(error))
    if advice:
        parts.append(advice)

    return "\n".join(parts)


def over_limit(error: BaseException) -> BaseException | None:
    """The refusal in *error* or behind it that is for how much the site was asked, if any.

    A hook raises the same error where the site says so in a page that only its definition reads.
    A definition that knows several addresses for a page has the refusal of each as the cause of
    its own error.
    """
    layer = blocking_layer(error)
    if layer is not None:
        return error if layer is Layer.BEHAVIOURAL else None
    if isinstance(error, BaseExceptionGroup):
        causes = error.exceptions
    else:
        causes = (error.__cause__,) if error.__cause__ else ()
    return next((found for cause in causes if (found := over_limit(cause))), None)


def diagnosis_extra(error: BaseException) -> dict[str, Any]:
    """Structured fields for `Job.extra`, so nothing has to parse the prose."""
    layer = blocking_layer(error)
    facts = LAYERS.get(layer) if layer is not None else None
    return {
        "failure_kind": failure_kind(error),
        "failure_detail": getattr(error, "detail", "") or str(error),
        "failure_url": getattr(error, "url", "") or "",
        "status_code": status_code(error),
        "is_permanent": is_permanent(error),
        "blocking_layer": int(layer) if layer is not None else None,
        "blocking_layer_name": str(layer) if layer is not None else None,
        "reads": facts.trait.value if facts is not None else None,
        "stance": facts.stance.value if facts is not None else None,
    }
