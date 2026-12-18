"""Reconcile serialized tables with raw snapshots, cell log and duplicate membership."""

from cleaning_executor import *


def readcsv(p):
    with p.open(encoding="utf8", newline="") as f:
        reader = csv.DictReader(f)
        return reader.fieldnames, list(reader)


def recount(w, o=None):
    roll = replay(w)
    inv = load(w / "data_inventory.json")
    plan, l = locked(w)
    audit = w / "_audit"
    log = readlines(audit / "row_changes.jsonl")
    execm = load(audit / "execution_metrics.json")
    clusters = load(audit / "duplicate_clusters.json")
    exceptions = load(audit / "unresolved_exceptions.json")
    rollback = load(w / "rollback_verification.json")
    require(
        rollback
        == dict(
            passed=True,
            restored_files=len(inv["assets"]),
            verified_changes=len(log),
            manifest_sha256=signature(roll),
        ),
        "rollback evidence",
    )
    byrow = defaultdict(dict)
    actions = {}
    before = Counter()
    after = Counter()
    units = Counter()
    for c in log:
        ref = f"{c['table_id']}:{c['orig_row_index']}"
        k = c["column_name"]
        require(k not in byrow[ref], "repeated log entry")
        byrow[ref][k] = c
        actions[ref] = c["row_action"]
        if c.get("kind") in ("number", "integer"):
            before[c["obs_flag"]] += 1
    drops = []
    conflicts = set()
    for group in clusters:
        if group["kind"] == "KEY_COLLISION_VALUE_CONFLICT":
            conflicts.update(group["members"])
        else:
            require(
                group["kept"] in group["members"] and actions[group["kept"]] == "kept",
                "missing representative",
            )
            drops.extend(v for v in group["members"] if v != group["kept"])
    require(
        sorted(drops) == sorted(k for k, v in actions.items() if v == "dropped_duplicate"),
        "duplicate conservation",
    )
    require(
        conflicts
        == {
            k
            for k, r in byrow.items()
            if "KEY_COLLISION_VALUE_CONFLICT" in (obj(r.get("_row_flag")).get("obs_flag") or "")
        },
        "conflict coverage",
    )
    base = o or w / "cleaned"
    sub = o / "cleaned_tables" if o else base
    hdr, allrows = readcsv(base / "cleaned_data.csv")
    merged = []
    metrics = {}
    values = defaultdict(list)
    counts = defaultdict(Counter)
    combined = []
    seen = set()
    for t in inv["tables"]:
        tid = t["table_id"]
        columns, rows = readcsv(sub / (tid + ".csv"))
        combined.extend(columns)
        mapped = mappings(plan, t)
        rules = {r["canonical_col"]: r for r in mapped.values()}
        require(
            set(rules)
            == {k for k in columns if not k.startswith("_") and not k.endswith(("__flag", "__unit"))},
            "column conservation",
        )
        ac = Counter(actions[f"{tid}:{i}"] for i in range(1, t["raw_data_rows"] + 1))
        stat = dict(
            raw_data_rows=t["raw_data_rows"],
            cleaned_rows=len(rows),
            dropped_exact_or_variant_duplicates=ac["dropped_duplicate"],
            quarantined_error_rows=ac["quarantined"],
        )
        require(stat == execm["tables"][tid] and ac["kept"] == len(rows), "row conservation")
        metrics[tid] = stat
        for row in rows:
            ref = tid + ":" + row["_orig_row_index"]
            require(
                row["_table_id"] == tid and ref not in seen and actions[ref] == "kept", "row identity"
            )
            seen.add(ref)
            entries = byrow[ref]
            require(
                row["_row_flag"] == (obj(entries.get("_row_flag")).get("obs_flag") or ""), "row flag"
            )
            for k, r in rules.items():
                c = entries[k]
                y = row[k]
                flag = row[k + "__flag"]
                require(
                    (y, flag, row.get(k + "__unit") or "")
                    == (c["cleaned_value"], c["obs_flag"], c["cleaned_unit"]),
                    "cell or unit mismatch",
                )
                if flag in (
                    "NOT_DETECTED",
                    "BELOW_LOD",
                    "MISSING_SENTINEL",
                    "INVALID_RAW_VALUE",
                    "UNKNOWN_UNIT",
                ):
                    require(y == "", "unjustified replacement")
                if c["kind"] not in ("number", "integer"):
                    continue
                group = k
                if r.get("by_metric"):
                    r = resolved(
                        r,
                        {
                            r["metric_column"]: entries[mapped[r["metric_column"]]["canonical_col"]][
                                "raw_value"
                            ]
                        },
                    )
                    group = k + " / " + r["metric"]
                after[flag] += 1
                counts[group][flag] += 1
                if flag in ("OK", "MEASURED_ZERO", "UNIT_CONVERTED") or flag.startswith("OUTLIER"):
                    x, inline = numeric(norm(c["raw_value"]), r)
                    src, dst = c["raw_unit"], c["cleaned_unit"]
                    f, g = factors(src, dst) if unit(src) != unit(dst) else (D(1), D(0))
                    with localcontext() as ctx:
                        ctx.prec = max(80, len(x.as_tuple().digits) + abs(x.adjusted()) + 60)
                        exact = x * f + g
                        require(exact == D(c["exact"]), "exact unit equation")
                        if r.get("precision_policy") == "fixed_decimals":
                            exact = exact.quantize(D(1).scaleb(-r["decimals"]))
                        require(exact == D(y), "unit precision")
                    if flag == "MEASURED_ZERO":
                        require(x == 0 and D(y) == 0, "false zero")
                    if src:
                        units[src + " → " + dst] += 1
                    if not flag.startswith("OUTLIER"):
                        values[group].append(D(y))
            merged.append({k: row.get(k) or "" for k in hdr})
    require(hdr == unique(combined) and merged == allrows, "combined CSV mismatch")
    totals = {k: sum(s[k] for s in metrics.values()) for k in next(iter(metrics.values()))}
    require(
        totals["raw_data_rows"] == len(allrows) + len(drops) + totals["quarantined_error_rows"],
        "merged equation",
    )

    def breakdown(c):
        return dict(
            n_total_cells=sum(c.values()),
            n_valid_observed=c["OK"] + c["MEASURED_ZERO"] + c["UNIT_CONVERTED"],
            n_nd_or_lod=c["NOT_DETECTED"] + c["BELOW_LOD"],
            n_missing_sentinel=c["MISSING_SENTINEL"],
            n_invalid=c["INVALID_RAW_VALUE"] + c["UNKNOWN_UNIT"],
            n_flagged_outlier=c["OUTLIER_PHYSICAL_BOUND"] + c["OUTLIER_STATISTICAL"],
        )

    stats = {}
    for k, c in counts.items():
        vs = values[k]
        b = breakdown(c)
        require(
            b["n_total_cells"] == sum(b.values()) - b["n_total_cells"]
            and len(vs) == b["n_valid_observed"],
            "partition",
        )
        stats[k] = dict(
            **b,
            min=str(min(vs)) if vs else None,
            median=str(median(vs)) if vs else None,
            max=str(max(vs)) if vs else None,
        )
    totals.update(
        breakdown(after),
        n_conflict_rows=len(conflicts),
        n_exceptions=len(exceptions),
        n_unit_converted=after["UNIT_CONVERTED"],
        n_measured_zero=after["MEASURED_ZERO"],
    )
    return dict(
        summary=totals,
        scope="observed_valid_cells_only_no_imputation_no_population_inference",
        tables=metrics,
        columns=stats,
        before_flags=dict(before),
        after_flags=dict(after),
        unit_counts=dict(units),
        conservation={
            k: True
            for k in (
                "rows",
                "columns",
                "missing_zero",
                "unit_precision",
                "duplicate_conflict_exceptions",
            )
        },
        rollback=rollback,
        cleaning_plan_sha256=l["cleaning_plan_sha256"],
        exec_sha256=signature(roll),
    )


COUNT_NOUN = (
    r"(?:rows?|cells?|records?|samples?|duplicates?|conflicts?|outliers?|exceptions?|"
    r"observations?|entries|columns?|counts?|missing|invalid|removed|cleaned|processed)"
)
COUNT_CN = (
    r"(?:行|条|列|单元格|记录|样本|重复|冲突|异常|缺失(?!哨兵|标记|码)|有效值|观测值|数据点|例)"
)
COUNT_VALUE = r"(?<![a-z0-9_])" + NUMBER
COUNT_CLAIM = re.compile(
    COUNT_VALUE + r"\s*(?:[个项次处组对]?\s*" + COUNT_CN
    + r"|(?:(?:valid|invalid|missing|duplicate|cleaned|raw|total|data)\s+)*" + COUNT_NOUN
    + r"(?![a-z_])|%)"
    + r"|(?<![a-z_])" + COUNT_NOUN + r"(?![a-z0-9_])\s*(?:is|are|of|total|count|[:=])?\s*\d+"
    + r"|(?:总计|合计|共处理|清洗后|删除|去重后|共计|行数|条数|列数|记录数|"
    + r"(?:重复|冲突|异常|缺失)(?:数|记录|行|率)?)\s*(?:为|有|共|了|[:=])?\s*\d+",
    re.I,
)


def verify_numbers(text, summary):
    # Check summary fields before allowing scientific parameters or identifiers.
    def check(m):
        k, v = m.groups()
        if k in summary:
            require(v and parse_num(v) == summary[k], "wrong metric " + m[0])
            return " "
        if not v or k.lower().endswith("_id") or k.lower() in ("missing_sentinel", "missing_value"):
            return m[0]
        require(
            k.lower() not in summary
            and not re.search(r"(?:^|_)(?:" + COUNT_NOUN + r"|total|rate|percent|n)(?:_|$)", k, re.I),
            "unsupported metric " + k,
        )
        return m[0]

    rest = re.sub(r"""[\x60"'“”‘’]|\*\*""", "", ANCHOR.sub(" ", norm(string(text))))
    rest = re.sub(
        r"(?<![a-zA-Z0-9_])([a-zA-Z_][a-zA-Z_0-9]*)\s*[:=]\s*(" + NUMBER + r"(?:,\d+)*)?",
        check,
        rest,
    )
    # Strip references and standards only after checking explicit assignments.
    rest = re.sub(
        r"\[[CR]\d+\]|第\s*\d+\s*行|rows?\s+#?\d+\s*(?:and|vs\.?|&)\s*(?:row\s*)?#?\d+"
        r"|(?<!\d)(?:\d{4}[-/]\d\d[-/]\d\d|v?\d+\.\d+\.\d+)(?!\d)"
        r"|(?<![a-z0-9_])(?:T\d+(?::\d+)?|A\d+|"
        r"UTF-\d+|GB18030|GB2312|ISO-\d+(?:-\d+)?|CP\d+|Latin-1|SHA-?\d+|"
        r"[a-z_]+\d[a-z0-9._:-]*)",
        " ",
        rest,
        flags=re.I,
    )
    # In a value comparison the first operand is not a count of conflicts.
    rest = re.sub(
        r"(?:冲突|conflicts?)\s*[:=]?\s*(?=" + NUMBER + r"\s*vs\.?\s*" + NUMBER + r")",
        "",
        rest,
        flags=re.I,
    )
    require(not COUNT_CLAIM.search(rest), "unanchored statistic: use summary metric=value")


def verify_payload(w, payload, m):
    require(
        not validate_against_contract(
            payload, load(ROOT / "schemas/reconciliation_payload.schema.json"), []
        ),
        "invalid payload shape",
    )
    require(
        obj(payload)
        and arr(payload.get("uncertainty"))
        and all(string(x) for x in payload["uncertainty"]),
        "uncertainty required",
    )
    exceptions = load(w / "_audit/unresolved_exceptions.json")
    declared = arr(payload.get("unresolved_exceptions"))
    require(
        all(x in declared for x in exceptions) or declared == ["$audit"], "unresolved exception omitted"
    )
    if m["summary"]["n_conflict_rows"]:
        require(arr(payload.get("duplicate_conflict_resolutions")), "conflicts need disposition")
    require(
        all(
            isinstance(x, str) and x.strip() for x in arr(payload.get("duplicate_conflict_resolutions"))
        ),
        "invalid conflict disposition",
    )
    claims = arr(payload.get("claims"))
    ids = set()
    cats = set()

    def numbers(d):
        require(isinstance(d, dict), "metric map expected")
        for k, v in d.items():
            require(k in m["summary"] and parse_num(v) == m["summary"][k], "wrong metric " + k)

    for r in [payload, *claims, obj(payload.get("contract_values"))]:
        for k in ("metrics", "numbers", "summary_claims"):
            if k in r:
                numbers(r[k])
        if "value" in r:
            require("metric" in r, "value without metric")
        if "metric" in r:
            numbers({r["metric"]: r.get("value")})
        numbers({k: v for k, v in r.items() if k in m["summary"]})
    for c in claims:
        cid = string(c.get("id"))
        require(
            re.fullmatch("C[0-9]+", cid)
            and cid not in ids
            and string(c.get("text"))
            and "\n" not in c["text"],
            "bad claim",
        )
        ids.add(cid)
        cats.add(c.get("category"))
        require(
            not any(
                (isinstance(v, (float, int)) or parse_num(v) != None)
                and k not in m["summary"]
                and k != "value"
                for k, v in c.items()
            ),
            "unanchored numeric claim",
        )
        evidence(w, c)
        verify_numbers(c["text"], m["summary"])
        for x in arr(c.get("anchors")):
            evidence(w, dict(anchor=x, quote=c["quote"]))
    require(cats == set(CATEGORIES), "six evidence categories required")
    for x in payload["uncertainty"] + arr(payload.get("duplicate_conflict_resolutions")):
        verify_numbers(x, m["summary"])
    return exceptions


def claim_line(c):
    return compact_anchors(
        f"[{c['id']}] {c['text']} {c['anchor']} " + " ".join(arr(c.get("anchors")))
    ).strip()


def grid(rows):
    if not rows:
        return "无\n"
    keys = unique(k for r in rows for k in r)

    def cell(v):
        if isinstance(v, dict):
            return "; ".join(f"{k}={cell(x)}" for k, x in v.items()) or "—"
        if isinstance(v, list):
            return "; ".join(cell(x) for x in v) or "—"
        return scalar(v)

    def line(items):
        return (
            "| " + " | ".join(cell(v).replace("|", "／").replace("\n", " ") for v in items) + " |\n"
        )

    return (
        line(keys) + line(["---"] * len(keys)) + "".join(line([r.get(k) for k in keys]) for r in rows)
    )


def snippet(m, payload):
    return (
        grid([dict(table=k, **v) for k, v in m["tables"].items()])
        + "\n"
        + grid([m["summary"]])
        + "\n"
        + "\n".join(map(claim_line, payload["claims"]))
        + "\n"
    )


def reconcile(a, w):
    payload = load(a.payload or w / "reconciliation_payload.json")
    m = recount(w)
    verify_payload(w, payload, m)
    if (w / "draft.md").exists():
        verify_numbers((w / "draft.md").read_text(), m["summary"])
    write(w / "verified_payload.json", payload)
    write(w / "reconciled_metrics.json", m)
    write(w / "verified_quality_snippet.md", snippet(m, payload))
    return dict(
        reconcile_sha256=signature(m),
        payload_sha256=signature(payload),
        payload_path=str((a.payload or w / "reconciliation_payload.json").resolve()),
        summary=m["summary"],
    )


if __name__ == "__main__":
    sys.exit(cli("quality_reconcile", reconcile))
