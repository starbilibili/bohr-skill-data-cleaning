"""Offline release checks. All generated probes live only in temporary storage."""

from data_inventory import *
import py_compile
from unittest.mock import patch


def package(root, tmp, strict=False):
    link = root / "GITHUB_URL.txt"
    size = 0
    count = 0
    for p in root.rglob("*"):
        require(
            not p.is_symlink() and p.name not in (".git", "__py" + "cache__", ".DS" + "_Store"),
            "forbidden path " + p.name,
        )
        if p.is_dir():
            continue
        count += 1
        require(
            p.name == "LICENSE"
            or p.suffix in ".md .py .json .yaml .yml .csv .bib .txt .tex".split(),
            "extension " + p.name,
        )
        require(
            p.suffix not in ".tsv .ris .xml .jsonl .pdf .docx .png .pptx .zip .jpg".split(),
            "prohibited extension " + p.name,
        )
        data = p.read_bytes()
        size += len(data)
        require(len(data) <= 500000 and b"\0" not in data, "size or binary")
        s = data.decode("utf8")
        require(
            not any(x in s for x in ("/" + "Users/", "/" + "home/", "C:" + chr(92))), "private path"
        )
        require(
            not re.search(
                r"(?:gh[pousr]_|sk-|AKIA|github_pat_)[a-zA-Z0-9_-]{16,}|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}|(?:api[_-]?key|token|password)\s*[:=]\s*['\"][\w-]{12,}",
                s,
                re.I,
            ),
            "secret " + p.name,
        )
        if p.suffix == ".py":
            py_compile.compile(str(p), cfile=str(tmp / ("compiled" + str(count))), doraise=True)
        if p.suffix in (".json", ".yaml"):
            load(p)
        if p.parent.name == "sample_outputs":
            require('"_example_notice": "ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY"' in s, "example notice")
    require(count <= 50 and size <= 2000000, "file count or size")
    skill = (root / "SKILL.md").read_text(encoding="utf-8")
    require(
        re.match(r"^---\nname: scientific-data-cleaning-reconciliation\ndescription: .+\n---", skill)
        and len(skill.encode("utf-8")) <= 6800
        and len(skill.splitlines()) <= 200,
        "skill frontmatter/bytes/lines",
    )
    require(
        "skill_runner.py" in skill
        and "16384" not in skill
        and "16,384" not in skill
        and "--bootstrap" in skill,
        "skill card-a runner",
    )
    require(
        re.search(r"scientific data cleaning", skill, re.I)
        and re.search(r"unit conversion", skill, re.I)
        and re.search(r"do not use|不适用|负向", skill, re.I),
        "skill bilingual triggers",
    )
    hc_dir = root / "scripts/harness_core"
    require(
        hc_dir.is_dir() and len(list(hc_dir.glob("*.py"))) == 6,
        "harness_core 6 files required",
    )
    sub = (root / "SUBMISSION.md").read_text()
    require(
        all("## " + x in sub for x in ("好任务", "好作品", "好效果"))
        and 55 <= len(sub.splitlines()) <= 68,
        "submission",
    )
    require(
        "**仅本地合成验证，不代表官方测试集得分。**" in sub and "local_tests/" not in sub,
        "submission disclaimer or external reference",
    )
    if strict or link.is_file():
        require(link.is_file(), "missing GITHUB_URL.txt")
        parts = link.read_text().splitlines()
        require(
            (len(parts) == 1 if strict else 1 <= len(parts) <= 2)
            and re.fullmatch(r"https://github\.com/[A-Za-z0-9-]+/[\w.-]+(?:/[\w./%-]+)?/?", parts[0])
            and not re.search("placeholder|your[-_]|example/|\\.\\.", parts[0], re.I),
            "invalid GitHub URL",
        )
        if len(parts) == 2:
            require(
                not Path(parts[1]).is_absolute()
                and (root / parts[1]).resolve().is_relative_to(root.resolve())
                and (root / parts[1]).is_file(),
                "invalid target",
            )
    return count, size


def fixtures(tmp):
    write(tmp / "gb.csv", "编号,值\r\n一,12\r\n".encode("gb18030"))
    write(tmp / "wide.tsv", "编号\t值\n甲\tND\n".encode("utf16"))
    write(tmp / "ragged.csv", "id,a,b\n1,2\n2,3,4,5\n")
    write(tmp / "legacy.csv", b"key,value\nprice,\x80\n")
    with zipfile.ZipFile(tmp / "sparse.xlsx", "w") as z:
        z.writestr("xl/sharedStrings.xml", "<sst><si><t>ID</t></si><si><t>date</t></si></sst>")
        z.writestr(
            "xl/styles.xml",
            '<styleSheet><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>',
        )
        z.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet><sheetData><row><c r="A1" t="s"><v>0</v></c><c r="C1" t="s"><v>1</v></c></row><row><c r="A2"><v>3</v></c><c r="C2" s="1"><v>45292</v></c></row></sheetData></worksheet>',
        )
    db = sqlite3.connect(tmp / "samples.sqlite")
    try:
        db.executescript(
            "create table a(id,x);insert into a values(1,'ND');create table b(k);insert into b values('Q');"
        )
    finally:
        db.close()

    def pdf(name, data, other=b""):
        write(
            tmp / (name + ".pdf"),
            b"%PDF-1.4\n" + other + b"\nstream\nBT (" + data + b") Tj ET\nendstream\n%%EOF",
        )

    pdf("glyph", b"readable text more than twenty letters \x81")
    pdf("scan", b"", b"/Subtype /Image")
    pdf("locked", b"", b"/Encrypt 7 0 R")
    pdf("simple", b"hello")
    write(tmp / "empty", b"")


def probes(tmp, stdlib_only=False):
    fixtures(tmp)

    def table(f):
        return decode(tmp / f, "data_table", True)

    require(
        table("gb.csv")[2]["encoding"] == "gb18030" and table("wide.tsv")[2]["encoding"] == "utf-16",
        "encoding",
    )
    require(table("legacy.csv")[2]["encoding"] == "cp1252", "legacy")
    require(table("sparse.xlsx")[1][0][1] == [["ID", "", "date"], ["3", "", "2024-01-01"]], "xlsx")
    require(len(table("samples.sqlite")[1]) == 2, "sqlite")
    require("partial_glyph_loss" in extract_pdf(tmp / "glyph.pdf", True)["issues"], "glyph")
    require(extract_pdf(tmp / "scan.pdf", True)["status"] == "unextractable_scan_layer", "scan")
    require(extract_pdf(tmp / "locked.pdf", True)["status"] == "corrupt_or_encrypted", "encryption")
    require(extract_pdf(tmp / "simple.pdf", True)["pages"] == [(1, ["hello"])], "stdlib PDF")
    if not stdlib_only:
        with patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"empty password readable"),
        ):
            require(extract_pdf(tmp / "locked.pdf")["status"] == "ok", "empty password backend")
    require(
        BODY_HEADING.fullmatch("Appendix A")
        and leaves_references("Appendix A", "Appendix A")
        and not leaves_references("Methods in water (2020)", "Methods in water (2020)"),
        "reference guard",
    )
    require(quote_in_text("thermodynamic … limit", "thermo-\ndynamic detection limit"), "quote")
    require((tmp / "gb.csv").stat().st_mode & 0o777 == 0o644, "atomic permissions")
    root = tmp / "input"
    root.mkdir()
    write(root / "case.json", dict(case_id="probe"))
    write(root / "secret.csv", "x,y\n1,2\n")
    (root / "denied").mkdir()
    try:
        for x in ("secret.csv", "denied"):
            os.chmod(root / x, 0)
        args = argparse.Namespace(
            input=root, case=None, task=None, output=tmp / "out", exclude=["."], stdlib_only=True
        )
        r = inventory(args, tmp / "work")
        require(sum("permission_denied" in x for x in r["blocking_issues"]) == 2, "permissions")
    finally:
        os.chmod(root / "denied", 0o755)
        os.chmod(root / "secret.csv", 0o644)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--strict-github", action="store_true")
    parser.add_argument("--stdlib-only", action="store_true")
    a = parser.parse_args()
    with tempfile.TemporaryDirectory(dir="/tmp") as name:
        tmp = Path(name)
        n, size = package(ROOT, tmp, a.strict_github)
        probes(tmp, a.stdlib_only)
        results = []
        for flags in ([], ["--stdlib-only"]):
            s = subprocess.check_output(
                [sys.executable, "-B", str(ROOT / "examples/run_minimal_demo.py"), *flags], timeout=120
            )
            results.append(json.loads(s))
        require(
            results[0] == results[1] and results[0]["status"] == "complete" and results[0]["rollback"],
            "demo divergence",
        )
        gh_http = None
        if a.strict_github:
            import urllib.request
            gh_url = (ROOT / "GITHUB_URL.txt").read_text(encoding="utf-8").splitlines()[0].strip()
            try:
                req = urllib.request.Request(gh_url, method="HEAD", headers={"User-Agent": "s10-self-check/1.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    gh_http = resp.status
            except Exception:
                req = urllib.request.Request(gh_url, method="GET", headers={"User-Agent": "s10-self-check/1.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    gh_http = resp.status
            require(gh_http == 200, f"github HTTP {gh_http}")
        print(encode_pretty(dict(files=n, bytes=size, mode_comparison="2/2", github_http_status=gh_http, **results[0])))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        sys.exit("self_check: " + str(e)[:400])
