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
    opts = "\t,;|"
    for j in range(n, min(len(rows), n + 8)):
        counts = [len(next(csv.reader([rows[j]], delimiter=d), [])) for d in opts]
        if max(counts) > 1:
            sep = opts[counts.index(max(counts))]
            n = j
            break
    meta.update(delimiter=sep, skipped_preamble_lines=n, delimiter_drift=[])
    table = list(csv.reader(io.StringIO("".join(rows[n:])), delimiter=sep, strict=True))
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
            s = dump(v)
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


def chunk_quote(c):
    rows = [l.strip() for l in c["text"].splitlines() if l.strip()]
    return max(rows, key=len)[:120] if rows else ""


def emit_skeletons(w, inv):
    chunks_ = readlines(w / "rule_chunks.jsonl")
    dict_chunk = next(
        (c for c in chunks_ if c["role"] == "dictionary" and not c["in_references"]), None
    )
    wo_chunk = next(
        (c for c in chunks_ if c["role"] == "workorder" and not c["in_references"]), None
    )
    docs = []
    for x in inv["assets"]:
        if x["role"] == "data_dictionary" and x["relpath"].endswith(".json"):
            try:
                docs.append(obj(load(w / x["snapshot"])))
            except (OSError, ValueError):
                pass
    columns = {}
    for doc in docs:
        columns.update(obj(doc.get("columns")))
    keys = next((doc["composite_key_fields"] for doc in docs if doc.get("composite_key_fields")), [])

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
            for k in ("source_unit", "target_unit", "precision_policy", "date_policy"):
                if k in desc:
                    entry[k] = desc[k]
            if desc and dict_chunk:
                entry.update(
                    rule_source="dictionary",
                    anchor=dict_chunk["anchor"],
                    quote=chunk_quote(dict_chunk),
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
                rule.update(
                    rule_source="dictionary",
                    anchor=dict_chunk["anchor"],
                    quote=chunk_quote(dict_chunk),
                )
            else:
                rule.update(cite())
            qc_rules.append(rule)
    plan = dict(
        table_granularity=inv["table_granularity"],
        prohibit_imputation=inv["prohibit_imputation"],
        prohibit_population_inference=True,
        column_mappings=mappings,
        missing_rules=[dict(state=state, obs_flag=flag, **cite()) for state, flag in FLAGS.items()],
        unit_rules=[],
        qc_rules=qc_rules,
        dedup_policy=dict(composite_key_fields=list(keys), **cite()),
    )
    write(w / "cleaning_plan_skeleton.json", plan)
    claims = []
    for i, category in enumerate(CATEGORIES, 1):
        claim = dict(
            id=f"C{i:02}",
            category=category,
            text="TODO: replace with a verified statement for " + category,
        )
        if wo_chunk:
            claim.update(anchor=wo_chunk["anchor"], quote=chunk_quote(wo_chunk))
        else:
            claim.update(anchor="", quote="")
        claims.append(claim)
    payload = dict(
        unresolved_exceptions=["$audit"],
        duplicate_conflict_resolutions=[],
        uncertainty=["TODO: unresolved items, granularity limits and prohibited population inference"],
        claims=claims,
        contract_values={},
    )
    write(w / "reconciliation_payload_skeleton.json", payload)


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
    write(
        w / "partial_diagnostics.json",
        dict(
            phase="bootstrap",
            case_id=case_obj.get("case_id"),
            result_errors=errors,
            contract_notes=notes,
            blocking_issues=unique(problems + errors),
        ),
    )
    return dict(
        status="bootstrapped",
        case_id=case_obj.get("case_id"),
        result_errors=errors,
        blocking_issues=unique(problems + errors),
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
    write(
        w / "partial_diagnostics.json",
        dict(
            phase="inventory_start",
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
            notes.append("snapshot chmod unsupported")
        role = "data_table"
        if p in (case, task):
            role = "qc_and_workorder"
        elif re.search("dictionary|dict|codebook|字典|字段", p.name, re.I):
            role = "data_dictionary"
        elif re.search(
            r"rule|work.?order|provenance|readme|工单|规则|说明|^qc[_-]", p.name, re.I
        ):
            role = "qc_and_workorder"
        elif p.suffix.lower() in (".md", ".txt") and re.search(
            r"methods|protocol|note|paper|article|supplement|appendix|guide|summary", p.stem, re.I
        ):
            role = "rule_or_note"
        elif (
            p.suffix.lower()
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
    # Resolve ambiguous documents after ordinary tables and the case fallback last.
    def priority(x):
        return 2 if root / x["relpath"] == case else int(x["role"] == "rule_or_note")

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
                (bad if issue in QC["blocking"] else notes).append(x["relpath"] + " " + issue)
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
                                    dump(prune(v)),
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
            bad.append("read_failed " + x["relpath"] + " " + str(e)[:120])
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
    write(w / "rule_chunks.jsonl", lines(rules))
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
    brief = [
        inv["table_granularity"] + f" prohibit_imputation={inv['prohibit_imputation']} 禁推总体",
        str(bad)[:160],
    ]
    brief.extend(f"{x['asset_id']} {x['role']} {x['relpath']}" for x in assets)
    for t in tables:
        f = t["storage_fault_profile"]
        brief.append(
            f"{t['table_id']} {t['asset_id']} {t['raw_data_rows']}x{len(t['columns'])} {f.get('encoding')} ragged={len(f['ragged_rows'])} {str(f['counts'])[:120]} {str(t['columns'])[:120]}\n{str(t['preview'])[:195]}"
        )
    brief.extend(c["anchor"] + c["text"][:90] for c in rules if not c["in_references"])
    write(w / "inventory_digest.md", "\n".join(brief)[:1800])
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
    write(
        w / "partial_diagnostics.json",
        dict(
            phase="inventory",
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
    return dict(
        inventory_sha256=signature(inv),
        tables=len(tables),
        result_errors=result_errors,
        blocking_issues=bad,
    )


if __name__ == "__main__":
    sys.exit(cli("data_inventory", inventory))
