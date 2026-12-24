# Quality Agent 诊断报告 · fault_cache_stale

- Provider: `rule_based`
- Failure type: `cache_stale`
- Confidence: `0.98`
- Needs human review: `True`
- Generated at: `2026-12-24T05:34:29Z`

## 根因
审核/编辑/上传新版本提交成功后遗漏了 invalidate_asset_cache，Redis 中 asset:detail:{id} 仍返回旧值。

## 摘要
失败断言显示写入后缓存键仍然存在（exists==1），并且资产详情 GET 仍命中旧 Redis 缓存，符合写后缓存未失效。

## 证据
1. `reports/agent_cases/inputs/cache_stale.pytest.log:5` — assert redis.exists(asset_cache_key(aid)) == 0
2. `reports/agent_cases/diffs/sample_cache_stale.diff:6` — +        logger.warning("fault injection cache_stale: skipping cache invalidation for asset %s", asset_id)
3. `app/cache.py:38` — if has_fault("cache_stale"):
4. `app/api/assets.py:260` — invalidate_asset_cache(asset.id)

## 建议修复
在审核、编辑元数据、上传新版本、发布与归档的事务提交后调用 invalidate_asset_cache(asset.id)，并确保删除发生在 commit 之后。

## 建议检查
- [ ] 重新执行审核通过后，GET /api/assets/<id> 立即返回新 status；Redis 中 asset:detail:<id> 已被删除
- [ ] 检查 asset 所有写路径（编辑、上传版本、审核、发布、归档、修订）是否都调用 invalidate_asset_cache
- [ ] 若使用 CACHE_TTL，确认 60 秒 TTL 内的旧数据不会让审核页误解状态

## 诊断候选
| rank | failure_type | confidence |
| --- | --- | --- |
| 1 | `cache_stale` | 0.98 |
| 2 | `unknown` | 0.05 |

证据复核：4/4 有效；schema_valid=True。

> 本报告为只读分析建议；`needs_human_review=true`，未自动修改代码、测试或配置。
