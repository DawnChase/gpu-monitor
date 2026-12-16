#!/usr/bin/env python3
"""Local web UI for monitoring NVIDIA GPUs over SSH."""

import argparse
import json
import math
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from connections import parse_command, parse_hosts, run_ssh, ssh_aliases
from monitor import GPU_QUERY, Conflict, Monitor, load_config, parse

HERE = Path(__file__).resolve().parent
ASSETS = {
    "/": "index.html",
    "/index.html": "index.html",
    "/setup": "setup.html",
    "/style.css": "style.css",
    "/dashboard.js": "dashboard.js",
    "/setup.js": "setup.js",
    "/common.js": "common.js",
    "/icon.svg": "icon.svg",
}
MIME = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}


def describe(hosts):
    return [{"host": key, "command": conn.command} for key, conn in hosts.items()]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, body, mime="application/json", location=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'",
        )
        self.end_headers()
        self.wfile.write(body)

    def local_request(self):
        port = self.server.server_port
        suffix = "" if port == 80 else f":{port}"
        host = self.headers.get("Host", "")
        if host not in ("localhost" + suffix, "127.0.0.1" + suffix):
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin != "http://" + host:
            return False
        if self.command == "POST":
            return (
                self.headers.get("X-GPU-Monitor") == "1"
                and self.headers.get_content_type() == "application/json"
            )
        return True

    def do_GET(self):
        if not self.local_request():
            return self.send(403, {"error": "仅允许本机访问"})
        monitor = self.server.monitor
        url = urlsplit(self.path)
        path = url.path
        if path in ASSETS:
            if path in ("/", "/index.html") and not monitor.commands():
                return self.send(302, b"", "text/plain", location="/setup")
            file = HERE / "web" / ASSETS[path]
            return self.send(200, file.read_bytes(), MIME[file.suffix])
        if path == "/api/gpus":
            return self.send(200, monitor.snapshot())
        if path == "/api/history":
            query = parse_qs(url.query)
            try:
                host = query["host"][0]
                index = int(query["idx"][0])
                since = float(query.get("since", ["0"])[0])
                if not math.isfinite(since):
                    raise ValueError()
            except (KeyError, ValueError, OverflowError):
                return self.send(400, {"error": "历史查询参数无效"})
            return self.send(200, {"points": monitor.points(host, index, since)})
        if path == "/api/config":
            with monitor.lock:
                hosts = describe(monitor.hosts)
            return self.send(200, {"hosts": hosts})
        if path == "/api/aliases":
            return self.send(200, {"aliases": ssh_aliases()})
        self.send(404, {"error": "没有这个页面"})

    def do_POST(self):
        if not self.local_request():
            return self.send(403, {"error": "请通过本机监控页面操作"})
        monitor = self.server.monitor
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 256 * 1024:
                raise ValueError("请求大小不正确")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                return self.send(400, {"error": "请求格式不正确"})
            if self.path == "/api/refresh":
                result = monitor.snapshot(refresh=True)
            elif self.path == "/api/parse":
                result = {"hosts": describe(parse_hosts(data.get("hosts")))}
            elif self.path == "/api/config":
                hosts = parse_hosts(data.get("hosts"))
                monitor.configure(hosts, save=True, previous=data.get("previous"))
                result = {"hosts": describe(hosts)}
            elif self.path == "/api/test":
                conn = parse_command(data.get("command"))
                gpus, _ = parse(run_ssh(conn, GPU_QUERY))
                result = {"count": len(gpus), "name": gpus[0]["name"]}
            else:
                return self.send(404, {"error": "没有这个接口"})
        except Conflict as exc:
            return self.send(409, {"error": str(exc)})
        except (ValueError, RuntimeError, RecursionError) as exc:
            return self.send(400, {"error": str(exc)})
        except OSError as exc:
            return self.send(500, {"error": f"本地操作失败：{exc}"})
        self.send(200, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=float, default=3, help="采样间隔（秒），至少 1 秒")
    parser.add_argument("--hosts", help="临时覆盖服务器列表，用逗号分隔")
    parser.add_argument("--data-dir", type=Path, default=HERE, help="本地配置和历史目录")
    args = parser.parse_args()
    if not (1 <= args.port <= 65535 and math.isfinite(args.interval) and args.interval >= 1):
        parser.error("端口应为 1–65535，采样间隔至少 1 秒")
    os.umask(0o077)
    directory = args.data_dir.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        if args.hosts is not None:
            hosts = parse_hosts([s.strip() for s in args.hosts.split(",") if s.strip()])
        else:
            hosts = load_config(directory / "config.json")
    except (OSError, ValueError) as exc:
        parser.error(f"无法读取服务器列表：{exc}")
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.monitor = Monitor(directory, args.interval)
        server.monitor.configure(hosts)
        print(f"GPU 监控 · http://127.0.0.1:{args.port} · {len(hosts)} 台服务器", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.monitor.configure({})


if __name__ == "__main__":
    main()
