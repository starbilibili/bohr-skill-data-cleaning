"_example_notice": "ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY"

# final_reply_brief.md 合成示例（complete 形态）

case_id=synthetic-fe；粒度 published_aggregate_table。
行账：原始 17 → 保留 15，合并 2，隔离 0，守恒通过。
格级：有效 23（真零 1）、ND/LOD 3、缺录 2、无效 1、越界 1；单位换算 4 格。
数值列 min/median/max：iron 0.00/1.20/998.20；pH 6/7/7.1。
冲突 2 行同键异值均保留；换算与冲突处置见报告第 4、5 章。
回滚验证通过；待人工核查 6 项。缺失未填补，不推断总体。
/app/output/：result.json、cleaned_data.csv、cleaning_audit_log.csv、quality_report.md、tool_trace.json、final_reply_brief.md。

# partial 降级形态示例

签发前任一门禁失败（如 G6 报告被改动）时退出 2：
result.json 写为 status=partial 并带 blocking_issues（如 ["G6 report changed"]），
已核实的 cleaned_data.csv、summary、claims 与六份交付原样保留；
修复上游后重跑编译与签发即可恢复 complete，不覆盖合法历史产物。
