---
name: scientific-data-cleaning-reconciliation
description: "科研数据清洗与质量对账（scientific data cleaning, unit conversion, missingness/true-zero isolation, deduplication & contract validation via Python 3.9+ stdlib）. Use when given a data dictionary, workorder, and scientific tables requiring schema-valid outputs and reversible audit trails. Do not use for imputation, population inference, OCR, or hypothesis testing."
---

# 科研数据清洗与质量对账

只读 `$I`，中间态写 `$W`，交付写 `$O`（互不嵌套）。禁联网、禁改输入、禁读 `$S/scripts/*.py`、`$S/examples/`、`schemas/*.json`，禁自写 python 裸 `open($I/*)` 猜编码/路径或整份输出 `*_skeleton.json`。
单入口 `python3 -B "$S/scripts/skill_runner.py"` 维护 `$W/state.json`；禁 `set -e`、`cd`、裸 `cat`、`&&` 串联或换行流输出；未退 2 勿读 `$S/resources/*`、`SUBMISSION.md` 或 `_audit/*`。
单轮输出 `<= 4,096` tok，分页硬限 `--max-chars 3200`（`--cursor`/`--offset`），目标 `<= 8` 条命令、0 错完成；终答直取 `run-auto`/`status` 的 `brief_preview`（`<= 400` tok）与六路径。

## 回合 1 · 路径探测、盘点与骨架检视（两回合 `run-auto` 主路径）

首行探测 `$S/$I/$W/$O`（含 `/skills/weekly-skill`、`$(pwd)/input` 及不可写 `/app` 回退 `/tmp`），建档盘点并检视任务、契约与 hints：

```sh
export PYTHONDONTWRITEBYTECODE=1
for d in "${S:-}" "${SKILL_DIR:-}" "$(pwd)" "$(pwd)/skill" /skills/weekly-skill; do [ -n "$d" ] && [ -f "$d/SKILL.md" ] && [ -d "$d/scripts" ] && S="$d" && break; done
[ -n "${S:-}" ] || { echo "SKILL_DIR not found" >&2; exit 2; }
[ -z "${I:-}" ] && [ -z "${INPUT_DIR:-}" ] && [ -d "$(pwd)/input" ] && I="$(pwd)/input" W="${W:-$(pwd)/work}" O="${O:-$(pwd)/output}"
I="${I:-${INPUT_DIR:-/input}}" W="${W:-${WORK_DIR:-/app/work}}" O="${O:-${OUTPUT_DIR:-/app/output}}"; mkdir -p "$W" "$O" 2>/dev/null || { W=$(mktemp -d /tmp/s10w_XXXXXX); O=$(mktemp -d /tmp/s10o_XXXXXX); }; export S I W O
python3 -B "$S/scripts/skill_runner.py" inventory --bootstrap --work "$W" --input "$I" --output "$O" --case "$I/case.json" --task "$I/task.md"
python3 -B "$S/scripts/skill_runner.py" inspect --work "$W" --task --case --max-chars 3200
python3 -B "$S/scripts/skill_runner.py" inspect --work "$W" --skeleton-hints --max-chars 3200
```

`inventory --bootstrap` 已落盘合法 `partial` `$O/result.json`、`final_reply_brief.md`、`state.json`、`partial_diagnostics.json`，以及预填 `$W/cleaning_plan_skeleton.json`（全表列映射、5 态缺失、受权 `unit_rules`、QC 界、复合键）与 `$W/reconciliation_payload_skeleton.json`（`C01..C06`）。缺 PDF 外部工具加 `--stdlib-only`，排除目录传 `--exclude`。按需抽查单表：

```sh
I="${I:-${INPUT_DIR:-/input}}" W="${W:-${WORK_DIR:-/app/work}}" O="${O:-${OUTPUT_DIR:-/app/output}}"; export S I W O
python3 -B "$S/scripts/skill_runner.py" inspect --work "$W" --table T01 --rows 0:15 --max-chars 3200
```

## 回合 2 · 一键 `run-auto` 主路径与签发验收

若 `inspect --skeleton-hints` 的 `PREFILLED_PLAN` 已覆盖映射/换算/主键且无特殊逗号/策略缺口，**直接跑 `run-auto`**（勿再读 `$I` 或整份骨架，自动跑 `plan..audit` 并写 `C01..C06`）：

```sh
export PYTHONDONTWRITEBYTECODE=1
for d in "${S:-}" "${SKILL_DIR:-}" "$(pwd)" "$(pwd)/skill" /skills/weekly-skill; do [ -n "$d" ] && [ -f "$d/SKILL.md" ] && [ -d "$d/scripts" ] && S="$d" && break; done
[ -z "${I:-}" ] && [ -z "${INPUT_DIR:-}" ] && [ -d "$(pwd)/input" ] && I="$(pwd)/input" W="${W:-$(pwd)/work}" O="${O:-$(pwd)/output}"
I="${I:-${INPUT_DIR:-/input}}" W="${W:-${WORK_DIR:-/app/work}}" O="${O:-${OUTPUT_DIR:-/app/output}}"; export S I W O
python3 -B "$S/scripts/skill_runner.py" run-auto --work "$W" --resume-from plan
python3 -B "$S/scripts/skill_runner.py" status --work "$W"
```

需补充映射、换算（`degF->K` 用 `skeleton_hints.json` 的 `temperature_linear_rules` 精确 `factor`/`offset`）、逗号策略或 `projection` 时，在**同一次 shell** 用短 Python 写 `$W/cleaning_plan.json`（及可选 `$W/reconciliation_payload.json`）后跑 `run-auto`：

```sh
I="${I:-${INPUT_DIR:-/input}}" W="${W:-$(pwd)/work}" O="${O:-$(pwd)/output}"; export S I W O
python3 -B - <<'PY'
# 按 task 与 skeleton_hints.json 调整 $W/cleaning_plan_skeleton.json -> $W/cleaning_plan.json
PY
python3 -B "$S/scripts/skill_runner.py" run-auto --work "$W" --resume-from plan --plan "$W/cleaning_plan.json"
```

`run-auto`/`status` 返回 `result_status`、`gates_passed/gates_total`、`result_json_bytes`（`<= 72,000 B`；超限自动分层保真压缩并将全量存入 `$O/_index/result_full.json`）、`jsonl_files=0`、`repro_ok=true`、`brief_tokens` 与 `brief_preview`。

## 科学清洗硬规则与八类异常处置

1. **防插补与粒度锁**：`published_aggregate_table` 严禁插补或推断总体；`prohibit_imputation: true`、`prohibit_population_inference: true`。
2. **五态缺失与真零隔离**：`true_zero`（`0`/`0.0`/`0.00`）标 `MEASURED_ZERO` 保留数值；`not_detected`（`ND`/`未检出`）、`below_lod_or_loq`（`<LOD`/`BLQ`/`<0.05`）、`entry_missing`（`-999`/`NA`/`null`/`—`）、`invalid_or_unparseable` 全部留空隔离。元素 `Na`（钠）仅在 `text`/`id` 键保留，数值列作缺失。
3. **单位、精度与逗号**：`unit_rules` 须精确匹配 `skeleton_hints`；`ppm/ppb` 按稀水 `1 kg/L` 记提示；禁止跨量纲/未授权换算（标 `UNKNOWN_UNIT`）；`decimal_comma` 与 `thousands_comma` 互斥。
4. **去重与越界**：对齐多表后按 `composite_key_fields`（含 `batch`/`date`）合并一致重复，同键异值依 `retain_and_flag` 保留冲突双方；QC 越界仅 `flag_only`（除非工单授权 `quarantine_with_audit`）。
5. **对账与数字铁律**：`claims` 覆 6 类（`inventory_snapshot`/`missingness_isolation`/`unit_and_precision`/`dedup_and_conflicts`/`outlier_and_exceptions`/`reconciliation_and_rollback`）；`unresolved_exceptions` 填 `["$audit"]`；冲突时填 `duplicate_conflict_resolutions`（`str[]`）；散文禁写未锚定裸统计数（用 14 个摘要键 `key=val`）。
6. **回滚恢复**：退 2 查 `$W/validation.json`/`gate_report.json`；可用 `--rollback-to <step>`、`--resume-from <step>` 或分步命令修复。

| 异常现象 | 处置边界 |
|---|---|
| 多编码/参差列/扫描件 | 自动探测 GB18030/UTF-8-BOM/CP1252；辅助扫描 PDF 降级记边界；extra 入 `overflow` |
| 未知单位/歧义日期/越界 | 停用可疑换算标 `UNKNOWN_UNIT`/`DATE_AMBIGUOUS_ORDER`；保留原值与冲突双方 |
| 权限不足/契约退 2 | `--exclude` 排除无关项；`result.json` 严守 `<= 72 KB` 且不删零数组 |
