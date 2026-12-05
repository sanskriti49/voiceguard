"""Optional service and offline operations commands."""

import argparse
import logging
import sys
from pathlib import Path

import uvicorn

from .cli import select_policy
from .config import ServiceConfig, load_config
from .operations import replay
from .runtime import Runtime
from .service import create_app
from .store import Store


def service_command(args: argparse.Namespace) -> int:
    import json

    try:
        if args.command == "serve":
            if args.demo and args.host not in ("127.0.0.1", "::1", "localhost"):
                raise ValueError("demo requires loopback")
            config = load_config(
                args.config,
                demo=args.demo,
                database=args.db,
                model=str(args.model) if args.model is not None else None,
            )
            if config.model and not Path(config.model).is_file():
                print(
                    "Contextual risk model file is missing. Run voiceguard train --recipe final.",
                    file=sys.stderr,
                )
                return 2
            policy = select_policy(args.policy or (Path(config.policy) if config.policy else None))
            service_log = logging.getLogger("voiceguard.service")
            service_log.setLevel(logging.INFO)
            if not service_log.handlers:
                handler = logging.StreamHandler()
                handler.setFormatter(logging.Formatter("%(message)s"))
                service_log.addHandler(handler)
            uvicorn.run(
                create_app(config, policy),
                host=args.host,
                port=args.port,
                access_log=False,
                log_level="warning",
                ws_max_size=config.max_stream_message,
            )
            return 0
        if args.command == "run":
            from .phase3_tasks import demo

            result = demo(args.output)
        elif args.command == "bench":
            from .phase3_tasks import bench

            if not 20 <= args.calls <= 2000:
                raise ValueError("invalid benchmark count")
            result = bench(args.output, args.calls)
        else:
            policy = select_policy(getattr(args, "policy", None))
            store = Store(Path(args.db))
            try:
                if args.command == "replay":
                    comparison = replay(store, args.call_id, policy)
                    if comparison is None:
                        print("call not found", file=sys.stderr)
                        return 1
                    result = comparison
                else:
                    runtime = Runtime(ServiceConfig(), policy)
                    runtime.store = store
                    result = runtime.overview()
            finally:
                store.close()
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, ImportError, KeyError):
        print("command failed; check configuration and service availability", file=sys.stderr)
        return 2
