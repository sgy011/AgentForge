# -*- coding: utf-8 -*-
"""最前置启动钩子：彻底解决 unknown encoding: cp437。

部分宝塔/精简 Python 没有 encodings.cp437。本模块会：
1. 向 sys.modules 注入假的 encodings.cp437（基于 latin-1）
2. 清理 codecs 负缓存并注册查找函数
3. 给 zipfile.ZipFile 打补丁（Py3.11+ 强制 metadata_encoding=latin-1）

必须在 import fastapi / docx / zipfile 之前执行。
"""
from __future__ import annotations

import codecs
import sys
import types


def _clear_codec_cache(*names: str) -> None:
    cache = getattr(codecs, "_cache", None)
    if not isinstance(cache, dict):
        return
    for n in names:
        cache.pop(n, None)
        cache.pop(n.lower().replace("-", "_"), None)


def _latin1_codec():
    """拿到可用的 latin-1 CodecInfo。"""
    for name in ("latin-1", "latin_1", "iso8859-1", "iso_8859_1"):
        try:
            return codecs.lookup(name)
        except LookupError:
            continue
    # 最后手段：用 codecs 内置 C 函数包一层
    def encode(input, errors="strict"):
        return codecs.latin_1_encode(input, errors)

    def decode(input, errors="strict"):
        return codecs.latin_1_decode(input, errors)

    class IncrementalEncoder(codecs.IncrementalEncoder):
        def encode(self, input, final=False):
            return codecs.latin_1_encode(input, self.errors)[0]

    class IncrementalDecoder(codecs.IncrementalDecoder):
        def decode(self, input, final=False):
            return codecs.latin_1_decode(input, self.errors)[0]

    return codecs.CodecInfo(
        name="latin-1",
        encode=encode,
        decode=decode,
        incrementalencoder=IncrementalEncoder,
        incrementaldecoder=IncrementalDecoder,
        streamreader=codecs.StreamReader,
        streamwriter=codecs.StreamWriter,
    )


def _inject_cp437_module() -> None:
    base = _latin1_codec()
    mod_name = "encodings.cp437"

    mod = types.ModuleType(mod_name)
    mod.__file__ = "<yunzhan-boot-cp437>"

    def encode(input, errors="strict"):
        return base.encode(input, errors)

    def decode(input, errors="strict"):
        return base.decode(input, errors)

    IncrementalEncoder = base.incrementalencoder
    IncrementalDecoder = base.incrementaldecoder
    StreamWriter = base.streamwriter
    StreamReader = base.streamreader

    def getregentry():
        return codecs.CodecInfo(
            name="cp437",
            encode=encode,
            decode=decode,
            incrementalencoder=IncrementalEncoder,
            incrementaldecoder=IncrementalDecoder,
            streamreader=StreamReader,
            streamwriter=StreamWriter,
        )

    mod.encode = encode
    mod.decode = decode
    mod.IncrementalEncoder = IncrementalEncoder
    mod.IncrementalDecoder = IncrementalDecoder
    mod.StreamWriter = StreamWriter
    mod.StreamReader = StreamReader
    mod.getregentry = getregentry
    sys.modules[mod_name] = mod

    try:
        import encodings.aliases as aliases

        for a in ("cp437", "ibm437", "437", "csibm437"):
            aliases.aliases[a] = "cp437"
    except Exception:
        pass


def _register_search() -> None:
    base = _latin1_codec()
    targets = {
        "cp437",
        "ibm437",
        "437",
        "csibm437",
        "cp850",
        "ibm850",
        "850",
        "cp852",
        "cp866",
        "cp1252",
        "windows_1252",
    }

    def _search(name: str):
        n = (name or "").lower().replace("-", "_")
        if n not in targets:
            return None
        return codecs.CodecInfo(
            name="cp437",
            encode=base.encode,
            decode=base.decode,
            incrementalencoder=base.incrementalencoder,
            incrementaldecoder=base.incrementaldecoder,
            streamreader=base.streamreader,
            streamwriter=base.streamwriter,
        )

    codecs.register(_search)


def _patch_zipfile() -> None:
    import zipfile

    if getattr(zipfile.ZipFile, "_yunzhan_meta_patched", False):
        return

    _orig = zipfile.ZipFile.__init__

    def _init(self, file, mode="r", *args, **kwargs):
        if (
            mode == "r"
            and "metadata_encoding" not in kwargs
            and sys.version_info >= (3, 11)
        ):
            kwargs["metadata_encoding"] = "latin-1"
        try:
            return _orig(self, file, mode, *args, **kwargs)
        except TypeError:
            kwargs.pop("metadata_encoding", None)
            return _orig(self, file, mode, *args, **kwargs)
        except LookupError:
            _clear_codec_cache("cp437", "ibm437", "437")
            _inject_cp437_module()
            _register_search()
            try:
                if hasattr(file, "seek"):
                    file.seek(0)
            except Exception:
                pass
            if sys.version_info >= (3, 11):
                kwargs["metadata_encoding"] = "latin-1"
            try:
                return _orig(self, file, mode, *args, **kwargs)
            except TypeError:
                kwargs.pop("metadata_encoding", None)
                return _orig(self, file, mode, *args, **kwargs)

    zipfile.ZipFile.__init__ = _init  # type: ignore[method-assign]
    zipfile.ZipFile._yunzhan_meta_patched = True  # type: ignore[attr-defined]


def install() -> bool:
    _clear_codec_cache("cp437", "ibm437", "437", "csibm437")
    try:
        _inject_cp437_module()
    except Exception as e:
        print(f"[boot_codecs] inject skip: {e}", file=sys.stderr)
    try:
        _register_search()
    except Exception as e:
        print(f"[boot_codecs] register skip: {e}", file=sys.stderr)
    try:
        _patch_zipfile()
    except Exception as e:
        print(f"[boot_codecs] zipfile patch skip: {e}", file=sys.stderr)

    try:
        codecs.lookup("cp437")
        b"test".decode("cp437")
        "test".encode("cp437")
        return True
    except Exception as e:
        print(f"[boot_codecs] FAIL: {e}", file=sys.stderr)
        return False


_OK = install()
