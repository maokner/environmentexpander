"""The same recipe contract in a local UI or headless workflow."""

import argparse
import json
from pathlib import Path

from .database import backup, inspect
from .engine import build, dump
from .recipe import recommend, starter
from .spec import Recipe


def main():
    parser = argparse.ArgumentParser(prog="expander")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Open the local recipe workbench")
    serve.add_argument(
        "--host", default="127.0.0.1", help="Bind address; use your LAN IP for network access"
    )
    serve.add_argument(
        "--allow-host",
        action="append",
        default=[],
        help="Additional trusted Host header, e.g. your LAN IP or hostname",
    )
    serve.add_argument("--backend", choices=["grok", "claude"], default="grok")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--root", type=Path, default=Path("runs/workbench"))
    imp = commands.add_parser(
        "import", help="Snapshot a SQLite prototype and create a starter recipe"
    )
    imp.add_argument("database", type=Path)
    imp.add_argument("destination", type=Path)
    imp.add_argument("--docs", type=Path)
    imp.add_argument("--tools", type=Path)
    rec = commands.add_parser("recommend", help="Recommend a recipe through Grok or Claude Code")
    rec.add_argument("--backend", choices=["grok", "claude"], default="grok")
    rec.add_argument("environment", type=Path)
    rec.add_argument("output", type=Path)
    gen = commands.add_parser("build", help="Expand an environment using a saved recipe")
    gen.add_argument("environment", type=Path)
    gen.add_argument("recipe", type=Path)
    gen.add_argument("--output", type=Path, default=Path("runs/builds"))
    gen.add_argument("--no-model", action="store_true")
    example = commands.add_parser("example", help="Create a runnable expansion example")
    from .examples import NAMES

    example.add_argument("name", choices=NAMES)
    example.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn

        from .server import create_app

        hosts = args.allow_host + ([args.host] if args.host not in {"0.0.0.0", "::"} else [])
        uvicorn.run(
            create_app(args.root, allowed_hosts=hosts, backend=args.backend),
            host=args.host,
            port=args.port,
        )
    elif args.command == "example":
        from .examples import create_example

        try:
            print(create_example(args.name, args.destination) / "recipe.json")
        except ValueError as exc:
            parser.error(str(exc))
    elif args.command == "import":
        if args.destination.exists():
            parser.error("Destination already exists; choose a new directory")
        args.destination.mkdir(parents=True)
        backup(args.database, args.destination / "seed.sqlite")
        schema = inspect(args.destination / "seed.sqlite")
        (args.destination / "docs.md").write_text(args.docs.read_text() if args.docs else "")
        dump(
            args.destination / "tools.json",
            json.loads(args.tools.read_text()) if args.tools else {},
        )
        dump(args.destination / "recipe.json", starter(schema).model_dump())
        print(args.destination / "recipe.json")
    elif args.command == "recommend":
        result = recommend(
            inspect(args.environment / "seed.sqlite"),
            (args.environment / "docs.md").read_text(),
            json.loads((args.environment / "tools.json").read_text()),
            args.environment,
            backend=args.backend,
        )
        dump(args.output, result.model_dump())
        print(args.output)
    else:
        result = build(
            args.environment,
            Recipe.model_validate_json(args.recipe.read_text()),
            args.output,
            not args.no_model,
        )
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
