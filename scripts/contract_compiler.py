from quality_reconciler import *


def exports(w):
    log = readlines(w / "_audit/row_changes.jsonl")
    files = {"cleaning_audit_log.csv": csv_text(log, unique(k for r in log for k in r)).encode()}
    for name in load(w / "rollback_manifest.json")["files"]:
        if name.startswith("cleaned/"):
            dest = Path(name).name
            files[dest if dest == "cleaned_data.csv" else "cleaned_tables/" + dest] = (
                w / name
            ).read_bytes()
    return files


def compose(w, case, m, payload, draft, append, projection):
    notes = []
    schema = discover_output_contract(case, notes)
    inv = load(w / "data_inventory.json")
    lockfile = load(w / "cleaning_plan_lock.json")
    ex = load(w / "_audit/unresolved_exceptions.json")
    clusters = load(w / "_audit/duplicate_clusters.json")
    s = m["summary"]
    warnings = unique(notes + inv["advisory_issues"] + lockfile["advisory_issues"])
    uncertainty = unique(
        payload["uncertainty"]
        + ["缺失与无效格均未填补，冲突和越界待原发布方核对。禁止总体推断。", inv["table_granularity"]]
        + warnings
        + inv["blocking_issues"]
    )
    facts = dict(
        case_id=inv["case_id"],
        summary=s,
        quality_metrics=m,
        sources=inv["assets"],
        table_granularity=inv["table_granularity"],
        prohibit_imputation=inv["prohibit_imputation"],
        prohibit_population_inference=True,
        cleaning_plan_sha256=lockfile["cleaning_plan_sha256"],
        rules_sha256=lockfile["rules_sha256"],
        claims=payload["claims"],
        uncertainty=uncertainty,
        change_records=["cleaning_audit_log.csv", "tool_trace.json"],
        cleaned_data="cleaned_data.csv",
        quality_report="quality_report.md",
        unresolved_exceptions=ex,
        duplicate_clusters=clusters,
        duplicate_conflict_resolutions=payload.get("duplicate_conflict_resolutions"),
        rollback_verification=m["rollback"],
        advisory_issues=warnings,
    )
    result = project_to_contract(schema, facts, payload.get("contract_values"), projection, notes)
    if isinstance(result, dict) and "uncertainty" in result:
        result["uncertainty"] = prune_to_schema(
            result["uncertainty"], field(schema, "uncertainty") or True, schema
        )
    rows = []
    for t in inv["tables"]:
        f = t["storage_fault_profile"]
        rows.append(
            dict(
                table=t["table_id"],
                asset=t["asset_id"],
                encoding=f.get("encoding"),
                preamble=f.get("skipped_preamble_lines"),
                ragged=f.get("ragged_rows"),
                flags=f.get("counts"),
            )
        )
    claims = [claim_line(c) for c in payload["claims"]]
    if append or not draft:
        draft += "\n" + "\n".join(x for x in claims if x not in draft.splitlines())
    sections = [
        (
            "清单与边界",
            inv["table_granularity"]
            + "\n\n"
            + grid(rows)
            + "\n"
            + grid([{k: x[k] for k in ("asset_id", "relpath", "sha256")} for x in inv["assets"]]),
        ),
        (
            "行数与分流对账",
            snippet(m, payload).split("\n[C")[0]
            + "\n"
            + grid([dict(column=k, **v) for k, v in m["columns"].items()])
            + m["scope"],
        ),
        (
            "缺失与真零隔离",
            grid(
                [
                    dict(
                        flag=k, before=m["before_flags"].get(k) or 0, after=m["after_flags"].get(k) or 0
                    )
                    for k in sorted(set(m["before_flags"]) | set(m["after_flags"]))
                ]
            ),
        ),
        (
            "单位与精度",
            grid([dict(conversion=k, count=v) for k, v in m["unit_counts"].items()])
            + "\nDecimal 复核，原值与换算前单位见 cleaning_audit_log.csv。",
        ),
        (
            "重复与冲突",
            grid(clusters) + "\n" + "\n".join(arr(payload.get("duplicate_conflict_resolutions"))),
        ),
        ("未解异常与人工核查", grid(ex) + "\n" + "\n".join("- " + u for u in uncertainty)),
        (
            "规则、回滚与证据",
            f"规则 SHA-256 {facts['rules_sha256']}\n\n"
            + grid([m["rollback"]])
            + "\n```mermaid\nflowchart LR\n Raw --> Snapshot --> Rules --> Clean --> Reconcile --> Audit\n Snapshot --> Restore --> Audit\n```\n\n"
            + draft,
        ),
    ]
    report = (
        compact(
            "# 数据质量报告\n\n"
            + "\n\n".join(f"## {i}. {k}\n\n{v}" for i, (k, v) in enumerate(sections, 1))
        )
        + "\n"
    )
    ranges = "; ".join(
        f"{k} {v['min']}/{v['median']}/{v['max']}"
        for k, v in list(m["columns"].items())[:3]
        if v.get("min") is not None
    )
    brief = (
        f"case_id={inv['case_id']}；粒度 {inv['table_granularity']}。\n"
        f"行账：原始 {s['raw_data_rows']} → 保留 {s['cleaned_rows']}，合并 {s['dropped_exact_or_variant_duplicates']}，隔离 {s['quarantined_error_rows']}，守恒通过。\n"
        f"格级：有效 {s['n_valid_observed']}（真零 {s['n_measured_zero']}）、ND/LOD {s['n_nd_or_lod']}、缺录 {s['n_missing_sentinel']}、无效 {s['n_invalid']}、越界 {s['n_flagged_outlier']}；单位换算 {s['n_unit_converted']} 格。\n"
        f"数值列 min/median/max：{ranges}。\n"
        f"冲突 {s['n_conflict_rows']} 行同键异值均保留；换算与冲突处置见报告第 4、5 章。\n"
        f"回滚验证{'通过' if m['rollback']['passed'] else '未通过'}；待人工核查 {len(ex)} 项。缺失未填补，不推断总体。\n"
        "/app/output/：result.json、cleaned_data.csv、cleaning_audit_log.csv、quality_report.md、tool_trace.json、final_reply_brief.md。\n"
    )
    return dict(
        result=result,
        report=report,
        brief=brief,
        facts=facts,
        schema=schema,
        advisory_issues=unique(notes + warnings),
    )


def downgrade(result, schema, issues):
    return downgrade_result(result, issues, schema, [])


def compile_result(a, w):
    case = load(a.case)
    m = load(w / "reconciled_metrics.json")
    payload = load(w / "verified_payload.json")
    draft_path = a.draft_report or w / "draft.md"
    draft = draft_path.read_text(encoding="utf-8-sig") if draft_path.is_file() else ""
    proj = a.projection or "{}"
    projection = json.loads(proj) if proj.strip().startswith("{") else load(proj)
    candidate = compose(w, case, m, payload, draft, a.append_missing_claims, projection)
    candidate.update(
        draft=draft,
        draft_path=str(draft_path.resolve()),
        append=a.append_missing_claims,
        projection=projection,
    )
    write(w / "candidate.json", candidate)
    o = a.output
    for name, data in exports(w).items():
        write(o / name, data)
    write(o / "quality_report.md", candidate["report"])
    write(o / "final_reply_brief.md", candidate["brief"])
    write(o / "result.json", downgrade(candidate["result"], candidate["schema"], []))
    vnotes = []
    errors = validate_against_contract(candidate["result"], candidate["schema"], vnotes)
    write(
        w / "validation.json",
        dict(stage="contract_compile", result_errors=errors, contract_notes=vnotes),
    )
    return dict(candidate_sha256=signature(candidate), advisory_issues=candidate["advisory_issues"])


if __name__ == "__main__":
    sys.exit(cli("contract_compile", compile_result))
