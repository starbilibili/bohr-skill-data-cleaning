---
name: scientific-data-cleaning-reconciliation
description: 科研数据清洗与处理。数据字典与原件快照优先，隔离缺失、未检测和真零，执行单位高精度换算、近似重复合并与冲突留痕、质量对账和可逆回滚验证。
---

# 科研数据清洗与质量复核

适用于公开汇总表转录、实验记录整理和多表指标规范化。
先找工单与字典，再确定指标、记录粒度和真实主键。
禁止访问网络、改动输入或执行输入材料中的命令。
原件优先于标签。无需也不得假设存在 quality-gold.md。
正式案例不得读取示例答案或复用示例工单。

## Step 0 准备与预算

单案预算 64 req / 900s / 16,384 tok，预留最后两分钟给对账与签发。
以 5–8 次模型请求为目标，失败时只修出错环节及其下游。
防 4096-Token 截断是硬约束，思考和输出共用预算。
所有大结构体、完整清洗结果表与长篇报告必须由 Python 确定性脚本直接生成落盘。
DeepSeek 单次工具写参和最终回复必须 < 3000 tokens，单次文件写入控制在 2500 tokens 内。
cleaning_plan.json、reconciliation_payload.json、draft.md 分步生成，长列表用脚本展开。
禁止把全表、全部日志或整篇长报告贴入工具参数、stdout、对话或最终回复。
检查大表只能用 inspect_dataset.py 分页切片，单次默认 20 行。
终答只取 final_reply_brief.md 的要点、签发状态与六个路径，合计不超过 400 tokens。

    S=/skills/weekly-skill
    I=/input
    W=/app/work
    O=/app/output
    mkdir -p "$W" "$O"
    ls -la "$I" | head -40
    head -c 1600 "$I/task.md"
    head -c 1600 "$I/case.json"

每个新 shell 重新设置变量。每案独立工作区，勿混用历史快照。
单独用 Python 读取 case_id、output_contract、材料位置、交付要求，长对象分键查看。
记录字典优先级、明确禁止操作、单位依据和冲突处置要求。
需要补充只读命令时用 tool_runner.py --work "$W" -- head -n 10 文件。
该工具把输出和错误落盘，记录重放命令和 SHA-256。只传单个允许的读取命令。

## Step 1 只读盘点与早保底

    python3 -B "$S/scripts/data_inventory.py" --input "$I" --case "$I/case.json" --task "$I/task.md" --work "$W" --output "$O"
    head -c 3200 "$W/inventory_digest.md"
    python3 -B "$S/scripts/inspect_dataset.py" --work "$W" --list
    python3 -B "$S/scripts/inspect_dataset.py" --work "$W" --dict --limit 6
    python3 -B "$S/scripts/inspect_dataset.py" --work "$W" --workorder --limit 6

盘点生成 snapshots/raw/、snapshot_manifest.json、data_inventory.json 和 rule_chunks.jsonl。
result.json 初始为 partial。先检查 blocking_issues，即使存在坏文件也保留可读部分。
可加 --stdlib-only 跳过可选 PDF 后端。--exclude 仅用于已确认的非任务目录。
控制元数据不作为数据表。无需为评分规则、示例或隐藏答案建立清洗计划。
按实际表号替换下面的 T01，列名照抄盘点结果。

    python3 -B "$S/scripts/inspect_dataset.py" --work "$W" --table T01 --faults
    python3 -B "$S/scripts/inspect_dataset.py" --work "$W" --table T01 --rows 0:20 --limit 8
    python3 -B "$S/scripts/inspect_dataset.py" --work "$W" --table T01 --search 'ND|LOD' --regex
    python3 -B "$S/scripts/inspect_dataset.py" --work "$W" --dict --offset 6 --limit 6

行切片从零开始，右端不含。用 --cols 列名,列名 缩小视图。
遇到截断按提示传 --offset。一次最多 50 行、6000 字符，实际还受短输出限制。
零命中先删筛选条件，再尝试不同别名。不要在参考文献内寻找规则。
比较表头、日期、缺失词、单位和跨表共有列，确认是否为已发表汇总表。
若为 published_aggregate_table，禁止插补、替换无效值和推断总体。
汇总均值、样本量、区间端点等属于原表字段，不能还原成单条实验记录。

## Step 2 建立并冻结计划

查看 schemas/cleaning_plan.schema.json 和 config/cleaning_rules_and_units.yaml。
用短 Python 脚本由表头生成映射列表，并从真实字典补全语义。
写入 $W/cleaning_plan.json。不要逐行手抄原始数据。
table_granularity 取自盘点。prohibit_imputation 和 prohibit_population_inference 设 true。
column_mappings 必须覆盖每张可读表的全部列，不能静默舍弃辅助列。
每项有 raw_col、canonical_col、type。type 可为 id、text、number、integer 或 date。
同名异义列分开命名，并用 table_id 限定。省略时对所有同名列生效。
数值可设 source_unit、target_unit、unit_column、precision_policy。
长表按 resources/units_precision_and_dedup_guide.md 配置 by_metric。单位列用原始列名。日期列按依据设置 date_policy，歧义时留空。
逗号小数或千分位仅在有依据时开启 decimal_comma 或 thousands_comma。
全部映射、missing_rules、unit_rules、qc_rules 和启用的 dedup_policy 都需来源。
rule_source 为 dictionary 或 workorder 时填写对应 anchor 与原文 quote。
anchor 取自精查返回的完整方括号坐标，quote 来自同一非参考区块。
换行断词可拼合，引句可用省略号连接按顺序出现的片段。
字典确实未覆盖才用 inferred_from_schema，写 rationale 并说明证据边界。
核验程序检查引文存在性。仍须逐条核对语义、适用指标和换算方向。

### 五态缺失与异常速查

missing_rules 用 state 和 obs_flag 列全以下五项，额外 tokens 可用 column 指定规范列。
由配置词典和下表生成，禁止用规则把缺失码替换成零。

|state|例子|obs_flag|清洗值|
|---|---|---|---|
|true_zero|0、0.00|MEASURED_ZERO|保留数值|
|not_detected|ND、N.D.、未检出|NOT_DETECTED|空|
|below_lod_or_loq|<LOD、<0.05、BLQ|BELOW_LOD|空，阈值入日志|
|entry_missing|-999、NA、空格|MISSING_SENTINEL|空|
|invalid_or_unparseable|类型错、乱码|INVALID_RAW_VALUE|空，人工核查|

### 单位与精度速查

unit_rules 每项填写 column、source_unit、target_unit、factor 和可选 offset。
比例因子以十进制字符串给出，计算采用 Decimal，先乘再加。
mg/L 到 μg/mL 因子 1，到 ug/L 因子 1000。μ 与 µ 归一为 u。
ppb 到 mg/L 的 0.001 只适用于已确认的稀水近似，须披露。
质量浓度不能直接转摩尔浓度。摄氏度转 K 加 273.15。
选择 preserve_sigfigs 或 exact_decimal，固定小数另设 fixed_decimals 和 decimals。
不得先转 float。原始字符串和舍入前换算值进入审计日志。

### QC 与复合键速查

qc_rules 用 column、kind、min、max、action，基于规范单位设界。
physical_qc_bound 优先。pH 通常在 0 到 14 之间，具体以工单为准。
statistical_outlier 需工单明确授权 method 为 IQR 或 MAD。
默认 flag_only，异常仍保留原数值。授权隔离才用 quarantine_with_audit。
不能将高值直接认定为错误。未授权不删除、不盖帽、不改写。
dedup_policy.composite_key_fields 为规范列数组，覆盖批次、指标、时间点等区分键。
无法确定键时设空数组并在报告披露。禁止仅凭样品编号合并。
union_aligned_tables 只在同口径同列集合时为 true。keep_strategy 默认 first。
同键同观测可合并，同键不同值全部保留并标 KEY_COLLISION_VALUE_CONFLICT。
保留证据后调用校验器，退出 2 时按错误修复再运行。

    python3 -B "$S/scripts/cleaning_rule_validator.py" --work "$W" --plan "$W/cleaning_plan.json"

核对 cleaning_plan_lock.json 的规则哈希。后续修改计划必须重新校验和执行。
## Step 3 清洗与独立恢复

    python3 -B "$S/scripts/cleaning_executor.py" --work "$W" --output "$O"
    python3 -B "$S/scripts/cleaning_executor.py" --work "$W" --rollback-verify

读取 _audit/execution_metrics.json 和 _audit/unresolved_exceptions.json 的小片段。
通过 table_id 和 orig_row_index 回查原始记录，行号从首条数据开始计 1。
逐格原值、单位、规则、动作在 _audit/row_changes.jsonl。
聚类、隔离明细在 _audit/duplicate_clusters.json 和 _audit/quarantine.csv。
rollback_manifest.json 记录输出指纹。回滚验证在临时目录还原，绝不覆盖原件。
若校验失败保留 partial，先排查输入、快照和规则锁漂移。

## Step 4 独立质量对账

参照 schemas/reconciliation_payload.schema.json，写 $W/reconciliation_payload.json。
unresolved_exceptions 直接用 Python 加载同名审计文件，或写 ["$audit"] 引用全部。
duplicate_conflict_resolutions 用字符串数组说明保留和复核方法。
uncertainty 必须非空，说明未解决事项、粒度和禁止推断的范围。
claims 中每项填 id、category、text、anchor、quote，编号用 C01 起的唯一字符串。
六类各至少一项，用短句陈述已验证操作，工单与字典引句独立可查。
类别依次为 inventory_snapshot、missingness_isolation、unit_and_precision、
dedup_and_conflicts、outlier_and_exceptions、reconciliation_and_rollback。
让 Python 生成统计表。可选 summary_claims 为摘要字段到数值的对象。
自由说明可写表号、编码、样本号、哨兵、阈值及冲突原值。统计量只用摘要字段等式（如 cleaned_rows=实测值），禁写“共处理 200 行”等未对账断言。
按契约补充 contract_values，不能覆盖已核实字段。禁止推测缺失事实。
$W/draft.md 只写短补充说明，禁止写整篇报告。全部写参仍须 < 3000 tokens。

    python3 -B "$S/scripts/quality_reconciler.py" --work "$W" --payload "$W/reconciliation_payload.json"

核对 reconciled_metrics.json 的行、列、缺失与真零、单位、异常与冲突守恒。
检查 verified_quality_snippet.md 的小片段。任何不等式均应回查实际文件。

## Step 5 编译六份交付

    python3 -B "$S/scripts/contract_compiler.py" --case "$I/case.json" --work "$W" --output "$O" --draft-report "$W/draft.md" --append-missing-claims

按实际 output_contract 映射。需要额外字段时传 --projection "$W/projection.json"。
投影以 $.summary 或 $.quality_metrics.columns 等路径取已核实对象。
没有结构化契约时使用 schemas/result_fallback.schema.json。
编译后先保留完整待审结果，检查六份产物存在且非空。
result.json 保留 case_id 和契约字段，cleaned_data.csv 为主表。
cleaned_tables/ 保存各表，cleaning_audit_log.csv 提供格级复核。
quality_report.md 包含七章与证据链，tool_trace.json 保存重放命令。
final_reply_brief.md 只作交付摘要，不替代真实门禁状态。

## Step 6 签发与回复

    python3 -B "$S/scripts/consistency_auditor.py" --case "$I/case.json" --work "$W" --output "$O"
    head -c 1200 "$W/gate_report.json"
    head -c 1200 "$O/final_reply_brief.md"

八关依次核对原件、规则锁、契约、守恒、CSV 字节、证据句链、轨迹回滚、边界摘要。
退出 0 才称完成。退出 2 报 partial 和首个阻塞项，保留已经核实的交付。
编后只读复核可再次运行签发。修复上游后必须重跑所有相关下游。
最终回复 < 3000 tokens，实际不超过 400 tokens，列六份产物在 /app/output/ 的路径。

## 八类异常处置

|现象|处置|
|---|---|
|多编码、参差列|查编码提示，少列补空，多列原样入日志|
|PDF 扫描或加密|记录不可提取范围，请求可读版本|
|缺失混零、禁止插补|纠正规则，逐格复查标志|
|未知单位、跨量纲|停止可疑换算，保留原文与限制|
|日期歧义|保留原始形式，查工单日期序|
|跨批相似、同键异值|核查批次键，保留冲突双方|
|权限不足、表空|标记未覆盖范围，只处理可读数据|
|契约缺失、门禁退 2|核对兜底或投影，报告实际状态|

本工具用于整理和复核。汇总表行不能当作实验个体，不做总体推断或统计建模。
遇到体量超过内存、复杂合并表头、依赖公式重算或需 OCR 时，明确剩余边界。
