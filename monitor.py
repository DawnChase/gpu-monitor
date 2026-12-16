"""Collect GPU snapshots and retain the last six hours of local samples."""

import json
import math
import tempfile
import threading
import time
from collections import deque
from contextlib import contextmanager
from itertools import islice
from pathlib import Path

from connections import parse_hosts, run_ssh

KEEP_SEC = 6 * 3600
SPARK_LEN = 120

GPU_QUERY = """nvidia-smi --query-gpu=index,uuid,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit --format=csv,noheader,nounits || exit 3"""
REMOTE_CMD = (
    GPU_QUERY
    + r"""
echo @@@
A=$(nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory --format=csv,noheader,nounits 2>/dev/null)
echo "$A"
echo @@@
P=$(echo "$A" | awk -F', *' 'NF>=2{print $2}' | paste -sd, -)
[ -n "$P" ] && ps -o pid=,user:32=,etime=,args= -p "$P" 2>/dev/null | cut -c1-240
echo @@@
cat /proc/loadavg; nproc; awk '/^MemTotal:/{t=$2}/^MemAvailable:/{a=$2}END{print int(t/1024)" "int((t-a)/1024)}' /proc/meminfo
"""
)


def num(s):
    try:
        value = float(s)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def parse(out):
    parts = out.split("@@@")
    gpus, uuid2idx = [], {}
    for line in parts[0].strip().splitlines():
        f = [x.strip() for x in line.split(",")]
        if len(f) < 9 or not f[0].isdecimal():
            continue
        g = {
            "index": int(f[0]),
            "uuid": f[1],
            "name": f[2],
            "util": num(f[3]),
            "mem_used": num(f[4]),
            "mem_total": num(f[5]),
            "temp": num(f[6]),
            "power": num(f[7]),
            "power_limit": num(f[8]),
            "procs": [],
        }
        uuid2idx[g["uuid"]] = len(gpus)
        gpus.append(g)

    pinfo = {}
    if len(parts) > 2:
        for line in parts[2].strip().splitlines():
            f = line.split(None, 3)
            if len(f) >= 3:
                pinfo[f[0]] = {"user": f[1], "etime": f[2], "cmd": f[3] if len(f) > 3 else ""}
    if len(parts) > 1:
        for line in parts[1].strip().splitlines():
            f = [x.strip() for x in line.split(",")]
            if len(f) < 3 or f[0] not in uuid2idx:
                continue
            p = {"pid": f[1], "mem": num(f[2])}
            p.update(pinfo.get(f[1], {"user": "?", "etime": "", "cmd": ""}))
            gpus[uuid2idx[f[0]]]["procs"].append(p)

    sysinfo = {}
    if len(parts) > 3:
        lines = parts[3].strip().splitlines()
        try:
            sysinfo["load1"] = num(lines[0].split()[0])
            sysinfo["ncpu"] = int(lines[1])
            mt, mu = lines[2].split()
            sysinfo["ram_total"], sysinfo["ram_used"] = int(mt), int(mu)
        except (IndexError, ValueError):
            pass
    if not gpus:
        raise RuntimeError("未检测到 NVIDIA GPU，请检查 nvidia-smi 输出")
    return gpus, sysinfo


@contextmanager
def atomic_write(path):
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f".{path.name}.", mode="w", encoding="utf-8", delete=False
    ) as file:
        tmp = Path(file.name)
        try:
            yield file
            file.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def load_config(path):
    if not path.exists():
        return {}
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or "hosts" not in config:
        raise ValueError("配置文件需要包含 hosts 列表")
    return parse_hosts(config["hosts"])


class Conflict(Exception):
    """The user is editing an outdated configuration."""


class Monitor:
    def __init__(self, directory, interval):
        self.interval = interval
        self.config = directory / "config.json"
        self.log = directory / "history.jsonl"
        self.lock = threading.Condition()
        self.hosts = {}
        self.wake = {}
        self.state = {}
        self.history = {}
        self.last_compact = 0
        self.load_history()

    def load_history(self):
        if not self.log.exists():
            return
        cutoff = time.time() - KEEP_SEC
        with self.log.open(encoding="utf-8", errors="replace") as file:
            for line in file:
                try:
                    host, ts, rows = json.loads(line)
                    if not isinstance(host, str) or not cutoff <= ts <= time.time() + 60:
                        continue
                    for idx, util, percent, mem, power in rows:
                        values = [ts, util, percent, mem, power]
                        if isinstance(idx, int) and all(
                            v is None or math.isfinite(v) for v in values
                        ):
                            self.series(host, idx).append(values)
                except (ValueError, TypeError, OverflowError):
                    continue  # A partial last line need not discard earlier samples.

    def series(self, host, index):
        key = host, index
        if key not in self.history:
            self.history[key] = deque(maxlen=KEEP_SEC + 1)
        return self.history[key]

    def compact(self, now):
        # Called under the same lock as append, so no concurrent samples are lost.
        cutoff = now - KEEP_SEC
        snapshot = {}
        for (host, idx), points in list(self.history.items()):
            while points and points[0][0] < cutoff:
                points.popleft()
            if not points:
                del self.history[host, idx]
            for ts, *values in points:
                snapshot.setdefault((host, ts), []).append([idx, *values])
        with atomic_write(self.log) as file:
            for (host, ts), rows in snapshot.items():
                file.write(json.dumps([host, ts, rows], separators=(",", ":")) + "\n")
        self.last_compact = now

    def commands(self):
        with self.lock:
            return [conn.command for conn in self.hosts.values()]

    def configure(self, hosts, *, save=False, previous=None):
        with self.lock:
            if save:
                if self.commands() != previous:
                    raise Conflict("服务器列表已更新，请刷新页面后重试")
                config = {"hosts": [c.command for c in hosts.values()]}
                with atomic_write(self.config) as file:
                    json.dump(config, file, indent=2, ensure_ascii=False)
                    file.write("\n")
            for label, old in self.hosts.items():
                if hosts.get(label) != old:
                    self.wake.pop(label).set()
                    self.state.pop(label, None)
            self.hosts = hosts
            for label, conn in hosts.items():
                if label not in self.wake:
                    event = self.wake[label] = threading.Event()
                    threading.Thread(target=self.poll, args=(conn, event), daemon=True).start()
            self.lock.notify_all()

    def poll(self, conn, event):
        label = conn.label
        # One private, short socket path per worker, including after reconfiguration.
        with tempfile.TemporaryDirectory(prefix="gpu-", dir="/tmp") as tmp:
            while True:
                with self.lock:
                    if self.wake.get(label) is not event:
                        return
                    event.clear()
                start = time.monotonic()
                try:
                    gpus, system = parse(run_ssh(conn, REMOTE_CMD, f"{tmp}/ssh"))
                    result = {
                        "ok": True,
                        "gpus": gpus,
                        "sys": system,
                        "error": None,
                        "latency": round(time.monotonic() - start, 2),
                    }
                except (OSError, RuntimeError, ValueError) as exc:
                    result = {"ok": False, "error": str(exc)}
                with self.lock:
                    if self.wake.get(label) is not event:
                        return  # Removed while SSH was in flight.
                    now = time.time()
                    if result["ok"]:
                        result["updated"] = now
                        try:
                            self.record(label, now, gpus)
                        except OSError as exc:
                            result["warning"] = f"无法保存历史：{exc}"
                        self.state[label] = result
                    else:
                        self.state.setdefault(label, {}).update(result, failed_at=now)
                    self.lock.notify_all()
                delay = self.interval if result["ok"] else max(self.interval, 30)
                event.wait(max(0.5, delay - (time.monotonic() - start)))

    def record(self, label, now, gpus):
        rows = []
        ts = round(now, 1)
        for gpu in gpus:
            idx = gpu["index"]
            used, total = gpu["mem_used"], gpu["mem_total"]
            percent = round(100 * used / total, 1) if total and used is not None else None
            values = [gpu["util"], percent, used, gpu["power"]]
            series = self.series(label, idx)
            series.append([ts, *values])
            rows.append([idx, *values])
            latest = islice(reversed(series), SPARK_LEN)
            gpu["history"] = [p[:3] for p in latest if p[0] >= now - KEEP_SEC][::-1]
        if now - self.last_compact >= 3600:
            self.compact(now)
        else:
            with self.log.open("a", encoding="utf-8") as file:
                file.write(json.dumps([label, ts, rows], separators=(",", ":")) + "\n")

    def snapshot(self, refresh=False):
        with self.lock:
            if refresh:
                start = time.time()
                for event in self.wake.values():
                    event.set()

                def updated():
                    for host in self.hosts:
                        state = self.state.get(host, {})
                        if max(state.get("updated", 0), state.get("failed_at", 0)) < start:
                            return False
                    return True

                self.lock.wait_for(updated, timeout=25)
            hosts = [{"host": h, **self.state.get(h, {"ok": None})} for h in self.hosts]
            return {"hosts": hosts, "now": time.time(), "interval": self.interval}

    def points(self, host, index, since):
        with self.lock:
            if host not in self.hosts:
                return []
            cutoff = max(time.time() - KEEP_SEC, since)
            return [p for p in self.history.get((host, index), ()) if p[0] >= cutoff]
