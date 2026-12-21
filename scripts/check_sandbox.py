# -*- coding: utf-8 -*-
"""线上实测代码执行沙箱（bwrap + prlimit）到底挡住了什么。

用法（服务器上）：
    cd /boot/SGY/ToolStack && .venv/bin/python scripts/check_sandbox.py

检查项：
    1. 沙箱可用性与挂载参数
    2. 服务端密钥（AGENT_SECRET_KEY 等）在子进程里**不可见**
    3. .env、系统 /boot 根目录在沙箱内**不可读**
    4. 出网默认被阻断
    5. 项目目录仍然正常可读可写（不影响正常使用）
    6. 资源限额：区分「已下发」（rlimit）与「真生效」（cgroup）。
    8. resource.setrlimit 引导层：不依赖 prlimit，值必须与 config 一致。

⚠ 本脚本若从 SSH 会话直接跑，第 6 项的 cgroup 检查必然为空——因为 SSH 会话落在
  无限制的 session scope 里，而生产的代码执行跑在 toolstack.service 这个受
  TasksMax/MemoryMax 约束的 cgroup 内。所以脚本额外直接读服务单元的生效值，
  这才是「线上真跑起来时」拿到的防线。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import workspace_files as WF  # noqa: E402

RESULTS = []


def check(name, ok, detail="", warn_only=False):
    RESULTS.append((ok or warn_only, name, detail))
    tag = "OK " if ok else ("~~ " if warn_only else "!! ")
    print(f"  {tag}{name}" + (f"  → {detail[:200]}" if detail else ""))
    if not ok and warn_only:
        print("      （本项为提醒，不计失败；但它很重要，别长期忽略）")
    return ok


def probe(code: str, cwd: Path, timeout: float = 60.0):
    return WF._exec_in_workspace([sys.executable, "-c", code], cwd, timeout)


def main():
    st = WF.sandbox_status(force=True)
    print("\n[1] 沙箱状态")
    for k in ("enabled", "engine", "reason", "net", "mem_mb", "cpu_sec", "nproc", "fsize_mb"):
        print(f"    {k}: {st.get(k)}")
    print(f"    ro_bind: {st.get('ro_bind')}")
    print(f"    interpreter_prefixes: {st.get('interpreter_prefixes')}")
    check("沙箱已启用（bwrap）", bool(st.get("enabled")), st.get("reason") or str(st.get("engine")))
    if not st.get("enabled"):
        return 1

    # 取出炸药 Prefix：当初生产上炸的就是这条分支（--tmpfs /tmp 盖住了工作目录）
    # ——系统临时目录在 /tmp 下，脚本会**跳过** tmpfs，等于绕过了最容易出错的路径。
    # 生产的代码执行一律跑在 workspace/ 下，所以必须有一次非 /tmp 的实测。
    repo = Path(__file__).resolve().parents[1]
    bases = [repo / "workspace", repo / "_sbxcheck"]
    base = next((b for b in bases if b.parent.is_dir()), None)
    tmp = Path(tempfile.mkdtemp(prefix="sbx_", dir=str(base) if base else None))
    print(f"    工作目录样例: {tmp}（tmpfs 分支: {'启用' if not str(tmp).startswith('/tmp') else '跳过'}）")
    assert not str(tmp).startswith("/tmp"), "必须用非 /tmp 目录，否则测不到生产真实路径"

    # 2) 环境变量：密钥不可见
    code = (
        "import os\n"
        "bad = [k for k in os.environ if any(x in k.upper() for x in "
        "('KEY','SECRET','TOKEN','PASS','SMTP'))]\n"
        "print('LEAKED=' + ','.join(bad))\n"
        "print('N_ENV=' + str(len(os.environ)))\n"
    )
    r = probe(code, tmp)
    print(f"\n[2] 环境变量隔离 → rc={r.get('exit_code')} out={r.get('stdout','').strip()!r}")
    check("子进程读不到任何含 KEY/SECRET/TOKEN/PASS 的变量",
          bool(r.get("stdout")) and "LEAKED=" in r["stdout"] and r["stdout"].split("LEAKED=")[1].split("\n")[0] == "",
          r.get("stdout", "").strip().replace("\n", " | "))

    # 3) 文件系统：沙箱内看不到 .env / TOOLSTACK 根目录内容
    code = (
        "import os\n"
        "print('ENV_FILE=' + str(os.path.exists('/boot/SGY/ToolStack/.env')))\n"
        "try:\n"
        "    names = sorted(os.listdir('/boot/SGY/ToolStack'))\n"
        "except Exception as e:\n"
        "    names = ['ERR:' + type(e).__name__]\n"
        "print('ROOT=' + ','.join(names))\n"
        "print('ETC_WRITABLE=' + str(os.access('/etc', os.W_OK)))\n"
        "print('USR_WRITABLE=' + str(os.access('/usr', os.W_OK)))\n"
    )
    r = probe(code, tmp)
    print(f"\n[3] 文件系统 → out={r.get('stdout','').strip()!r}")
    out = r.get("stdout", "")
    check("沙箱内看不到 /boot/SGY/ToolStack/.env", "ENV_FILE=False" in out, out.replace("\n", " | "))
    check("沙箱内系统根目录只读", "ETC_WRITABLE=False" in out and "USR_WRITABLE=False" in out)

    # 4) 网络：默认阻断
    code = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('8.8.8.8', 53), 3)\n"
        "    print('NET=OK')\n"
        "except Exception as e:\n"
        "    print('NET=BLOCKED:' + type(e).__name__)\n"
    )
    r = probe(code, tmp)
    print(f"\n[4] 网络 → out={r.get('stdout','').strip()!r}")
    check("出网被阻断", "NET=BLOCKED" in r.get("stdout", ""), r.get("stdout", "").strip())

    # 5) 正常使用：项目目录可读写
    code = (
        "from pathlib import Path\n"
        "p = Path('hello.txt')\n"
        "p.write_text('ToolStack sandbox', encoding='utf-8')\n"
        "print('WROTE=' + p.read_text(encoding='utf-8'))\n"
        "import json;"
        "print('LIST=' + str(sorted(x.name for x in Path('.').iterdir())))\n"
    )
    r = probe(code, tmp)
    print(f"\n[5] 正常读写 → out={r.get('stdout','').strip()!r}")
    check("项目目录仍可正常读写", "WROTE=ToolStack sandbox" in r.get("stdout", ""),
          r.get("stdout", "").strip().replace("\n", " | "))

    # 6) 资源限额：**必须区分 rlimit 与 cgroup，两者不是一回事**
    #    教训 1：探针脚本自己写成指数级 fork 会把 2 核 2G 的机器当场打死，
    #            所以这里只做只读核对，绝不真跑 fork 炸弹。
    #    教训 2：RLIMIT_NPROC 对 root **完全无效**（实测 prlimit --nproc=4
    #            仍能 fork 出 12 个进程）。若把「限额已下发」当成「限额已生效」，
    #            就等于对着空气设防。真正的进程数/内存防线是服务单元的
    #            TasksMax / MemoryMax（cgroup pids + memory 控制器，不看 uid）。
    code = (
        "import resource\n"
        "for name, key in (('AS','RLIMIT_AS'), ('CPU','RLIMIT_CPU'),"
        " ('NPROC','RLIMIT_NPROC'), ('FSIZE','RLIMIT_FSIZE')):\n"
        "    v = getattr(resource, key)\n"
        "    soft, hard = resource.getrlimit(v)\n"
        "    print(f'RLIMIT_{name}=' + str(soft))\n"
        "print('EUID=' + str(__import__('os').geteuid()))\n"
    )
    r = probe(code, tmp, timeout=60.0)
    o = (r.get("stdout", "") + r.get("stderr", "")).strip()
    print(f"\n[6] 资源限额 → out={o[:240]!r}")
    rlimit_ok = all(
        f"RLIMIT_{k}=" in o
        and o.split(f"RLIMIT_{k}=")[1].split("\n")[0].strip() not in ("-1", "9223372036854775807")
        for k in ("AS", "CPU", "FSIZE")
    )
    check("CPU/内存/文件大小 rlimit 已下发（对 root 同样有效）", rlimit_ok, o[:240])

    if "EUID=0" in o:
        print("    ⚠ root 身份：RLIMIT_NPROC 被内核豁免，进程数限制不能指望它")

    cg = WF.cgroup_limits()
    print(f"    cgroup: {cg}")
    check(
        "**真正**的进程数/内存防线存在（服务单元 cgroup）",
        cg.get("tasks_max") is not None or cg.get("memory_limit_bytes") is not None,
        f"tasks_max={cg.get('tasks_max')} mem={cg.get('memory_limit_bytes')} "
        f"提供方={cg.get('nproc_enforced_by')}",
        # 从 SSH 会话直跑时必然没有（session scope 无限制），那属于「测试姿势不对」
        # 而非「生产不安全」，所以只提醒不计失败。真正要盯的是服务进程内的取值。
        warn_only=True,
    )
    if cg.get("available") is False:
        print("    ⚠ 当前进程所在 cgroup 没有任何 pids/memory 限额")
        print("      → 代码执行务必跑在 systemd 管控的服务进程内（受 unit 的")
        print("        TasksMax / MemoryMax 约束）；本校验脚本从 SSH 会话直接跑，")
        print("        落在无限制的 session scope 里，压测类操作会把整台机器打挂。")

    # 7) 服务单元自身的防线——这才是生产上代码执行真正落在的 cgroup
    # 注意：`systemctl show -p A -p B --value` **按属性名字典序输出**，
    # 不是按传参顺序（实测传 TasksMax,TasksAccounting,MemoryMax,MemoryAccounting
    # 得到的是 MemoryAccounting,MemoryMax,TasksAccounting,TasksMax）。
    # 用 --value 做位置映射会把 TasksMax 读成 'yes' 这种废值，必须按 KEY= 解析。
    unit = os.environ.get("TOOLSTACK_UNIT", "toolstack")
    kv = {}
    try:
        p = subprocess.run(
            ["systemctl", "show", unit,
             "-p", "TasksMax", "-p", "TasksAccounting",
             "-p", "MemoryMax", "-p", "MemoryAccounting"],
            capture_output=True, text=True, timeout=10,
        )
        for ln in (p.stdout or "").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                kv[k.strip()] = v.strip()
    except (OSError, subprocess.SubprocessError):
        pass

    if kv:
        tmax, mmem = kv.get("TasksMax", ""), kv.get("MemoryMax", "")
        tacc, macc = kv.get("TasksAccounting", ""), kv.get("MemoryAccounting", "")
        print(f"\n[7] 服务单元 {unit}.service →"
              f" TasksMax={tmax}(acct={tacc}) MemoryMax={mmem}(acct={macc})")
        # infinity / 2**64-1 都表示没设限
        unlimited = {"infinity", "18446744073709551615", ""}
        tasks_ok = tacc == "yes" and tmax not in unlimited
        mem_ok = macc == "yes" and mmem not in unlimited
        check(
            f"{unit}.service 已开启 TasksMax（进程数兜底）",
            tasks_ok,
            f"TasksMax={tmax} TasksAccounting={tacc}",
        )
        check(
            f"{unit}.service 已开启 MemoryMax（内存兜底）",
            mem_ok,
            f"MemoryMax={mmem} MemoryAccounting={macc}",
        )
    else:
        check(f"读到 {unit}.service 的资源限额", False, "systemctl show 无输出（非 systemd 环境？）")

    # 8) resource.setrlimit 引导层：在**子进程内部**直接设限额，不依赖 prlimit 是否存在。
    #    这是「prlimit 缺失 / bwrap 被关」时唯一还在的限额下发途径，必须单独验：
    #    光看 prlimit 的命令行参数，等于只验了「下发」没验「生效」。
    print("\n[8] setrlimit 引导层")
    print(f"    spec = {WF.describe_rlimits(WF.rlimit_spec())}")
    check("rlimit_spec 至少含 CPU/内存/文件大小", len(WF.rlimit_spec()) >= 3,
          str(WF.describe_rlimits(WF.rlimit_spec())))

    r = probe(
        "import resource\n"
        "for k in ('CPU', 'AS', 'FSIZE'):\n"
        "    print(k + '=' + str(resource.getrlimit(getattr(resource, 'RLIMIT_' + k))[0]))\n",
        tmp,
    )
    o = (r.get("stdout", "") + r.get("stderr", "")).strip()
    print(f"    子进程实测 → {o[:200]!r}")
    want = {
        "CPU": int(WF.STUDIO_SANDBOX_CPU_SEC),
        "AS": int(WF.STUDIO_SANDBOX_MEM_MB) * 1024 * 1024,
        "FSIZE": int(WF.STUDIO_SANDBOX_FSIZE_MB) * 1024 * 1024,
    }
    got = {}
    for k in want:
        if f"{k}=" in o:
            try:
                got[k] = int(o.split(f"{k}=")[1].split("\n")[0].strip())
            except ValueError:
                pass
    check(
        "子进程里的 rlimit 实测等于配置值（setrlimit 真的生效）",
        all(got.get(k) == v for k, v in want.items()),
        f"期望={want} 实测={got}",
    )
    check("运行回执带 rlimits（运维可自查）", bool(r.get("rlimits")), str(r.get("rlimits")))
    check("运行回执带 net_isolated=True", r.get("net_isolated") is True, str(r.get("net_isolated")))

    try:
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass

    bad = [n for ok, n, _ in RESULTS if not ok]
    print(f"\n结果: {len(RESULTS) - len(bad)}/{len(RESULTS)} 通过")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
