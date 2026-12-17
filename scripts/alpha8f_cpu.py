"""Run the fixed equity study with the local AlphaLab CPU dispatcher and a read-only input mount."""

import datetime as dt
import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import time
from pathlib import Path


def load(p):
    return json.loads(p.read_bytes())


def dump(p, obj):
    with p.open("x", encoding="utf8") as handle:
        json.dump(obj, handle, ensure_ascii=False, indent=2, allow_nan=False)


def inside():
    from alpha_lab.adapter_loader import resolve_adapter
    from alpha_lab.config import load_config
    from alpha_lab.dispatcher import Dispatcher
    from alpha_lab.experiment_db import ExperimentDB
    from alpha_lab.local_cpu import LocalCPUManager

    root = Path("/work")
    os.chdir(root)
    if Path("/mnt/e").exists() or Path("/relay/model.sock").exists() or os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("offline sandbox required")
    frozen = load(Path("/input/frozen.json"))
    task = frozen["design"]
    assert frozen["input_digest"] == hashlib.sha256(Path("/input/observations.json").read_bytes()).hexdigest()
    adapter = resolve_adapter("/work")
    config = load_config("/work/task.json")
    db = ExperimentDB("/work/experiments.db")
    name = "ashare_delayed_return_8f"
    p = root / "experiments" / name
    p.mkdir(parents=True)
    shutil.copyfile("/job.py", p / "run_experiment.py")
    shutil.copyfile("/job.py", p / "strategy.py")
    code = hashlib.sha256(Path("/job.py").read_bytes()).hexdigest()
    meta = {
        "model_type": "ridge",
        "resource": "cpu",
        "spec": task,
        "code_sha256": code,
        "input_digest": frozen["input_digest"],
    }
    eid = db.create(
        name, "Time-ordered Tushare A-share open-to-close forecast", task["hypothesis"], json.dumps(meta)
    )
    db.update_status(eid, "checked")
    events = []
    cpu = LocalCPUManager(max_parallel=1, time_limit_seconds=40, python_executable=sys.executable)
    try:
        dispatch = Dispatcher(
            provider=None,
            config=config,
            workspace=str(root),
            db=db,
            executor=None,
            event_callback=lambda e: events.append(str(e)[:240]),
            worker_count=1,
            cpu_executor=cpu,
            adapter=adapter,
            supervisor=None,
        )
        dispatch._submit_checked()
        deadline = time.monotonic() + 32
        while db.get(eid).status in ("queued", "running") and time.monotonic() < deadline:
            time.sleep(0.35)
            dispatch._poll_slurm()
        row = db.get(eid)
        print("cpu", row.status, row.slurm_job_id, str(row.error)[:180], flush=True)
        if row.status != "finished" or row.error or not row.slurm_job_id.startswith("cpu-"):
            raise RuntimeError("unverified AlphaLab worker result")
    finally:
        cpu.cleanup_all()
    for fn in ("metrics.json", "predictions.json"):
        shutil.copyfile(p / "results" / fn, root / fn)
    sys.path.insert(0, "/review")
    from tradingagents.local_research.critic import audit

    metrics = load(root / "metrics.json")
    pred = load(root / "predictions.json")
    review = audit(load(Path("/input/observations.json")), metrics, pred)
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds")
    note = (
        "生益科技｜固定实验复盘\n\n"
        + task["hypothesis"]
        + "\n\n"
        + task["falsifier"]
        + "\n\n"
        + json.dumps(review, ensure_ascii=False, indent=2)
        + "\n\n单一证券小样本。模型参数只用训练集；复核器用不同公式重算。仅供机制检验。"
    )
    (p / "debrief.md").write_text(note, encoding="utf8")
    db.set_results(eid, json.dumps(metrics))
    db.update_status(eid, "analyzed", debrief_path=str(p / "debrief.md"))
    row = db.get(eid)
    if (
        row.status != "analyzed"
        or json.loads(row.results_json) != metrics
        or db.leaderboard("rmse", 10)[0].id != eid
    ):
        raise RuntimeError("readback failed")
    dump(
        root / "evidence.json",
        dict(
            cpu_job=row.slurm_job_id,
            status=row.status,
            experiment=eid,
            review=review,
            reviewed_at=now,
            code_digest=code,
            events=events,
        ),
    )
    print("READBACK", now, review, flush=True)


def outside():
    base = Path.home() / "finance-labs"
    src = Path(__file__).resolve()
    export = Path(sys.argv[1]).resolve()
    inputs = export / "input"
    out = export / "result"
    if out.exists() or not inputs.is_dir():
        raise ValueError("new external directory with input required")
    if set(q.name for q in inputs.iterdir()) != {"observations.json", "frozen.json"} or any(
        q.is_symlink() or not q.is_file() for q in inputs.iterdir()
    ):
        raise ValueError("only market snapshot and design allowed")
    sys.argv = ["deploy.py", "noop"]
    b = runpy.run_path(str(base / "deploy.py"))
    if any(b["active"](n) for n in ("alan-alpha-cpu", "alan-alpha-gateway")):
        raise RuntimeError("other run active")
    root = base / "runs" / dt.datetime.now().strftime("ashare_8f_%Y%m%d_%H%M%S")
    root.mkdir(mode=0o700)
    print("workspace", root, flush=True)
    cfg = load(base / "cpu.json")
    cfg.update(
        description="Daily 600183.SH bars from a read-only local market snapshot",
        target=load(inputs / "frozen.json")["design"]["hypothesis"],
        data_path="/input/observations.json",
    )
    dump(root / "task.json", cfg)
    adapter = root / "adapter"
    adapter.mkdir()
    source = base / "runs/fx_20261216_195801/adapter"
    manifest = load(source / "manifest.json")
    manifest.update(
        domain_description=cfg["description"],
        phase2_framework_description="Delayed A-share decision dates with purged training labels and independent verification",
    )
    manifest["metric"]["secondary_metrics"] = ["mae", "baseline_rmse", "mean_baseline_rmse"]
    dump(adapter / "manifest.json", manifest)
    for file in source.glob("*.md"):
        (adapter / file.name).write_text(
            cfg["target"] + "\nFixed CPU experiment; no agent-generated code or external calls.\n"
        )
    code = src.parent.parent / "tradingagents" / "local_research"
    env = b["box"](None, "check")
    env += [
        "--ro-bind",
        str(inputs),
        "/input",
        "--ro-bind",
        str(src),
        "/start.py",
        "--ro-bind",
        str(src.with_name("alpha8f_worker.py")),
        "/job.py",
        "--ro-bind",
        str(code),
        "/review/tradingagents/local_research",
        "--bind",
        str(root),
        "/work",
        b["PY"],
        "-B",
        "/start.py",
        "--inside",
    ]
    subprocess.run(
        [
            "systemd-run",
            "--user",
            "--quiet",
            "--collect",
            "--wait",
            "--pipe",
            "-p",
            "MemoryMax=4G",
            "-p",
            "CPUQuota=250%",
            "-p",
            "TasksMax=128",
            "-p",
            "RuntimeMaxSec=47",
            *env,
        ],
        check=True,
        timeout=50,
    )
    assert load(root / "evidence.json")["status"] == "analyzed"
    out.mkdir()
    shutil.copyfile(inputs / "observations.json", out / "observations.json")
    shutil.copyfile(root / "experiments/ashare_delayed_return_8f/debrief.md", out / "debrief.md")
    for name in ["metrics.json", "predictions.json", "evidence.json"]:
        shutil.copyfile(root / name, out / name)
    dump(
        out / "origin.json",
        dict(
            workspace=str(root),
            worker="official Dispatcher + LocalCPUManager",
            review="analytical verification; no LLM",
        ),
    )
    print("verified export", out, flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--inside"]:
        inside()
    else:
        outside()
