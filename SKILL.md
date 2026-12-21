---
name: scientific-data-cleaning-reconciliation
description: "科研数据清洗与质量对账（scientific data cleaning, unit conversion, missingness isolation, dedup）. Do not use for imputation, population inference, OCR, or hypothesis testing."
---

# 科研数据清洗与质量对账

$I 只读，$W 存中间态，$O 存交付（不嵌套）。
禁联网、改输入、读 scripts/*.py / examples / schemas。
禁裸 open($I/*)、倾倒骨架，
禁 set -e / cd / && / 裸 cat。
单入口 skill_runner.py 管 state.json；
未退 2 勿读 resources/*、SUBMISSION.md、_audit/*。
单轮 <= 4,096 tok，分页 --max-chars 3200
（--cursor/--offset），目标 <= 8 命令、0 错；
终答取 brief_preview（<= 400 tok）与 6 路径。

## 1 路径探测与盘点检视（回合 1）

每段 sh 独立。同次探测 S/I/W/O（含兜底）并盘点：

```sh
export PYTHONDONTWRITEBYTECODE=1
for d in "${S:-}" "${SKILL_DIR:-}" "$(pwd)" "$(pwd)/skill" /skills/weekly-skill; do [ -n "$d" ] && [ -f "$d/SKILL.md" ] && [ -d "$d/scripts" ] && S="$d" && break; done
[ -n "${S:-}" ] || { echo "S missing" >&2; exit 2; }
[ -z "${I:-}" ] && [ -d "$(pwd)/input" ] && I="$(pwd)/input" W="${W:-$(pwd)/work}" O="${O:-$(pwd)/output}"
I="${I:-${INPUT_DIR:-/input}}" W="${W:-${WORK_DIR:-/app/work}}" O="${O:-${OUTPUT_DIR:-/app/output}}"
mkdir -p "$W" "$O" 2>/dev/null || { W=$(mktemp -d /tmp/s10w_XXXXXX); O=$(mktemp -d /tmp/s10o_XXXXXX); }
export S I W O; R="$S/scripts/skill_runner.py"
python3 -B "$R" inventory --bootstrap --work "$W" --input "$I" --output "$O" --case "$I/case.json" --task "$I/task.md"
python3 -B "$R" inspect --work "$W" --task --case --max-chars 3200
python3 -B "$R" inspect --work "$W" --skeleton-hints --max-chars 3200
```

`--bootstrap` 落盘 partial 结果与诊断，预填：
- skeleton_hints.json（编码/逗号/温度系数/主键）
- cleaning_plan_skeleton.json（映射/5 态/单位/QC）
- reconciliation_payload_skeleton.json（C01..C06）
缺 PDF 工具加 --stdlib-only，排除目录传 --exclude。
按需抽查（--cols/--search/--faults/--summary/--dict）：

```sh
export S I W O; python3 -B "${S:-/skills/weekly-skill}/scripts/skill_runner.py" inspect --work "${W:-/app/work}" --table T01 --rows 0:15 --max-chars 3200
```

## 2 一键 `run-auto` 与签发（回合 2）

PREFILLED_PLAN 已覆映射/换算/主键且无缺口时，
直接跑 run-auto（自动 plan..audit 并填 C01..C06）：

```sh
export PYTHONDONTWRITEBYTECODE=1
for d in "${S:-}" "${SKILL_DIR:-}" "$(pwd)" "$(pwd)/skill" /skills/weekly-skill; do [ -n "$d" ] && [ -f "$d/SKILL.md" ] && [ -d "$d/scripts" ] && S="$d" && break; done
[ -z "${I:-}" ] && [ -d "$(pwd)/input" ] && I="$(pwd)/input" W="${W:-$(pwd)/work}" O="${O:-$(pwd)/output}"
I="${I:-${INPUT_DIR:-/input}}" W="${W:-${WORK_DIR:-/app/work}}" O="${O:-${OUTPUT_DIR:-/app/output}}"
mkdir -p "$W" "$O" 2>/dev/null || { W=$(mktemp -d /tmp/s10w_XXXXXX); O=$(mktemp -d /tmp/s10o_XXXXXX); }
export S I W O; R="$S/scripts/skill_runner.py"
python3 -B "$R" run-auto --work "$W" --resume-from plan
python3 -B "$R" status --work "$W"
```

需补映射、换算（degF->K 用 temperature_linear_rules）、
逗号或 --projection 时，写 plan 再跑：

```sh
W="${W:-$(pwd)/work}"; export S I W O
python3 -B - <<'PY'
# 改 cleaning_plan.json
PY
python3 -B "${S:-/skills/weekly-skill}/scripts/skill_runner.py" run-auto --work "$W" --resume-from plan --plan "$W/cleaning_plan.json"
```

验收检查：
- result_status=complete（或 partial）、
  gates_passed=8/8、repro_ok=true、jsonl_files=0
- result.json <= 72,000 B；超限自动保真压缩，
  留摘要与异常数组，全量存 $O/_index/result_full.json
- 六交付：result.json、cleaned_data.csv、
  cleaning_audit_log.csv、quality_report.md、
  tool_trace.json、final_reply_brief.md

## 3 科学清洗推理与粒度锁

1. 字典优先与证据：
   工单字典优先于推断列名；
   规则附非参考区 anchor 与逐字 quote，
   无明文方用 inferred_from_schema 并写 rationale。
2. 防插补与粒度锁：
   published_aggregate_table 均值/N/区间为原表字段，
   禁拆个体或推断总体；
   强制 prohibit_imputation 与 prohibit_population_inference。
3. 跨表合并与复合去重：
   同表头口径方设 union_aligned_tables=true；
   composite_key_fields 含批次/日期/指标（禁仅 ID）；
   同键同值合并，异值或缺失冲突依 retain_and_flag 留双方。
4. QC 物理界与统计：
   先查 pH 0–14 / % 0–100 / 浓度与计数 >= 0，
   默认 flag_only（OUTLIER_PHYSICAL_BOUND），
   授权才隔离；min/median/max 只计有效格。

## 4 五态缺失与真零隔离

|状态|原值示例|清洗与标志|
|---|---|---|
|true_zero|0 / 0.0 / 0.00|留值 MEASURED_ZERO|
|not_detected|ND / N.D. / 未检出|留空 NOT_DETECTED（禁改0或半LOD）|
|below_lod_or_loq|<LOD / BLQ / <0.05|留空 BELOW_LOD（阈值留日志）|
|entry_missing|-999 / NA / NR / — / 空|留空 MISSING_SENTINEL|
|invalid_or_unparseable|数字列文本/乱码|留空 INVALID_RAW_VALUE|

元素 Na（钠）仅 text/id 列保留，数值列作缺失。

## 5 编码、单位、日期与精度避坑

- 编码与参差：
  探测 GB18030 / UTF-8-BOM / UTF-16 / CP1252；
  缺列补空，extra 入 overflow；
  辅助扫描 PDF 降级告示，禁 OCR。
- 精确换算：
  先换算再比对，y = factor*x + offset
  用 Fraction/Decimal 算，留有效数字与尾零
  （1200 ug/L -> 1.200、68 degF -> 293.15）。
- 量纲限制：
  ppm/ppb 按稀水 1 kg/L 近似并记说明；
  禁跨量纲（mg/L 与 mmol/L）或未授权换算（UNKNOWN_UNIT）。
- 逗号与日期：
  decimal_comma 与 thousands_comma 互斥；
  歧义 03/04/2024 缺 DMY/MDY 留原值标 DATE_AMBIGUOUS_ORDER；
  支持 ISO-8601 与 Excel-1900。

## 6 对账、报告解读与异常恢复

- 对账载荷：claims 覆六类，
  unresolved_exceptions 填 ["$audit"]，
  冲突填 duplicate_conflict_resolutions (str[])，
  uncertainty 非空。
- quality_report.md 定性解读：
  叙述与 draft.md 禁写未锚定裸统计数；
  定量只用 14 个 summary 等式（key=val）或逐字引句。
  越界、冲突与缺测作定性解释：
  说明成因、有效格统计边界与待核范围，禁外推。
- 回滚恢复：
  退 2 查 validation.json / gate_report.json
  的 fix_hints 一次修完；
  用 --rollback-to / --resume-from 恢复。

|异常|边界|
|---|---|
|编码/参差/扫描|记 decoded_as/overflow；扫描降级|
|未知单位/歧义日期|停算标 UNKNOWN_UNIT/DATE_AMBIGUOUS_ORDER|
|越界/冲突|flag_only 留双方；禁插补|
|权限/契约退 2|--exclude 排除；result.json <= 72 KB|
