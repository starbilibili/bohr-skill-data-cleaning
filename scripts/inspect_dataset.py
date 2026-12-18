from data_inventory import *


def inspect(a, w):
    inv = load(w / "data_inventory.json")
    ts = [t for t in inv["tables"] if not a.table or t["table_id"] == a.table]

    def items():
        if a.dict or a.workorder:
            for c in readlines(w / "rule_chunks.jsonl"):
                if not c["in_references"] and (a.dict if c["role"] == "dictionary" else a.workorder):
                    for i in range(0, len(c["text"]), 380):
                        yield c["anchor"] + " " + c["text"][i : i + 380]
        else:
            for t in ts:
                if a.faults:
                    for k, v in t["storage_fault_profile"].items():
                        yield [t["table_id"], k, v]
                elif a.list or not (a.table or a.search):
                    yield [t["table_id"], t["asset_id"], t["name"], t["raw_data_rows"], t["columns"]]
                else:
                    asset = next(x for x in inv["assets"] if x["asset_id"] == t["asset_id"])
                    rows = table_rows(w, asset, t)
                    lo, _, hi = (a.rows or ":").partition(":")
                    for i, r in enumerate(rows[int(lo or 0) : int(hi or len(rows))], int(lo or 0) + 1):
                        yield [
                            t["table_id"],
                            i,
                            {
                                k: scalar(v) if a.search else scalar(v)[:90]
                                for k, v in zip(t["columns"], r)
                                if not a.cols or k in a.cols.split(",")
                            },
                        ]

    cap = max(1, min(6000, a.max_chars))
    if getattr(a, "summary", False):
        summary = dict(
            case_id=inv["case_id"],
            table_granularity=inv["table_granularity"],
            tables=[
                dict(table_id=t["table_id"], rows=t["raw_data_rows"], columns=t["columns"])
                for t in inv["tables"]
            ],
            blocking_issues=inv["blocking_issues"],
        )
        print(json.dumps(summary, ensure_ascii=False)[: cap - 1])
        return dict(matches=len(summary["tables"]), page_sha256=signature(summary))
    limit = min(50, max(1, a.limit))
    out = []
    offset = max(0, a.offset)
    more = False
    for v in items():
        s = json.dumps(v, ensure_ascii=False)
        if a.search and not re.search(a.search if a.regex else re.escape(a.search), s, re.I):
            continue
        if offset:
            offset -= 1
            continue
        if a.search and len(s) > 490:
            match = re.search(a.search if a.regex else re.escape(a.search), s, re.I)
            if match.start() > 300:
                s = s[:65] + " … " + s[match.start() - 50 :]
        piece = s[:490].encode("utf-8")[:690].decode("utf-8", "ignore")
        if piece != s:
            piece += "…"
        if len(out) >= limit or (
            out
            and (
                len("\n".join(out + [piece])) > cap - 20
            )
        ):
            more = True
            break
        out.append(piece)
    if more:
        out.append("--offset " + str(a.offset + len(out)))
    print(
        (
            "\n".join(out)
            or '{"retrieval_diagnostics":"no matches","suggested_relaxations":"--list or remove filters"}'
        )[: cap - 1]
    )
    return dict(matches=len(out) - int(more), page_sha256=signature(out))


if __name__ == "__main__":
    sys.exit(cli("dataset_inspect", inspect))
