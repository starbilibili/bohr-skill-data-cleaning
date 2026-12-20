from common import *
from fractions import Fraction


def unit(s):
    s = norm(s).replace("μ", "u").replace("µ", "u").replace("℃", "degc").replace("°c", "degc").replace("℉", "degf").replace("°f", "degf").lower()
    s = re.sub(r"\s+|[·*]", "", s)
    s = re.sub(r"(ml|l)\^?-1$", r"/\1", s)
    return RULES["aliases"].get(s) or s


def factors_exact(src, dst):
    a, b = unit(src), unit(dst)
    for family, units in RULES["units"].items():
        if a in units and b in units:
            f = Fraction(units[a]) / Fraction(units[b])
            shift = RULES["offset_before_scale"]
            g = Fraction(shift.get(a) or 0) * f - Fraction(shift.get(b) or 0)
            return f, g
    raise ValueError(f"incompatible or unknown unit {src} -> {dst}")


def factors(src, dst):
    f, g = factors_exact(src, dst)
    return D(f.numerator) / D(f.denominator), D(g.numerator) / D(g.denominator)


def _is_terminating_dec(fr):
    den = fr.denominator
    while den % 2 == 0:
        den //= 2
    while den % 5 == 0:
        den //= 5
    return den == 1


def exact_linear_decimal(x, f, g, min_prec=28):
    from decimal import localcontext
    if isinstance(f, Fraction) or isinstance(g, Fraction):
        ff, gf = Fraction(f), Fraction(g)
        if _is_terminating_dec(ff) and _is_terminating_dec(gf):
            with localcontext() as ctx:
                ctx.prec = max(min_prec, 80)
                fd = D(ff.numerator) / D(ff.denominator)
                gd = D(gf.numerator) / D(gf.denominator)
                ctx.prec = max(min_prec, len(x.as_tuple().digits) + len(fd.as_tuple().digits) + abs(x.adjusted()) + 40)
                return x * fd + gd if gd else x * fd
        res = Fraction(x) * ff + gf
        den = res.denominator
        p2 = p5 = 0
        while den % 2 == 0:
            den //= 2
            p2 += 1
        while den % 5 == 0:
            den //= 5
            p5 += 1
        with localcontext() as ctx:
            if den == 1:
                k = max(p2, p5)
                scaled = int(res * (10 ** k))
                ctx.prec = max(min_prec, len(str(abs(scaled))) + 16)
                return D(scaled).scaleb(-k)
            ctx.prec = max(min_prec, 40, len(str(abs(res.numerator))) + 40)
            return D(res.numerator) / D(res.denominator)
    fd, gd = D(f), D(g)
    with localcontext() as ctx:
        ctx.prec = max(min_prec, len(x.as_tuple().digits) + len(fd.as_tuple().digits) + abs(x.adjusted()) + 40)
        return x * fd + gd if gd else x * fd


def mappings(plan, t):
    result = {}
    for c in plan["column_mappings"]:
        if c.get("table_id") in (None, "*", t["table_id"]) and c["raw_col"] in t["columns"]:
            require(c["raw_col"] not in result, "duplicate mapping")
            result[c["raw_col"]] = c
    return result


def grounded(w, r):
    source = r.get("rule_source")
    if source in ("dictionary", "workorder"):
        evidence(w, r, source)
    else:
        require(
            source == "inferred_from_schema" and string(r.get("rationale")), "missing rule rationale"
        )


def check_precision(r):
    require(
        (r.get("precision_policy") or "preserve_sigfigs") in RULES["precision_policy"],
        "precision_policy",
    )
    if r.get("precision_policy") == "fixed_decimals":
        require(type(r.get("decimals")) == int and 0 <= r["decimals"] <= 28, "decimals")


def collect_plan_issues(w, p, inv):
    issues = []
    notes = []

    def need(cond, msg):
        if not cond:
            issues.append(msg)
        return cond

    def attempt(fn):
        try:
            fn()
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError, InvalidOperation) as e:
            issues.append(str(e) or type(e).__name__)

    attempt(
        lambda: require(
            not validate_against_contract(p, load(ROOT / "schemas/cleaning_plan.schema.json"), []),
            "invalid cleaning plan shape",
        )
    )
    attempt(
        lambda: require(
            obj(p) and p.get("table_granularity") == inv["table_granularity"], "wrong granularity"
        )
    )
    attempt(
        lambda: require(
            isinstance(p.get("prohibit_imputation"), bool)
            and (p["prohibit_imputation"] or not inv["prohibit_imputation"]),
            "anti_imputation_guard",
        )
    )
    attempt(lambda: require(p.get("prohibit_population_inference") is not False, "population inference prohibited"))

    def guard(x):
        if isinstance(x, list):
            for r in x:
                guard(r)
        if isinstance(x, dict):
            if "rule_source" in x:
                attempt(lambda: grounded(w, x))
            if set(x) & {
                "imputation_strategy",
                "impute_method",
                "fillna",
                "drop_outliers",
                "drop_rows",
                "overwrite",
                "winsorize",
            }:
                issues.append("unapproved alteration")
            if "missing_policy" in x:
                if need(isinstance(x["missing_policy"], dict), "missing policy must be a mapping"):
                    for token, dest in x["missing_policy"].items():
                        need(
                            dest in (None, "", "leave_blank", "preserve", missing(token)),
                            "missing policy override",
                        )
            for k, v in x.items():
                if k in (
                    "missing_action",
                    "imputation",
                    "impute",
                    "fill",
                    "fill_value",
                    "replacement",
                    "replace_with",
                    "impute_value",
                ):
                    need(
                        v is None
                        or v is False
                        or v in ("flag_only", "leave_blank", "preserve", "none"),
                        "anti_imputation_guard",
                    )
                if k in ("action", "outlier_policy", "outlier_action") and not isinstance(v, dict):
                    need(
                        v in QC["actions"] + ["preserve", "leave_blank", "isolate", "retain_and_flag"],
                        "mark first: unsupported action",
                    )
                if k in (
                    "value",
                    "cleaned_value",
                    "map_to",
                    "mapped_value",
                    "replacement_value",
                    "output_value",
                    "target_value",
                    "clean_value",
                    "replace",
                    "to",
                ) or missing(k) in ("NOT_DETECTED", "BELOW_LOD", "MISSING_SENTINEL"):
                    need(parse_num(v) is None, "semantic_missing_guard")
                guard(v)

    attempt(lambda: guard(p))
    for key in ("column_mappings", "missing_rules", "unit_rules", "qc_rules"):
        if not need(isinstance(p.get(key), list), "expected list " + key):
            continue
        for r in p[key]:
            if need(obj(r), "malformed rule " + key):
                attempt(lambda r=r: grounded(w, r))
    d = obj(p.get("dedup_policy"))
    keys = d.get("composite_key_fields")
    if not isinstance(keys, list) or len(set(keys)) != len(keys):
        issues.append("composite key")
        keys = keys if isinstance(keys, list) else []
    if keys:
        need(
            ("union_aligned_tables" not in d or isinstance(d["union_aligned_tables"], bool)),
            "union flag must be boolean",
        )
        attempt(lambda: grounded(w, d))
        need(len(keys) >= 2, "unsafe single key")
    need((d.get("keep_strategy") or "first") in RULES["dedup"]["keep_strategy"], "keep strategy")
    need(
        (d.get("conflict_action") or "retain_and_flag") == "retain_and_flag", "unsafe conflict handling"
    )
    cols = set()
    num = set()
    units = {}
    types = {}
    variants = {}
    for t in inv["tables"]:
        try:
            mapping = mappings(p, t)
        except (ValueError, KeyError, TypeError) as e:
            issues.append(str(e))
            continue
        need(set(mapping) == set(t["columns"]), "unmapped column " + t["table_id"])
        names = set()
        for raw, r in mapping.items():

            def rule_check(raw=raw, r=r, names=names):
                k = string(r.get("canonical_col"))
                kind = r.get("type") or "text"
                require(
                    k and k not in names and not k.startswith("_") and not k.endswith(("__flag", "__unit")),
                    "column collision",
                )
                require(
                    kind in ("number", "date", "text", "id", "integer")
                    and types.setdefault(k, kind) == kind,
                    "inconsistent column type",
                )
                names.add(k)
                cols.add(k)
                if kind in ("number", "integer"):
                    num.add(k)
                    target = r.get("target_unit") or r.get("source_unit") or ""
                    require(units.setdefault(k, unit(target)) == unit(target), "inconsistent target")
                    if target:
                        factors(r.get("source_unit") or target, target)
                        if unit(r.get("source_unit") or target) in ("ppm", "ppb"):
                            notes.append("ppb/ppm assumes dilute water at 1 kg/L")
                    if r.get("unit_column"):
                        require(
                            r["unit_column"] in mapping and (target or r.get("by_metric")),
                            "unit column needs target",
                        )
                    if r.get("by_metric"):
                        require(obj(r["by_metric"]) and r.get("metric_column") in mapping, "metric column")
                        label = mapping[r["metric_column"]]["canonical_col"]
                        require(not keys or label in keys, "metric missing from key")
                        for metric, v in r["by_metric"].items():
                            require(
                                obj(v)
                                and set(v)
                                <= {"source_unit", "target_unit", "precision_policy", "decimals"},
                                "bad metric override",
                            )
                            check_precision(v)
                            check_precision({**r, **v})
                            dst = v.get("target_unit") or target
                            require(
                                variants.setdefault((k, metric), unit(dst)) == unit(dst),
                                "metric target mismatch",
                            )
                            if dst:
                                factors(v.get("source_unit") or dst, dst)
                    require(
                        not (r.get("decimal_comma") and r.get("thousands_comma")), "ambiguous comma policy"
                    )
                    check_precision(r)
                if r.get("date_policy"):
                    require(r["date_policy"] in RULES["date_policy"], "unknown date policy")

            attempt(rule_check)
        if keys and names.issuperset(keys):
            for k in names:
                if re.fullmatch(r"batch(_id)?|bat|lot|批次|timepoint", k, re.I):
                    need(k in keys, "batch missing from key")
    need(set(keys) <= cols, "unknown key")
    if keys:
        attempt(
            lambda: require(
                any(
                    set(keys) <= {r["canonical_col"] for r in mappings(p, t).values()}
                    for t in inv["tables"]
                ),
                "key not present together",
            )
        )
    for r in arr(p.get("column_mappings")):
        attempt(
            lambda r=r: require(
                any(
                    r.get("table_id") in (None, "*", t["table_id"]) and r["raw_col"] in t["columns"]
                    for t in inv["tables"]
                ),
                "unknown raw column",
            )
        )
    for r in arr(p.get("missing_rules")):
        def missing_check(r=r):
            state = r.get("state")
            require(state in FLAGS and r.get("obs_flag") == FLAGS[state], "semantic_missing_guard")
            require(not r.get("column") or r["column"] in cols, "unknown missing column")
            for token in arr(r.get("tokens")):
                known = missing(token)
                require(
                    (not known or FLAGS[state] == known)
                    and (state != "true_zero" or parse_num(token) == 0),
                    "sentinel collision",
                )

        attempt(missing_check)
    need(
        set(FLAGS) == {obj(r).get("state") for r in arr(p.get("missing_rules"))},
        "five missing states required",
    )
    for r in arr(p.get("unit_rules")):
        def _parse_ratio_or_decimal(val):
            d = parse_num(val)
            if d is not None:
                return Fraction(d)
            s = norm(val)
            m = re.fullmatch(r"([+-]?\d+)/([+-]?\d+)", s)
            if m and int(m[2]) != 0:
                return Fraction(int(m[1]), int(m[2]))
            return None

        def unit_check(r=r):
            a, b = r["source_unit"], r["target_unit"]
            au, bu = unit(a), unit(b)
            f, g = factors(a, b)
            f_frac, g_frac = Fraction(f), Fraction(g)
            for fam_units in RULES["units"].values():
                if au in fam_units and bu in fam_units:
                    f_frac = Fraction(fam_units[au]) / Fraction(fam_units[bu])
                    shift = RULES["offset_before_scale"]
                    g_frac = Fraction(shift.get(au) or 0) * f_frac - Fraction(shift.get(bu) or 0)
                    break
            rf = _parse_ratio_or_decimal(r.get("factor"))
            rg = _parse_ratio_or_decimal(r["offset"] if "offset" in r else 0)
            tol = Fraction(1, 10**18)
            require(
                rf is not None and rg is not None and abs(rf - f_frac) <= tol and abs(rg - g_frac) <= tol,
                "wrong unit factor/offset",
            )
            require(
                r.get("column") in num
                and variants.get((r["column"], r.get("metric")), units[r["column"]]) == unit(b),
                "unit target mismatch",
            )
            if {unit(a), unit(b)} & {"ppb", "ppm"}:
                notes.append("ppb/ppm assumes dilute water at 1 kg/L")

        attempt(unit_check)
    for r in arr(p.get("qc_rules")):
        def qc_check(r=r):
            require(r.get("column") in num and r.get("action") in QC["actions"], "mark first")
            if any(k == r["column"] for k, _ in variants):
                require((r["column"], r.get("metric")) in variants, "QC needs metric")
            if r.get("kind") == "statistical_outlier":
                require(
                    r.get("rule_source") == "workorder"
                    and r.get("method") in ("IQR", "MAD")
                    and r["method"] in r["quote"],
                    "unauthorized distribution diagnostic",
                )
            else:
                require(r.get("kind") == "physical_qc_bound", "QC kind")
                bounds = [r.get(k) for k in ("min", "max") if r.get(k) != None]
                require(
                    bounds
                    and all(parse_num(x) != None for x in bounds)
                    and parse_num(bounds[0]) <= parse_num(bounds[-1]),
                    "bad QC bound",
                )

        attempt(qc_check)
    for r in arr(p.get("column_mappings")):
        if (
            r.get("source_unit")
            and r.get("target_unit")
            and unit(r["source_unit"]) != unit(r["target_unit"])
        ):
            attempt(
                lambda r=r: require(
                    any(
                        u["column"] == r["canonical_col"]
                        and unit(u["source_unit"]) == unit(r["source_unit"])
                        for u in arr(p.get("unit_rules"))
                    ),
                    "missing conversion rule",
                )
            )
    for x in inv["assets"]:
        if x["role"] == "data_dictionary" and x["relpath"].endswith(".json"):
            def dict_check(x=x):
                doc = obj(load(w / x["snapshot"]))
                for raw, desc in obj(doc.get("columns")).items():
                    for c in arr(p.get("column_mappings")):
                        if c["raw_col"] != raw:
                            continue
                        for k in (
                            "canonical_col",
                            "type",
                            "date_policy",
                            "target_unit",
                            "precision_policy",
                        ):
                            if k in obj(desc):
                                require(c.get(k) == desc[k], "dictionary conflict " + raw + " " + k)
                        for k in ("min", "max"):
                            if k in obj(desc):
                                require(
                                    any(
                                        q["column"] == c["canonical_col"]
                                        and parse_num(q.get(k)) == parse_num(desc[k])
                                        for q in arr(p.get("qc_rules"))
                                    ),
                                    "QC dictionary conflict",
                                )
                if doc.get("composite_key_fields"):
                    require(doc["composite_key_fields"] == keys, "dictionary key conflict")

            attempt(dict_check)
    return unique(issues), unique(notes)


def check_plan(w, p, inv):
    issues, notes = collect_plan_issues(w, p, inv)
    if issues:
        raise ValueError(" | ".join(issues))
    return notes


def lock(w, p, source):
    inv = load(w / "data_inventory.json")
    require(
        signature(load_rule_chunks(w)) == inv["rule_chunks_sha256"]
        and signature(load(w / "snapshot_manifest.json")) == inv["manifest_sha256"],
        "inventory drift",
    )
    return dict(
        plan_path=str(source),
        cleaning_plan_sha256=signature(p),
        rules_sha256=signature([p, RULES, QC]),
        inventory_sha256=signature(inv),
        advisory_issues=check_plan(w, p, inv),
    )


def locked(w):
    p = load(w / "frozen_cleaning_plan.json")
    l = load(w / "cleaning_plan_lock.json")
    require(l == lock(w, p, l["plan_path"]) and p == load(l["plan_path"]), "rule lock drift")
    return p, l


def _build_error_details(issues):
    acc = ErrorAccumulator("cleaning_rule_validate")
    for msg in issues:
        hint = "Inspect $W/skeleton_hints.json and fix the flagged rule in $W/cleaning_plan.json."
        path = "$"
        code = "PLAN_VALIDATION_ERROR"
        if "granularity" in msg:
            path = "$.table_granularity"
            code = "WRONG_GRANULARITY"
            hint = "Set table_granularity to match data_inventory.json table_granularity."
        elif "anti_imputation" in msg or "semantic_missing" in msg:
            path = "$.prohibit_imputation"
            code = "ANTI_IMPUTATION_VIOLATION"
            hint = "Set prohibit_imputation=true and leave missing/ND/LOD values blank."
        elif "unmapped column" in msg:
            path = "$.column_mappings"
            code = "UNMAPPED_COLUMN"
            hint = "Map every column of every table in column_mappings."
        elif "five missing states" in msg:
            path = "$.missing_rules"
            code = "MISSING_FIVE_STATES"
            hint = "Include all 5 states: true_zero, not_detected, below_lod_or_loq, entry_missing, invalid_or_unparseable."
        elif "anchor" in msg or "quote" in msg or "rule_source" in msg:
            code = "EVIDENCE_GROUNDING_ERROR"
            hint = "Use a valid non-reference anchor and verbatim quote from $W/skeleton_hints.json."
        elif "unit" in msg or "conversion" in msg:
            path = "$.unit_rules"
            code = "UNIT_RULE_ERROR"
            hint = "Add matching unit_rules with exact factor/offset from skeleton_hints.json unit_conversion_table."
        elif "keep strategy" in msg:
            path = "$.dedup_policy.keep_strategy"
            code = "DEDUP_KEEP_STRATEGY_ERROR"
            hint = "Set dedup_policy.keep_strategy to first, last, or most_complete."
        elif "conflict handling" in msg:
            path = "$.dedup_policy.conflict_action"
            code = "DEDUP_CONFLICT_ACTION_ERROR"
            hint = "Set dedup_policy.conflict_action to retain_and_flag."
        elif "key" in msg:
            path = "$.dedup_policy.composite_key_fields"
            code = "DEDUP_KEY_ERROR"
            hint = "Set composite_key_fields (>=2 fields) or [] when key is unknown."
        acc.add(code, msg, path=path, fix_hint=hint)
    return acc.to_dict()["error_details"]


def validate(a, w):
    source = (a.plan or w / "cleaning_plan.json").resolve()
    p = load(source)
    inv = load(w / "data_inventory.json")
    issues, notes = collect_plan_issues(w, p, inv)
    details = _build_error_details(issues) if issues else []
    record = dict(
        plan_path=str(source),
        blocking_issues=issues,
        error_details=details,
        advisory_issues=notes,
    )
    write(w / "validation.json", record)
    if issues:
        write(w / "cleaning_rule_validate_errors.json", record)
        sync_state(
            w,
            case_id=inv.get("case_id"),
            step="plan",
            status="partial",
            failed_step="plan",
            blocking_issues=issues,
            advisory_issues=notes,
            resume_from_hint="plan",
            next_cmd='python3 -B "$S/scripts/skill_runner.py" plan --work "$W" --plan "$W/cleaning_plan.json"',
        )
        return record
    l = lock(w, p, source)
    write(w / "frozen_cleaning_plan.json", p)
    write(w / "cleaning_plan_lock.json", l)
    sync_state(
        w,
        case_id=inv.get("case_id"),
        step="plan",
        status="in_progress",
        failed_step=None,
        blocking_issues=[],
        advisory_issues=notes,
        resume_from_hint="execute",
        next_cmd='python3 -B "$S/scripts/skill_runner.py" execute --work "$W"',
        artifacts={"frozen_plan": "frozen_cleaning_plan.json", "lock": "cleaning_plan_lock.json"},
    )
    return l


if __name__ == "__main__":
    sys.exit(cli("cleaning_rule_validate", validate))
