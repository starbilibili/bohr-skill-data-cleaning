from contract_compiler import *


def signed_brief(c, report):
    brief = c.get("brief") or ""
    if report.get("status") == "complete":
        out_b = ("status=complete\n" + brief)[:1200]
        if estimate_tokens(out_b) <= BRIEF_MAX_TOKENS:
            return out_b
        return truncate_text_bounded(out_b, max_chars=900)
    reasons = "; ".join(str(x) for x in arr(report.get("blocking_issues"))[:3])
    head = "status=partial | blocking_issues: " + " ".join(reasons.split())[:260] + "\n"
    body = brief or (
        "审计未通过：实质摘要缺失，详见 gate_report.json 与 validation.json；"
        "修复阻塞项后重跑 skill_runner.py audit。\n"
    )
    combined = (head + body)[:2450]
    if estimate_tokens(combined) <= BRIEF_MAX_TOKENS:
        return combined
    return truncate_text_bounded(combined, max_chars=900)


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
        return next(r for r in reversed(TraceLogger(w).load_all()) if r["tool"] == tool)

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
        for r in readlines(w / "_audit/row_changes.json"):
            if r["obs_flag"] in ("NOT_DETECTED", "BELOW_LOD", "MISSING_SENTINEL", "INVALID_RAW_VALUE"):
                require(r["cleaned_value"] == "", "imputation")

    def g3():
        schema = discover_output_contract(load(a.case))
        errors = validate_against_contract(c["result"], schema, [])
        require(not errors, str(errors))
        expected = load(a.case)["case_id"]
        variant = select_object_variant(schema, c["result"])
        vprops = obj(variant.get("properties"))
        vclosed = is_variant_closed(variant)
        if schema is True or not vclosed or "case_id" in vprops:
            require(c["result"].get("case_id") == expected != None, "case_id")
        else:
            require("case_id" not in c["result"], "case_id leaked")
            require(obj(c.get("facts")).get("case_id") == expected != None, "case_id")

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
        _, g4_quotes, g4_verified = verify_payload(w, p, m)
        verify_numbers(c["draft"], m["summary"], quotes=g4_quotes, verified=g4_verified)
        expected = compose(w, load(a.case), m, p, c["draft"], c["append"], c["projection"])
        require(all(c[k] == v for k, v in expected.items()), "compiled drift")
        require((o / "quality_report.md").read_text() == expected["report"], "report drift")
        r = load(o / "result.json")
        allowed = [c["result"], downgrade(c["result"], c["schema"], [])]
        if (w / "gate_report.json").exists():
            previous = load(w / "gate_report.json")
            allowed.append(
                downgrade_result(c["result"], previous.get("blocking_issues"), c["schema"], [])
            )
        require(r in allowed, "result drift")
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
        logged = TraceLogger(w).load_all()
        exported = load(o / "tool_trace.json")
        require(exported and logged[: len(exported)] == exported, "trace prefix")
        require(
            all(
                r["tool"]
                in ("dataset_inspect", "tool_runner", "consistency_audit", "cleaning_rollback_verify", "skill_runner")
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
        allowed = {c["brief"], signed_brief(c, dict(status="complete", blocking_issues=[]))}
        if (w / "gate_report.json").exists():
            allowed.add(signed_brief(c, load(w / "gate_report.json")))
        require(b.strip() and len(b) <= 2500 and estimate_tokens(b) <= BRIEF_MAX_TOKENS and b in allowed, "brief invalid")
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
    vnotes = []
    result = (
        downgrade_result(c["result"], issues, c["schema"], vnotes) if issues else c["result"]
    )
    result_errors = validate_against_contract(result, c["schema"], vnotes) if issues else []
    if issues:
        # Keep the verified working copies available when a published CSV drifted.
        try:
            roll = load(w / "rollback_manifest.json")
            if all(hashfile(w / k) == h for k, h in roll["files"].items()):
                for path, data in exports(w).items():
                    write(o / path, data)
        except (OSError, ValueError, TypeError, KeyError):
            pass
    if not result_errors:
        if json_utf8_len(result, compact_mode=False) > RESULT_BUDGET_BYTES:
            result, _, _ = compact_result_to_budget(result, c["schema"])
        txt_r = encode_pretty(result)
        if len(txt_r.encode("utf-8")) > RESULT_BUDGET_BYTES:
            txt_r = encode_compact(result)
        require(len(txt_r.encode("utf-8")) <= RESULT_BUDGET_BYTES, "result.json budget exceeded")
        write(o / "result.json", txt_r.encode("utf-8"))
    write(
        w / "validation.json",
        dict(
            stage="consistency_audit",
            result_errors=result_errors,
            contract_notes=vnotes,
            kept_previous_result=bool(result_errors),
        ),
    )
    report = dict(
        gates=gates,
        blocking_issues=issues,
        advisory_issues=c["advisory_issues"],
        status="partial" if issues else "complete",
    )
    write(w / "gate_report.json", report)
    write(o / "final_reply_brief.md", signed_brief(c, report))
    cid = obj(result).get("case_id") or obj(c.get("facts")).get("case_id") or (obj(load(a.case)).get("case_id") if a.case and a.case.is_file() else None)
    write_partial_diagnostics(
        w,
        dict(
            phase="audit",
            case_id=cid,
            status="partial" if issues else "complete",
            pipeline_status="gate_failed" if issues else "complete",
            gates_passed=sum(1 for v in gates.values() if v),
            gates=gates,
            blocking_issues=issues,
            advisory_issues=c["advisory_issues"],
            pending=["consistency_audit"] if issues else [],
            result_errors=result_errors,
            contract_notes=vnotes,
        ),
    )
    sync_state(
        w,
        output_dir=o,
        case_id=cid,
        step="audit",
        status="partial" if issues else "complete",
        completed=list(CARD_A_STEPS) if not issues else None,
        failed_step="audit" if issues else None,
        blocking_issues=issues,
        advisory_issues=c["advisory_issues"],
        resume_from_hint="compile" if issues else "audit",
        next_cmd=("python3 -B $S/scripts/skill_runner.py audit --work $W" if issues else ""),
        artifacts={"gate_report": "gate_report.json", "result": "result.json", "brief": "final_reply_brief.md"},
    )
    return report


if __name__ == "__main__":
    sys.exit(cli("consistency_audit", audit))
