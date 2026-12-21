# -*- coding: utf-8 -*-
"""AgentForge 运维例行检查 / 告警（阶段 2 监控告警 + 阶段 4 持续运营）。

一次执行完成「采集 → 判定 → 告警 → 留痕」，无需引入 Prometheus 等重型组件，
适合 2 核 2G 的单机部署；后续如需面板可把 /api/metrics 直接接入 Prometheus。

用法：
    python scripts/ops_check.py --scope daily        # 每日：可用性/错误率/资源/备份
    python scripts/ops_check.py --scope weekly       # 每周：+ 日志 Top、审核命中与误伤
    python scripts/ops_check.py --scope monthly      # 每月：+ 依赖漏洞扫描、账号复核提示
    python scripts/ops_check.py --scope quarterly    # 每季：+ 容量压测与恢复演练提醒
    python scripts/ops_check.py --scope daily --json # 输出机器可读结果
    python scripts/ops_check.py --scope daily --no-mail   # 不发送邮件

告警阈值（可用环境变量覆盖）：
    磁盘 > 80% / 内存 > 85% / 5xx 比例 > 1% / 服务不可用 / 备份超过 26 小时未产出
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import smtplib
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"

THRESH = {
    "disk_pct": float(os.getenv("OPS_DISK_PCT", "80")),
    "mem_pct": float(os.getenv("OPS_MEM_PCT", "85")),
    "err_rate": float(os.getenv("OPS_ERR_RATE", "1")),   # 百分比
    "backup_hours": float(os.getenv("OPS_BACKUP_HOURS", "26")),
}


# ────────────────────────────────────────────────────────────────
def load_env() -> dict:
    """轻量 .env 解析（不 import config，避免触发应用级校验与重依赖）。"""
    env: dict = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("AGENT_PORT", "AGENT_METRICS_TOKEN", "QQ_SMTP_HOST", "QQ_SMTP_PORT",
              "QQ_SMTP_SENDER", "QQ_SMTP_PASSWORD", "AGENT_HTTPS_MODE"):
        if os.getenv(k):
            env[k] = os.environ[k]
    return env


def http_get(url: str, timeout: float = 8.0) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "AgentForgeOpsCheck/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, r.read(200000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(20000).decode("utf-8", "replace")
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"


def sh(cmd: str, timeout: float = 15.0) -> str:
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return (p.stdout or "") + (p.stderr or "")
    except Exception as e:
        return f"[cmd failed] {e}"


# ────────────────────────────────────────────────────────────────
class Report:
    def __init__(self, scope: str):
        self.scope = scope
        self.items: list = []
        self.alerts: list = []

    def add(self, name: str, value, ok: bool | None, detail: str = "", alert: bool = False):
        self.items.append({"name": name, "value": value, "ok": ok, "detail": detail})
        flag = "✅" if ok else ("❌" if ok is False else "➖")
        print(f"  {flag} {name}: {value}" + (f"  ({detail})" if detail else ""))
        if alert and ok is False:
            self.alerts.append(f"{name}: {value}" + (f" — {detail}" if detail else ""))

    def as_dict(self) -> dict:
        return {
            "scope": self.scope,
            "time": datetime.now().isoformat(timespec="seconds"),
            "items": self.items,
            "alerts": self.alerts,
            "host": platform.node(),
        }


def check_health(env: dict, rep: Report) -> dict:
    port = env.get("AGENT_PORT", "5500")
    code, body = http_get(f"http://127.0.0.1:{port}/api/health")
    rep.add("服务可用性", f"HTTP {code}", code == 200, "本地健康检查", alert=True)
    ver = ""
    if code == 200:
        try:
            ver = json.loads(body).get("version", "")
        except Exception:
            pass
    rep.add("应用版本", ver or "未知", None)
    return {"port": port, "metrics": None}


def check_metrics(env: dict, rep: Report) -> dict | None:
    port = env.get("AGENT_PORT", "5500")
    tok = env.get("AGENT_METRICS_TOKEN", "")
    if not tok:
        rep.add("指标端点", "未配置令牌", None, "AGENT_METRICS_TOKEN 为空，跳过")
        return None
    code, body = http_get(f"http://127.0.0.1:{port}/api/metrics?token={tok}&format=json")
    if code != 200:
        rep.add("指标端点", f"HTTP {code}", False, body[:120])
        return None
    snap = json.loads(body)
    rep.add("累计请求数", snap.get("requests_total"), None)
    rate = float(snap.get("error_rate_5m", 0)) * 100
    rep.add("近 5 分钟 5xx 比例", f"{rate:.2f}%", rate <= THRESH["err_rate"],
            f"阈值 {THRESH['err_rate']}%", alert=True)
    rep.add("平均响应耗时", f"{snap.get('avg_duration_ms')} ms", None)
    rep.add("最大响应耗时", f"{snap.get('max_duration_ms')} ms", None)
    rep.add("进程内存 RSS", f"{snap.get('rss_mb')} MB", None)
    slow = snap.get("slow_requests_total", 0)
    rep.add("慢请求(>2s)累计", slow, None)
    return snap


def check_resources(rep: Report):
    # 磁盘
    du = shutil.disk_usage(str(ROOT))
    pct = 100 * du.used / du.total
    rep.add("磁盘使用率", f"{pct:.1f}%（{du.used / 2**30:.1f}/{du.total / 2**30:.1f} GB）",
            pct <= THRESH["disk_pct"], f"阈值 {THRESH['disk_pct']}%", alert=True)

    # 内存
    mem_pct, detail = None, ""
    try:
        if Path("/proc/meminfo").is_file():
            info = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                k, _, v = line.partition(":")
                info[k.strip()] = float(v.strip().split()[0])
            total = info.get("MemTotal", 0)
            avail = info.get("MemAvailable", info.get("MemFree", 0))
            if total:
                mem_pct = 100 * (total - avail) / total
                detail = f"总 {total / 2**20:.2f} GB，可用 {avail / 2**20:.2f} GB"
        elif platform.system() == "Windows":
            out = sh("wmic OS get FreePhysicalMemory,TotalVisibleMemorySize /format:list")
            vals = dict(l.split("=") for l in out.splitlines() if "=" in l)
            total = float(vals.get("TotalVisibleMemorySize", 0))
            free = float(vals.get("FreePhysicalMemory", 0))
            if total:
                mem_pct = 100 * (total - free) / total
                detail = f"总 {total / 2**20:.2f} GB"
    except Exception as e:
        detail = f"采集失败: {e}"
    rep.add("内存使用率", f"{mem_pct:.1f}%" if mem_pct is not None else "未知",
            (mem_pct <= THRESH["mem_pct"]) if mem_pct is not None else None,
            detail, alert=True)

    # 服务单元资源上限
    if platform.system() != "Windows":
        out = sh("systemctl show toolstack -p MemoryMax --value")
        rep.add("systemd MemoryMax", out.strip() or "未设置", bool(out.strip()),
                "无上限保护时 OOM 会拖垮整机")
        active = sh("systemctl is-active toolstack").strip()
        rep.add("systemd 服务状态", active, active == "active", "", alert=True)


def check_backup(rep: Report):
    bdir = Path(os.getenv("BACKUP_DIR", str(ROOT / "backups")))
    if not bdir.is_dir():
        rep.add("备份目录", "不存在", False, f"{bdir}（P0：零备份）", alert=True)
        return
    # 只认 backup.sh 产出的时间戳目录（YYYYMMDD_HHMMSS）；
    # kb_sync 之类的常驻目录不能算备份，否则每天都会误报告警
    import re as _re

    dirs = sorted(
        [d for d in bdir.iterdir() if d.is_dir() and _re.fullmatch(r"\d{8}_\d{6}", d.name)],
        reverse=True,
    )
    if not dirs:
        rep.add("备份产出", "无任何备份", False, f"{bdir}", alert=True)
        return
    latest = dirs[0]
    age_h = (time.time() - latest.stat().st_mtime) / 3600
    files = list(latest.glob("*"))
    size = sum(f.stat().st_size for f in files if f.is_file()) / 2**20
    rep.add("最近一次备份", f"{latest.name}（{age_h:.1f} 小时前，{len(files)} 个文件，{size:.1f} MB）",
            age_h <= THRESH["backup_hours"], f"阈值 {THRESH['backup_hours']} 小时", alert=True)
    rep.add("备份保留份数", len(dirs), len(dirs) >= 3, "建议保留 7 份")
    # cron 是否还在
    if platform.system() != "Windows":
        cron = sh("crontab -l 2>/dev/null")
        rep.add("备份 crontab", "已配置" if "scripts/backup.sh" in cron else "缺失",
                "scripts/backup.sh" in cron, "", alert=True)


def check_logs(rep: Report, weekly: bool):
    logdir = ROOT / "logs"
    if not logdir.is_dir():
        rep.add("日志目录", "不存在", False, str(logdir))
        return
    logs = sorted(logdir.glob("*.log*"), key=lambda p: p.stat().st_size, reverse=True)
    total = sum(p.stat().st_size for p in logs) / 2**20
    rep.add("日志总量", f"{total:.1f} MB（{len(logs)} 个文件）", total < 500, "超过 500MB 需检查轮转")
    if platform.system() != "Windows":
        rot = Path("/etc/logrotate.d/toolstack")
        rep.add("日志轮转配置", "已配置" if rot.is_file() else "缺失", rot.is_file())
    if weekly and logs:
        top = sh(f"grep -cE 'ERROR|Traceback|500 ' {logs[0]} 2>/dev/null || echo 0").strip()
        rep.add("最大日志中错误行数", top, None, logs[0].name)


def check_moderation(rep: Report, weekly: bool):
    audit = ROOT / "workspace" / "logs" / "moderation_audit.log"
    if not audit.is_file():
        rep.add("审核审计日志", "暂无", None, "尚无命中记录即正常")
        return
    lines = audit.read_text(encoding="utf-8", errors="ignore").splitlines()
    cut = time.time() - 7 * 86400
    recent = 0
    cats: dict = {}
    for ln in lines[-5000:]:
        try:
            rec = json.loads(ln)
        except Exception:
            continue
        ts = rec.get("ts") or 0
        if isinstance(ts, (int, float)) and ts >= cut:
            recent += 1
            cats[rec.get("category", "?")] = cats.get(rec.get("category", "?"), 0) + 1
    rep.add("近 7 天审核命中", recent, None, str(cats) if cats else "")
    if weekly:
        rep.add("待复核样本", "见 workspace/logs/moderation_audit.log（脱敏）", None,
                "建议人工抽检 10 条，确认无误伤")


def check_security(rep: Report, env: dict):
    https_mode = str(env.get("AGENT_HTTPS_MODE", "0")).strip() in ("1", "true", "yes", "on")
    rep.add("HTTPS 模式", "已启用" if https_mode else "未启用（HTTP）", https_mode,
            "" if https_mode else "P0：全站明文传输，建议尽快上证书")
    code, body = http_get("http://127.0.0.1:" + env.get("AGENT_PORT", "5500") + "/api/health")
    if code == 200:
        try:
            keys = set(json.loads(body).keys())
            rep.add("健康检查收敛", ",".join(sorted(keys)),
                    keys == {"ok", "version", "time"}, "不应泄露路径等内部信息")
        except Exception:
            pass
    if platform.system() != "Windows":
        fw = sh("firewall-cmd --state 2>/dev/null").strip()
        rep.add("主机防火墙", fw or "未启用", fw == "running", "未启用则端口完全依赖云安全组")
        ports = sh("(ss -lntp 2>/dev/null || netstat -lntp 2>/dev/null) | grep -E ':5500|:443|:80' ")
        rep.add("监听端口", " / ".join(sorted({l.split()[3] for l in ports.splitlines() if len(l.split()) > 3})),
                None, "HTTPS 就绪后 5500 应仅监听 127.0.0.1")


def check_doc_pipeline(rep: Report):
    """文档引擎可用性：PDF 后端掉了会直接让用户导出失败，必须日常盯。"""
    try:
        sys.path.insert(0, str(ROOT))
        from services.doc_gateway import engine_status  # noqa: E402
    except Exception as e:
        rep.add("文档引擎", "检查失败", False, str(e)[:120], alert=True)
        return
    try:
        st = engine_status()
    except Exception as e:
        rep.add("文档引擎", "检查失败", False, str(e)[:120], alert=True)
        return

    pdf_eng = st.get("pdf_engine", "python_docx")
    ok = st.get("pdf_available", False)
    rep.add("PDF 导出后端", pdf_eng, ok,
            "" if ok else "两端都不可用：装 libreoffice-writer 或 aspose-words", alert=True)
    if ok and not st.get("pdf_watermark_free", False):
        rep.add("PDF 水印", "评估版 Aspose（带水印）", False,
                "配 ASPOSE_WORDS_LICENSE 或改走 LibreOffice", alert=True)
    rep.add("LibreOffice", "可用" if st.get("libreoffice_available") else "未安装", None,
            "未安装则 PDF 只能靠 Aspose（无水印刷需正式许可证）")
    rep.add("docx 合并/填表引擎",
            f"{st.get('merge_engine')} / {st.get('fill_engine')}", None,
            "无 Aspose 许可证时为 python-docx（有意避开评估水印）")


def check_agent_eval(rep: Report):
    """离线轨迹评测闸门：regression + capability（含 expect_fail）。失败告警。"""
    try:
        sys.path.insert(0, str(ROOT))
        from services.agent_eval import run_suite  # noqa: E402
    except Exception as e:
        rep.add("智能体评测", "导入失败", False, str(e)[:120], alert=True)
        return
    for suite in ("regression", "capability"):
        try:
            report = run_suite(suite)
        except Exception as e:
            rep.add(f"评测/{suite}", "执行失败", False, str(e)[:120], alert=True)
            continue
        if report.get("error"):
            rep.add(f"评测/{suite}", "缺用例", False, str(report.get("error"))[:120], alert=True)
            continue
        ok = bool(report.get("ok"))
        detail = (
            f"passed={report.get('passed')}/{report.get('total')} "
            f"avg={report.get('avg_score')} "
            f"unexpected_fail={report.get('unexpected_fail') or []} "
            f"unexpected_pass={report.get('unexpected_pass') or []}"
        )
        rep.add(f"评测/{suite}", "通过" if ok else "未通过", ok, detail, alert=not ok)


def check_monthly(rep: Report):
    rep.add("依赖漏洞扫描", "pip-audit 建议手工执行", None, "pip install pip-audit && pip-audit -r requirements.lock")
    rep.add("密钥轮换提醒", "季度检查项", None, "AGENT_SECRET_KEY / SMTP 授权码 / 大模型 KEY")
    rep.add("账号权限复核", "检查是否有遗留测试账号", None, "见 scripts/verify_deployment.py")


def check_quarterly(rep: Report):
    rep.add("恢复演练", "需人工执行 scripts/restore_drill.py", None, "季度一次，产出记录到 docs/ops-ledger.md")
    rep.add("容量压测", "对照并发基线（需自备压测工具）", None, "手工压测 / 外部工具")


# ────────────────────────────────────────────────────────────────
def send_mail(env: dict, subject: str, body: str) -> bool:
    host = env.get("QQ_SMTP_HOST", "smtp.qq.com")
    port = int(env.get("QQ_SMTP_PORT", "465"))
    sender = env.get("QQ_SMTP_SENDER", "")
    pwd = env.get("QQ_SMTP_PASSWORD", "")
    to = env.get("OPS_ALERT_TO") or sender
    if not (sender and pwd and to):
        print("  ⚠️ 未配置 SMTP，跳过告警邮件")
        return False
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) as s:
            s.login(sender, pwd)
            s.send_message(msg)
        print(f"  ✅ 告警邮件已发送至 {to}")
        return True
    except Exception as e:
        print(f"  ❌ 告警邮件发送失败: {e}")
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope", default="daily",
                    choices=["daily", "weekly", "monthly", "quarterly"])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-mail", action="store_true")
    a = ap.parse_args()

    env = load_env()
    rep = Report(a.scope)
    print(f"═══ AgentForge 运维检查（{a.scope}）{datetime.now():%Y-%m-%d %H:%M:%S} ═══")
    print("【可用性】");      check_health(env, rep)
    print("【指标】");        check_metrics(env, rep)
    print("【资源】");        check_resources(rep)
    print("【备份】");        check_backup(rep)
    print("【日志】");        check_logs(rep, a.scope in ("weekly", "monthly", "quarterly"))
    print("【内容治理】");    check_moderation(rep, a.scope in ("weekly", "monthly", "quarterly"))
    print("【文档引擎】");    check_doc_pipeline(rep)
    print("【安全基线】");    check_security(rep, env)
    if a.scope in ("weekly", "monthly", "quarterly"):
        print("【智能体评测】"); check_agent_eval(rep)
    if a.scope in ("monthly", "quarterly"):
        print("【月度项】");  check_monthly(rep)
    if a.scope == "quarterly":
        print("【季度项】");  check_quarterly(rep)

    result = rep.as_dict()
    # 留痕：写入运维台账日志
    ledger = ROOT / "logs" / "ops_check.log"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as f:
        f.write(json.dumps(result, ensure_ascii=False) + "\n")

    print()
    if rep.alerts:
        print(f"⚠️ 触发 {len(rep.alerts)} 条告警：")
        for a_ in rep.alerts:
            print(f"   - {a_}")
        if not a.no_mail:
            subj = f"[AgentForge 告警] {len(rep.alerts)} 项异常 · {datetime.now():%Y-%m-%d %H:%M}"
            body = "\n".join(rep.alerts) + f"\n\n主机: {platform.node()}\n时间: {result['time']}\n"
            send_mail(env, subj, body)
    else:
        print("✅ 全部检查项通过，无告警")

    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if rep.alerts else 0


if __name__ == "__main__":
    sys.exit(main())
