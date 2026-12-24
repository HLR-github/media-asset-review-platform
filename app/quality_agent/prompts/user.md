# 本次质量巡检任务

- 仓库根目录：`$repo`
- case_id：`$case_id`
- 生成时间：`$generated_at`
- pytest 失败日志：`$pytest_log`
- git diff：`$git_diff`
- 应用日志：`$app_log`
- 测试摘要：`$test_summary`
- 故障模式元数据（可选提示）：`$fault_mode`
- 最多证据数：`$max_evidence`

请先阅读 `$schema_path` 和 `$pytest_log`，只在需要时读取已提供的 diff、日志摘要与相关源码/测试。遵守系统提示中的只读白名单与路径约束。

请输出一个符合上述系统提示和 schema 的 JSON 对象。`provider` 使用 `deepseek_harness`，`generated_at` 使用上面给出的时间，`case_id` 使用上面的值。不要输出任何 JSON 之外的内容。
