"""Single-session ACP stdio adapter for configured HTTP providers."""

import argparse
import json
import os
import sys
from pathlib import Path
from threading import Event, Lock, Thread
from urllib.parse import quote
from uuid import uuid4

import httpx

from ..config import Settings
from ..redaction import redact_text
from .routing import RoutingService


def credentials(profile: dict) -> tuple[str | None, dict]:
    kind = profile["provider_type"]
    if kind == "ollama":
        return None, {}
    key = os.getenv(profile.get("api_key_env") or "")
    if not key:
        raise ValueError("API key not configured")
    if kind == "anthropic":
        return key, {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if kind == "gemini":
        return key, {"x-goog-api-key": key}
    return key, {"Authorization": f"Bearer {key}"}


def _request(kind, model, prompt):
    messages = [{"role": "user", "content": prompt}]
    if kind == "gemini":
        name = quote(model.removeprefix("models/"), safe="")
        return f"/models/{name}:generateContent", {"contents": [{"parts": [{"text": prompt}]}]}
    payload = {"model": model, "messages": messages}
    if kind == "anthropic":
        return "/v1/messages", {**payload, "max_tokens": 4096}
    if kind == "ollama":
        return "/api/chat", {**payload, "stream": False}
    return "/chat/completions", payload


def _response(kind, data):
    usage = data.get("usage", {})
    if kind == "anthropic":
        text = "".join(part.get("text", "") for part in data["content"])
        return text, usage.get("input_tokens", 0), usage.get("output_tokens", 0)
    if kind == "gemini":
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        usage = data.get("usageMetadata", {})
        return text, usage.get("promptTokenCount", 0), usage.get("candidatesTokenCount", 0)
    if kind == "ollama":
        return (
            data["message"]["content"],
            data.get("prompt_eval_count", 0),
            data.get("eval_count", 0),
        )
    text = data["choices"][0]["message"]["content"]
    return text, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)


class DirectAPI:
    def __init__(self, profile: dict, transport=None):
        self.profile = profile
        self.transport = transport
        self.session_id = None
        self.model = None
        self.cancelled = Event()

    def call(self, method, params, update):
        if method == "initialize":
            return {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
        if method in ("session/new", "session/load"):
            self.session_id = params["sessionId"] if method == "session/load" else str(uuid4())
            models = list(self.profile.get("models", []))
            self.model = self.profile.get("default_model") or next(iter(models), None)
            if self.model and self.model not in models:
                models.insert(0, self.model)
            self.cancelled.clear()
            return {
                "sessionId": self.session_id,
                "models": {
                    "currentModelId": self.model,
                    "availableModels": [{"modelId": m, "name": m} for m in models],
                },
            }
        if not self.session_id or params.get("sessionId") != self.session_id:
            raise ValueError("Invalid session")
        if method == "session/set_model":
            model = params["modelId"]
            if not isinstance(model, str) or not 1 <= len(model.strip()) <= 160:
                raise ValueError("Invalid model")
            self.model = model.strip()
            return {}
        if method == "session/cancel":
            self.cancelled.set()
            return {"stopReason": "cancelled"}
        if method != "session/prompt":
            raise NotImplementedError
        if not self.model or not self.profile.get("base_url"):
            raise ValueError("Missing model or base URL")
        blocks = params["prompt"]
        prompt = blocks if isinstance(blocks, str) else "\n".join(b.get("text", "") for b in blocks)
        kind = self.profile["provider_type"]
        model = self.model
        key, headers = credentials(self.profile)
        path, body = _request(kind, model, prompt)
        base = self.profile["base_url"].rstrip("/")
        if kind == "anthropic" and base.endswith("/v1"):
            path = path.removeprefix("/v1")
        try:
            with httpx.Client(transport=self.transport, timeout=100, trust_env=False) as client:
                response = client.post(base + path, headers=headers, json=body)
                response.raise_for_status()
                text, inputs, outputs = _response(kind, response.json())
                if not isinstance(text, str):
                    raise TypeError
                usage = {
                    "model": model,
                    "input_tokens": max(0, int(inputs)),
                    "output_tokens": max(0, int(outputs)),
                }
        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
            OverflowError,
        ):
            raise RuntimeError("Direct provider request failed") from None
        if self.cancelled.is_set():
            return {"stopReason": "cancelled"}
        update(
            {
                "sessionId": self.session_id,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": redact_text(text, key)},
                },
            }
        )
        return {"stopReason": "end_turn", "usage": usage}


def serve(api: DirectAPI):
    lock = Lock()

    def send(**message):
        with lock:
            print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

    def handle(request_id, method, params):
        try:
            result = api.call(
                method, params, lambda data: send(method="session/update", params=data)
            )
            if request_id is not None:
                send(id=request_id, result=result)
        except NotImplementedError:
            send(id=request_id, error={"code": -32601, "message": "Method not found"})
        except Exception:  # noqa: BLE001 - isolate each untrusted JSON-RPC request
            # Provider errors and malformed requests can contain credentials.
            send(id=request_id, error={"code": -32603, "message": "Direct provider request failed"})

    worker = None
    for line in sys.stdin:
        try:
            request = json.loads(line)
            args = (request.get("id"), request["method"], request.get("params", {}))
        except (ValueError, KeyError, AttributeError, TypeError):
            send(id=None, error={"code": -32600, "message": "Invalid request"})
            continue
        if worker and worker.is_alive() and args[1] != "session/cancel":
            send(id=args[0], error={"code": -32000, "message": "Session busy"})
        elif args[1] == "session/prompt":
            api.cancelled.clear()
            worker = Thread(target=handle, args=args, daemon=True)
            worker.start()
        else:
            handle(*args)
    if worker and not api.cancelled.is_set():
        worker.join()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--provider", required=True)
    args = parser.parse_args()
    try:
        routing = RoutingService(Settings(config_dir=args.config_dir))
        profile = routing.load()["adapters"][args.provider]
        if profile["kind"] != "direct_api":
            raise ValueError
    except (KeyError, ValueError, OSError):
        parser.error("Invalid direct provider configuration")
    serve(DirectAPI(profile))


if __name__ == "__main__":
    main()
