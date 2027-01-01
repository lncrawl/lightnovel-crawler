"""Splitting an exception into the part a reader needs and the part a debugger needs.

Both halves are kept in full. A job used to store its stack and its message in one
string, which left every reader — the failure email, the web UI — guessing which line
of it to show, and each of them guessed the last one. Separating them is a change of
shape, not of content: nothing here summarises, truncates or redacts.
"""

import traceback


def full_traceback(error: BaseException) -> str:
    """The complete stack behind *error*, exactly as Python formats it."""
    lines = traceback.format_exception(
        type(error),
        value=error,
        tb=error.__traceback__,
        chain=True,
    )
    return "".join(lines).strip()


def first_line(error: BaseException) -> str:
    """What *error* says, and of one from the database only the words of its driver."""
    text = str(getattr(error, "orig", None) or error).strip()
    return text.splitlines()[0] if text else type(error).__name__


def unexpected_message(error: BaseException, kind: str | None = None) -> str:
    """A plain-language line for a failure nothing anticipated.

    Says whose fault it is, because a site that refuses wants another response from whoever
    reads it and looks identical from a failed job.
    """
    what = f"{kind} job" if kind else "job"
    detail = str(error).strip()
    head = (
        f"An unexpected error stopped this {what}. The fault is in lncrawl or, where a site was"
        " read, in its source. Please report it."
    )
    name = type(error).__name__
    return f"{head}\n{name}: {detail}" if detail else f"{head}\n{name}"
