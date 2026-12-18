"_example_notice": "ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY"

# 数据质量报告（合成示例节选）

以下为七章可读结构的示意节选，数值来自包内合成演练，不是正式答案。

## 1. 清单与边界

published_aggregate_table；禁止插补与总体推断。

|table|asset|encoding|ragged|flags|
|---|---|---|---|---|
|T01|A05|gb18030/utf-8|0|missing=2; nd=1|
|T02|A06|utf-8-sig(BOM)|0|unit_suffix=4|
|T03|A07|utf-8|1|ragged_row=1|

## 2. 行数与分流对账

|table|raw_data_rows|cleaned_rows|dropped_exact_or_variant_duplicates|quarantined_error_rows|
|---|---|---|---|---|
|T01|8|7|1|0|
|T02|6|5|1|0|
|T03|3|3|0|0|

raw_data_rows=17 cleaned_rows=15 dropped_exact_or_variant_duplicates=2 quarantined_error_rows=0

## 3. 缺失与真零隔离

|flag|before|after|
|---|---|---|
|MEASURED_ZERO|1|1|
|NOT_DETECTED|1|1|
|BELOW_LOD|2|2|
|MISSING_SENTINEL|2|2|
|INVALID_RAW_VALUE|1|1|

缺失、未检出与阈值以下一律留空并打标；真零 0.00 保留为实测值。

## 4. 单位与精度

|conversion|count|
|---|---|
|ppb->mg/L|2|
|ug/mL->mg/L|1|
|ug/L->mg/L|1|

Decimal 复核，原值与换算前单位见 cleaning_audit_log.csv；有效数字位数保留。

## 5. 重复与冲突

近似重复 s-01/B01 与 S01/B01 合并保留代表行；跨批 B01/B02 不合并。
S07/B01 的 12.5 与 15.2 mg/L 同键异值，两行均保留并标 KEY_COLLISION_VALUE_CONFLICT。

## 6. 未解异常与人工核查

pH=16.2 超出 0–14 物理界，仅标记 OUTLIER_PHYSICAL_BOUND，不改值。
冲突双方与越界值待原发布方核对；缺失未填补，不推断总体。

## 7. 规则、回滚与证据

规则 SHA-256 与计划锁一致；回滚在独立临时目录还原 8 份原件并比对指纹，全部通过。
证据链：Raw → Snapshot → Rules → Clean → Reconcile → Audit；重放命令见 tool_trace.json。
