"""Unified ACE Lab command line."""

import argparse
import asyncio
import json
from dataclasses import replace

import uvicorn

from .api.app import build_services, create_app
from .api.routes.system import environment_status
from .config import Settings
from .governance.gates import GATES
from .orchestrator.routing import RoutingService
from .redaction import redact_obj


def main() -> None:
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(prog="ace-lab")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--name", required=True)
    init.add_argument("--research-type", default="general")
    init.add_argument("--workspace-path")
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default=settings.host)
    serve.add_argument("--port", type=int, default=settings.port)
    commands.add_parser("mcp").add_argument("--list-tools", action="store_true")
    gate = commands.add_parser("gate")
    gate.add_argument("--item", required=True)
    gate.add_argument("--gate", choices=GATES, required=True)
    gate.add_argument("--payload", type=json.loads, default={})
    watch = commands.add_parser("watch").add_subparsers(dest="operation", required=True)
    run = watch.add_parser("run")
    run.add_argument("--project", required=True)
    run.add_argument("--watch", required=True)
    watch.add_parser("tick").add_argument("--project")
    commands.add_parser("export").add_argument("--project", required=True)
    commands.add_parser("status").add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "serve":
            settings = replace(settings, host=args.host, port=args.port)
            uvicorn.run(create_app(settings), host=settings.host, port=settings.port)
            return
        if args.command == "mcp":
            from .mcp_server.server import list_tool_descriptors, serve_stdio

            if not args.list_tools:
                asyncio.run(serve_stdio())
                return
            result = list_tool_descriptors()
        elif args.command == "status":
            result = environment_status(RoutingService(settings))
        else:
            state = build_services(settings, relay=True)
            if args.command == "init":
                result = state.workspace.create_project(
                    args.name, args.research_type, args.workspace_path
                )
                state.skills.sync_project_skills(result["id"])
            elif args.command == "gate":
                result = state.gates.run_gate(args.item, args.gate, args.payload)
            elif args.command == "export":
                result = state.exporter.export_project(args.project)
            elif args.operation == "run":
                result = state.watches.run_watch(args.project, args.watch)
            else:
                result = state.watches.tick(args.project)
    except (KeyError, ValueError, OSError) as exc:
        parser.error(redact_obj(str(exc), settings.katyusha_token))
    pretty = args.command == "status" and not args.json
    print(json.dumps(redact_obj(result, settings.katyusha_token), indent=2 if pretty else None))


if __name__ == "__main__":
    main()
