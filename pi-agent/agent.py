"""Offline Pi Agent environment check. Hardware writes and network calls are absent."""
from __future__ import annotations

import re
import shutil
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError


class Request(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class Status(Request):
    action: Literal["pi.status"]


class Blink(Request):
    action: Literal["demo.blink"]
    count: int = Field(ge=1, le=5)


class Environment(Request):
    action: Literal["pi.environment"]


ALLOWED = TypeAdapter(Annotated[Status | Blink | Environment, Field(discriminator="action")])
HELP = "可用命令：状态（真实读数） | 环境 | 闪灯 3 次（模拟，限 1–5 次） | 退出"


def status() -> str:
    try:
        temp = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
        cpu = f"{temp:.1f} °C"
    except (OSError, ValueError):
        cpu = "不可用"
    try:
        info = Path("/proc/meminfo").read_text().splitlines()
        kib = int(next(line for line in info if line.startswith("MemAvailable:")).split()[1])
        ram = f"{kib / 2**20:.2f} GiB"
    except (OSError, ValueError, StopIteration, IndexError):
        ram = "不可用"
    disk = shutil.disk_usage("/").free / 2**30
    return f"[实时] CPU 温度 {cpu}，可用内存 {ram}，根分区可用 {disk:.1f} GiB"


def execute(data: object) -> str:
    """Validate each proposed tool call, including any future model output."""
    try:
        command = ALLOWED.validate_python(data, strict=True)
    except ValidationError:
        return "拒绝执行：操作未授权或参数不合法。闪灯次数只允许 1–5 的整数。"
    if isinstance(command, Status):
        return status()
    if isinstance(command, Environment):
        packages = "，".join(f"{p} {version(p)}" for p in ("pydantic", "openai", "httpx", "pyserial"))
        return f"Python {sys.version.split()[0]} · {sys.prefix}\n{packages}"
    if isinstance(command, Blink):
        return f"[模拟] 灯闪烁 {command.count} 次。未向硬件发送指令。"
    raise AssertionError("Unhandled command")


def answer(text: str) -> str:
    text = text.strip().lower().rstrip("。？?!！")
    if text in {"状态", "树莓派状态", "查看状态", "温度", "现在温度多少", "status"}:
        return execute({"action": "pi.status"})
    if text in {"环境", "检查环境", "env"}:
        return execute({"action": "pi.environment"})
    match = re.fullmatch(r"(?:请|帮我)?(?:闪灯|让灯闪烁|blink)\s*(-?[0-9]{1,6})\s*次?", text)
    if match:
        return execute({"action": "demo.blink", "count": int(match[1])})
    if text in {"帮助", "help", "你好", ""}:
        return HELP
    return "未识别命令，未执行任何操作。\n" + HELP


def main() -> None:
    if len(sys.argv) > 1:
        print(answer(" ".join(sys.argv[1:])))
        return
    print("Pi Agent · 离线规则模式 · 未连接大模型和外设\n" + HELP)
    while True:
        try:
            text = input("你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if text.lower() in {"exit", "quit", "退出"}:
            return
        print(answer(text))


if __name__ == "__main__":
    main()
