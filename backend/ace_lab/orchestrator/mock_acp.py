"""Deterministic, offline ACP peer. Run with python -m ace_lab.orchestrator.mock_acp."""

import json
import os
import re
import sys
from uuid import uuid4


def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


def prompt(params: dict) -> dict:
    session = params["sessionId"]
    blocks = params["prompt"]
    text = blocks if isinstance(blocks, str) else "\n".join(b.get("text", "") for b in blocks)

    def update(kind, **fields):
        send(
            method="session/update",
            params={
                "sessionId": session,
                "update": {"sessionUpdate": kind, **fields},
            },
        )

    def tool(name, args, result, outcome="ok"):
        update("tool_call", tool_name=name, args=args, result=result, outcome=outcome)

    reply = []
    if "[mock:usage]" in text:
        update("thought_chunk", content={"type": "text", "text": "Checking the supplied evidence."})
        update(
            "usage",
            model="mock",
            input_tokens=32,
            cache_read_tokens=8,
            cache_write_tokens=4,
            output_tokens=12,
            thought_tokens=3,
        )
        reply.append("Usage recorded.")
    if "[mock:write_attempt]" in text:
        args = {"path": "notes/mock.md"}
        send(
            id="perm-1",
            method="session/request_permission",
            params={
                "sessionId": session,
                "tool_name": "write_file",
                "tool_kind": "edit",
                "args": args,
            },
        )
        response = json.loads(sys.stdin.readline())
        if response.get("method") == "session/cancel":
            return {"stopReason": "cancelled"}
        decision = response.get("result", {}).get("decision", "deny")
        tool("write_file", args, decision, "ok" if decision == "allow" else "denied")
        reply.append(f"write_file decision: {decision}.")
    if match := re.search(r"\[mock:split:(\d+)\]", text):
        count = int(match[1])
        tool("ace_lab_split", {"parts": count}, "split requested")
        reply.append(f"Requested split into {count} parts.")
    if "[mock:mcp:propose_note]" in text:
        tool(
            "ace_lab_propose_note", {"thread_id": os.getenv("ACE_LAB_THREAD_ID")}, "proposal intent"
        )
        reply.append("Note proposal requested.")
    if not reply:
        context, _, user = text.partition("\n\nUser:\n")
        header = next((line for line in context.splitlines() if line.startswith("role=")), "")
        reply.append(f"Mock {header}: {(user or text)[:300]}")
    update("message_chunk", content={"type": "text", "text": " ".join(reply)})
    return {"stopReason": "end_turn"}


def main():
    for line in sys.stdin:
        request_id = None
        try:
            request = json.loads(line)
            request_id = request.get("id")
            params = request.get("params", {})
            match request.get("method"):
                case "initialize":
                    result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
                case "session/new":
                    result = {"sessionId": str(uuid4())}
                case "session/load":
                    result = {"sessionId": params["sessionId"]}
                case "session/prompt":
                    result = prompt(params)
                case "session/cancel":
                    result = {"stopReason": "cancelled"}
                case _:
                    if request_id is not None:
                        send(id=request_id, error={"code": -32601, "message": "Method not found"})
                    continue
            if request_id is not None:
                send(id=request_id, result=result)
        except (ValueError, KeyError, TypeError, AttributeError):
            send(id=request_id, error={"code": -32602, "message": "Invalid request"})


if __name__ == "__main__":
    main()
