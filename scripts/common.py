"""Shared I/O, evidence matching, PDF readers and contract validation."""

import argparse, base64, csv, copy, datetime as dt, hashlib, io, json, os, re, shlex
import subprocess, sys, tempfile, time, unicodedata, zlib
from pathlib import Path
from collections import Counter, defaultdict
from decimal import Decimal as D, InvalidOperation, getcontext

getcontext().prec = 28
csv.field_size_limit(32000000)
VERSION = "1.0"
ROOT = Path(__file__).resolve().parents[1]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def hashfile(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def load(path):
    return json.loads(Path(path).read_text("utf-8-sig"))


def write(path, obj):
    path = Path(path)
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o755)
        except OSError:
            pass
    data = obj if isinstance(obj, bytes) else (obj if isinstance(obj, str) else dump(obj)).encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    tmp_path = f.name
    try:
        os.chmod(tmp_path, 0o644)
    except OSError:
        pass
    os.replace(tmp_path, path)


def yaml(text):
    """Indentation maps/sequences, scalar values and JSON flow syntax. No evaluation."""
    try:
        return json.loads(text)
    except ValueError:
        pass
    rows = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s in ("---", "..."):
            continue
        n = len(line) - len(line.lstrip())
        if (
            s.startswith("- ")
            and not s[2:].startswith(("'", '"'))
            and re.match(r'[^{}"\[\]]+:(?: |$)', s[2:])
        ):
            rows.append((n, "-"))
            n, s = n + 2, s[2:]
        rows.append((n, s))

    def scalar(s):
        try:
            return json.loads(s)
        except ValueError:
            if s.startswith("[") and s.endswith("]"):
                return [scalar(a.strip()) for a in s[1:-1].split(",") if a.strip()]
            return s.strip("'")

    def sequence(i):
        return rows[i][1] == "-" or rows[i][1].startswith("- ")

    def block(i, depth, indentless=False):
        seq = sequence(i)
        out = [] if seq else {}
        while i < len(rows) and rows[i][0] == depth:
            if indentless and not sequence(i):
                break
            s = rows[i][1]
            i += 1
            if seq:
                if not s.startswith("-"):
                    raise ValueError("mixed YAML block")
                value = s[1:].strip()
            else:
                match = re.match(r"""("[^"]*"|'[^']*'|[^:]+)(:)(.*)""", s)
                key, sep, value = match.groups() if match else ("", "", "")
                if not sep:
                    raise ValueError("unsupported YAML")
                key, value = key.strip(" \"'"), value.strip()
            if not value and not seq and i < len(rows) and rows[i][0] == depth and sequence(i):
                value, i = block(i, depth, True)
            elif not value and i < len(rows) and rows[i][0] > depth:
                value, i = block(i, rows[i][0])
            else:
                value = scalar(value)
            if seq:
                out.append(value)
            else:
                out[key] = value
        return out, i

    if not rows:
        return {}
    result, end = block(0, rows[0][0])
    if end != len(rows):
        raise ValueError("YAML indentation")
    return result


def normalize(s, join=False):
    s = unicodedata.normalize("NFKC", s).replace("\u00ad", "")
    s = re.sub("[‐‑‒–—―−]", "-", s)
    s = s.translate(str.maketrans("‘’“”", "''\"\""))
    if join:
        s = re.sub(r"(?<=\w)-[ \t]*\n\s*(?=\w)", "", s)
    return re.sub(r"\s+", " ", re.sub(r"-\s*\n\s*", "-", s)).strip()


BODY_HEADING = re.compile(
    r"[#\s\d.IVX-]*(?:Appendix|Supplementary|Supporting Information|Extended Data|Tables|Figures|"
    r"Introduction|Methods|Results|Discussion|Conclusions?|附录|补充材料|引言|方法|结果|讨论)"
    r"(?:\s*(?:[A-Z]\d*|\d+|Materials?|Information|Methods|Tables|Figures))?"
    r"(?:\s*[:：–—-].*)?",
    re.I,
)


def leaves_references(title, line):
    if len(title) > 80 or re.search(r"[.。]$|https?://|doi|\b(?:19|20)\d{2}\b|10\.\d+/", title, re.I):
        return False
    parts = re.split(r"[:：–—-]", title.lstrip("- "), maxsplit=1)
    if len(parts) == 1 or not parts[1].strip():
        return True
    head, subtitle = parts
    if re.search(
        r"\b(?:press|publisher\w*|springer|elsevier|wiley|proceedings|journal|vol|pp?|pages?|eds?|"
        r"et al|review)\b|^\s*in\b|\d+\s*[-–—]\s*\d+|出版社|综述|第.+页",
        subtitle,
        re.I,
    ):
        return False
    return bool(
        re.match(r"^(?:#|\d|[IVX]+\.|\\(?:sub)*section)", line)
        or re.search(
            r"\b(?:Appendix|Supplementary|Supporting Information|Extended Data)\b|附录|补充材料",
            head,
            re.I,
        )
    )


TYPES = {
    "array": list,
    "object": dict,
    "string": str,
    "integer": int,
    "number": (float, int),
    "boolean": bool,
    "null": type(None),
}
ANNOTATIONS = {
    "type",
    "description",
    "title",
    "nullable",
    "required",
    "properties",
    "additionalProperties",
    "items",
    "enum",
    "const",
    "default",
    "examples",
    "$schema",
    "$id",
    "minItems",
    "minLength",
    "minimum",
    "maximum",
}
WRAPS = (
    "output_contract",
    "result.json",
    "schema",
    "json_schema",
    "result_schema",
    "output_schema",
    "contract",
    "result",
    "output",
    "response_format",
    "structure",
    "result_json",
    "response_schema",
    "result_json_schema",
)


sha256_bytes = digest
atomic_write_text = atomic_write_json = write
normalize_text = normalize


def obj(v):
    return v if isinstance(v, dict) else {}


def arr(v):
    return v if isinstance(v, list) else []


def string(v):
    return v.strip() if isinstance(v, str) else ""


def unique(values):
    return list(dict.fromkeys(values))


def signature(value):
    return digest(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode())


def lines(rows):
    return "".join(json.dumps(x, ensure_ascii=False, default=str) + "\n" for x in rows)


def readlines(path):
    return [json.loads(x) for x in Path(path).read_text("utf8").splitlines() if x.strip()]


def csv_text(rows, keys):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(keys)
    for row in rows:
        w.writerow(
            [
                json.dumps(row[k], ensure_ascii=False)
                if isinstance(row.get(k), (list, dict))
                else row.get(k)
                for k in keys
            ]
        )
    return out.getvalue()


def pdf_text(raw):
    """Best effort for simple text streams. Never infer text from image bytes."""

    def unhex(h):
        h = re.sub(rb"\s", b"", h)
        return bytes.fromhex((h + b"0" * (len(h) % 2)).decode())

    streams, cmap = [], {}
    for m in re.finditer(rb"\bstream\r?\n(.*?)\r?\n?endstream", raw, re.S):
        data = m[1]
        header = raw[max(0, m.start() - 250) : m.start()].split(b"endobj")[-1]
        try:
            for codec in re.findall(rb"/(ASCII85Decode|FlateDecode)\b", header):
                if codec == b"ASCII85Decode":
                    data = base64.a85decode(data.strip(), adobe=True)
                else:
                    data = zlib.decompressobj().decompress(data, 16000000)
        except (ValueError, zlib.error):
            continue
        streams.append(data)
        for kind, block in re.findall(rb"begin(bfchar|bfrange)(.*?)end\1", data, re.S):
            for line in block.splitlines():
                try:
                    vals = [unhex(v) for v in re.findall(rb"<([a-fA-F\d]+)>", line)]
                    start = int.from_bytes(vals[0], "big")
                    if kind == b"bfchar":
                        cmap[vals[0]] = vals[1].decode("utf-16-be")
                        continue
                    for i in range(min(65536, int.from_bytes(vals[1], "big") - start + 1)):
                        dest = (
                            vals[2 + i]
                            if b"[" in line
                            else (int.from_bytes(vals[2], "big") + i).to_bytes(len(vals[2]), "big")
                        )
                        cmap[(start + i).to_bytes(len(vals[0]), "big")] = dest.decode("utf-16-be")
                except (ValueError, IndexError, OverflowError):
                    continue

    widths = sorted({len(k) for k in cmap if k}, reverse=True)

    def decode(t):
        if t.startswith(b"<"):
            data = unhex(t[1:-1])
        else:
            data = re.sub(
                rb"\\([0-7]{1,3}|.)",
                lambda m: (
                    bytes([int(m[1], 8) % 256])
                    if m[1][:1] in b"01234567"
                    else {b"n": b"\n", b"t": b"\t"}.get(m[1], m[1])
                ),
                t[1:-1],
            )
        if not cmap:
            return data.decode("utf-16" if data.startswith(b"\xfe\xff") else "cp1252", "replace")
        out, pos = [], 0
        while pos < len(data):
            width = next((w for w in widths if data[pos : pos + w] in cmap), 1)
            token = data[pos : pos + width]
            out.append(cmap.get(token, token.decode("cp1252", "replace")))
            pos += width
        return "".join(out)

    atom = rb"\((?:\\.|[^()\\])*\)|<[0-9a-fA-F\s]+>"
    pages = []
    for stream in streams:
        lines = []
        for block in re.findall(rb"\bBT\b(.*?)\bET\b", stream, re.S):
            for arg in re.findall(rb"(" + atom + rb"|\[.*?\])\s*(?:Tj|TJ|'|\x22)", block, re.S):
                lines.append("".join(decode(t) for t in re.findall(atom, arg, re.S)))
        if lines:
            pages.append("\n".join(lines))
    return "\f".join(pages)


def decode_text(data):
    candidates = ["utf-8-sig"]
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates.append("utf-16")
    for enc in candidates + ["gb18030", "cp1252"]:
        try:
            text = data.decode(enc)
        except UnicodeError:
            continue
        if enc == "utf-8-sig" and not data.startswith(b"\xef\xbb\xbf"):
            enc = "utf-8"
        notes = [] if enc == "utf-8" else ["decoded_as:" + enc]
        if "\0" in text:
            notes.append("nul_bytes")
        return text, enc, notes
    return data.decode("cp1252", "replace"), "cp1252", ["undecodable_bytes"]


PDF_BACKENDS = {
    "fitz": """import fitz
doc=fitz.open(p)
if doc.needs_pass and not doc.authenticate(''): raise ValueError('locked')
pages=[x.get_text('text') for x in doc]""",
    "pdftotext": None,
    "pypdf": """from pypdf import PdfReader
doc=PdfReader(p)
if doc.is_encrypted and not doc.decrypt(''): raise ValueError('locked')
pages=[x.extract_text() or '' for x in doc.pages]""",
    "pdfminer": "from pdfminer.high_level import extract_text\npages=extract_text(p).split('\\f')",
    "pdfplumber": "import pdfplumber\npages=[x.extract_text() or '' for x in pdfplumber.open(p,password='').pages]",
}


BAD_GLYPH = re.compile(r"�|\(cid:\d+\)")
UNSAFE_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f]")
MIN_READABLE = 20


def clean(s):
    return any(c.isalnum() for c in s) and not (BAD_GLYPH.search(s) or UNSAFE_CONTROL.search(s))


def extract_pdf(path, stdlib_only=False):
    path = Path(path).resolve()
    raw = path.read_bytes()
    locked = bool(re.search(rb"/Encrypt\s+(?:\d+\s+\d+\s+R\b|<<)", raw))
    images = len(re.findall(rb"/Subtype\s*/Image\b", raw))
    issues = []
    attempts = []
    text = ""
    engine = "none"
    base = {}
    best_fallback = None

    def consider(out, name):
        nonlocal text, engine, best_fallback
        if clean(out):
            text, engine = out, name
            return True
        if not locked or name != "stdlib":
            readable, lost = BAD_GLYPH.subn("", out)
            count = sum(c.isalnum() for c in readable)
            if lost and count >= MIN_READABLE and lost * 10 < count + lost:
                score = (count, -lost)
                if best_fallback is None or score > best_fallback[0]:
                    best_fallback = score, name, UNSAFE_CONTROL.sub("", out)
        return False

    if b"%%EOF" not in raw[-2048:] or b"%PDF-" not in raw[:1024]:
        issues.append("truncated_pdf")
    else:
        if not stdlib_only:
            for name, script in PDF_BACKENDS.items():
                cmd = ["pdftotext", "-enc", "UTF-8", str(path), "-"]
                if script:
                    cmd = [
                        sys.executable,
                        "-B",
                        "-c",
                        "import sys\np=sys.argv[1]\n"
                        + script
                        + "\nsys.stdout.buffer.write('\\f'.join(pages).encode())",
                        str(path),
                    ]
                attempts.append(name)
                try:
                    out = subprocess.run(
                        cmd, capture_output=True, check=True, timeout=30
                    ).stdout.decode("utf8", errors="replace")
                    if consider(out, name):
                        break
                except (subprocess.SubprocessError, OSError):
                    pass
        try:
            base = {"text": "" if locked else pdf_text(raw), "issues": []}
            issues.extend(base["issues"])
            if not text:
                attempts.append("stdlib")
                consider(base["text"], "stdlib")
        except Exception as exc:
            issues.append("stdlib:" + str(exc)[:120])
    status = "ok"
    if not text and best_fallback:
        _, engine, text = best_fallback
        issues.append("partial_glyph_loss")
    elif not text and (locked or "truncated_pdf" in issues or not images):
        status = "corrupt_or_encrypted"
    elif images and sum(c.isalnum() for c in text) < min(MIN_READABLE, max(8, images * 3)):
        status = "unextractable_scan_layer"
    # Stream exporters terminate pages. Page-list backends only join them.
    if engine in ("pdftotext", "pdfminer"):
        text = text.rstrip("\r\n \t")
        n = text.count("\f") + 1
        real_blank = n in (base.get("empty_pages") or []) and n == base["text"].count("\f") + 1
        if not real_blank:
            text = text.removesuffix("\f")
    pages = [(i, p.splitlines()) for i, p in enumerate(text.split("\f"), 1)] if status == "ok" else []
    meta = base.get("metadata") or {}

    if status == "ok" and any(not any(s.strip() for s in ls) for _, ls in pages):
        issues.append("empty_pdf_page")
    return dict(
        pages=pages,
        metadata=meta,
        status=status,
        extractor=engine,
        issues=issues,
        encrypted=locked,
        attempts=attempts,
        two_column_pages=base.get("two_column_pages") or [],
        annotations=base.get("annotations") or [],
    )


def quote_in_text(quote, text):
    if not string(quote) or not string(text):
        return False

    def form(s):
        return normalize(re.sub(r"(?<=\w)[-‐‑]\s*\n\s*(?=\w)", "\ue000", s))

    hay = form(text)
    for join in (False, True):
        parts = [p.strip() for p in re.split(r"\.{3,}", normalize(quote, join))]
        if not all(parts):
            continue
        pos = 0
        for part in parts:
            if not part:
                break
            if "\ue000" in hay or part[0].isdigit() or part[-1].isdigit():
                pattern = "\ue000?".join("[-\ue000]" if c == "-" else re.escape(c) for c in part)
                if part[0].isdigit():
                    pattern = r"(?<![\d.])" + pattern
                if part[-1].isdigit():
                    pattern = pattern + r"(?!\d|\.\d)"
                m = re.search(pattern, hay[pos:])
                if not m:
                    break
                pos += m.end()
            else:
                index = hay.find(part, pos)
                if index < 0:
                    break
                pos = index + len(part)
        else:
            return True
    return False


ANCHOR = re.compile(r"\[[\w.-]+:[\w.-]+:p\d+:para\d+:l\d+-l\d+\]")


def compact_anchors(anchors, max_n=12):
    if isinstance(anchors, str):
        matches = list(ANCHOR.finditer(anchors))
        if len(matches) <= max_n:
            return anchors
        pos = matches[max_n].start()
        return (
            anchors[:pos].rstrip(" ,|–-")
            + f" …(+{len(matches) - max_n}) "
            + ANCHOR.sub("", anchors[pos:]).strip(" ,|[]–-")
        )
    return compact_anchors(" ".join(anchors), max_n)


def compact(text):
    return "\n".join(compact_anchors(x) for x in text.split("\n"))


def discover_output_contract(case_obj, notes=None):
    notes = [] if notes is None else notes
    raw = obj(case_obj).get("output_contract")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {"text_spec": raw}

    def unpack(x):
        if not isinstance(x, dict):
            return x
        x = x.copy()
        for key in WRAPS:
            val = x.get(key)
            if isinstance(val, str) and val.strip().startswith("{"):
                try:
                    val = json.loads(val)
                except ValueError:
                    continue
            if isinstance(val, dict):
                x[key] = unpack(val)
        return x

    raw = unpack(raw)

    def structured(x):
        return isinstance(x, dict) and (
            bool(
                set(x)
                & {
                    "type",
                    "properties",
                    "fields",
                    "required",
                    "required_fields",
                    "anyOf",
                    "oneOf",
                    "$ref",
                    "$schema",
                }
            )
            or any(structured(x.get(k)) for k in WRAPS)
        )

    def unwrap(x):
        if not isinstance(x, dict) or "properties" in x:
            return x
        for k in WRAPS:
            if structured(x.get(k)):
                return {
                    **{
                        j: x[j]
                        for j in ("required", "additionalProperties", "$defs", "definitions")
                        if j in x
                    },
                    **unwrap(x[k]),
                }
        return x

    raw = unwrap(raw)
    if not raw or obj(raw).get("text_spec") or isinstance(raw, str):
        notes.append("text_spec: " + str(raw) if raw else "fallback contract")
        return load(ROOT / "schemas/result_fallback.schema.json")
    if isinstance(raw, list):
        raw = {"fields": raw}
    raw = obj(raw).copy()
    if "properties" in raw or "required" in raw:
        for key in WRAPS:
            if key in raw and isinstance(raw[key], str) and raw[key].endswith(".json"):
                notes.append("artifact filename " + raw.pop(key))
    fields = raw.pop("fields", None) or raw.pop("required_fields", None)
    if isinstance(fields, list):
        fields = {
            v if isinstance(v, str) else string(obj(v).get("name") or obj(v).get("key")): obj(v)
            for v in fields
        }
        fields.pop("", None)
    if isinstance(fields, dict):
        raw["properties"] = fields
    if not set(raw) & {"type", "properties", "oneOf", "anyOf", "allOf", "$ref"}:
        raw["properties"] = {k: raw.pop(k) for k in list(raw) if k not in ANNOTATIONS}

    ANNOTATED = ANNOTATIONS | {
        "$ref",
        "$defs",
        "definitions",
        "anyOf",
        "oneOf",
        "allOf",
        "pattern",
        "uniqueItems",
        "maxItems",
        "maxLength",
        "exclusiveMinimum",
        "exclusiveMaximum",
    }

    def shape(v):
        if isinstance(v, str) and v in TYPES:
            return {"type": v}
        if isinstance(v, bool):
            return v
        if not isinstance(v, dict):
            notes.append("descriptive field: " + str(v))
            return {}
        out = v.copy()
        for k in v.keys() - ANNOTATED:
            notes.append("unverified annotation: " + k)
        for k in ("properties", "$defs", "definitions"):
            if k in v:
                out[k] = {name: shape(val) for name, val in obj(v[k]).items()}
        if "items" in v:
            out["items"] = shape(v["items"])
        for k in ("anyOf", "oneOf", "allOf"):
            if k in v:
                out[k] = list(map(shape, arr(v[k])))
        return out

    return shape(raw)


def resolve_spec(s, root):
    seen = set()
    while isinstance(s, dict) and "$ref" in s:
        ref = s["$ref"]
        dest = root
        if not string(ref).startswith("#/") or ref in seen:
            raise ValueError("unsupported reference " + str(ref))
        seen.add(ref)
        for key in ref[2:].split("/"):
            key = key.replace("~1", "/").replace("~0", "~")
            dest = dest[int(key)] if isinstance(dest, list) else dest[key]
        s = {**dest, **{k: v for k, v in s.items() if k != "$ref"}} if isinstance(dest, dict) else dest
    return s


def validate_against_contract(value, contract, notes):
    def check(v, s, path):
        s = resolve_spec(s, contract)
        if s is False:
            return [path + " forbidden"]
        s = obj(s)
        if v is None and s.get("nullable"):
            return []
        errs = []
        for kind in ("anyOf", "oneOf", "allOf"):
            if kind in s:
                variants = arr(s[kind])
                count = sum(not check(v, r, path) for r in variants)
                if not {"anyOf": count > 0, "oneOf": count == 1, "allOf": count == len(variants)}[kind]:
                    errs.append(path + " " + kind)
        types = s.get("type") or []
        if isinstance(types, str):
            types = [types]
        known = [t for t in arr(types) if string(t) in TYPES]
        if known != types:
            notes.append(path + " unknown type")
        if known and not any(
            isinstance(v, TYPES[t]) and not (type(v) == bool and t in ("number", "integer"))
            for t in known
        ):
            return [path + " expected " + str(types)]
        if ("enum" in s and v not in arr(s["enum"])) or ("const" in s and s["const"] != v):
            errs.append(path + " enum/const")
        if isinstance(v, dict):
            for k in arr(s.get("required")):
                if k not in v:
                    errs.append(path + "." + str(k) + " missing")
            for k, x in v.items():
                sub = obj(s.get("properties")).get(k)
                if sub is None:
                    sub = s.get("additionalProperties")
                if sub is not None:
                    errs += check(x, sub, path + "." + k)
        if isinstance(v, list) and "items" in s:
            for i, x in enumerate(v):
                errs += check(x, s["items"], f"{path}[{i}]")
        if isinstance(v, list) and s.get("uniqueItems") and len(set(map(signature, v))) != len(v):
            errs.append(path + " duplicates")
        if isinstance(v, str) and s.get("pattern") and not re.search(s["pattern"], v):
            errs.append(path + " pattern")
        if isinstance(v, (str, list)) or type(v) in (int, float):
            suffix = "Length" if isinstance(v, str) else "Items" if isinstance(v, list) else "imum"
            num = len(v) if suffix != "imum" else v
            for k, sign in [("min", 1), ("max", -1)]:
                bound = s.get(k + suffix)
                if bound is not None and sign * num < sign * bound:
                    errs.append(path + " " + k + suffix)
                exc = s.get("exclusive" + k.capitalize() + "imum")
                if suffix == "imum" and exc is not None and sign * num <= sign * exc:
                    errs.append(path + " exclusive " + k)
        return errs

    try:
        return check(value, contract, "$")
    except (ValueError, KeyError, IndexError, TypeError, re.error, RecursionError) as exc:
        return ["contract: " + str(exc)]


def properties(contract):
    try:
        return obj(obj(resolve_spec(contract, contract)).get("properties"))
    except (ValueError, KeyError, IndexError, TypeError):
        return {}


def closed(contract):
    try:
        return obj(resolve_spec(contract, contract)).get("additionalProperties") is False
    except (ValueError, KeyError, IndexError, TypeError):
        return False


def field(contract, k):
    try:
        return obj(resolve_spec(properties(contract).get(k), contract))
    except (ValueError, KeyError, IndexError, TypeError):
        return {}


def set_status_alias(out, contract, partial=False):
    if closed(contract) and "status" not in properties(contract):
        out.pop("status", None)
        return
    spec = field(contract, "status")
    choices = arr(spec.get("enum")) or ([spec["const"]] if "const" in spec else [])
    for sub in arr(spec.get("anyOf")) + arr(spec.get("oneOf")):
        choices = choices + arr(obj(sub).get("enum")) + ([sub["const"]] if "const" in obj(sub) else [])
    aliases = (
        ("partial", "incomplete", "pending", "blocked", "failed", "error")
        if partial
        else ("complete", "completed", "ok", "success", "done")
    )
    for a in aliases:
        for v in choices:
            if string(v).lower() == a:
                out["status"] = v
                return
    if choices and partial:
        out.pop("status", None)
    else:
        out["status"] = aliases[0]


def project_to_contract(contract, base, extra, overrides, notes):
    data = {**obj(extra), **base}

    def project(v):
        if isinstance(v, str) and v.startswith("$."):
            x = data
            for key in v[2:].split("."):
                if isinstance(x, list) and key.isdigit() and int(key) < len(x):
                    x = x[int(key)]
                elif key in obj(x):
                    x = x[key]
                else:
                    notes.append("missing projection " + v)
                    return None
            return copy.deepcopy(x)
        if isinstance(v, list):
            return [project(x) for x in v]
        if isinstance(v, dict):
            return {k: project(x) for k, x in v.items()}
        return v

    out = copy.deepcopy(base) if not closed(contract) else {}
    for k in properties(contract):
        if k in data and data[k] is not None:
            out[k] = copy.deepcopy(data[k])
    if "summary" in out:
        spec = field(contract, "summary")
        types = []
        for t in [spec, *arr(spec.get("anyOf")), *arr(spec.get("oneOf"))]:
            kind = obj(t).get("type")
            types.extend(kind if isinstance(kind, list) else [kind])
        if "string" in types and not isinstance(out["summary"], str):
            out["summary"] = json.dumps(out["summary"], ensure_ascii=False)
        elif "array" in types and not isinstance(out["summary"], list):
            item = obj(spec.get("items")).get("type")
            out["summary"] = [
                json.dumps(out["summary"], ensure_ascii=False) if item == "string" else out["summary"]
            ]
        elif "object" in types and not isinstance(out["summary"], dict):
            out["summary"] = {"text": out["summary"]}
    out.update({k: v for k, v in project(obj(overrides)).items() if v is not None})
    for k in arr(contract.get("required")):
        if (
            k not in out
            and validate_against_contract(None, field(contract, k), []) == []
            and k in properties(contract)
        ):
            out[k] = None
    if "case_id" in base:
        out["case_id"] = base["case_id"]
    set_status_alias(out, contract)
    return out


RULES = load(ROOT / "config/cleaning_rules_and_units.yaml")
QC = load(ROOT / "config/qc_and_fault_taxonomy.yaml")
FLAGS = dict(
    true_zero="MEASURED_ZERO",
    not_detected="NOT_DETECTED",
    below_lod_or_loq="BELOW_LOD",
    entry_missing="MISSING_SENTINEL",
    invalid_or_unparseable="INVALID_RAW_VALUE",
)
CATEGORIES = "inventory_snapshot missingness_isolation unit_and_precision dedup_and_conflicts outlier_and_exceptions reconciliation_and_rollback".split()
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def scalar(x):
    return "" if x is None else str(x)


def norm(x):
    return unicodedata.normalize("NFKC", scalar(x)).strip().replace("−", "-")


def parse_num(v):
    s = norm(v)
    if len(s) > 500 or not re.fullmatch(NUMBER, s):
        return None
    try:
        x = D(s)
        return x if abs(x.adjusted()) <= 500 else None
    except InvalidOperation:
        return None


def missing(v):
    token = norm(v)
    if token == "Na":
        return ""
    s = token.casefold()
    if s == "nan":
        return "MISSING_SENTINEL"
    for k, words in RULES["missing"].items():
        if s in [norm(w).casefold() for w in words]:
            return FLAGS[k]
    if re.fullmatch(r"<\s*(?:lo[dq]|" + NUMBER + r")(?:\s*[a-zμ%/]+)?", s):
        return "BELOW_LOD"
    number = parse_num(s)
    if number == 0:
        return "MEASURED_ZERO"
    if number is not None and number in (-999, -9999, 99999):
        return "MISSING_SENTINEL"
    return ""


def require(cond, msg):
    if not cond:
        raise ValueError(msg)


def verify(w, original=True):
    m = load(w / "snapshot_manifest.json")
    root = Path(m["input"])
    if original:
        # A newly added readable file also invalidates the discovery result.
        names = {a["relpath"] for a in m["assets"]}

        def check_tree(directory):
            if not directory.stat().st_mode & 0o444 or not directory.stat().st_mode & 0o111:
                return
            try:
                entries = list(directory.iterdir())
            except PermissionError:
                return
            for path in entries:
                rel = str(path.relative_to(root))
                if rel in m["exclude"] or path.is_symlink():
                    continue
                if path.is_dir():
                    check_tree(path)
                elif path.is_file() and path.stat().st_mode & 0o444 and rel not in names:
                    try:
                        with path.open("rb"):
                            pass
                    except PermissionError:
                        continue
                    raise ValueError("unaccounted input " + rel)

        check_tree(root)
    for a in m["assets"]:
        p = w / a["snapshot"]
        require(
            p.resolve().is_relative_to((w / "snapshots/raw").resolve())
            and (root / a["relpath"]).resolve().is_relative_to(root),
            "unsafe manifest path",
        )
        require(not p.is_symlink() and hashfile(p) == a["sha256"], "snapshot drift " + a["relpath"])
        if original:
            p = root / a["relpath"]
            require(
                not p.is_symlink() and hashfile(p) == a["sha256"] and p.stat().st_mode == a["mode"],
                "input drift " + a["relpath"],
            )
    return m


def evidence(w, r, source=None):
    anchor = string(r.get("anchor"))
    q = string(r.get("quote"))
    for c in readlines(w / "rule_chunks.jsonl"):
        if c["anchor"] == anchor and not c["in_references"] and (not source or c["role"] == source):
            require(quote_in_text(q, c["text"]), "quote mismatch " + anchor)
            return
    raise ValueError("unverified anchor " + anchor)


class TraceLogger:
    def __init__(self, w):
        self.path = w / "tool_trace.jsonl"

    def record(self, tool, record):
        r = dict(
            tool=tool,
            replay_cmd=shlex.join(["python3", "-B", *sys.argv]),
            sha256=signature(record),
            timestamp=dt.datetime.now(dt.timezone.utc).isoformat(),
            **record,
        )
        with self.path.open("a", encoding="utf8") as f:
            f.write(lines([r]))
        try:
            os.chmod(self.path, 0o644)
        except OSError:
            pass


def cli(tool, fn):
    parser = argparse.ArgumentParser()
    for k in ("input", "work", "output", "case", "task", "plan", "payload", "draft-report"):
        parser.add_argument("--" + k, type=Path, required=k == "work")
    for k in (
        "stdlib-only",
        "rollback-verify",
        "append-missing-claims",
        "list",
        "faults",
        "dict",
        "workorder",
        "regex",
    ):
        parser.add_argument("--" + k, action="store_true")
    for k in ("table", "rows", "cols", "search", "projection"):
        parser.add_argument("--" + k)
    for k, n in [("limit", 20), ("offset", 0), ("max-chars", 6000), ("timeout", 30), ("retries", 0)]:
        parser.add_argument("--" + k, type=int, default=n)
    parser.add_argument("--exclude", nargs="*", default=[])
    if tool == "tool_runner":
        parser.add_argument("command", nargs=argparse.REMAINDER)
    a = parser.parse_args()
    w = a.work.resolve()
    a.work = w
    if a.rollback_verify:
        tool = "cleaning_rollback_verify"
    manifest = w / "snapshot_manifest.json"
    try:
        root = a.input or (Path(load(manifest)["input"]) if manifest.exists() else None)
    except (OSError, ValueError, TypeError, KeyError):
        root = None
        if tool != "consistency_audit":
            parser.error("damaged snapshot manifest")
    if root:
        root = root.resolve()
        for p in (w, a.output):
            if p and (p.resolve().is_relative_to(root) or root.is_relative_to(p.resolve())):
                parser.error("input must be isolated")
    w.mkdir(parents=True, exist_ok=True)
    logger = TraceLogger(w)
    try:
        result = fn(a, w)
        logger.record(tool, result)
        if tool in ("contract_compile", "consistency_audit"):
            write(a.output / "tool_trace.json", readlines(logger.path))
        if tool != "dataset_inspect":
            print(json.dumps(result, ensure_ascii=False)[:500])
        return 2 if result.get("blocking_issues") else 0
    except Exception as e:
        if os.getenv("CLEAN_DEBUG"):
            raise
        record = dict(blocking_issues=[type(e).__name__ + ": " + str(e)[:300]])
        write(w / (tool + "_errors.json"), record)
        logger.record(tool, record)
        print(dump(record)[:500])
        return 2
