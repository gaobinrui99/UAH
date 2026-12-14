"""A0-04-1. Pure capacity arithmetic for synthetic snapshots. No disk access."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from .settings import Strict


Bytes = Annotated[int, Field(ge=0)]
Size = Annotated[int, Field(gt=0)]
UNITS = {"B": 1, "kB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4,
         "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4}
SHARES = {"models": 20, "documents": 30, "index": 10,
          "memory": 10, "testing": 10, "backups": 20}
LABELS = {"models": "模型与运行时", "documents": "文档与手册", "index": "索引与缓存",
          "memory": "记忆与证据", "testing": "测试与日志", "backups": "备份与回退"}


def to_bytes(value: int | str, unit: str) -> int:
    """Parse an explicitly labelled decimal amount without binary floating-point."""
    if type(value) not in (int, str) or unit not in UNITS:
        raise ValueError("expected an integer or decimal string and an explicit unit")
    text = str(value)
    if not re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,40})?", text):
        raise ValueError("invalid capacity")
    whole, _, fraction = text.partition(".")
    size, remainder = divmod(int(whole + fraction) * UNITS[unit], 10 ** len(fraction))
    if remainder:
        raise ValueError("capacity is not an integral number of bytes")
    return size


class Volume(Strict):
    at: AwareDatetime
    mount: Literal["/", "/boot/firmware", "other"]
    source: Literal["nvme0n1p1", "nvme0n1p2", "other"]
    filesystem: Literal["ext4", "vfat", "other"]
    partition_bytes: Size | None
    total_bytes: Size | None
    used_bytes: Bytes | None
    available_bytes: Bytes | None

    @model_validator(mode="after")
    def check_totals(self):
        if self.total_bytes is not None and self.partition_bytes is not None:
            if self.total_bytes > self.partition_bytes:
                raise ValueError("filesystem exceeds partition")
        limit = self.total_bytes or self.partition_bytes
        known = sum(x for x in (self.used_bytes, self.available_bytes) if x is not None)
        if limit is not None and known > limit:
            raise ValueError("used and user-available bytes exceed volume size")
        return self

    @property
    def complete(self):
        return None not in (self.partition_bytes, self.total_bytes, self.used_bytes, self.available_bytes)

    @property
    def gap_bytes(self):
        if not self.complete:
            return None
        return self.total_bytes - self.used_bytes - self.available_bytes


class Usage(Strict):
    """One aggregate per accounting group, with the same ID wherever referenced."""
    category: Literal["models", "documents", "index", "memory", "testing", "backups"]
    group: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    size_bytes: Bytes


class Snapshot(Strict):
    host_ok: bool = False
    disk_ok: bool = False
    management_ok: bool = False
    root: Volume
    boot: Volume
    recovery_bytes: Bytes | None
    usage: tuple[Usage, ...] = Field(default=(), max_length=64)

    @model_validator(mode="after")
    def check_time(self):
        if self.root.at != self.boot.at:
            raise ValueError("root and boot must refer to one instant")
        return self


class Budget(Strict):
    status: Literal["mismatch", "unknown", "pause", "ready"]
    reason: str
    reserve_bytes: Bytes | None = None
    budget_bytes: Bytes | None = None
    allocations: tuple[tuple[str, Bytes], ...] = ()
    existing: tuple[tuple[str, Bytes | None], ...] = ()
    shared_bytes: Bytes | None = None
    other_used_bytes: Bytes | None = None


def _ledger(entries: tuple[Usage, ...], used: int):
    """Count a shared group once, outside any one category's exclusive total."""
    sizes = {}
    owners = {}
    exclusive = {entry.category: 0 for entry in entries}
    for entry in entries:
        if sizes.setdefault(entry.group, entry.size_bytes) != entry.size_bytes:
            raise ValueError("inconsistent size for shared storage group")
        owners.setdefault(entry.group, set()).add(entry.category)
    shared = 0
    for group, categories in owners.items():
        if len(categories) == 1:
            exclusive[next(iter(categories))] += sizes[group]
        else:
            shared += sizes[group]
    other = used - sum(sizes.values())
    if other < 0:
        raise ValueError("accounted groups exceed root usage")
    existing = tuple((name, exclusive.get(name)) for name in SHARES)
    return existing, shared if entries else None, other


def assess(snapshot: Snapshot) -> Budget:
    """Allocate only additional root space. Boot and existing usage never fund a share."""
    return _assess(Snapshot.model_validate(snapshot.model_dump(warnings=False)))


def _assess(snapshot: Snapshot) -> Budget:
    root, boot = snapshot.root, snapshot.boot
    if not (snapshot.host_ok and snapshot.disk_ok and snapshot.management_ok):
        return Budget(status="mismatch", reason="主机、磁盘或管理通道未核准，停止计算。")
    if ((root.mount, root.source, root.filesystem) != ("/", "nvme0n1p2", "ext4") or
            (boot.mount, boot.source, boot.filesystem) != ("/boot/firmware", "nvme0n1p1", "vfat")):
        return Budget(status="mismatch", reason="根或启动挂载不符，停止计算。")
    if not root.complete or not boot.complete or snapshot.recovery_bytes is None:
        return Budget(status="unknown", reason="容量或恢复临时空间需求未知，暂停分配。")

    existing, shared, other = _ledger(snapshot.usage, root.used_bytes)
    reserve = max(50 * UNITS["GiB"], (root.total_bytes * 15 + 99) // 100, snapshot.recovery_bytes)
    budget = max(0, root.available_bytes - reserve)
    shares = tuple((name, budget * percent // 100) for name, percent in SHARES.items())
    return Budget(status="ready" if budget else "pause",
                  reason="仅供规划，不预占空间。" if budget else "已触及保留线，暂停扩容。",
                  reserve_bytes=reserve, budget_bytes=budget, allocations=shares,
                  existing=existing, shared_bytes=shared, other_used_bytes=other)


def _size(value: int | None) -> str:
    if value is None:
        return "未知"
    if value == 0:
        return "0 B"
    # Prefer a short binary unit only if two decimal places preserve every byte.
    for unit in ("GiB", "MiB", "KiB"):
        scaled, remainder = divmod(value * 100, UNITS[unit])
        if not remainder:
            whole, fraction = divmod(scaled, 100)
            text = f"{whole:,}.{fraction:02d}".rstrip("0").rstrip(".")
            return f"{text} {unit}"
    return f"{value:,} B"


def render(snapshot: Snapshot) -> str:
    snapshot = Snapshot.model_validate(snapshot.model_dump(warnings=False))
    result = _assess(snapshot)
    if result.status == "mismatch":
        return "[模拟] " + result.reason
    lines = [f"[模拟] {snapshot.root.at.isoformat()} · {result.reason}"]
    for volume in (snapshot.root, snapshot.boot):
        lines.append(f"{volume.mount} ({volume.source}, {volume.filesystem}) · 分区 {_size(volume.partition_bytes)}"
                     f" · 文件系统 {_size(volume.total_bytes)} · 已用 {_size(volume.used_bytes)}"
                     f" · 普通用户可用 {_size(volume.available_bytes)} · 差额 {_size(volume.gap_bytes)}")
    lines.append(f"恢复临时需求 {_size(snapshot.recovery_bytes)} · 保留 {_size(result.reserve_bytes)}"
                 f" · 根目录新增预算 {_size(result.budget_bytes)}")
    existing = dict(result.existing)
    for name, limit in result.allocations:
        lines.append(f"{LABELS[name]} · 独占用量 {_size(existing[name])}"
                     f" · 新增上限 {SHARES[name]}%  {_size(limit)}")
    if result.budget_bytes is not None:
        remainder = result.budget_bytes - sum(limit for _, limit in result.allocations)
        lines.append(f"已知共享 {_size(result.shared_bytes)} · 未归类已用 {_size(result.other_used_bytes)}"
                     f" · 新增预算取整余量 {_size(remainder)}")
    return "\n".join(lines)


def demo():
    at = datetime(2026, 12, 13, 14, tzinfo=timezone.utc)
    gib, mib = UNITS["GiB"], UNITS["MiB"]
    root = Volume(at=at, mount="/", source="nvme0n1p2", filesystem="ext4",
                  partition_bytes=920 * gib, total_bytes=900 * gib,
                  used_bytes=120 * gib, available_bytes=750 * gib)
    boot = Volume(at=at, mount="/boot/firmware", source="nvme0n1p1", filesystem="vfat",
                  partition_bytes=gib, total_bytes=1000 * mib,
                  used_bytes=120 * mib, available_bytes=880 * mib)
    inputs = (("models", "A", 8), ("documents", "B", 5), ("memory", "C", 1),
              ("models", "D", 2), ("testing", "D", 2))
    sample = Snapshot(root=root, boot=boot, host_ok=True, disk_ok=True, management_ok=True,
                      recovery_bytes=60 * gib, usage=tuple(
                          Usage(category=name, group=key, size_bytes=size * gib)
                          for name, key, size in inputs))
    print(render(sample))
    for free in (135, 134):
        low = root.model_copy(update={"available_bytes": free * gib, "used_bytes": (870 - free) * gib})
        result = assess(sample.model_copy(update={"root": low}))
        print(f"[模拟] 可用 {free} GiB · 新增预算 {_size(result.budget_bytes)} · {result.reason}")
    print("[模拟] " + assess(sample.model_copy(update={"recovery_bytes": None})).reason)
    print(render(sample.model_copy(update={"disk_ok": False})))


if __name__ == "__main__":
    demo()
