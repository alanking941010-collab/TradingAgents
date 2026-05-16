#!/usr/bin/env python3
"""Build side-effect-free background launch plans for long options live-debate runs.

This helper intentionally does **not** start a process by default. It writes a
standalone shell script with safe quoting and returns the Hermes terminal kwargs
that should be used with ``background=True`` and ``notify_on_complete=True``.
"""

from __future__ import annotations

import argparse
import json
import shlex
import stat
import sys
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.options_cli_common import resolve_output_dir  # noqa: E402


def _shell_join(command: Sequence[str]) -> str:
    return " ".join(shlex.quote(str(part)) for part in command)


def _ensure_stdout_summary_json(command: Sequence[str]) -> list[str]:
    cmd = [str(part) for part in command]
    if "--stdout" not in cmd:
        cmd.extend(["--stdout", "summary-json"])
    return cmd


def _ensure_output_dir(command: Sequence[str], output_dir: Path) -> list[str]:
    cmd = [str(part) for part in command]
    if "--output-dir" not in cmd:
        cmd.extend(["--output-dir", str(output_dir)])
    return cmd


def build_background_launch_plan(
    *,
    command: Sequence[str],
    output_dir: str | Path,
    run_name: str = "options_live_graph",
    workdir: str | Path | None = None,
    env_file: str | Path | None = None,
) -> dict[str, Any]:
    """Write a standalone background-run script and return launch metadata.

    The generated script is designed for long ``graph-live-safe`` runs: it uses
    double-quoted ``date`` formatting to avoid nested quote pitfalls, tees all
    output to ``run.log``, and preserves the Python command exit code through
    ``PIPESTATUS``.
    """
    resolved_output_dir = Path(output_dir).expanduser().resolve()
    resolved_output_dir.mkdir(parents=True, exist_ok=True)
    script_path = resolved_output_dir / f"{run_name}.sh"
    run_log = resolved_output_dir / "run.log"
    cwd = Path(workdir).expanduser().resolve() if workdir is not None else Path.cwd()

    cmd = _ensure_stdout_summary_json(_ensure_output_dir(command, resolved_output_dir))
    command_line = _shell_join(cmd)
    resolved_env_file = Path(env_file).expanduser().resolve() if env_file is not None else None
    env_lines = ""
    if resolved_env_file is not None:
        env_lines = f"""if [[ -f {shlex.quote(str(resolved_env_file))} ]]; then
  set -a
  source {shlex.quote(str(resolved_env_file))}
  set +a
else
  echo "ENV_FILE_NOT_FOUND={resolved_env_file}" >&2
  exit 2
fi
"""

    script = f"""#!/usr/bin/env bash
set -euo pipefail
OUTDIR={shlex.quote(str(resolved_output_dir))}
mkdir -p "$OUTDIR"
cd {shlex.quote(str(cwd))}
{env_lines}{{
  date "+%Y-%m-%d %H:%M:%S %Z"
  echo "RUN_NAME={run_name}"
  echo "WORKDIR={cwd}"
  echo "OUTPUT_DIR=$OUTDIR"
  {command_line}
  echo "EXIT_CODE=${{PIPESTATUS[0]}}"
  date "+%Y-%m-%d %H:%M:%S %Z"
}} | tee "$OUTDIR/run.log"
"""
    script_path.write_text(script, encoding="utf-8")
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR)

    return {
        "plan_type": "options_background_launch_plan",
        "launch_mode": "background_terminal",
        "started": False,
        "run_name": run_name,
        "workdir": str(cwd),
        "output_dir": str(resolved_output_dir),
        "script_path": str(script_path),
        "run_log": str(run_log),
        "env_file": str(resolved_env_file) if resolved_env_file is not None else None,
        "command": cmd,
        "hermes_terminal_args": {
            "command": f"bash {shlex.quote(str(script_path))}",
            "background": True,
            "notify_on_complete": True,
            "workdir": str(cwd),
        },
        "discipline_note": (
            "Launch this via Hermes terminal with background=True and notify_on_complete=True; "
            "do not poll repeatedly unless Alan explicitly asks for interim progress."
        ),
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create a side-effect-free background launch plan for long TradingAgents options live-debate runs."
    )
    parser.add_argument(
        "--kind",
        choices=["single", "daily"],
        default="daily",
        help="Which options research-pack CLI to wrap when command args are provided after --.",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Background run directory; defaults to configured research_packs output directory.",
    )
    parser.add_argument("--run-name", default="options_live_graph", help="Script basename and run label.")
    parser.add_argument("--workdir", default=str(REPO_ROOT), help="Working directory for the generated script.")
    parser.add_argument(
        "--env-file",
        default=None,
        help="Optional env file to source inside the generated wrapper without printing secret values.",
    )
    parser.add_argument(
        "command_args",
        nargs=argparse.REMAINDER,
        help="Arguments after -- are passed to the selected options research-pack CLI.",
    )
    return parser


def _default_base_command(kind: str) -> list[str]:
    script = "scripts/build_option_research_pack.py" if kind == "single" else "scripts/build_options_research_pack_daily.py"
    return [".venv/bin/python", script]


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    command_args = list(args.command_args)
    if command_args and command_args[0] == "--":
        command_args = command_args[1:]
    output_dir = resolve_output_dir(args.output_dir, kind="research_packs")
    command = _default_base_command(args.kind) + command_args
    plan = build_background_launch_plan(
        command=command,
        output_dir=output_dir,
        run_name=args.run_name,
        workdir=args.workdir,
        env_file=args.env_file,
    )
    print(json.dumps(plan, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
