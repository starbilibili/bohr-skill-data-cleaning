"""Replay a synthetic case in a disposable workspace."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from common import *


def step(name, w, *args, code=0):
    cmd = [
        sys.executable,
        "-B",
        str(ROOT / "scripts" / (name + ".py")),
        "--work",
        str(w),
        *map(str, args),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=90)
    require(r.returncode == code, f"{name} {r.returncode} {r.stdout[:350]} {r.stderr[-350:]}")
    return r.stdout


def demo(base, stdlib=False, source=None, stop=6):
    w = base / "work"
    o = base / "output"
    i = source or ROOT / "examples/minimal_case"
    case = i / "case.json"
    d = load(ROOT / "examples/minimal_case_replay.json")
    step(
        "data_inventory",
        w,
        "--input",
        i,
        "--case",
        case,
        "--task",
        i / "task.md",
        "--output",
        o,
        *(["--stdlib-only"] if stdlib else []),
    )
    for k in ("cleaning_plan", "reconciliation_payload"):
        write(w / (k + ".json"), d[k])
    write(w / "draft.md", d["draft"])
    if stop >= 2:
        step("cleaning_rule_validator", w, "--plan", w / "cleaning_plan.json")
    if stop >= 3:
        step("cleaning_executor", w, "--output", o)
        step("cleaning_executor", w, "--rollback-verify")
    if stop >= 4:
        step("quality_reconciler", w, "--payload", w / "reconciliation_payload.json")
    if stop >= 5:
        step(
            "contract_compiler",
            w,
            "--case",
            case,
            "--output",
            o,
            "--draft-report",
            w / "draft.md",
            "--append-missing-claims",
        )
    if stop >= 6:
        step("consistency_auditor", w, "--case", case, "--output", o)
    return w, o


def fingerprint(o):
    return signature(
        {
            str(p.relative_to(o)): hashfile(p)
            for p in sorted(o.rglob("*"))
            if p.is_file() and p.name != "tool_trace.json"
        }
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stdlib-only", action="store_true")
    parser.add_argument("--keep-out", "--dest", dest="keep_out", type=Path)
    args = parser.parse_args()

    def report(w, o):
        return dict(
            status=load(o / "result.json")["status"],
            summary=load(w / "reconciled_metrics.json")["summary"],
            fingerprint=fingerprint(o),
            rollback=load(w / "rollback_verification.json")["passed"],
        )

    if args.keep_out:
        base = args.keep_out.resolve()
        base.mkdir(parents=True, exist_ok=True)
        w, o = demo(base, args.stdlib_only)
        print(
            encode_pretty(
                dict(
                    **report(w, o),
                    kept_dir=str(base),
                    artifacts=[
                        str(o / name)
                        for name in (
                            "result.json",
                            "cleaned_data.csv",
                            "cleaning_audit_log.csv",
                            "quality_report.md",
                            "tool_trace.json",
                            "final_reply_brief.md",
                        )
                    ],
                )
            )
        )
    else:
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            w, o = demo(Path(tmp), args.stdlib_only)
            print(encode_pretty(report(w, o)))


if __name__ == "__main__":
    main()
