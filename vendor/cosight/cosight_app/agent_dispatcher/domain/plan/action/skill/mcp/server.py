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

import abc
import asyncio
import os
import shutil
import sys
import traceback
from contextlib import AsyncExitStack, AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp import ClientSession, StdioServerParameters, Tool as MCPTool, stdio_client
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.types import CallToolResult, JSONRPCMessage
from vendor.cosight.cosight_app.agent_dispatcher.infrastructure.entity.exception.error_code_consts import MCP_ERROR

from vendor.cosight.cosight_app.agent_dispatcher.infrastructure.entity.exception.ZaeFrameworkException import \
    NaeFrameworkException
from vendor.cosight.cosight_app.common.logger_util import logger


def _resolve_mcp_headers(headers: dict[str, Any] | None) -> dict[str, str] | None:
    """解析 MCP HTTP 请求头；值以 $ 开头时从环境变量读取。"""
    if not headers:
        return None
    resolved: dict[str, str] = {}
    for key, value in headers.items():
        if isinstance(value, str) and value.startswith("$"):
            env_val = os.environ.get(value[1:], "").strip()
            if env_val:
                resolved[key] = env_val
        elif value is not None:
            resolved[key] = str(value)
    return resolved or None


def _mcp_ssl_verify(config: dict[str, Any] | None = None) -> bool:
    """是否校验 MCP HTTPS 证书。

    优先级：mcp_server_config.verify > 环境变量 MCP_SSL_VERIFY > 默认 True。
    对方证书过期时可在配置中设 verify=false，或设 MCP_SSL_VERIFY=0。
    """
    if config is not None and "verify" in config:
        return bool(config["verify"])
    flag = os.environ.get("MCP_SSL_VERIFY", "1").strip().lower()
    return flag not in ("0", "false", "no", "off")


def _create_mcp_httpx_client(
    *,
    headers: dict[str, str] | None,
    timeout: httpx.Timeout,
    verify: bool = True,
) -> httpx.AsyncClient:
    """创建 MCP 用 httpx 客户端；verify=False 时跳过 TLS 校验（仅临时兜底）。"""
    if verify:
        return create_mcp_http_client(headers=headers, timeout=timeout)
    kwargs: dict[str, Any] = {
        "follow_redirects": True,
        "timeout": timeout,
        "verify": False,
    }
    if headers is not None:
        kwargs["headers"] = headers
    logger.warning("MCP HTTP client SSL verify disabled (certificate check skipped)")
    return httpx.AsyncClient(**kwargs)


def _resolve_stdio_command(cmd: str) -> str:
    if cmd in ("python", "python3", "py"):
        return sys.executable
    for name in (cmd, f"{cmd}.cmd", f"{cmd}.exe"):
        path = shutil.which(name)
        if path:
            return path
    python_dir = Path(sys.executable).resolve().parent
    for candidate in (
        python_dir / f"{cmd}.exe",
        python_dir / f"{cmd}.cmd",
        python_dir / "Scripts" / f"{cmd}.exe",
        python_dir / "Scripts" / f"{cmd}.cmd",
    ):
        if candidate.exists():
            return str(candidate)
    return cmd


class MCPServer(abc.ABC):
    """Base class for Model Context Protocol servers."""

    @abc.abstractmethod
    async def connect(self):
        """Connect to the server. For example, this might mean spawning a subprocess or
        opening a network connection. The server is expected to remain connected until
        `cleanup()` is called.
        """
        pass

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """A readable name for the server."""
        pass

    @abc.abstractmethod
    async def cleanup(self):
        """Cleanup the server. For example, this might mean closing a subprocess or
        closing a network connection.
        """
        pass

    @abc.abstractmethod
    async def list_tools(self) -> list[MCPTool]:
        """List the tools available on the server."""
        pass

    @abc.abstractmethod
    async def call_tool(self, tool_name: str, arguments: dict[str, Any] | None) -> CallToolResult:
        """Invoke a tool on the server."""
        pass


class _MCPServerWithClientSession(MCPServer, abc.ABC):
    """Base class for MCP servers that use a `ClientSession` to communicate with the server."""

    def __init__(self, cache_tools_list: bool, name: str):
        """
        Args:
            cache_tools_list: Whether to cache the tools list. If `True`, the tools list will be
            cached and only fetched from the server once. If `False`, the tools list will be
            fetched from the server on each call to `list_tools()`. The cache can be invalidated
            by calling `invalidate_tools_cache()`. You should set this to `True` if you know the
            server will not change its tools list, because it can drastically improve latency
            (by avoiding a round-trip to the server every time).
        """
        self.session: ClientSession | None = None
        self.exit_stack: AsyncExitStack = AsyncExitStack()
        self._cleanup_lock: asyncio.Lock = asyncio.Lock()
        self.cache_tools_list = cache_tools_list

        # The cache is always dirty at startup, so that we fetch tools at least once
        self._cache_dirty = True
        self._tools_list: list[MCPTool] | None = None
        self._name = name

    @abc.abstractmethod
    def create_streams(
            self,
    ) -> AbstractAsyncContextManager[
        tuple[
            MemoryObjectReceiveStream[JSONRPCMessage | Exception],
            MemoryObjectSendStream[JSONRPCMessage],
        ]
    ]:
        """Create the streams for the server."""
        pass

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        await self.cleanup()

    def invalidate_tools_cache(self):
        """Invalidate the tools cache."""
        self._cache_dirty = True

    async def connect(self):
        """Connect to the server."""
        logger.info(f"Connect to the server {self._name} start")
        try:
            transport = await self.exit_stack.enter_async_context(self.create_streams())
            logger.info(f"Connect to the transport {self._name} ")
            read, write = transport
            session = await self.exit_stack.enter_async_context(ClientSession(read, write))
            logger.info(f"Connect to the session {self._name}")
            await session.initialize()
            logger.info(f"initialize the session {self._name}")
            self.session = session
            logger.info(f"Connect to the server {self._name} end")
        except Exception as e:
            logger.error(f"Error initializing MCP server: {traceback.format_exc()}")
            await self.cleanup()
            raise

    async def list_tools(self) -> list[MCPTool]:
        """List the tools available on the server."""
        if not self.session:
            raise NaeFrameworkException(MCP_ERROR,
                                        f"Server {self._name} not initialized. Make sure you call `connect()` first.")

        # Return from cache if caching is enabled, we have tools, and the cache is not dirty
        if self.cache_tools_list and not self._cache_dirty and self._tools_list:
            return self._tools_list

        # Reset the cache dirty to False
        self._cache_dirty = False

        # Fetch the tools from the server
        self._tools_list = (await self.session.list_tools()).tools
        return self._tools_list

    async def call_tool(self, tool_name: str, arguments: dict[str, Any] | None) -> CallToolResult:
        """Invoke a tool on the server."""
        if not self.session:
            raise NaeFrameworkException(MCP_ERROR,
                                        f"Server {self._name} not initialized. Make sure you call `connect()` first.")

        return await self.session.call_tool(tool_name, arguments)

    async def cleanup(self):
        """Cleanup the server."""
        logger.info(f"Cleanup the server {self._name}.")
        async with self._cleanup_lock:
            try:
                await self.exit_stack.aclose()
                self.session = None
            except BaseException as e:
                # ExceptionGroup / CancelledError 等不继承 Exception，仍需吞掉以免污染调用栈
                logger.error(f"Error cleaning up server: {e}", exc_info=True)
                self.session = None


class MCPServerStdio(_MCPServerWithClientSession):

    def __init__(self, name: str, config: dict[str, Any], cache_tools_list: bool = False):
        """Create a new MCP server based on the stdio transport.

        Args:
            config: The params that configure the server. This includes the command to run to
                start the server, the args to pass to the command, the environment variables to
                set for the server, the working directory to use when spawning the process, and
                the text encoding used when sending/receiving messages to the server.
            cache_tools_list: Whether to cache the tools list. If `True`, the tools list will be
                cached and only fetched from the server once. If `False`, the tools list will be
                fetched from the server on each call to `list_tools()`. The cache can be
                invalidated by calling `invalidate_tools_cache()`. You should set this to `True`
                if you know the server will not change its tools list, because it can drastically
                improve latency (by avoiding a round-trip to the server every time).
            name: A readable name for the server.
        """
        super().__init__(cache_tools_list, name)
        self._name: str = name
        self.config: dict = dict(config)
        self.config["command"] = _resolve_stdio_command(self.config.get("command", ""))

    def create_streams(
            self,
    ) -> AbstractAsyncContextManager[
        tuple[
            MemoryObjectReceiveStream[JSONRPCMessage | Exception],
            MemoryObjectSendStream[JSONRPCMessage],
        ]
    ]:
        """Create the streams for the server."""
        logger.info(f"{self.config}")
        env = self.config.get("env")
        if env is not None:
            env = {**os.environ, **env}
        parameters = StdioServerParameters(
            command=self.config["command"],
            args=self.config.get("args", []),
            env=env,
            cwd=self.config.get("cwd"),
            encoding=self.config.get("encoding", "utf-8"),
            encoding_error_handler=self.config.get("encoding_error_handler", "strict"),
        )

        return stdio_client(parameters)

    @property
    def name(self) -> str:
        """A readable name for the server."""
        return self._name


class MCPServerSse(_MCPServerWithClientSession):
    """MCP server implementation that uses the HTTP with SSE transport. See the [spec]
    (https://spec.modelcontextprotocol.io/specification/2024-11-05/basic/transports/#http-with-sse)
    for details.
    """

    def __init__(self, name: str, config: dict[str, Any], cache_tools_list: bool = False):
        """Create a new MCP server based on the HTTP with SSE transport.

        Args:
            config: The params that configure the server. This includes the URL of the server,
                the headers to send to the server, the timeout for the HTTP request, and the
                timeout for the SSE connection.

            cache_tools_list: Whether to cache the tools list. If `True`, the tools list will be
                cached and only fetched from the server once. If `False`, the tools list will be
                fetched from the server on each call to `list_tools()`. The cache can be
                invalidated by calling `invalidate_tools_cache()`. You should set this to `True`
                if you know the server will not change its tools list, because it can drastically
                improve latency (by avoiding a round-trip to the server every time).

            name: A readable name for the server
        """
        super().__init__(cache_tools_list, name)

        self.config = config
        self._name = name

    def create_streams(
            self,
    ) -> AbstractAsyncContextManager[
        tuple[
            MemoryObjectReceiveStream[JSONRPCMessage | Exception],
            MemoryObjectSendStream[JSONRPCMessage],
        ]
    ]:
        """Create the streams for the server."""
        cfg = self.config
        headers = _resolve_mcp_headers(cfg.get("headers"))
        timeout = float(cfg.get("timeout", 5))
        read_timeout = float(cfg.get("sse_read_timeout", 60 * 5))
        verify = _mcp_ssl_verify(cfg)
        logger.info({"url": cfg.get("url"), "transport": "sse", "verify": verify})

        def _factory(headers=None, timeout=None, auth=None):
            return _create_mcp_httpx_client(
                headers=headers,
                timeout=timeout if timeout is not None else httpx.Timeout(5.0, read=read_timeout),
                verify=verify,
            )

        return sse_client(
            url=cfg["url"],
            headers=headers,
            timeout=timeout,
            sse_read_timeout=read_timeout,
            httpx_client_factory=_factory,
        )

    @property
    def name(self) -> str:
        """A readable name for the server."""
        return self._name


class MCPServerStreamableHttp(_MCPServerWithClientSession):
    """MCP server via Streamable HTTP transport (MCP spec 2025-03-26+)."""

    def __init__(self, name: str, config: dict[str, Any], cache_tools_list: bool = False):
        super().__init__(cache_tools_list, name)
        self.config = config
        self._name = name

    def create_streams(
            self,
    ) -> AbstractAsyncContextManager[
        tuple[
            MemoryObjectReceiveStream[JSONRPCMessage | Exception],
            MemoryObjectSendStream[JSONRPCMessage],
        ]
    ]:
        cfg = self.config
        url = cfg["url"]
        headers = _resolve_mcp_headers(cfg.get("headers"))
        timeout = float(cfg.get("timeout", 30))
        read_timeout = float(cfg.get("sse_read_timeout", 300))
        terminate_on_close = cfg.get("terminate_on_close", True)
        verify = _mcp_ssl_verify(cfg)

        @asynccontextmanager
        async def _streams():
            logger.info({
                "url": url,
                "transport": "streamable_http",
                "verify": verify,
                "headers": list((headers or {}).keys()),
            })
            httpx_client = _create_mcp_httpx_client(
                headers=headers,
                timeout=httpx.Timeout(timeout, read=read_timeout),
                verify=verify,
            )
            async with httpx_client:
                async with streamable_http_client(
                    url=url,
                    http_client=httpx_client,
                    terminate_on_close=terminate_on_close,
                ) as (read, write, _session_id_cb):
                    yield read, write

        return _streams()

    @property
    def name(self) -> str:
        return self._name
