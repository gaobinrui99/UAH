"""On-demand registry. No port opens, wireless scans, or registry-based privilege grants."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata

DATABASE = Path.home() / "pi-agent" / "data" / "devices.sqlite3"
HELP = ("设备列表 | 刷新 | 详情 D001 | 命名 D001 名称 | 停用 D001 | 恢复 D001 | 记录")
SCHEMA = """
CREATE TABLE IF NOT EXISTS devices(
 id INTEGER PRIMARY KEY, identity TEXT NOT NULL UNIQUE,
 label TEXT NOT NULL DEFAULT '', name TEXT NOT NULL, role TEXT NOT NULL,
 location TEXT NOT NULL, detail TEXT NOT NULL, present INTEGER NOT NULL,
 disabled INTEGER NOT NULL DEFAULT 0, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY, dev INTEGER NOT NULL REFERENCES devices(id),
 at TEXT NOT NULL, action TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS recent_events ON events(dev,seq);
CREATE TABLE IF NOT EXISTS config(k TEXT PRIMARY KEY,v BLOB NOT NULL);
INSERT OR IGNORE INTO config VALUES('salt', randomblob(32));
"""


def clean(text):
    return " ".join("".join(c for c in text if c.isprintable()).split())[:72]


def read(path):
    try:
        return clean(path.read_text(encoding="utf8", errors="replace"))
    except OSError:
        return ""


def snapshot(salt, root=Path("/sys/bus/usb/devices"), net=Path("/sys/class/net"),
             tty=Path("/sys/class/tty")):
    rows = [("sim.light", "虚拟灯", "模拟", "loop://", "亮度 0–100，状态仅本次会话有效")]
    nics = [(n, (n / "device").resolve()) for n in sorted(net.iterdir()) if (n / "device").is_symlink()]
    for n, path in nics:
        if (path / "driver").resolve().name == "brcmfmac" and (path / "subsystem").resolve().name == "sdio":
            rows.append(("pi.internal.wlan", "Broadcom 内置网卡", "管理", n.name,
                         f"brcmfmac · 链路 {read(n / 'operstate')}"))
    staged = []
    for device in sorted(root.iterdir()):
        if not re.fullmatch(r"\d+-[\d.]+", device.name):
            continue
        vid = read(device / "idVendor")
        pid = read(device / "idProduct")
        if not all(re.fullmatch(r"[a-fA-F0-9]{4}", item) for item in (vid, pid)):
            continue
        code = f"{vid}:{pid}".lower()
        serial = read(device / "serial")
        digest = hashlib.blake2b(serial.encode(), key=salt, digest_size=16).hexdigest() if serial else ""
        key = f"usb:{code}:{digest}"
        drivers = sorted({(i / "driver").resolve().name for i in root.glob(device.name + ":*")
                          if (i / "driver").is_symlink()})
        ports = [p.name for p in tty.iterdir() if re.fullmatch(r"tty(ACM|USB)\d+", p.name)
                 and device.resolve() in p.resolve().parents]
        links = [f"{n.name} {read(n / 'operstate')}" for n, path in nics if device.resolve() in path.parents]
        product = read(device / "product") or f"USB {code}"
        role = "串口候选" if ports else "USB"
        if code == "0e8d:7961" and "mt7921u" in drivers:
            product, role = "MediaTek MT7921U", "设备侧无线"
        elif "usbhid" in drivers:
            role = "输入设备"
        detail = " · ".join([code, f"{read(device / 'speed')} Mb/s", *drivers, *sorted(ports), *links])
        staged.append((key, bool(serial), product, role, device.name, detail))
    seen = Counter(item[0] for item in staged)
    for key, has_serial, product, role, loc, detail in staged:
        stable = has_serial and seen[key] == 1
        identity = key if stable else f"{key}@{loc}"
        detail += " · " + ("序列摘要" if stable else "按端口识别")
        rows.append((identity, product, role, loc, detail))
    return rows


def connect(path=DATABASE):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("数据库路径不能是符号链接")
    db = sqlite3.connect(path, timeout=5)
    try:
        path.chmod(0o600)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
    except Exception:
        db.close()
        raise
    return db


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def event(db, device, action):
    db.execute("INSERT INTO events(dev,at,action) VALUES (?,?,?)", (device, timestamp(), action))


def refresh(db, source=snapshot):
    with db:
        db.execute("BEGIN IMMEDIATE")
        salt = db.execute("SELECT v FROM config WHERE k='salt'").fetchone()[0]
        rows = source(salt)
        now = timestamp()
        found = set()
        for identity, name, role, loc, info in rows:
            if identity in found:
                raise ValueError("发现重复标识，已取消本次更新")
            found.add(identity)
            old = db.execute("SELECT * FROM devices WHERE identity=?", (identity,)).fetchone()
            if old is None:
                result = db.execute("""INSERT INTO devices(identity,name,role,location,detail,present,
                       first_seen,last_seen) VALUES (?,?,?,?,?,1,?,?)""",
                                    (identity, name, role, loc, info, now, now))
                event(db, result.lastrowid, "登记")
            else:
                if not old["present"]:
                    event(db, old["id"], "再次出现")
                elif (old["location"], old["detail"]) != (loc, info):
                    event(db, old["id"], "接口或链路变化")
                db.execute("""UPDATE devices SET location=?,detail=?,name=?,role=?,present=1,
                              last_seen=? WHERE id=?""", (loc, info, name, role, now, old["id"]))
        for row in db.execute("SELECT id,identity FROM devices WHERE present=1").fetchall():
            if row["identity"] not in found:
                db.execute("UPDATE devices SET present=0 WHERE id=?", (row["id"],))
                event(db, row["id"], "离线")


def display(row):
    return f"D{row['id']:03d}"


def permission(row):
    if row["disabled"]:
        return "已停用"
    return "模拟读写" if row["identity"] == "sim.light" else "仅登记，禁止直接读写"


def brief(row):
    state = "在场" if row["present"] else "离线"
    return f"{display(row)}  {state}  {row['role']}  {row['label'] or row['name']}  [{row['location']}]  {permission(row)}"


def dashboard(db):
    return "\n".join(brief(r) for r in db.execute("SELECT * FROM devices ORDER BY present DESC,id"))


def export_rows(db):
    result = []
    for row in db.execute("SELECT * FROM devices ORDER BY id"):
        item = dict(row)
        item.update(code=display(row), policy=permission(row))
        del item["identity"]
        result.append(item)
    return json.dumps(result, ensure_ascii=True)


def command(text, path=DATABASE):
    args = text.strip().split(maxsplit=2)
    if not args or args[0] not in ("设备列表", "注册中心", "刷新", "记录", "命名", "详情", "停用", "恢复"):
        return None
    with closing(connect(path)) as db:
        if args[0] in ("设备列表", "注册中心", "刷新") and len(args) == 1:
            refresh(db)
            return dashboard(db) + "\n" + HELP
        if args[0] == "记录" and len(args) == 1:
            return "\n".join(f"{r['at']} D{r['dev']:03d} {r['action']}" for r in
                             db.execute("SELECT * FROM events ORDER BY seq DESC LIMIT 20")) or "暂无记录"
        if len(args) != (3 if args[0] == "命名" else 2) or not re.fullmatch("[Dd][0-9]{1,9}", args[1]):
            return HELP
        idx = int(args[1][1:])
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM devices WHERE id=?", (idx,)).fetchone()
            if not row:
                return "编号不存在，请先刷新"
            if args[0] == "详情":
                return (f"{brief(row)}\n{row['name']} · {row['detail']}\n首次登记 {row['first_seen']}"
                        f"\n最近在场 {row['last_seen']}（UTC，按刷新时间）")
            if args[0] == "命名":
                if not re.fullmatch(r"[\w .()（）+-]{1,40}", args[2]):
                    return "名称限 1–40 个字母、汉字、数字、空格及常用标点"
                if row["label"] != args[2]:
                    db.execute("UPDATE devices SET label=? WHERE id=?", (args[2], idx))
                    event(db, idx, "更名")
            elif args[0] in ("停用", "恢复"):
                disabled = int(args[0] == "停用")
                if row["disabled"] != disabled:
                    db.execute("UPDATE devices SET disabled=? WHERE id=?", (disabled, idx))
                    event(db, idx, "项目内" + args[0])
            else:
                return HELP
        return brief(db.execute("SELECT * FROM devices WHERE id=?", (idx,)).fetchone())


def allow_sim(path=DATABASE):
    with closing(connect(path)) as db:
        row = db.execute("SELECT disabled,present FROM devices WHERE identity='sim.light'").fetchone()
        return bool(row and row["present"] and not row["disabled"])


def edit(payload, path=DATABASE):
    """Small, non-shell management interface for the local Windows dashboard."""
    if not isinstance(payload, dict) or set(payload) != {"code", "action", "name"}:
        raise ValueError("字段不正确")
    code, action, name = payload["code"], payload["action"], payload["name"]
    if not isinstance(code, str) or not re.fullmatch(r"D[0-9]{3,9}", code):
        raise ValueError("设备编号不正确")
    if action == "rename" and isinstance(name, str) and re.fullmatch(r"[\w .()（）+-]{1,40}", name.strip()):
        text = f"命名 {code} {name.strip()}"
    elif action in ("disable", "restore") and name == "":
        text = ("停用 " if action == "disable" else "恢复 ") + code
    else:
        raise ValueError("操作或名称不正确")
    result = command(text, path)
    if not result or not result.startswith(code + " "):
        raise ValueError("操作未生效")
    return result
