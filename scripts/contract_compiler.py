from quality_reconciler import *


def exports(w):
    log = readlines(w / "_audit/row_changes.json")
    files = {"cleaning_audit_log.csv": csv_text(log, unique(k for r in log for k in r)).encode()}
    for name in load(w / "rollback_manifest.json")["files"]:
        if name.startswith("cleaned/"):
            dest = Path(name).name
            files[dest if dest == "cleaned_data.csv" else "cleaned_tables/" + dest] = (
                w / name
            ).read_bytes()
    return files


def _format_fault_counts(counts):
    if not isinstance(counts, dict) or not counts:
        return "none"
    return "; ".join(f"{k}={v}" for k, v in counts.items())


def bounded_grid(rows, max_rows=80):
    if not rows:
        return "无\n"
    if len(rows) <= max_rows:
        return grid(rows)
    return (
        grid(rows[:max_rows])
        + f"\n（共 {len(rows)} 行，已截取前 {max_rows} 行，全量明细见 cleaned_data.csv / cleaning_audit_log.csv。）\n"
    )


def _build_brief(inv, s, m, ex, out_dir="/app/output"):
    ranges = "; ".join(
        f"{k} {v.get(KEY_MIN)}/{v.get(KEY_MED)}/{v.get(KEY_MAX)}"
        for k, v in list(m["columns"].items())[:3]
        if v.get("min") is not None
    )
    cid = inv["case_id"]
    gran = inv["table_granularity"]
    r_raw = s["raw_data_rows"]
    r_cl = s["cleaned_rows"]
    r_dup = s["dropped_exact_or_variant_duplicates"]
    r_quar = s["quarantined_error_rows"]
    n_val = s["n_valid_observed"]
    n_zero = s["n_measured_zero"]
    n_nd = s["n_nd_or_lod"]
    n_miss = s["n_missing_sentinel"]
    n_inv = s["n_invalid"]
    n_out = s["n_flagged_outlier"]
    n_unit = s["n_unit_converted"]
    n_conf = s["n_conflict_rows"]
    rb_txt = "通过" if m["rollback"]["passed"] else "未通过"
    raw_brief = (
        f"case_id={cid}；粒度 {gran}。\n"
        f"行账：原始 {r_raw} → 保留 {r_cl}，合并 {r_dup}，隔离 {r_quar}，守恒通过。\n"
        f"格级：有效 {n_val}（真零 {n_zero}）、ND/LOD {n_nd}、缺录 {n_miss}、无效 {n_inv}、越界 {n_out}；单位换算 {n_unit} 格。\n"
        f"有效观测 min/median/max（已排越界/缺失）：{ranges}。\n"
        f"冲突 {n_conf} 行同键异值均保留；换算与冲突处置见报告第 4、5 章。\n"
        f"回滚验证{rb_txt}；待人工核查 {len(ex)} 项。缺失未填补，不推断总体。\n"
        f"{str(out_dir).rstrip('/')}/：result.json、cleaned_data.csv、cleaning_audit_log.csv、quality_report.md、tool_trace.json、final_reply_brief.md。\n"
    )
    if estimate_tokens(raw_brief) <= BRIEF_MAX_TOKENS and len(raw_brief) <= BRIEF_MAX_CHARS:
        return raw_brief
    od = str(out_dir).rstrip("/")
    return compile_final_reply_brief(
        status="partial",
        deliverables=[
            f"{od}/result.json",
            f"{od}/cleaned_data.csv",
            f"{od}/cleaning_audit_log.csv",
            f"{od}/quality_report.md",
            f"{od}/tool_trace.json",
            f"{od}/final_reply_brief.md",
        ],
        findings=[
            f"case_id={cid}；粒度 {gran}。",
            f"行账：原始 {r_raw} → 保留 {r_cl}，合并 {r_dup}，隔离 {r_quar}。",
            f"格级：有效 {n_val}（真零 {n_zero}）、ND/LOD {n_nd}、缺录 {n_miss}、无效 {n_inv}、越界 {n_out}；单位换算 {n_unit} 格；冲突 {n_conf} 行。",
            f"数值列 min/median/max：{ranges[:160]}；回滚验证{rb_txt}。",
        ],
        warnings_or_gaps=[f"待人工核查 {len(ex)} 项；缺失未填补，不推断总体。"],
        max_tokens=BRIEF_MAX_TOKENS - 20,
        max_chars=BRIEF_MAX_CHARS - 100,
    )


KEY_MIN = "min"
KEY_MED = "median"
KEY_MAX = "max"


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
        columns=m["columns"],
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
    raw_result = project_to_contract(schema, facts, payload.get("contract_values"), projection, notes)
    if isinstance(raw_result, dict) and "uncertainty" in raw_result:
        raw_result["uncertainty"] = prune_to_schema(
            raw_result["uncertainty"], field(schema, "uncertainty") or True, schema
        )
    protected = (set(obj(projection)) & set(facts)) | {"case_id", "status", "summary", "change_records"}
    result, _compacted, _full = compact_result_to_budget(raw_result, schema, protected_keys=protected)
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
                flags=_format_fault_counts(f.get("counts")),
            )
        )
    claims = [claim_line(c) for c in payload["claims"]]
    if append or not draft:
        draft += "\n" + "\n".join(x for x in claims if x not in draft.splitlines())
    rsha = facts["rules_sha256"]
    sections = [
        (
            "清单与边界",
            inv["table_granularity"]
            + "\n\n"
            + bounded_grid(rows)
            + "\n"
            + bounded_grid([{k: x[k] for k in ("asset_id", "relpath", "sha256")} for x in inv["assets"]]),
        ),
        (
            "行数与分流对账",
            snippet(m, payload).split("\n[C")[0]
            + "\n"
            + bounded_grid([dict(column=k, **v) for k, v in m["columns"].items()])
            + m["scope"],
        ),
        (
            "缺失与真零隔离",
            bounded_grid(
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
            bounded_grid([dict(conversion=k, count=v) for k, v in m["unit_counts"].items()])
            + "\nDecimal 复核，原值与换算前单位见 cleaning_audit_log.csv。",
        ),
        (
            "重复与冲突",
            bounded_grid(clusters) + "\n" + "\n".join(arr(payload.get("duplicate_conflict_resolutions"))),
        ),
        ("未解异常与人工核查", bounded_grid(ex) + "\n" + "\n".join("- " + u for u in uncertainty)),
        (
            "规则、回滚与证据",
            f"规则 SHA-256 {rsha}\n\n"
            + bounded_grid([m["rollback"]])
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
    st_p = w / "state.json"
    out_dir_lbl = (obj(load(st_p).get("paths")).get("output") if st_p.is_file() else None) or "/app/output"
    brief = _build_brief(inv, s, m, ex, out_dir=out_dir_lbl)
    return dict(
        result=result,
        report=report,
        brief=brief,
        facts=facts,
        schema=schema,
        advisory_issues=unique(notes + warnings),
    )



RESULT_BUDGET_BYTES = 72000
RESULT_TARGET_BYTES = 65000
INDEX_RESULT_FULL = "_index/result_full.json"


def json_utf8_len(value, compact_mode=False):
    txt = encode_compact(value) if compact_mode else encode_pretty(value)
    return len(txt.encode("utf-8"))


def _schema_min_items(schema, key):
    spec = field(schema, key)
    m = obj(spec).get("minItems")
    return m if isinstance(m, int) and not isinstance(m, bool) and m > 0 else 0


def _stratified_select(items, limit, stratum_fn, priority_fn):
    if len(items) <= limit:
        return list(items)
    limit = max(1, limit)
    buckets = defaultdict(list)
    for idx, item in enumerate(items):
        buckets[stratum_fn(item)].append((priority_fn(item), idx, item))
    for k in buckets:
        buckets[k].sort(key=lambda t: (t[0], t[1]))
    ordered_strata = sorted(buckets.keys(), key=lambda k: (buckets[k][0][0], buckets[k][0][1]))
    chosen = []
    pos = {k: 0 for k in ordered_strata}
    while len(chosen) < limit:
        progressed = False
        for k in ordered_strata:
            if pos[k] < len(buckets[k]):
                chosen.append(buckets[k][pos[k]])
                pos[k] += 1
                progressed = True
                if len(chosen) >= limit:
                    break
        if not progressed:
            break
    chosen.sort(key=lambda t: (t[0], t[1]))
    return [t[2] for t in chosen]


def _exc_priority(item):
    if not isinstance(item, dict):
        return (9, "")
    fl = str(item.get("flag") or "")
    rank = (
        0 if fl in ("UNKNOWN_UNIT", "DATE_AMBIGUOUS_ORDER")
        else 1 if fl == "INVALID_RAW_VALUE"
        else 2 if fl.startswith("OUTLIER")
        else 3 if "CONFLICT" in fl
        else 4 if fl == "INCOMPLETE_KEY"
        else 5 if fl.startswith("RAGGED")
        else 6
    )
    return (rank, fl, str(item.get("column") or ""), str(item.get("row") or ""))


def _slim_source(s):
    if not isinstance(s, dict):
        return s
    keep = ("asset_id", "relpath", "role", "sha256", "size_bytes")
    out = {k: s[k] for k in keep if k in s}
    return out or s


def _slim_cluster(c, max_members=4):
    if not isinstance(c, dict):
        return c
    out = dict(c)
    mem = out.get("members")
    if isinstance(mem, list) and len(mem) > max_members:
        out["members"] = mem[:max_members]
    return out


def _trim_strings(obj_val, cap=160):
    if isinstance(obj_val, str):
        return obj_val if len(obj_val) <= cap else obj_val[: cap - 1].rstrip() + "…"
    if isinstance(obj_val, list):
        return [_trim_strings(x, cap) for x in obj_val]
    if isinstance(obj_val, dict):
        return {k: _trim_strings(v, cap) for k, v in obj_val.items()}
    return obj_val


def compact_result_to_budget(res, schema, protected_keys=(), target_bytes=RESULT_TARGET_BYTES, hard_bytes=RESULT_BUDGET_BYTES):
    if json_utf8_len(res, compact_mode=False) <= hard_bytes:
        return res, False, None
    full_res = copy.deepcopy(res)
    cur = copy.deepcopy(res)
    if not isinstance(cur, dict):
        return cur, True, full_res
    base_valid = not validate_against_contract(res, schema, [])
    protected = set(protected_keys or ())

    def _valid(cand):
        return (not base_valid) or (not validate_against_contract(cand, schema, []))

    def _try_update(cand):
        nonlocal cur
        if _valid(cand):
            cur = cand
            return True
        return False

    def _done():
        return json_utf8_len(cur, compact_mode=False) <= target_bytes

    # Stage 1: slim & stratify sources
    if "sources" in cur and "sources" not in protected and isinstance(cur["sources"], list) and cur["sources"]:
        slimmed = [_slim_source(x) for x in cur["sources"]]
        _try_update(dict(cur, sources=slimmed))
        if not _done() and len(cur["sources"]) > max(1, _schema_min_items(schema, "sources"), 24):
            min_s = max(1, _schema_min_items(schema, "sources"))
            for k in (24, 16, 8):
                if _done():
                    break
                lim = max(min_s, k)
                if len(cur["sources"]) > lim:
                    cand_s = _stratified_select(
                        cur["sources"],
                        lim,
                        lambda s: (obj(s).get("role"), Path(str(obj(s).get("relpath") or "")).suffix.lower()),
                        lambda s: (0 if obj(s).get("role") in ("data_dictionary", "qc_and_workorder") else 1 if obj(s).get("role") == "data_table" else 2, str(obj(s).get("relpath") or "")),
                    )
                    _try_update(dict(cur, sources=cand_s))

    # Stage 2: stratify unresolved_exceptions across (flag, column, table) first
    if not _done() and "unresolved_exceptions" in cur and "unresolved_exceptions" not in protected and isinstance(cur["unresolved_exceptions"], list) and cur["unresolved_exceptions"]:
        min_e = max(1, _schema_min_items(schema, "unresolved_exceptions"))
        for k in (120, 80, 48, 28, 16, 8, 4):
            if _done():
                break
            lim = max(min_e, k)
            if len(cur["unresolved_exceptions"]) > lim:
                cand_e = _stratified_select(
                    cur["unresolved_exceptions"],
                    lim,
                    lambda x: (obj(x).get("flag"), obj(x).get("column"), str(obj(x).get("row") or "").split(":", 1)[0]),
                    _exc_priority,
                )
                _try_update(dict(cur, unresolved_exceptions=cand_e))

    # Stage 3: compact & stratify duplicate_clusters if still over target
    if not _done() and "duplicate_clusters" in cur and "duplicate_clusters" not in protected and isinstance(cur["duplicate_clusters"], list) and cur["duplicate_clusters"]:
        _try_update(dict(cur, duplicate_clusters=[_slim_cluster(x, 4) for x in cur["duplicate_clusters"]]))
        min_d = max(1, _schema_min_items(schema, "duplicate_clusters"))
        for k in (64, 32, 16, 8, 4):
            if _done():
                break
            lim = max(min_d, k)
            if len(cur["duplicate_clusters"]) > lim:
                cand_d = _stratified_select(
                    cur["duplicate_clusters"],
                    lim,
                    lambda c: (obj(c).get("kind"),),
                    lambda c: (0 if obj(c).get("kind") == "KEY_COLLISION_VALUE_CONFLICT" else 1, str(obj(c).get("key") or "")),
                )
                _try_update(dict(cur, duplicate_clusters=cand_d))

    # Stage 4: deduplicate & cap advisory_issues and uncertainty
    if not _done() and "advisory_issues" in cur and "advisory_issues" not in protected and isinstance(cur["advisory_issues"], list) and cur["advisory_issues"]:
        min_a = max(1, _schema_min_items(schema, "advisory_issues"))
        dedup_a = unique(_trim_strings(cur["advisory_issues"], 160))
        for k in (32, 16, 8, 4):
            lim = max(min_a, k)
            cand_a = _stratified_select(
                dedup_a,
                lim,
                lambda s: (str(s).split(" ", 1)[0][:32],),
                lambda s: (0 if "read_failed" in str(s) else 1, len(str(s))),
            ) if len(dedup_a) > lim else dedup_a
            _try_update(dict(cur, advisory_issues=cand_a))
            if _done():
                break

    if not _done() and "uncertainty" in cur and "uncertainty" not in protected and isinstance(cur["uncertainty"], list) and cur["uncertainty"]:
        min_u = max(1, _schema_min_items(schema, "uncertainty"))
        notice = "完整未裁剪明细见 " + INDEX_RESULT_FULL
        if all(isinstance(u, str) for u in cur["uncertainty"]):
            dedup_u = unique([notice] + _trim_strings(cur["uncertainty"], 180))
            for k in (16, 8, 5):
                lim = max(min_u, k)
                cand_u = dedup_u[:lim] if len(dedup_u) > lim else dedup_u
                _try_update(dict(cur, uncertainty=cand_u))
                if _done():
                    break

    # Stage 5: trim large quality_metrics.tables / columns only if still > target_bytes
    if not _done() and "quality_metrics" in cur and "quality_metrics" not in protected and isinstance(cur["quality_metrics"], dict):
        qm = dict(cur["quality_metrics"])
        if isinstance(qm.get("tables"), dict) and len(qm["tables"]) > 16:
            qm["tables"] = dict(list(qm["tables"].items())[:16])
        if isinstance(qm.get("columns"), dict) and len(qm["columns"]) > 30:
            qm["columns"] = dict(list(qm["columns"].items())[:30])
        _try_update(dict(cur, quality_metrics=qm))
    if not _done() and "columns" in cur and "columns" not in protected and isinstance(cur["columns"], dict) and len(cur["columns"]) > 30:
        _try_update(dict(cur, columns=dict(list(cur["columns"].items())[:30])))

    # Stage 6: tighten lists down to schema min_keep (>=1 if originally non-empty) while strictly <= hard_bytes
    for key in ("unresolved_exceptions", "duplicate_clusters", "sources", "advisory_issues", "uncertainty"):
        if json_utf8_len(cur, compact_mode=False) <= target_bytes:
            break
        if key in cur and key not in protected and isinstance(cur[key], list) and cur[key]:
            min_k = max(1, _schema_min_items(schema, key))
            if len(cur[key]) > min_k:
                _try_update(dict(cur, **{key: cur[key][:min_k]}))
    if json_utf8_len(cur, compact_mode=False) > hard_bytes and "claims" in cur and isinstance(cur["claims"], list):
        slim_c = [dict(c, quote=str(c.get("quote", ""))[:95]) if isinstance(c, dict) else c for c in cur["claims"]]
        _try_update(dict(cur, claims=slim_c))
    if json_utf8_len(cur, compact_mode=False) > hard_bytes:
        # Generic stratified trim on any remaining non-protected oversized array
        for key, val in list(cur.items()):
            if json_utf8_len(cur, compact_mode=False) <= hard_bytes:
                break
            if key in protected or not isinstance(val, list) or not val:
                continue
            min_k = max(1, _schema_min_items(schema, key))
            for k in (16, 8, 4, min_k):
                lim = max(min_k, k)
                if len(cur[key]) > lim:
                    _try_update(dict(cur, **{key: cur[key][:lim]}))
                if json_utf8_len(cur, compact_mode=False) <= hard_bytes:
                    break
    # Annotate open schemas cleanly with _index_ref when valid and within budget
    if not is_variant_closed(select_object_variant(schema, cur) or schema) or "_index_ref" in properties(schema):
        if "_index_ref" not in cur:
            cand_ref = dict(cur, _index_ref=INDEX_RESULT_FULL)
            if json_utf8_len(cand_ref, compact_mode=False) <= hard_bytes and _valid(cand_ref):
                cur = cand_ref
    return cur, True, full_res


def write_bounded_result(o, res_obj, schema, full_result=None):
    txt = encode_pretty(res_obj)
    if len(txt.encode("utf-8")) > RESULT_BUDGET_BYTES:
        res_obj, _, auto_full = compact_result_to_budget(res_obj, schema)
        if full_result is None and auto_full is not None:
            full_result = auto_full
        txt = encode_pretty(res_obj)
    if len(txt.encode("utf-8")) > RESULT_BUDGET_BYTES:
        txt = encode_compact(res_obj)
    raw_bytes = txt.encode("utf-8")
    require(len(raw_bytes) <= RESULT_BUDGET_BYTES, f"result.json exceeds {RESULT_BUDGET_BYTES} B: {len(raw_bytes)}")
    write(o / "result.json", raw_bytes)
    idx_file = o / INDEX_RESULT_FULL
    if full_result is not None:
        write(idx_file, full_result)
    elif idx_file.is_file():
        idx_file.unlink()
        if idx_file.parent.is_dir() and not any(idx_file.parent.iterdir()):
            idx_file.parent.rmdir()
    return len(raw_bytes)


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
    raw_full = project_to_contract(candidate["schema"], candidate["facts"], payload.get("contract_values"), projection, [])
    if isinstance(raw_full, dict) and "uncertainty" in raw_full:
        raw_full["uncertainty"] = prune_to_schema(raw_full["uncertainty"], field(candidate["schema"], "uncertainty") or True, candidate["schema"])
    full_for_index = raw_full if json_utf8_len(raw_full, compact_mode=False) > RESULT_BUDGET_BYTES else None
    write_bounded_result(o, downgrade(candidate["result"], candidate["schema"], []), candidate["schema"], full_result=full_for_index)
    vnotes = []
    errors = validate_against_contract(candidate["result"], candidate["schema"], vnotes)
    write(
        w / "validation.json",
        dict(stage="contract_compile", result_errors=errors, contract_notes=vnotes),
    )
    write_partial_diagnostics(
        w,
        dict(
            phase="compile",
            status="partial",
            pipeline_status="compiled_pending_audit",
            case_id=candidate["facts"]["case_id"],
            result_errors=errors,
            contract_notes=vnotes,
            blocking_issues=errors,
            pending=["consistency_audit"],
        ),
    )
    sync_state(
        w,
        output_dir=o,
        case_id=candidate["facts"]["case_id"],
        step="compile",
        status="partial" if errors else "in_progress",
        failed_step="compile" if errors else None,
        blocking_issues=errors,
        resume_from_hint="audit",
        next_cmd="python3 -B $S/scripts/skill_runner.py audit --work $W",
        artifacts={"candidate": "candidate.json", "report": "quality_report.md"},
    )
    return dict(candidate_sha256=signature(candidate), advisory_issues=candidate["advisory_issues"])


if __name__ == "__main__":
    sys.exit(cli("contract_compile", compile_result))
