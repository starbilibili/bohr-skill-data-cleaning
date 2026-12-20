"""Bounded read-only dataset & protocol inspector (<= 3200 chars, cursor-paginated)."""

from data_inventory import *
from harness_core.bounded_io import decode_cursor, encode_cursor


def inspect(a, w):
    inv = load(w / "data_inventory.json")
    ts = [t for t in inv["tables"] if not a.table or t["table_id"] == a.table]
    cap = max(1, min(HARD_MAX_CHARS, int(a.max_chars or HARD_MAX_CHARS)))

    if getattr(a, "summary", False):
        summary = dict(
            case_id=inv["case_id"],
            table_granularity=inv["table_granularity"],
            prohibit_imputation=inv.get("prohibit_imputation"),
            tables=[
                dict(table_id=t["table_id"], rows=t["raw_data_rows"], columns=t["columns"])
                for t in inv["tables"]
            ],
            blocking_issues=inv["blocking_issues"],
        )
        print(truncate_text_bounded(encode_compact(summary), max(1, cap - 1))[: max(0, cap - 1)])
        return dict(matches=len(summary["tables"]), page_sha256=signature(summary))

    if getattr(a, "state", False):
        mgr = StateManager(w)
        st = mgr.load() if mgr.exists() else {"status": "uninitialized"}
        print(truncate_text_bounded(encode_pretty(st), cap))
        return dict(matches=1, page_sha256=signature(st))

    if getattr(a, "skeleton_hints", False):
        hp = w / "skeleton_hints.json"
        hints = load(hp) if hp.is_file() else {}
        lines_out = []
        if hints:
            lines_out.append("CASE: " + str(hints.get("case_id")) + " | GRANULARITY: " + str(hints.get("table_granularity")) + " | PROHIBIT_IMPUTE: " + str(hints.get("prohibit_imputation")))
            for t in hints.get("tables", []):
                lines_out.append("TABLE " + t["table_id"] + " (" + str(t.get("encoding")) + ", " + str(t["raw_data_rows"]) + "r): " + ",".join(t["columns"]))
            lines_out.append("KEYS: " + encode_compact(hints.get("composite_key_candidates", [])) + " | DEDUP: keep=first|last|most_complete, conflict_action=retain_and_flag")
            lines_out.append("DICT_COLS: " + encode_compact(hints.get("dictionary_columns", {})))
            lines_out.append("CLAIMS_CATS: " + ",".join(hints.get("enum_reference", {}).get("claim_categories", [])))
            lines_out.append("SUMMARY_KEYS: " + ",".join(hints.get("summary_metric_keys", [])))
            lines_out.append("PAYLOAD_TYPES: unresolved_exceptions=['$audit']; duplicate_conflict_resolutions=['<key>: retain_and_flag'] (list[str], NO dict, NO bare nums); uncertainty=[str, qualitative or metric=val only]")
            utab = hints.get("unit_conversion_table") or {}
            lines_out.append("UNITS_CONC: " + encode_compact(utab.get("mass_concentration", {})))
            lines_out.append("UNITS_TEMP: " + encode_compact(utab.get("temperature", {})) + " offset_before_scale=" + encode_compact(hints.get("offset_before_scale", {})))
            for anc in hints.get("non_reference_anchors", [])[:16]:
                lines_out.append("ANCHOR " + anc["anchor"] + " (" + anc["role"] + "): " + anc["suggested_quote"][:95])
            skp = w / "cleaning_plan_skeleton.json"
            if skp.is_file():
                sk = load(skp)
                urs = ";".join(f"{u['column']}:{u['source_unit']}->{u['target_unit']}" for u in sk.get("unit_rules", []))[:160]
                lines_out.append(f"PREFILLED_PLAN: mappings={len(sk.get('column_mappings', []))} unit_rules={len(sk.get('unit_rules', []))} ({urs}) qc_rules={len(sk.get('qc_rules', []))} keys={sk.get('dedup_policy', {}).get('composite_key_fields', [])}")
            lines_out.append("HINTS_COMPLETE: plan skeleton prefilled; NEVER open $I/* raw files directly (sample rows only via: inspect --work $W --table T01 --rows 0:20); proceed directly to Turn 2 run-auto unless task overrides rules")
        else:
            lines_out.append("skeleton_hints.json not found; run data_inventory --emit-skeleton")
        if not a.offset and not getattr(a, "cursor", None) and not a.search and len("\n".join(lines_out)) < cap:
            rendered = "\n".join(lines_out)
            print(truncate_text_bounded(rendered, max(1, cap - 1))[: max(0, cap - 1)])
            return dict(matches=len(lines_out), has_more=False, next_cursor=None, page_sha256=signature(lines_out))
        res = paginate_items(
            lines_out,
            offset=a.offset,
            limit=min(50, max(1, a.limit)),
            max_chars=cap,
            cursor=getattr(a, "cursor", None),
            search=a.search,
            regex=a.regex,
            cmd_prefix="inspect --work $W --skeleton-hints",
        )
        print(truncate_text_bounded("\n".join(res["items"]) + (("\n" + res["next_cmd"]) if res.get("next_cmd") else ""), max(1, cap - 1))[: max(0, cap - 1)])
        return dict(matches=len(res["items"]), has_more=res["truncated"], next_cursor=res["next_cursor"], page_sha256=signature(res["items"]))

    if getattr(a, "contract", False):
        snap_case = next((w / x["snapshot"] for x in inv["assets"] if x["relpath"].endswith("case.json") and x["role"] == "qc_and_workorder"), None)
        case_obj = load(snap_case) if snap_case and snap_case.is_file() else {}
        notes = []
        schema = discover_output_contract(case_obj, notes)
        print(truncate_text_bounded(encode_pretty({"schema": schema, "notes": notes}), cap))
        return dict(matches=1, page_sha256=signature(schema))

    def items():
        if getattr(a, "task_view", False) or getattr(a, "case_view", False):
            case_aids = {x["asset_id"] for x in inv["assets"] if x["relpath"].endswith("case.json")}
            task_aids = {x["asset_id"] for x in inv["assets"] if x["relpath"].endswith("task.md")}
            for c in load_rule_chunks(w):
                if c["in_references"] or c["role"] != "workorder":
                    continue
                aid = c["anchor"].split(":", 1)[0].lstrip("[")
                is_case = aid in case_aids
                is_task = aid in task_aids
                if getattr(a, "case_view", False) and not getattr(a, "task_view", False) and not is_case:
                    continue
                if getattr(a, "task_view", False) and not getattr(a, "case_view", False) and not is_task:
                    continue
                if getattr(a, "task_view", False) and getattr(a, "case_view", False) and not (is_case or is_task):
                    continue
                for i in range(0, len(c["text"]), 380):
                    yield c["anchor"] + " " + c["text"][i : i + 380]
        elif a.dict or a.workorder:
            for c in load_rule_chunks(w):
                if not c["in_references"] and (a.dict if c["role"] == "dictionary" else a.workorder):
                    for i in range(0, len(c["text"]), 380):
                        yield c["anchor"] + " " + c["text"][i : i + 380]
        else:
            for t in ts:
                if a.faults:
                    for k, v in t["storage_fault_profile"].items():
                        yield [t["table_id"], k, v]
                elif a.list or not (a.table or a.search):
                    yield [t["table_id"], t["asset_id"], t["name"], t["raw_data_rows"], t["columns"]]
                else:
                    asset = next(x for x in inv["assets"] if x["asset_id"] == t["asset_id"])
                    rows = table_rows(w, asset, t)
                    lo, _, hi = (a.rows or ":").partition(":")
                    for i, r in enumerate(rows[int(lo or 0) : int(hi or len(rows))], int(lo or 0) + 1):
                        yield [
                            t["table_id"],
                            i,
                            {
                                k: scalar(v) if a.search else scalar(v)[:90]
                                for k, v in zip(t["columns"], r)
                                if not a.cols or k in a.cols.split(",")
                            },
                        ]

    cur_off = decode_cursor(getattr(a, "cursor", None))
    start_off = cur_off if cur_off is not None else max(0, a.offset)
    limit = min(50, max(1, a.limit))
    out = []
    offset = start_off
    more = False
    for v in items():
        s = encode_compact(v)
        if a.search and not re.search(a.search if a.regex else re.escape(a.search), s, re.I):
            continue
        if offset:
            offset -= 1
            continue
        if a.search and len(s) > 490:
            match = re.search(a.search if a.regex else re.escape(a.search), s, re.I)
            if match and match.start() > 300:
                s = s[:65] + " … " + s[match.start() - 50 :]
        piece = s[:490].encode("utf-8")[:690].decode("utf-8", "ignore")
        if piece != s:
            piece += "…"
        if len(out) >= limit or (
            out
            and (
                len("\n".join(out + [piece])) > cap - 28
            )
        ):
            more = True
            break
        out.append(piece)
    if more:
        next_off = start_off + len(out)
        next_cur = encode_cursor(next_off)
        out.append(f"--offset {next_off} --cursor {next_cur}")
    empty_msg = encode_compact({"retrieval_diagnostics": "no matches", "suggested_relaxations": "--list or remove filters"})
    print(truncate_text_bounded("\n".join(out) or empty_msg, max(1, cap - 1))[: max(0, cap - 1)])
    return dict(matches=len(out) - int(more), has_more=more, page_sha256=signature(out))


if __name__ == "__main__":
    sys.exit(cli("dataset_inspect", inspect))
