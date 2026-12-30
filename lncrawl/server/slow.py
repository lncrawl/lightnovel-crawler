"""Answers that can take longer than a proxy waits for a silent response."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from typing import Any

from fastapi.responses import StreamingResponse
from pydantic import BaseModel

#: Seconds between two signs of life.
BEAT = 10


def slow_json(work: Callable[..., BaseModel], *args: Any, **kwargs: Any) -> StreamingResponse:
    """Run *work* on a thread, and send the JSON of what it returns.

    The status is sent before the work ends, so *work* has to answer with what went wrong at the
    site. Whatever the caller can refuse at once is refused before this.
    """

    async def respond() -> AsyncGenerator[str, None]:
        task = asyncio.create_task(asyncio.to_thread(work, *args, **kwargs))
        # JSON may start with any amount of whitespace.
        while not (await asyncio.wait([task], timeout=BEAT))[0]:
            yield " "
        yield task.result().model_dump_json()

    return StreamingResponse(respond(), media_type="application/json")
