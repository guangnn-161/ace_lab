"""One synchronous ACP conversation with an interruptible stdio reader."""

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Lock, Thread
from time import monotonic

from .. import __version__
from ..config import Settings
from ..mcp_server.server import tool_kind

type PermissionHandler = Callable[[str, str, dict], tuple[str, str]]


class ACPClient:
    def __init__(
        self,
        command: list[str],
        settings: Settings,
        project_id: str,
        thread_id: str,
        cwd: str,
        permission_handler: PermissionHandler,
        on_update: Callable[[dict], None],
        timeout: float | None = None,
        init_timeout: float = 120,
    ):
        host = "[::1]" if settings.host == "::1" else settings.host
        self.backend_url = f"http://{host}:{settings.port}"
        self.project_id = project_id
        self.thread_id = thread_id
        self._supports_http_mcp = False
        context = {
            "ACE_LAB_HOME": str(settings.home),
            "ACE_LAB_PROJECT_ID": project_id,
            "ACE_LAB_THREAD_ID": thread_id,
        }
        self.session_params = {
            "cwd": str(cwd),
            "mcpServers": [
                {
                    "name": "ace-lab",
                    "command": sys.executable,
                    "args": ["-m", "ace_lab", "mcp"],
                    "env": [{"name": key, "value": value} for key, value in context.items()],
                }
            ],
        }
        self.permission_handler = permission_handler
        self.on_update = on_update
        self.timeout = settings.acp_timeout if timeout is None else timeout
        self.init_timeout = min(init_timeout, self.timeout) if timeout is not None else init_timeout
        self.session_id = None
        self._sequence = 0
        self._write_lock = Lock()
        self._cancelled = Event()
        self._lines = Queue()
        env = {**os.environ, **context, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
        env["ACE_LAB_URL"] = self.backend_url
        env.pop("ACE_LAB_KATYUSHA_TOKEN", None)
        env.pop("ACE_LAB_WEBVIEW_RPC_TOKEN", None)
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            cwd=Path(__file__).resolve().parents[2],
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._reader = Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        try:
            for line in self.process.stdout:
                self._lines.put(line)
        finally:
            self._lines.put(None)

    def _send(self, **message):
        with self._write_lock:
            self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            self.process.stdin.flush()

    def _permission(self, params: dict) -> dict:
        tool = params.get("toolCall", {})
        raw = params.get("args", tool.get("rawInput", {}))
        title = params.get("tool_name") or tool.get("title", "unknown")
        kind = params.get("tool_kind") or tool.get("kind", "unknown")
        name = title
        args = raw if isinstance(raw, dict) else {}
        # Explicit server identity takes precedence over an ACE-looking display title.
        if "ServerName" in args and args["ServerName"] not in ("ace-lab", "ace_lab"):
            # A bare title must not inherit the edits-mode WebView write allowance.
            if isinstance(title, str) and tool_kind(title):
                name = f"MCP Tool {title}"
        elif "ServerName" in args and "ToolName" in args:
            candidate = args["ToolName"]
            if isinstance(candidate, str) and (registered := tool_kind(candidate)):
                name, kind = candidate, registered
                args = args.get("Arguments", {})
        elif isinstance(title, str):
            match = re.fullmatch(
                r"(?:MCP Tool |mcp__ace[-_]lab__|ace[-_]lab[/.:])?(ace_lab_[a-z0-9_]+)", title
            )
            if match and (registered := tool_kind(match.group(1))):
                name, kind = match.group(1), registered
                args = args.get("Arguments", args)
        args = args if isinstance(args, dict) else {}
        decision, source = self.permission_handler(name, kind, args)
        if "options" in params:
            # Native ACP options are scoped to this request, never grant "always".
            kind = "allow_once" if decision == "allow" else "reject_once"
            for option in params["options"]:
                if option["kind"] == kind:
                    return {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}
            return {"outcome": {"outcome": "cancelled"}}
        return {"decision": decision, "policy_source": source}

    def _call(self, method: str, params: dict) -> dict:
        if self._cancelled.is_set():
            raise InterruptedError("ACP turn cancelled")
        self._sequence += 1
        deadline = monotonic() + (
            self.init_timeout if method in ("initialize", "session/new") else self.timeout
        )
        self._send(id=self._sequence, method=method, params=params)
        while not self._cancelled.is_set():
            try:
                remaining = (
                    deadline - monotonic()
                    if method in ("initialize", "session/new")
                    else self.timeout
                )
                if remaining <= 0:
                    raise Empty
                line = self._lines.get(timeout=remaining)
            except Empty as exc:
                raise TimeoutError("ACP adapter timed out") from exc
            if line is None:
                raise RuntimeError("ACP adapter closed the stream")
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            params = message.get("params", {})
            if message.get("method") == "session/update":
                # Session/load can replay the entire transcript, already stored locally.
                if (
                    method == "session/prompt"
                    and params.get("sessionId", self.session_id) == self.session_id
                ):
                    self.on_update(params["update"])
            elif message.get("method") == "session/request_permission":
                result = self._permission(params)
                if not self._cancelled.is_set():
                    self._send(id=message["id"], result=result)
            elif "method" in message:
                if "id" in message:
                    self._send(
                        id=message["id"], error={"code": -32601, "message": "Unsupported method"}
                    )
            elif message.get("id") == self._sequence:
                if "error" in message:
                    if message["error"].get("code") == -32601:
                        raise NotImplementedError("Unsupported ACP method")
                    raise RuntimeError(message["error"].get("message", "ACP request failed"))
                return message["result"]
        raise InterruptedError("ACP turn cancelled")

    def initialize(self) -> dict:
        result = self._call(
            "initialize",
            {
                "protocolVersion": 1,
                "clientInfo": {"name": "ace-lab", "version": __version__},
                "capabilities": {"fs": {}, "terminal": False},
            },
        )
        caps = result.get("agentCapabilities") or result.get("agent_capabilities") or {}
        mcp = caps.get("mcpCapabilities") or caps.get("mcp_capabilities") or {}
        self._supports_http_mcp = bool(mcp.get("http"))
        return result

    def _session_request(self, method: str, **params) -> dict:
        if self._supports_http_mcp and self.project_id and self.thread_id:
            server = {
                "type": "http",
                "name": "ace-lab",
                "url": f"{self.backend_url}/api/v1/mcp",
                "headers": [
                    {"name": "X-Ace-Lab-Project-Id", "value": self.project_id},
                    {"name": "X-Ace-Lab-Thread-Id", "value": self.thread_id},
                ],
            }
        else:
            stdio = self.session_params["mcpServers"][0]
            env = [*stdio["env"], {"name": "ACE_LAB_URL", "value": self.backend_url}]
            server = {**stdio, "env": env}
        return self._call(method, {**self.session_params, **params, "mcpServers": [server]})

    def session_new_full(self) -> dict:
        result = self._session_request("session/new")
        self.session_id = result["sessionId"]
        return result

    def session_new(self) -> str:
        return self.session_new_full()["sessionId"]

    def session_set_model(self, model_id: str) -> dict:
        return self._call("session/set_model", {"sessionId": self.session_id, "modelId": model_id})

    def session_load(self, session_id: str) -> str:
        self._session_request("session/load", sessionId=session_id)
        self.session_id = session_id
        return session_id

    def session_prompt(self, text: str) -> dict:
        return self._call(
            "session/prompt",
            {
                "sessionId": self.session_id,
                "prompt": [{"type": "text", "text": text}],
            },
        )

    def session_cancel(self) -> None:
        self._cancelled.set()
        if self.session_id:
            with suppress(OSError, ValueError):
                self._send(method="session/cancel", params={"sessionId": self.session_id})
        self._lines.put(None)

    def close(self) -> None:
        with self._write_lock, suppress(OSError):
            self.process.stdin.close()
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self._reader.join(timeout=1)
        self.process.stdout.close()
