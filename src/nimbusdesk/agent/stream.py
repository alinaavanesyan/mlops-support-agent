"""SSE with a single writer, ASGI backpressure and explicit client cancellation."""

import asyncio
from time import perf_counter

from fastapi import HTTPException, Response

from nimbusdesk.rag.corpus import canonical


class Events(Response):
    media_type = "text/event-stream"

    def __init__(self, request, execute):
        super().__init__(headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        del self.headers["content-length"]
        self.request, self.execute = request, execute

    async def __call__(self, scope, receive, send):
        request = self.request

        async def watch():
            while (await receive())["type"] != "http.disconnect":
                pass

        async def produce():
            started = False
            with request.app.state.tracer.start_as_current_span(
                "answer.stream", record_exception=False, set_status_on_exception=False
            ) as span:

                async def emit(event, data):
                    nonlocal started
                    async with asyncio.timeout(10):
                        if not started:
                            await send(
                                {
                                    "type": "http.response.start",
                                    "status": 200,
                                    "headers": self.raw_headers,
                                }
                            )
                            started = True
                        frame = f"event: {event}\ndata: {canonical(data)}\n\n".encode()
                        await send({"type": "http.response.body", "body": frame, "more_body": True})
                        if event == "answer_delta" and data["offset"] == 0:
                            span.set_attribute(
                                "answer.ttft_ms", (perf_counter() - request.state.started) * 1000
                            )

                try:
                    result = await self.execute(emit)
                    await emit("done", result)
                    span.set_attribute("answer.status", result["status"])
                except HTTPException as e:
                    await emit("error", {"status": e.status_code, "reason": e.detail})
                    span.set_attribute("answer.status", "error")
                except (asyncio.CancelledError, OSError, TimeoutError):
                    span.set_attribute("answer.status", "cancelled")
                    return
                await send({"type": "http.response.body", "body": b"", "more_body": False})

        task = asyncio.create_task(produce())
        watcher = asyncio.create_task(watch())
        try:
            done, _ = await asyncio.wait((task, watcher), return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                await task
        finally:
            watcher.cancel()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, watcher, return_exceptions=True)
