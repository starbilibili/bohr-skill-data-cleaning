"""Read-only discovery and deterministic table decoding."""

from common import *
import sqlite3, zipfile, posixpath
from html.parser import HTMLParser
from xml.etree import ElementTree as ET


def xlsx(p):
    with zipfile.ZipFile(p) as z:

        def xml(name):
            t = ET.fromstring(z.read(name))
            for el in t.iter():
                el.tag = el.tag.split("}")[-1]
            return t

        shared = []
        dates = set()
        names = {}
        if "xl/sharedStrings.xml" in z.namelist():
            shared = ["".join(n.itertext()) for n in xml("xl/sharedStrings.xml").findall("si")]
        if "xl/styles.xml" in z.namelist():
            style = xml("xl/styles.xml")
            ids = {
                n.get("numFmtId")
                for n in style.findall(".//numFmt")
                if re.search(
                    "[ydm]",
                    re.sub(r'\[[^]]*\]|"[^"]*"|\\.', "", n.get("formatCode") or ""),
                    re.I,
                )
            }
            dates = {
                i
                for i, n in enumerate(style.findall("cellXfs/xf"))
                if n.get("numFmtId") in ids or int((n.get("numFmtId") or "0")) in range(14, 23)
            }
        origin = dt.date(1899, 12, 30)
        if "xl/workbook.xml" in z.namelist():
            book = xml("xl/workbook.xml")
            if book.find("workbookPr") is not None and book.find("workbookPr").get("date1904") in (
                "true",
                "1",
            ):
                origin = dt.date(1904, 1, 1)
            if "xl/_rels/workbook.xml.rels" in z.namelist():
                links = {
                    v.get("Id"): posixpath.normpath(posixpath.join("xl", v.get("Target"))).lstrip("/")
                    for v in xml("xl/_rels/workbook.xml.rels")
                }
                for n in book.findall(".//sheet"):
                    for k, v in n.attrib.items():
                        if k.endswith("}id") and v in links:
                            names[links[v]] = n.get("name")
        for f in sorted(z.namelist()):
            if not re.fullmatch(r"xl/worksheets/[^/]+\.xml", f):
                continue
            rows = []
            for row in xml(f).findall(".//row"):
                cells = []
                for c in row.findall("c"):
                    col = 0
                    for letter in re.findall("[A-Z]", (c.get("r") or "")):
                        col = 26 * col + ord(letter) - 64
                    require(col <= 16384, "bad xlsx column")
                    cells += [""] * (col - 1 - len(cells))
                    v = c.findtext("v") or ""
                    if c.get("t") == "s" and v:
                        v = shared[int(v)]
                    elif c.get("t") == "inlineStr":
                        v = "".join(c.itertext())
                    elif (
                        c.get("t") in (None, "n")
                        and int(c.get("s") or "0") in dates
                        and (serial := parse_num(v)) is not None
                    ):
                        v = (origin + dt.timedelta(days=int(serial))).isoformat()
                    elif c.find("f") is not None and not v:
                        raise ValueError("uncached formula")
                    cells.append(v)
                rows.append(cells)
            while len(rows) >= 2:
                non_empty_0 = sum(bool(norm(x)) for x in rows[0])
                non_empty_1 = [norm(x) for x in rows[1] if norm(x)]
                if non_empty_0 <= 1 and len(non_empty_1) >= 2 and len(non_empty_1) == len(set(non_empty_1)):
                    rows = rows[1:]
                else:
                    break
            yield names.get(f) or f, rows


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.cell = False
        self.text = []

    def handle_starttag(self, t, attrs):
        if t == "table":
            self.tables.append([])
        if t == "tr" and self.tables:
            self.tables[-1].append([])
        if t in ("td", "th") and self.tables and self.tables[-1]:
            self.tables[-1][-1].append("")
            self.cell = True

    def handle_endtag(self, t):
        if t in ("td", "th"):
            self.cell = False

    def handle_data(self, d):
        self.text.append(d)
        if self.cell:
            self.tables[-1][-1][-1] += d


def prune(v):
    if isinstance(v, dict):
        return {k: prune(x) for k, x in v.items() if k.casefold() not in QC["skip"]}
    if isinstance(v, list):
        return list(map(prune, v))
    return v


CASE_DATA = {"data", "table", "tables", "records", "rows"}
CASE_METADATA = {"resources", "files", "deliverables", "inputs", "artifacts", "datasets"}


def structured(v, path="$", embedded=False):
    if (
        isinstance(v, list)
        and v
        and all(isinstance(x, dict) for x in v)
        and all(not isinstance(t, (list, dict)) for x in v for t in x.values())
    ):
        keys = unique(k for x in v for k in x)
        yield path, [keys] + [[scalar(x.get(k)) for k in keys] for x in v]
    elif isinstance(v, dict):
        if (
            isinstance(v.get("columns"), list)
            and isinstance(v.get("rows"), list)
            and all(isinstance(x, list) for x in v["rows"])
        ):
            yield path, [v["columns"], *v["rows"]]
        else:
            for k, x in v.items():
                if embedded and (k.casefold() in CASE_METADATA or (path == "$" and k not in CASE_DATA)):
                    continue
                if not re.search(
                    "dict|rule|workorder|metadata|instruction|constraint|column|field", k, re.I
                ):
                    yield from structured(x, path + "." + k, embedded)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from structured(x, path + "." + str(i), embedded)


def delimited(s, ext, meta):
    rows = s.splitlines(True)
    sep = "\t" if ext == ".tsv" else ","
    n = 0
    while n < len(rows) and (not rows[n].strip() or rows[n].lstrip().startswith(("#", "//"))):
        n += 1
    opts = ("\t,;|" if ext == ".tsv" else ",\t;|")
    sample_idx = [j for j in range(n, min(len(rows), n + 20)) if rows[j].strip() and not rows[j].lstrip().startswith(("#", "//"))]
    best = None
    for d in opts:
        row_lens = []
        for j in sample_idx:
            try:
                row_lens.append((j, len(next(csv.reader([rows[j]], delimiter=d), []))))
            except csv.Error:
                pass
        multi = [(j, c) for j, c in row_lens if c > 1]
        if not multi:
            continue
        freq = Counter(c for _, c in multi)
        modal_c, modal_cnt = max(freq.items(), key=lambda kv: (kv[1], kv[0]))
        first_multi_j = multi[0][0]
        header_j = first_multi_j if row_lens and row_lens[0][1] <= 1 else n
        cand_score = (modal_cnt, modal_c, -header_j, 1 if (ext == ".tsv" and d == "\t") else 0)
        if best is None or cand_score > best[0]:
            best = (cand_score, d, header_j)
    if best is not None:
        _, sep, n = best
    meta.update(delimiter=sep, skipped_preamble_lines=n, delimiter_drift=[])
    body_text = "".join(rows[n:])
    try:
        table = list(csv.reader(io.StringIO(body_text), delimiter=sep, strict=True))
    except csv.Error:
        meta["csv_lenient_parse"] = True
        table = list(csv.reader(io.StringIO(body_text), delimiter=sep, strict=False))
    for j, r in enumerate(table[1:], 1):
        if len(r) == 1 and len(table[0]) > 1:
            for d in opts.replace(sep, ""):
                alt = next(csv.reader([r[0]], delimiter=d))
                if len(alt) == len(table[0]):
                    meta["delimiter_drift"].append(j)
                    table[j] = alt
                    break
    return table


def decode(p, role, stdlib):
    ext = p.suffix.lower()
    meta = {}
    notes = []
    s = ""
    tables = []
    if role == "control_or_noise":
        return s, tables, meta, ["noise"]
    if ext == ".xlsx":
        tables = list(xlsx(p))
    elif ext in (".sqlite", ".db", ".sqlite3"):
        con = sqlite3.connect(p.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            for (name,) in con.execute(
                "select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name"
            ):
                cur = con.execute('select * from "' + name.replace('"', '""') + '"')
                tables.append(
                    (
                        name,
                        [[d[0] for d in cur.description]] + [[scalar(v) for v in row] for row in cur],
                    )
                )
        finally:
            con.close()
    elif ext == ".pdf":
        pdf = extract_pdf(p, stdlib)
        require(pdf["status"] == "ok", pdf["status"])
        s = "\f".join("\n".join(ls) for _, ls in pdf["pages"])
        notes += pdf["issues"]
        meta["extractor"] = pdf["extractor"]
    elif ext == ".docx":
        with zipfile.ZipFile(p) as z:
            doc = ET.fromstring(z.read("word/document.xml"))

            def content(el):
                if el.tag.endswith("}t"):
                    return el.text or ""
                return "".join(content(c) for c in el if not c.tag.endswith("}p"))

            s = "\n".join(content(e) for e in doc.iter() if e.tag.endswith("}p"))
    else:
        s, enc, notes = decode_text(p.read_bytes())
        meta.update(
            encoding=enc,
            bom=enc in ("utf-16", "utf-8-sig"),
            crlf="\r\n" in s,
            nbsp="\u00a0" in s,
            fullwidth=bool(re.search("[！-～]", s)),
        )
        if ext in (".json", ".jsonl", ".yaml", ".yml"):
            v = prune(
                [json.loads(l, parse_float=str) for l in s.splitlines() if l.strip()]
                if ext == ".jsonl"
                else json.loads(s, parse_float=str)
                if ext == ".json"
                else yaml(s)
            )
            if role in ("data_table", "embedded_case"):
                tables = list(structured(v, embedded=role == "embedded_case"))
            s = encode_pretty(v)
        elif ext in (".html", ".htm"):
            h = Tables()
            h.feed(s)
            tables = list(enumerate(h.tables))
            s = " ".join(h.text)
        elif ext == ".md" and role == "data_table":
            body = re.sub(r"\A---\r?\n.*?\r?\n---(?:\r?\n|$)", "", s, flags=re.S)
            body = re.sub(r"(?ms)^ *(```+|~~~+).*?(?:^ *\1[ \t]*\r?$|\Z)", "\n", body)
            ls = body.splitlines()
            for i, l in enumerate(ls):
                if i and "|" in l and re.fullmatch(r"[\s|:-]+", l) and "---" in l:
                    rs = [ls[i - 1]]
                    for x in ls[i + 1 :]:
                        if "|" not in x:
                            break
                        rs.append(x)
                    tables.append((i, [x.strip().strip("|").split("|") for x in rs]))
        elif ext in (".csv", ".tsv", ".txt") and role == "data_table":
            try:
                rows = delimited(s, ext, meta)
            except csv.Error:
                if ext != ".txt":
                    raise
                rows = []
            if meta.get("csv_lenient_parse"):
                notes.append("csv_lenient_parse")
            if ext != ".txt" or (
                len(rows) > 1
                and len(rows[0]) > 1
                and sum(len(r) == len(rows[0]) for r in rows) > len(rows) / 2
                and not any(len(norm(c)) > 80 for c in rows[0])
                and not all(re.search(r"[。！？.!?]\s*$", r[-1]) for r in rows if r)
                and not (
                    any(len(" ".join(r)) > 120 for r in rows)
                    and any(len(r) != len(rows[0]) for r in rows if r)
                )
            ):
                tables = [("main", rows)]
    if not s and tables:
        s = "\n".join(
            csv_text([], []) + "".join("\t".join(map(scalar, r)) + "\n" for r in rows)
            for _, rows in tables
        )
    return s, tables, meta, notes


def table_rows(w, asset, table):
    role = "embedded_case" if asset["role"] == "qc_and_workorder" else "data_table"
    tables = decode(w / asset["snapshot"], role, True)[1]
    return tables[table["index"]][1][1:]


def profile(rows, meta):
    cols = [norm(c) or "unnamed_" + str(i) for i, c in enumerate(rows[0])]
    require(len(cols) == len(set(cols)) and cols, "empty/duplicate header")
    counts = Counter()
    types = defaultdict(set)
    ragged = []
    dates = set()
    for i, r in enumerate(rows[1:], 1):
        if len(r) != len(cols):
            ragged.append(i)
        for k, v in zip(cols, r):
            t = norm(v)
            flag = missing(t)
            if flag:
                counts[flag] += 1
            if scalar(v) != t:
                counts["whitespace_or_nfkc"] += 1
            if re.fullmatch(NUMBER + r"\s*[a-zA-Zμ°%/]+", t):
                counts["inline_unit_mix"] += 1
            if re.search(r"\d[eE][+-]?\d", t):
                counts["scientific_notation"] += 1
            if re.search(r"\d,\d", t):
                counts["comma_numeric"] += 1
            m = re.match(r"\d+([./-])\d+\1\d+", t)
            if m:
                dates.add(m[1])
            types[k].add(
                "missing"
                if flag and flag != "MEASURED_ZERO"
                else "date"
                if m
                else "number"
                if parse_num(t) != None
                else "text"
            )
    return cols, dict(
        **meta,
        ragged_rows=ragged,
        counts=dict(counts),
        date_formats=sorted(dates),
        column_types={k: sorted(v) for k, v in types.items()},
        all_missing=[k for k in cols if types[k] == {"missing"}],
    )


def chunks(asset, s):
    refs = False
    for page, body in enumerate(s.split("\f"), 1):
        lines_ = body.splitlines()
        start = 0
        buf = []

        def part(end):
            return dict(
                anchor=f"[{asset['asset_id']}:raw:p{page}:para{start}:l{start}-l{end}]",
                role="dictionary" if asset["role"] == "data_dictionary" else "workorder",
                relpath=asset["relpath"],
                in_references=refs,
                text="\n".join(buf),
            )

        for i, l in enumerate(lines_, 1):
            t = l.strip().strip("#* ")
            ref = bool(
                re.fullmatch(
                    r"(?:\d+[. ]*)?(References|Bibliography|Works Cited|参考文献)[:：]?", t, re.I
                )
            )
            leave = (
                refs
                and BODY_HEADING.fullmatch(t)
                and leaves_references(t, l)
                and not re.fullmatch("Methods:|Results:", t, re.I)
            )
            if buf and (ref or leave or sum(map(len, buf)) > 700):
                yield part(i - 1)
                buf = []
            if ref:
                refs = True
            if leave:
                refs = False
            if not buf:
                start = i
            buf.append(l)
        if buf:
            yield part(len(lines_))


def _safe_quote_slice(s, cap=120):
    s = s.strip()
    if len(s) <= cap:
        return s
    cut = s[:cap]
    if " " in cut:
        cut = re.sub(r"\s+\S*$", "", cut).strip() or s[:cap]
    return cut


def chunk_quote(c):
    rows = [l.strip() for l in c["text"].splitlines() if l.strip()]
    return _safe_quote_slice(max(rows, key=len), 120) if rows else ""


def _build_skeleton_hints(w, inv, chunks_, columns, keys):
    anchors = []
    for c in chunks_:
        if c.get("in_references"):
            continue
        anchors.append(
            {
                "anchor": c["anchor"],
                "role": c["role"],
                "asset_id": c.get("asset_id") or c["anchor"].split(":", 1)[0].lstrip("["),
                "suggested_quote": _safe_quote_slice(chunk_quote(c), 95),
                "preview": norm(c["text"])[:80],
            }
        )
    comma_hints = {}
    assets_by_id = {x["asset_id"]: x for x in inv["assets"]}
    for t in inv["tables"]:
        asset = assets_by_id.get(t["asset_id"])
        if not asset:
            continue
        try:
            trows = table_rows(w, asset, t)
        except Exception:
            trows = []
        for idx_c, col in enumerate(t["columns"]):
            vals = [norm(r[idx_c]) for r in trows[:200] if idx_c < len(r) and "," in norm(r[idx_c])]
            if vals:
                has_thou = any(re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+\.\d+(?:\s*[a-zA-Zμ°%].*)?", v) for v in vals)
                has_dec = any(re.fullmatch(r"[+-]?\d+,\d{1,2}(?:\s*[a-zA-Zμ°%].*)?", v) for v in vals)
                comma_hints[str(t["table_id"]) + "." + str(col)] = "thousands_comma" if (has_thou and not has_dec) else ("decimal_comma" if (has_dec and not has_thou) else "ambiguous_comma")
    tables_summary = [
        {
            "table_id": t["table_id"],
            "asset_id": t["asset_id"],
            "name": t["name"],
            "raw_data_rows": t["raw_data_rows"],
            "columns": t["columns"],
            "id_candidates": t.get("id_candidates", []),
            "shared_columns": t.get("shared_columns", []),
            "encoding": t.get("storage_fault_profile", {}).get("encoding", "utf-8"),
            "fault_counts": t.get("storage_fault_profile", {}).get("counts", {}),
        }
        for t in inv["tables"]
    ]
    return {
        "schema_version": "card_a.v1",
        "case_id": inv.get("case_id"),
        "table_granularity": inv.get("table_granularity"),
        "prohibit_imputation": inv.get("prohibit_imputation"),
        "prohibit_population_inference": True,
        "tables": tables_summary,
        "dictionary_columns": columns,
        "composite_key_candidates": keys,
        "enum_reference": {
            "column_types": ["id", "text", "number", "integer", "date"],
            "rule_sources": ["dictionary", "workorder", "inferred_from_schema"],
            "missing_states": FLAGS,
            "date_policies": RULES.get("date_policy", []),
            "precision_policies": RULES.get("precision_policy", ["preserve_sigfigs", "fixed_decimals"]),
            "qc_kinds": ["physical_qc_bound", "statistical_outlier"],
            "qc_actions": QC.get("actions", ["flag_only", "quarantine_with_audit"]),
            "dedup_keep_strategies": RULES.get("dedup", {}).get("keep_strategy", ["first", "last", "most_complete"]),
            "claim_categories": CATEGORIES,
        },
        "summary_metric_keys": [
            "raw_data_rows",
            "cleaned_rows",
            "dropped_exact_or_variant_duplicates",
            "quarantined_error_rows",
            "n_total_cells",
            "n_valid_observed",
            "n_measured_zero",
            "n_nd_or_lod",
            "n_missing_sentinel",
            "n_invalid",
            "n_flagged_outlier",
            "n_unit_converted",
            "n_conflict_rows",
            "n_exceptions",
        ],
        "dedup_defaults": {"keep_strategy": "first", "conflict_action": "retain_and_flag"},
        "unit_conversion_table": RULES.get("units", {}),
        "offset_before_scale": RULES.get("offset_before_scale", {}),
        "temperature_linear_rules": {
            "degC->K": {"factor": "1", "offset": "273.15"},
            "K->K": {"factor": "1", "offset": "0"},
            "degF->K": {"factor": "5/9", "offset": "45967/180"},
        },
        "comma_policy_hints": comma_hints,
        "non_reference_anchors": anchors[:16],
        "item_templates": {
            "column_mapping": {
                "table_id": "T01",
                "raw_col": "c_fe",
                "canonical_col": "iron",
                "type": "number",
                "source_unit": "ug/L",
                "target_unit": "mg/L",
                "rule_source": "workorder",
                "anchor": "[A01:raw:p1:para1:l1-l8]",
                "quote": "exact quote from non-reference chunk",
            },
            "unit_rule": {
                "column": "iron",
                "source_unit": "ug/L",
                "target_unit": "mg/L",
                "factor": "0.001",
                "offset": "0",
                "rule_source": "workorder",
                "anchor": "[A01:raw:p1:para1:l1-l8]",
                "quote": "exact quote",
            },
            "claim": {
                "id": "C01",
                "category": "inventory_snapshot",
                "text": "single concise sentence using exact anchor/quote or summary field=value",
                "anchor": "[A01:raw:p1:para1:l1-l8]",
                "quote": "exact quote",
            },
        },
        "next_steps": [
            "1. Copy $W/cleaning_plan_skeleton.json to $W/cleaning_plan.json and fill mappings/units/missing/qc/dedup.",
            "2. Run: skill_runner.py plan --work \"$W\" --plan \"$W/cleaning_plan.json\"",
            "3. Run: skill_runner.py execute --work \"$W\"",
            "4. Copy $W/reconciliation_payload_skeleton.json to $W/reconciliation_payload.json and fill 6 claims & uncertainty.",
            "5. Run: skill_runner.py reconcile --work \"$W\" --payload \"$W/reconciliation_payload.json\" --scaffold-draft",
            "6. Run: skill_runner.py compile --work \"$W\" && skill_runner.py audit --work \"$W\"",
        ],
    }


def _norm_unit_tok(s):
    s = norm(s).replace("μ", "u").replace("µ", "u").replace("℃", "degc").replace("°c", "degc").replace("℉", "degf").replace("°f", "degf").lower()
    s = re.sub(r"\s+|[·*]", "", s)
    s = re.sub(r"(ml|l)\^?-1$", r"/\1", s)
    return RULES["aliases"].get(s) or s


def _exact_unit_factor_offset(src_u, dst_u):
    from fractions import Fraction
    a, b = _norm_unit_tok(src_u), _norm_unit_tok(dst_u)
    for fam in RULES["units"].values():
        if a in fam and b in fam:
            f = Fraction(fam[a]) / Fraction(fam[b])
            shift = RULES["offset_before_scale"]
            g = Fraction(shift.get(a) or 0) * f - Fraction(shift.get(b) or 0)
            def _fmt(fr):
                if fr.denominator == 1:
                    return str(fr.numerator)
                d = D(fr.numerator) / D(fr.denominator)
                if Fraction(d) == fr:
                    return format(d.normalize(), "f")
                return f"{fr.numerator}/{fr.denominator}"
            return _fmt(f), _fmt(g)
    return None


def emit_skeletons(w, inv):
    chunks_ = load_rule_chunks(w)
    dict_chunk = next(
        (c for c in chunks_ if c["role"] == "dictionary" and not c["in_references"]), None
    )
    wo_chunk = next(
        (c for c in chunks_ if c["role"] == "workorder" and not c["in_references"]), None
    )
    wo_chunks = [c for c in chunks_ if c["role"] == "workorder" and not c["in_references"]]
    dict_chunks_all = [c for c in chunks_ if c["role"] == "dictionary" and not c["in_references"]]
    docs = []
    for x in inv["assets"]:
        if x["relpath"].endswith(".json") and x["role"] in ("data_dictionary", "qc_and_workorder"):
            try:
                loaded_doc = obj(load(w / x["snapshot"]))
                if x["role"] == "data_dictionary" or (isinstance(loaded_doc.get("columns"), dict) and loaded_doc["columns"]):
                    docs.append(loaded_doc)
            except (OSError, ValueError):
                pass
    columns = {}
    for doc in docs:
        columns.update(obj(doc.get("columns")))
    keys = next((doc["composite_key_fields"] for doc in docs if doc.get("composite_key_fields")), [])

    dict_chunks = [c for c in chunks_ if c["role"] == "dictionary" and not c["in_references"]]

    def _dict_cite_for(token):
        if not dict_chunks:
            return None, ""
        chosen = next((c for c in dict_chunks if token and token in c["text"]), dict_chunks[0])
        lines = [ln.strip() for ln in chosen["text"].splitlines() if ln.strip()]
        qline = next((ln[:120] for ln in lines if token and token in ln), chunk_quote(chosen))
        return chosen["anchor"], qline

    def cite():
        if wo_chunk:
            return dict(
                rule_source="workorder", anchor=wo_chunk["anchor"], quote=chunk_quote(wo_chunk)
            )
        return dict(
            rule_source="inferred_from_schema",
            rationale="skeleton placeholder; confirm against the real dictionary or workorder before freezing",
        )

    mappings = []
    for t in inv["tables"]:
        for col in t["columns"]:
            desc = obj(columns.get(col))
            entry = dict(
                table_id=t["table_id"],
                raw_col=col,
                canonical_col=desc.get("canonical_col") or col,
                type=desc.get("type") or "text",
            )
            for k in ("source_unit", "target_unit", "precision_policy", "date_policy", "decimal_comma", "thousands_comma"):
                if k in desc:
                    entry[k] = desc[k]
            if desc.get("type") in ("number", "integer") and not desc.get("decimal_comma") and not desc.get("thousands_comma"):
                asset_obj = next((a for a in inv["assets"] if a["asset_id"] == t["asset_id"]), None)
                if asset_obj:
                    try:
                        cidx = t["columns"].index(col)
                        trows_col = [norm(r[cidx]) for r in table_rows(w, asset_obj, t)[:200] if cidx < len(r)]
                        if any(re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+\.\d+(?:\s*[a-zA-Zμ°%].*)?", v) for v in trows_col) and not any(re.fullmatch(r"[+-]?\d+,\d{1,2}(?:\s*[a-zA-Zμ°%].*)?", v) for v in trows_col):
                            entry["thousands_comma"] = True
                    except Exception:
                        pass
            if desc and dict_chunk:
                anc, ql = _dict_cite_for(col)
                entry.update(
                    rule_source="dictionary",
                    anchor=anc or dict_chunk["anchor"],
                    quote=ql or chunk_quote(dict_chunk),
                )
            else:
                entry.update(
                    rule_source="inferred_from_schema",
                    rationale="header-only placeholder; confirm semantics and units against evidence",
                )
            mappings.append(entry)
    qc_rules = []
    for col, desc in columns.items():
        desc = obj(desc)
        if desc.get("type") in ("number", "integer") and any(k in desc for k in ("min", "max")):
            rule = dict(
                column=desc.get("canonical_col") or col,
                kind="physical_qc_bound",
                action="flag_only",
            )
            for k in ("min", "max"):
                if k in desc:
                    rule[k] = desc[k]
            if dict_chunk:
                anc, ql = _dict_cite_for(col)
                rule.update(
                    rule_source="dictionary",
                    anchor=anc or dict_chunk["anchor"],
                    quote=ql or chunk_quote(dict_chunk),
                )
            else:
                rule.update(cite())
            qc_rules.append(rule)
    unit_rules = []
    seen_unit_pairs = set()
    assets_map = {a["asset_id"]: a for a in inv["assets"]}

    def _find_unit_cite(unit_raw, col_raw, can_col):
        u_norm = _norm_unit_tok(unit_raw)
        unit_toks = [t for t in (unit_raw, u_norm) if t]
        col_toks = [t for t in (col_raw, can_col) if t]
        def _norm_u(s):
            return norm(s).replace("μ", "u").replace("µ", "u").replace("℃", "degc").replace("°c", "degc").lower()
        for pool in (wo_chunks, dict_chunks_all):
            for ch in pool:
                if any(tok.lower() in _norm_u(ch["text"]) for tok in unit_toks):
                    lines_c = [ln.strip() for ln in ch["text"].splitlines() if ln.strip()]
                    matched_ln = next((ln for ln in lines_c if any(tok.lower() in _norm_u(ln) for tok in unit_toks)), None)
                    if matched_ln is None:
                        matched_ln = next((ln for ln in lines_c if any(tok.lower() in _norm_u(ln) for tok in col_toks)), None)
                    q = chunk_quote(ch)
                    if matched_ln:
                        if len(matched_ln) <= 120:
                            q = matched_ln
                        else:
                            idx = min((_norm_u(matched_ln).find(tok.lower()) for tok in unit_toks if tok.lower() in _norm_u(matched_ln)), default=0)
                            start = max(0, idx - 30) if idx >= 90 else 0
                            while start > 0 and start < len(matched_ln) and matched_ln[start - 1].isalnum():
                                start -= 1
                            q = matched_ln[start : start + 120]
                    src_lbl = "workorder" if ch["role"] == "workorder" else "dictionary"
                    return dict(rule_source=src_lbl, anchor=ch["anchor"], quote=q)
        return None

    for t in inv["tables"]:
        aobj = assets_map.get(t["asset_id"])
        try:
            trows = table_rows(w, aobj, t) if aobj else []
        except Exception:
            trows = []
        for cidx, raw_col in enumerate(t["columns"]):
            desc = obj(columns.get(raw_col))
            if desc.get("type") not in ("number", "integer"):
                continue
            target_u = desc.get("target_unit") or desc.get("source_unit")
            if not target_u:
                continue
            can_col = desc.get("canonical_col") or raw_col
            cand_units = []
            if desc.get("source_unit"):
                cand_units.append(desc["source_unit"])
            for r in trows:
                if cidx < len(r):
                    m_u = re.fullmatch(NUMBER + r"\s*([a-zA-Zμ°%][\w°%·/^*.-]*)", norm(r[cidx]))
                    if m_u and m_u[1] not in cand_units:
                        cand_units.append(m_u[1])
            for src_u in cand_units:
                su_norm = _norm_unit_tok(src_u)
                tu_norm = _norm_unit_tok(target_u)
                if su_norm == tu_norm:
                    continue
                if (can_col, su_norm, tu_norm) in seen_unit_pairs:
                    continue
                conv = _exact_unit_factor_offset(src_u, target_u)
                if not conv:
                    continue
                ucite = _find_unit_cite(src_u, raw_col, can_col)
                if not ucite and src_u == desc.get("source_unit"):
                    ucite = cite()
                if not ucite:
                    continue
                seen_unit_pairs.add((can_col, su_norm, tu_norm))
                unit_rules.append(dict(column=can_col, source_unit=src_u, target_unit=target_u, factor=conv[0], offset=conv[1], **ucite))

    plan = dict(
        table_granularity=inv["table_granularity"],
        prohibit_imputation=inv["prohibit_imputation"],
        prohibit_population_inference=True,
        column_mappings=mappings,
        missing_rules=[dict(state=state, obs_flag=flag, **cite()) for state, flag in FLAGS.items()],
        unit_rules=unit_rules,
        qc_rules=qc_rules,
        dedup_policy=dict(composite_key_fields=list(keys), keep_strategy="first", conflict_action="retain_and_flag", union_aligned_tables=len(inv["tables"]) > 1, **cite()),
    )
    write(w / "cleaning_plan_skeleton.json", plan)
    default_claim_texts = {
        "inventory_snapshot": "只读输入快照盘点完成，保持原始粒度与防插补约束不变。",
        "missingness_isolation": "真零已按实测保留，未检出、低于检出限、缺失哨兵及无效格均留空隔离。",
        "unit_and_precision": "受权单位换算已按精确系数与偏移量执行并保留有效数字与原值日志。",
        "dedup_and_conflicts": "跨表字段对齐后按复合主键合并一致重复，同键异值冲突均予以保留并标记。",
        "outlier_and_exceptions": "物理越界及未解异常均仅作标记与审计分流，未作插补或静默删改。",
        "reconciliation_and_rollback": "全流程审计链完整且回滚验证通过，所有交付严格守恒。",
    }
    claim_ref = wo_chunk or dict_chunk
    claims = []
    for i, category in enumerate(CATEGORIES, 1):
        claim = dict(
            id=f"C{i:02}",
            category=category,
            text=default_claim_texts.get(category, "已按只读快照与核验规则完成处理。"),
        )
        if claim_ref:
            claim.update(anchor=claim_ref["anchor"], quote=chunk_quote(claim_ref))
        else:
            claim.update(anchor="", quote="")
        claims.append(claim)
    payload = dict(
        unresolved_exceptions=["$audit"],
        duplicate_conflict_resolutions=[],
        uncertainty=["未解异常与越界值待原发布方核对（仅作定性表述，勿写裸行号或原始数值）；禁止插补、总体推断。"],
        claims=claims,
        contract_values={},
    )
    write(w / "reconciliation_payload_skeleton.json", payload)
    hints = _build_skeleton_hints(w, inv, chunks_, columns, keys)
    write(w / "skeleton_hints.json", hints)
    if not (w / "draft_scaffold.md").exists():
        write(w / "draft_scaffold.md", "本案按只读原件快照与规则锁执行清洗对账，未插补缺失值，不做总体推断。\n")


def bootstrap(a, w, case):
    notes = []
    problems = []
    case_obj = {}
    try:
        case_obj = obj(load(case))
        if not case_obj:
            problems.append("case.json is not a JSON object")
    except (OSError, ValueError) as e:
        problems.append("case unreadable: " + str(e)[:160])
    schema = discover_output_contract(case_obj, notes)
    result, errors = build_partial_result(
        schema,
        dict(
            case_id=case_obj.get("case_id"),
            status="partial",
            sources=[],
            uncertainty=["bootstrap checkpoint only"],
            change_records=[],
        ),
        notes,
    )
    write(a.output / "result.json", result)
    blockers = unique(problems + errors)
    write_partial_diagnostics(
        w,
        dict(
            phase="bootstrap",
            status="partial",
            pipeline_status="bootstrapped",
            case_id=case_obj.get("case_id"),
            result_errors=errors,
            contract_notes=notes,
            blocking_issues=blockers,
            pending=["inventory", "cleaning_plan", "execute", "reconcile", "compile", "audit"],
        ),
    )
    brief_text = compile_final_reply_brief(
        status="partial",
        deliverables=["result.json", "final_reply_brief.md"],
        findings=[
            "case_id=" + str(case_obj.get("case_id") or "pending") + "；已完成 bootstrap 保底建档（partial）。",
            "尚未完成数据盘点、清洗执行与八门禁对账。",
        ],
        warnings_or_gaps=blockers or ["仅完成 bootstrap 建档，待运行 inventory 与后续步骤。"],
        next_cmd="python3 -B \"$S/scripts/skill_runner.py\" inventory --work \"$W\" --input \"$I\" --output \"$O\"",
    )
    write(a.output / "final_reply_brief.md", brief_text)
    sync_state(
        w,
        input_dir=a.input or case.parent,
        output_dir=a.output,
        case_id=case_obj.get("case_id"),
        step="bootstrap",
        status="partial" if blockers else "bootstrapped",
        failed_step="bootstrap" if blockers else None,
        blocking_issues=blockers,
        resume_from_hint="inventory",
        next_cmd="python3 -B \"$S/scripts/skill_runner.py\" inventory --work \"$W\" --input \"$I\" --output \"$O\"",
        artifacts={"result": "result.json", "diagnostics": "partial_diagnostics.json"},
    )
    return dict(
        status="bootstrapped",
        case_id=case_obj.get("case_id"),
        result_errors=errors,
        blocking_issues=blockers,
    )


def inventory(a, w):
    root = a.input.resolve()
    case = (a.case or root / "case.json").resolve()
    task = (a.task or root / "task.md").resolve()
    if getattr(a, "bootstrap", False):
        return bootstrap(a, w, case)
    bad = []
    notes = []
    assets = []
    tables = []
    rules = []
    case_obj = {}
    exclude = {Path(x).as_posix() for x in a.exclude if Path(x).as_posix() != "."}
    case_seed = {}
    try:
        case_seed = obj(load(case))
    except (OSError, ValueError):
        pass
    early_notes = []
    early_schema = discover_output_contract(case_seed, early_notes)
    early, early_errors = build_partial_result(
        early_schema,
        dict(
            case_id=case_seed.get("case_id"),
            status="partial",
            sources=[],
            uncertainty=["inventory in progress"],
            change_records=[],
        ),
        early_notes,
    )
    write(a.output / "result.json", early)
    write_partial_diagnostics(
        w,
        dict(
            phase="inventory_start",
            status="partial",
            pipeline_status="inventory_start",
            result_errors=early_errors,
            contract_notes=early_notes,
            blocking_issues=[],
        ),
    )

    def scan(p):
        if p.is_symlink():
            bad.append("symlink " + str(p.relative_to(root)))
            return
        rel = str(p.relative_to(root))
        if rel != "." and rel in exclude:
            return
        try:
            mode = p.stat().st_mode
            if not mode & 0o444 or (p.is_dir() and not mode & 0o111):
                raise PermissionError()
            if p.is_dir():
                for x in sorted(p.iterdir()):
                    scan(x)
                return
            require(p.is_file(), "unsupported input")
            data = p.read_bytes()
        except (ValueError, OSError):
            bad.append("permission_denied " + rel)
            return
        aid = f"A{len(assets) + 1:02}"
        if any(Path(x["relpath"]).name == p.name for x in assets):
            aid += "-" + digest(rel.encode())[:7]
            notes.append("same_name " + rel)
        snap = "snapshots/raw/" + aid + "__" + re.sub(r"[^\w.-]", "_", p.name)[-80:]
        write(w / snap, data)
        try:
            os.chmod(w / snap, 0o444)
        except OSError:
            notes.append("snapshot chmod")
        role = "data_table"
        ext_low = p.suffix.lower()
        tabular_ext = ext_low in (".csv", ".tsv", ".xlsx", ".sqlite", ".db", ".sqlite3", ".jsonl")
        if p in (case, task):
            role = "qc_and_workorder"
        elif not tabular_ext and re.search("dictionary|dict|codebook|字典|字段", p.name, re.I):
            role = "data_dictionary"
        elif not tabular_ext and re.search(
            r"rule|work.?order|provenance|readme|工单|规则|说明|^qc[_-]", p.name, re.I
        ):
            role = "qc_and_workorder"
        elif ext_low in (".md", ".txt", ".pdf", ".docx") and re.search(
            r"methods|protocol|note|paper|article|supplement|appendix|guide|summary|scan|si[_-]?\d*|fig|文献|补充|附录|扫描", p.stem, re.I
        ):
            role = "rule_or_note"
        elif (
            ext_low
            not in ".json .jsonl .yaml .yml .md .txt .docx .pdf .csv .tsv .html .htm .xlsx .sqlite .db .sqlite3".split()
        ):
            role = "control_or_noise"
        assets.append(
            dict(
                asset_id=aid,
                relpath=rel,
                role=role,
                snapshot=snap,
                size_bytes=len(data),
                sha256=digest(data),
                mode=mode,
            )
        )

    scan(root)
    def priority(x):
        is_pdf = Path(x["relpath"]).suffix.lower() == ".pdf"
        if is_pdf:
            return 3
        if root / x["relpath"] == case:
            return 2
        return int(x["role"] == "rule_or_note")

    for x in sorted(assets, key=priority):
        path = root / x["relpath"]
        snap = w / x["snapshot"]
        try:
            role = x["role"]
            if path == case:
                case_obj = obj(load(snap))
                if not tables and path != task:
                    role = "embedded_case"
            elif role == "rule_or_note" and not tables:
                role = "data_table"
            s, ts, meta, info = decode(snap, role, a.stdlib_only)
            if x["role"] == "rule_or_note" and any(len(rows) > 1 for _, rows in ts):
                x["role"] = "data_table"
            for issue in info:
                is_aux_pdf = path.suffix.lower() == ".pdf" and bool(tables) and (x["role"] == "rule_or_note" or issue == "unextractable_scan_layer")
                (notes if (issue not in QC["blocking"] or is_aux_pdf) else bad).append(x["relpath"] + " " + issue)
            if x["role"] == "data_table" and not ts:
                if path.suffix.lower() in (".csv", ".tsv", ".xlsx", ".sqlite", ".db", ".jsonl"):
                    bad.append("empty_table " + x["relpath"])
                x["role"] = (
                    "rule_or_note" if path.suffix.lower() in (".md", ".txt") else "qc_and_workorder"
                )
            if x["role"] in ("data_dictionary", "qc_and_workorder", "rule_or_note"):
                rules.extend(chunks(x, s))
                if path == case:
                    for key, v in case_obj.items():
                        if re.search("dict|codebook|字典", key, re.I):
                            parts = list(
                                chunks(
                                    dict(
                                        x,
                                        role="data_dictionary",
                                        asset_id=x["asset_id"] + "-dict-" + digest(key.encode())[:6],
                                    ),
                                    encode_pretty(prune(v)),
                                )
                            )
                            rules.extend(parts)
            if x["role"] != "data_table" and role != "embedded_case":
                continue
            for index, (name, rows) in enumerate(ts):
                if len(rows) < 2:
                    if role != "embedded_case":
                        bad.append("empty_table " + x["relpath"])
                    continue
                cols, fp = profile(rows, meta)
                tid = f"T{len(tables) + 1:02}"
                tables.append(
                    dict(
                        table_id=tid,
                        asset_id=x["asset_id"],
                        index=index,
                        name=str(name),
                        columns=cols,
                        raw_data_rows=len(rows) - 1,
                        preview=[list(map(lambda v: scalar(v)[:60], r[:12])) for r in rows[1:4]],
                        storage_fault_profile=fp,
                    )
                )
        except Exception as e:
            msg_e = str(e)[:120]
            is_aux_pdf = path.suffix.lower() == ".pdf" and bool(tables) and (x["role"] == "rule_or_note" or "unextractable_scan_layer" in msg_e)
            if is_aux_pdf and x["role"] == "data_table":
                x["role"] = "rule_or_note"
            (notes if is_aux_pdf else bad).append("read_failed " + x["relpath"] + " " + msg_e)
    if not tables:
        bad.append("no usable tables")
    if case not in [root / x["relpath"] for x in assets] or not case_obj:
        bad.append("missing case")
    if not any(root / x["relpath"] == task for x in assets):
        notes.append("missing task")
    txt = "\n".join(c["text"] for c in rules if not c["in_references"])
    agg = bool(
        re.search(r"published|aggregate|汇总表|转录表", txt, re.I)
        or any(re.fullmatch("mean|sd|se|iqr|n|median", k, re.I) for t in tables for k in t["columns"])
    )
    for t in tables:
        t["id_candidates"] = [
            k for k in t["columns"] if re.search(r"id$|sample|batch|批次|编号", k, re.I)
        ]
        t["shared_columns"] = sorted(
            set(t["columns"]) & {k for u in tables if u != t for k in u["columns"]}
        )
    m = dict(input=str(root), assets=assets, exclude=sorted(exclude))
    write(w / "snapshot_manifest.json", m)
    write(w / "rule_chunks.json", rules)
    inv = dict(
        case_id=case_obj.get("case_id"),
        case_sha256=next((x["sha256"] for x in assets if root / x["relpath"] == case), ""),
        task_sha256=next((x["sha256"] for x in assets if root / x["relpath"] == task), ""),
        manifest_sha256=signature(m),
        rule_chunks_sha256=signature(rules),
        tables=tables,
        assets=assets,
        table_granularity="published_aggregate_table" if agg else "raw_observations",
        prohibit_imputation=agg
        or bool(
            re.search(
                r"禁止?插补|不得填补|no imputation|do not impute|prohibit_imputation.?:\s*true",
                txt,
                re.I,
            )
        ),
        prohibit_population_inference=True,
        blocking_issues=bad,
        advisory_issues=notes,
    )
    write(w / "data_inventory.json", inv)
    brief_digest = [
        inv["table_granularity"] + " prohibit_imputation=" + str(inv["prohibit_imputation"]) + " 禁推总体",
        str(bad)[:160],
    ]
    brief_digest.extend(str(x["asset_id"]) + " " + str(x["role"]) + " " + str(x["relpath"]) for x in assets)
    for t in tables:
        f = t["storage_fault_profile"]
        brief_digest.append(
            str(t["table_id"]) + " " + str(t["asset_id"]) + " " + str(t["raw_data_rows"]) + "x" + str(len(t["columns"])) + " " + str(f.get("encoding")) + " ragged=" + str(len(f["ragged_rows"])) + " " + str(f["counts"])[:120] + " " + str(t["columns"])[:120] + "\n" + str(t["preview"])[:195]
        )
    brief_digest.extend(c["anchor"] + c["text"][:90] for c in rules if not c["in_references"])
    write(w / "inventory_digest.md", "\n".join(brief_digest)[:1800])
    final_notes = []
    schema = discover_output_contract(case_obj, final_notes)
    result, result_errors = build_partial_result(
        schema,
        dict(
            case_id=inv["case_id"],
            status="partial",
            sources=assets,
            uncertainty=bad + notes + ["inventory only"],
            change_records=[],
        ),
        final_notes,
    )
    write(a.output / "result.json", result)
    write_partial_diagnostics(
        w,
        dict(
            phase="inventory",
            status="partial",
            pipeline_status="inventory_ready" if not bad else "inventory_blocked",
            case_id=inv["case_id"],
            result_errors=result_errors,
            contract_notes=final_notes,
            blocking_issues=bad,
            pending=[
                "cleaning_plan",
                "reconciliation_payload",
                "quality_reconcile",
                "contract_compile",
                "consistency_audit",
            ],
        ),
    )
    emit_skeletons(w, inv)
    if not (a.output / "final_reply_brief.md").is_file() or a.output:
        inv_brief = compile_final_reply_brief(
            status="partial",
            deliverables=["result.json", "final_reply_brief.md"],
            findings=[
                "case_id=" + str(inv["case_id"]) + "；粒度 " + str(inv["table_granularity"]) + "；发现 " + str(len(tables)) + " 张表、" + str(len(assets)) + " 份资产。",
                "已生成 cleaning_plan_skeleton.json、reconciliation_payload_skeleton.json 与 skeleton_hints.json，待冻结计划并完成清洗审计。",
            ],
            warnings_or_gaps=bad or notes or ["盘点阶段结果，尚未完成清洗与八门禁核验。"],
            next_cmd="python3 -B \"$S/scripts/skill_runner.py\" plan --work \"$W\" --plan \"$W/cleaning_plan.json\"",
        )
        write(a.output / "final_reply_brief.md", inv_brief)
    sync_state(
        w,
        input_dir=root,
        output_dir=a.output,
        case_id=inv["case_id"],
        step="inventory",
        status="partial" if bad else "in_progress",
        failed_step="inventory" if bad else None,
        blocking_issues=bad,
        advisory_issues=notes,
        resume_from_hint="plan" if not bad else "inventory",
        next_cmd="python3 -B \"$S/scripts/skill_runner.py\" plan --work \"$W\" --plan \"$W/cleaning_plan.json\"",
        artifacts={
            "inventory": "data_inventory.json",
            "hints": "skeleton_hints.json",
            "plan_skeleton": "cleaning_plan_skeleton.json",
            "payload_skeleton": "reconciliation_payload_skeleton.json",
        },
    )
    return dict(
        inventory_sha256=signature(inv),
        tables=len(tables),
        result_errors=result_errors,
        blocking_issues=bad,
    )


if __name__ == "__main__":
    sys.exit(cli("data_inventory", inventory))
