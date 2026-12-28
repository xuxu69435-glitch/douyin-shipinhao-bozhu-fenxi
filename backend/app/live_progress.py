"""Bounded, process-local previews. Never persist raw model responses or credentials."""
import asyncio
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from time import monotonic


_current = ContextVar("video_progress", default=None)
_video = ContextVar("progress_video", default=("", ""))


def emit(kind, text, start_ms=None, end_ms=None):
    stream = _current.get()
    if stream is not None and text:
        stream.append(kind, str(text)[:600], *_video.get(), start_ms, end_ms)


def bind_video(video_id, title):
    # The worker resets this context on exit. Each batch consumer has its own context.
    _video.set((video_id, (title or "")[:100]))


@contextmanager
def timed(label):
    start = monotonic()
    try:
        yield
    finally:
        emit("timing", f"{label}用时 {monotonic() - start:.1f} 秒")


class _Stream:
    def __init__(self, first_id):
        self.loop = asyncio.get_running_loop()
        self.changed = asyncio.Event()
        self.lock = Lock()
        self.rows = deque(maxlen=320)
        self.start = monotonic()
        self.end = None
        self.cursor = first_id
        self.closed = False

    def append(self, kind, text, video_id, title, start_ms, end_ms):
        # Invalid surrogates in an untrusted partial JSON string must not break
        # the subsequent HTTP response and effectively stall every later poll.
        text = text.encode("utf-8", "replace").decode()
        with self.lock:
            if self.closed:
                return
            self.cursor += 1
            self.rows.append(dict(id=self.cursor, kind=kind, text=text, video_id=video_id,
                                  title=title, start_ms=start_ms, end_ms=end_ms,
                                  elapsed_ms=round((monotonic() - self.start) * 1000)))
        self.loop.call_soon_threadsafe(self.changed.set)

    async def read(self, after, wait_ms):
        deadline = monotonic() + wait_ms / 1000
        while True:
            self.changed.clear()
            with self.lock:
                reset = after > self.cursor or bool(self.rows and after < self.rows[0]["id"] - 1)
                rows = [row for row in self.rows if reset or row["id"] > after]
                remaining = deadline - monotonic()
                if rows or reset or self.closed or remaining <= 0:
                    return dict(cursor=self.cursor, reset=reset, events=rows,
                                elapsed_ms=round(((self.end or monotonic()) - self.start) * 1000))
            try:
                await asyncio.wait_for(self.changed.wait(), remaining)
            except TimeoutError:
                pass


class TaskProgress:
    """Owned by one SingleWorker. Mutate the task map only on its event loop."""
    def __init__(self):
        self.streams = OrderedDict()
        self.cursor = 0

    @contextmanager
    def run(self, task_id):
        stream = _Stream(self.cursor + 1)
        self.streams[task_id] = stream
        self.streams.move_to_end(task_id)
        if len(self.streams) > 8:
            self.streams.popitem(last=False)
        token = _current.set(stream)
        video = _video.set(("", ""))
        try:
            emit("status", "任务已启动，正在准备材料")
            yield
        finally:
            with stream.lock:
                stream.closed = True
                stream.end = monotonic()
                self.cursor = stream.cursor
            stream.changed.set()
            _video.reset(video)
            _current.reset(token)

    async def read(self, task_id, after, wait_ms):
        stream = self.streams.get(task_id)
        if stream is None:
            return dict(cursor=0, reset=bool(after), events=[])
        return await stream.read(after, wait_ms)
