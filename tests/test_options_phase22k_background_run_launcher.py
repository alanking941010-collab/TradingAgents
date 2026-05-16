"""Phase 22K background-run launcher discipline tests."""

from __future__ import annotations

import json
import shlex
from pathlib import Path


def test_background_launcher_writes_standalone_safe_script(tmp_path: Path):
    from scripts.options_background_launcher import build_background_launch_plan

    plan = build_background_launch_plan(
        command=[
            ".venv/bin/python",
            "scripts/build_options_research_pack_daily.py",
            "--symbol",
            "CU",
            "--with-agent-debate",
            "--agent-debate-mode",
            "graph-live-safe",
            "--agent-debate-timeout-seconds",
            "1800",
            "--agent-finalization-grace-seconds",
            "900",
        ],
        output_dir=tmp_path / "cu_live_graph",
        run_name="cu_live_graph",
    )

    script_path = Path(plan["script_path"])
    script = script_path.read_text(encoding="utf-8")

    assert plan["launch_mode"] == "background_terminal"
    assert plan["hermes_terminal_args"] == {
        "command": f"bash {shlex.quote(str(script_path))}",
        "background": True,
        "notify_on_complete": True,
        "workdir": str(Path.cwd()),
    }
    assert plan["run_log"].endswith("run.log")
    assert "date \"+%Y-%m-%d %H:%M:%S %Z\"" in script
    assert "date '+%Y-%m-%d %H:%M:%S %Z'" not in script
    assert "tee \"$OUTDIR/run.log\"" in script
    assert "EXIT_CODE=${PIPESTATUS[0]}" in script
    assert "--stdout summary-json" in script
    assert "--output-dir" in script
    assert str(tmp_path / "cu_live_graph") in script


def test_background_launcher_wraps_single_symbol_live_debate_command(tmp_path: Path):
    from scripts.options_background_launcher import build_background_launch_plan

    plan = build_background_launch_plan(
        command=[
            ".venv/bin/python",
            "scripts/build_option_research_pack.py",
            "CU",
            "--with-agent-debate",
            "--agent-llm-provider",
            "kimi-coding",
        ],
        output_dir=tmp_path / "single_bg",
        run_name="single_bg",
    )

    script = Path(plan["script_path"]).read_text(encoding="utf-8")
    assert "scripts/build_option_research_pack.py" in script
    assert "CU" in script
    assert "--with-agent-debate" in script
    assert "--agent-llm-provider kimi-coding" in script
    assert "--stdout summary-json" in script
    assert "--output-dir" in script


def test_background_launcher_can_source_env_file_without_printing_secrets(tmp_path: Path):
    from scripts.options_background_launcher import build_background_launch_plan

    env_file = tmp_path / ".env"
    env_file.write_text("KIMI_API_KEY=sk-secret-should-not-appear\n", encoding="utf-8")

    plan = build_background_launch_plan(
        command=[
            ".venv/bin/python",
            "scripts/build_options_research_pack_daily.py",
            "--symbol",
            "CU",
            "--with-agent-debate",
            "--agent-llm-provider",
            "kimi-coding",
        ],
        output_dir=tmp_path / "env_bg",
        run_name="env_bg",
        env_file=env_file,
    )

    script = Path(plan["script_path"]).read_text(encoding="utf-8")
    serialized_plan = json.dumps(plan, ensure_ascii=False)
    assert "set -a" in script
    assert f"source {shlex.quote(str(env_file))}" in script
    assert "set +a" in script
    assert plan["env_file"] == str(env_file)
    assert "sk-secret-should-not-appear" not in script
    assert "sk-secret-should-not-appear" not in serialized_plan


def test_background_launcher_cli_prints_json_plan_without_starting_process(tmp_path: Path):
    from scripts.options_cli_common import run_subprocess_checked

    result = run_subprocess_checked(
        [
            "python",
            "scripts/options_background_launcher.py",
            "--kind",
            "daily",
            "--output-dir",
            str(tmp_path / "daily_bg"),
            "--run-name",
            "daily_bg",
            "--",
            "--symbol",
            "CU",
            "--with-agent-debate",
        ],
        timeout=30,
    )

    plan = json.loads(result.stdout)
    assert plan["started"] is False
    assert plan["launch_mode"] == "background_terminal"
    assert Path(plan["script_path"]).exists()
    assert plan["hermes_terminal_args"]["background"] is True
    assert plan["hermes_terminal_args"]["notify_on_complete"] is True
    assert "--with-agent-debate" in Path(plan["script_path"]).read_text(encoding="utf-8")
