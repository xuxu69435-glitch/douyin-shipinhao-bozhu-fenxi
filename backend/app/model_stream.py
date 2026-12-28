"""Stream only public analysis fields. Full drafts still go through the evidence harness."""
import json
import re

from .live_progress import emit


class DraftPreview:
    """Incrementally decode top-level JSON fields, skipping nested/deliberation data."""
    _key = re.compile(r'\s*"([a-zA-Z0-9_]+)"\s*:\s*')
    _decoder = json.JSONDecoder()

    def __init__(self):
        self.buffer = ""
        self.separator = "{"
        self.printed = 0
        self.done = False

    def feed(self, delta):
        if self.done or not delta:
            return
        self.buffer += delta
        if len(self.buffer) > 65_536:
            self.done = True
            return
        while True:
            self.buffer = self.buffer.lstrip()
            if not self.buffer.startswith(self.separator):
                return
            key = self._key.match(self.buffer, 1)
            if not key or key.end() == len(self.buffer):
                return
            name = key[1]
            try:
                value, end = self._decoder.raw_decode(self.buffer, key.end())
            except (ValueError, RecursionError):
                # Only an unfinished *string* from an allowed field may be shown.
                # Wait for a complete JSON escape (including UTF-16 surrogate pairs).
                if name == "summary" and self.buffer[key.end()] == '"':
                    try:
                        value = json.loads(self.buffer[key.end():] + '"')
                    except ValueError:
                        return
                    self._summary(value)
                return
            if name == "summary" and isinstance(value, str):
                self._summary(value)
            elif name == "propagation" and isinstance(value, dict):
                self._line("传播结构", value.get("thesis"))
                mechanisms = value.get("mechanisms")
                if isinstance(mechanisms, list):
                    for entry in mechanisms[:4]:
                        if isinstance(entry, dict):
                            self._line("判断依据", entry.get("explanation"))
            elif name in ("key_claims", "visual_observations", "cross_checks", "edit_suggestions") and isinstance(value, list):
                label = {"key_claims": "主要观点", "visual_observations": "画面",
                         "cross_checks": "对照", "edit_suggestions": "试改"}[name]
                for row in value[:2]:
                    if isinstance(row, dict):
                        self._line(label, row.get("action" if name == "edit_suggestions" else "text"))
            self.buffer = self.buffer[end:]
            self.separator = ","
            self.printed = 0

    def _summary(self, value):
        value = value[:600].encode("utf8", "ignore").decode()
        if len(value) > self.printed:
            emit("model", value[self.printed:])
            self.printed = len(value)

    @staticmethod
    def _line(label, value):
        if isinstance(value, str) and value.strip():
            emit("model", f"\n{label} · {value[:180].encode('utf8', 'ignore').decode()}\n")


async def _events(response):
    record = []
    size = 0
    async for line in response.aiter_lines():
        size += len(line)
        if size > 2_000_000:
            raise ValueError("模型响应超过接收上限")
        if line.startswith("data:"):
            record.append(line[5:].lstrip())
        elif not line and record:
            yield "\n".join(record)
            record = []
    if record:
        yield "\n".join(record)


async def chat_completion(response):
    """Accept SSE and compatible endpoints returning ordinary JSON despite stream=true."""
    if "text/event-stream" not in response.headers.get("content-type", "").lower():
        buf = bytearray()
        async for chunk in response.aiter_bytes():
            if len(buf) + len(chunk) > 2_000_000:
                raise ValueError("模型响应超过接收上限")
            buf.extend(chunk)
        data = json.loads(buf)
        choice = data["choices"][0]
        if not isinstance(choice, dict):
            raise ValueError("模型响应缺少有效选项")
        if choice.get("finish_reason") not in {None, "stop"}:
            raise ValueError("模型输出未完整结束，未保存本次结果")
        text = choice["message"]["content"]
        if not isinstance(text, str) or len(text) > 65_536:
            raise ValueError("模型未返回 JSON 字符串")
        return text, data.get("usage")
    text, usage, finished = "", None, False
    preview = DraftPreview()
    async for value in _events(response):
        if value == "[DONE]":
            finished = True
            break
        event = json.loads(value)
        if not isinstance(event, dict) or event.get("error"):
            raise ValueError("模型返回无效事件")
        if event.get("usage"):
            usage = event["usage"]
        for choice in event.get("choices") or []:
            if not isinstance(choice, dict) or not isinstance(choice.get("delta") or {}, dict):
                raise ValueError("模型事件格式错误")
            if choice.get("index", 0) != 0:
                continue
            reason = choice.get("finish_reason")
            if reason is not None:
                if reason != "stop":
                    raise ValueError("模型提前停止，未保存不完整结果")
                finished = True
            # Never forward reasoning_content, tool calls, credentials or raw SSE.
            delta = (choice.get("delta") or {}).get("content") or ""
            if not isinstance(delta, str) or len(text) + len(delta) > 65_536:
                raise ValueError("模型输出不合法或超出字符上限")
            text += delta
            preview.feed(delta)
    if not text or not finished:
        raise ValueError("模型响应中断，未保存不完整结果")
    return text, usage
