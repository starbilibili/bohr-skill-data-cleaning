# 字典优先的核对单

从工单确定行粒度、表别、指标、时间点和批次。逐列抄录原名、规范名、类型、允许值、单位、缺失码、检出限和上下界。
字典最小片段可用下列 JSON，原始列名为键。完整样例见 examples/minimal_case/data_dictionary.json。

    {"columns":{"v":{"canonical_col":"reading","type":"number","target_unit":"mg/L","min":"0"}}}

按来源区分规则。dictionary 引用字典块，workorder 引用工单块。inferred_from_schema 只用于没有规定的部分，写明 rationale。
规则块的方括号坐标必须逐字复制。引句可跨行断词，省略处用 …，数值不得截短。参考区禁止作为证据。
不同来源冲突时，保留原始行，单列争议，不用推断覆盖明文。JSON 字典的 columns、composite_key_fields 可机核。
自由文本由人或 Agent 复读语义。逐字命中只证明出处，无法单独证明解释正确。

|状态|举例|清洗值及标志|
|---|---|---|
|真零|0.00|保留，MEASURED_ZERO|
|未检出|ND、N.D.、未检出|空，NOT_DETECTED|
|低于阈值|BLQ、<LOD、<0.05|空，BELOW_LOD，原阈值见日志|
|缺录|空白、-999、NA、NR|空，MISSING_SENTINEL|
|不可解析|数字列出现文本|空，INVALID_RAW_VALUE|

不要把无效值转为零或 LOD 的一半。已发表汇总值不能充当独立样本。
统计只按规范数值列计算有效格最小值、中位数、最大值，越界格不参与。
全列无有效值时统计量为空。主键缺失时不合并。缺失列表中的额外 tokens 可用 column 限定范围。
