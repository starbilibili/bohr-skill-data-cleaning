"""Shared I/O, evidence matching, PDF readers and contract validation."""

import argparse, base64, csv, copy, datetime as dt, hashlib, io, json, math, os, re, shlex
import subprocess, sys, tempfile, time, unicodedata, zlib
from pathlib import Path
from collections import Counter, defaultdict
from decimal import Decimal as D, InvalidOperation, getcontext

getcontext().prec = 28
csv.field_size_limit(32000000)
VERSION = "1.0"
ROOT = Path(__file__).resolve().parents[1]
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness_core.bounded_io import (
    BRIEF_MAX_CHARS,
    BRIEF_MAX_TOKENS,
    HARD_MAX_CHARS,
    HARD_MAX_TOKENS,
    canon_digest,
    canon_dump,
    compile_final_reply_brief,
    estimate_tokens,
    md_bullets,
    md_table,
    paginate_items,
    read_json,
    read_records,
    truncate_text_bounded,
    write_atomic,
    write_json,
    write_json_records,
)
from harness_core.common_schema import (
    DEFAULT_FALLBACK_SCHEMA,
    build_schema_placeholder as hc_build_schema_placeholder,
    deref as hc_deref,
    discover_output_contract as hc_discover_output_contract,
    downgrade as hc_downgrade,
    prune_closed as hc_prune_closed,
    status_of as hc_status_of,
    validate_against_contract as hc_validate_against_contract,
    with_status as hc_with_status,
)
from harness_core.error_accumulator import AccumulatedValidationError, ErrorAccumulator
from harness_core.skill_runner import STEPS as CARD_A_STEPS, StateManager

_JSON_PRETTY = json.JSONEncoder(ensure_ascii=False, indent=2, allow_nan=False)
_JSON_SORTED = json.JSONEncoder(ensure_ascii=False, sort_keys=True, default=str)
_JSON_COMPACT = json.JSONEncoder(ensure_ascii=False, default=str)


def encode_pretty(value):
    return _JSON_PRETTY.encode(value) + "\n"


def encode_compact(value):
    return _JSON_COMPACT.encode(value)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def hashfile(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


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
    data = obj if isinstance(obj, bytes) else (obj if isinstance(obj, str) else encode_pretty(obj)).encode()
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
    return digest(_JSON_SORTED.encode(value).encode())


def lines(rows):
    return encode_pretty(list(rows))


def _resolve_records_path(path):
    target = Path(path)
    if target.is_file():
        return target
    if target.suffix == ".jsonl":
        alt = target.with_suffix(".json")
        if alt.is_file():
            return alt
    elif target.suffix == ".json":
        alt = target.with_suffix(".jsonl")
        if alt.is_file():
            return alt
    return target


def readlines(path):
    target = _resolve_records_path(path)
    text = target.read_text("utf-8-sig").strip()
    if not text:
        return []
    if text[0] in "[{":
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return parsed
            if isinstance(parsed, dict) and isinstance(parsed.get("records"), list):
                return parsed["records"]
        except ValueError:
            pass
    return [json.loads(x) for x in text.splitlines() if x.strip()]


def csv_text(rows, keys):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(keys)
    for row in rows:
        w.writerow(
            [
                _JSON_COMPACT.encode(row[k])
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


def _looks_western_8bit(data):
    i = 0
    n = len(data)
    gb_cjk_pairs = 0
    isolated_high_ascii = 0
    while i < n:
        b = data[i]
        if b < 0x80:
            i += 1
            continue
        nxt = data[i + 1] if i + 1 < n else None
        if nxt is not None and 0xA1 <= b <= 0xFE and 0xA1 <= nxt <= 0xFE:
            gb_cjk_pairs += 1
            i += 2
            continue
        if nxt is not None and 0x20 <= nxt < 0x80:
            isolated_high_ascii += 1
        elif nxt is None or nxt in (0x09, 0x0A, 0x0D):
            isolated_high_ascii += 1
        i += 1
    return gb_cjk_pairs == 0 and isolated_high_ascii > 0


def decode_text(data):
    candidates = ["utf-8-sig"]
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates.append("utf-16")
    fallbacks = ["cp1252", "gb18030"] if _looks_western_8bit(data) else ["gb18030", "cp1252"]
    for enc in candidates + fallbacks:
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
        return isinstance(x, bool) or (isinstance(x, dict) and (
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
                    "allOf",
                    "$ref",
                    "$schema",
                }
            )
            or any(structured(x.get(k)) for k in WRAPS)
        ))

    def unwrap(x):
        if isinstance(x, bool) or not isinstance(x, dict) or "properties" in x:
            return x
        for k in WRAPS:
            if structured(x.get(k)):
                inner = unwrap(x[k])
                if isinstance(inner, bool):
                    return inner
                return {
                    **{
                        j: x[j]
                        for j in ("required", "additionalProperties", "$defs", "definitions")
                        if j in x
                    },
                    **inner,
                }
        return x

    raw = unwrap(raw)
    if raw is True or raw is False:
        return raw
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
        "not",
        "if",
        "then",
        "else",
        "unevaluatedProperties",
        "unevaluatedItems",
        "patternProperties",
        "dependentRequired",
        "dependentSchemas",
        "propertyNames",
        "prefixItems",
        "contains",
        "minContains",
        "maxContains",
        "multipleOf",
        "format",
        "contentEncoding",
        "contentMediaType",
        "readOnly",
        "writeOnly",
        "deprecated",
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
        for k in ("anyOf", "oneOf", "allOf", "prefixItems"):
            if k in v:
                out[k] = list(map(shape, arr(v[k])))
        for k in ("additionalProperties", "unevaluatedProperties", "unevaluatedItems", "if", "then", "else", "not", "contains", "propertyNames"):
            if k in v and not isinstance(v[k], bool):
                out[k] = shape(v[k])
        if "patternProperties" in v:
            out["patternProperties"] = {pat: shape(val) for pat, val in obj(v["patternProperties"]).items()}
        if "dependentSchemas" in v:
            out["dependentSchemas"] = {dep: shape(val) for dep, val in obj(v["dependentSchemas"]).items()}
        if out.get("nullable") is True:
            declared = out.get("type")
            if isinstance(declared, str):
                out["type"] = [declared, "null"]
            elif isinstance(declared, list) and "null" not in declared:
                out["type"] = declared + ["null"]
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


def validate_against_contract(value, contract, notes=None):
    notes = [] if notes is None else notes
    return hc_validate_against_contract(
        value, contract, notes=notes, root_schema=contract, return_details=False
    )


def validate_against_contract_details(value, contract, notes=None):
    notes = [] if notes is None else notes
    return hc_validate_against_contract(
        value, contract, notes=notes, root_schema=contract, return_details=True
    )

def _resolve_safe(spec, root):
    try:
        return resolve_spec(spec, root)
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        return spec


def schema_types(spec, root=None):
    root = spec if root is None else root
    out = []

    def collect(s, depth):
        if depth > 16 or isinstance(s, bool):
            return
        s = obj(_resolve_safe(s, root))
        declared = s.get("type")
        out.extend([declared] if isinstance(declared, str) else arr(declared))
        if s.get("nullable") is True:
            out.append("null")
        for kind in ("anyOf", "oneOf", "allOf"):
            for sub in arr(s.get(kind)):
                collect(sub, depth + 1)

    collect(spec, 0)
    return unique(out)


def _merge_specs(specs):
    out = {}
    props = {}
    required = []
    for spec in specs:
        for k, v in obj(spec).items():
            if k == "properties":
                props.update(obj(v))
            elif k == "required":
                required.extend(arr(v))
            elif k in ("additionalProperties", "unevaluatedProperties"):
                if out.get(k) is False or v is False:
                    out[k] = False
                elif k not in out:
                    out[k] = v
            else:
                out.setdefault(k, v)
    if props:
        out["properties"] = props
    if required:
        out["required"] = unique(required)
    return out


def effective_object_schemas(contract, root=None):
    root = contract if root is None else root

    def variants(s, depth):
        s = _resolve_safe(s, root)
        if s is True:
            return [{}]
        if s is False:
            return []
        s = obj(s)
        if depth > 16:
            return [s]
        base = {k: v for k, v in s.items() if k not in ("allOf", "oneOf", "anyOf")}
        merged = [base]
        for sub in arr(s.get("allOf")):
            merged = [_merge_specs([m, v]) for m in merged for v in variants(sub, depth + 1)]
        branches = arr(s.get("oneOf")) + arr(s.get("anyOf"))
        if branches:
            expanded = []
            for sub in branches:
                for v in variants(sub, depth + 1):
                    expanded.extend(_merge_specs([m, v]) for m in merged)
            return expanded
        return merged

    return variants(contract, 0)


def select_object_variant(contract, data=None):
    variants = effective_object_schemas(contract)
    if not variants:
        return {}
    data = obj(data)

    def status_choices(variant):
        spec = obj(variant.get("properties")).get("status")
        choices = []

        def collect(s, depth):
            if depth > 16 or isinstance(s, bool):
                return
            s = obj(_resolve_safe(s, contract))
            choices.extend(arr(s.get("enum")))
            if "const" in s:
                choices.append(s["const"])
            for kind in ("anyOf", "oneOf", "allOf"):
                for sub in arr(s.get(kind)):
                    collect(sub, depth + 1)

        if spec is not None:
            collect(spec, 0)
        return choices

    def score(variant):
        props = obj(variant.get("properties"))
        vclosed = (
            variant.get("additionalProperties") is False
            or variant.get("unevaluatedProperties") is False
        )
        forbidden = sum(k not in props for k in data) if vclosed else 0
        status_fit = 0
        if "status" in data and "status" in props:
            choices = status_choices(variant)
            if not choices or data["status"] in choices:
                status_fit = 1
        return (
            sum(k in data for k in arr(variant.get("required"))),
            sum(k in data for k in props),
            -forbidden,
            status_fit,
        )

    return max(variants, key=score)


def is_variant_closed(variant):
    v = obj(variant)
    return v.get("additionalProperties") is False or v.get("unevaluatedProperties") is False


def _has_uneval_or_combinator(spec, root=None, seen=None):
    if isinstance(spec, bool) or not isinstance(spec, dict):
        return False
    seen = set() if seen is None else seen
    oid = id(spec)
    if oid in seen:
        return False
    seen.add(oid)
    if any(
        k in spec
        for k in (
            "unevaluatedProperties",
            "unevaluatedItems",
            "if",
            "patternProperties",
            "allOf",
            "oneOf",
            "anyOf",
            "dependentRequired",
            "dependentSchemas",
        )
    ):
        return True
    for k in ("properties", "$defs", "definitions", "patternProperties", "dependentSchemas"):
        if isinstance(spec.get(k), dict):
            for v in spec[k].values():
                if _has_uneval_or_combinator(v, root, seen):
                    return True
    for k in ("items", "additionalProperties", "not", "contains", "propertyNames"):
        if isinstance(spec.get(k), dict) and _has_uneval_or_combinator(spec[k], root, seen):
            return True
    return False


def properties(contract):
    out = {}
    for variant in effective_object_schemas(contract):
        for k, v in obj(variant.get("properties")).items():
            out.setdefault(k, v)
    return out


def closed(contract):
    variants = effective_object_schemas(contract)
    return bool(variants) and all(is_variant_closed(v) for v in variants)


def field(contract, k):
    for variant in effective_object_schemas(contract):
        props = obj(variant.get("properties"))
        if k in props:
            return obj(_resolve_safe(props[k], contract))
    return {}


def set_status_alias(out, contract, partial=False, notes=None, root=None):
    root = contract if root is None else root
    variants = effective_object_schemas(contract, root)
    has_status = any("status" in obj(v.get("properties")) for v in variants)
    is_closed = bool(variants) and all(is_variant_closed(v) for v in variants)
    if is_closed and not has_status:
        out.pop("status", None)
        return
    spec = {}
    for variant in variants:
        props = obj(variant.get("properties"))
        if "status" in props:
            spec = obj(_resolve_safe(props["status"], root))
            break
    choices = []

    def collect(s, depth):
        if depth > 16 or isinstance(s, bool):
            return
        s = obj(_resolve_safe(s, root))
        choices.extend(arr(s.get("enum")))
        if "const" in s:
            choices.append(s["const"])
        for kind in ("anyOf", "oneOf", "allOf"):
            for sub in arr(s.get(kind)):
                collect(sub, depth + 1)

    collect(spec, 0)
    aliases = (
        ("partial", "incomplete", "pending", "blocked", "failed", "error")
        if partial
        else ("complete", "completed", "ok", "success", "done")
    )
    for alias in aliases:
        for v in choices:
            if string(v).lower() == alias:
                out["status"] = v
                return
    required = any("status" in arr(v.get("required")) for v in variants)
    success = {"complete", "completed", "ok", "success", "done"}
    if choices:
        if partial:
            nonsuccess = [v for v in choices if string(v).lower() not in success]
            if required and nonsuccess:
                out["status"] = nonsuccess[0]
            else:
                out.pop("status", None)
                if required and notes is not None:
                    notes.append("contract_cannot_express_partial_status")
        elif required:
            out["status"] = choices[0]
        else:
            out.pop("status", None)
    elif has_status or not is_closed:
        out["status"] = aliases[0]


def build_schema_placeholder(spec, root=None, depth=0):
    root = spec if root is None else root
    s = _resolve_safe(spec, root)
    if isinstance(s, bool) or depth > 16:
        return None
    s = obj(s)
    if "const" in s:
        return copy.deepcopy(s["const"])
    if arr(s.get("enum")):
        return copy.deepcopy(arr(s["enum"])[0])
    if "default" in s:
        return copy.deepcopy(s["default"])
    types = schema_types(s, root)
    if "null" in types:
        return None
    for kind in ("anyOf", "oneOf"):
        if arr(s.get(kind)):
            return build_schema_placeholder(arr(s[kind])[0], root, depth + 1)
    if arr(s.get("allOf")):
        parts = [_resolve_safe(x, root) for x in arr(s["allOf"])]
        merged = _merge_specs([p for p in parts if not isinstance(p, bool)])
        merged = {**{k: v for k, v in s.items() if k != "allOf"}, **merged}
        return build_schema_placeholder(merged, root, depth + 1)
    if "object" in types or ("properties" in s and not types):
        out = {}
        props = obj(s.get("properties"))
        for k in arr(s.get("required")):
            sub = props.get(k)
            if sub is None:
                sub = s.get("additionalProperties")
            out[k] = build_schema_placeholder(True if sub is None else sub, root, depth + 1)
        return out
    if "array" in types or ("items" in s and not types):
        count = s.get("minItems")
        count = count if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 64 else 0
        item = s.get("items", True)
        return [build_schema_placeholder(item, root, depth + 1) for _ in range(count)]
    if "string" in types:
        minimum = s.get("minLength") or 0
        minimum = minimum if isinstance(minimum, int) and 0 <= minimum <= 256 else 0
        text = "pending"
        return text if len(text) >= minimum else text + "x" * (minimum - len(text))
    if "integer" in types or "number" in types:
        integer = "integer" in types

        def bump(bound, sign):
            if integer:
                return math.floor(bound) + 1 if sign > 0 else math.ceil(bound) - 1
            return math.nextafter(bound, math.inf if sign > 0 else -math.inf)

        lower = None
        upper = None
        minimum = s.get("minimum")
        if isinstance(minimum, (int, float)) and not isinstance(minimum, bool):
            lower = bump(minimum, 1) if s.get("exclusiveMinimum") is True else (
                math.ceil(minimum) if integer else minimum
            )
        maximum = s.get("maximum")
        if isinstance(maximum, (int, float)) and not isinstance(maximum, bool):
            upper = bump(maximum, -1) if s.get("exclusiveMaximum") is True else (
                math.floor(maximum) if integer else maximum
            )
        exclusive = s.get("exclusiveMinimum")
        if isinstance(exclusive, (int, float)) and not isinstance(exclusive, bool):
            bound = bump(exclusive, 1)
            lower = bound if lower is None else max(lower, bound)
        exclusive = s.get("exclusiveMaximum")
        if isinstance(exclusive, (int, float)) and not isinstance(exclusive, bool):
            bound = bump(exclusive, -1)
            upper = bound if upper is None else min(upper, bound)
        value = 0
        if lower is not None and value < lower:
            value = lower
        if upper is not None and value > upper:
            value = upper
        return int(value) if integer else value
    if "boolean" in types:
        return False
    return None


def prune_to_schema(value, spec, root):
    s = _resolve_safe(spec, root)
    if isinstance(value, dict):
        variants = effective_object_schemas(s, root)
        if not variants:
            return copy.deepcopy(value)
        props = {}
        for variant in variants:
            props.update(obj(variant.get("properties")))
        is_closed = all(v.get("additionalProperties") is False for v in variants)
        extra = next(
            (v.get("additionalProperties") for v in variants if isinstance(v.get("additionalProperties"), dict)),
            None,
        )
        out = {}
        for k, v in value.items():
            if k in props:
                out[k] = prune_to_schema(v, props[k], root)
            elif not is_closed:
                out[k] = prune_to_schema(v, extra, root) if extra is not None else copy.deepcopy(v)
        if len(variants) == 1:
            for rk in arr(variants[0].get("required")):
                if rk not in out:
                    sub = props.get(rk)
                    out[rk] = build_schema_placeholder(True if sub is None else sub, root)
        return out
    if isinstance(value, list):
        s = obj(s)
        items = s.get("items")
        out_list = (
            [prune_to_schema(x, items, root) for x in value]
            if items is not None
            else copy.deepcopy(value)
        )
        minimum = s.get("minItems")
        if (
            isinstance(minimum, int)
            and not isinstance(minimum, bool)
            and 0 < minimum <= 64
            and len(out_list) < minimum
        ):
            out_list += [
                build_schema_placeholder(True if items is None else items, root)
                for _ in range(minimum - len(out_list))
            ]
        return out_list
    return copy.deepcopy(value)


def downgrade_result(result, failures, schema, notes=None):
    out = copy.deepcopy(result)
    variant = select_object_variant(schema, out) or schema
    set_status_alias(out, variant, True, notes, root=schema)
    failures = unique(arr(failures))
    if not failures:
        return out
    expressed = False
    vvariants = effective_object_schemas(variant, schema)
    vprops = {}
    for v in vvariants:
        vprops.update(obj(v.get("properties")))
    vclosed = bool(vvariants) and all(is_variant_closed(v) for v in vvariants)

    def vspec(k):
        for v in vvariants:
            props = obj(v.get("properties"))
            if k in props:
                return obj(_resolve_safe(props[k], schema))
        return {}

    def allows(spec, key):
        variants = effective_object_schemas(spec, schema)
        if not variants:
            return False
        return any(key in obj(v.get("properties")) for v in variants) or all(
            not is_variant_closed(v) for v in variants
        )

    def blocker_value(sub, existing=None):
        types = schema_types(sub, schema) if sub is not None else []
        if not types or "array" in types:
            item = obj(sub).get("items") if isinstance(sub, dict) else None
            item_types = schema_types(item, schema) if item is not None else []
            if item_types and "string" not in item_types and "object" not in item_types:
                return None, False
            return unique(arr(existing) + failures), True
        if "string" in types:
            text = "; ".join(map(str, failures))
            if isinstance(existing, str) and existing:
                text = existing + "; " + text
            return text, True
        return None, False

    def record_for(item):
        resolved = obj(_resolve_safe(item, schema)) if item is not None else {}
        item_types = schema_types(item, schema) if item is not None else []
        if item_types and "object" not in item_types:
            if "string" in item_types:
                return "blocking_issues: " + " | ".join(map(str, failures))
            return None
        record = build_schema_placeholder(item, schema) if item is not None else {}
        record = record if isinstance(record, dict) else {}
        sub = obj(resolved.get("properties")).get("blocking_issues")
        if sub is None:
            sub = resolved.get("additionalProperties")
        value, ok = blocker_value(sub)
        if not ok:
            return None
        record["blocking_issues"] = value
        return record

    for k in ("uncertainty", "change_records", "blocking_issues"):
        if vclosed and k not in vprops:
            continue
        spec = vspec(k)
        types = schema_types(spec, schema)
        v = out.get(k)
        if k == "blocking_issues":
            value, ok = blocker_value(spec, v)
            if ok:
                out[k] = value
                expressed = True
        elif isinstance(v, dict):
            if allows(spec, "blocking_issues"):
                sub = obj(spec.get("properties")).get("blocking_issues")
                if sub is None:
                    sub = spec.get("additionalProperties")
                value, ok = blocker_value(sub, v.get("blocking_issues"))
                if ok:
                    v["blocking_issues"] = value
                    expressed = True
        elif isinstance(v, str):
            if not types or "string" in types:
                out[k] = v + " blocking_issues " + str(failures)
                expressed = True
        elif isinstance(v, list):
            item = spec.get("items")
            if item is None or allows(item, "blocking_issues"):
                record = record_for(item)
                if record is not None:
                    out[k] = v + [record]
                    expressed = True
        elif "object" in types and allows(spec, "blocking_issues"):
            record = record_for(spec)
            if record is not None:
                out[k] = record
                expressed = True
        elif not types or "array" in types:
            item = spec.get("items")
            if item is None or allows(item, "blocking_issues"):
                record = record_for(item)
                if record is not None:
                    out[k] = arr(v) + [record]
                    expressed = True
    if not expressed and failures and notes is not None:
        notes.append("contract_cannot_express_blockers")
    return out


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

    if contract is True:
        out = copy.deepcopy(base)
        out.update(project(obj(overrides)))
        set_status_alias(out, contract)
        return out
    def _render_for_variant(variant):
        vprops = obj(variant.get("properties"))
        vclosed = is_variant_closed(variant)
        out = copy.deepcopy(base) if not vclosed else {}
        for k in vprops:
            if k in data and data[k] is not None:
                out[k] = prune_to_schema(data[k], vprops[k], contract)
        for k, v in project(obj(overrides)).items():
            if v is None:
                continue
            if vclosed and k not in vprops:
                notes.append("closed projection dropped " + k)
                continue
            out[k] = prune_to_schema(v, vprops[k], contract) if k in vprops else v
        for k in arr(variant.get("required")):
            if k in out and out[k] is not None:
                continue
            spec = _resolve_safe(vprops.get(k), contract)
            types = schema_types(spec, contract)
            if k in data and data[k] is None and ("null" in types or obj(spec).get("nullable") is True):
                out[k] = None
            elif k not in out:
                out[k] = build_schema_placeholder(spec, contract)
        if "summary" in out and out["summary"] is not None:
            spec = obj(_resolve_safe(vprops["summary"], contract)) if "summary" in vprops else {}
            types = schema_types(spec, contract)
            value = out["summary"]
            current = (
                "object"
                if isinstance(value, dict)
                else "array"
                if isinstance(value, list)
                else "string"
                if isinstance(value, str)
                else "boolean"
                if isinstance(value, bool)
                else "number"
            )
            if types and "string" in types and not isinstance(value, str):
                out["summary"] = _JSON_COMPACT.encode(value)
            elif types and current not in types:
                if "array" in types:
                    item = obj(spec.get("items")).get("type")
                    out["summary"] = [
                        _JSON_COMPACT.encode(value) if item == "string" else value
                    ]
                elif "object" in types:
                    out["summary"] = {"text": value}
        set_status_alias(out, variant or contract, False, notes, root=contract)
        if _has_uneval_or_combinator(contract, contract):
            out = hc_prune_closed(out, contract, contract)
            if not is_variant_closed(variant or contract) or "status" in obj(obj(variant).get("properties")):
                set_status_alias(out, variant or contract, False, notes, root=contract)
            else:
                out.pop("status", None)
        return out

    variant = select_object_variant(contract, data)
    out = _render_for_variant(variant)
    if _has_uneval_or_combinator(contract, contract):
        errs = validate_against_contract(out, contract, [])
        if errs:
            variants = effective_object_schemas(contract)
            for cand_v in variants:
                if cand_v is variant:
                    continue
                cand_out = _render_for_variant(cand_v)
                cand_errs = validate_against_contract(cand_out, contract, [])
                if len(cand_errs) < len(errs):
                    out, errs = cand_out, cand_errs
                    if not errs:
                        break
    return out


def build_partial_result(contract, base, notes=None):
    notes = [] if notes is None else notes
    out = project_to_contract(contract, base, {}, {}, notes)
    variant = select_object_variant(contract, out) or contract
    set_status_alias(out, variant, True, notes, root=contract)
    errors = validate_against_contract(out, contract, notes)
    if errors:
        placeholder = build_schema_placeholder(variant, contract)
        if isinstance(placeholder, dict):
            vprops = obj(variant.get("properties")) if isinstance(variant, dict) else {}
            vclosed = isinstance(variant, dict) and is_variant_closed(variant)

            def implicated(key):
                prefix = "$." + str(key)
                return any(
                    error == prefix
                    or error.startswith(prefix + " ")
                    or error.startswith(prefix + ".")
                    or error.startswith(prefix + "[")
                    for error in errors
                )

            for k, v in placeholder.items():
                if k not in out:
                    out[k] = v
                elif implicated(k):
                    spec = obj(_resolve_safe(vprops[k], contract)) if k in vprops else {}
                    minimum = spec.get("minItems")
                    if (
                        isinstance(out[k], list)
                        and isinstance(v, list)
                        and isinstance(minimum, int)
                        and not isinstance(minimum, bool)
                        and 0 < minimum <= 64
                        and len(out[k]) < minimum
                        and not any(error.startswith("$." + str(k) + "[") for error in errors)
                    ):
                        out[k] = out[k] + v[len(out[k]):]
                    else:
                        out[k] = v
            if vclosed:
                for k in list(out):
                    if k not in vprops:
                        out.pop(k)
            set_status_alias(out, variant, True, notes, root=contract)
            retry = validate_against_contract(out, contract, notes)
            if len(retry) < len(errors):
                errors = retry
    return out, errors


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
    if s in ("nan", "none"):
        return "MISSING_SENTINEL"
    if s in ("lod", "loq", "<dl"):
        return "BELOW_LOD"
    for k, words in RULES["missing"].items():
        if s in [norm(w).casefold() for w in words]:
            return FLAGS[k]
    s_base = re.sub(r"\s+[a-zμ°%][\w°%·/^*.-]*$", "", s)
    if s_base != s:
        for k in ("not_detected", "below_lod_or_loq"):
            if s_base in [norm(w).casefold() for w in RULES["missing"].get(k, [])] or s_base in ("lod", "loq", "<dl"):
                return FLAGS[k]
    s_lod = re.sub(r"^<\s*(\d+),(\d+)", r"<\1.\2", s)
    if re.fullmatch(r"<\s*(?:lo[dq]|" + NUMBER + r")(?:\s*[a-zμ°%][\w°%·/^*.-]*)?", s_lod):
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


def load_rule_chunks(w):
    w = Path(w)
    p = w / "rule_chunks.json"
    if not p.is_file() and (w / "rule_chunks.jsonl").is_file():
        p = w / "rule_chunks.jsonl"
    return readlines(p) if p.is_file() else []


def find_evidence_chunk(w, r, source=None):
    anchor = string(r.get("anchor"))
    q = string(r.get("quote"))
    for c in load_rule_chunks(w):
        if c["anchor"] == anchor and not c["in_references"] and (not source or c["role"] == source):
            require(quote_in_text(q, c["text"]), "quote mismatch " + anchor)
            return c
    raise ValueError("unverified anchor " + anchor)


def evidence(w, r, source=None):
    find_evidence_chunk(w, r, source=source)


def write_partial_diagnostics(w, payload):
    write(Path(w) / "partial_diagnostics.json", payload)


def sync_state(
    w,
    *,
    input_dir=None,
    output_dir=None,
    case_id=None,
    step=None,
    status=None,
    completed=None,
    failed_step=None,
    blocking_issues=None,
    advisory_issues=None,
    resume_from_hint=None,
    next_cmd=None,
    artifacts=None,
):
    w = Path(w)
    mgr = StateManager(w)
    if mgr.exists():
        st = mgr.load()
        if case_id is not None:
            st["case_id"] = case_id
        if input_dir is not None and not st.get("paths", {}).get("input"):
            st.setdefault("paths", {})["input"] = str(Path(input_dir).resolve())
        if output_dir is not None and not st.get("paths", {}).get("output"):
            st.setdefault("paths", {})["output"] = str(Path(output_dir).resolve())
    else:
        st = mgr.init_or_load(
            skill_dir=ROOT,
            input_dir=Path(input_dir) if input_dir else None,
            output_dir=Path(output_dir) if output_dir else None,
            case_id=case_id,
        )
    if step is not None:
        st["current_step"] = step
    if status is not None:
        st["status"] = status
    if completed is not None:
        st["completed_steps"] = list(completed)
    elif step and status != "partial" and failed_step is None and step in CARD_A_STEPS:
        done = list(st.get("completed_steps") or [])
        if step not in done:
            done.append(step)
        st["completed_steps"] = done
    st["failed_step"] = failed_step
    if blocking_issues is not None:
        st["blocking_issues"] = list(blocking_issues)[:20]
    if advisory_issues is not None:
        st["advisory_issues"] = list(advisory_issues)[:20]
    if resume_from_hint is not None:
        st["resume_from_hint"] = resume_from_hint
    if next_cmd is not None:
        st["next_cmd"] = next_cmd
    if artifacts:
        st.setdefault("step_artifacts", {})[step or st.get("current_step") or "run"] = artifacts
    return mgr.save(st)


class TraceLogger:
    def __init__(self, w):
        w = Path(w)
        self.path = w / "tool_trace.json"
        self.legacy_path = w / "tool_trace.jsonl"

    def load_all(self):
        if self.path.is_file():
            return readlines(self.path)
        if self.legacy_path.is_file():
            return readlines(self.legacy_path)
        return []

    def record(self, tool, record):
        rows = self.load_all()
        r = dict(
            tool=tool,
            replay_cmd=shlex.join(["python3", "-B", *sys.argv]),
            sha256=signature(record),
            timestamp=dt.datetime.now(dt.timezone.utc).isoformat(),
            **record,
        )
        rows.append(r)
        write(self.path, rows)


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
        "bootstrap",
        "emit-skeleton",
        "summary",
        "contract",
        "state",
        "skeleton-hints",
        "scaffold-draft",
    ):
        parser.add_argument("--" + k, action="store_true")
    for k in ("table", "rows", "cols", "search", "projection", "cursor"):
        parser.add_argument("--" + k)
    for k, n in [("limit", 20), ("offset", 0), ("max-chars", 3200), ("timeout", 30), ("retries", 0)]:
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
        if tool in ("contract_compile", "consistency_audit") and a.output:
            write(a.output / "tool_trace.json", logger.load_all())
        if tool != "dataset_inspect":
            print(truncate_text_bounded(encode_compact(result), HARD_MAX_CHARS))
        return 2 if result.get("blocking_issues") else 0
    except Exception as e:
        if os.getenv("CLEAN_DEBUG"):
            raise
        record = dict(blocking_issues=[type(e).__name__ + ": " + str(e)[:300]])
        write(w / (tool + "_errors.json"), record)
        logger.record(tool, record)
        print(truncate_text_bounded(encode_pretty(record), HARD_MAX_CHARS))
        return 2
