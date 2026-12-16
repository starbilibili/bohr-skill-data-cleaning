from common import *
from fractions import Fraction


def unit(s):
    s = norm(s).replace("μ", "u").replace("µ", "u").lower()
    s = re.sub(r"\s+|[·*]", "", s)
    s = re.sub(r"(ml|l)\^?-1$", r"/\1", s)
    return RULES["aliases"].get(s) or s


def factors(src, dst):
    a, b = unit(src), unit(dst)
    for family, units in RULES["units"].items():
        if a in units and b in units:
            f = Fraction(units[a]) / Fraction(units[b])
            shift = RULES["offset_before_scale"]
            g = Fraction(shift.get(a) or 0) * f - Fraction(shift.get(b) or 0)
            return D(f.numerator) / D(f.denominator), D(g.numerator) / D(g.denominator)
    raise ValueError(f"incompatible or unknown unit {src} -> {dst}")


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


def check_plan(w, p, inv):
    require(
        not validate_against_contract(p, load(ROOT / "schemas/cleaning_plan.schema.json"), []),
        "invalid cleaning plan shape",
    )
    require(obj(p) and p.get("table_granularity") == inv["table_granularity"], "wrong granularity")
    require(
        isinstance(p.get("prohibit_imputation"), bool)
        and (p["prohibit_imputation"] or not inv["prohibit_imputation"]),
        "anti_imputation_guard",
    )
    require(p.get("prohibit_population_inference") is not False, "population inference prohibited")

    def guard(x):
        if isinstance(x, list):
            for r in x:
                guard(r)
        if isinstance(x, dict):
            if "rule_source" in x:
                grounded(w, x)
            if set(x) & {
                "imputation_strategy",
                "impute_method",
                "fillna",
                "drop_outliers",
                "drop_rows",
                "overwrite",
                "winsorize",
            }:
                raise ValueError("unapproved alteration")
            if "missing_policy" in x:
                require(isinstance(x["missing_policy"], dict), "missing policy must be a mapping")
                for token, dest in x["missing_policy"].items():
                    require(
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
                    require(
                        v is None
                        or v is False
                        or v in ("flag_only", "leave_blank", "preserve", "none"),
                        "anti_imputation_guard",
                    )
                if k in ("action", "outlier_policy", "outlier_action") and not isinstance(v, dict):
                    require(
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
                    require(parse_num(v) is None, "semantic_missing_guard")
                guard(v)

    guard(p)
    for key in ("column_mappings", "missing_rules", "unit_rules", "qc_rules"):
        require(isinstance(p.get(key), list), "expected list " + key)
        for r in p[key]:
            require(obj(r), "malformed rule " + key)
            grounded(w, r)
    d = obj(p.get("dedup_policy"))
    keys = d.get("composite_key_fields")
    require(isinstance(keys, list) and len(set(keys)) == len(keys), "composite key")
    if keys:
        require(
            ("union_aligned_tables" not in d or isinstance(d["union_aligned_tables"], bool)),
            "union flag must be boolean",
        )
        grounded(w, d)
        require(len(keys) >= 2, "unsafe single key")
    require((d.get("keep_strategy") or "first") in RULES["dedup"]["keep_strategy"], "keep strategy")
    require(
        (d.get("conflict_action") or "retain_and_flag") == "retain_and_flag", "unsafe conflict handling"
    )
    cols = set()
    num = set()
    units = {}
    types = {}
    notes = []
    variants = {}
    for t in inv["tables"]:
        mapping = mappings(p, t)
        require(set(mapping) == set(t["columns"]), "unmapped column " + t["table_id"])
        names = set()
        for raw, r in mapping.items():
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
        if keys and names.issuperset(keys):
            for k in names:
                if re.fullmatch(r"batch(_id)?|bat|lot|批次|timepoint", k, re.I):
                    require(k in keys, "batch missing from key")
    require(set(keys) <= cols, "unknown key")
    if keys:
        require(
            any(
                set(keys) <= {r["canonical_col"] for r in mappings(p, t).values()}
                for t in inv["tables"]
            ),
            "key not present together",
        )
    for r in p["column_mappings"]:
        require(
            any(
                r.get("table_id") in (None, "*", t["table_id"]) and r["raw_col"] in t["columns"]
                for t in inv["tables"]
            ),
            "unknown raw column",
        )
    for r in p["missing_rules"]:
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
    require(set(FLAGS) == {r["state"] for r in p["missing_rules"]}, "five missing states required")
    for r in p["unit_rules"]:
        a, b = r["source_unit"], r["target_unit"]
        f, g = factors(a, b)
        require(
            parse_num(r.get("factor")) == f and parse_num(r["offset"] if "offset" in r else 0) == g,
            "wrong unit factor/offset",
        )
        require(
            r.get("column") in num
            and variants.get((r["column"], r.get("metric")), units[r["column"]]) == unit(b),
            "unit target mismatch",
        )
        if {unit(a), unit(b)} & {"ppb", "ppm"}:
            notes.append("ppb/ppm assumes dilute water at 1 kg/L")
    for r in p["qc_rules"]:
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
    for r in p["column_mappings"]:
        if (
            r.get("source_unit")
            and r.get("target_unit")
            and unit(r["source_unit"]) != unit(r["target_unit"])
        ):
            require(
                any(
                    u["column"] == r["canonical_col"]
                    and unit(u["source_unit"]) == unit(r["source_unit"])
                    for u in p["unit_rules"]
                ),
                "missing conversion rule",
            )
    for x in inv["assets"]:
        if x["role"] == "data_dictionary" and x["relpath"].endswith(".json"):
            doc = obj(load(w / x["snapshot"]))
            for raw, desc in obj(doc.get("columns")).items():
                for c in p["column_mappings"]:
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
                                    for q in p["qc_rules"]
                                ),
                                "QC dictionary conflict",
                            )
            if doc.get("composite_key_fields"):
                require(doc["composite_key_fields"] == keys, "dictionary key conflict")
    return unique(notes)


def lock(w, p, source):
    inv = load(w / "data_inventory.json")
    require(
        signature(readlines(w / "rule_chunks.jsonl")) == inv["rule_chunks_sha256"]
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


def validate(a, w):
    source = (a.plan or w / "cleaning_plan.json").resolve()
    p = load(source)
    l = lock(w, p, source)
    write(w / "frozen_cleaning_plan.json", p)
    write(w / "cleaning_plan_lock.json", l)
    return l


if __name__ == "__main__":
    sys.exit(cli("cleaning_rule_validate", validate))
