# 先换算，再比对

1. 给每一指标确定唯一规范单位。以字符串声明 factor、offset 和物理上下界。换算采用 y = factor × x + offset。
2. 1 mg/L = 1 μg/mL = 1000 μg/L。ppb 视为 μg/L 仅适用于工单认可的稀水近似。缺密度时先人工核实。
3. mg/L 与 mmol/L 不能直接互换。没有明确单位时保留原始文本待核。未知内联单位触发 UNKNOWN_UNIT 并阻止签发。
4. 保留高精度十进制和尾零。fixed_decimals 要配 decimals，按最近偶数舍入。日志 exact 保存舍入前换算值，原文在 raw_value。
5. 2024-03-04 直接转日期。03/04/2024 仅在明确 MDY 或 DMY 时消歧。UTC 需要原始偏移。Excel 支持常用日期样式。
6. 按真实键选择批次、表别、日期、指标或时间点。规范键只用于比对，输出仍可关联原始写法。标点具有语义时禁用此去重。
7. 仅相同字段集合参与跨表合并。保留 first、last 或 most_complete，排序取决于相对路径与记录顺序。缺测标记不同按冲突保留。
8. QC 先看物理阈值。工单明示 IQR 或 MAD 时才开分布诊断。少于四个有效格不作分布标记。MAD 为零不作推断。
9. 稀疏行在原位置补空，溢出字段单独保留。隔离行在 work/_audit/quarantine.csv，需复原时按 snapshot_manifest.json 提取原件。

## 多指标长表

当 value 列混合不同量纲，计划可在同一项映射中指定原始指标列和单位列。

    {"raw_col":"value","canonical_col":"reading","type":"number",
     "metric_column":"metric","unit_column":"u",
     "by_metric":{"iron":{"target_unit":"mg/L"},"temp":{"target_unit":"K"}}}

另补真实来源。metric、u 两个原始列各自映射为 text。
每条 unit_rules 和 qc_rules 增加 metric，值与 by_metric 的键逐字相同。
主键须含规范指标列，统计按“列名 / 指标”分别复核。未列入计划的指标会阻断执行。
