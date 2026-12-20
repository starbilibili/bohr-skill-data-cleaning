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
    log = readlines(audit / "row_changes.json")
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
                    f, g = factors_exact(src, dst) if unit(src) != unit(dst) else (Fraction(1), Fraction(0))
                    with localcontext() as ctx:
                        exact = exact_linear_decimal(x, f, g, min_prec=28)
                        ctx.prec = max(80, len(exact.as_tuple().digits) + abs(exact.adjusted()) + 20)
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
    metric_keys = next(iter(metrics.values()), ("raw_data_rows", "cleaned_rows", "dropped_exact_or_variant_duplicates", "quarantined_error_rows"))
    totals = {k: sum(s[k] for s in metrics.values()) for k in metric_keys}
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
    COUNT_VALUE
    + r"\s*(?:[个项次处组对]?\s*"
    + COUNT_CN
    + r"|(?:(?:valid|invalid|missing|duplicate|cleaned|raw|total|data)\s+)*"
    + COUNT_NOUN
    + r"(?![a-z_]))"
    + r"|(?<![a-z_])"
    + COUNT_NOUN
    + r"(?![a-z0-9_])\s*(?:is|are|of|total|count|[:=])?\s*\d+"
    + r"|(?:总计|合计|共处理|清洗后|删除|去重后|共计|行数|条数|列数|记录数|"
    + r"(?:重复|冲突|异常|缺失)(?:数|记录|行|率)?)\s*(?:为|有|共|了|[:=])?\s*\d+",
    re.I,
)
_UNIT_TOKEN_RX = re.compile(
    r"(?<![a-z0-9_])"
    + NUMBER
    + r"\s*(?:mg/l|ug/ml|μg/ml|µg/ml|ug/l|ng/ml|ng/l|mg/ml|ppb|ppm|mol/l|mmol/l|umol/l|nmol/l|"
    r"degc|degf|°c|℃|°f|℉|k|kg|g|mg|ug|ng|km|m|cm|mm|um|nm|days?|weeks?|hours?|years?|min|s)(?![a-z0-9_])",
    re.I,
)
_SCI_STAT_RX = re.compile(
    r"(?i)(?:\b(?:p|q|r2?|auc|or|rr|hr|smd|md|sd|se|iqr|i2|lod|loq|ci)\s*(?:<=|>=|<|>|=|:)\s*"
    + NUMBER
    + r"(?:\s*[-–—~至,]\s*"
    + NUMBER
    + r")?%?)"
    + r"|(?:\b(?:or|rr|hr|auc|smd|md|sd|iqr)\s+"
    + NUMBER
    + r")"
    + r"|(?:"
    + NUMBER
    + r"\s*%\s*(?:ci|置信区间|confidence\s+interval|误差|偏差|回收率|阈值|差异|水平)?)"
    + r"|(?<!\d)(?:19|20)\d{2}\s*(?:[-–—至]|vs\.?)\s*(?:19|20)\d{2}(?!\d)"
    + r"|(?<!\d)(?:19|20)\d{2}(?:\s*年)?(?!\d)",
    re.I,
)
_LOCAL_SUBJECT_RX = re.compile(
    r"(?<![A-Za-z0-9_])(?:(?:表|样本|表格|文件|资产)\s*)?(?:T\d+(?::\d+)?|A\d+|S[-_]?\d+|C\d+)(?![A-Za-z0-9_])",
    re.I,
)
_GLOBAL_SCOPE_RX = re.compile(r"全局|总体|整体|全部|总计|汇总|合计|总数|总量|全表|overall|global|total|summary", re.I)
_CLAUSE_SPLIT_RX = re.compile(r"[。；;!?！？\n]")
_SAFE_PARAM_KEYS = frozenset({"p", "q", "r", "r2", "lod", "loq", "auc", "or", "rr", "hr", "sd", "se", "iqr", "i2", "ci", "t", "z", "f", "df", "alpha", "beta"})
_CONTEXT_N_RX = re.compile(r"原文|引句|文献|参考|对照|样本|分组|表|T\d+|S[-_]?\d+|A\d+|quote|source|study|group|arm", re.I)


def without_quotes(text, quotes):
    out = string(text)
    for qt in quotes or ():
        qt = string(qt)
        if qt and not qt.isdigit():
            pat = (r"(?<!\d)" if qt[0].isdigit() else "") + re.escape(qt) + (r"(?!\d)" if qt[-1].isdigit() else "")
            out = re.sub(pat, " ", out)
    return out


def extract_verified_numbers(texts, quotes=()):
    nums = set()
    for src in [*(texts or ()), *(quotes or ())]:
        for m in re.findall(NUMBER, string(src)):
            p = parse_num(m)
            if p is not None:
                nums.add(p)
                nums.add(str(m))
    return nums


def verify_numbers(text, summary, quotes=(), verified=()):
    raw_text = norm(string(text))
    if not raw_text or not re.search(r"\d", raw_text):
        return
    stripped = without_quotes(raw_text, quotes)
    rest = re.sub(r"[\x60\"“”‘’]|\*\*", "", ANCHOR.sub(" ", stripped))
    rest = rest.replace(chr(39), "")
    verified_set = set(verified or ())
    for qt in quotes or ():
        qs = string(qt)
        if qs.isdigit():
            verified_set.add(qs)
            p = parse_num(qs)
            if p is not None:
                verified_set.add(p)

    def check(m):
        k, v = m.groups()
        if k in summary:
            require(v and parse_num(v) == summary[k], "wrong metric " + m[0])
            return " "
        kl = k.lower()
        if not v or kl.endswith("_id") or kl in ("missing_sentinel", "missing_value"):
            return m[0]
        if kl in _SAFE_PARAM_KEYS:
            return " "
        if kl == "n":
            pv = parse_num(v)
            if (pv is not None and pv in verified_set) or v in verified_set or _CONTEXT_N_RX.search(raw_text):
                return " "
        require(
            kl not in summary
            and not re.search(r"(?:^|_)(?:" + COUNT_NOUN + r"|total|rate|percent|n)(?:_|$)", k, re.I),
            "unsupported metric " + k,
        )
        return m[0]

    rest = re.sub(
        r"(?<![a-zA-Z0-9_])([a-zA-Z_][a-zA-Z_0-9]*)\s*[:=]\s*(" + NUMBER + r"(?:,\d+)*)?",
        check,
        rest,
    )
    rest = re.sub(
        r"\[[CR]\d+\]|第\s*[\d、,，]+\s*[行章条项步]|rows?\s+#?\d+\s*(?:and|vs\.?|&)\s*(?:row\s*)?#?\d+"
        r"|(?<![A-Za-z0-9_])Step\s*\d+(?![A-Za-z0-9_])"
        r"|(?<=[;；])\s*\d{1,3}\.\s+|(?:^|(?<=[;；\s]))\d{1,2}\)\s+"
        r"|(?<!\d)(?:\d{4}[-/]\d\d?[-/]\d\d?|\d{4}年\d{1,2}月(?:\d{1,2}日?)?|v?\d+\.\d+\.\d+)(?!\d)"
        r"|(?<![a-z0-9_])(?:T\d+(?::\d+)?|A\d+|S[-_]?\d+|"
        r"UTF-\d+|GB18030|GB2312|ISO-\d+(?:-\d+)?|CP\d+|Latin-1|SHA-?\d+|"
        r"[a-z_]+\d[a-z0-9._:-]*)",
        " ",
        rest,
        flags=re.I,
    )
    rest = re.sub(
        r"(?:冲突|conflicts?)\s*[:=]?\s*(?=" + NUMBER + r"\s*vs\.?\s*" + NUMBER + r")",
        "",
        rest,
        flags=re.I,
    )
    rest = _SCI_STAT_RX.sub(" ", rest)
    rest = _UNIT_TOKEN_RX.sub(" ", rest)
    for clause in _CLAUSE_SPLIT_RX.split(rest):
        if not clause.strip():
            continue
        if _LOCAL_SUBJECT_RX.search(raw_text) and not _GLOBAL_SCOPE_RX.search(clause):
            if re.match(r"^\s*(?:且|而|仅|其中)?\s*(?:表|样本|T\d+|A\d+|S[-_]?\d+)", clause.strip(), re.I):
                continue
        m = COUNT_CLAIM.search(clause)
        if m:
            num_m = re.search(NUMBER, m.group(0))
            if num_m:
                pv = parse_num(num_m.group(0))
                if pv is not None and pv in verified_set and not _GLOBAL_SCOPE_RX.search(clause):
                    continue
            raise ValueError("unanchored statistic: use summary metric=value")


def _claim_citations(w, c, acc):
    refs = []
    if c.get("anchor"):
        refs.append(dict(anchor=c.get("anchor"), quote=c.get("quote"), availability=c.get("availability", "fulltext")))
    for x in arr(c.get("anchors")):
        if isinstance(x, dict):
            refs.append(x)
        else:
            refs.append(dict(anchor=x, quote=c.get("quote"), availability="fulltext"))
    for ref in arr(c.get("citations")):
        if isinstance(ref, dict):
            refs.append(ref)
    valid_texts = []
    valid_quotes = []
    has_primary_valid = False
    cid_lbl = c.get("id", "?")
    for idx, ref in enumerate(refs):
        avail = string(ref.get("availability") or "fulltext").lower()
        is_partial_ref = avail in ("metadata_only", "abstract_only", "unextractable")
        try:
            chunk = find_evidence_chunk(w, ref)
            valid_texts.append(chunk["text"])
            if string(ref.get("quote")):
                valid_quotes.append(string(ref.get("quote")))
            if not is_partial_ref:
                has_primary_valid = True
        except ValueError as e:
            if is_partial_ref and has_primary_valid:
                continue
            if is_partial_ref and any(
                r2 is not ref and string(r2.get("availability") or "fulltext").lower() not in ("metadata_only", "abstract_only", "unextractable")
                for r2 in refs
            ):
                continue
            acc.add(
                "EVIDENCE_GROUNDING_ERROR",
                str(e),
                path=f"$.claims[{cid_lbl}]",
                fix_hint="Use an anchor and verbatim quote from $W/skeleton_hints.json non_reference_anchors.",
            )
    if refs and not valid_texts and not acc.has_errors:
        acc.add(
            "EVIDENCE_GROUNDING_ERROR",
            "no valid citation for claim " + string(cid_lbl),
            path=f"$.claims[{cid_lbl}]",
            fix_hint="Provide at least one verifiable non-reference anchor and verbatim quote.",
        )
    return valid_texts, valid_quotes


def verify_payload(w, payload, m):
    acc = ErrorAccumulator("quality_reconcile")
    schema_errs = validate_against_contract(
        payload, load(ROOT / "schemas/reconciliation_payload.schema.json"), []
    )
    if schema_errs:
        acc.add("INVALID_PAYLOAD_SHAPE", "invalid payload shape: " + "; ".join(schema_errs[:3]), path="$", fix_hint="Match reconciliation_payload.schema.json structure.")
    if not (obj(payload) and arr(payload.get("uncertainty")) and all(string(x) for x in payload.get("uncertainty") or [])):
        acc.add("UNCERTAINTY_REQUIRED", "uncertainty required", path="$.uncertainty", fix_hint="Add non-empty uncertainty strings describing boundaries.")
    exceptions = load(w / "_audit/unresolved_exceptions.json")
    declared = arr(payload.get("unresolved_exceptions")) if isinstance(payload, dict) else []
    if not (all(x in declared for x in exceptions) or declared == ["$audit"]):
        acc.add("UNRESOLVED_EXCEPTION_OMITTED", "unresolved exception omitted", path="$.unresolved_exceptions", fix_hint="Set unresolved_exceptions to [$audit] or list all audit exceptions.")
    if isinstance(payload, dict):
        if m["summary"]["n_conflict_rows"] and not arr(payload.get("duplicate_conflict_resolutions")):
            acc.add("CONFLICT_DISPOSITION_REQUIRED", "conflicts need disposition", path="$.duplicate_conflict_resolutions", fix_hint="Describe how key collisions are retained and flagged.")
        if not all(isinstance(x, str) and x.strip() for x in arr(payload.get("duplicate_conflict_resolutions"))):
            acc.add("INVALID_CONFLICT_DISPOSITION", "invalid conflict disposition", path="$.duplicate_conflict_resolutions", fix_hint="Use non-empty strings in duplicate_conflict_resolutions.")
    claims = arr(payload.get("claims")) if isinstance(payload, dict) else []
    if isinstance(payload, dict):
        from harness_core.bootstrap_skeleton import has_placeholder_guard
        ph_hits = has_placeholder_guard(payload)
        if ph_hits:
            acc.add("PLACEHOLDER_IN_PAYLOAD", "placeholder token in payload: " + ", ".join(ph_hits[:4]), path="$", fix_hint="Replace all TODO/TBD/FIXME markers with verified statements.")
    ids = set()
    cats = set()

    def numbers(d, path="$"):
        if not isinstance(d, dict):
            acc.add("METRIC_MAP_EXPECTED", "metric map expected", path=path, fix_hint="Provide dict mapping summary metric names to exact values.")
            return
        for k, v in d.items():
            if not (k in m["summary"] and parse_num(v) == m["summary"][k]):
                acc.add("WRONG_METRIC", "wrong metric " + str(k), path=path + "." + str(k), fix_hint="Use exact value from reconciled_metrics.json summary.")

    if isinstance(payload, dict):
        for r in [payload, *claims, obj(payload.get("contract_values"))]:
            if not isinstance(r, dict):
                continue
            for k in ("metrics", "numbers", "summary_claims"):
                if k in r:
                    numbers(r[k], "$." + k)
            if "value" in r and "metric" not in r:
                acc.add("VALUE_WITHOUT_METRIC", "value without metric", path="$", fix_hint="Include metric key alongside value.")
            if "metric" in r:
                numbers({r["metric"]: r.get("value")})
            numbers({k: v for k, v in r.items() if k in m["summary"]})

    all_quotes = []
    all_texts = []
    for idx, c in enumerate(claims):
        if not isinstance(c, dict):
            acc.add("BAD_CLAIM", "bad claim", path=f"$.claims[{idx}]", fix_hint="Each claim must be a JSON object.")
            continue
        cid = string(c.get("id"))
        if not (re.fullmatch("C[0-9]+", cid) and cid not in ids and string(c.get("text")) and "\n" not in c["text"]):
            acc.add("BAD_CLAIM", "bad claim " + cid, path=f"$.claims[{idx}]", fix_hint="Use unique id C01..C99 and single-line non-empty text.")
        ids.add(cid)
        cats.add(c.get("category"))
        if any(
            (isinstance(v, (float, int)) or parse_num(v) is not None)
            and k not in m["summary"]
            and k != "value"
            for k, v in c.items()
        ):
            acc.add("UNANCHORED_NUMERIC_CLAIM", "unanchored numeric claim in " + cid, path=f"$.claims[{cid}]", fix_hint="Move numeric claims into summary_claims with exact summary keys.")
        ctexts, cquotes = _claim_citations(w, c, acc)
        all_texts.extend(ctexts)
        all_quotes.extend(cquotes)
        c_verified = extract_verified_numbers(ctexts, cquotes)
        try:
            verify_numbers(c.get("text") or "", m["summary"], quotes=cquotes, verified=c_verified)
        except ValueError as e:
            acc.add("PROSE_NUMBER_ERROR", str(e), path=f"$.claims[{cid}].text", fix_hint="Use ONLY exact summary keys: raw_data_rows, cleaned_rows, dropped_exact_or_variant_duplicates, quarantined_error_rows, n_total_cells, n_valid_observed, n_measured_zero, n_nd_or_lod, n_missing_sentinel, n_invalid, n_flagged_outlier, n_unit_converted, n_conflict_rows, n_exceptions (or write plain prose without key=val).")

    if cats != set(CATEGORIES):
        acc.add("SIX_CATEGORIES_REQUIRED", "six evidence categories required", path="$.claims", fix_hint="Cover all 6 categories: " + ", ".join(CATEGORIES))

    all_verified = extract_verified_numbers(all_texts, all_quotes)
    if isinstance(payload, dict):
        for x in arr(payload.get("uncertainty")) + arr(payload.get("duplicate_conflict_resolutions")):
            try:
                verify_numbers(x, m["summary"], quotes=all_quotes, verified=all_verified)
            except ValueError as e:
                acc.add("PROSE_NUMBER_ERROR", str(e), path="$.uncertainty", fix_hint="Use summary metric=value or quote verbatim.")

    if acc.has_errors:
        write(w / "quality_reconcile_errors.json", acc.to_dict())
        raise ValueError(" | ".join(acc.blocking_issues()))
    return exceptions, all_quotes, all_verified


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


def scaffold_draft_text(w, m, payload):
    s = m["summary"]
    ex_count = len(load(w / "_audit/unresolved_exceptions.json"))
    raw_rows = s["raw_data_rows"]
    cl_rows = s["cleaned_rows"]
    dup_rows = s["dropped_exact_or_variant_duplicates"]
    quar_rows = s["quarantined_error_rows"]
    n_val = s["n_valid_observed"]
    n_zero = s["n_measured_zero"]
    n_nd = s["n_nd_or_lod"]
    n_miss = s["n_missing_sentinel"]
    n_inv = s["n_invalid"]
    n_out = s["n_flagged_outlier"]
    n_unit = s["n_unit_converted"]
    n_conf = s["n_conflict_rows"]
    lines_out = [
        f"行账对账通过：raw_data_rows={raw_rows}、cleaned_rows={cl_rows}、dropped_exact_or_variant_duplicates={dup_rows}、quarantined_error_rows={quar_rows}。",
        f"格级分布：n_valid_observed={n_val}（n_measured_zero={n_zero}）、n_nd_or_lod={n_nd}、n_missing_sentinel={n_miss}、n_invalid={n_inv}、n_flagged_outlier={n_out}；n_unit_converted={n_unit}、n_conflict_rows={n_conf}。",
        f"n_exceptions={ex_count} 项未解异常已保留标记，回滚验证通过；缺失与无效格均未插补，禁止总体推断。",
    ]
    return "\n".join(lines_out) + "\n"


def reconcile(a, w):
    payload_path = a.payload or w / "reconciliation_payload.json"
    payload = load(payload_path)
    m = recount(w)
    _, all_quotes, all_verified = verify_payload(w, payload, m)
    if getattr(a, "scaffold_draft", False) or not (w / "draft.md").exists():
        write(w / "draft.md", scaffold_draft_text(w, m, payload))
    if (w / "draft.md").exists():
        verify_numbers((w / "draft.md").read_text(encoding="utf-8-sig"), m["summary"], quotes=all_quotes, verified=all_verified)
    write(w / "verified_payload.json", payload)
    write(w / "reconciled_metrics.json", m)
    write(w / "verified_quality_snippet.md", snippet(m, payload))
    sync_state(
        w,
        step="reconcile",
        status="in_progress",
        failed_step=None,
        blocking_issues=[],
        resume_from_hint="compile",
        next_cmd="python3 -B $S/scripts/skill_runner.py compile --work $W",
        artifacts={"verified_payload": "verified_payload.json", "reconciled_metrics": "reconciled_metrics.json"},
    )
    return dict(
        reconcile_sha256=signature(m),
        payload_sha256=signature(payload),
        payload_path=str(payload_path.resolve()),
        summary=m["summary"],
    )


if __name__ == "__main__":
    sys.exit(cli("quality_reconcile", reconcile))
