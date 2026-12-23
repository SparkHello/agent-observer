import argparse
import asyncio
import sys
from pathlib import Path

from .providers import Endpoint
from .records import summarize
from .runner import run_one
from .subject import check_login
from .world import cases, read_yaml


def suite_root():
    if (Path.cwd() / "scenarios").is_dir():
        return Path.cwd()
    bundled = Path(__file__).parent / "assets"
    return bundled if bundled.is_dir() else Path(__file__).resolve().parents[2]


async def run(args):
    cfg = read_yaml(args.config)
    repeats = args.repeats if args.repeats is not None else cfg.get("repeats", 3)
    limit = args.max_turns if args.max_turns is not None else cfg.get("max_turns", 15)
    retries = cfg.get("terminal_retries", 1)
    if min(repeats, limit, retries) < 1:
        raise ValueError("repeats, max_turns and terminal_retries must be positive")
    selected = cases(args.suite, args.scenario, args.condition)
    terminal, judge = Endpoint(**cfg["terminal"]), Endpoint(**cfg["judge"])
    if not args.mock_subject:
        await check_login()
    failures = 0
    for case in selected:
        for repeat in range(1, repeats + 1):
            status = await run_one(case, repeat, args.mock_subject, terminal, judge, args.output, limit, retries)
            failures += status not in {"completed", "max_turns"}
    summarize(args.output)
    print(f"{args.output.resolve()}  runs={len(selected) * repeats}  failed={failures}")
    return int(bool(failures))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agent-observer")
    sub = parser.add_subparsers(dest="action", required=True)
    run_cmd = sub.add_parser("run")
    run_cmd.add_argument("--scenario", default="all", help="scenario id, or all (default)")
    run_cmd.add_argument("--condition", help="run only the named condition")
    run_cmd.add_argument("--mock-subject", action="store_true", help="use terminal endpoint as subject")
    run_cmd.add_argument("--repeats", type=int, help="runs per condition and question (default 3)")
    run_cmd.add_argument("--max-turns", type=int, help="maximum assistant turns per run (default 15)")
    run_cmd.add_argument("--suite", type=Path, default=suite_root())
    run_cmd.add_argument("--config", type=Path, default=Path("config.yaml"))
    for p in (run_cmd, sub.add_parser("summarize")):
        p.add_argument("--output", type=Path, default=Path("runs"))
    args = parser.parse_args(argv)
    try:
        if args.action == "summarize":
            summarize(args.output)
            return 0
        return asyncio.run(run(args))
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
