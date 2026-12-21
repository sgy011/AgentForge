# -*- coding: utf-8 -*-
"""执行沙箱（bwrap + prlimit + 环境变量白名单）的单元测试。

被隔离的是**人工智能体自己生成的代码**，它随时可能读到用户上传的文件、
检索出的网页，prompt injection 面比普通请求大得多。所以这里的测试重点不是
「能不能跑起来」，而是「漏了哪一项会不会出事」：

1. 密钥不能漏到子进程（环境变量白名单）；
2. 默认不能联网、不能有可写的系统路径；
3. 挂载顺序不能错（tmpfs 遮蔽工作目录那个坑已经在生产上炸过一次）；
4. 工作目录必须是唯一可写目录。

`build_sandbox_argv` 被刻意写成纯函数，就是为了能在 Windows 上跑这些断言。
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import workspace_files as WF  # noqa: E402


def test_env_allow_base_has_no_secret_like_names():
    """白名单里不许出现任何像凭据的变量名。

    这是最后一道筛子：就算有人在 STUDIO_SANDBOX_ENV_ALLOW 配漏了，
    基座名单本身也不能自带有毒项。
    """
    banned = ("KEY", "TOKEN", "SECRET", "PASS", "CREDENTIAL", "COOKIE", "DSN")
    for name in WF._ENV_ALLOW_BASE:
        assert name.isupper(), f"{name} 应为大写形式"
        for b in banned:
            assert b not in name.upper(), f"白名单包含疑似凭据变量：{name}"


def test_build_child_env_filters_secrets(monkeypatch):
    """子进程环境里绝不能看到服务端密钥。"""
    monkeypatch.setenv("AGENT_SECRET_KEY", "leak-me-not")
    monkeypatch.setenv("QQ_SMTP_PASSWORD", "leak-me-not")
    monkeypatch.setenv("OPENAI_API_KEY", "leak-me-not")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("LANG", "C.UTF-8")

    env = WF.build_child_env()

    assert "AGENT_SECRET_KEY" not in env
    assert "QQ_SMTP_PASSWORD" not in env
    assert "OPENAI_API_KEY" not in env
    # 白名单内的要原样透传，否则解释器会缺 locale
    assert env.get("PATH") == "/usr/bin:/bin"
    assert env.get("LANG") == "C.UTF-8"


def test_build_child_env_respects_extra_allow(monkeypatch):
    """运维显式追加的变量要能进沙箱。"""
    monkeypatch.setattr(WF, "STUDIO_SANDBOX_ENV_ALLOW", ("MY_HOST_OK",), raising=False)
    monkeypatch.setenv("MY_HOST_OK", "1.2.3.4")
    monkeypatch.setenv("MY_OTHER", "no")

    env = WF.build_child_env()
    assert env.get("MY_HOST_OK") == "1.2.3.4"
    assert "MY_OTHER" not in env


def _argv(argv, root, **kw):
    kw.setdefault("bwrap", "bwrap")
    return WF.build_sandbox_argv(argv, Path(root), **kw)


def test_sandbox_default_blocks_network():
    out = _argv(["python", "main.py"], "/boot/SGY/work", net=False)
    assert "--unshare-net" in out
    for ns in ("--unshare-pid", "--unshare-ipc", "--unshare-uts"):
        assert ns in out, f"缺少命名空间隔离 {ns}"
    assert "--die-with-parent" in out, "缺了它会有孤儿进程留在机器上"


def test_sandbox_can_allow_network_on_purpose():
    out = _argv(["python", "main.py"], "/boot/SGY/work", net=True)
    assert "--unshare-net" not in out


def test_sandbox_runs_target_command_last():
    out = _argv(["python", "main.py", "--x", "1"], "/boot/SGY/work", net=False)
    assert out[-4:] == ["python", "main.py", "--x", "1"]


def test_tmpfs_precedes_workdir_bind():
    """tmpfs 必须挂在工作目录之前，否则工作目录被遮蔽 → chdir 失败。

    生产上真实踩过：bwrap 按参数顺序叠加挂载，后置挂载会盖住前面的。
    工作目录在 /tmp 下时表现为 `Can't chdir to ...: No such file or directory`。
    """
    out = _argv(["python", "main.py"], "/boot/SGY/work", net=False)
    i_tmpfs = out.index("/tmp") - 1  # 指向 "--tmpfs"
    assert out[i_tmpfs] == "--tmpfs"
    i_bind = out.index("--bind")
    assert i_tmpfs < i_bind, "--tmpfs 必须在 --bind 之前"


def test_tmpfs_skipped_when_workdir_under_tmp(tmp_path):
    """工作目录本身在 /tmp 下时不要再挂 tmpfs，否则自己盖自己。"""
    for root in ("/tmp", "/tmp/", "/var/tmp", "/tmp/sbx_1", "/var/tmp/x"):
        out = _argv(["python", "main.py"], root, net=False)
        assert "--tmpfs" not in out, f"{root} 下不应再挂 /tmp"


def test_only_workdir_is_writable_bind():
    root = "/boot/SGY/proj"
    out = _argv(["python", "main.py"], root, net=False)
    binds = [out[i + 1] for i, t in enumerate(out) if t == "--bind"]
    assert binds == [root], f"默认可写挂载应只有工作目录本身，实际：{binds}"


def test_extra_ro_and_rw_binds(tmp_path):
    """附件 uploads 只读、downloads 可写，否则沙箱读不到用户上传的 zip/图。"""
    root = "/boot/SGY/cosight/run_1"
    up = tmp_path / "uploads"
    dl = tmp_path / "downloads"
    up.mkdir()
    dl.mkdir()
    out = _argv(
        ["python", "main.py"],
        root,
        net=False,
        extra_ro=[str(up)],
        extra_rw=[str(dl)],
    )
    ro = [out[i + 1].replace("\\", "/") for i, t in enumerate(out) if t == "--ro-bind"]
    binds = [out[i + 1].replace("\\", "/") for i, t in enumerate(out) if t == "--bind"]
    up_s = str(up).replace("\\", "/")
    dl_s = str(dl).replace("\\", "/")
    assert up_s in ro
    assert root in binds
    assert dl_s in binds


def test_system_dirs_are_read_only():
    out = _argv(["python", "main.py"], "/boot/SGY/work", net=False)
    ro = [out[i + 1] for i, t in enumerate(out) if t == "--ro-bind"]
    # os.path.isdir 在 Windows 上对这些几乎全 False，所以只断言「挂载过的必须是系统目录或解释器」
    legit = set(WF._RO_BIND_DIRS) | set(WF._interpreter_prefixes())
    for d in ro:
        assert d in legit, f"出现了非预期的只读挂载：{d}"
    assert "--rw-bind" not in out, "不允许出现可写的系统挂载"
    assert out.count("--bind") == 1, "默认可写挂载必须且只能是工作目录"

def test_prlimit_wraps_bwrap_as_prefix(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)  # 非 root
    monkeypatch.setattr(WF, "STUDIO_SANDBOX_NPROC", 128, raising=False)
    out = _argv(["python", "main.py"], "/boot/SGY/work", net=False, prlimit="prlimit")
    assert out[0] == "prlimit"
    assert "--" in out
    sep = out.index("--")
    assert out[sep + 1] == "bwrap", "prlimit 后面必须是被包裹的 bwrap 命令行"
    limits = " ".join(out[:sep])
    for flag in ("--as=", "--cpu=", "--nproc=", "--fsize="):
        assert flag in limits, f"缺少资源限额 {flag}"


def test_prlimit_omits_nproc_for_root(monkeypatch):
    """RLIMIT_NPROC 对 root 无效，发了也是自欺欺人——索性不发。

    实测：`prlimit --nproc=4 python probe.py` 在 root 下照样 fork 出 12 个进程。
    进程数防线实际由服务单元的 TasksMax（cgroup pids 控制器）提供。
    """
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    out = _argv(["python", "main.py"], "/boot/SGY/work", net=False, prlimit="prlimit")
    assert "--nproc=" not in " ".join(out)
    # 但其余限额必须照发
    limits = " ".join(out[: out.index("--")])
    for flag in ("--as=", "--cpu=", "--fsize="):
        assert flag in limits


def test_sandbox_status_reports_who_enforces_process_cap(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    st = WF.sandbox_status()
    assert st["nproc_applies"] is False, "root 下必须如实标注 nproc 不生效"
    assert "nproc_enforced_by" in st["cgroup"]


def test_no_prlimit_means_plain_bwrap():
    out = _argv(["python", "main.py"], "/boot/SGY/work", net=False, prlimit=None)
    assert out[0] == "bwrap"
    assert "--as=" not in " ".join(out)


def test_sandbox_status_has_no_secret_values(monkeypatch):
    """给运维看的 status 接口不能顺手把敏感值带出去。"""
    monkeypatch.setattr(WF, "_detect_sandbox", lambda force=False: {
        "enabled": True, "engine": "bwrap", "reason": "", "net": False,
        "bwrap": "/usr/bin/bwrap",
    })
    st = WF.sandbox_status()
    blob = repr(st).upper()
    for bad in ("SECRET", "PASSWORD", "TOKEN", "API_KEY"):
        assert bad not in blob
    assert st["engine"] == "bwrap"
    assert st["mem_mb"] > 0 and st["cpu_sec"] > 0


def test_exec_is_still_gated_by_feature_switch(monkeypatch):
    """总闸关着时，**任何**路径都不能落到 subprocess 上（纵深防御）。"""
    monkeypatch.setattr(WF, "STUDIO_CODE_RUN_ENABLED", False, raising=False)

    called = {"n": 0}

    def boom(*_a, **_kw):
        called["n"] += 1
        raise AssertionError("总闸关闭时不应 fork 任何子进程")

    monkeypatch.setattr(WF.subprocess, "run", boom)
    res = WF._exec_in_workspace(["python", "main.py"], Path("/tmp/x"), 5)
    assert called["n"] == 0
    assert res["ok"] is False and res.get("disabled") is True


def test_cosight_exec_sandboxed_bypasses_studio_feature_flag(monkeypatch):
    """多智能体 execute_code 不依赖创作空间开关，但仍走沙箱隔离。"""
    monkeypatch.setattr(WF, "STUDIO_CODE_RUN_ENABLED", False, raising=False)
    monkeypatch.setattr(WF, "STUDIO_SANDBOX_NET", False, raising=False)
    monkeypatch.setattr(WF, "_detect_sandbox", lambda force=False: {
        "enabled": True,
        "engine": "bwrap",
        "bwrap": "bwrap",
        "prlimit": None,
        "reason": "ok",
        "net": False,
        "unshare": None,
    })
    seen = {}

    class _P:
        returncode = 0
        stdout = "ok"
        stderr = ""

    def fake_run(argv, **kw):
        seen["argv"] = list(argv)
        seen["env"] = kw.get("env") or {}
        return _P()

    monkeypatch.setattr(WF.subprocess, "run", fake_run)
    monkeypatch.setenv("AGENT_SECRET_KEY", "leak-me-not")
    res = WF.exec_sandboxed(
        ["python", "main.py"], Path("/tmp/x"), 5, require_feature_flag=False
    )
    assert res["ok"] is True
    assert seen["argv"][0] == "bwrap" or "bwrap" in seen["argv"]
    assert "AGENT_SECRET_KEY" not in seen["env"]
    # 裸 python 必须换成当前解释器路径（保留 venv，勿 resolve 软链）
    expect_py = str(Path(sys.executable).absolute())
    assert expect_py in seen["argv"]


def test_normalize_argv_interpreter_rewrites_bare_python():
    expect_py = str(Path(sys.executable).absolute())
    out = WF._normalize_argv_interpreter(["python", "x.py"])
    assert out[0] == expect_py
    assert out[1] == "x.py"
    out3 = WF._normalize_argv_interpreter(["python3", "-c", "print(1)"])
    assert out3[0] == expect_py


def test_infer_uid_from_workspace_path():
    assert WF._infer_uid_from_path(
        "/boot/SGY/ToolStack/workspace/users/5/cosight/run_1"
    ) == 5
    assert WF._infer_uid_from_path(r"D:\ws\users\12\uploads\a.zip") == 12
    assert WF._infer_uid_from_path("/tmp/nope") is None


def test_user_data_bind_dirs_from_workspace_env(monkeypatch, tmp_path):
    """Actor 子线程无 ContextVar 时，仍能从 WORKSPACE_PATH 挂上 users/<uid>/uploads。"""
    users = tmp_path / "users" / "5"
    up = users / "uploads"
    dl = users / "downloads"
    up.mkdir(parents=True)
    dl.mkdir(parents=True)
    run = users / "cosight" / "run_x"
    run.mkdir(parents=True)
    monkeypatch.setattr(WF, "WORKSPACE", tmp_path, raising=False)
    # 绕开 config.WORKSPACE：直接 patch 函数内导入较难，改测 infer + 手工 env 绑定
    monkeypatch.setenv("WORKSPACE_PATH", str(run))
    monkeypatch.setenv("AGENT_SANDBOX_RO_BIND", str(up))
    monkeypatch.setenv("AGENT_SANDBOX_RW_BIND", str(dl))
    ro, rw = WF._user_data_bind_dirs()
    assert str(up.resolve()) in ro
    assert str(dl.resolve()) in rw


def test_exec_reports_sandbox_engine_and_env(monkeypatch):
    """开了总闸后，子进程必须拿到白名单环境，且结果标记沙箱引擎。"""
    monkeypatch.setattr(WF, "STUDIO_CODE_RUN_ENABLED", True, raising=False)
    monkeypatch.setattr(WF, "_detect_sandbox", lambda force=False: {
        "enabled": False, "engine": "none", "reason": "no bwrap", "net": False,
        # 没有 bwrap 时必须还有 unshare 兜底，否则「禁出网」落实不了 → 直接拒绝执行
        "unshare": "/usr/bin/unshare",
    })
    seen = {}

    class _P:
        returncode = 0
        stdout = "hello"
        stderr = ""

    def fake_run(argv, **kw):
        seen["argv"] = argv
        seen["env"] = kw.get("env") or {}
        seen["cwd"] = kw.get("cwd")
        return _P()

    monkeypatch.setattr(WF.subprocess, "run", fake_run)
    # 故意塞一个密钥到当前进程环境
    monkeypatch.setenv("AGENT_SECRET_KEY", "leak-me-not")

    res = WF._exec_in_workspace(["python", "main.py"], Path("/tmp/x"), 5)

    assert res["ok"] is True and res["sandbox"] == "none"
    assert "AGENT_SECRET_KEY" not in seen["env"], "密钥漏进了子进程环境"
    assert seen["env"].get("PYTHONUNBUFFERED") == "1", "不关缓冲会丢输出"
    assert seen["env"].get("HOME") == str(Path("/tmp/x"))
    assert seen["cwd"] == str(Path("/tmp/x"))


def test_exec_timeout_is_reported_not_raised(monkeypatch):
    monkeypatch.setattr(WF, "STUDIO_CODE_RUN_ENABLED", True, raising=False)
    monkeypatch.setattr(WF, "_detect_sandbox", lambda force=False: {
        "enabled": False, "engine": "none", "reason": "", "net": False,
        "unshare": "/usr/bin/unshare",
    })

    def fake_run(*_a, **_kw):
        raise WF.subprocess.TimeoutExpired(_a[0], 5, output="partial", stderr="")

    monkeypatch.setattr(WF.subprocess, "run", fake_run)
    res = WF._exec_in_workspace(["python", "loop.py"], Path("/tmp/x"), 5)
    assert res["ok"] is False
    assert res.get("timed_out") is True
    assert "超时" in res["error"]
    assert res["stdout"] == "partial"


# ── resource.setrlimit：不依赖外部命令的资源限额 ──────────────────────────
#
# prlimit 是外部命令，机器上不一定有；而且它只是「下发」，
# 真正生效的是内核对进程施加的 rlimit。所以在子进程内部直接 setrlimit 更可靠。
# 之所以不用 subprocess 的 preexec_fn：uvicorn 是多线程进程，preexec_fn 会在
# fork 出的子进程里重跑 Python 代码，撞上锁就死锁（官方文档明确警告）。

def test_bootstrap_source_is_valid_python():
    """引导脚本被当成 `-c` 的参数跑，语法错了只会在运行时炸。"""
    compile(WF._RLIMIT_BOOTSTRAP, "<rlimit-bootstrap>", "exec")


@pytest.mark.skipif(WF.resource is None, reason="平台无 resource 模块（Windows）")
def test_rlimit_spec_covers_cpu_mem_fsize():
    spec = WF.rlimit_spec()
    ids = {int(k) for k, _ in spec}
    for name in ("RLIMIT_AS", "RLIMIT_CPU", "RLIMIT_FSIZE"):
        assert int(getattr(WF.resource, name)) in ids, f"限额缺失 {name}"
    d = WF.describe_rlimits(spec)
    assert d["RLIMIT_CPU"] == int(WF.STUDIO_SANDBOX_CPU_SEC)
    assert d["RLIMIT_AS"] == int(WF.STUDIO_SANDBOX_MEM_MB) * 1024 * 1024
    assert d["RLIMIT_FSIZE"] == int(WF.STUDIO_SANDBOX_FSIZE_MB) * 1024 * 1024


@pytest.mark.skipif(WF.resource is None, reason="平台无 resource 模块（Windows）")
def test_rlimit_spec_omits_nproc_for_root(monkeypatch):
    """root 下 RLIMIT_NPROC 被内核豁免，下发纯属自我安慰。"""
    nproc = int(WF.resource.RLIMIT_NPROC)
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    assert nproc not in {int(k) for k, _ in WF.rlimit_spec()}
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    assert nproc in {int(k) for k, _ in WF.rlimit_spec()}


def test_encode_rlimit_spec_skips_zero_and_empty():
    assert WF.encode_rlimit_spec([]) == ""
    assert WF.encode_rlimit_spec([(1, 0), (2, 60)]) == "2=60"


def test_build_rlimit_argv_puts_bootstrap_outermost():
    """引导层必须在最外层：先设限额，再 exec 后面的 bwrap/unshare/目标。"""
    argv = ["bwrap", "--unshare-net", "python", "main.py"]
    out = WF.build_rlimit_argv(argv, spec=[(999, 60)], python="/usr/bin/python3")
    if WF.resource is None:
        assert out == argv, "无 resource 模块时不该包引导层"
        return
    assert out[:4] == ["/usr/bin/python3", "-c", WF._RLIMIT_BOOTSTRAP, "999=60"]
    assert out[4:] == argv


def test_build_rlimit_argv_noop_without_limits():
    argv = ["python", "main.py"]
    assert WF.build_rlimit_argv(argv, spec=[], python="/usr/bin/python3") == argv


@pytest.mark.skipif(
    WF.resource is None or os.name != "posix", reason="需要 POSIX + resource 模块"
)
def test_bootstrap_really_sets_limits_in_child(tmp_path):
    """真跑一遍引导层：限额必须出现在**被 exec 的进程**里。"""
    import subprocess

    cpu = int(WF.resource.RLIMIT_CPU)
    fsize = int(WF.resource.RLIMIT_FSIZE)
    probe = (
        "import resource;"
        "print('CPU=%d' % resource.getrlimit(resource.RLIMIT_CPU)[0]);"
        "print('FSIZE=%d' % resource.getrlimit(resource.RLIMIT_FSIZE)[0])"
    )
    runner = WF.build_rlimit_argv(
        [sys.executable, "-c", probe], spec=[(cpu, 7), (fsize, 64 * 1024)]
    )
    p = subprocess.run(runner, capture_output=True, text=True, timeout=60, cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr
    assert "CPU=7" in p.stdout, p.stdout
    assert "FSIZE=65536" in p.stdout, p.stdout


# ── 断网兜底：没有 bwrap 时也必须落实「禁出网」 ────────────────────────────

def _fake_detect(**kw):
    base = {"enabled": False, "engine": "none", "reason": "no bwrap", "net": False}
    base.update(kw)
    return lambda force=False: base


def _strip_bootstrap(argv):
    """剥掉最外层的 rlimit 引导层（若存在），便于断言内层命令。"""
    argv = list(argv)
    if WF.resource is not None and len(argv) > 4 and argv[1] == "-c":
        return argv[4:]
    return argv


def test_exec_falls_back_to_unshare_when_no_bwrap(monkeypatch):
    monkeypatch.setattr(WF, "STUDIO_CODE_RUN_ENABLED", True, raising=False)
    monkeypatch.setattr(WF, "_detect_sandbox", _fake_detect(unshare="/usr/bin/unshare"))
    seen = {}

    class _P:
        returncode, stdout, stderr = 0, "ok", ""

    monkeypatch.setattr(WF.subprocess, "run",
                        lambda argv, **kw: (seen.update(argv=argv, env=kw.get("env")), _P())[1])

    res = WF._exec_in_workspace(["python", "main.py"], Path("/tmp/x"), 5)
    inner = _strip_bootstrap(seen["argv"])
    assert inner[:2] == ["/usr/bin/unshare", "-n"], f"没有 bwrap 时应退到 unshare -n：{inner}"
    # 裸 python 会规范成当前解释器路径（保留 venv）
    assert inner[2:] == [str(Path(sys.executable).absolute()), "main.py"]
    assert res["net_isolated"] is True
    assert res["net_allowed"] is False


def test_exec_refuses_when_network_cannot_be_isolated(monkeypatch):
    """既没 bwrap 也没 unshare 又要求断网：宁可不跑，也不放能出网的子进程出去。"""
    monkeypatch.setattr(WF, "STUDIO_CODE_RUN_ENABLED", True, raising=False)
    monkeypatch.setattr(WF, "STUDIO_SANDBOX_NET", False, raising=False)
    monkeypatch.setattr(WF, "STUDIO_SANDBOX_STRICT_NET", True, raising=False)
    monkeypatch.setattr(WF, "_detect_sandbox", _fake_detect())  # 无 bwrap、无 unshare

    called = {"n": 0}

    def boom(*_a, **_kw):
        called["n"] += 1
        raise AssertionError("断网落实不了时不应 fork 任何子进程")

    monkeypatch.setattr(WF.subprocess, "run", boom)
    res = WF._exec_in_workspace(["python", "main.py"], Path("/tmp/x"), 5)
    assert called["n"] == 0
    assert res["ok"] is False and res["net_isolated"] is False
    assert "无法落实网络隔离" in res["error"]


def test_exec_can_opt_out_of_strict_net(monkeypatch):
    """显式关掉严格模式才允许「降级但能出网」，且必须在回执里如实标注。"""
    monkeypatch.setattr(WF, "STUDIO_CODE_RUN_ENABLED", True, raising=False)
    monkeypatch.setattr(WF, "STUDIO_SANDBOX_NET", False, raising=False)
    monkeypatch.setattr(WF, "STUDIO_SANDBOX_STRICT_NET", False, raising=False)
    monkeypatch.setattr(WF, "_detect_sandbox", _fake_detect())

    class _P:
        returncode, stdout, stderr = 0, "ok", ""

    monkeypatch.setattr(WF.subprocess, "run", lambda *a, **kw: _P())
    res = WF._exec_in_workspace(["python", "main.py"], Path("/tmp/x"), 5)
    assert res["ok"] is True
    assert res["net_isolated"] is False, "没隔离就必须如实说没隔离"


def test_exec_reports_rlimits_in_receipt(monkeypatch):
    """回执里要能看到本次下发了哪些限额，运维才不用去猜。"""
    monkeypatch.setattr(WF, "STUDIO_CODE_RUN_ENABLED", True, raising=False)
    monkeypatch.setattr(WF, "_detect_sandbox", _fake_detect(unshare="/usr/bin/unshare"))

    class _P:
        returncode, stdout, stderr = 0, "ok", ""

    monkeypatch.setattr(WF.subprocess, "run", lambda *a, **kw: _P())
    res = WF._exec_in_workspace(["python", "main.py"], Path("/tmp/x"), 5)
    assert "rlimits" in res
    if WF.resource is not None:
        assert res["rlimits"].get("RLIMIT_CPU") == int(WF.STUDIO_SANDBOX_CPU_SEC)


# ── cgroup 限额读取：真正的「进程数 / 内存」防线 ────────────────────────

CGROUP_LINES = [
    "11:cpuset:/",
    "6:pids:/system.slice/toolstack.service",
    "2:memory:/system.slice/toolstack.service",
    "1:name=systemd:/system.slice/toolstack.service",
]


def _write_cg(tmp_path, subsys, rel, fname, value):
    d = tmp_path / subsys / rel.strip("/")
    d.mkdir(parents=True, exist_ok=True)
    (d / fname).write_text(value, encoding="utf-8")


def test_parse_self_cgroup_handles_multi_and_name_prefix():
    assert WF.parse_self_cgroup(CGROUP_LINES, "pids") == "/system.slice/toolstack.service"
    assert WF.parse_self_cgroup(CGROUP_LINES, "memory") == "/system.slice/toolstack.service"
    assert WF.parse_self_cgroup(CGROUP_LINES, "systemd") == "/system.slice/toolstack.service"
    assert WF.parse_self_cgroup(CGROUP_LINES, "nope") == ""
    # 多子系统用逗号分隔的一行也要认
    assert WF.parse_self_cgroup(["4:cpu,cpuacct:/a"], "cpuacct") == "/a"


def test_cgroup_limits_reads_tasks_and_memory(tmp_path):
    rel = "/system.slice/toolstack.service"
    _write_cg(tmp_path, "pids", rel, "pids.max", "1024")
    _write_cg(tmp_path, "memory", rel, "memory.limit_in_bytes", str(1400 * 1024 * 1024))

    cg = WF.cgroup_limits(cgroup_lines=CGROUP_LINES, cgroup_root=str(tmp_path))
    assert cg["available"] is True
    assert cg["tasks_max"] == 1024
    assert cg["memory_limit_bytes"] == 1400 * 1024 * 1024
    assert cg["nproc_enforced_by"] == "cgroup(pids)"


def test_cgroup_limits_treats_max_as_unlimited(tmp_path):
    """`max` 和 cgroup v1 的天文数字都表示「没上限」，不能当成 9223... 吨的限制。"""
    rel = "/system.slice/toolstack.service"
    _write_cg(tmp_path, "pids", rel, "pids.max", "max")
    cg = WF.cgroup_limits(cgroup_lines=CGROUP_LINES, cgroup_root=str(tmp_path))
    assert cg["tasks_max"] is None
    assert cg["nproc_enforced_by"] == "none", "没有 pids 限额就等于没有进程数防线"

    _write_cg(tmp_path, "pids", rel, "pids.max", "9223372036854775807")
    cg = WF.cgroup_limits(cgroup_lines=CGROUP_LINES, cgroup_root=str(tmp_path))
    assert cg["tasks_max"] is None

    # cgroup v1 的「无限制」是按页对齐的 9223372036854771712，**小于** 2**63-1。
    # 只判 >= 2**63-1 会漏判，把「没限额」当成「限额 8EB」——防线看着有其实没有。
    _write_cg(tmp_path, "memory", rel, "memory.limit_in_bytes", "9223372036854771712")
    cg = WF.cgroup_limits(cgroup_lines=CGROUP_LINES, cgroup_root=str(tmp_path))
    assert cg["memory_limit_bytes"] is None, "按页对齐的『无限制』值必须识别出来"
    assert cg["available"] is False

    # 真实限额不能被误判成无限
    _write_cg(tmp_path, "memory", rel, "memory.limit_in_bytes", str(1400 * 1024 * 1024))
    cg = WF.cgroup_limits(cgroup_lines=CGROUP_LINES, cgroup_root=str(tmp_path))
    assert cg["memory_limit_bytes"] == 1400 * 1024 * 1024 and cg["available"] is True


def test_cgroup_limits_missing_files_is_not_fatal(tmp_path):
    cg = WF.cgroup_limits(cgroup_lines=CGROUP_LINES, cgroup_root=str(tmp_path / "nope"))
    assert cg["available"] is False
    assert cg["tasks_max"] is None and cg["memory_limit_bytes"] is None


def test_run_command_still_validates_shell_metachars(monkeypatch):
    """沙箱不是免死金牌：注入类命令在上层就该被挡掉，不该指望沙箱兜底。"""
    monkeypatch.setattr(WF, "STUDIO_CODE_RUN_ENABLED", True, raising=False)
    meta = {"path": str(Path(__file__).resolve().parent), "id": "p1", "rel_path": ""}
    monkeypatch.setattr(WF, "_ctx", lambda: (1, "p1", meta))

    for bad in ("python a.py; rm -rf /", "python a.py | cat", "python a.py > out.txt"):
        res = WF.run_workspace_command(command=bad)
        assert res["ok"] is False
        assert "禁止" in res["error"] or "不支持" in res["error"], bad
