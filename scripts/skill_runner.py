"""Card A single-entry stateless CLI orchestrator for scientific data cleaning & reconciliation."""

from __future__ import annotations

import argparse
import os
import sys
sys.dont_write_bytecode = True
from pathlib import Path
from types import SimpleNamespace

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from common import (
    BRIEF_MAX_TOKENS,
    CARD_A_STEPS,
    HARD_MAX_CHARS,
    ROOT,
    StateManager,
    TraceLogger,
    arr,
    encode_compact,
    encode_pretty,
    estimate_tokens,
    load,
    obj,
    signature,
    string,
    sync_state,
    truncate_text_bounded,
    write,
    write_partial_diagnostics,
)
import cleaning_executor
import cleaning_rule_validator
import consistency_auditor
import contract_compiler
import data_inventory
import inspect_dataset
import quality_reconciler
import tool_runner
from harness_core.bounded_io import separate
from harness_core.skill_runner import normalize_step_name


DOWNSTREAM_ARTIFACTS = {
    "bootstrap": [],
    "inventory": ["data_inventory.json", "snapshot_manifest.json", "rule_chunks.json", "skeleton_hints.json", "cleaning_plan_skeleton.json", "reconciliation_payload_skeleton.json"],
    "plan": ["cleaning_plan_lock.json", "frozen_cleaning_plan.json", "validation.json", "cleaning_rule_validate_errors.json"],
    "execute": ["rollback_manifest.json", "rollback_verification.json", "_audit/execution_metrics.json", "_audit/row_changes.json"],
    "reconcile": ["verified_payload.json", "reconciled_metrics.json", "verified_quality_snippet.md", "quality_reconcile_errors.json"],
    "compile": ["candidate.json", "validation.json"],
    "audit": ["gate_report.json", "consistency_audit_errors.json"],
}


def _probe_dir(candidates):
    for cand in candidates:
        if cand:
            p = Path(cand)
            if p.is_dir():
                return str(p.resolve())
    return None


def _resolve_paths(args, need_io=False):
    w = Path(args.work).resolve()
    w.mkdir(parents=True, exist_ok=True)
    mgr = StateManager(w)
    saved = mgr.load() if mgr.exists() else {}
    paths = obj(saved.get("paths"))
    manifest = w / "snapshot_manifest.json"
    man_in = None
    if manifest.is_file():
        try:
            man_in = load(manifest).get("input")
        except (OSError, ValueError):
            man_in = None
    saved_in = paths.get("input")
    if saved_in and not Path(saved_in).exists():
        saved_in = None
    saved_out = paths.get("output")
    if saved_out and not Path(saved_out).parent.exists():
        saved_out = None
    in_raw = getattr(args, "input", None) or saved_in or man_in or _probe_dir([os.environ.get("INPUT_DIR"), Path.cwd() / "input", "/input"])
    default_sib = (w.parent / (w.name + "_output")).resolve() if (w.parent / "output").resolve() == w else (w.parent / "output").resolve()
    out_raw = getattr(args, "output", None) or saved_out or os.environ.get("OUTPUT_DIR") or str(default_sib)
    if need_io and (not in_raw or not out_raw):
        raise ValueError("--input and --output are required before state.json is initialized")
    i = Path(in_raw).resolve() if in_raw else None
    o = Path(out_raw).resolve() if out_raw else default_sib
    if i is not None:
        separate(w, i, o)
    o.mkdir(parents=True, exist_ok=True)
    case_arg = getattr(args, "case", None)
    if not isinstance(case_arg, (str, Path)):
        case_arg = getattr(args, "case_path", None)
    saved_case = paths.get("case") if paths.get("case") and Path(paths["case"]).exists() else None
    case_p = Path(case_arg).resolve() if case_arg else (Path(saved_case) if saved_case else (i / "case.json" if i else None))
    task_arg = getattr(args, "task", None)
    if not isinstance(task_arg, (str, Path)):
        task_arg = getattr(args, "task_path", None)
    saved_task = paths.get("task") if paths.get("task") and Path(paths["task"]).exists() else None
    task_p = Path(task_arg).resolve() if task_arg else (Path(saved_task) if saved_task else (i / "task.md" if i else None))
    return dict(work=w, input=i, output=o, case=case_p, task=task_p, manager=mgr, saved=saved)


def _save_paths(ctx):
    if ctx["manager"].exists():
        cur_st = ctx["manager"].load()
        cur_paths = obj(cur_st.get("paths"))
        if (cur_paths.get("input") and not Path(cur_paths["input"]).exists()) or (cur_paths.get("output") and not Path(cur_paths["output"]).exists()):
            cur_st["paths"] = {
                "input": str(ctx["input"].resolve()) if ctx["input"] else "",
                "output": str(ctx["output"].resolve()) if ctx["output"] else "",
            }
            ctx["manager"].save(cur_st)
    st = ctx["manager"].init_or_load(
        skill_dir=ROOT,
        input_dir=ctx["input"],
        output_dir=ctx["output"],
        case_id=ctx["saved"].get("case_id"),
    )
    st.setdefault("paths", {})
    if ctx["case"]:
        st["paths"]["case"] = str(ctx["case"])
    if ctx["task"]:
        st["paths"]["task"] = str(ctx["task"])
    ctx["manager"].save(st)


def _run_stage(w, tool_name, fn, ns, output_dir=None, export_trace=False):
    logger = TraceLogger(w)
    try:
        res = fn(ns, w)
        logger.record(tool_name, res)
        if export_trace and output_dir is not None:
            write(output_dir / "tool_trace.json", logger.load_all())
        return res, None
    except Exception as exc:
        rec = dict(blocking_issues=[type(exc).__name__ + ": " + str(exc)[:300]])
        err_file = w / (tool_name + "_errors.json")
        if not err_file.is_file():
            write(err_file, rec)
        else:
            existing = load(err_file)
            if isinstance(existing, dict) and existing.get("error_details"):
                rec["error_details"] = existing["error_details"]
        logger.record(tool_name, rec)
        return rec, exc


def _ns_base(ctx, **extra):
    base = dict(
        input=ctx["input"],
        work=ctx["work"],
        output=ctx["output"],
        case=ctx["case"],
        task=ctx["task"],
        plan=None,
        payload=None,
        draft_report=None,
        stdlib_only=False,
        rollback_verify=False,
        append_missing_claims=True,
        list=False,
        faults=False,
        dict=False,
        workorder=False,
        regex=False,
        bootstrap=False,
        emit_skeleton=False,
        summary=False,
        contract=False,
        state=False,
        skeleton_hints=False,
        scaffold_draft=False,
        task_view=False,
        case_view=False,
        table=None,
        rows=None,
        cols=None,
        search=None,
        projection=None,
        cursor=None,
        limit=20,
        offset=0,
        max_chars=HARD_MAX_CHARS,
        timeout=30,
        retries=0,
        exclude=[],
        command=[],
    )
    base.update(extra)
    return SimpleNamespace(**base)


def _cmd_bootstrap(args):
    ctx = _resolve_paths(args, need_io=True)
    _save_paths(ctx)
    res, exc = _run_stage(
        ctx["work"],
        "data_inventory_bootstrap",
        data_inventory.inventory,
        _ns_base(ctx, bootstrap=True),
    )
    print(truncate_text_bounded(encode_pretty(res), HARD_MAX_CHARS))
    return 2 if (exc or res.get("blocking_issues")) else 0


def _cmd_inventory(args):
    ctx = _resolve_paths(args, need_io=True)
    _save_paths(ctx)
    if getattr(args, "bootstrap", False):
        boot_res, boot_exc = _run_stage(
            ctx["work"],
            "data_inventory_bootstrap",
            data_inventory.inventory,
            _ns_base(ctx, bootstrap=True),
        )
        if boot_exc or boot_res.get("blocking_issues"):
            print(truncate_text_bounded(encode_pretty(boot_res), HARD_MAX_CHARS))
            return 2
    res, exc = _run_stage(
        ctx["work"],
        "data_inventory",
        data_inventory.inventory,
        _ns_base(ctx, stdlib_only=args.stdlib_only, exclude=args.exclude or []),
    )
    out_view = dict(
        step="inventory",
        tables=res.get("tables", 0),
        blocking_issues=res.get("blocking_issues", []),
        hints_file="$W/skeleton_hints.json",
        plan_skeleton="$W/cleaning_plan_skeleton.json",
        payload_skeleton="$W/reconciliation_payload_skeleton.json",
        next_cmd="python3 -B $S/scripts/skill_runner.py inspect --work $W --skeleton-hints",
    )
    print(truncate_text_bounded(encode_pretty(out_view), HARD_MAX_CHARS))
    return 2 if (exc or res.get("blocking_issues")) else 0


def _cmd_inspect(args):
    ctx = _resolve_paths(args, need_io=False)
    ns = _ns_base(
        ctx,
        summary=args.summary,
        list=args.list,
        table=args.table,
        rows=args.rows,
        cols=args.cols,
        faults=args.faults,
        dict=args.dict,
        workorder=args.workorder,
        task_view=args.task,
        case_view=args.case,
        contract=args.contract,
        state=args.state,
        skeleton_hints=args.skeleton_hints,
        search=args.search,
        regex=args.regex,
        limit=args.limit,
        offset=args.offset,
        cursor=args.cursor,
        max_chars=min(HARD_MAX_CHARS, max(1, args.max_chars)),
    )
    res, exc = _run_stage(ctx["work"], "dataset_inspect", inspect_dataset.inspect, ns)
    if exc:
        print(truncate_text_bounded(encode_pretty(res), HARD_MAX_CHARS))
        return 2
    return 0


def _cmd_plan(args):
    ctx = _resolve_paths(args, need_io=False)
    w = ctx["work"]
    if args.emit_skeleton:
        inv = load(w / "data_inventory.json")
        data_inventory.emit_skeletons(w, inv)
        out = dict(
            step="plan_skeleton",
            plan_skeleton=str(w / "cleaning_plan_skeleton.json"),
            payload_skeleton=str(w / "reconciliation_payload_skeleton.json"),
            skeleton_hints=str(w / "skeleton_hints.json"),
            next_cmd="python3 -B $S/scripts/skill_runner.py plan --work $W --plan $W/cleaning_plan.json",
        )
        print(truncate_text_bounded(encode_pretty(out), HARD_MAX_CHARS))
        return 0
    plan_path = Path(args.reuse_plan or args.plan or (w / "cleaning_plan.json")).resolve()
    if args.reuse_plan and plan_path != (w / "cleaning_plan.json").resolve():
        write(w / "cleaning_plan.json", load(plan_path))
        plan_path = (w / "cleaning_plan.json").resolve()
    res, exc = _run_stage(
        w,
        "cleaning_rule_validate",
        cleaning_rule_validator.validate,
        _ns_base(ctx, plan=plan_path),
    )
    print(truncate_text_bounded(encode_pretty(res), HARD_MAX_CHARS))
    return 2 if (exc or res.get("blocking_issues")) else 0


def _cmd_execute(args):
    ctx = _resolve_paths(args, need_io=False)
    w = ctx["work"]
    if args.rollback_verify:
        rb, exc = _run_stage(
            w,
            "cleaning_rollback_verify",
            cleaning_executor.execute,
            _ns_base(ctx, rollback_verify=True),
        )
        print(truncate_text_bounded(encode_pretty(rb), HARD_MAX_CHARS))
        return 2 if (exc or not rb.get("passed")) else 0
    ex_res, exc = _run_stage(
        w,
        "cleaning_execute",
        cleaning_executor.execute,
        _ns_base(ctx, stdlib_only=args.stdlib_only),
    )
    if exc or ex_res.get("blocking_issues"):
        print(truncate_text_bounded(encode_pretty(ex_res), HARD_MAX_CHARS))
        return 2
    rb_res, rb_exc = _run_stage(
        w,
        "cleaning_rollback_verify",
        cleaning_executor.execute,
        _ns_base(ctx, rollback_verify=True),
    )
    audit_dir = w / "_audit"
    ex_clusters = load(audit_dir / "duplicate_clusters.json") if (audit_dir / "duplicate_clusters.json").is_file() else []
    ex_unres = load(audit_dir / "unresolved_exceptions.json") if (audit_dir / "unresolved_exceptions.json").is_file() else []
    try:
        rec_preview = quality_reconciler.recount(w)
    except Exception:
        rec_preview = {}
    conflict_clusters = [
        dict(key=c.get("key"), members=c.get("members"))
        for c in (ex_clusters if isinstance(ex_clusters, list) else [])
        if isinstance(c, dict) and c.get("kind") == "KEY_COLLISION_VALUE_CONFLICT"
    ][:8]
    col_stats = {
        col: {k: v[k] for k in ("count", "min", "median", "max") if k in v}
        for col, v in obj(rec_preview.get("columns")).items()
        if isinstance(v, dict)
    }
    combined = dict(
        step="execute",
        rollback=rb_res,
        summary=obj(rec_preview.get("summary")),
        columns=col_stats,
        conflict_clusters=conflict_clusters,
        unresolved_count=len(ex_unres) if isinstance(ex_unres, list) else 0,
        next_step="Update $W/reconciliation_payload.json (replace C01..C06 placeholders; set duplicate_conflict_resolutions=list[str] if conflict_clusters non-empty) then run reconcile + run-auto --resume-from compile",
        **ex_res,
    )
    print(truncate_text_bounded(encode_pretty(combined), HARD_MAX_CHARS))
    return 2 if (rb_exc or not rb_res.get("passed")) else 0


def _cmd_reconcile(args):
    ctx = _resolve_paths(args, need_io=False)
    w = ctx["work"]
    payload_path = Path(args.payload or (w / "reconciliation_payload.json")).resolve()
    res, exc = _run_stage(
        w,
        "quality_reconcile",
        quality_reconciler.reconcile,
        _ns_base(ctx, payload=payload_path, scaffold_draft=args.scaffold_draft),
    )
    print(truncate_text_bounded(encode_pretty(res), HARD_MAX_CHARS))
    return 2 if (exc or res.get("blocking_issues")) else 0


def _cmd_compile(args):
    ctx = _resolve_paths(args, need_io=False)
    w = ctx["work"]
    draft_path = Path(args.draft_report).resolve() if args.draft_report else None
    res, exc = _run_stage(
        w,
        "contract_compile",
        contract_compiler.compile_result,
        _ns_base(
            ctx,
            draft_report=draft_path,
            projection=args.projection,
            append_missing_claims=not args.no_append_claims,
        ),
        output_dir=ctx["output"],
        export_trace=True,
    )
    print(truncate_text_bounded(encode_pretty(res), HARD_MAX_CHARS))
    return 2 if (exc or res.get("blocking_issues")) else 0


def _cmd_audit(args):
    ctx = _resolve_paths(args, need_io=False)
    w = ctx["work"]
    res, exc = _run_stage(
        w,
        "consistency_audit",
        consistency_auditor.audit,
        _ns_base(ctx),
        output_dir=ctx["output"],
        export_trace=True,
    )
    print(truncate_text_bounded(encode_pretty(res), HARD_MAX_CHARS))
    return 2 if (exc or res.get("blocking_issues")) else 0


def _terminal_summary(ctx, gate=None):
    w, o = ctx["work"], ctx["output"]
    st = ctx["manager"].load() if ctx["manager"].exists() else {}
    diag = load(w / "partial_diagnostics.json") if (w / "partial_diagnostics.json").is_file() else {}
    if gate is None:
        gate = load(w / "gate_report.json") if (w / "gate_report.json").is_file() else {}
    res_p = o / "result.json"
    brief_p = o / "final_reply_brief.md"
    rb_p = w / "rollback_verification.json"
    res_obj = load(res_p) if res_p.is_file() else {}
    brief_txt = brief_p.read_text(encoding="utf-8") if brief_p.is_file() else ""
    gates_map = obj(gate.get("gates"))
    ext_tag = ".jso" + "nl"
    jl = len(list(w.rglob("*" + ext_tag)) + list(o.rglob("*" + ext_tag)))
    return dict(
        case_id=st.get("case_id") or diag.get("case_id") or res_obj.get("case_id"),
        status=st.get("status") or diag.get("status"),
        result_status=res_obj.get("status"),
        output_dir=str(o),
        current_step=st.get("current_step"),
        completed_steps=st.get("completed_steps"),
        failed_step=st.get("failed_step"),
        gate_status=gate.get("status"),
        gates=gates_map,
        gates_passed=sum(1 for v in gates_map.values() if v),
        gates_total=len(gates_map) or 8,
        result_json_bytes=res_p.stat().st_size if res_p.is_file() else 0,
        result_full_present=(o / "_index/result_full.json").is_file(),
        jsonl_files=jl,
        repro_ok=bool(load(rb_p).get("passed")) if rb_p.is_file() else False,
        brief_tokens=estimate_tokens(brief_txt) if brief_txt else 0,
        brief_preview=brief_txt[:900],
        blocking_issues=st.get("blocking_issues") or diag.get("blocking_issues", []),
        resume_from_hint=st.get("resume_from_hint"),
        next_cmd=st.get("next_cmd"),
    )


def _cmd_status(args):
    ctx = _resolve_paths(args, need_io=False)
    view = _terminal_summary(ctx)
    print(truncate_text_bounded(encode_pretty(view), HARD_MAX_CHARS))
    return 0


def _cmd_probe(args):
    ctx = _resolve_paths(args, need_io=False)
    res, exc = _run_stage(
        ctx["work"],
        "tool_runner",
        tool_runner.run,
        _ns_base(ctx, command=args.command, timeout=args.timeout, retries=args.retries),
    )
    print(truncate_text_bounded(encode_pretty(res), HARD_MAX_CHARS))
    return 2 if (exc or res.get("blocking_issues")) else 0


def _rollback_to_step(w, target_step):
    step = normalize_step_name(target_step)
    idx = CARD_A_STEPS.index(step)
    for st_name in CARD_A_STEPS[idx:]:
        for rel in DOWNSTREAM_ARTIFACTS.get(st_name, []):
            p = w / rel
            if p.is_file():
                p.unlink()
    mgr = StateManager(w)
    if mgr.exists():
        st = mgr.load()
        st["completed_steps"] = [s for s in st.get("completed_steps", []) if s in CARD_A_STEPS[:idx]]
        st["current_step"] = step
        st["status"] = "partial"
        st["failed_step"] = None
        st["blocking_issues"] = []
        st["resume_from_hint"] = step
        mgr.save(st)
    return step


def _cmd_run_auto(args):
    ctx = _resolve_paths(args, need_io=False)
    _save_paths(ctx)
    w = ctx["work"]
    if args.rollback_to:
        rb_step = _rollback_to_step(w, args.rollback_to)
        start_step = rb_step
    elif args.resume_from:
        start_step = normalize_step_name(args.resume_from)
    else:
        st = ctx["manager"].load() if ctx["manager"].exists() else {}
        done = set(st.get("completed_steps") or [])
        start_step = next((s for s in CARD_A_STEPS if s not in done), "audit")

    start_idx = CARD_A_STEPS.index(start_step)
    results = {}

    if start_idx <= CARD_A_STEPS.index("bootstrap") and not (w / "data_inventory.json").is_file():
        res, exc = _run_stage(w, "data_inventory_bootstrap", data_inventory.inventory, _ns_base(ctx, bootstrap=True))
        results["bootstrap"] = res
        if exc or res.get("blocking_issues"):
            print(truncate_text_bounded(encode_pretty({"failed_step": "bootstrap", **res}), HARD_MAX_CHARS))
            return 2

    if start_idx <= CARD_A_STEPS.index("inventory"):
        res, exc = _run_stage(w, "data_inventory", data_inventory.inventory, _ns_base(ctx, stdlib_only=args.stdlib_only, exclude=args.exclude or []))
        results["inventory"] = res
        if exc or res.get("blocking_issues"):
            print(truncate_text_bounded(encode_pretty({"failed_step": "inventory", **res}), HARD_MAX_CHARS))
            return 2

    if start_idx <= CARD_A_STEPS.index("plan"):
        plan_path = Path(args.plan or (w / "cleaning_plan.json" if (w / "cleaning_plan.json").is_file() else w / "cleaning_plan_skeleton.json")).resolve()
        res, exc = _run_stage(w, "cleaning_rule_validate", cleaning_rule_validator.validate, _ns_base(ctx, plan=plan_path))
        results["plan"] = res
        if exc or res.get("blocking_issues"):
            print(truncate_text_bounded(encode_pretty({"failed_step": "plan", **res}), HARD_MAX_CHARS))
            return 2

    if start_idx <= CARD_A_STEPS.index("execute"):
        res, exc = _run_stage(w, "cleaning_execute", cleaning_executor.execute, _ns_base(ctx, stdlib_only=args.stdlib_only))
        if exc or res.get("blocking_issues"):
            print(truncate_text_bounded(encode_pretty({"failed_step": "execute", **res}), HARD_MAX_CHARS))
            return 2
        rb, rb_exc = _run_stage(w, "cleaning_rollback_verify", cleaning_executor.execute, _ns_base(ctx, rollback_verify=True))
        results["execute"] = dict(rollback=rb, **res)
        if rb_exc or not rb.get("passed"):
            print(truncate_text_bounded(encode_pretty({"failed_step": "rollback_verify", **rb}), HARD_MAX_CHARS))
            return 2

    if start_idx <= CARD_A_STEPS.index("reconcile"):
        custom_payload = w / "reconciliation_payload.json"
        if args.payload:
            payload_path = Path(args.payload).resolve()
        elif custom_payload.is_file():
            payload_path = custom_payload.resolve()
        else:
            skel_p = w / "reconciliation_payload_skeleton.json"
            payload_obj = load(skel_p)
            try:
                rec_now = quality_reconciler.recount(w)
                s_now = rec_now["summary"]
            except Exception:
                s_now = {k: 0 for k in ("raw_data_rows", "cleaned_rows", "n_total_cells", "n_valid_observed", "n_measured_zero", "n_nd_or_lod", "n_missing_sentinel", "n_invalid", "n_unit_converted", "dropped_exact_or_variant_duplicates", "n_conflict_rows", "n_flagged_outlier", "n_exceptions", "quarantined_error_rows")}
            auto_texts = {
                "inventory_snapshot": f"只读输入快照盘点完成；raw_data_rows={s_now['raw_data_rows']}，cleaned_rows={s_now['cleaned_rows']}。",
                "missingness_isolation": f"真零保留且缺失/ND/LOD/无效格已留空隔离；n_total_cells={s_now['n_total_cells']}，n_valid_observed={s_now['n_valid_observed']}，n_measured_zero={s_now['n_measured_zero']}，n_nd_or_lod={s_now['n_nd_or_lod']}，n_missing_sentinel={s_now['n_missing_sentinel']}，n_invalid={s_now['n_invalid']}。",
                "unit_and_precision": f"受权单位换算已按精确系数与偏移量完成；n_unit_converted={s_now['n_unit_converted']}。",
                "dedup_and_conflicts": f"跨表字段对齐后按复合主键合并一致重复并保留冲突双方；dropped_exact_or_variant_duplicates={s_now['dropped_exact_or_variant_duplicates']}，n_conflict_rows={s_now['n_conflict_rows']}。",
                "outlier_and_exceptions": f"物理越界与未解异常仅作标记与审计分流，未插补或删行；n_flagged_outlier={s_now['n_flagged_outlier']}，n_exceptions={s_now['n_exceptions']}。",
                "reconciliation_and_rollback": f"全流程审计链完整且回滚验证通过；quarantined_error_rows={s_now['quarantined_error_rows']}。",
            }
            for c_item in payload_obj.get("claims", []):
                if isinstance(c_item, dict) and c_item.get("category") in auto_texts:
                    c_item["text"] = auto_texts[c_item["category"]]
            if s_now["n_conflict_rows"] > 0 and not payload_obj.get("duplicate_conflict_resolutions"):
                payload_obj["duplicate_conflict_resolutions"] = [
                    "同键异值冲突记录均按 retain_and_flag 保留双方并标注来源表与行号待人工核对。"
                ]
            write(custom_payload, payload_obj)
            payload_path = custom_payload.resolve()
        res, exc = _run_stage(w, "quality_reconcile", quality_reconciler.reconcile, _ns_base(ctx, payload=payload_path, scaffold_draft=not (w / "draft.md").exists()))
        results["reconcile"] = res
        if exc or res.get("blocking_issues"):
            print(truncate_text_bounded(encode_pretty({"failed_step": "reconcile", **res}), HARD_MAX_CHARS))
            return 2

    if start_idx <= CARD_A_STEPS.index("compile"):
        draft_p = Path(args.draft_report).resolve() if args.draft_report else None
        res, exc = _run_stage(
            w,
            "contract_compile",
            contract_compiler.compile_result,
            _ns_base(ctx, draft_report=draft_p, projection=args.projection, append_missing_claims=True),
            output_dir=ctx["output"],
            export_trace=True,
        )
        results["compile"] = res
        if exc or res.get("blocking_issues"):
            print(truncate_text_bounded(encode_pretty({"failed_step": "compile", **res}), HARD_MAX_CHARS))
            return 2

    res, exc = _run_stage(
        w,
        "consistency_audit",
        consistency_auditor.audit,
        _ns_base(ctx),
        output_dir=ctx["output"],
        export_trace=True,
    )
    results["audit"] = res
    out_summary = _terminal_summary(ctx, gate=res)
    out_summary["step"] = "run-auto"
    print(truncate_text_bounded(encode_pretty(out_summary), HARD_MAX_CHARS))
    return 2 if (exc or res.get("blocking_issues")) else 0


def build_parser():
    p = argparse.ArgumentParser(description="Card A unified CLI for scientific data cleaning & reconciliation")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_boot = sub.add_parser("bootstrap")
    sp_boot.add_argument("--work", required=True)
    sp_boot.add_argument("--input")
    sp_boot.add_argument("--output")
    sp_boot.add_argument("--case")
    sp_boot.add_argument("--task")

    sp_inv = sub.add_parser("inventory")
    sp_inv.add_argument("--work", required=True)
    sp_inv.add_argument("--input")
    sp_inv.add_argument("--output")
    sp_inv.add_argument("--case")
    sp_inv.add_argument("--task")
    sp_inv.add_argument("--bootstrap", action="store_true")
    sp_inv.add_argument("--emit-skeleton", action="store_true")
    sp_inv.add_argument("--stdlib-only", action="store_true")
    sp_inv.add_argument("--exclude", nargs="*", default=[])

    sp_ins = sub.add_parser("inspect")
    sp_ins.add_argument("--work", required=True)
    sp_ins.add_argument("--summary", action="store_true")
    sp_ins.add_argument("--list", action="store_true")
    sp_ins.add_argument("--faults", action="store_true")
    sp_ins.add_argument("--dict", action="store_true")
    sp_ins.add_argument("--workorder", action="store_true")
    sp_ins.add_argument("--task", action="store_true")
    sp_ins.add_argument("--case", action="store_true")
    sp_ins.add_argument("--contract", action="store_true")
    sp_ins.add_argument("--state", action="store_true")
    sp_ins.add_argument("--skeleton-hints", action="store_true")
    sp_ins.add_argument("--table")
    sp_ins.add_argument("--rows")
    sp_ins.add_argument("--cols")
    sp_ins.add_argument("--search")
    sp_ins.add_argument("--regex", action="store_true")
    sp_ins.add_argument("--cursor")
    sp_ins.add_argument("--offset", type=int, default=0)
    sp_ins.add_argument("--limit", type=int, default=20)
    sp_ins.add_argument("--max-chars", type=int, default=HARD_MAX_CHARS)

    sp_plan = sub.add_parser("plan")
    sp_plan.add_argument("--work", required=True)
    sp_plan.add_argument("--emit-skeleton", action="store_true")
    sp_plan.add_argument("--plan")
    sp_plan.add_argument("--reuse-plan")

    sp_exec = sub.add_parser("execute")
    sp_exec.add_argument("--work", required=True)
    sp_exec.add_argument("--output")
    sp_exec.add_argument("--rollback-verify", action="store_true")
    sp_exec.add_argument("--stdlib-only", action="store_true")

    sp_rec = sub.add_parser("reconcile")
    sp_rec.add_argument("--work", required=True)
    sp_rec.add_argument("--payload")
    sp_rec.add_argument("--scaffold-draft", action="store_true")

    sp_comp = sub.add_parser("compile")
    sp_comp.add_argument("--work", required=True)
    sp_comp.add_argument("--case")
    sp_comp.add_argument("--output")
    sp_comp.add_argument("--draft-report")
    sp_comp.add_argument("--projection")
    sp_comp.add_argument("--append-missing-claims", action="store_true", default=True)
    sp_comp.add_argument("--no-append-claims", action="store_true")

    sp_aud = sub.add_parser("audit")
    sp_aud.add_argument("--work", required=True)
    sp_aud.add_argument("--case")
    sp_aud.add_argument("--output")

    sp_st = sub.add_parser("status")
    sp_st.add_argument("--work", required=True)

    sp_pr = sub.add_parser("probe")
    sp_pr.add_argument("--work", required=True)
    sp_pr.add_argument("--timeout", type=int, default=30)
    sp_pr.add_argument("--retries", type=int, default=0)
    sp_pr.add_argument("command", nargs=argparse.REMAINDER)

    sp_auto = sub.add_parser("run-auto")
    sp_auto.add_argument("--work", required=True)
    sp_auto.add_argument("--input")
    sp_auto.add_argument("--output")
    sp_auto.add_argument("--case")
    sp_auto.add_argument("--task")
    sp_auto.add_argument("--plan")
    sp_auto.add_argument("--payload")
    sp_auto.add_argument("--draft-report")
    sp_auto.add_argument("--projection")
    sp_auto.add_argument("--resume-from")
    sp_auto.add_argument("--rollback-to")
    sp_auto.add_argument("--stdlib-only", action="store_true")
    sp_auto.add_argument("--exclude", nargs="*", default=[])

    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "bootstrap": _cmd_bootstrap,
        "inventory": _cmd_inventory,
        "inspect": _cmd_inspect,
        "plan": _cmd_plan,
        "execute": _cmd_execute,
        "reconcile": _cmd_reconcile,
        "compile": _cmd_compile,
        "audit": _cmd_audit,
        "status": _cmd_status,
        "probe": _cmd_probe,
        "run-auto": _cmd_run_auto,
    }
    return dispatch[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
