"""Deterministic, offline baseline for the Quality Agent.

It turns bounded failure evidence into ranked, evidence-backed hypotheses.  It
never calls an LLM or a network service, so CI can run it without credentials.
A future provider can reuse the same report contract and be plugged in by name.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

from app.quality_agent.providers.base import AnalysisContext, BaseProvider


@dataclass(frozen=True)
class Profile:
    failure_type: str
    title: str
    root_cause: str
    summary: str
    suggested_fix: str
    checks: tuple[str, ...]
    signals: tuple[tuple[str, int], ...]
    diff_signals: tuple[tuple[str, int], ...]
    log_evidence: str
    anchors: tuple[tuple[str, str], ...]


PROFILES: tuple[Profile, ...] = (
    Profile(
        failure_type="cache_stale",
        title="写后缓存没有失效",
        root_cause="审核/编辑/上传新版本提交成功后遗漏了 invalidate_asset_cache，Redis 中 asset:detail:{id} 仍返回旧值。",
        summary="失败断言显示写入后缓存键仍然存在（exists==1），并且资产详情 GET 仍命中旧 Redis 缓存，符合写后缓存未失效。",
        suggested_fix="在审核、编辑元数据、上传新版本、发布与归档的事务提交后调用 invalidate_asset_cache(asset.id)，并确保删除发生在 commit 之后。",
        checks=(
            "重新执行审核通过后，GET /api/assets/<id> 立即返回新 status；Redis 中 asset:detail:<id> 已被删除",
            "检查 asset 所有写路径（编辑、上传版本、审核、发布、归档、修订）是否都调用 invalidate_asset_cache",
            "若使用 CACHE_TTL，确认 60 秒 TTL 内的旧数据不会让审核页误解状态",
        ),
        signals=(
            (r"fault\s+injection\s+cache_stale", 7),
            (r"\bcache_stale\b", 5),
            (r"asset_cache_key\s*\(", 3),
            (r"skipping\s+cache\s+invalidation", 3),
            (r"cache\s+invalidation", 3),
            (r"redis\.exists\s*\(", 2),
            (r"asset:detail:", 1),
        ),
        diff_signals=((
            r"invalidate_asset_cache|asset_cache_key|cache\s*invalidat", 2
        ),),
        log_evidence=r"asset_cache_key|asset:detail|cache_stale|redis\.exists",
        anchors=(
            ("app/cache.py", 'has_fault("cache_stale")'),
            ("app/api/assets.py", "invalidate_asset_cache(asset.id)"),
        ),
    ),
    Profile(
        failure_type="permission_bypass",
        title="权限检查被绕过",
        root_cause="服务端权限校验缺失或被跳过（require_roles/can_* 返回 True），只读或无关角色拿到了写权限，预期 403 却实际成功。",
        summary="负向权限用例期望 FORBIDDEN/403，但请求返回 201/200 成功，说明角色或对象归属检查没有生效。",
        suggested_fix="在目标路由恢复服务端 require_roles/can_* 检查，并同时校验角色与对象归属；不要只在 Jinja 模板里隐藏按钮。",
        checks=(
            "用 viewer、photographer、非所属 contributor 分别重复该写请求，均应 403 FORBIDDEN",
            "确认 API 层面的权限检查在 commit 前执行，且没有绕过分支（如 has_fault）在正常环境生效",
            "检查权限矩阵测试是否覆盖该角色/对象组合",
        ),
        signals=(
            (r"\bpermission_bypass\b", 6),
            (r"\bFORBIDDEN\b", 5),
            (r"\b403\b", 2),
            (r"required_roles", 2),
            (r"无权|无权限|权限不足", 1),
        ),
        diff_signals=((
            r"permission_bypass|require_roles|FORBIDDEN|403", 2
        ),),
        log_evidence=r"FORBIDDEN|permission_bypass|expect_error\(denied, 403",
        anchors=(
            ("app/permissions.py", "permission_bypass"),
            ("app/permissions.py", "raise ApiError(403, \"FORBIDDEN\""),
        ),
    ),
    Profile(
        failure_type="duplicate_review",
        title="同一版本被重复审核",
        root_cause="审核入口未检查 DocumentReview/AssetReview 已存在（或重复审核保护分支被绕过），导致同一版本在退回重提后被再次批准/退回；预期 409 ALREADY_REVIEWED 却成功。",
        summary="失败断言期望 409/ALREADY_REVIEWED，实际 200；响应中已存在该版本的审核记录，说明重复审核未被拒绝。",
        suggested_fix="审核前查询同一 document_version_id 的审核记录，存在则 409 ALREADY_REVIEWED；退回后应生成新版本再审，不要复用已审核版本。",
        checks=(
            "同一已提交版本第二次调用 /review、/approve 应返回 409 ALREADY_REVIEWED",
            "退回后修改正文并提交，应产生新 version_no，审核记录挂在最新版本上",
            "检查文档与素材两条审核路径的重复审核保护是否一致",
        ),
        signals=(
            (r"\bduplicate_review\b", 6),
            (r"\bALREADY_REVIEWED\b", 5),
            (r"\bALREADY_REVIEWED\b|already.?reviewed", 2),
            (r"该版本已审核|重复审核", 2),
        ),
        diff_signals=((
            r"duplicate_review|ALREADY_REVIEWED|existing_review", 2
        ),),
        log_evidence=r"ALREADY_REVIEWED|duplicate_review|already.?reviewed",
        anchors=(
            ("app/api/documents.py", "duplicate_review"),
            ("app/api/assets.py", "duplicate_review"),
        ),
    ),
    Profile(
        failure_type="duplicate_upload",
        title="重复上传未命中幂等去重",
        root_cause="上传入口的 sha256+活动（或幂等键）查询缺失/被跳过，重复内容未返回 200 duplicate=true，反而新建了资产版本（201）。",
        summary="用例断言重复上传响应为 200，实际 201；说明相同内容再次上传被当作新资产创建，缺少 checksum 去重。",
        suggested_fix="恢复上传前对 activity_id + sha256（必要时 request_id 幂等键）的查找：命中时返回 200、duplicate=true 及已有 asset，不新增对象/版本。",
        checks=(
            "相同文件在同一个活动重复上传应 200 且 duplicate=true，资产数量不增加",
            "删掉已有记录后上传同内容，应恢复为新上传 201",
            "跨活动相同 checksum 不应被错误判为重复；确认范围包含 activity_id",
        ),
        signals=(
            (r"\bduplicate_upload\b", 6),
            (r"duplicate\.status_code\s*==\s*200", 4),
            (r"201\s*==\s*200|200\s*==\s*201", 2),
            (r"\bduplicate\b", 2),
            (r"重复上传|去重", 1),
        ),
        diff_signals=((
            r"duplicate_upload|duplicate\.status_code|duplicate\s*=", 2
        ),),
        log_evidence=r"duplicate\.status_code|201 == 200|duplicate_upload",
        anchors=(
            ("app/api/assets.py", "duplicate_upload"),
            ("app/api/assets.py", "duplicate"),
        ),
    ),
    Profile(
        failure_type="illegal_state_transition",
        title="非法状态流转未被拒绝",
        root_cause="状态机前置检查缺失或被绕过（如在非 SUBMITTED/APPROVED 状态调用 submit/review/publish/archive），错误请求返回 200 而不是 409 INVALID_STATE。",
        summary="用例期望 409 INVALID_STATE 但请求实际 200 成功；状态前置条件没有在服务端生效，允许了非法状态转换。",
        suggested_fix="在每条状态流转写入前严格检查当前 status 并抛 ApiError(409, INVALID_STATE, 当前状态...)，状态检查与更新应在同一锁事务中完成。",
        checks=(
            "先对 DRAFT/APPROVED 等非法前置状态调用 submit/review/publish/archive，均应 409 INVALID_STATE",
            "并发状态变更只能有一个成功，另一个应得到 409 而不是覆盖状态",
            "确认所有状态分支都覆盖（含审核通过后的发布、归档前的前置条件）",
        ),
        signals=(
            (r"\billegal_state_transition\b", 6),
            (r"\bINVALID_STATE\b", 5),
            (r"\b409\b", 2),
            (r"状态不允许|状态非法", 1),
        ),
        diff_signals=((
            r"illegal_state_transition|INVALID_STATE|asset\.status\s*!=|doc\.status\s*!=", 2
        ),),
        log_evidence=r"INVALID_STATE|illegal_state_transition",
        anchors=(
            ("app/api/assets.py", "illegal_state_transition"),
            ("app/api/documents.py", "illegal_state_transition"),
        ),
    ),
    Profile(
        failure_type="version_mismatch",
        title="版本号不一致没有被拒绝",
        root_cause="审核/草稿保存没有比较调用方 version_no 与当前/提交版本，过期版本操作被接受（期望 409 VERSION_MISMATCH）。",
        summary="用例提交过期/不存在的 version_no 期望 409 VERSION_MISMATCH，实际 200 成功；版本前置条件校验缺失。",
        suggested_fix="在审核、草稿保存与变更请求入口校验 version_no/base_version_no；不一致返回 409 VERSION_MISMATCH，并附 current_version_no 与最新版本摘要。",
        checks=(
            "提交 version_no=99 或旧版本号应 409 VERSION_MISMATCH，并返回当前版本号",
            "旧标签页保存草稿冲突后应刷新/对比，而不是覆盖最新版本",
            "确认提交审核后的 submitted_version_id 与审核目标一致",
        ),
        signals=(
            (r"\bversion_mismatch\b", 6),
            (r"\bVERSION_MISMATCH\b", 5),
            (r'"version_no"\s*:\s*99|version_no\s*=\s*99', 3),
            (r"审核版本与提交版本不一致|版本不一致", 1),
        ),
        diff_signals=((
            r"version_mismatch|VERSION_MISMATCH|submitted_version_no|version_no", 2
        ),),
        log_evidence=r"VERSION_MISMATCH|version_no.*99|version_mismatch",
        anchors=(
            ("app/api/documents.py", "version_mismatch"),
            ("app/api/documents.py", "VERSION_MISMATCH"),
        ),
    ),
    Profile(
        failure_type="orphan_file",
        title="数据库回滚后留下孤儿对象或文件丢失",
        root_cause="上传/事务失败未清理对象存储中的新对象，或数据库事务回滚与文件写入的顺序不一致，导致附件 404 或出现无元数据的孤儿文件。",
        summary="用例操作应能取到刚上传的文件内容（200），实际 404；或对象存储写成功但事务回滚后文件未清理。",
        suggested_fix="在写文件成功后若 DB 创建失败，用 try/except 补偿删除已写入对象；或采用先数据库记录后上传并对失败做清理；验收需校验对象与 DB 一致。",
        checks=(
            "上传后立即 GET 文件应 200；强制 DB 异常回滚后对象不应残留",
            "检查 object key 是否与 AssetVersion 记录一致，并确认失败时没有孤儿 key",
            "重试上传时不应留下半个版本或悬挂对象",
        ),
        signals=(
            (r"\borphan_file\b", 6),
            (r"404\s*==\s*200|200\s*==\s*404", 2),
            (r"content\.status_code", 2),
            (r"\borphan\b", 2),
            (r"孤儿|回滚.*文件|rollback.*file", 1),
        ),
        diff_signals=((
            r"orphan_file|orphan|remove_object|except\s*:", 2
        ),),
        log_evidence=r"content\.status_code|404 == 200|orphan_file",
        anchors=(
            ("app/api/assets.py", "orphan_file"),
            ("app/api/assets.py", "remove_object"),
        ),
    ),
    Profile(
        failure_type="audit_missing",
        title="关键操作未写入审计日志",
        root_cause="业务事务成功后没有调用 write_audit，或 audit 写入被跳过，导致 AuditLog 数量没有按预期增加（assert 0 == 1）。",
        summary="用例期望关键写操作新增 1 条 AuditLog，实际为 0；审计记录缺失。",
        suggested_fix="在状态变更/权限敏感操作完成的位置调用 write_audit(action, entity_type, entity_id, detail)，并验证与业务操作在同一事务内保留；检查 audit_missing 绕过分支不在正常环境开启。",
        checks=(
            "执行审核通过后查询 AuditLog，应新增与操作对应的 action/entity 记录",
            "失败或被拒绝的操作不应伪造成功审计；需按规范记录失败或跳过",
            "确认审计写入不会因为异常被静默吞掉",
        ),
        signals=(
            (r"\baudit_missing\b", 6),
            (r"\bAuditLog\b", 4),
            (r"audit\b.*\bmissing\b|missing\b.*\baudit\b", 2),
            (r"0\s*==\s*1", 1),
        ),
        diff_signals=((
            r"audit_missing|write_audit|AuditLog", 2
        ),),
        log_evidence=r"AuditLog|audit_missing|0 == 1",
        anchors=(
            ("app/audit.py", "audit_missing"),
            ("app/audit.py", "write_audit"),
        ),
    ),
    Profile(
        failure_type="test_data_pollution",
        title="测试数据污染/用例隔离失效",
        root_cause="测试间共享数据库、Redis 或对象存储状态且清理 fixture 失效，前一个用例的残留数据影响当前断言计数或唯一约束。",
        summary="失败表明当前用例读到了不属于本次测试的残留数据（数量比隔离环境多、唯一约束冲突或随机失败），属于测试隔离/夹具问题而非业务回归。",
        suggested_fix="确认 conftest 的 clean_state 夹具在每个用例前清空 DB、Redis 与两个 bucket；不要依赖执行顺序，固定使用唯一活动名/ID，并复跑单用例验证是否仍失败。",
        checks=(
            "单独运行该用例是否通过；全量运行才失败则优先查测试间隔离",
            "检查 drop_all/create_all、Redis flushdb、bucket 清理是否在 fixture 中生效",
            "检查是否用了固定 email/活动名等可能残留的全局状态",
        ),
        signals=(
            (r"\btest_data_pollution\b", 6),
            (r"residual\s+data|leftover|previous\s+test|not\s+isolated|pollut", 4),
            (r"残留|测试数据污染|前一个测试", 2),
            (r"clean_state|teardown", 1),
        ),
        diff_signals=((r"clean_state|teardown|fixture|cleanup", 1),),
        log_evidence=r"residual data|previous test|test_data_pollution|leftover|clean_state",
        anchors=(("tests/conftest.py", "def clean_state(app):"),),
    ),
    Profile(
        failure_type="environment_error",
        title="测试/运行环境不可用",
        root_cause="MySQL、Redis、对象存储或依赖服务未启动/连接串错误，测试在 setup 阶段抛出连接异常，而非业务断言失败。",
        summary="失败信息为连接被拒绝、超时或 OperationalError/ConnectionError，属于环境或基础设施问题。",
        suggested_fix="先确认 docker compose 的 mysql/redis/minio 均健康、环境变量和端口生效；重启依赖后重跑同一用例。环境问题不应通过修改业务代码掩盖。",
        checks=(
            "检查 docker compose ps 和 /readyz 是否全部 ok",
            "确认 DATABASE_URL、REDIS_URL、MINIO_ENDPOINT 与容器内网络一致",
            "修复环境后单独重跑目标用例，确认不是业务回归",
        ),
        signals=(
            (r"\benvironment_error\b", 6),
            (r"Connection\s+refused|Can't\s+connect\s+to\s+MySQL|could\s+not\s+connect|OperationalError|ConnectionError", 4),
            (r"redis\.exceptions|pymysql\.err|service\s+unavailable|ServiceUnavailable", 3),
            (r"timed?\s*out|timeout", 1),
        ),
        diff_signals=((r"DATABASE_URL|REDIS_URL|MINIO_ENDPOINT|connection", 1),),
        log_evidence=r"Connection refused|Can't connect to MySQL|OperationalError|ConnectionError|environment_error",
        anchors=(("app/config.py", "REDIS_URL = os.getenv"),),
    ),
)

FALLBACK = Profile(
    failure_type="unknown",
    title="证据不足，无法可靠归因",
    root_cause="现有日志与 diff 未命中可复核的故障模式；需要更多上下文或人工判断。",
    summary="未找到足够证据支持任何特定的根因候选，本次不猜测，交由人工复核。",
    suggested_fix="补充完整 pytest 失败段落、相关 git diff、app 日志与复现步骤后重跑；若涉及环境，请先确认依赖服务健康。",
    checks=("重新收集完整失败日志并确认可复现", "检查是否需要维护者人工审查"),
    signals=(),
    diff_signals=(),
    log_evidence=r"^E\s+|FAILED |Error",
    anchors=(),
)

PROFILE_BY_TYPE = {p.failure_type: p for p in PROFILES}
PROFILE_BY_TYPE["unknown"] = FALLBACK
MIN_TOP_SCORE = 3.5


def _search_any(patterns: tuple[tuple[str, int], ...], text: str) -> int:
    total = 0
    for pattern, weight in patterns:
        if re.search(pattern, text, flags=re.IGNORECASE | re.MULTILINE):
            total += weight
    return total


def _scores(context: AnalysisContext) -> dict[str, int]:
    # Hard context caps: a huge log must never be shipped wholesale to a model.
    # (The report trace records the actual cap and input sizes.)
    haystack = "\n".join(
        [context.pytest_text[:180000], context.app_log_text[:60000], context.test_summary[:40000]]
    )
    diff = context.git_diff_text[:80000]
    out: dict[str, int] = {}
    for profile in PROFILES:
        out[profile.failure_type] = (
            _search_any(profile.signals, haystack) + _search_any(profile.diff_signals, diff)
        )
    if context.fault_mode and context.fault_mode in out:
        # Optional metadata is only a small tie-breaker; it can never replace
        # evidence.  The evaluation never passes this hint.
        out[context.fault_mode] += 2
    return out


def _log_evidence(lines: list[str], path: str, pattern: str, limit: int = 1) -> list[dict]:
    out: list[dict] = []
    rx = re.compile(pattern, re.IGNORECASE)
    for no, line in enumerate(lines, 1):
        if rx.search(line):
            q = line.strip()
            if q:
                out.append({"source": path, "line": no, "quote": q[:500]})
            if len(out) >= limit:
                break
    return out


def _evidence_for(profile: Profile, context: AnalysisContext) -> list[dict]:
    items = _log_evidence(context.pytest_text.splitlines(), context.pytest_log_path, profile.log_evidence, 1)
    if context.git_diff_path:
        dlines = context.git_diff_text.splitlines()
        # The diff adds a pointer to the changed hunk if the text itself matched.
        for no, line in enumerate(dlines, 1):
            if line[:1] in "+-" and any(re.search(pat, line, re.IGNORECASE)
                                         for pat, _ in profile.diff_signals):
                items.append({"source": context.git_diff_path, "line": no, "quote": line.strip()[:500]})
                break
    for path, needle in profile.anchors:
        try:
            found = context.tools.find_in_file(path, needle, limit=1)
        except Exception:  # an anchor that moved must not break analysis
            found = []
        for f in found:
            items.append(f)
            break
    # Deduplicate on source/line/quote and cap.  The cap is recorded in trace.
    seen: set[tuple] = set()
    deduped: list[dict] = []
    for it in items:
        key = (it.get("source"), it.get("line"), it.get("quote"))
        if key not in seen:
            seen.add(key)
            deduped.append(it)
    return deduped[: max(1, int(context.max_evidence))]


def _confidence(score: int) -> float:
    return min(0.98, round(0.48 + score * 0.04, 2))


def _make_candidate(rank: int, profile: Profile, confidence: float, evidence: list[dict]) -> dict[str, Any]:
    return {
        "rank": rank,
        "failure_type": profile.failure_type,
        "title": profile.title,
        "root_cause": profile.root_cause,
        "summary": profile.summary,
        "confidence": confidence,
        "evidence": evidence,
        "suggested_fix": profile.suggested_fix,
        "suggested_checks": list(profile.checks),
    }


class RuleBasedProvider(BaseProvider):
    name = "rule_based"

    def analyze(self, context: AnalysisContext) -> dict[str, Any]:
        started = time.monotonic()
        scores = _scores(context)
        ranked = sorted(((s, t) for t, s in scores.items() if s > 0), reverse=True)
        round_observations: list[dict[str, Any]] = []

        round_observations.append({
            "round": 1,
            "action": "extract_failure_signals",
            "signal_scores": scores,
            "message": "在截断的 pytest/app 日志与 git diff 上匹配故障画像。",
        })

        top_score, top_type = (ranked[0] if ranked else (0, "unknown"))
        anchored = top_score >= MIN_TOP_SCORE
        chosen_type = top_type if anchored else "unknown"
        chosen_profile = PROFILE_BY_TYPE[chosen_type]

        round_observations.append({
            "round": 2,
            "action": "collect_repo_evidence",
            "candidate": chosen_type,
            "message": "只从仓库内被允许的文本文件与输入日志中提取可复核的引用。",
        })

        if chosen_type != "unknown":
            evidence = _evidence_for(chosen_profile, context)
            top_conf = _confidence(top_score)
            candidates = [
                _make_candidate(1, chosen_profile, top_conf, evidence)
            ]
            # Additional low-confidence alternatives make Top-3 meaningful and
            # help a human see competing explanations.
            for idx, (score, ftype) in enumerate(ranked[1:3], start=2):
                prof = PROFILE_BY_TYPE[ftype]
                candidates.append(_make_candidate(idx, prof, min(0.45, round(0.25 + score * 0.02, 2)),
                                                   _evidence_for(prof, context)))
            if len(candidates) < 3:
                candidates.append(_make_candidate(len(candidates) + 1, FALLBACK, 0.05, []))
            report: dict[str, Any] = {
                "failure_type": chosen_type,
                "summary": chosen_profile.summary,
                "root_cause": chosen_profile.root_cause,
                "evidence": evidence,
                "suggested_fix": chosen_profile.suggested_fix,
                "suggested_checks": list(chosen_profile.checks),
                "confidence": top_conf,
                "diagnosis": candidates,
            }
        else:
            evidence = _evidence_for(FALLBACK, context)
            candidates = [_make_candidate(1, FALLBACK, 0.2, evidence)]
            report = {
                "failure_type": "unknown",
                "summary": FALLBACK.summary,
                "root_cause": FALLBACK.root_cause,
                "evidence": evidence,
                "suggested_fix": FALLBACK.suggested_fix,
                "suggested_checks": list(FALLBACK.checks),
                "confidence": 0.2,
                "diagnosis": candidates,
            }

        round_observations.append({
            "round": 3,
            "action": "verify_and_finalize",
            "message": "顶层证据与候选证据将交由 schema.finalize_report 再读文件/行号二次校验。",
        })

        # input size accounting is deliberately recorded; this is how examples
        # can show context limits rather than "we sent the whole repo".
        inputs = {
            "pytest_log": {"path": context.pytest_log_path, "chars": len(context.pytest_text)},
            "git_diff": ({"path": context.git_diff_path, "chars": len(context.git_diff_text)}
                         if context.git_diff_path else None),
            "app_log": ({"path": context.app_log_path, "chars": len(context.app_log_text)}
                        if context.app_log_path else None),
            "test_summary": ({"path": context.test_summary_path, "chars": len(context.test_summary)}
                             if context.test_summary_path else None),
            "fault_mode_hint": context.fault_mode,
            "context_caps": {"pytest_chars": 180000, "git_diff_chars": 80000,
                              "app_log_chars": 60000, "test_summary_chars": 40000,
                              "evidence_items": context.max_evidence},
        }
        return {
            "schema_version": "1.0",
            "case_id": context.case_id or "adhoc-rule-based",
            "provider": self.name,
            "generated_at": context.inputs.get("generated_at", ""),
            "needs_human_review": True,
            "trace": {
                "strategy": "deterministic profile scoring + repo evidence verification",
                "rounds": round_observations,
                "tool_calls": list(context.tools.calls),
                "context": inputs,
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
            },
            "inputs": inputs,
            "redactions": [],
            **report,
        }
