#!/usr/bin/env python3
"""使用业务小白式自然语言审计 ops-dataset-query 一体化取数流程。"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import html
import json
import math
import re
import shutil
import subprocess
import threading
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from itertools import zip_longest
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
SKILL_DATA = ROOT / ".codex/skills/ops-dataset-query/data"
FEEDBACK_ROOT = ROOT / "opscli/skills/templates/ops-feedback"
DEFAULT_OUTPUT = ROOT / "output/ops-dataset-query-novice-matrix-20260825"
SESSION_ID = "ops-dataset-query-novice-matrix-20260825"
SKILL_VERSION = "1.3.25"
HARNESS_VERSION = "1.0.1"
DATE_TEXT = "2026年8月1日到8月7日"
TECHNICAL_BASELINE = {
    "name": "第一版技术提示词矩阵",
    "field_success_rate": 0.9236918604651163,
    "field_failure_rate": 0.07630813953488372,
    "query_case_success_rate": 0.8900343642611683,
}
ACCEPTABLE_OUTCOMES = {"success", "reasonable_clarification"}
FAILURE_OUTCOMES = {
    "wrong_dataset",
    "field_mapping_failed",
    "silent_field_ambiguity",
    "missing_required_clarification",
    "erroneous_clarification",
    "blocked",
    "execution_failed",
    "invalid_response",
}


@dataclass(frozen=True)
class CaseSpec:
    """保存一个自然语言用例的预期路由、字段和澄清边界。"""

    case_id: str
    source: str
    target_table_id: int
    target_dataset_name: str
    prompt: str
    expected_table_ids: tuple[int, ...]
    target_fields: tuple[str, ...] = ()
    target_labels: tuple[str, ...] = ()
    allow_clarify: bool = False
    require_clarify: bool = False
    clarify_reason: str = ""
    limit: int | None = None


def arguments() -> argparse.Namespace:
    """解析矩阵运行参数。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--dataset-ratio", type=float, default=1.0)
    parser.add_argument("--field-ratio", type=float, default=0.8)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--max-cases", type=int)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="复用现有 case-results.jsonl 只重生成报告，不调用 opscli",
    )
    return parser.parse_args()


def read_csv(name: str) -> list[dict[str, str]]:
    """按 CSV 结构读取 Skill 本地元数据。"""
    with (SKILL_DATA / name).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def read_catalog() -> list[dict[str, Any]]:
    """读取当前账号已安装的数据集意图目录。"""
    payload = json.loads((SKILL_DATA / "dataset_catalog.json").read_text(encoding="utf-8"))
    return [item for item in payload.get("intents", []) if isinstance(item, dict)]


def unique_fields(fields: list[dict[str, str]]) -> list[dict[str, str]]:
    """按物理字段名去重，并优先保留有人类可读中文名的记录。"""
    selected: dict[str, dict[str, str]] = {}
    for item in fields:
        name = str(item.get("field_name") or "").strip()
        if not name:
            continue
        current = selected.get(name)
        label = str(item.get("verbose_name") or name).strip()
        if current is None or str(current.get("verbose_name") or name) == name != label:
            selected[name] = item
    return list(selected.values())


def stable_targets(
    fields: list[dict[str, str]], table_id: int, ratio: float
) -> list[dict[str, str]]:
    """稳定抽取至少指定比例字段，并按原始元数据顺序返回。"""
    if not fields:
        return []
    count = min(len(fields), max(1, math.ceil(len(fields) * ratio)))
    ranked = sorted(
        fields,
        key=lambda item: hashlib.sha256(
            f"novice:{table_id}:{item['field_name']}".encode()
        ).hexdigest(),
    )
    names = {item["field_name"] for item in ranked[:count]}
    return [item for item in fields if item["field_name"] in names]


def chunks(values: list[dict[str, str]], size: int) -> list[list[dict[str, str]]]:
    """把同类字段切成小批，避免单条小白问句异常冗长。"""
    return [values[index : index + size] for index in range(0, len(values), size)]


def clean_cue(value: str) -> str:
    """把意图名称改写为口语化业务主题，不暴露数据集技术概念。"""
    cue = value.strip()
    cue = re.sub(r"(?:综合)?分析\d*$", "", cue).strip(" 、，")
    cue = cue.replace("数据集", "").replace("数据表", "")
    return cue or "帮我看看这些业务数据"


CUE_OVERRIDES = {
    7: "把我们现在能用的渠道整理一下",
    52: "想查BI仪表盘分享人与使用人的访问明细",
    61: "想按部门汇总BI仪表盘分享使用次数",
}


def dataset_cues(
    datasets: list[dict[str, str]], intents: list[dict[str, Any]]
) -> dict[int, str]:
    """为每个业务数据集选择一个不带表名和 ID 的自然语言场景。"""
    by_table: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for item in intents:
        try:
            by_table[int(item.get("table_id"))].append(item)
        except (TypeError, ValueError):
            continue
    cues: dict[int, str] = {}
    for dataset in datasets:
        table_id = int(dataset["table_id"])
        if table_id in CUE_OVERRIDES:
            cues[table_id] = CUE_OVERRIDES[table_id]
            continue
        profiles = by_table.get(table_id, [])
        source = str(profiles[0].get("intent_name") or "") if profiles else ""
        if not source:
            source = str(dataset.get("description") or dataset.get("dataset_name") or "")
        cues[table_id] = clean_cue(source)
    return cues


def field_label(item: dict[str, str]) -> str:
    """只使用当前元数据给业务用户展示的字段名称。"""
    return str(item.get("verbose_name") or item.get("field_name") or "").strip()


def generated_prompt(
    cue: str,
    dimensions: list[dict[str, str]],
    metrics: list[dict[str, str]],
    has_date: bool,
) -> str:
    """生成不含字段、维度、指标、表名和 table_id 的小白式问句。"""
    parts = [f"我想看看{cue}"]
    dimension_labels = list(dict.fromkeys(field_label(item) for item in dimensions))
    metric_labels = list(dict.fromkeys(field_label(item) for item in metrics))
    if dimension_labels:
        parts.append(f"按{'、'.join(dimension_labels)}分别看")
    if metric_labels:
        parts.append(f"我主要想知道{'、'.join(metric_labels)}")
    if has_date:
        parts.append(f"时间就看{DATE_TEXT}")
    parts.append("先给我5条就行")
    return "，".join(parts)


def generated_cases(
    datasets: list[dict[str, str]],
    fields_by_table: dict[int, list[dict[str, str]]],
    cues: dict[int, str],
    field_ratio: float,
) -> list[CaseSpec]:
    """为每个数据集生成达到目标字段覆盖率的自然语言批次。"""
    cases: list[CaseSpec] = []
    for dataset in datasets:
        table_id = int(dataset["table_id"])
        fields = unique_fields(fields_by_table.get(table_id, []))
        targets = stable_targets(fields, table_id, field_ratio)
        dimensions = [item for item in targets if item.get("field_type") == "dimension"]
        metrics = [item for item in targets if item.get("field_type") == "metric"]
        dimension_batches = chunks(dimensions, 5)
        metric_batches = chunks(metrics, 7)
        if not dimension_batches and not metric_batches:
            dimension_batches = [[]]
        label_counts = Counter(field_label(item) for item in fields)
        dataset_name = str(
            dataset.get("description") or dataset.get("dataset_name") or table_id
        )
        for index, pair in enumerate(
            zip_longest(dimension_batches, metric_batches, fillvalue=[]), 1
        ):
            dimension_batch, metric_batch = pair
            batch = [*dimension_batch, *metric_batch]
            labels = tuple(field_label(item) for item in batch)
            duplicate_labels = sorted(
                {label for label in labels if label and label_counts[label] > 1}
            )
            cases.append(
                CaseSpec(
                    case_id=f"table-{table_id}-field-{index:03d}",
                    source="field_coverage",
                    target_table_id=table_id,
                    target_dataset_name=dataset_name,
                    prompt=generated_prompt(
                        cues[table_id],
                        dimension_batch,
                        metric_batch,
                        any(item.get("field_name") == "date_id" for item in fields),
                    ),
                    expected_table_ids=(table_id,),
                    target_fields=tuple(str(item["field_name"]) for item in batch),
                    target_labels=labels,
                    allow_clarify=bool(duplicate_labels),
                    require_clarify=bool(duplicate_labels),
                    clarify_reason=(
                        "同一数据集中中文展示名对应多个物理字段："
                        + "、".join(duplicate_labels)
                        if duplicate_labels
                        else ""
                    ),
                    limit=5,
                )
            )
    return cases


def core_cases() -> list[CaseSpec]:
    """补充业务小白最常见的模糊、分组、筛选和比较表达。"""
    rows = [
        ("查询下8月各部门的销售情况", (1,), ("dept_name", "orders", "order_qty", "price"), False, False, ""),
        ("这个月销售怎么样", (1, 3), ("orders", "order_qty", "price"), False, False, "宽泛销售经营问法应补齐标准指标"),
        ("最近一周广告效果怎么样", (15, 20, 27, 28, 29, 30, 31), (), True, True, "未指定广告类型和效果指标"),
        ("库存现在够不够", (18, 39, 40, 69), (), True, True, "未说明库存对象和判断口径"),
        ("上个月退款严重吗", (32,), (), True, True, "未说明退款率、退款量或退款金额"),
        ("亚马逊流量怎么样", (19, 21, 41, 42), (), True, True, "目录、搜索词、设备和ASIN流量口径不唯一"),
        ("项目二部8月销售情况", (1,), ("orders", "order_qty", "price"), False, False, ""),
        ("按销售人员看8月销售情况", (1,), ("team_username", "orders", "order_qty", "price"), False, False, ""),
        ("8月部门是宁波的销售情况", (1,), ("orders", "order_qty", "price"), False, False, ""),
        ("不限部门，按部门看8月销量", (1,), ("dept_name", "order_qty"), False, False, ""),
        ("8月各渠道销售额前5名", (1,), ("channel_name", "price"), False, False, ""),
        ("本月和上月销售额对比", (1, 2, 3), ("price",), False, False, ""),
        ("今年8月比去年8月销售额", (1, 2, 3), ("price",), False, False, ""),
        ("不要VC，只看亚马逊SC的广告花费", (15,), ("advertising_fee",), True, True, "未说明时间范围，需要确认默认近30天"),
        ("随便看看销售数据", (1, 2, 3), (), True, True, "未给时间、粒度和具体业务指标"),
        ("魔法部8月销售额", (1,), ("price",), True, True, "未知部门必须澄清，不能猜测授权值"),
        ("各部门销量怎么样", (1, 2, 3), ("dept_name", "order_qty"), True, True, "未说明时间范围，需要确认默认近30天"),
        ("8月各部门怎么样", (1, 2, 3), ("dept_name",), True, True, "没有说明要看的业务指标"),
        ("帮我看看数据", tuple(), (), True, True, "没有业务域、时间、粒度或指标"),
        ("最近30天SP关键词哪些词花钱多但没出单", (53,), (), False, False, ""),
    ]
    return [
        CaseSpec(
            case_id=f"core-{index:02d}",
            source="novice_core",
            target_table_id=expected[0] if expected else 0,
            target_dataset_name="跨域/待澄清" if len(expected) != 1 else "核心自然语言场景",
            prompt=prompt,
            expected_table_ids=expected,
            target_fields=fields,
            allow_clarify=allow,
            require_clarify=require,
            clarify_reason=reason,
            limit=5 if "前5名" in prompt else None,
        )
        for index, (prompt, expected, fields, allow, require, reason) in enumerate(rows, 1)
    ]


def parse_json(stdout: str) -> dict[str, Any] | None:
    """从 CLI stdout 中解析最后一个 JSON 对象。"""
    text = stdout.strip()
    if not text:
        return None
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def command_error(process: dict[str, Any], payload: dict[str, Any] | None) -> tuple[str, str]:
    """提取 query flow 的稳定错误码和原始错误摘要。"""
    if process.get("timed_out"):
        return "COMMAND_TIMEOUT", f"命令超过 {process.get('duration_seconds')} 秒未返回"
    if not payload:
        return "INVALID_JSON", str(process.get("stderr") or "没有可解析 JSON")[:1000]
    nested = nested_result_failure(payload)
    if nested:
        error = nested.get("error") if isinstance(nested.get("error"), dict) else {}
        details = error.get("details") if isinstance(error.get("details"), dict) else {}
        children = details.get("errors") if isinstance(details.get("errors"), list) else []
        child_codes = [
            str(item.get("code"))
            for item in children
            if isinstance(item, dict) and item.get("code")
        ]
        child_messages = [
            " / ".join(
                str(value)
                for value in (item.get("message"), item.get("field"))
                if value
            )
            for item in children
            if isinstance(item, dict)
        ]
        code = "/".join(
            [str(error.get("code") or "NESTED_QUERY_FAILED"), *child_codes]
        )
        message = "；".join(
            [str(error.get("message") or "嵌套查询执行失败"), *child_messages]
        )
        return code, message[:1000]
    error = payload.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or "QUERY_FLOW_ERROR"), str(
            error.get("message") or error
        )[:1000]
    return "QUERY_FLOW_FAILED", str(error or process.get("stderr") or "未知错误")[:1000]


def run_process(command: list[str], timeout: int) -> dict[str, Any]:
    """执行命令并保留真实退出码，禁止由管道掩盖失败。"""
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return {
            "exit_code": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
            "timed_out": False,
            "duration_seconds": round(time.monotonic() - started, 3),
        }
    except subprocess.TimeoutExpired as error:
        return {
            "exit_code": 124,
            "stdout": error.stdout if isinstance(error.stdout, str) else "",
            "stderr": error.stderr if isinstance(error.stderr, str) else "",
            "timed_out": True,
            "duration_seconds": round(time.monotonic() - started, 3),
        }


def feedback_uuid(payload: dict[str, Any] | None) -> str | None:
    """递归提取反馈提交结果中的 UUID。"""
    pending: list[Any] = [payload] if payload else []
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if key == "feedback_uuid" and value:
                    return str(value)
                pending.append(value)
        elif isinstance(item, list):
            pending.extend(item)
    return None


class FeedbackReporter:
    """按 feedback_guard 去重提交矩阵中的 query flow 失败。"""

    def __init__(self, output: Path, opscli: str) -> None:
        self.directory = output / "feedback"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.opscli = opscli
        self.lock = threading.Lock()

    def submit(
        self,
        spec: CaseSpec,
        process: dict[str, Any],
        payload: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """即时提交或复用失败反馈；反馈通道失败时按规范 fail-open。"""
        code, message = command_error(process, payload)
        normalized = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27,}", "<uuid>", message.lower())
        group = hashlib.sha256(f"{code}:{normalized}".encode()).hexdigest()[:16]
        with self.lock:
            event_path = self.directory / f"{spec.case_id}-event.json"
            event = {
                "outcome": "failure",
                "source": "cli",
                "tool": "opscli query flow",
                "command_name": "opscli query flow",
                "call_params": {"request": spec.prompt, "result_dir": f"results/{spec.case_id}"},
                "error_code": code,
                "error_message": message,
                "needs_owner_action": True,
                "session_id": SESSION_ID,
                "feedback_group_key": f"{SESSION_ID}:query-flow:{group}",
            }
            event_path.write_text(json.dumps(event, ensure_ascii=False, indent=2), encoding="utf-8")
            guard = run_process(
                [
                    str(ROOT / ".venv/bin/python"),
                    str(FEEDBACK_ROOT / "scripts/feedback_guard.py"),
                    "decide",
                    "--event-file",
                    str(event_path),
                ],
                20,
            )
            decision = parse_json(guard["stdout"]) or {}
            if decision.get("agent_action") == "reuse_existing_feedback_uuid":
                return {"feedback_uuid": decision.get("feedback_uuid"), "decision": decision}
            if not decision.get("submit_remote"):
                return {"feedback_uuid": None, "decision": decision}
            feedback_path = self.directory / f"{spec.case_id}-feedback.json"
            feedback = {
                "source": "cli",
                "feedback_type": "bug",
                "severity": "medium",
                "title": f"业务小白自然语言矩阵 query flow 失败：{code}",
                "content": "正式一体化取数入口执行失败，已保留自然语言原文、错误码和结果目录；矩阵继续执行其他用例。",
                "payload": {"expected": "规划或合理澄清", "actual": f"{code}: {message}"},
                "skill_name": "ops-dataset-query",
                "skill_version": SKILL_VERSION,
                "command_name": "opscli query flow",
                "context": {"cwd": str(ROOT), "agent": "Codex", "workflow": SESSION_ID},
                "execution_summary": {
                    "summary": "业务小白自然语言矩阵调用 query flow 失败，自动提交结构化反馈。",
                    "failed_calls": [
                        {
                            "tool": "opscli query flow",
                            "call_params": {"request": spec.prompt, "result_dir": f"results/{spec.case_id}"},
                            "error_message": f"{code}: {message}",
                            "reason": "推测：规划、元数据或远端执行链路未能完成，需结合原始响应定位。",
                            "fix_suggestion": "保留结构化子错误、query_id 和失败阶段；相同自然语言用例纳入回归。",
                        }
                    ],
                    "successful_calls": [],
                    "final_resolution": "反馈后原样重试一次；仍失败则记录为执行失败并继续矩阵。",
                },
                "attachments": [str(event_path.relative_to(ROOT))],
            }
            feedback_path.write_text(
                json.dumps(feedback, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            submitted = run_process(
                [self.opscli, "feedback", "submit", "--file", str(feedback_path), "--pretty"],
                30,
            )
            submitted_payload = parse_json(submitted["stdout"])
            uuid = feedback_uuid(submitted_payload)
            if uuid:
                run_process(
                    [
                        str(ROOT / ".venv/bin/python"),
                        str(FEEDBACK_ROOT / "scripts/feedback_guard.py"),
                        "record",
                        "--event-file",
                        str(event_path),
                        "--feedback-uuid",
                        uuid,
                    ],
                    20,
                )
            return {
                "feedback_uuid": uuid,
                "decision": decision,
                "submit_exit_code": submitted["exit_code"],
                "submit_error": submitted["stderr"][:500],
            }


def recursively_find_key(value: Any, key: str) -> list[Any]:
    """递归收集合同中的指定键，用于审计降级和恢复证据。"""
    found: list[Any] = []
    if isinstance(value, dict):
        for item_key, item_value in value.items():
            if item_key == key:
                found.append(item_value)
            found.extend(recursively_find_key(item_value, key))
    elif isinstance(value, list):
        for item in value:
            found.extend(recursively_find_key(item, key))
    return found


def nested_result_failure(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """提取顶层成功信封中的嵌套查询失败，避免把业务失败误判为成功。"""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    return next(
        (
            item
            for item in recursively_find_key(data, "result")
            if isinstance(item, dict) and item.get("success") is False
        ),
        None,
    )


def degradation_evidence(data: dict[str, Any], retry_count: int) -> dict[str, Any]:
    """只依据真实合同键记录降级，不把澄清或零行误标为降级。"""
    levels = [str(item) for item in recursively_find_key(data, "fallback_level") if item]
    recovery = [str(item) for item in recursively_find_key(data, "recovery_command") if item]
    order_fallbacks = recursively_find_key(data, "order_fallback")
    disclosures = json.dumps(data.get("model_view") or {}, ensure_ascii=False)
    cache_fallback = "缓存" in disclosures and "降级" in disclosures
    actual = []
    if retry_count:
        actual.append("原样重试")
    if order_fallbacks:
        actual.append("排序本地兜底")
    if cache_fallback:
        actual.append("权限枚举缓存兜底")
    return {
        "actual": sorted(set(actual)),
        "fallback_available": sorted(set(levels)),
        "recovery_offered": sorted(set(recovery)),
        "degraded": bool(actual),
        "auto_complete_applied": any(
            bool(item) for item in recursively_find_key(data, "auto_complete_applied")
        ),
    }


def result_success(data: dict[str, Any]) -> tuple[bool, int, int | None, str | None]:
    """兼容单币种和多币种合同提取执行成功、行数与币种。"""
    results = recursively_find_key(data, "result")
    query_results = [item for item in results if isinstance(item, dict) and "success" in item]
    if not query_results:
        return False, 0, None, None
    success = all(item.get("success") is not False for item in query_results)
    disclosures = data.get("result_disclosures") or {}
    rows = int(disclosures.get("row_count_returned") or 0)
    total = disclosures.get("total_count")
    currency = disclosures.get("currency")
    if data.get("multi_currency"):
        child_disclosures = recursively_find_key(data.get("currency_results"), "result_disclosures")
        rows = sum(int(item.get("row_count_returned") or 0) for item in child_disclosures if isinstance(item, dict))
        currencies = sorted({str(item.get("currency")) for item in child_disclosures if isinstance(item, dict) and item.get("currency")})
        currency = ",".join(currencies) or None
        total = None
    return success, rows, total, str(currency) if currency else None


def evaluate(
    spec: CaseSpec,
    process: dict[str, Any],
    payload: dict[str, Any] | None,
    retry_count: int,
    feedback: dict[str, Any] | None,
) -> dict[str, Any]:
    """区分自动成功、合理澄清、规划错误、阻断和执行失败。"""
    command_failed = (
        process["exit_code"] != 0
        or process["timed_out"]
        or not payload
        or payload.get("success") is False
        or nested_result_failure(payload) is not None
    )
    if command_failed:
        code, message = command_error(process, payload)
        return {
            "outcome": "invalid_response" if code == "INVALID_JSON" else "execution_failed",
            "status": "command_failed",
            "error_code": code,
            "error_message": message,
            "route_correct": False,
            "actual_table_id": None,
            "actual_dataset_name": "",
            "actual_fields": [],
            "passed_fields": [],
            "missing_fields": list(spec.target_fields),
            "row_count": 0,
            "total_count": None,
            "currency": None,
            "clarification_messages": [],
            "degradation": {"actual": ["原样重试"] if retry_count else [], "fallback_available": [], "recovery_offered": [], "degraded": bool(retry_count), "auto_complete_applied": False},
            "feedback": feedback,
        }
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    status = str(data.get("status") or "unknown")
    execution = data.get("execution_ref") if isinstance(data.get("execution_ref"), dict) else {}
    model = data.get("model_view") if isinstance(data.get("model_view"), dict) else {}
    actual_table = execution.get("table_id")
    try:
        actual_table_int = int(actual_table) if actual_table not in (None, "") else None
    except (TypeError, ValueError):
        actual_table_int = None
    actual_fields = [
        str(item.get("field_name"))
        for group in (execution.get("dimensions") or [], execution.get("metrics") or [])
        for item in group
        if isinstance(item, dict) and item.get("field_name")
    ]
    route_correct = not spec.expected_table_ids or actual_table_int in spec.expected_table_ids
    passed_fields = [name for name in spec.target_fields if name in actual_fields]
    missing_fields = [name for name in spec.target_fields if name not in actual_fields]
    clarification = [str(item) for item in model.get("clarification_messages_zh") or []]
    degradation = degradation_evidence(data, retry_count)
    executed, rows, total, currency = result_success(data)
    if status == "clarify_required":
        outcome = "reasonable_clarification" if spec.allow_clarify or spec.require_clarify else "erroneous_clarification"
    elif status == "blocked":
        outcome = "blocked"
    elif status != "planned":
        outcome = "field_mapping_failed"
    elif spec.require_clarify:
        outcome = "missing_required_clarification"
    elif not route_correct:
        outcome = "wrong_dataset"
    elif missing_fields and spec.allow_clarify:
        outcome = "silent_field_ambiguity"
    elif missing_fields:
        outcome = "field_mapping_failed"
    elif not executed:
        outcome = "execution_failed"
    else:
        outcome = "success"
    return {
        "outcome": outcome,
        "status": status,
        "error_code": "",
        "error_message": "",
        "route_correct": route_correct,
        "actual_table_id": actual_table_int,
        "actual_dataset_name": str(model.get("dataset_name_zh") or ""),
        "actual_fields": actual_fields,
        "passed_fields": passed_fields,
        "missing_fields": missing_fields,
        "row_count": rows,
        "total_count": total,
        "currency": currency,
        "clarification_messages": clarification,
        "degradation": degradation,
        "feedback": feedback,
    }


def execute_case(
    spec: CaseSpec,
    output: Path,
    opscli: str,
    timeout: int,
    force: bool,
    reporter: FeedbackReporter,
) -> dict[str, Any]:
    """通过正式 flow 入口执行用例，失败即时反馈后原样重试一次。"""
    raw_path = output / "raw" / f"{spec.case_id}.json"
    if raw_path.exists() and not force:
        previous = json.loads(raw_path.read_text(encoding="utf-8"))
        previous_spec = previous.get("spec", {})
        if (
            previous_spec.get("prompt") == spec.prompt
            and previous_spec.get("limit") == spec.limit
            and previous_spec.get("require_clarify") == spec.require_clarify
            and nested_result_failure(previous.get("payload")) is None
            and not any(
                item.get("exit_code") == 130 for item in previous.get("attempts", [])
            )
        ):
            return previous
    result_dir = output / "results" / spec.case_id
    command = [opscli, "query", "flow", spec.prompt]
    if spec.limit is not None:
        command.extend(["--limit", str(spec.limit)])
    command.extend(["--result-dir", str(result_dir)])
    attempts = []
    feedback_record: dict[str, Any] | None = None
    payload: dict[str, Any] | None = None
    process: dict[str, Any] = {}
    for attempt in range(2):
        process = run_process(command, timeout)
        payload = parse_json(process["stdout"])
        failed = (
            process["exit_code"] != 0
            or process["timed_out"]
            or not payload
            or payload.get("success") is False
            or nested_result_failure(payload) is not None
        )
        attempts.append({**process, "stdout": process["stdout"][:20000], "stderr": process["stderr"][:4000]})
        if not failed:
            break
        if process["exit_code"] == 130:
            # Ctrl-C 属于主动取消，不按 opscli 产品失败提交反馈；断点恢复会重跑。
            feedback_record = {"cancelled": True}
            break
        # 项目铁律要求失败后立即反馈，不能等第二次尝试结束再批量提交。
        feedback_record = reporter.submit(spec, process, payload)
    evaluation = evaluate(spec, process, payload, len(attempts) - 1, feedback_record)
    record = {
        "harness_version": HARNESS_VERSION,
        "spec": asdict(spec),
        "attempt_count": len(attempts),
        "duration_seconds": round(sum(item["duration_seconds"] for item in attempts), 3),
        "attempts": attempts,
        "payload": payload,
        "evaluation": evaluation,
    }
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def pct(value: float) -> str:
    """格式化百分比。"""
    return f"{value * 100:.2f}%"


def slug(value: str) -> str:
    """生成报告文件名中的安全片段。"""
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "-", value).strip("-")[:70] or "dataset"


def md(value: Any) -> str:
    """转义 Markdown 表格单元格。"""
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")


def recommendation(outcome: str) -> str:
    """把失败分类映射为可执行优化建议。"""
    return {
        "wrong_dataset": "增强意图目录的互斥词和业务场景覆盖；同类候选分差不足时应澄清，不能静默选错表。",
        "field_mapping_failed": "补齐中文展示名、常用同义词与规范字段映射，并在规划合同中逐项披露未解析字段。",
        "silent_field_ambiguity": "一个中文名对应多个物理字段时必须给出业务限定选项，禁止静默选择或吞掉其中一项。",
        "missing_required_clarification": "对未知授权值、同名多字段或完全缺少业务口径的问句必须先澄清，禁止静默选表执行。",
        "erroneous_clarification": "将已足够明确的业务说法加入确定性语义规则，减少重复询问数据集、分组或标准指标。",
        "blocked": "补强元数据刷新、recovery_command 与 L1/L2 候选目录，确保阻断原因和恢复动作可执行。",
        "execution_failed": "保留远端错误码、失败阶段和 query_id；同根因失败去重反馈，并增加最小回归用例。",
        "invalid_response": "保证 CLI stdout 始终为单一 JSON 信封，日志写 stderr，且批量执行器直接检查真实退出码。",
    }.get(outcome, "保留原始合同和最小复现，针对该路径补充回归测试。")


def failure_detail(record: dict[str, Any]) -> str:
    """把单条失败的错表、澄清或字段证据整理为可读摘要。"""
    spec = record["spec"]
    evaluation = record["evaluation"]
    outcome = evaluation["outcome"]
    if outcome == "wrong_dataset":
        expected = "、".join(str(item) for item in spec.get("expected_table_ids") or [])
        return (
            f"期望数据集 ID {expected or '未限定'}，实际选择 "
            f"{evaluation.get('actual_table_id')} {evaluation.get('actual_dataset_name') or ''}"
        ).strip()
    if evaluation.get("clarification_messages"):
        return "；".join(str(item) for item in evaluation["clarification_messages"])
    if evaluation.get("missing_fields"):
        return "未解析字段：" + "、".join(str(item) for item in evaluation["missing_fields"])
    if evaluation.get("error_code") or evaluation.get("error_message"):
        return f"{evaluation.get('error_code') or 'UNKNOWN'}：{evaluation.get('error_message') or ''}"
    if outcome == "missing_required_clarification":
        return str(spec.get("clarify_reason") or "本应澄清但规划器直接执行")
    return "没有更具体的失败证据，需结合原始轨迹复现。"


def clarification_clusters(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按原始澄清文案聚类错误澄清，保留可复现样例。"""
    messages: Counter[str] = Counter()
    samples: dict[str, list[str]] = defaultdict(list)
    for record in records:
        if record["evaluation"]["outcome"] != "erroneous_clarification":
            continue
        for message in record["evaluation"].get("clarification_messages") or ["未返回澄清文案"]:
            text = str(message)
            messages[text] += 1
            if len(samples[text]) < 3:
                samples[text].append(record["spec"]["case_id"])
    return [
        {"message": message, "count": count, "sample_cases": samples[message]}
        for message, count in messages.most_common()
    ]


def wrong_dataset_paths(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """统计期望数据集到实际错选数据集的主要路径。"""
    paths: Counter[tuple[int, str, int | None, str]] = Counter()
    for record in records:
        evaluation = record["evaluation"]
        if evaluation["outcome"] != "wrong_dataset":
            continue
        spec = record["spec"]
        key = (
            int(spec["target_table_id"]),
            str(spec["target_dataset_name"]),
            evaluation.get("actual_table_id"),
            str(evaluation.get("actual_dataset_name") or ""),
        )
        paths[key] += 1
    return [
        {
            "expected_table_id": key[0],
            "expected_dataset": key[1],
            "actual_table_id": key[2],
            "actual_dataset": key[3],
            "count": count,
        }
        for key, count in paths.most_common()
    ]


def prioritized_recommendations() -> list[dict[str, str]]:
    """按影响面和误导风险给出规划器优化顺序。"""
    return [
        {
            "priority": "P0",
            "title": "阻止默认综合表抢占专用业务表",
            "action": "选表先应用强业务域证据和互斥词；专用表与即时综合表分差不足时澄清，不得静默默认。",
            "evidence": "61 条错表中，多条路径集中流向即时综合数据集。",
        },
        {
            "priority": "P0",
            "title": "修复日期能力判定与错误澄清",
            "action": "按数据集真实日期字段和快照语义判断时间能力；字段批次未点名日期时不得因选表阶段缺少日期词而拒绝。",
            "evidence": "36 次错误澄清声称数据集没有日期字段。",
        },
        {
            "priority": "P0",
            "title": "分离分组、筛选值与宽泛经营指标",
            "action": "持续采用槽位语义：各部门表示分组，具体部门才枚举；销售情况表示销售额、销量、订单数，明确销售人员时才选择人员维度。",
            "evidence": "真实原句已修复并通过回归；矩阵仍存在业务词被误当组件值的相邻问题。",
        },
        {
            "priority": "P1",
            "title": "让同名字段澄清提供可选业务口径",
            "action": "展示中文限定、公式/明细口径和来源模块，禁止只提示存在多个物理字段。",
            "evidence": "6 次错误澄清只报告同名字段，业务用户无法做出选择。",
        },
        {
            "priority": "P1",
            "title": "抑制短业务词触发组件枚举",
            "action": "OR、线下、欧洲等短词只有在字段标签或强筛选关系词附近才进入大组/小组枚举。",
            "evidence": "线下、OR、欧洲等词产生了重复的错误组件澄清。",
        },
        {
            "priority": "P2",
            "title": "建立小白问法持续回归门禁",
            "action": "保留本矩阵的口语用例、错表路径和澄清聚类，版本发布前比较字段成功率和可接受处理率。",
            "evidence": "技术提示词字段成功率 92.37%，小白问法仅 45.49%。",
        },
    ]


def summarize(
    datasets: list[dict[str, str]],
    fields_by_table: dict[int, list[dict[str, str]]],
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    """计算数据集、字段、用例、澄清和降级的独立统计口径。"""
    specs = [record["spec"] for record in records]
    evaluations = [record["evaluation"] for record in records]
    generated = [record for record in records if record["spec"]["source"] == "field_coverage"]
    tested_tables = {int(record["spec"]["target_table_id"]) for record in generated}
    all_fields = {
        int(dataset["table_id"]): unique_fields(fields_by_table.get(int(dataset["table_id"]), []))
        for dataset in datasets
    }
    requested_by_table: dict[int, set[str]] = defaultdict(set)
    passed_by_table: dict[int, set[str]] = defaultdict(set)
    for record in generated:
        table_id = int(record["spec"]["target_table_id"])
        requested_by_table[table_id].update(record["spec"]["target_fields"])
        passed_by_table[table_id].update(record["evaluation"]["passed_fields"])
    unique_count = sum(len(all_fields[table]) for table in tested_tables)
    requested_count = sum(len(requested_by_table[table]) for table in tested_tables)
    passed_count = sum(len(passed_by_table[table]) for table in tested_tables)
    outcomes = Counter(item["outcome"] for item in evaluations)
    total_cases = len(records)
    acceptable = sum(outcomes[name] for name in ACCEPTABLE_OUTCOMES)
    failures = sum(outcomes[name] for name in FAILURE_OUTCOMES)
    feedback_uuids = sorted(
        {
            str(uuid)
            for record in records
            for uuid in recursively_find_key(record.get("evaluation", {}).get("feedback"), "feedback_uuid")
            if uuid
        }
    )
    field_success_rate = passed_count / requested_count if requested_count else 1.0
    automatic_success_rate = outcomes["success"] / total_cases if total_cases else 0.0
    return {
        "generated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "skill_name": "ops-dataset-query",
        "skill_version": SKILL_VERSION,
        "method": {
            "entry": "opscli query flow <自然语言> --result-dir <独立目录>",
            "persona": "业务小白；不注入 table_id、dataset_alias、物理 field_name 或手拼 payload，只使用当前界面展示名；ASIN/UPC/SPU 等展示名与物理名同字时保留业务原词",
            "dataset_target": 0.8,
            "field_target": 0.8,
            "reasonable_clarification_is_failure": False,
        },
        "metrics": {
            "business_dataset_count": len(datasets),
            "tested_dataset_count": len(tested_tables),
            "dataset_coverage_rate": len(tested_tables) / len(datasets) if datasets else 0.0,
            "unique_field_count": unique_count,
            "requested_field_count": requested_count,
            "requested_field_coverage_rate": requested_count / unique_count if unique_count else 1.0,
            "resolved_field_count": passed_count,
            "field_resolution_success_rate": field_success_rate,
            "field_resolution_failure_rate": (requested_count - passed_count) / requested_count if requested_count else 0.0,
            "case_count": total_cases,
            "automatic_success_count": outcomes["success"],
            "automatic_success_rate": automatic_success_rate,
            "reasonable_clarification_count": outcomes["reasonable_clarification"],
            "acceptable_handling_count": acceptable,
            "acceptable_handling_rate": acceptable / total_cases if total_cases else 0.0,
            "failure_count": failures,
            "failure_rate": failures / total_cases if total_cases else 0.0,
            "degraded_case_count": sum(bool(item["degradation"]["degraded"]) for item in evaluations),
            "degraded_case_rate": sum(bool(item["degradation"]["degraded"]) for item in evaluations) / total_cases if total_cases else 0.0,
            "retry_case_count": sum(record["attempt_count"] > 1 for record in records),
            "zero_row_success_count": sum(item["outcome"] == "success" and item["row_count"] == 0 for item in evaluations),
        },
        "outcomes": dict(outcomes),
        "baseline_comparison": {
            **TECHNICAL_BASELINE,
            "novice_field_success_rate": field_success_rate,
            "field_success_rate_delta": field_success_rate - TECHNICAL_BASELINE["field_success_rate"],
            "novice_automatic_success_rate": automatic_success_rate,
            "automatic_success_rate_delta": automatic_success_rate - TECHNICAL_BASELINE["query_case_success_rate"],
        },
        "clarification_clusters": clarification_clusters(records),
        "wrong_dataset_paths": wrong_dataset_paths(records),
        "prioritized_recommendations": prioritized_recommendations(),
        "feedback_uuids": feedback_uuids,
        "spec_count": len(specs),
    }


def dataset_reports(
    datasets: list[dict[str, str]],
    fields_by_table: dict[int, list[dict[str, str]]],
    records: list[dict[str, Any]],
    output: Path,
) -> list[dict[str, Any]]:
    """为每份业务数据集生成一份 Markdown 报告。"""
    by_table: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        table_id = int(record["spec"]["target_table_id"])
        if table_id:
            by_table[table_id].append(record)
    reports = []
    for dataset in datasets:
        table_id = int(dataset["table_id"])
        dataset_records = by_table.get(table_id, [])
        generated = [item for item in dataset_records if item["spec"]["source"] == "field_coverage"]
        all_fields = unique_fields(fields_by_table.get(table_id, []))
        requested = {name for item in generated for name in item["spec"]["target_fields"]}
        passed = {name for item in generated for name in item["evaluation"]["passed_fields"]}
        missing = sorted(requested - passed)
        outcomes = Counter(item["evaluation"]["outcome"] for item in dataset_records)
        name = str(dataset.get("description") or dataset.get("dataset_name") or table_id)
        path = output / "datasets" / f"{table_id}-{slug(name)}.md"
        lines = [
            f"# 业务小白自然语言取数测试：{name}",
            "",
            f"> Skill {SKILL_VERSION}｜生成时间：{datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds')}",
            "",
            "## 结论",
            "",
            f"- 字段请求覆盖：**{len(requested)} / {len(all_fields)}（{pct(len(requested) / len(all_fields) if all_fields else 1.0)}）**。",
            f"- 已正确规划字段：**{len(passed)} / {len(requested)}（{pct(len(passed) / len(requested) if requested else 1.0)}）**。",
            f"- 用例结果：{md(dict(outcomes))}。",
            f"- 实际降级用例：**{sum(bool(item['evaluation']['degradation']['degraded']) for item in dataset_records)}**。",
            "",
            "## 自然语言用例",
            "",
            "| 用例 | 小白问法 | 规划状态 | 结果 | 实际数据集 | 行数 | 降级/恢复 |",
            "| --- | --- | --- | --- | --- | ---: | --- |",
        ]
        for record in dataset_records:
            spec = record["spec"]
            evaluation = record["evaluation"]
            degradation = "、".join(evaluation["degradation"]["actual"])
            if evaluation["degradation"]["recovery_offered"]:
                degradation += ("；" if degradation else "") + "提供恢复命令"
            if evaluation["degradation"]["fallback_available"]:
                degradation += ("；" if degradation else "") + "合同提供" + "、".join(evaluation["degradation"]["fallback_available"])
            lines.append(
                f"| {md(spec['case_id'])} | {md(spec['prompt'])} | {md(evaluation['status'])} | {md(evaluation['outcome'])} | {md(evaluation['actual_dataset_name'])} | {evaluation['row_count']} | {md(degradation or '无')} |"
            )
        lines.extend(["", "## 未成功解析字段", ""])
        lines.append("、".join(f"`{name}`" for name in missing) if missing else "无。")
        lines.extend(["", "## 具体失败证据", ""])
        failed_records = [
            item
            for item in dataset_records
            if item["evaluation"]["outcome"] in FAILURE_OUTCOMES
        ]
        if failed_records:
            lines.extend(
                [
                    "| 用例 | 分类 | 具体原因 | 优化建议 |",
                    "| --- | --- | --- | --- |",
                ]
            )
            for record in failed_records:
                outcome = record["evaluation"]["outcome"]
                lines.append(
                    f"| {md(record['spec']['case_id'])} | {md(outcome)} | "
                    f"{md(failure_detail(record))} | {md(recommendation(outcome))} |"
                )
        else:
            lines.append("无不合理失败。")
        lines.extend(["", "## 失败分类建议", ""])
        failures = {name: count for name, count in outcomes.items() if name in FAILURE_OUTCOMES}
        if failures:
            for outcome, count in sorted(failures.items()):
                lines.append(f"- **{outcome}（{count}）**：{recommendation(outcome)}")
        else:
            lines.append("本数据集未发现不合理规划或执行失败；合理澄清单独统计。")
        lines.extend(["", "## 边界", "", "- 0 行代表接口执行成功但没有命中数据，不解释为业务值为零。", "- 合理澄清不算失败，但澄清前不计为字段解析成功。", "- 报告中的技术字段名仅用于测试审计，不会出现在发给规划器的自然语言请求中。"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        reports.append(
            {
                "table_id": table_id,
                "name": name,
                "report_file": str(path.relative_to(output)),
                "field_count": len(all_fields),
                "requested_count": len(requested),
                "passed_count": len(passed),
                "case_count": len(dataset_records),
                "outcomes": dict(outcomes),
            }
        )
    return reports


def markdown_summary(summary: dict[str, Any], reports: list[dict[str, Any]], output: Path) -> None:
    """生成便于代码审查的总览 Markdown。"""
    metrics = summary["metrics"]
    lines = [
        "# ops-dataset-query 业务小白自然语言矩阵总结",
        "",
        f"> Skill {summary['skill_version']}｜{summary['generated_at']}",
        "",
        "## 总体结果",
        "",
        f"- 数据集覆盖：**{metrics['tested_dataset_count']} / {metrics['business_dataset_count']}（{pct(metrics['dataset_coverage_rate'])}）**。",
        f"- 字段请求覆盖：**{metrics['requested_field_count']} / {metrics['unique_field_count']}（{pct(metrics['requested_field_coverage_rate'])}）**。",
        f"- 字段规划成功率：**{pct(metrics['field_resolution_success_rate'])}**；失败率：**{pct(metrics['field_resolution_failure_rate'])}**。",
        f"- 自动完成率：**{pct(metrics['automatic_success_rate'])}**；含合理澄清的可接受处理率：**{pct(metrics['acceptable_handling_rate'])}**。",
        f"- 不合理失败率：**{pct(metrics['failure_rate'])}**；实际降级率：**{pct(metrics['degraded_case_rate'])}**。",
        f"- 反馈 UUID：{md('、'.join(summary['feedback_uuids']) or '无')}。",
        "",
        "## 结果分类与建议",
        "",
    ]
    for outcome, count in sorted(summary["outcomes"].items()):
        suffix = f"：{recommendation(outcome)}" if outcome in FAILURE_OUTCOMES else ""
        lines.append(f"- **{outcome}（{count}）**{suffix}")
    baseline = summary["baseline_comparison"]
    lines.extend(
        [
            "",
            "## 与第一版技术提示词矩阵对比",
            "",
            "| 指标 | 第一版 | 业务小白版 | 变化 |",
            "| --- | ---: | ---: | ---: |",
            f"| 字段规划成功率 | {pct(baseline['field_success_rate'])} | {pct(baseline['novice_field_success_rate'])} | {baseline['field_success_rate_delta'] * 100:+.2f} 个百分点 |",
            f"| 查询自动成功率 | {pct(baseline['query_case_success_rate'])} | {pct(baseline['novice_automatic_success_rate'])} | {baseline['automatic_success_rate_delta'] * 100:+.2f} 个百分点 |",
            "",
            "结论：技术字段明确时后端取数总体稳定；业务小白问法的主要瓶颈已经转为自然语言选表、字段语义和澄清策略。",
            "",
            "## 错误澄清聚类",
            "",
            "| 次数 | 澄清文案 | 样例用例 |",
            "| ---: | --- | --- |",
        ]
    )
    for item in summary["clarification_clusters"]:
        lines.append(
            f"| {item['count']} | {md(item['message'])} | {md('、'.join(item['sample_cases']))} |"
        )
    lines.extend(
        [
            "",
            "## 主要错表路径",
            "",
            "| 次数 | 期望数据集 | 实际数据集 |",
            "| ---: | --- | --- |",
        ]
    )
    for item in summary["wrong_dataset_paths"][:15]:
        lines.append(
            f"| {item['count']} | {md(str(item['expected_table_id']) + ' ' + item['expected_dataset'])} | "
            f"{md(str(item['actual_table_id']) + ' ' + item['actual_dataset'])} |"
        )
    lines.extend(["", "## 优化优先级", ""])
    for item in summary["prioritized_recommendations"]:
        lines.append(
            f"- **{item['priority']}｜{item['title']}**：{item['action']} 证据：{item['evidence']}"
        )
    lines.extend(["", "## 数据集报告", ""])
    for item in reports:
        lines.append(f"- [{item['name']}]({item['report_file']})")
    (output / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def html_summary(
    summary: dict[str, Any], reports: list[dict[str, Any]], records: list[dict[str, Any]], output: Path
) -> Path:
    """生成单页 HTML 总报告。"""
    metrics = summary["metrics"]
    report_rows = []
    for item in reports:
        requested_rate = item["requested_count"] / item["field_count"] if item["field_count"] else 1.0
        success_rate = item["passed_count"] / item["requested_count"] if item["requested_count"] else 1.0
        failed = sum(item["outcomes"].get(name, 0) for name in FAILURE_OUTCOMES)
        report_rows.append(
            f"<tr data-state='{'failed' if failed else 'ok'}'><td>{item['table_id']}</td><td><a href='{html.escape(item['report_file'])}'>{html.escape(item['name'])}</a></td><td>{item['case_count']}</td><td>{item['requested_count']}/{item['field_count']} ({pct(requested_rate)})</td><td>{item['passed_count']} ({pct(success_rate)})</td><td>{failed}</td></tr>"
        )
    outcome_rows = "".join(
        f"<tr><td>{html.escape(name)}</td><td>{count}</td><td>{html.escape(recommendation(name) if name in FAILURE_OUTCOMES else '正常成功或合理澄清')}</td></tr>"
        for name, count in sorted(summary["outcomes"].items())
    )
    baseline = summary["baseline_comparison"]
    baseline_rows = (
        f"<tr><td>字段规划成功率</td><td>{pct(baseline['field_success_rate'])}</td>"
        f"<td>{pct(baseline['novice_field_success_rate'])}</td>"
        f"<td>{baseline['field_success_rate_delta'] * 100:+.2f} 个百分点</td></tr>"
        f"<tr><td>查询自动成功率</td><td>{pct(baseline['query_case_success_rate'])}</td>"
        f"<td>{pct(baseline['novice_automatic_success_rate'])}</td>"
        f"<td>{baseline['automatic_success_rate_delta'] * 100:+.2f} 个百分点</td></tr>"
    )
    clarification_rows = "".join(
        f"<tr><td>{item['count']}</td><td>{html.escape(item['message'])}</td>"
        f"<td>{html.escape('、'.join(item['sample_cases']))}</td></tr>"
        for item in summary["clarification_clusters"]
    )
    wrong_path_rows = "".join(
        f"<tr><td>{item['count']}</td><td>{item['expected_table_id']} {html.escape(item['expected_dataset'])}</td>"
        f"<td>{item['actual_table_id']} {html.escape(item['actual_dataset'])}</td></tr>"
        for item in summary["wrong_dataset_paths"][:15]
    )
    priority_rows = "".join(
        f"<tr><td><span class='tag priority'>{html.escape(item['priority'])}</span></td>"
        f"<td>{html.escape(item['title'])}</td><td>{html.escape(item['action'])}</td>"
        f"<td>{html.escape(item['evidence'])}</td></tr>"
        for item in summary["prioritized_recommendations"]
    )
    case_rows = []
    for record in records:
        spec = record["spec"]
        evaluation = record["evaluation"]
        evidence = "、".join(evaluation["degradation"]["actual"])
        if evaluation["degradation"]["recovery_offered"]:
            evidence += ("；" if evidence else "") + "提供恢复命令"
        if evaluation["degradation"]["fallback_available"]:
            evidence += ("；" if evidence else "") + "合同提供" + "、".join(evaluation["degradation"]["fallback_available"])
        case_rows.append(
            f"<tr data-outcome='{html.escape(evaluation['outcome'])}'><td>{html.escape(spec['case_id'])}</td><td>{html.escape(spec['prompt'])}</td><td>{html.escape(evaluation['status'])}</td><td><span class='tag {('ok' if evaluation['outcome'] in ACCEPTABLE_OUTCOMES else 'bad')}'>{html.escape(evaluation['outcome'])}</span></td><td>{html.escape(evaluation['actual_dataset_name'])}</td><td>{evaluation['row_count']}</td><td>{html.escape(evidence or '无')}</td></tr>"
        )
    document = f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ops-dataset-query 业务小白自然语言矩阵</title><style>
:root{{--ink:#182026;--muted:#66727a;--line:#d8dee2;--paper:#fff;--soft:#f3f5f6;--teal:#087f73;--green:#176b42;--red:#b42318;--amber:#9a5b00}}*{{box-sizing:border-box}}body{{margin:0;background:var(--soft);color:var(--ink);font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;letter-spacing:0}}header{{background:#182026;color:#fff;padding:28px 22px}}header div,main{{max-width:1380px;margin:auto}}h1{{margin:0 0 6px;font-size:27px;letter-spacing:0}}h2{{margin:0 0 14px;font-size:19px;letter-spacing:0}}.sub{{color:#c9d1d6}}main{{padding:22px}}.metrics{{display:grid;grid-template-columns:repeat(4,minmax(170px,1fr));gap:12px;margin-bottom:20px}}.metric,section{{background:var(--paper);border:1px solid var(--line);border-radius:6px}}.metric{{padding:14px;min-height:96px}}.metric .label,.detail{{color:var(--muted);font-size:12px}}.metric .value{{font-size:25px;font-weight:700;margin:7px 0 1px}}section{{padding:19px;margin-bottom:18px;border-top:3px solid var(--teal)}}.note{{border-left:3px solid var(--amber);background:#fff8e8;padding:10px 12px}}.wrap{{overflow:auto;border:1px solid var(--line)}}table{{width:100%;border-collapse:collapse;min-width:920px}}th,td{{padding:8px 10px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}}th{{background:#eef2f3;position:sticky;top:0}}a{{color:var(--teal);text-decoration:none}}.tag{{display:inline-block;padding:2px 6px;border-radius:4px;font-weight:600;white-space:nowrap}}.ok{{color:var(--green);background:#e7f4ec}}.bad{{color:var(--red);background:#fdecea}}.priority{{color:var(--amber);background:#fff2cc}}.toolbar{{display:flex;gap:8px;margin-bottom:11px;flex-wrap:wrap}}button{{border:1px solid var(--line);background:#fff;border-radius:4px;padding:7px 10px;cursor:pointer}}button.active{{border-color:var(--teal);color:var(--teal);font-weight:600}}code{{font-family:SFMono-Regular,Consolas,monospace;font-size:12px}}@media(max-width:860px){{.metrics{{grid-template-columns:repeat(2,minmax(140px,1fr))}}main{{padding:12px}}}}@media(max-width:520px){{.metrics{{grid-template-columns:1fr}}}}
</style></head><body><header><div><h1>ops-dataset-query 业务小白自然语言矩阵</h1><p class="sub">Skill {summary['skill_version']}｜{html.escape(summary['generated_at'])}</p></div></header><main>
<div class="metrics"><div class="metric"><div class="label">数据集覆盖</div><div class="value">{pct(metrics['dataset_coverage_rate'])}</div><div class="detail">{metrics['tested_dataset_count']} / {metrics['business_dataset_count']}</div></div><div class="metric"><div class="label">字段请求覆盖</div><div class="value">{pct(metrics['requested_field_coverage_rate'])}</div><div class="detail">{metrics['requested_field_count']} / {metrics['unique_field_count']}</div></div><div class="metric"><div class="label">字段规划成功率</div><div class="value">{pct(metrics['field_resolution_success_rate'])}</div><div class="detail">失败率 {pct(metrics['field_resolution_failure_rate'])}</div></div><div class="metric"><div class="label">可接受处理率</div><div class="value">{pct(metrics['acceptable_handling_rate'])}</div><div class="detail">自动成功 {pct(metrics['automatic_success_rate'])}</div></div></div>
<section><h2>审计口径</h2><p class="note">所有用例只走 <code>query flow</code>，提示词不含 table_id、dataset_alias、field_name 或手拼 payload。合理澄清不算失败，但澄清前不计字段解析成功。</p><p>不合理失败率：<strong>{pct(metrics['failure_rate'])}</strong>；实际降级率：<strong>{pct(metrics['degraded_case_rate'])}</strong>；重试用例：<strong>{metrics['retry_case_count']}</strong>；成功但 0 行：<strong>{metrics['zero_row_success_count']}</strong>。</p><p>反馈 UUID：<code>{html.escape('、'.join(summary['feedback_uuids']) or '无')}</code></p></section>
<section><h2>与第一版技术提示词矩阵对比</h2><p class="note">技术字段明确时取数稳定；业务小白问法的主要瓶颈转为自然语言选表、字段语义和澄清策略。</p><div class="wrap"><table><thead><tr><th>指标</th><th>第一版</th><th>业务小白版</th><th>变化</th></tr></thead><tbody>{baseline_rows}</tbody></table></div></section>
<section><h2>结果分类与优化建议</h2><div class="wrap"><table><thead><tr><th>分类</th><th>用例数</th><th>建议</th></tr></thead><tbody>{outcome_rows}</tbody></table></div></section>
<section><h2>错误澄清聚类</h2><div class="wrap"><table><thead><tr><th>次数</th><th>澄清文案</th><th>样例用例</th></tr></thead><tbody>{clarification_rows}</tbody></table></div></section>
<section><h2>主要错表路径</h2><div class="wrap"><table><thead><tr><th>次数</th><th>期望数据集</th><th>实际数据集</th></tr></thead><tbody>{wrong_path_rows}</tbody></table></div></section>
<section><h2>优化优先级</h2><div class="wrap"><table><thead><tr><th>优先级</th><th>主题</th><th>建议动作</th><th>证据</th></tr></thead><tbody>{priority_rows}</tbody></table></div></section>
<section><h2>数据集报告</h2><div class="wrap"><table><thead><tr><th>ID</th><th>数据集</th><th>用例</th><th>字段请求覆盖</th><th>字段规划成功</th><th>失败用例</th></tr></thead><tbody>{''.join(report_rows)}</tbody></table></div></section>
<section><h2>全部自然语言轨迹</h2><div class="toolbar"><button class="active" data-filter="all">全部</button><button data-filter="acceptable">正常/合理澄清</button><button data-filter="failed">失败</button></div><div class="wrap"><table id="cases"><thead><tr><th>用例</th><th>自然语言原文</th><th>状态</th><th>分类</th><th>实际数据集</th><th>行数</th><th>降级/恢复</th></tr></thead><tbody>{''.join(case_rows)}</tbody></table></div></section>
</main><script>const accepted=new Set(['success','reasonable_clarification']);const buttons=[...document.querySelectorAll('[data-filter]')],rows=[...document.querySelectorAll('#cases tbody tr')];buttons.forEach(button=>button.addEventListener('click',()=>{{buttons.forEach(item=>item.classList.remove('active'));button.classList.add('active');const filter=button.dataset.filter;rows.forEach(row=>{{const ok=accepted.has(row.dataset.outcome);row.hidden=filter==='acceptable'&&!ok||filter==='failed'&&ok;}});}}));</script></body></html>'''
    path = output / "summary.html"
    path.write_text(document, encoding="utf-8")
    return path


def load_case_results(path: Path) -> list[dict[str, Any]]:
    """读取已有精简轨迹，供只重生成报告模式复用。"""
    if not path.exists():
        raise SystemExit(f"report-only 找不到现有结果：{path}")
    records = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise SystemExit(f"case-results.jsonl 第 {line_number} 行不是有效 JSON：{error}") from error
        if not isinstance(record, dict) or not isinstance(record.get("spec"), dict):
            raise SystemExit(f"case-results.jsonl 第 {line_number} 行缺少 spec")
        if not isinstance(record.get("evaluation"), dict):
            raise SystemExit(f"case-results.jsonl 第 {line_number} 行缺少 evaluation")
        records.append(record)
    if not records:
        raise SystemExit("report-only 没有可复用的用例结果")
    return records


def write_reports(
    selected: list[dict[str, str]],
    fields_by_table: dict[int, list[dict[str, str]]],
    records: list[dict[str, Any]],
    output: Path,
) -> Path:
    """统一生成 JSON、Markdown、逐数据集报告和单页 HTML。"""
    summary = summarize(selected, fields_by_table, records)
    reports = dataset_reports(selected, fields_by_table, records, output)
    summary["datasets"] = reports
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    markdown_summary(summary, reports, output)
    return html_summary(summary, reports, records, output)


def main() -> int:
    """构建、执行并汇总业务小白自然语言矩阵。"""
    args = arguments()
    if not 0 < args.dataset_ratio <= 1 or not 0 < args.field_ratio <= 1:
        raise SystemExit("dataset-ratio 和 field-ratio 必须在 (0, 1] 范围内")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    datasets = [item for item in read_csv("datasets.csv") if item.get("dataset_category") != "query_component"]
    count = max(1, math.ceil(len(datasets) * args.dataset_ratio))
    selected = sorted(datasets, key=lambda item: int(item["table_id"]))[:count]
    fields = read_csv("dataset_fields.csv")
    fields_by_table: dict[int, list[dict[str, str]]] = defaultdict(list)
    for item in fields:
        fields_by_table[int(item["table_id"])].append(item)
    cases = [
        *core_cases(),
        *generated_cases(selected, fields_by_table, dataset_cues(selected, read_catalog()), args.field_ratio),
    ]
    if args.max_cases is not None:
        cases = cases[: args.max_cases]
    if args.report_only:
        records = load_case_results(output / "case-results.jsonl")
        html_path = write_reports(selected, fields_by_table, records, output)
        print(
            json.dumps(
                {
                    "phase": "report_complete",
                    "case_count": len(records),
                    "summary_html": str(html_path),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 0
    manifest = {
        "generated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "skill_version": SKILL_VERSION,
        "business_dataset_count": len(datasets),
        "selected_dataset_count": len(selected),
        "case_count": len(cases),
        "cases": [asdict(item) for item in cases],
    }
    (output / "case-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    requested = {
        (item.target_table_id, field)
        for item in cases
        if item.source == "field_coverage"
        for field in item.target_fields
    }
    denominator = sum(len(unique_fields(fields_by_table.get(int(item["table_id"]), []))) for item in selected)
    print(
        json.dumps(
            {
                "phase": "manifest",
                "datasets": len(selected),
                "cases": len(cases),
                "requested_fields": len(requested),
                "field_denominator": denominator,
                "requested_field_coverage": len(requested) / denominator if denominator else 1.0,
                "output": str(output),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if args.dry_run:
        return 0
    opscli_path = ROOT / ".venv/bin/opscli"
    opscli = str(opscli_path if opscli_path.exists() else shutil.which("opscli") or "opscli")
    reporter = FeedbackReporter(output, opscli)
    records = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {
            executor.submit(
                execute_case, spec, output, opscli, args.timeout, args.force, reporter
            ): spec
            for spec in cases
        }
        for future in concurrent.futures.as_completed(futures):
            spec = futures[future]
            try:
                record = future.result()
            except Exception as error:  # noqa: BLE001 - 单用例异常不能中断完整矩阵
                record = {
                    "harness_version": HARNESS_VERSION,
                    "spec": asdict(spec),
                    "attempt_count": 0,
                    "duration_seconds": 0,
                    "attempts": [],
                    "payload": None,
                    "evaluation": {
                        "outcome": "invalid_response",
                        "status": "harness_error",
                        "error_code": "HARNESS_ERROR",
                        "error_message": repr(error),
                        "route_correct": False,
                        "actual_table_id": None,
                        "actual_dataset_name": "",
                        "actual_fields": [],
                        "passed_fields": [],
                        "missing_fields": list(spec.target_fields),
                        "row_count": 0,
                        "total_count": None,
                        "currency": None,
                        "clarification_messages": [],
                        "degradation": {"actual": [], "fallback_available": [], "recovery_offered": [], "degraded": False, "auto_complete_applied": False},
                        "feedback": None,
                    },
                }
            records.append(record)
            print(
                json.dumps(
                    {
                        "phase": "case_complete",
                        "case_id": spec.case_id,
                        "table_id": spec.target_table_id,
                        "outcome": record["evaluation"]["outcome"],
                        "duration_seconds": record["duration_seconds"],
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
    order = {spec.case_id: index for index, spec in enumerate(cases)}
    records.sort(key=lambda item: order[item["spec"]["case_id"]])
    with (output / "case-results.jsonl").open("w", encoding="utf-8") as handle:
        for record in records:
            slim = {key: record[key] for key in ("spec", "attempt_count", "duration_seconds", "evaluation")}
            handle.write(json.dumps(slim, ensure_ascii=False) + "\n")
    html_path = write_reports(selected, fields_by_table, records, output)
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    print(
        json.dumps(
            {"phase": "complete", "metrics": summary["metrics"], "summary_html": str(html_path)},
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
