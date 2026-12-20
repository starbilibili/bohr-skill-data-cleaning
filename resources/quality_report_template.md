# 质量报告复核模板

|章节|核查问题|复核材料|
|---|---|---|
|清单与边界|来源、指纹、编码、表粒度是否齐全|snapshot_manifest.json|
|行数与分流|原行等于保留加合并加隔离吗|reconciled_metrics.json|
|缺失与真零|零、阈值、缺录、无效是否分开|数值列和标志列|
|单位与精度|每次换算都能追到原值吗|cleaning_audit_log.csv|
|重复与冲突|不同批次保留了吗|duplicate_clusters.json|
|未解异常|每个异常是否有行号和处置|unresolved_exceptions.json|
|规则、回滚与证据|恢复成功吗，六类句链能定位吗|rollback_verification.json 和 rule_chunks.json|

脚本按这七章生成报告，草稿仅补充最后一章。每条句链独占一行，顺序为 [C编号]、结论、方括号来源锚点。
最终答复取 final_reply_brief.md，补充真实签发状态。若 partial，列首个阻塞项及可复核的剩余范围，控制在 400 tokens 内。
`reconciliation_payload.json` 类型：`unresolved_exceptions` 填 `["$audit"]`；`duplicate_conflict_resolutions` 填非空 `list[str]`（禁止传 dict）；`uncertainty` 填非空 `list[str]`；`claims` 填 `C01..C06`（`id/category/text/anchor/quote`）。
