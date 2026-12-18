# 科研数据清洗与质量复核 1.0

在包根目录运行 `python3 -B examples/run_minimal_demo.py`。自检用 `python3 -B scripts/self_check.py`。
使用 Python 3.10+ 标准库，无需安装或联网。全部资源随包发布，许可证为 MIT。
可选 PDF 后端依次为 fitz、pdftotext、pypdf、pdfminer、pdfplumber，最后尝试简单文本流。
盘点传 --stdlib-only 可关闭前五项。模拟案例和双模式复现见 examples/README.md。
保留演练产物：`python3 -B examples/run_minimal_demo.py --keep-out /tmp/s10-demo`。

## 3 步替换成自己的输入

1. 准备独立只读输入目录 `$I`（case.json、task.md、字典与数据表），新建 `$W`、`$O`；
   先跑 `python3 -B scripts/data_inventory.py --bootstrap --input "$I" --case "$I/case.json" --task "$I/task.md" --work "$W" --output "$O"` 立即获得 schema-valid 的 partial 保底。
2. 跑 `python3 -B scripts/data_inventory.py --input "$I" --case "$I/case.json" --task "$I/task.md" --work "$W" --output "$O" --emit-skeleton`，
   用 `python3 -B scripts/inspect_dataset.py --work "$W" --list --max-chars 3500` 查看证据，从 `$W/cleaning_plan_skeleton.json` 与 `$W/reconciliation_payload_skeleton.json` 填空槽。
3. 依 SKILL.md Step 2–6 依次运行校验、清洗、对账、编译与签发；校验器退出 2 时读 `$W/validation.json` 的全量 blocking_issues 一次修复。

## 独立调用

每案准备独立只读输入、工作目录与输出目录。下面以平台路径为例。
按 SKILL.md 分步执行，在各阶段准备真实计划、说明与可选短草稿。

    export S=/skills/weekly-skill I=/input W=/app/work O=/app/output P="$S/scripts"
    python3 -B "$S/scripts/data_inventory.py" --input "$I" --case "$I/case.json" --task "$I/task.md" --work "$W" --output "$O"
    python3 -B "$S/scripts/inspect_dataset.py" --work "$W" --dict --limit 5 --max-chars 3500
    python3 -B "$S/scripts/cleaning_rule_validator.py" --work "$W" --plan "$W/cleaning_plan.json"
    python3 -B "$S/scripts/cleaning_executor.py" --work "$W" --output "$O"
    python3 -B "$S/scripts/cleaning_executor.py" --work "$W" --rollback-verify
    python3 -B "$S/scripts/quality_reconciler.py" --work "$W" --payload "$W/reconciliation_payload.json"
    python3 -B "$S/scripts/contract_compiler.py" --case "$I/case.json" --work "$W" --output "$O" --append-missing-claims
    python3 -B "$S/scripts/consistency_auditor.py" --case "$I/case.json" --work "$W" --output "$O"

用 --list 查看表号，--workorder 查看工单。按需 --table T01 --rows 0:10 --cols 列名。
计划字段详见 schemas/ 和 resources/。**config/*.yaml 为 JSON 子集的 YAML 1.2（JSON 语法即合法内容），不支持任意 YAML 特性。**
维护时一并复查配置、样例、引文坐标和单位方向，变更配置后重新冻结计划。
模板只作接口说明。正式案例须重新读表、确认引句和清洗边界。

## 交付与故障定位

|输出|用途|
|---|---|
|result.json|案例标识、清洗与复核结果，按实际契约投影|
|cleaned_data.csv|合并表，分表见 cleaned_tables/，每列带标志|
|cleaning_audit_log.csv|逐格原值、来源表、数据行号、规则和动作|
|quality_report.md|七章质量报告与可读证据链|
|tool_trace.json|重放命令和阶段指纹|
|final_reply_brief.md|短摘要及交付文件名|

每个阶段失败返回 2，先查看 work 中的错误记录或 gate_report.json。
盘点有不可读项时仍可对可用子集继续处理，最终报告必须披露阻塞范围。
已编译的丰富结果在签发失败时保留。封闭契约未设状态时，要从 gate_report.json 读取状态。
保留 work/snapshots/raw、清单、计划、审计文件及脚本版本用于独立重放。
在电子表格中按文本导入 ID、时间和原始值，禁用公式解析，防止前导零丢失。

## 适用范围

针对能装入内存、表头可辨、每列意义明确的科研数据表。PDF 仅作规则证据，不做图像识别。
不执行宏和公式，不支持密码破解、复杂 YAML、任意嵌套表或全量 JSON Schema 语义。
按规范列描述有效格，禁止推断总体、自动替换未检出记录或擅自修正高值。
计划中不支持的插补、删行和盖帽会被拒绝。精度、阈值、主键与引文授权仍须人审。
公开前使用 --strict-github 检查链接格式，实际公开访问需另行验证。
