# -*- coding: utf-8 -*-
"""远程部署辅助：通过 SSH/SFTP 在目标服务器上执行命令、上传下载文件。

凭据全部从环境变量读取，**不落盘、不写进代码**：
    DEPLOY_SSH_HOST   默认 47.250.90.197
    DEPLOY_SSH_PORT   默认 22
    DEPLOY_SSH_USER   默认 root
    DEPLOY_SSH_PASS   密码认证用（与 DEPLOY_SSH_KEY 二选一）

认证方式（按顺序尝试，谁先可用就用谁）：
    1) DEPLOY_SSH_KEY   指定私钥路径，走公钥认证
    2) 默认私钥        ~/.ssh/id_ed25519、~/.ssh/id_rsa（存在即用，可用 DEPLOY_SSH_NO_KEY=1 关闭）
    3) DEPLOY_SSH_PASS  密码认证（兜底）

用法：
    python scripts/_remote.py run  "uname -a"
    python scripts/_remote.py run  "ls -la" --timeout 600
    python scripts/_remote.py put  ./dist/app.tar.gz /tmp/app.tar.gz
    python scripts/_remote.py get  /tmp/x.log ./x.log
    python scripts/_remote.py probe                 # 环境快速勘察
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

try:
    import paramiko
except ImportError:  # pragma: no cover
    print("缺少 paramiko：pip install paramiko", file=sys.stderr)
    sys.exit(2)

HOST = os.getenv("DEPLOY_SSH_HOST", "47.250.90.197")
PORT = int(os.getenv("DEPLOY_SSH_PORT", "22"))
USER = os.getenv("DEPLOY_SSH_USER", "root")
PASS = os.getenv("DEPLOY_SSH_PASS", "")
KEY = os.getenv("DEPLOY_SSH_KEY", "")


def _candidate_keys() -> list:
    """返回可用的私钥路径候选：显式指定的优先，其次 ~/.ssh 下的默认私钥。"""
    if os.getenv("DEPLOY_SSH_NO_KEY", "") == "1":
        return []
    if KEY:
        return [os.path.expanduser(KEY)]
    home = os.path.expanduser("~/.ssh")
    names = ("id_ed25519", "id_rsa", "id_ecdsa")
    return [os.path.join(home, n) for n in names if os.path.isfile(os.path.join(home, n))]


def connect(timeout: float = 25.0) -> "paramiko.SSHClient":
    """先试公钥，再回落密码。两条路都不通时报错并说明缺哪个环境变量。"""
    keys = _candidate_keys()
    errors = []

    for key in keys:
        cli = paramiko.SSHClient()
        cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            cli.connect(
                hostname=HOST, port=PORT, username=USER,
                key_filename=key, passphrase=PASS or None,
                timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
                look_for_keys=False, allow_agent=False,
            )
            print(f"[认证] 公钥 {os.path.basename(key)}", file=sys.stderr)
            return cli
        except Exception as exc:  # noqa: BLE001 - 逐种认证方式试错
            errors.append(f"key {os.path.basename(key)}: {exc}")
            cli.close()

    if PASS:
        cli = paramiko.SSHClient()
        cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            cli.connect(
                hostname=HOST, port=PORT, username=USER, password=PASS,
                timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
                look_for_keys=False, allow_agent=False,
            )
            print("[认证] 密码", file=sys.stderr)
            return cli
        except Exception as exc:  # noqa: BLE001
            errors.append(f"password: {exc}")
            cli.close()

    print("SSH 认证失败。请设置 DEPLOY_SSH_KEY（私钥路径）或 DEPLOY_SSH_PASS（密码）。",
          file=sys.stderr)
    for e in errors:
        print(f"  - {e}", file=sys.stderr)
    sys.exit(2)


def run(cli: "paramiko.SSHClient", cmd: str, timeout: float = 300.0, quiet: bool = False) -> tuple[int, str, str]:
    """执行远端命令，返回 (exit_code, stdout, stderr)。超时则关闭通道并报错。"""
    stdin, stdout, stderr = cli.exec_command(cmd, timeout=timeout, get_pty=False)
    ch = stdout.channel
    ch.settimeout(timeout)
    out_buf, err_buf = [], []
    deadline = time.time() + timeout
    # 边读边输出，避免长任务缓冲卡死
    while True:
        if ch.recv_ready():
            data = ch.recv(65536).decode("utf-8", "replace")
            if not quiet:
                sys.stdout.write(data)
                sys.stdout.flush()
            out_buf.append(data)
        if ch.recv_stderr_ready():
            data = ch.recv_stderr(65536).decode("utf-8", "replace")
            if not quiet:
                sys.stderr.write(data)
                sys.stderr.flush()
            err_buf.append(data)
        if ch.exit_status_ready() and not ch.recv_ready() and not ch.recv_stderr_ready():
            break
        if time.time() > deadline:
            ch.close()
            return 124, "".join(out_buf), "".join(err_buf) + f"\n[超时 {timeout}s]"
        time.sleep(0.05)
    return ch.recv_exit_status(), "".join(out_buf), "".join(err_buf)


PROBE = r"""
set +e
echo "==== OS ===="
(cat /etc/os-release 2>/dev/null | head -3) || uname -a
uname -r; uname -m
echo "==== CPU/MEM/DISK ===="
nproc; free -m | head -2; df -h / | tail -1
echo "==== 宝塔 ===="
[ -d /www/server ] && echo "宝塔面板: 是 ($(cat /www/server/panel/class/common.py 2>/dev/null | grep -m1 version | head -1))" || echo "宝塔面板: 否"
echo "==== Python ===="
for p in /www/server/pyporject_evn/versions/*/bin/python3 /www/server/python_manager/versions/*/bin/python3 /usr/bin/python3 /usr/local/bin/python3 $(command -v python3 2>/dev/null); do
  [ -x "$p" ] && echo "  $p -> $("$p" --version 2>&1)"
done
echo "==== 端口占用 (5500/5100/5000) ===="
(ss -lntp 2>/dev/null || netstat -lntp 2>/dev/null) | grep -E ':(5500|5100|5000|80|443)\b' || echo "  5500/5100/5000 均空闲"
echo "==== 已部署目录 ===="
ls -d /www/wwwroot/* 2>/dev/null | head -10
echo "==== 进程 ===="
ps aux | grep -E 'uvicorn|gunicorn' | grep -v grep | head -5 || echo "  无 python 服务进程"
echo "==== 网络出口 ===="
curl -s -m 8 -o /dev/null -w "pypi阿里云: %{http_code}\n" https://mirrors.aliyun.com/pypi/simple/ 2>/dev/null || echo "  外网不通"
echo "==== 防火墙 ===="
(systemctl is-active firewalld 2>/dev/null || echo firewalld-unknown)
(iptables -L INPUT -n 2>/dev/null | head -5)
echo "==== 探针结束 ===="
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="mode", required=True)
    p_run = sub.add_parser("run")
    p_run.add_argument("cmd")
    p_run.add_argument("--timeout", type=float, default=300.0)
    p_put = sub.add_parser("put")
    p_put.add_argument("local")
    p_put.add_argument("remote")
    p_get = sub.add_parser("get")
    p_get.add_argument("remote")
    p_get.add_argument("local")
    sub.add_parser("probe")

    a = ap.parse_args()
    cli = connect()
    try:
        if a.mode == "probe":
            code, _, _ = run(cli, PROBE, timeout=180)
            return code
        if a.mode == "run":
            code, _, _ = run(cli, a.cmd, timeout=a.timeout)
            print(f"\n[exit={code}]")
            return code
        if a.mode == "put":
            sftp = cli.open_sftp()
            lp = Path(a.local)
            size = lp.stat().st_size
            t0 = time.time()
            sftp.put(str(lp), a.remote, confirm=True)
            rs = sftp.stat(a.remote).st_size
            print(f"上传 {lp.name}: {size/1048576:.2f}MB -> {a.remote} "
                  f"({rs/1048576:.2f}MB, {time.time()-t0:.1f}s) {'✅一致' if rs == size else '❌大小不一致'}")
            sftp.close()
            return 0 if rs == size else 1
        if a.mode == "get":
            sftp = cli.open_sftp()
            sftp.get(a.remote, a.local)
            print(f"下载 {a.remote} -> {a.local}")
            sftp.close()
            return 0
    finally:
        cli.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
