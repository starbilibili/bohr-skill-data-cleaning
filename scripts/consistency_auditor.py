from contract_compiler import *


def audit(a, w):
    o = a.output
    gates = {}
    issues = []

    def gate(n, fn):
        try:
            fn()
            gates[str(n)] = True
        except Exception as e:
            gates[str(n)] = False
            issues.append(f"G{n} {str(e)[:230]}")

    try:
        c = load(w / "candidate.json")
        require(obj(c.get("result")), "candidate")
    except Exception:
        try:
            r = load(o / "result.json")
        except Exception:
            r = {}
        c = dict(result=r, schema={}, advisory_issues=[])

    def stage(tool):
        return next(r for r in reversed(readlines(w / "tool_trace.jsonl")) if r["tool"] == tool)

    def g1():
        m = verify(w)
        inv = load(w / "data_inventory.json")
        require(inv["manifest_sha256"] == signature(m) and inv["assets"] == m["assets"], "manifest")
        require(
            hashfile(a.case) == inv["case_sha256"] and load(a.case)["case_id"] == inv["case_id"],
            "case drift",
        )
        require(stage("data_inventory")["inventory_sha256"] == signature(inv), "inventory")
        require(
            stage("cleaning_execute")["exec_sha256"] == signature(load(w / "rollback_manifest.json")),
            "execution",
        )
        require(
            stage("quality_reconcile")["reconcile_sha256"]
            == signature(load(w / "reconciled_metrics.json")),
            "reconciliation",
        )
        require(stage("contract_compile")["candidate_sha256"] == signature(c), "candidate")

    def g2():
        p, l = locked(w)
        require(
            stage("cleaning_rule_validate")["cleaning_plan_sha256"]
            == l["cleaning_plan_sha256"]
            == stage("cleaning_execute")["cleaning_plan_sha256"]
            == load(w / "reconciled_metrics.json")["cleaning_plan_sha256"],
            "lock mismatch",
        )
        for r in readlines(w / "_audit/row_changes.jsonl"):
            if r["obs_flag"] in ("NOT_DETECTED", "BELOW_LOD", "MISSING_SENTINEL", "INVALID_RAW_VALUE"):
                require(r["cleaned_value"] == "", "imputation")

    def g3():
        schema = discover_output_contract(load(a.case))
        errors = validate_against_contract(c["result"], schema, [])
        require(not errors, str(errors))
        require(c["result"].get("case_id") == load(a.case)["case_id"] != None, "case_id")

    def g4():
        m = recount(w, o)
        p = load(w / "verified_payload.json")
        q = stage("quality_reconcile")
        require(p == load(q["payload_path"]) and signature(p) == q["payload_sha256"], "payload drift")
        verify_payload(w, p, m)
        require(
            m == load(w / "reconciled_metrics.json")
            and snippet(m, p) == (w / "verified_quality_snippet.md").read_text(),
            "metrics",
        )
        path = Path(c["draft_path"])
        require(
            c["draft"] == (path.read_text(encoding="utf-8-sig") if path.exists() else ""), "draft drift"
        )
        verify_numbers(c["draft"], m["summary"])
        expected = compose(w, load(a.case), m, p, c["draft"], c["append"], c["projection"])
        require(all(c[k] == v for k, v in expected.items()), "compiled drift")
        require((o / "quality_report.md").read_text() == expected["report"], "report drift")
        r = load(o / "result.json")
        require(r in (c["result"], downgrade(c["result"], c["schema"], [])), "result drift")
        for k in set(c["projection"]) & set(c["facts"]):
            require(r[k] == c["facts"][k], "protected field " + k)

    def g5():
        for path, data in exports(w).items():
            require((o / path).read_bytes() == data, path)

    def g6():
        report = (o / "quality_report.md").read_text()
        require(report == c["report"], "report changed")
        for claim in load(w / "verified_payload.json")["claims"]:
            require(claim_line(claim) in report.splitlines(), "missing " + claim["id"])
        require(all(len(ANCHOR.findall(l)) <= 12 for l in report.splitlines()), "anchor overflow")

    def g7():
        logged = readlines(w / "tool_trace.jsonl")
        exported = load(o / "tool_trace.json")
        require(exported and logged[: len(exported)] == exported, "trace prefix")
        require(
            all(
                r["tool"]
                in ("dataset_inspect", "tool_runner", "consistency_audit", "cleaning_rollback_verify")
                for r in logged[len(exported) :]
            ),
            "recompile required",
        )
        for r in logged:
            body = {
                k: v for k, v in r.items() if k not in ("timestamp", "replay_cmd", "sha256", "tool")
            }
            require(r["replay_cmd"] and r["sha256"] == signature(body), "trace hash")
        require(
            {
                "data_inventory",
                "cleaning_rule_validate",
                "cleaning_execute",
                "quality_reconcile",
                "contract_compile",
                "cleaning_rollback_verify",
            }
            <= {r["tool"] for r in exported},
            "incomplete trace",
        )
        require(
            stage("cleaning_rollback_verify")["passed"]
            and load(w / "rollback_verification.json")["passed"],
            "rollback",
        )

    def g8():
        b = (o / "final_reply_brief.md").read_text()
        require(b.strip() and len(b) <= 2500 and b == c["brief"], "brief invalid")
        require(c["facts"]["uncertainty"], "boundary absent")
        bad = load(w / "data_inventory.json")["blocking_issues"]
        require(not bad, str(bad))
        require(not c["result"].get("blocking_issues"), "result contains blocking issues")
        require(
            not any(x["flag"] == "UNKNOWN_UNIT" for x in c["facts"]["unresolved_exceptions"]),
            "unknown units",
        )

    for n, fn in enumerate((g1, g2, g3, g4, g5, g6, g7, g8), 1):
        gate(n, fn)
    result = downgrade(c["result"], c["schema"], issues) if issues else c["result"]
    if issues:
        # Keep the verified working copies available when a published CSV drifted.
        try:
            roll = load(w / "rollback_manifest.json")
            if all(hashfile(w / k) == h for k, h in roll["files"].items()):
                for path, data in exports(w).items():
                    write(o / path, data)
        except (OSError, ValueError, TypeError, KeyError):
            pass
    write(o / "result.json", result)
    report = dict(
        gates=gates,
        blocking_issues=issues,
        advisory_issues=c["advisory_issues"],
        status="partial" if issues else "complete",
    )
    write(w / "gate_report.json", report)
    return report


if __name__ == "__main__":
    sys.exit(cli("consistency_audit", audit))
