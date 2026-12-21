# Copyright 2025 ZTE Corporation.
# All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

# coding=utf-8
import logging as origin_logging
import os
import re
import tarfile
import time
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler

# 日志文件目录
LOG_DIR = "logs"
# 单个日志文件大小限制为20MB
SINGLE_LOG_SIZE = 20 * 1024 * 1024
# 定义日志文件总大小限制为500MB
MAX_TOTAL_LOG_SIZE = 500 * 1024 * 1024

FORMATTER = origin_logging.Formatter(
    "[%(asctime)s.%(msecs)03d][%(process)d][%(thread)d][%(levelname)1s][%(filename)1s:%(lineno)1s] %(message)s",
    "%Y-%m-%d %H:%M:%S")


class CompressedRotatingFileHandler(RotatingFileHandler):
    # 清理节流：日志写入是热路径，绝不能每行都去盘点整个 logs/ 目录。
    # 历史事故：bak/ 累积到 442MB（上限 500MB）后，每次 rollover 都触发
    # clean_old_logs()，其中 get_total_log_size() 全盘 os.walk + 逐个 os.remove
    # 走 SafeDelete（含约 3s 超时）→ 每写一行日志阻塞 3~4s，
    # 整个多智能体任务表现为「永久卡死」。
    _CLEAN_MIN_INTERVAL = 300.0  # 秒；两次全盘清理之间的最小间隔
    # 轮转冷却：防止极端情况下连续反复压缩同一个大文件
    _ROLLOVER_MIN_INTERVAL = 5.0  # 秒

    def __init__(self, filename, max_bytes, backup_count):
        # 记录原始输入的文件名，用于每次构造日志文件名使用
        self.input_filename = filename
        filename = self._get_filename()
        if not os.path.exists(os.path.dirname(filename)):
            os.makedirs(os.path.dirname(filename), mode=0o750)

        self._last_clean_ts = 0.0
        self._last_rollover_ts = 0.0

        super().__init__(filename, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")

        # 匹配日志文件名的正则表达式（现在匹配固定文件名格式）
        self.extMatch = re.compile(r"^\.log(\.\w+)?$", re.ASCII)

        # 创建归档目录
        self.backup_dir = os.path.join(os.path.dirname(self.baseFilename), 'bak')
        if not os.path.exists(self.backup_dir):
            os.makedirs(self.backup_dir, mode=0o750)

        # 清理历史残留的未归档的log文件，修改时间超12小时未修改，则认为是残留文件
        self._backup_remains()

        # 检查并清理日志文件
        self.clean_old_logs()

    def _find_existing_log_file(self):
        """查找现有的日志文件，如果存在则返回文件名，否则返回None"""
        dir_name = os.path.dirname(os.path.abspath(self.input_filename))
        base_name = os.path.basename(self.input_filename)

        # 查找匹配的现有日志文件（固定文件名格式）
        log_file = os.path.join(dir_name, f"{base_name}.log")
        if os.path.exists(log_file) and os.path.isfile(log_file):
            # 检查文件是否可写（没有被其他进程占用）
            try:
                with open(log_file, 'a'):
                    pass
                return log_file
            except (IOError, OSError):
                # 文件被占用，跳过这个文件
                pass
        return None

    def _get_filename(self):
        """获取日志文件名，优先使用现有文件，否则创建新文件"""
        # 首先尝试查找现有的日志文件
        existing_file = self._find_existing_log_file()
        if existing_file:
            return existing_file

        # 如果没有找到现有文件，则创建新的固定文件名
        filename = os.fspath(self.input_filename)
        return "%s.log" % (os.path.abspath(filename))

    def get_files_to_delete(self):
        result = []
        for f in os.listdir(self.backup_dir):
            fullname = os.path.join(self.backup_dir, f)
            if not os.path.isfile(fullname):
                continue
            suffix = f.replace(os.path.basename(self.input_filename), "")
            if self.extMatch.match(suffix):
                result.append(os.path.join(self.backup_dir, f))
        result.sort()
        if len(result) < self.backupCount:
            result = []
        else:
            result = result[:len(result) - self.backupCount]
        return result

    def _backup_remains(self):
        dir_name = os.path.dirname(self.baseFilename)
        for f in os.listdir(dir_name):
            fullname = os.path.join(dir_name, f)
            if not os.path.isfile(fullname):
                continue
            suffix = f.replace(os.path.basename(self.input_filename), "")
            if not self.extMatch.match(suffix):
                continue
            if datetime.fromtimestamp(os.path.getmtime(fullname)) < (datetime.now() - timedelta(hours=12)):
                # 生成带时间戳的压缩备份文件名
                current_time = datetime.strftime(datetime.now(), "%Y%m%d%H%M%S")
                dfn = os.path.join(self.backup_dir, f"{os.path.basename(f)}-{current_time}.tar.gz")
                if os.path.exists(dfn):
                    try:
                        os.remove(dfn)
                    except OSError:
                        continue
                try:
                    self.rotate(fullname, dfn)
                except (OSError, PermissionError):
                    # 文件被占用，跳过这个文件
                    continue

    # overwrite
    def rotate(self, source, dest):
        """把 source 压缩到 dest，成功后删除 source。

        返回 True 表示归档成功且源文件已成功移除。

        ⚠️ 历史事故：旧实现吞掉所有异常并 `pass`，调用方无法感知失败。
        一旦 os.remove(source) 失败（Windows 上杀软/索引器占用、日志被 tail），
        co-sight.log 保持 58MB 不变 → 下一次写入 shouldRollover 仍为 True →
        每个日志行都重新压缩一遍 58MB 文件，单行阻塞 2~4 秒。
        """
        try:
            # 使用tarfile创建tar.gz格式的压缩文件，兼容Linux tar命令
            with tarfile.open(dest, 'w:gz') as tar:
                tar.add(source, arcname=os.path.basename(source))
        except (OSError, PermissionError) as e:
            # 压缩都失败：真的救不了，保留源文件
            print(f"Warning: Could not archive {source}: {e}")
            return False

        try:
            os.remove(source)
            return True
        except (OSError, PermissionError) as e:
            print(f"Warning: Could not remove source file {source}: {e}")
            return False

    # overwrite
    def doRollover(self):
        """归档 + 截断。

        ⚠️ 关键修复（防「每行日志都轮转一次」死循环）
        ------------------------------------------------
        RotatingFileHandler 的轮转前提是「归档后当前日志清零」。旧实现在
        archive 成功后**没有清空/重建** co-sight.log，也没有校验 `rotate()`
        是否真的删掉了源文件。于是只要 os.remove 失败一次，文件就永远
        > maxBytes，shouldRollover 恒为 True，每一行日志都触发一次
        58MB 级别的 tar.gz 压缩 → 智能体任务表现为永久卡死。

        现在：
          1) 只有 rotate() 成功（源文件确实被移除）才认为轮转有效；
          2) 无论成功与否都保证 self.stream 指向一个**已截断**的新文件；
          3) 加轮转冷却，避免极端情况下连续反复压缩。
        """
        now = time.time()
        if now - getattr(self, "_last_rollover_ts", 0.0) < self._ROLLOVER_MIN_INTERVAL:
            # 冷却期内不再压缩，但必须保证仍在正常追加写入
            if self.stream is None:
                self.stream = self._open()
            return
        self._last_rollover_ts = now

        if self.stream:
            try:
                self.stream.flush()
            except Exception:
                pass
            self.stream.close()
            self.stream = None

        try:
            self._backup_remains()
        except Exception:
            pass

        # 生成带时间戳的压缩备份文件名
        current_time = datetime.strftime(datetime.now(), "%Y%m%d%H%M%S")
        base_name = os.path.basename(self.baseFilename)
        dfn = os.path.join(self.backup_dir, f"{base_name}-{current_time}.tar.gz")
        try:
            if os.path.exists(dfn):
                os.remove(dfn)
        except OSError:
            pass

        archived = False
        try:
            if os.path.exists(self.baseFilename) and os.path.getsize(self.baseFilename) > 0:
                archived = self.rotate(self.baseFilename, dfn)
        except OSError:
            archived = False

        # 核心：归档成功则源文件已被删除；失败也必须截断，
        # 否则文件永远超限 → 每行日志都重新压缩。
        if not archived:
            try:
                # 截断当前文件（保留文件句柄可用性），并把超量部分丢弃
                with open(self.baseFilename, "w", encoding="utf-8"):
                    pass
            except OSError as e:
                print(f"Warning: could not truncate {self.baseFilename}: {e}")

        # 轮转后重建写入流
        self.stream = self._open()

        if self.backupCount > 0:
            try:
                for s in self.get_files_to_delete():
                    try:
                        os.remove(s)
                    except OSError:
                        continue
            except Exception:
                pass

        # 检查并清理日志文件
        self.clean_old_logs()

    def get_total_log_size(self):
        """获取logs目录下所有日志文件的总大小（包括bak目录下的备份文件）"""
        total_size = 0
        # 遍历logs目录下的所有文件
        for root, _, files in os.walk(LOG_DIR):
            for file in files:
                file_path = os.path.join(root, file)
                if os.path.isfile(file_path):
                    total_size += os.path.getsize(file_path)
        return total_size

    def get_oldest_timestamp_files(self):
        """获取所有日志文件中修改时间最早的文件列表"""
        bak_dir = os.path.join(LOG_DIR, "bak")
        file_times = {}

        # 遍历bak目录下的所有文件
        for file in os.listdir(bak_dir):
            if not file.endswith(".tar.gz"):
                continue
            file_path = os.path.join(bak_dir, file)
            if os.path.isfile(file_path):
                # 使用文件修改时间作为排序依据
                mtime = os.path.getmtime(file_path)
                if mtime not in file_times:
                    file_times[mtime] = []
                file_times[mtime].append(file_path)

        # 按修改时间排序
        if file_times:
            oldest_time = min(file_times.keys())
            return file_times[oldest_time]
        return []

    def clean_old_logs(self):
        """清理最旧的日志备份，直到总大小低于上限。

        ⚠️ 热路径保护：本方法会被 rollover 调用，而 rollover 在写入线程里。
        旧实现每次都要 `get_total_log_size()` 全盘遍历 + 逐个删除；
        叠加 SafeDelete 的 ~3s 超时后，写一行日志能阻塞数秒。
        现在：
          1) 用时间戳节流，两次全盘清理至少间隔 _CLEAN_MIN_INTERVAL；
          2) 单次调用内缓存大小账本，避免反复 os.walk；
          3) 删除失败（被占用/安全删除拦截）立即跳出，不做无意义的忙等循环。
        """
        now = time.time()
        if now - self._last_clean_ts < self._CLEAN_MIN_INTERVAL:
            return
        self._last_clean_ts = now

        try:
            total = self.get_total_log_size()
        except Exception:
            return

        guard = 0
        while total >= MAX_TOTAL_LOG_SIZE and guard < 200:
            guard += 1
            oldest_files = self.get_oldest_timestamp_files()
            if not oldest_files:
                break
            removed_any = False
            for file in oldest_files:
                try:
                    size = os.path.getsize(file)
                except OSError:
                    size = 0
                try:
                    os.remove(file)
                except OSError:
                    # 删不掉（被占用 / 被外部安全删除拦截）→ 换下一批，
                    # 但同一批全失败时必须跳出，否则会陷入死循环。
                    continue
                total -= size
                removed_any = True
            if not removed_any:
                break


class _SafeStreamHandler(origin_logging.StreamHandler):
    """Windows GBK 控制台无法输出 ✓/✅ 等字符时，降级替换而不是抛 Logging error。"""

    def emit(self, record):
        try:
            msg = self.format(record)
            stream = self.stream
            try:
                stream.write(msg + self.terminator)
            except UnicodeEncodeError:
                encoding = getattr(stream, "encoding", None) or "utf-8"
                data = (msg + self.terminator).encode(encoding, errors="replace")
                buf = getattr(stream, "buffer", None)
                if buf is not None:
                    buf.write(data)
                    if hasattr(buf, "flush"):
                        buf.flush()
                else:
                    stream.write(data.decode(encoding, errors="replace"))
            self.flush()
        except Exception:
            self.handleError(record)


def get_logger(name="co-sight"):
    log = origin_logging.getLogger(name)
    log.setLevel(origin_logging.INFO)
    # 禁止冒泡到 uvicorn/root 的 GBK StreamHandler，否则仍会 --- Logging error ---
    log.propagate = False

    if not log.handlers:
        log.addHandler(get_file_handler(name))

        # 可选：同时输出到控制台
        stream_handler = _SafeStreamHandler()
        stream_handler.setLevel(origin_logging.DEBUG)
        stream_handler.setFormatter(FORMATTER)
        log.addHandler(stream_handler)

    return log


def get_file_handler(suffix):
    # 创建 logs 目录，如果不存在的话
    if not os.path.exists(LOG_DIR):
        os.makedirs(LOG_DIR)

    # 日志文件路径
    log_file = os.path.join(LOG_DIR, suffix)

    fh = CompressedRotatingFileHandler(log_file, max_bytes=SINGLE_LOG_SIZE, backup_count=100)
    fh.setFormatter(FORMATTER)
    fh.setLevel(origin_logging.INFO)
    return fh

logger = get_logger()


def new_exception(msg, *args, **kwargs):
    kwargs['exc_info'] = 1
    logger.warning(msg, *args, **kwargs)


logger.exception = new_exception


def raise_if(condition: bool, message: str = ""):
    if condition:
        logger.error("co-sight error: " + message)
        raise Exception(message)
