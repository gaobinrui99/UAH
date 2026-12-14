"""Isolated A0 explanation trial. Never starts, installs or pulls a model."""
from __future__ import annotations

import hashlib
from http.client import HTTPConnection, HTTPException
import json
from threading import Lock
import time
from typing import Literal

from .. import models
from ..goals import TargetId
from ..resources import Guard
from ..settings import OllamaPins, Strict, unique


_TAGS = {"uah-neohorse:4b": "primary", "uah-huihui:4b": "backup"}
# Exact LF bytes between TEMPLATE delimiters in tools/ollama-trial.sh.
_TEMPLATE = "2e2937ec3ade39f7cb8ed9ec7b2190f49b316d4fce59a39cc989723bacffea1f"
# CP2: show reports NeoHorse's embedded GGUF template and Qwen3's manifest layer.
_LIVE_TEMPLATES = {
    ("uah-neohorse:4b", "493f0aba6905785d964f42b5e14bd645511c1d052746557e46c1b83cc9203eec"):
        "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715",
    ("uah-huihui:4b", "0cbee2a37a7941b958ef1e01357e5c3c34b2ce0821a1f6c72b58f55cdc72ae90"):
        _TEMPLATE,
}
_LIMIT = 1024 * 1024
_RUNTIME = Lock()


class Evidence(models.Observation):
    evidence_id: TargetId


class Request(models.ExplanationRequest):
    route: Literal["local"]
    task_id: TargetId
    evidence: Evidence


class Result(Strict):
    simulated: bool
    tag: str | None = None
    reported_tag: str | None = None
    version: str | None = None
    digest: str | None = None
    template_sha256: str | None = None
    elapsed_ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    release: Literal["not_started", "unknown", "confirmed"] = "not_started"
    candidate: models.Explanation | None = None
    error: str | None = None

    def display(self):
        mode = "模拟" if self.simulated else "本地试验"
        outcome = f"未采纳 · {self.error}" if self.error else "候选通过"
        release = {"not_started": "未启动", "unknown": "卸载未确认", "confirmed": "已确认卸载"}
        mismatch = f" · 回包 {self.reported_tag or '未知标签'}" if self.error == "label" else ""
        return (f"[{mode}] {self.tag or '未匹配'}{mismatch} · Ollama {self.version or '未核验'} · "
                f"{outcome} · {self.elapsed_ms} ms · {release[self.release]}")


class _Failure(Exception):
    pass


def _loopback(path, body, timeout):
    """No environment proxy, redirect handling, download or service management."""
    if path not in ("version", "tags", "ps", "show", "chat", "generate"):
        raise _Failure("endpoint")
    connection = HTTPConnection("127.0.0.1", 18439, timeout=timeout)
    try:
        payload = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        connection.request("GET" if body is None else "POST", "/api/" + path,
                           body=payload, headers={"Content-Type": "application/json"})
        with connection.getresponse() as response:
            return response.status, response.read(_LIMIT + 1)
    finally:
        connection.close()


def _object(raw):
    def invalid(_):
        raise ValueError("non-finite number")

    value = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    if not isinstance(value, dict):
        raise _Failure("invalid")
    return value


def _payload(req, tag, threads):
    facts = dict(task_id=req.task_id, **req.evidence.model_dump())
    instruction = ("只返回符合指定格式的 JSON，原样复制 task_id 和 evidence_id。"
                   "仅当 stopped 且 no_paper 时用 paper_possible、check_tray、clarify=false，"
                   "其余用 unknown、ask_user、clarify=true。action 必须为 null。")
    return dict(model=tag, stream=False, think=False, format=models.Explanation.model_json_schema(),
                messages=[dict(role="system", content=instruction),
                          dict(role="user", content=json.dumps(facts))],
                options=dict(temperature=0, num_ctx=2048, num_thread=threads, num_predict=256))


def _candidate(reply, tag, req, record):
    if reply.get("model") in tuple(_TAGS):
        record["reported_tag"] = reply["model"]
    if reply.get("model") != tag:
        raise _Failure("label")
    if reply.get("done") is not True or reply.get("done_reason") != "stop":
        raise _Failure("incomplete")
    inp, out = reply.get("prompt_eval_count"), reply.get("eval_count")
    if type(inp) is not int or type(out) is not int or not (0 < out <= 256 and 0 < inp <= 2048 - out):
        raise _Failure("limits")
    record.update(input_tokens=inp, output_tokens=out)
    msg = reply.get("message")
    if (not isinstance(msg, dict) or msg.get("role") != "assistant"
            or any(obj.get(key) for obj in (reply, msg) for key in ("images", "tool_calls", "action"))
            or not isinstance(msg.get("content"), str) or len(msg["content"]) > 4096):
        raise _Failure("invalid")
    parsed = models.Explanation.model_validate(_object(msg["content"]))
    if parsed.task_id != req.task_id or parsed.evidence_id != req.evidence.evidence_id:
        raise _Failure("identity")
    if parsed != models.rules(req):
        raise _Failure("unsupported")
    return parsed


class Trial:
    def __init__(self, pins: OllamaPins | None, *, simulate=None, enable_loopback=False, clock=time.time):
        self._pins = OllamaPins.model_validate(pins.model_dump()) if pins else None
        self._simulated = simulate is not None
        self._send = simulate if self._simulated else (_loopback if enable_loopback is True else None)
        self._clock = clock
        self._blocked = False

    def _call(self, deadline, path, body=None):
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise _Failure("expired")
        status, raw = self._send(path, body, remaining)
        if self._clock() >= deadline:
            raise _Failure("expired")
        if status != 200:
            raise _Failure("runtime")
        if not isinstance(raw, bytes) or len(raw) > _LIMIT:
            raise _Failure("invalid")
        data = _object(raw.decode("utf8"))
        if "error" in data:
            raise _Failure("runtime")
        return data

    def _verify(self, deadline, tag, record):
        version = self._call(deadline, "version").get("version")
        if version != self._pins.version:
            raise _Failure("version")
        record["version"] = version
        entries = self._call(deadline, "tags").get("models")
        if not isinstance(entries, list) or not all(isinstance(row, dict) for row in entries):
            raise _Failure("inventory")
        found = [row.get("digest") for row in entries if row.get("name") == tag]
        if found != [getattr(self._pins, _TAGS[tag])]:
            raise _Failure("digest")
        record.update(tag=tag, digest=found[0])
        info = self._call(deadline, "show", dict(model=tag))
        template = info.get("template")
        details = info.get("details")
        if not isinstance(details, dict) or details.get("quantization_level") != "Q4_K_M":
            raise _Failure("quantization")
        expected = _LIVE_TEMPLATES.get((tag, found[0]), _TEMPLATE if self._simulated else None)
        if not isinstance(template, str) or hashlib.sha256(template.encode()).hexdigest() != expected:
            raise _Failure("template")
        record["template_sha256"] = expected
        if self._call(deadline, "ps").get("models") != []:
            raise _Failure("resident")

    def _unload(self, tag):
        deadline = self._clock() + 5
        data = self._call(deadline, "generate", dict(model=tag, keep_alive=0, stream=False))
        if (data.get("model") != tag or data.get("done") is not True
                or data.get("done_reason") != "unload" or self._call(deadline, "ps").get("models") != []):
            raise _Failure("unload")

    def explain(self, req: Request, tag: str, guard: Guard) -> Result:
        record = dict(simulated=self._simulated)
        if self._pins is None or self._send is None:
            return Result(**record, error="disabled")
        if not isinstance(tag, str) or tag not in _TAGS:
            return Result(**record, error="unselected")
        start = self._clock()
        if not _RUNTIME.acquire(blocking=False):
            return Result(**record, error="busy")
        lease = None
        try:
            if self._blocked:
                raise _Failure("blocked")
            req = Request.model_validate(req.model_dump(warnings=False))
            deadline = min(req.deadline, start + 120)
            if start >= deadline:
                raise _Failure("expired")
            decision = guard.acquire(req.task_id, tag, queue_if_busy=False)
            lease = decision.lease
            if not lease:
                raise _Failure("resource")
            self._verify(deadline, tag, record)
            status = guard.poll()
            if lease.cancelled.is_set() or not status.thread_limit:
                raise _Failure("cancelled")
            record["release"] = "unknown"
            reply = self._call(deadline, "chat", _payload(req, tag, status.thread_limit))
            self._unload(tag)
            record["release"] = "confirmed"
            if guard.status().paused or lease.cancelled.is_set():
                raise _Failure("cancelled")
            if self._clock() >= deadline:
                raise _Failure("expired")
            record["candidate"] = _candidate(reply, tag, req, record)
        except _Failure as exc:
            record["error"] = str(exc)
        except TimeoutError:
            record["error"] = "timeout"
        except (OSError, HTTPException):
            record["error"] = "runtime"
        except (ValueError, RecursionError):
            record["error"] = "invalid"
        finally:
            if record.get("release") == "unknown":
                self._blocked = True
            try:
                if lease:
                    guard.finish(lease)
            finally:
                _RUNTIME.release()
        return Result(**record, elapsed_ms=round((self._clock() - start) * 1000))
