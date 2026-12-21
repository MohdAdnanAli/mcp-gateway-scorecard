"""Run mcp-attest against each configured gateway and save the raw result."""
import argparse, json, shutil, subprocess, sys, tomllib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def attest_version() -> str:
    try:
        import importlib.metadata as m
        return m.version("mcp-attest")
    except Exception:
        return "unknown"

def run_one(g: dict, dry: bool, timeout: int) -> dict:
    rec = {"gateway": g["name"], "version": g.get("version", ""), "attest": attest_version(),
           "at": datetime.now(timezone.utc).isoformat(), "dry_run": dry}
    exe = shutil.which("attest")
    if not exe:
        return {**rec, "status": "error", "error": "attest not installed (pip install -r requirements.txt)"}
    cmd = [exe, "test", "--policy", str(ROOT / g["policy"]), "--url", g["url"], "--json", "--timeout", str(timeout)]
    if dry:
        cmd.append("--dry-run")
    rec["command"] = " ".join(cmd)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout * 20)
    except subprocess.TimeoutExpired:
        return {**rec, "status": "error", "error": "timed out"}
    rec["exit_code"] = p.returncode
    try:
        rec["output"] = json.loads(p.stdout)
    except json.JSONDecodeError:
        rec["raw_stdout"] = p.stdout[-4000:]
    if p.stderr.strip():
        rec["stderr"] = p.stderr[-2000:]
    rec["status"] = "ok" if p.returncode == 0 else "findings-or-error"
    return rec

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only")
    ap.add_argument("--timeout", type=int, default=20)
    a = ap.parse_args()
    gws = tomllib.loads((ROOT / "gateways.toml").read_text())["gateway"]
    if a.list:
        for g in gws:
            print(f'{g["name"]:24} {g["status"]}')
        return 0
    ran = 0
    for g in gws:
        if a.only and g["name"] != a.only:
            continue
        if g["status"] != "ready":
            print(f'skip {g["name"]} ({g["status"]})')
            continue
        rec = run_one(g, a.dry_run, a.timeout)
        out = ROOT / "results" / g["name"]
        out.mkdir(parents=True, exist_ok=True)
        f = out / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ("-dry" if a.dry_run else "") + ".json")
        f.write_text(json.dumps(rec, indent=2))
        print(f'{g["name"]}: {rec["status"]} -> {f.relative_to(ROOT)}')
        ran += 1
    print(f"{ran} gateway(s) run")
    return 0

if __name__ == "__main__":
    sys.exit(main())
