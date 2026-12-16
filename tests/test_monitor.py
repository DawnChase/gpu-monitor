import http.client
import json
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from connections import parse_command, parse_hosts, run_ssh, ssh_aliases
from monitor import GPU_QUERY, KEEP_SEC, Monitor, load_config, parse
from server import Handler

SAMPLE = """0, GPU-abc, NVIDIA Test, 56, 800, 1600, 49, 135.6, 250
1, GPU-def, NVIDIA Test, N/A, 0, 1600, 42, [N/A], 250
@@@
GPU-abc, 101, 780
@@@
101 trainer 00:15 python train.py
@@@
0.31 0.41 0.68 1/33 2
16
64000 28800
"""


class Connections(unittest.TestCase):
    def test_command_round_trip(self):
        for line, label in [
            ("gpu-lab", "gpu-lab"),
            ("ssh -p2222 -l ml gpu.example.com", "ml@gpu.example.com:2222"),
            ("ssh -i '~/.ssh/test key' ml@node", "ml@node"),
            ("ssh -p 22 ml@[2001:db8::12]", "ml@[2001:db8::12]:22"),
        ]:
            with self.subTest(line=line):
                conn = parse_command(line)
                self.assertEqual(conn.label, label)
                self.assertEqual(conn, parse_command(conn.command))

    def test_reject_invalid_commands(self):
        for line in [
            "",
            "ssh -p 0 test",
            "ssh -p 65536 test",
            "ssh -l foo bar@test",
            "ssh -o User=foo test",
            "ssh test uptime",
            "ssh test;uname",
            "ssh test\nssh node",
            "ssh -i /tmp/key test",
            "-x",
            "ssh -i ~/.ssh/../key node",
            "ssh node:22",
            "ssh user@-V",
        ]:
            with self.subTest(line=line), self.assertRaises(ValueError):
                parse_command(line)

    def test_duplicate_and_size_limit(self):
        for commands in (["node", "ssh node"], ["node" + str(i) for i in range(65)], "node"):
            with self.assertRaises(ValueError):
                parse_hosts(commands)

    def test_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(ssh_aliases(root), [])
            (root / "config").write_text(
                "# Host ignored\nHost=alpha beta !skip lab-* # note\n"
                "  HostName private.example.com\n  User trainer\n"
                "Include ~/.ssh/conf.d/*.conf\nHost *\nInclude ../outside\n"
            )
            (root / "conf.d").mkdir()
            (root / "conf.d" / "node.conf").write_text(
                'host ALPHA "gamma"\nInclude config\nHost ? wildcard*\n'
            )
            self.assertEqual(ssh_aliases(root), ["alpha", "beta", "gamma"])

    @patch("connections.subprocess.run")
    def test_ssh_args(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, stdout=SAMPLE)
        self.assertEqual(run_ssh(parse_command("ssh -p 2200 dev@node"), GPU_QUERY), SAMPLE)
        args = run.call_args.args[0]
        self.assertIn("-oBatchMode=yes", args)
        self.assertIn("-oStrictHostKeyChecking=yes", args)
        self.assertEqual(args[-4:], ["-p", "2200", "dev@node", GPU_QUERY])
        self.assertFalse(run.call_args.kwargs.get("shell", False))
        run.side_effect = subprocess.TimeoutExpired("ssh", 25)
        with self.assertRaisesRegex(RuntimeError, "超时"):
            run_ssh(parse_command("node"), GPU_QUERY)


class Samples(unittest.TestCase):
    def test_parse_gpu_and_process(self):
        gpus, system = parse(SAMPLE)
        self.assertEqual(gpus[0]["procs"][0]["cmd"], "python train.py")
        self.assertEqual(gpus[0]["procs"][0]["mem"], 780)
        self.assertIsNone(gpus[1]["util"])
        self.assertIsNone(gpus[1]["power"])
        self.assertEqual(system["ram_used"], 28800)
        with self.assertRaises(RuntimeError):
            parse("No devices were found")

    def test_legacy_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = time.time()
            row = [[0, 25, 50, 800, 126.2]]
            lines = [json.dumps(["lab", ts, row]) for ts in (now - KEEP_SEC - 1, now - 10)]
            (root / "history.jsonl").write_text("\n".join(lines) + "\n[broken\n")
            monitor = Monitor(root, 3)
            self.assertEqual(len(monitor.history["lab", 0]), 1)
            monitor.record("lab", now, parse(SAMPLE)[0])
            reloaded = Monitor(root, 3)
            self.assertEqual(len(reloaded.history["lab", 0]), 2)
            self.assertEqual(reloaded.history["lab", 0][-1][2], 50)
            self.assertNotIn("train.py", monitor.log.read_text())

    def test_removal_during_poll(self):
        started, finish = threading.Event(), threading.Event()

        def slow_ssh(*args):
            started.set()
            finish.wait(timeout=3)
            return SAMPLE

        with tempfile.TemporaryDirectory() as directory, patch("monitor.run_ssh", slow_ssh):
            monitor = Monitor(Path(directory), 3)
            monitor.configure(parse_hosts(["node"]))
            self.assertTrue(started.wait(2))
            monitor.configure({})
            finish.set()
            self.assertEqual(monitor.snapshot()["hosts"], [])
            self.assertFalse(monitor.log.exists())


class LocalHTTP(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fake = patch("monitor.run_ssh", return_value=SAMPLE)
        self.poll = fake.start()
        self.addCleanup(fake.stop)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = server.server_port
        self.monitor = server.monitor = Monitor(Path(tmp.name), 3)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.monitor.configure, {})

    def request(self, path, payload=None, headers=None):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)
        method = "GET" if payload is None else "POST"
        body = None if payload is None else json.dumps(payload)
        default = {"Content-Type": "application/json", "X-GPU-Monitor": "1"}
        try:
            client.request(method, path, body, default if headers is None else headers)
            response = client.getresponse()
            data = response.read()
            if data and response.headers.get_content_type() == "application/json":
                data = json.loads(data)
            return response.status, data
        finally:
            client.close()

    def test_empty_setup_and_validation(self):
        self.assertEqual(self.request("/")[0], 302)
        self.assertIn(b"manualTab", self.request("/setup")[1])
        self.assertEqual(self.request("/api/parse", {"hosts": ["ssh node"]})[0], 200)
        self.assertEqual(self.request("/api/config", {"hosts": ["ssh node extra"]})[0], 400)
        self.assertEqual(self.request("/api/history?idx=bad&host=test")[0], 400)
        self.assertFalse(self.monitor.config.exists())
        self.poll.assert_not_called()

    def test_host_origin_and_body_guards(self):
        for headers in [
            {},
            {"Host": "example.com"},
            {
                "Content-Type": "application/json",
                "Origin": "https://example.com",
                "X-GPU-Monitor": "1",
            },
        ]:
            self.assertEqual(self.request("/api/config", {}, headers)[0], 403)
        self.assertEqual(self.request("/api/aliases", headers={"Host": "example.com"})[0], 403)
        for path in ("/config.json", "/history.jsonl", "/server.py", "/web/../server.py"):
            self.assertEqual(self.request(path)[0], 404)

    @patch("server.run_ssh", return_value=SAMPLE)
    def test_preview_does_not_save(self, test_ssh):
        status, result = self.request("/api/test", {"command": "ssh node"})
        self.assertEqual(status, 200)
        self.assertEqual(result["count"], 2)
        test_ssh.assert_called_once()
        self.assertFalse(self.monitor.config.exists())
        self.poll.assert_not_called()

    def test_save_refresh_history_and_delete(self):
        change = {"hosts": ["node"], "previous": []}
        self.assertEqual(self.request("/api/config", change)[0], 200)
        self.assertEqual(self.request("/api/config", change)[0], 409)
        self.assertEqual(self.monitor.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(load_config(self.monitor.config)), ["node"])
        status, data = self.request("/api/refresh", {})
        self.assertEqual(status, 200)
        self.assertTrue(data["hosts"][0]["ok"])
        path = "/api/history?idx=0&host=node"
        self.assertTrue(self.request(path)[1]["points"])
        delete = {"hosts": [], "previous": ["ssh node"]}
        self.assertEqual(self.request("/api/config", delete)[0], 200)
        self.assertEqual(self.request("/api/gpus")[1]["hosts"], [])
        self.assertFalse(self.request(path)[1]["points"])
        self.assertEqual(load_config(self.monitor.config), {})


if __name__ == "__main__":
    unittest.main()
