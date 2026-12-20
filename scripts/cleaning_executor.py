"""Deterministic transformation. No writes in build(), so audits can replay it."""

from cleaning_rule_validator import *
from data_inventory import decode, table_rows
from decimal import localcontext
from statistics import median, quantiles


def date_value(v, policy):
    def render(x):
        if policy == "UTC":
            if x.tzinfo is None:
                x = x.replace(tzinfo=dt.timezone.utc)
            return x.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z"), "OK"
        return x.date().isoformat(), "OK"

    if re.fullmatch(r"\d{4,5}", v):
        if len(v) == 4 and policy != "Excel-1900":
            return "", "INVALID_RAW_VALUE"
        return render(dt.datetime(1899, 12, 30) + dt.timedelta(days=int(v)))
    try:
        return render(dt.datetime.fromisoformat(v.replace("Z", "+00:00")))
    except ValueError:
        pass
    parts = re.split("[./-]", v)
    if len(parts) == 3 and all(i.isdigit() for i in parts):
        a, b, c = map(int, parts)
        if len(parts[0]) == 4:
            y, m, d = a, b, c
        elif len(parts[2]) == 4:
            if policy not in ("MDY", "DMY") and max(a, b) <= 12 and a != b:
                return v, "DATE_AMBIGUOUS_ORDER"
            y = c
            m, d = (b, a) if policy == "DMY" or (not policy and a > 12) else (a, b)
        else:
            return "", "INVALID_RAW_VALUE"
        try:
            return render(dt.datetime(y, m, d))
        except ValueError:
            pass
    return "", "INVALID_RAW_VALUE"


def numeric(v, r):
    number = NUMBER
    if r.get("decimal_comma"):
        v = v.replace(",", ".")
    elif r.get("thousands_comma") and "," in v:
        number = r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:[eE][+-]?\d+)?"
    match = re.fullmatch("(" + number + r")\s*([a-zA-Zμ°%][\w°%·/^* .-]*)?", v)
    if not match:
        return None, ""
    return parse_num(match[1].replace(",", "")), match[2] or ""


def transform(x, f, g, r):
    f, g = D(f), D(g)
    with localcontext() as ctx:
        ctx.prec = max(28, len(x.as_tuple().digits) + len(f.as_tuple().digits) + abs(x.adjusted()) + 40)
        y = x * f + g if g else x * f
        exact = format(y, "f")
        if r.get("precision_policy") == "fixed_decimals":
            y = y.quantize(D(1).scaleb(-r["decimals"]))
        return format(y, "f"), exact


def resolved(r, record):
    if not r.get("by_metric"):
        return r
    metric = norm(record.get(r["metric_column"]))
    require(metric in r["by_metric"], "unmapped metric " + metric)
    return dict({**r, **r["by_metric"][metric]}, metric=metric)


def cell(p, r, raw, record):
    k = r["canonical_col"]
    v = norm(raw)
    kind = r.get("type") or "text"
    src = norm(record.get(r.get("unit_column"))) or norm(r.get("source_unit"))
    dst = r.get("target_unit") or src
    if kind in ("text", "id"):
        return v, "OK" if v else "MISSING_SENTINEL", "", "", v
    flag = "MISSING_SENTINEL" if (kind in ("number", "integer", "date") and v == "Na") else missing(v)
    for rule in p["missing_rules"]:
        if rule.get("column") in (None, k) and v.casefold() in [
            norm(x).casefold() for x in arr(rule.get("tokens"))
        ]:
            flag = rule["obs_flag"]
    if flag and flag != "MEASURED_ZERO":
        return "", flag, src, dst, ""
    if kind == "date":
        value, status = date_value(v, r.get("date_policy"))
        return value, status, "", "", value
    x, inline = numeric(v, r)
    if x is None or (kind == "integer" and x != x.to_integral_value()):
        return "", "INVALID_RAW_VALUE", src, dst, ""
    if (
        inline
        and r.get("unit_column")
        and record.get(r["unit_column"])
        and unit(inline) != unit(record[r["unit_column"]])
    ):
        return "", "UNKNOWN_UNIT", inline, dst, ""
    src = inline or src or dst
    if missing(str(x)) == "MISSING_SENTINEL":
        return "", "MISSING_SENTINEL", src, dst, ""
    changed = unit(src) != unit(dst)
    if changed and not any(
        u["column"] == k
        and u.get("metric") in (None, r.get("metric"))
        and unit(u["source_unit"]) == unit(src)
        and unit(u["target_unit"]) == unit(dst)
        for u in p["unit_rules"]
    ):
        return "", "UNKNOWN_UNIT", src, dst, ""
    f, g = factors(src, dst) if changed else (D(1), D(0))
    y, exact = transform(x, f, g, r)
    return (
        y,
        "MEASURED_ZERO" if x == 0 and D(y) == 0 else "UNIT_CONVERTED" if changed else "OK",
        src,
        dst,
        exact,
    )


def keypart(v):
    return re.sub(r"[\W_]+", "", norm(v).casefold())


def compare(c):
    value = c["exact"]
    if not value:
        return (c["obs_flag"], norm(c["raw_value"]).casefold())
    if c["kind"] in ("number", "integer"):
        return D(value)
    return value.casefold()


def annotate(records, p):
    for rule in sorted(p["qc_rules"], key=lambda r: r["kind"]):
        col = rule["column"]
        selected = [
            (row, row["cells"][col])
            for row in records
            if col in row["cells"]
            and rule.get("metric") == row["cells"][col].get("metric")
            and row["cells"][col]["obs_flag"] in ("OK", "MEASURED_ZERO", "UNIT_CONVERTED")
        ]
        lo, hi = parse_num(rule.get("min")), parse_num(rule.get("max"))
        flag = "OUTLIER_PHYSICAL_BOUND"
        if rule["kind"] == "statistical_outlier":
            xs = [D(c["exact"]) for _, c in selected]
            if len(xs) < 4:
                continue
            if rule["method"] == "MAD":
                m = median(xs)
                span = median([abs(x - m) for x in xs]) * D("4.4478")
                if not span:
                    continue
                lo, hi = m - span, m + span
            else:
                q1, _, q3 = quantiles(xs, method="inclusive")
                span = D("1.5") * (q3 - q1)
                lo, hi = q1 - span, q3 + span
            flag = "OUTLIER_STATISTICAL"
        for row, c in selected:
            x = D(c["exact"])
            if (lo != None and x < lo) or (hi != None and x > hi):
                c["obs_flag"] = flag
                if rule["action"] == "quarantine_with_audit":
                    row["action"] = "quarantined"


def cluster(records, policy):
    groups = defaultdict(list)
    clusters = []
    keys = policy["composite_key_fields"]
    if not keys:
        return []
    for row in records:
        cs = row["cells"]
        if not set(keys) <= cs.keys():
            continue
        key = [
            keypart(cs[k]["cleaned_value"])
            if cs[k]["kind"] not in ("number", "integer")
            else str(D(cs[k]["exact"]).normalize())
            if cs[k]["exact"]
            else ""
            for k in keys
        ]
        if not all(key) or any(
            cs[k]["obs_flag"] not in ("OK", "MEASURED_ZERO", "UNIT_CONVERTED") for k in keys
        ):
            row["flags"].append("INCOMPLETE_KEY")
            continue
        if any(missing(cs[k]["cleaned_value"]) not in ("", "MEASURED_ZERO") for k in keys):
            row["flags"].append("INCOMPLETE_KEY")
            continue
        row["row_key"] = encode_compact(key)
        scope = tuple(sorted(cs)) if policy.get("union_aligned_tables") else row["table_id"]
        if row["action"] != "quarantined":
            groups[(scope, tuple(key))].append(row)
    for (_, key), group in groups.items():
        if len(group) < 2:
            continue
        variants = defaultdict(list)
        for row in group:
            sig = tuple(
                (k, compare(c), c["cleaned_unit"])
                for k, c in sorted(row["cells"].items())
                if k not in keys
            )
            variants[(sig, tuple(row["overflow"]))].append(row)
        for rows in variants.values():
            if len(rows) < 2:
                continue
            strategy = policy.get("keep_strategy")
            keep = (
                rows[-1]
                if strategy == "last"
                else max(rows, key=lambda r: sum(bool(c["cleaned_value"]) for c in r["cells"].values()))
                if strategy == "most_complete"
                else rows[0]
            )
            for r in rows:
                if r is not keep:
                    r["action"] = "dropped_duplicate"
            clusters.append(
                dict(
                    kind="duplicate_format_or_unit_variant",
                    key=key,
                    kept=keep["id"],
                    members=[r["id"] for r in rows],
                )
            )
        if len(variants) > 1:
            for r in group:
                r["flags"].append("KEY_COLLISION_VALUE_CONFLICT")
            clusters.append(
                dict(kind="KEY_COLLISION_VALUE_CONFLICT", key=key, members=[r["id"] for r in group])
            )
    return clusters


def build(w):
    m = verify(w, False)
    p, l = locked(w)
    inv = load(w / "data_inventory.json")
    records = []
    headers = {}
    types = {}
    aud = []
    exceptions = []
    assets = {x["asset_id"]: x for x in m["assets"]}
    for t in inv["tables"]:
        tid = t["table_id"]
        asset = assets[t["asset_id"]]
        rows = table_rows(w, asset, t)
        names = t["columns"]
        mapping = mappings(p, t)
        headers[tid] = ["_table_id", "_orig_row_index", "_row_flag"]
        for raw in names:
            r = mapping[raw]
            k = r["canonical_col"]
            types[k] = r.get("type") or "text"
            headers[tid] += [k, k + "__flag"]
            if r.get("target_unit") or r.get("source_unit") or r.get("by_metric"):
                headers[tid].append(k + "__unit")
        for i, values in enumerate(rows, 1):
            flags = []
            n = len(names)
            if len(values) != n:
                flags.append("RAGGED_SHORT_ROW" if len(values) < n else "RAGGED_EXTRA_COLS")
            record = dict(zip(names, values))
            cells = {}
            for raw in names:
                r = resolved(mapping[raw], record)
                k = r["canonical_col"]
                original = scalar(record.get(raw))
                y, flag, src, dst, exact = cell(p, r, original, record)
                cells[k] = dict(
                    column_name=k,
                    raw_column=raw,
                    kind=types[k],
                    raw_value=original,
                    cleaned_value=y,
                    raw_unit=src,
                    cleaned_unit=dst,
                    obs_flag=flag,
                    exact=exact,
                    rule_id=r.get("rule_id") or raw,
                    rationale=r.get("rationale") or r.get("anchor"),
                )
                if r.get("metric"):
                    cells[k]["metric"] = r["metric"]
            for raw in names:
                r = mapping[raw]
                uc = r.get("unit_column")
                if not uc:
                    continue
                value = cells[r["canonical_col"]]
                if value["obs_flag"] in ("UNKNOWN_UNIT", "INVALID_RAW_VALUE"):
                    continue
                unit_cell = cells[mapping[uc]["canonical_col"]]
                if unit_cell["cleaned_value"]:
                    unit_cell.update(cleaned_value=value["cleaned_unit"], exact=value["cleaned_unit"])
            records.append(
                dict(
                    table_id=tid,
                    orig_row_index=i,
                    id=f"{tid}:{i}",
                    flags=flags,
                    overflow=values[n:],
                    cells=cells,
                    row_key="",
                    action="kept",
                )
            )
    annotate(records, p)
    clusters = cluster(records, p["dedup_policy"])
    outputs = defaultdict(list)
    quarantine = []
    stats = {}
    for tid in headers:
        stats[tid] = dict(
            raw_data_rows=0,
            cleaned_rows=0,
            dropped_exact_or_variant_duplicates=0,
            quarantined_error_rows=0,
        )
    for r in records:
        tid = r["table_id"]
        idx = r["orig_row_index"]
        action = r["action"]
        f = "|".join(r["flags"])
        row = dict(_table_id=tid, _orig_row_index=idx, _row_flag=f)
        base = dict(
            table_id=tid, orig_row_index=idx, row_key=r["row_key"], row_action=action, reversible=True
        )
        for k, c in r["cells"].items():
            flag = c["obs_flag"]
            row[k] = c["cleaned_value"]
            row[k + "__flag"] = flag
            if k + "__unit" in headers[tid]:
                row[k + "__unit"] = c["cleaned_unit"]
            aud.append(
                dict(
                    change_id=len(aud) + 1,
                    **base,
                    **c,
                    action_type="CLEANED"
                    if flag == "OK" and (c["raw_value"] != row[k] or c["raw_column"] != k)
                    else flag,
                )
            )
            if flag.startswith("OUTLIER") or flag in (
                "DATE_AMBIGUOUS_ORDER",
                "UNKNOWN_UNIT",
                "INVALID_RAW_VALUE",
            ):
                exceptions.append(dict(row=r["id"], column=k, flag=flag))
        if f or action != "kept":
            aud.append(
                dict(
                    change_id=len(aud) + 1,
                    **base,
                    column_name="_row_flag",
                    raw_value=encode_compact(r["overflow"]),
                    cleaned_value=f,
                    raw_unit="",
                    cleaned_unit="",
                    obs_flag=f,
                    action_type=action,
                    rule_id="row",
                    rationale="shape, QC or composite key",
                )
            )
        exceptions.extend(dict(row=r["id"], column="_row_flag", flag=x) for x in r["flags"])
        stats[tid]["raw_data_rows"] += 1
        stats[tid][
            dict(
                kept="cleaned_rows",
                dropped_duplicate="dropped_exact_or_variant_duplicates",
                quarantined="quarantined_error_rows",
            )[action]
        ] += 1
        if action == "kept":
            outputs[tid].append(row)
        if action == "quarantined":
            quarantine.append(row)
    allkeys = unique(k for cols in headers.values() for k in cols)
    files = {"cleaned/" + tid + ".csv": csv_text(outputs[tid], hdr) for tid, hdr in headers.items()}
    files["cleaned/cleaned_data.csv"] = csv_text([r for tid in headers for r in outputs[tid]], allkeys)
    files["_audit/row_changes.json"] = aud
    files["_audit/duplicate_clusters.json"] = clusters
    files["_audit/quarantine.csv"] = csv_text(quarantine, allkeys)
    files["_audit/unresolved_exceptions.json"] = exceptions
    files["_audit/execution_metrics.json"] = dict(
        tables=stats,
        types=types,
        cleaning_plan_sha256=l["cleaning_plan_sha256"],
        rules_sha256=l["rules_sha256"],
        audit_sha256=signature(aud),
        issues=len(exceptions),
    )
    return files


def manifest(w, files):
    return dict(
        snapshot_manifest_sha256=hashfile(w / "snapshot_manifest.json"),
        files={k: digest((s if isinstance(s, str) else encode_pretty(s)).encode()) for k, s in files.items()},
    )


def replay(w):
    files = build(w)
    m = manifest(w, files)
    require(m == load(w / "rollback_manifest.json"), "rollback manifest mismatch")
    for k, h in m["files"].items():
        require(hashfile(w / k) == h, "replay mismatch " + k)
    return m


def execute(a, w):
    if a.rollback_verify:
        write(w / "rollback_verification.json", dict(passed=False))
        m = verify(w)
        roll = replay(w)
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            for x in m["assets"]:
                dst = root / x["relpath"]
                require(dst.resolve().is_relative_to(root), "unsafe restore path")
                write(dst, (w / x["snapshot"]).read_bytes())
                require(hashfile(dst) == x["sha256"], "restore hash mismatch")
        log = readlines(w / "_audit/row_changes.json")
        require(
            all({"raw_value", "raw_unit"} <= r.keys() and r["reversible"] for r in log),
            "irreversible change",
        )
        result = dict(
            passed=True,
            restored_files=len(m["assets"]),
            verified_changes=len(log),
            manifest_sha256=signature(roll),
        )
        write(w / "rollback_verification.json", result)
        return result
    files = build(w)
    for path, s in files.items():
        write(w / path, s)
    roll = manifest(w, files)
    write(w / "rollback_manifest.json", roll)
    sync_state(
        w,
        step="execute",
        status="in_progress",
        failed_step=None,
        blocking_issues=[],
        resume_from_hint="reconcile",
        next_cmd='python3 -B "$S/scripts/skill_runner.py" reconcile --work "$W" --payload "$W/reconciliation_payload.json"',
        artifacts={"rollback_manifest": "rollback_manifest.json", "metrics": "_audit/execution_metrics.json"},
    )
    return dict(exec_sha256=signature(roll), **files["_audit/execution_metrics.json"])


if __name__ == "__main__":
    sys.exit(cli("cleaning_execute", execute))
