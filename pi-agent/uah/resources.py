"""A0 offline admission control. No model loading, hardware access or worker dispatch."""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
import math
from threading import Event, Lock
import time
from typing import Literal

from pydantic import Field

from .settings import Strict
from .storage import Budget


MAX_AGE_S = 5
MAX_WAITING = 2
MIN_AVAILABLE_MIB = 2048
STOP_C = 80
# Simulation thresholds only. The Pi needs a separate load comparison.
DEFER_CPU = 85
REDUCE_CPU = 95


class Sample(Strict):
    """A complete synthetic observation on the guard's monotonic clock."""
    at: float = Field(ge=0, allow_inf_nan=False)
    cpu_pct: float = Field(ge=0, le=100, allow_inf_nan=False)
    available_mib: int = Field(ge=0)
    temperature_c: float = Field(ge=0, allow_inf_nan=False)
    disk: Budget
    power_ok: bool
    throttled: bool
    management_ok: bool
    audit_ok: bool
    model: str = Field(min_length=1, max_length=64)
    state: Literal["unloaded", "loading", "ready", "running", "releasing", "fault"]

    @property
    def thread_limit(self) -> int:
        return 2 if self.cpu_pct >= REDUCE_CPU else 3

    def problem(self, now: float, model: str) -> str:
        if not math.isfinite(now) or not 0 <= now - self.at <= MAX_AGE_S:
            return "采样已过期或时钟异常。"
        if not self.management_ok:
            return "管理通道失联。"
        if not self.power_ok or self.throttled:
            return "供电或降频异常。"
        if self.temperature_c >= STOP_C:
            return "温度过高。"
        if self.available_mib < MIN_AVAILABLE_MIB:
            return "可用内存不足。"
        if not self.audit_ok:
            return "审计记录无法保存。"
        if self.disk.status != "ready" or not self.disk.reserve_bytes or not self.disk.budget_bytes:
            return "磁盘已触及保留线或余量未核准。"
        if self.model != model:
            return "模型与当前配置不符。"
        if self.state == "fault":
            return "模型故障。"
        return ""


@dataclass(frozen=True, eq=False)
class Lease:
    request_id: str
    model: str
    cancelled: Event = field(default_factory=Event)


@dataclass(frozen=True)
class Decision:
    action: Literal["allow", "queue", "reduce", "stop"]
    reason: str
    lease: Lease | None = None
    threads: int = 0
    defer_background: bool = False


@dataclass(frozen=True)
class Status:
    active: str | None
    cancelling: bool
    waiting: tuple[str, ...]
    paused: bool
    reason: str
    sample: Sample | None

    @property
    def defer_background(self) -> bool:
        return self.paused or self.sample is None or self.sample.cpu_pct >= DEFER_CPU

    @property
    def thread_limit(self) -> int:
        if self.paused or self.cancelling or not self.sample or self.sample.state not in ("ready", "running"):
            return 0
        return self.sample.thread_limit


class Guard:
    """One configured model and one worker slot per local runtime."""
    def __init__(self, model: str, sampler: Callable[[], Sample], *,
                 clock: Callable[[], float] = time.monotonic):
        self._model = model
        self._sampler = sampler
        self._clock = clock
        self._active: Lease | None = None
        self._waiting: deque[str] = deque()
        self._last: Sample | None = None
        self._pause = ""
        self._paused_at = 0.0
        self._lock = Lock()
        # Serialize admissions without holding the status/cancellation lock during sampling.
        self._admission = Lock()

    def _now(self) -> float:
        try:
            value = self._clock()
            if type(value) in (float, int) and math.isfinite(value):
                return value
        except Exception:
            pass
        return math.nan

    def _read(self):
        try:
            raw = self._sampler()
            sample = Sample.model_validate(raw.model_dump(warnings=False))
            return sample, sample.problem(self._now(), self._model)
        except Exception:
            # Fail closed at the sampler boundary. Never expose exception text to callers.
            return None, "采样失败或读数不完整。"

    def _record(self, sample: Sample | None, problem: str):
        if not problem and self._last:
            gap = sample.at - self._last.at
            if gap < 0 or (gap > MAX_AGE_S and (self._active or self._waiting)):
                problem = "采样时间倒退或运行期间采样中断。"
        self._last = sample
        if not problem and self._active and sample.state not in ("ready", "running"):
            problem = "推理期间模型已不可用。"
        if not problem and self._waiting and sample.state in ("unloaded", "releasing"):
            problem = "排队期间模型已释放。"
        if problem:
            self._stop(problem)
        return problem

    def _stop(self, reason: str):
        self._pause = reason
        self._paused_at = max(self._paused_at, self._now())
        self._waiting.clear()
        if self._active:
            self._active.cancelled.set()

    def status(self) -> Status:
        with self._lock:
            if not self._pause and self._last:
                problem = self._last.problem(self._now(), self._model)
                if problem:
                    self._stop(problem)
            active = self._active.request_id if self._active else None
            cancelling = bool(self._active and self._active.cancelled.is_set())
            return Status(active, cancelling, tuple(self._waiting), bool(self._pause), self._pause, self._last)

    def poll(self) -> Status:
        """The caller drives sampling, including during an active job."""
        with self._admission:
            reading = self._read()
            with self._lock:
                self._record(*reading)
            return self.status()

    def display(self) -> str:
        status = self.status()
        if status.paused:
            message = f"已暂停 · {status.reason}"
            if status.active:
                message += "等待工作线程退出。"
        elif status.active:
            message = "取消中" if status.cancelling else "运行中"
            if status.defer_background and status.thread_limit:
                message += f" · 暂缓后台任务，限 {status.thread_limit} 线程"
        elif status.sample:
            message = {"ready": "就绪", "running": "运行中", "loading": "加载中",
                       "unloaded": "未载入", "releasing": "释放中"}[status.sample.state]
        else:
            message = "未采样"
        return f"[模拟] 核心可查询 · 推理{message} · 等待 {len(status.waiting)}/{MAX_WAITING}"

    def resume(self, core_check: Callable[[], bool]) -> bool:
        """Manual recovery only. Never restart cancelled work or replay the queue."""
        with self._admission:
            with self._lock:
                if not self._pause or self._active:
                    return False
            try:
                if core_check() is not True:
                    return False
            except Exception:
                return False
            sample, problem = self._read()
            with self._lock:
                problem = self._record(sample, problem)
                if problem or sample.at <= self._paused_at or sample.state != "ready":
                    return False
                self._pause = ""
                return True

    def acquire(self, request_id: str, model: str, *, queue_if_busy: bool = True) -> Decision:
        if model != self._model or not isinstance(request_id, str) or not 0 < len(request_id) <= 64:
            return Decision("stop", "请求编号或指定模型无效。")
        return self._admit(request_id, queue_if_busy)

    def take_next(self) -> Decision:
        return self._admit(None, True)

    def _admit(self, request_id: str | None, queue_if_busy: bool) -> Decision:
        with self._admission:
            reading = self._read()
            with self._lock:
                self._record(*reading)
                if self._pause:
                    return Decision("stop", self._pause + "暂停推理，需人工恢复。")
                return self._select(request_id, self._last, queue_if_busy)

    def _select(self, request_id: str | None, sample: Sample, queue_if_busy: bool) -> Decision:
        if sample.state in ("unloaded", "releasing"):
            return Decision("stop", "模型未载入或正在释放，不自动加载。")
        busy = self._active is not None or sample.state in ("loading", "running")
        if request_id is None:
            if not self._waiting:
                return Decision("stop", "没有等待中的请求。")
            if busy:
                return Decision("queue", "模型忙，保留队首。")
            request_id = self._waiting.popleft()
        else:
            if request_id in self._waiting or (self._active and self._active.request_id == request_id):
                return Decision("stop", "该请求已在运行或排队。")
            if busy or self._waiting:
                if not queue_if_busy:
                    return Decision("stop", "模型忙，本次同步请求未排队。")
                if len(self._waiting) >= MAX_WAITING:
                    return Decision("stop", "队列已满，请稍后再试。")
                self._waiting.append(request_id)
                return Decision("queue", f"请等待，当前排第 {len(self._waiting)} 位。")

        self._active = Lease(request_id, self._model)
        if sample.cpu_pct >= DEFER_CPU:
            threads = sample.thread_limit
            return Decision("reduce", f"暂缓索引与转写，推理限 {threads} 线程。",
                            self._active, threads, True)
        return Decision("allow", "可开始一次模拟推理。", self._active, 3)

    def finish(self, lease: Lease) -> bool:
        with self._lock:
            if self._active is None or self._active is not lease:
                return False
            self._active = None
            return True

    def cancel(self, request_id: str) -> bool:
        with self._lock:
            if self._active and self._active.request_id == request_id:
                self._active.cancelled.set()
                return True
            if request_id in self._waiting:
                self._waiting.remove(request_id)
                return True
            return False
