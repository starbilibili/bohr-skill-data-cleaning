# 合成演练

在提交包根目录执行以下任一命令。两次运行各自使用独立临时目录，结束自动清理。

    python3 -B examples/run_minimal_demo.py
    python3 -B examples/run_minimal_demo.py --stdlib-only

minimal_case 是公开汇总表转录的合成模拟。所有数值与编号均为演示编写。
文件 A 用 ASCII 交集和 CRLF，能同时按 GB18030、UTF-8 读取。文件 B 带 UTF-8 BOM。
真正含中文的 GB18030 压力样本由自检在临时目录创建。
minimal_case_replay.json 提供计划、复核说明和短草稿，锚点只对该目录的清单有效。
sample_outputs 含 expected_quality_report_excerpt.md、expected_brief_excerpt.md
与 expected_result_example.json 三个文件，是字段和报告片段，不能用作正式输入或答案。

若希望保留完整 work/ 与 output/ 产物，在包根目录执行（--dest 为等价别名）：

    python3 -B examples/run_minimal_demo.py --keep-out /tmp/s10-demo

命令输出 kept_dir 与六份交付产物路径的 JSON；无参数运行仍用 /tmp 临时目录并自动清理。

查看 work/gate_report.json。output/cleaned_data.csv 应有两个批次的同一样品，
同键异值两行保留，pH 越界保持原值。用来源表号与数据行号关联清洗表和审计表。
双模式指纹覆盖交付目录中除运行轨迹之外的全部文件，轨迹含时间与临时路径。
