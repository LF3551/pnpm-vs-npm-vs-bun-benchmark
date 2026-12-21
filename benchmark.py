#!/usr/bin/env python3
"""
Reproducible JavaScript package manager benchmark:
  npm 12 vs pnpm 12 vs Bun 1.5 vs Yarn 4 (node-modules linker)

Scenarios (4 runs each, median of last 3, separate process under /usr/bin/time):
  1. cold_unfrozen : empty cache/store, no lockfile
  2. ci_frozen     : empty cache/store, committed lockfile (--frozen-lockfile / npm ci / --immutable)
  3. warm_clean    : populated cache/store, rm -rf node_modules, committed lockfile
  4. warm_noop     : populated cache/store, existing node_modules + lockfile

Also measures:
  - Peak RSS (MB) from /usr/bin/time -l (macOS) or /usr/bin/time -v (Linux)
  - Physical disk blocks via `du -sk` for 1 workspace copy vs 3 identical workspace copies + shared store
  - Exact dependency resolution parity across all 13 pinned packages + phantom dependency isolation check
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((REPO_ROOT / "config.json").read_text(encoding="utf-8"))
VERIFY_MJS = REPO_ROOT / "fixtures" / "verify.mjs"


def write_workspace(dest: Path, manager: str) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    deps = CONFIG["fixture_dependencies"]

    root_pkg = {
        "name": "pm-bench-monorepo",
        "private": True,
        "workspaces": ["packages/*", "apps/*"],
        "devDependencies": deps["root_dev"],
    }
    (dest / "package.json").write_text(json.dumps(root_pkg, indent=2) + "\n", encoding="utf-8")

    if manager == "pnpm":
        (dest / "pnpm-workspace.yaml").write_text(
            'packages:\n  - "packages/*"\n  - "apps/*"\n', encoding="utf-8"
        )
    elif manager == "yarn":
        (dest / ".yarnrc.yml").write_text(
            "nodeLinker: node-modules\nenableTelemetry: false\n", encoding="utf-8"
        )

    for rel in ("packages/shared", "apps/api", "apps/web"):
        sub = dest / rel
        sub.mkdir(parents=True, exist_ok=True)
        sub_pkg = {
            "name": f"@bench/{Path(rel).name}",
            "version": "1.0.0",
            "private": True,
            "dependencies": deps[rel],
        }
        (sub / "package.json").write_text(json.dumps(sub_pkg, indent=2) + "\n", encoding="utf-8")


def parse_peak_rss_mb(stderr_text: str) -> float:
    if platform.system() == "Darwin":
        m = re.search(r"(\d+)\s+maximum resident set size", stderr_text)
        if m:
            return round(int(m.group(1)) / (1024 * 1024), 1)
    else:
        m = re.search(r"Maximum resident set size \(kbytes\):\s*(\d+)", stderr_text)
        if m:
            return round(int(m.group(1)) / 1024.0, 1)
    return 0.0


def run_timed(cmd: list[str], cwd: Path, env: dict[str, str]) -> tuple[float, float]:
    time_bin = "/usr/bin/time"
    time_flag = "-l" if platform.system() == "Darwin" else "-v"
    full_cmd = [time_bin, time_flag, *cmd] if Path(time_bin).exists() else cmd

    t0 = time.perf_counter()
    proc = subprocess.run(
        full_cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    elapsed = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command {' '.join(cmd)} failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    rss_mb = parse_peak_rss_mb(proc.stderr)
    return elapsed, rss_mb


def du_mb(paths: list[Path]) -> float:
    existing = [str(p) for p in paths if p.exists()]
    if not existing:
        return 0.0
    out = subprocess.check_output(["du", "-sk", *existing], text=True)
    # Wait: passing multiple directories to a single `du -sk dir1 dir2` deduplicates hardlinks across arguments!
    total_kb = sum(int(line.split()[0]) for line in out.strip().splitlines() if line.strip())
    return round(total_kb / 1024.0, 1)


def remove_node_modules(ws: Path) -> None:
    for nm in [
        ws / "node_modules",
        ws / "packages/shared/node_modules",
        ws / "apps/api/node_modules",
        ws / "apps/web/node_modules",
    ]:
        if nm.exists():
            shutil.rmtree(nm)


def make_env(base_env: dict[str, str], cache_root: Path) -> dict[str, str]:
    env = dict(base_env)
    env.update(
        {
            "CI": "true",
            "DO_NOT_TRACK": "1",
            "NO_UPDATE_NOTIFIER": "1",
            "NPM_CONFIG_CACHE": str(cache_root / "npm-cache"),
            "NPM_CONFIG_AUDIT": "false",
            "NPM_CONFIG_FUND": "false",
            "NPM_CONFIG_UPDATE_NOTIFIER": "false",
            "PNPM_HOME": str(cache_root / "pnpm-home"),
            "npm_config_store_dir": str(cache_root / "pnpm-store"),
            "XDG_CACHE_HOME": str(cache_root / "xdg-cache"),
            "XDG_DATA_HOME": str(cache_root / "xdg-data"),
            "XDG_STATE_HOME": str(cache_root / "xdg-state"),
            "BUN_INSTALL_CACHE_DIR": str(cache_root / "bun-cache"),
            "YARN_GLOBAL_FOLDER": str(cache_root / "yarn-global"),
            "YARN_ENABLE_GLOBAL_CACHE": "true",
            "YARN_ENABLE_TELEMETRY": "0",
        }
    )
    return env


COMMANDS = {
    "npm": {
        "lockfile": "package-lock.json",
        "cold_unfrozen": ["npm", "install", "--no-audit", "--no-fund"],
        "ci_frozen": ["npm", "ci", "--no-audit", "--no-fund"],
        "warm_clean": ["npm", "ci", "--no-audit", "--no-fund"],
        "warm_noop": ["npm", "install", "--no-audit", "--no-fund"],
    },
    "pnpm": {
        "lockfile": "pnpm-lock.yaml",
        "cold_unfrozen": ["pnpm", "install"],
        "ci_frozen": ["pnpm", "install", "--frozen-lockfile"],
        "warm_clean": ["pnpm", "install", "--frozen-lockfile"],
        "warm_noop": ["pnpm", "install", "--frozen-lockfile"],
    },
    "bun": {
        "lockfile": "bun.lock",
        "cold_unfrozen": ["bun", "install"],
        "ci_frozen": ["bun", "install", "--frozen-lockfile"],
        "warm_clean": ["bun", "install", "--frozen-lockfile"],
        "warm_noop": ["bun", "install", "--frozen-lockfile"],
    },
    "yarn": {
        "lockfile": "yarn.lock",
        "cold_unfrozen": ["yarn", "install", "--no-immutable"],
        "ci_frozen": ["yarn", "install", "--immutable"],
        "warm_clean": ["yarn", "install", "--immutable"],
        "warm_noop": ["yarn", "install", "--immutable"],
    },
}


def benchmark_manager(manager: str, runs: int, median_n: int, base_env: dict[str, str]) -> dict:
    spec = COMMANDS[manager]
    ver = subprocess.check_output([manager, "--version"], env=base_env, text=True).strip().splitlines()[0]
    print(f"\n=== Benchmarking {manager} ({ver}) ===", flush=True)

    results: dict = {"version": ver, "scenarios": {}}

    with tempfile.TemporaryDirectory(prefix=f"pm_bench_{manager}_") as tmp:
        tmp_path = Path(tmp)
        saved_lock = tmp_path / "saved_lock"

        # 1. Cold unfrozen (empty cache + no lockfile)
        times, rsses = [], []
        verify_info = None
        for i in range(runs):
            run_dir = tmp_path / f"cold_{i}"
            ws = run_dir / "ws"
            cache = run_dir / "cache"
            write_workspace(ws, manager)
            env = make_env(base_env, cache)
            dt, rss = run_timed(spec["cold_unfrozen"], ws, env)
            times.append(dt)
            rsses.append(rss)
            print(f"  cold_unfrozen run {i+1}/{runs}: {dt:.3f}s ({rss:.1f} MB RSS)", flush=True)
            if i == 0:
                shutil.copy2(ws / spec["lockfile"], saved_lock)
                out = subprocess.check_output(["node", str(VERIFY_MJS), str(ws)], text=True)
                verify_info = json.loads(out)
            shutil.rmtree(run_dir)

        results["verification"] = verify_info
        results["scenarios"]["cold_unfrozen"] = {
            "runs_s": [round(x, 3) for x in times],
            "median_s": round(statistics.median(times[-median_n:]), 3),
            "median_rss_mb": round(statistics.median(rsses[-median_n:]), 1),
        }

        # 2. CI frozen (empty cache + committed lockfile)
        times, rsses = [], []
        for i in range(runs):
            run_dir = tmp_path / f"ci_{i}"
            ws = run_dir / "ws"
            cache = run_dir / "cache"
            write_workspace(ws, manager)
            shutil.copy2(saved_lock, ws / spec["lockfile"])
            env = make_env(base_env, cache)
            dt, rss = run_timed(spec["ci_frozen"], ws, env)
            times.append(dt)
            rsses.append(rss)
            print(f"  ci_frozen     run {i+1}/{runs}: {dt:.3f}s ({rss:.1f} MB RSS)", flush=True)
            shutil.rmtree(run_dir)

        results["scenarios"]["ci_frozen"] = {
            "runs_s": [round(x, 3) for x in times],
            "median_s": round(statistics.median(times[-median_n:]), 3),
            "median_rss_mb": round(statistics.median(rsses[-median_n:]), 1),
        }

        # 3. Warm cache + clean node_modules, and 4. Warm no-op, plus 1-project vs 3-project disk footprint
        shared_cache = tmp_path / "warm_cache"
        warm_ws = tmp_path / "warm_ws"
        write_workspace(warm_ws, manager)
        shutil.copy2(saved_lock, warm_ws / spec["lockfile"])
        warm_env = make_env(base_env, shared_cache)
        # Prime cache
        run_timed(spec["ci_frozen"], warm_ws, warm_env)

        times_wc, rsses_wc = [], []
        for i in range(runs):
            remove_node_modules(warm_ws)
            dt, rss = run_timed(spec["warm_clean"], warm_ws, warm_env)
            times_wc.append(dt)
            rsses_wc.append(rss)
            print(f"  warm_clean    run {i+1}/{runs}: {dt:.3f}s ({rss:.1f} MB RSS)", flush=True)

        results["scenarios"]["warm_clean"] = {
            "runs_s": [round(x, 3) for x in times_wc],
            "median_s": round(statistics.median(times_wc[-median_n:]), 3),
            "median_rss_mb": round(statistics.median(rsses_wc[-median_n:]), 1),
        }

        times_no, rsses_no = [], []
        for i in range(runs):
            dt, rss = run_timed(spec["warm_noop"], warm_ws, warm_env)
            times_no.append(dt)
            rsses_no.append(rss)
            print(f"  warm_noop     run {i+1}/{runs}: {dt:.3f}s ({rss:.1f} MB RSS)", flush=True)

        results["scenarios"]["warm_noop"] = {
            "runs_s": [round(x, 3) for x in times_no],
            "median_s": round(statistics.median(times_no[-median_n:]), 3),
            "median_rss_mb": round(statistics.median(rsses_no[-median_n:]), 1),
        }

        # Disk footprint: 1 workspace node_modules alone vs 3 identical workspaces (hardlink-deduped via single du -sk)
        one_nm_mb = du_mb([warm_ws])
        ws2 = tmp_path / "warm_ws_2"
        ws3 = tmp_path / "warm_ws_3"
        for extra_ws in (ws2, ws3):
            write_workspace(extra_ws, manager)
            shutil.copy2(saved_lock, extra_ws / spec["lockfile"])
            run_timed(spec["warm_clean"], extra_ws, warm_env)

        three_workspaces_only_mb = du_mb([warm_ws, ws2, ws3])
        three_plus_cache_mb = du_mb([warm_ws, ws2, ws3, shared_cache])
        results["disk_mb"] = {
            "single_workspace_node_modules": one_nm_mb,
            "three_workspaces_deduped_inodes": three_workspaces_only_mb,
            "three_workspaces_plus_cache": three_plus_cache_mb,
        }
        print(
            f"  disk: 1 ws={one_nm_mb} MB | 3 ws (inode-deduped)={three_workspaces_only_mb} MB | 3 ws+cache={three_plus_cache_mb} MB",
            flush=True,
        )

    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--managers", default="npm,pnpm,bun,yarn")
    parser.add_argument("--runs", type=int, default=CONFIG["runs_per_scenario"])
    parser.add_argument("--median-last", type=int, default=CONFIG["median_last_n"])
    args = parser.parse_args()

    managers = [m.strip() for m in args.managers.split(",") if m.strip()]
    base_env = dict(os.environ)

    summary = {"managers": {}}
    for m in managers:
        summary["managers"][m] = benchmark_manager(m, args.runs, args.median_last, base_env)

    # Verify identical direct dependency versions across all managers
    first_mgr = managers[0]
    baseline_versions = summary["managers"][first_mgr]["verification"]["resolved"]
    parity_ok = True
    for m in managers[1:]:
        cur = summary["managers"][m]["verification"]["resolved"]
        if cur != baseline_versions:
            parity_ok = False
            print(f"WARNING: version mismatch for {m}: {cur} != {baseline_versions}", file=sys.stderr)
    summary["direct_dependency_parity"] = parity_ok

    out_dir = REPO_ROOT / "results"
    out_dir.mkdir(exist_ok=True)
    out_file = out_dir / "summary.json"
    out_file.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"\nSaved summary to {out_file} (direct_dependency_parity={parity_ok})")


if __name__ == "__main__":
    main()
