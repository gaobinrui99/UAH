"""Local command dispatcher. Sysfs and routing metadata only; no hardware writes."""
from __future__ import annotations

import argparse
from contextlib import closing
from ipaddress import ip_interface, ip_address
import json
import os
from pathlib import Path
import re
import subprocess
import sqlite3
import sys
from typing import Literal

import serial
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import agent
import registry


class WriteLevel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    device: Literal["sim.light"]
    level: int = Field(ge=0, le=100)


class VirtualLamp:
    """Volatile register with a local pySerial loop. No caller-supplied port or raw frame."""

    def __init__(self):
        self._level = 0

    def read(self):
        return self._level

    def write(self, proposal: dict):
        req = WriteLevel.model_validate(proposal)
        frame = f"SET {req.level}\n".encode("ascii")
        with serial.serial_for_url("loop://", timeout=0.5, write_timeout=0.5) as port:
            if port.write(frame) != len(frame) or port.read_until(size=len(frame)) != frame:
                raise OSError("Loopback mismatch")
        self._level = req.level
        return self.read()


def value(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def usb(root=Path("/sys/bus/usb/devices"), tty_root=Path("/sys/class/tty")):
    """Collect identifiers from the kernel only. Never open any /dev node."""
    rows = []
    for node in sorted(root.iterdir()):
        if not re.fullmatch(r"\d+-[\d.]+", node.name):
            continue
        vid, pid = value(node / "idVendor"), value(node / "idProduct")
        if not re.fullmatch("[0-9a-fA-F]{8}", vid + pid):
            continue
        parts = []
        for part in sorted(root.glob(node.name + ":*")):
            driver = (part / "driver").resolve().name if (part / "driver").is_symlink() else "-"
            code = value(part / "bInterfaceClass")
            if re.fullmatch(r"[a-fA-F0-9]{2}", code):
                parts.append(f"{code}/{driver}")
        speed = value(node / "speed")
        rate = f"{speed} Mb/s" if re.fullmatch(r"[0-9.]+", speed) else "速率未知"
        ports = sorted(p.name for p in tty_root.iterdir()
                       if re.fullmatch(r"tty(?:USB|ACM)\d+", p.name)
                       and node.resolve() in p.resolve().parents)
        rows.append(f"USB {node.name}  {vid}:{pid}  {rate}  {', '.join(parts) or '未绑定'}"
                    + "".join(f"  /dev/{port}" for port in ports))
    return rows


def ip_json(*args):
    result = subprocess.run(["/usr/sbin/ip", "-j", *args], check=True, timeout=4,
                            capture_output=True, text=True)
    return json.loads(result.stdout)


def roles(root=Path("/sys/class/net")):
    result = {}
    for nic in root.iterdir():
        link = nic / "device" / "driver"
        if not link.is_symlink():
            continue
        driver = link.resolve().name
        bus = (nic / "device" / "subsystem").resolve().name
        if (driver, bus) in {("brcmfmac", "sdio"), ("mt7921u", "usb")}:
            result[nic.name] = driver
    return result


def inspect_routes(interfaces, defaults, peer, nets):
    main = [n for n, d in interfaces.items() if d == "brcmfmac"]
    aux = [n for n, d in interfaces.items() if d == "mt7921u"]
    notes = []
    if len(main) != 1 or len(aux) > 1:
        notes.append("角色不唯一或缺少内置网卡，请核实")
    if peer and peer not in main:
        notes.append("SSH 回程未走内置网卡")
    if not defaults:
        notes.append("未发现默认路由")
    elif not defaults.issubset(main):
        notes.append("检测到非内置网卡的默认路由")
    if any(a.overlaps(b) for m in main for x in aux for a in nets.get(m, [])
           for b in nets.get(x, []) if a.version == b.version):
        notes.append("两张网卡的网段重叠，建议暂缓接入设备网络")
    if not aux:
        notes.append("未发现已绑定 mt7921u 的 USB 网卡")
    return notes


def wifi():
    interfaces = roles()
    routes = ip_json("-4", "route", "show", "default") + ip_json("-6", "route", "show", "default")
    defaults = {r.get("dev", "?") for r in routes}
    nets = {}
    rows = []
    for name, driver in sorted(interfaces.items()):
        meta = ip_json("addr", "show", "dev", name)[0]
        addresses = [ip_interface(f"{e['local']}/{e['prefixlen']}")
                     for e in meta.get("addr_info", []) if e.get("scope") == "global"]
        nets[name] = [v.network for v in addresses]
        role = "管理" if driver == "brcmfmac" else "设备候选"
        rows.append(f"{role}  {name}  {driver}  {meta.get('operstate')}  " +
                    (", ".join(map(str, addresses)) or "未分配地址"))
    origin = os.getenv("SSH_CONNECTION", "").split()
    peer = ip_json("route", "get", str(ip_address(origin[0])))[0].get("dev", "?") if origin else None
    rows.append(f"默认出口 {', '.join(sorted(defaults)) or '无'}，SSH 回程 {peer or '本地会话'}")
    return rows + inspect_routes(interfaces, defaults, peer, nets)


HELP = "状态 | 环境 | USB | 网卡 | 模拟写入 42 | 模拟读取 | 退出\n" + registry.HELP


def answer(text, lamp, database=None):
    if database is not None:
        result = registry.command(text, database)
        if result is not None:
            return result
        if re.match(r"^(模拟|闪灯|blink|(?:帮我|请)?(?:让灯闪烁|闪灯|blink))", text.strip().lower()) and not registry.allow_sim(database):
            return "模拟灯未登记或已停用"
    text = text.strip().lower()
    if text in ("usb", "设备"):
        return "\n".join(usb()) or "暂无外接 USB 设备"
    if text in ("wifi", "网卡", "网络"):
        return "\n".join(wifi())
    if text == "模拟读取":
        return f"[模拟] 亮度 {lamp.read()}%"
    match = re.fullmatch(r"模拟写入\s*(-?[0-9]{1,5})", text)
    if match:
        try:
            level = lamp.write({"device": "sim.light", "level": int(match[1])})
        except ValidationError:
            return "拒绝：亮度只允许 0 到 100 的整数。"
        return f"[模拟] 串口回环校验通过，亮度 {level}%"
    if text in {"", "help", "帮助", "你好"}:
        return HELP
    return agent.answer(text)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["chat", "status", "env", "wifi", "usb", "demo", "devices", "events", "snapshot", "edit"])
    mode = parser.parse_args().mode
    lamp = VirtualLamp()
    if mode == "edit":
        print(registry.edit(json.loads(sys.stdin.buffer.read(2049))))
        return
    if mode in {"devices", "snapshot", "chat", "demo"}:
        with closing(registry.connect()) as db:
            registry.refresh(db)
            if mode == "devices":
                print(registry.dashboard(db))
                return
            if mode == "snapshot":
                print(registry.export_rows(db))
                return
    if mode == "events":
        print(registry.command("记录"))
        return
    if mode == "demo":
        for cmd in ("模拟读取", "模拟写入 42", "模拟读取", "模拟写入 101", "模拟读取"):
            print(cmd, "→", answer(cmd, lamp, registry.DATABASE))
        return
    if mode != "chat":
        print(answer(mode, lamp))
        return
    print("Kali Pi 5 · 离线规则模式 · USB 与网络仅查看系统信息，写入仅限内存模拟器")
    print(HELP)
    while True:
        try:
            cmd = input("kali > ").strip()
            if cmd.lower() in {"退出", "quit", "exit"}:
                break
            print(answer(cmd, lamp, registry.DATABASE))
        except (EOFError, KeyboardInterrupt):
            break
        except (OSError, subprocess.SubprocessError, ValueError, IndexError, sqlite3.Error):
            print("本次操作未完成，请检查设备状态。")


if __name__ == "__main__":
    main()
