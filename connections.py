"""Parse SSH destinations. Never run user-supplied shell code."""

import ipaddress
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

MAX_HOSTS = 64
NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,252}")
USER = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}")


@dataclass(frozen=True)
class Connection:
    host: str
    user: str = ""
    port: str = ""
    identity: str = ""

    @property
    def destination(self):
        return f"{self.user}@{self.host}" if self.user else self.host

    @property
    def label(self):
        if not self.port:
            return self.destination
        host = f"[{self.host}]" if ":" in self.host else self.host
        return (f"{self.user}@" if self.user else "") + f"{host}:{self.port}"

    def args(self, expand=False):
        args = []
        if self.port:
            args.extend(["-p", self.port])
        if self.identity:
            key = Path(self.identity).expanduser() if expand else self.identity
            args.extend(["-i", str(key)])
        return args + [self.destination]

    @property
    def command(self):
        return shlex.join(["ssh", *self.args()])


def identity_path(value):
    if not value.startswith(("~/", "/")) or any(c in value for c in "%{}$"):
        raise ValueError("请用 ~/.ssh/ 下的密钥路径，其他位置可通过 SSH 别名配置")
    base = Path.home() / ".ssh"
    try:
        key = Path(value).expanduser().resolve()
        relative = key.relative_to(base.resolve())
    except (ValueError, OSError, RuntimeError):
        raise ValueError("密钥必须位于 ~/.ssh/ 目录内") from None
    if not relative.parts:
        raise ValueError("请指定密钥文件")
    return "~/.ssh/" + str(relative)


def parse_command(line):
    if not isinstance(line, str) or len(line) > 1024 or not line.isprintable():
        raise ValueError("每行请输入一条 SSH 命令，最多 1024 个字符")
    try:
        tokens = shlex.split(line)
    except ValueError:
        raise ValueError("请检查引号是否成对") from None
    if tokens[:1] == ["ssh"] and len(tokens) > 1:
        tokens.pop(0)
    options = {}
    while tokens and tokens[0].startswith("-"):
        flag = tokens.pop(0)
        opt = flag[:2]
        if opt not in ("-p", "-i", "-l") or opt in options:
            raise ValueError("仅支持 -p、-i、-l 各一次，跳板机等选项请写入 SSH 配置")
        value = flag[2:] or (tokens.pop(0) if tokens else "")
        if not value:
            raise ValueError(f"{opt} 缺少参数")
        options[opt] = value
    if len(tokens) != 1:
        raise ValueError("请填写 SSH 目标，不要附加远程命令")
    user, sep, host = tokens[0].rpartition("@")
    if sep and ("-l" in options or not user):
        raise ValueError("请指定一个用户名")
    user = options.get("-l", user)
    if user and not USER.fullmatch(user):
        raise ValueError("用户名格式不正确")
    if ":" in host:
        try:
            if host.startswith("[") and host.endswith("]"):
                host = host[1:-1]
            if "%" in host:
                raise ValueError()
            host = str(ipaddress.IPv6Address(host))
        except ValueError:
            raise ValueError("地址格式不正确，请用 -p 指定端口") from None
    elif not NAME.fullmatch(host):
        raise ValueError("请输入有效的主机名、IP 或 SSH 别名")
    port = options.get("-p", "")
    if port and (not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535):
        raise ValueError("端口必须在 1 到 65535 之间")
    identity = identity_path(options["-i"]) if "-i" in options else ""
    return Connection(host, user, str(int(port)) if port else "", identity)


def parse_hosts(commands):
    if not isinstance(commands, list) or len(commands) > MAX_HOSTS:
        raise ValueError(f"请提交服务器列表，最多 {MAX_HOSTS} 台")
    result = {}
    for number, line in enumerate(commands, 1):
        try:
            conn = parse_command(line)
            if conn.label in result:
                raise ValueError(f"{conn.label} 已在列表中")
            result[conn.label] = conn
        except ValueError as exc:
            raise ValueError(f"第 {number} 行：{exc}") from None
    return result


def ssh_aliases(directory=None):
    """Read literal Host aliases only. Include paths stay inside ~/.ssh."""
    root = (directory or Path.home() / ".ssh").resolve()
    aliases, seen = {}, set()

    def read(path, depth):
        if depth > 8 or len(seen) >= 128:
            return
        try:
            path = path.resolve()
            path.relative_to(root)
            if path in seen or not path.is_file() or path.stat().st_size > 1024 * 1024:
                return
            seen.add(path)
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except (OSError, RuntimeError, ValueError):
            return
        for line in lines:
            match = re.match(r"^\s*(host|include)(?:\s*=\s*|\s+)(.+)", line, re.IGNORECASE)
            if not match:
                continue
            try:
                values = shlex.split(match[2], comments=True)
            except ValueError:
                continue
            if match[1].lower() == "host":
                for value in values:
                    if NAME.fullmatch(value):
                        aliases.setdefault(value.lower(), value)
            else:
                for pattern in values:
                    pattern = pattern.removeprefix("~/.ssh/")
                    if Path(pattern).is_absolute():
                        try:
                            pattern = str(Path(pattern).relative_to(root))
                        except ValueError:
                            continue
                    if not pattern or ".." in Path(pattern).parts or "**" in pattern:
                        continue
                    try:
                        for child in sorted(root.glob(pattern)):
                            read(child, depth + 1)
                    except (OSError, ValueError):
                        continue

    read(root / "config", 0)
    return list(aliases.values())


def run_ssh(conn, command, control_path=None):
    args = [
        "ssh",
        "-nT",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oConnectTimeout=8",
        "-oServerAliveInterval=10",
        "-oClearAllForwardings=yes",
        "-oForwardAgent=no",
        "-oForwardX11=no",
        "-oPermitLocalCommand=no",
        "-oRemoteCommand=none",
    ]
    if control_path:
        args += ["-oControlMaster=auto", f"-oControlPath={control_path}", "-oControlPersist=60"]
    else:
        args += ["-oControlMaster=no", "-oControlPath=none"]
    try:
        result = subprocess.run(
            [*args, *conn.args(expand=True), command],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=25,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("SSH 连接超时，请检查网络和端口") from None
    except FileNotFoundError:
        raise RuntimeError("本机未安装 OpenSSH 客户端") from None
    if result.returncode:
        error = result.stderr.strip().splitlines()
        message = error[-1][:300] if error else "SSH 连接失败"
        if "Host key verification failed" in message:
            message = "无法验证主机密钥，请先在终端核实服务器指纹"
        elif "Permission denied" in message:
            message = "SSH 认证失败，请检查用户名、密钥或 ssh-agent"
        elif "nvidia-smi" in message or result.returncode in (3, 127):
            message = "远端无法运行 nvidia-smi，请检查驱动和 PATH"
        raise RuntimeError(message)
    return result.stdout
