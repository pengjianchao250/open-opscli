#!/usr/bin/env python3
"""Audit ops-dataset-query with deterministic Chinese natural-language cases."""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import html
import json
import math
import re
import subprocess
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".codex/skills/ops-dataset-query"
DATA = SKILL / "data"
QUERY = SKILL / "scripts/query.py"
GUARD = ROOT / "opscli/skills/templates/ops-feedback/scripts/feedback_guard.py"
SKILL_VERSION = "1.0.2"
BUNDLE_VERSION = "v1.1.4"
SESSION_ID = "ops-dataset-query-nl-coverage-v1.0.2-20260825"
DATE_START = "2026-08-01"
DATE_END = "2026-08-07"


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "output/ops-dataset-query-nl-coverage-v1.0.2-20260825",
    )
    parser.add_argument("--dataset-ratio", type=float, default=1.0)
    parser.add_argument("--field-ratio", type=float, default=0.8)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--dimension-batch", type=int, default=5)
    parser.add_argument("--metric-batch", type=int, default=8)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--failure-isolation-limit", type=int, default=2)
    parser.add_argument("--table-id", action="append", type=int, default=[])
    return parser.parse_args()


def run(command: list[str], timeout: int) -> dict[str, Any]:
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command, cwd=ROOT, text=True, capture_output=True, timeout=timeout, check=False
        )
        return {
            "exit_code": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
            "timed_out": False,
            "duration_seconds": round(time.monotonic() - started, 3),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "exit_code": 124,
            "stdout": exc.stdout if isinstance(exc.stdout, str) else "",
            "stderr": exc.stderr if isinstance(exc.stderr, str) else "",
            "timed_out": True,
            "duration_seconds": round(time.monotonic() - started, 3),
        }


def parse_json(stdout: str) -> dict[str, Any] | None:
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


def error_details(payload: dict[str, Any] | None, process: dict[str, Any]) -> tuple[str, str]:
    if process["timed_out"]:
        return "COMMAND_TIMEOUT", f"查询超过 {process['duration_seconds']} 秒未返回"
    if not payload:
        return "INVALID_JSON", (process["stderr"].strip() or "未返回可解析 JSON")[:2000]
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    for candidate in (result.get("error"), data.get("error"), payload.get("error")):
        if isinstance(candidate, dict):
            code = str(candidate.get("code") or candidate.get("error_code") or "REMOTE_BUSINESS_ERROR")
            message = str(candidate.get("message") or candidate.get("error_message") or candidate)
            return code, message[:2000]
        if candidate:
            return "REMOTE_BUSINESS_ERROR", str(candidate)[:2000]
    return "QUERY_SIMPLE_FAILED", (process["stderr"].strip() or "query simple 执行失败")[:2000]


def category(code: str, message: str) -> str:
    text = f"{code} {message}".lower()
    if "timeout" in text or "timed out" in text or "max_execution_time" in text:
        return "backend_timeout"
    if "unknown column" in text or "字段不存在" in text or "not found" in text:
        return "metadata_field_unqueryable"
    if "aggregation" in text or "聚合" in text or "group by" in text:
        return "aggregation_contract"
    if "formula" in text or "expression" in text or "表达式" in text:
        return "formula_contract"
    if "placeholder" in text or "innerwhere" in text or "missing ')'" in text:
        return "permission_placeholder"
    if "auth" in text or "未登录" in text or "unauthorized" in text or "401" in text:
        return "authentication"
    if "invalid_json" in text:
        return "invalid_response"
    return "remote_query_error"


def classify(process: dict[str, Any], payload: dict[str, Any] | None) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    failed = process["exit_code"] != 0 or process["timed_out"] or not payload
    failed = failed or payload.get("success") is False if payload else failed
    failed = failed or result.get("success") is False
    if failed:
        code, message = error_details(payload, process)
        return {"success": False, "category": category(code, message), "error_code": code, "error_message": message}
    meta = result.get("meta") if isinstance(result.get("meta"), dict) else {}
    rows = result.get("data") if isinstance(result.get("data"), list) else []
    return {
        "success": True,
        "category": "success",
        "error_code": "",
        "error_message": "",
        "row_count": meta.get("rowCount", len(rows)),
        "total_count": meta.get("totalCount"),
        "query_id": meta.get("queryId"),
        "currency": meta.get("currency"),
    }


def recommendation(name: str) -> str:
    return {
        "backend_timeout": "优化底层 SQL、索引和聚合路径，并提供低成本 limit=1 字段探测模式。",
        "metadata_field_unqueryable": "在数据包发布前校验 field_name 与远端物理列或注册表达式一致，移除孤儿字段。",
        "aggregation_contract": "在 metadata 中发布字段允许的聚合方式，由 simple builder 自动选择或执行前校验。",
        "formula_contract": "统一公式字段识别，禁止二次聚合，并为公式表达式增加回归样例。",
        "permission_placeholder": "执行前完成 innerWhere 与权限占位符绑定，失败时返回具体占位符和数据集 ID。",
        "invalid_response": "保证 CLI stdout 只输出单一 JSON 信封，诊断日志写入 stderr。",
        "natural_language_mapping": "补充字段中文名和同义词；中文名重复时提供稳定的业务限定词。",
        "authentication": "修复托管凭证注入或刷新链路，批量任务中不要触发交互登录。",
        "remote_query_error": "保留结构化错误码、query_id 和最小复现 payload，并增加自动回归。",
        "batch_not_isolated": "缩小同类字段批次或返回字段级校验结果，避免一个字段拖累整个批次定位。",
    }.get(name, "补充结构化错误码、最小复现证据和针对该失败路径的回归测试。")


def code_recommendation(code: str) -> str:
    return {
        "QS-EXE-005": "发布前逐字段执行最小查询，校验元数据字段、公式表达式与远端物理列一致；响应应保留 Unknown column 等原始 SQL 线索。",
        "BAD_REMOTE_JSON": "修复远端超时/网关/序列化路径，确保成功和失败都返回合法 JSON；对大查询增加服务端超时与 query_id。",
        "REMOTE_BUSINESS_ERROR": "返回稳定的业务错误子码与具体字段，避免调用方只能按通用错误归类。",
    }.get(code, "为该错误码补充字段级最小复现、结构化原因和可执行恢复建议。")


def feedback_uuid(payload: dict[str, Any] | None) -> str | None:
    stack: list[Any] = [payload] if payload else []
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if key == "feedback_uuid" and value:
                    return str(value)
                stack.append(value)
        elif isinstance(item, list):
            stack.extend(item)
    return None


class Feedback:
    def __init__(self, output: Path) -> None:
        self.directory = output / "feedback"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.records: list[dict[str, Any]] = []
        self.counter = 0

    def submit(
        self, table_id: int, prompt: str, simple_payload: dict[str, Any], failure: dict[str, Any]
    ) -> str | None:
        if failure["category"] == "authentication":
            return None
        with self.lock:
            self.counter += 1
            event_id = f"event-{self.counter:04d}"
            event_file = self.directory / f"{event_id}.json"
            params = {"table_id": table_id, "payload": simple_payload, "natural_language_request": prompt}
            event = {
                "outcome": "failure",
                "source": "cli",
                "tool": "ops-dataset-query scripts/query.py simple",
                "command_name": "opscli query simple",
                "call_params": params,
                "error_code": failure["error_code"],
                "error_message": failure["error_message"],
                "needs_owner_action": True,
                "session_id": SESSION_ID,
                "feedback_group_key": f"{SESSION_ID}:{failure['category']}:{failure['error_code'][:80]}",
            }
            event_file.write_text(json.dumps(event, ensure_ascii=False, indent=2), encoding="utf-8")
            decision_process = run(["python3", str(GUARD), "decide", "--event-file", str(event_file)], 20)
            decision = parse_json(decision_process["stdout"]) or {}
            record: dict[str, Any] = {
                "event_id": event_id,
                "table_id": table_id,
                "category": failure["category"],
                "error_code": failure["error_code"],
                "error_message": failure["error_message"],
                "decision": decision,
                "feedback_uuid": decision.get("feedback_uuid"),
            }
            if decision.get("agent_action") == "reuse_existing_feedback_uuid" or not decision.get("submit_remote"):
                self.records.append(record)
                return record["feedback_uuid"]
            feedback_file = self.directory / f"{event_id}-feedback.json"
            body = {
                "source": "cli",
                "feedback_type": "bug",
                "severity": "medium",
                "title": f"ops-dataset-query 新版覆盖测试失败：{failure['category']}",
                "content": f"table_id={table_id} 的 query simple 字段覆盖用例失败，已保留自然语言请求与最小 payload。",
                "payload": {"expected": "字段映射后执行成功", "actual": f"{failure['error_code']}: {failure['error_message']}"},
                "skill_name": "ops-dataset-query",
                "skill_version": SKILL_VERSION,
                "command_name": "opscli query simple",
                "context": {"cwd": str(ROOT), "agent": "Codex", "workflow": SESSION_ID},
                "execution_summary": {
                    "summary": "新版自然语言覆盖用例执行失败，已自动提交结构化反馈。",
                    "failed_calls": [{
                        "tool": "Skill query.py → opscli query simple",
                        "call_params": params,
                        "error_message": f"{failure['error_code']}: {failure['error_message']}",
                        "reason": f"推测：归类为 {failure['category']}，需结合原始响应与元数据定位。",
                        "fix_suggestion": recommendation(failure["category"]),
                    }],
                    "successful_calls": [],
                    "final_resolution": "提交后继续其他用例，并对失败批次抽样做单字段隔离。",
                },
                "attachments": [str(event_file)],
            }
            feedback_file.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
            submitted = run(["opscli", "feedback", "submit", "--file", str(feedback_file), "--pretty"], 30)
            uuid = feedback_uuid(parse_json(submitted["stdout"]))
            record.update({"feedback_submit_exit_code": submitted["exit_code"], "feedback_submit_stderr": submitted["stderr"][:1000], "feedback_uuid": uuid})
            if uuid:
                run(["python3", str(GUARD), "record", "--event-file", str(event_file), "--feedback-uuid", uuid], 20)
            self.records.append(record)
            return uuid


def read_csv(name: str) -> list[dict[str, str]]:
    with (DATA / name).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def dedupe(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selected: dict[str, dict[str, Any]] = {}
    for field in fields:
        name = str(field.get("field_name") or "")
        if name and (name not in selected or (selected[name].get("verbose_name") == name and field.get("verbose_name") != name)):
            selected[name] = dict(field)
    values = list(selected.values())
    counts = Counter(str(item.get("verbose_name") or item["field_name"]) for item in values)
    for item in values:
        label = str(item.get("verbose_name") or item["field_name"])
        item["technical_hint"] = counts[label] > 1 or label == item["field_name"]
    return values


def targets(fields: list[dict[str, Any]], table_id: int, ratio: float) -> list[dict[str, Any]]:
    count = min(len(fields), max(1, math.ceil(len(fields) * ratio))) if fields else 0
    ranked = sorted(fields, key=lambda item: hashlib.sha256(f"{table_id}:{item['field_name']}".encode()).hexdigest())
    return ranked[:count]


def label(field: dict[str, Any]) -> str:
    verbose = str(field.get("verbose_name") or field["field_name"])
    return f"{verbose}（字段 {field['field_name']}）" if field.get("technical_hint") else verbose


def prompt_for(
    dataset: dict[str, Any],
    fields: list[dict[str, Any]],
    kind: str,
    date_field: dict[str, Any] | None,
) -> str:
    name = str(dataset.get("description") or dataset.get("dataset_name") or dataset["dataset_alias"])
    labels = "、".join(f"「{label(field)}」" for field in fields)
    role = "维度" if kind == "dimensions" else "指标"
    action = "按这些字段分组查看明细" if kind == "dimensions" else "统计这些指标"
    time_scope = f"在{DATE_START}至{DATE_END}" if date_field else "不限时间"
    return f"请查询数据集“{name}”（table_id={dataset['table_id']}），{time_scope}，{role}字段为{labels}，{action}，仅返回1行。请完整使用上述字段。"


def resolve(prompt: str, all_fields: list[dict[str, Any]], expected: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    by_verbose: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_name = {str(item["field_name"]): item for item in all_fields}
    for field in all_fields:
        by_verbose[str(field.get("verbose_name") or field["field_name"])].append(field)
    resolved: list[dict[str, Any]] = []
    errors: list[str] = []
    for mention in re.findall(r"「([^」]+)」", prompt):
        technical = re.fullmatch(r"(.+)（字段 ([^)]+)）", mention)
        if technical:
            verbose, name = technical.groups()
            field = by_name.get(name)
            if field and str(field.get("verbose_name") or name) == verbose:
                resolved.append(field)
            else:
                errors.append(f"无法唯一映射：{mention}")
        else:
            candidates = by_verbose.get(mention, [])
            if len(candidates) == 1:
                resolved.append(candidates[0])
            else:
                errors.append(f"字段“{mention}”候选数为 {len(candidates)}")
    expected_names = [str(item["field_name"]) for item in expected]
    actual_names = [str(item["field_name"]) for item in resolved]
    if actual_names != expected_names:
        errors.append(f"映射结果 {actual_names} 与期望 {expected_names} 不一致")
    return resolved, errors


def formula(field: dict[str, Any]) -> bool:
    return any(str(field.get(key) or "").strip() not in {"", "0", "false", "False"} for key in ("summary_expression", "detail_expression", "has_formula_config"))


def snapshot(field: dict[str, Any]) -> bool:
    return str(field.get("snapshot_metric") or "0").lower() in {"1", "true"}


def simple_payload(
    fields: list[dict[str, Any]], kind: str, date_field: dict[str, Any] | None
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for field in fields:
        item: dict[str, Any] = {"field": field["field_name"], "alias": f"qa_{hashlib.sha1(str(field['field_name']).encode()).hexdigest()[:12]}"}
        if kind == "metrics" and not formula(field) and not snapshot(field):
            item["aggregation"] = "SUM"
        items.append(item)
    payload: dict[str, Any] = {kind: items, "limit": 1}
    if date_field:
        payload["filters"] = [
            {
                "field": date_field["field_name"],
                "operator": "between",
                "value": [DATE_START, DATE_END],
            }
        ]
    return payload


def execute_case(case_id: str, dataset: dict[str, Any], all_fields: list[dict[str, Any]], expected: list[dict[str, Any]], kind: str, output: Path, timeout: int, feedback: Feedback) -> dict[str, Any]:
    date_field = next((item for item in all_fields if item.get("field_name") == "date_id"), None)
    prompt = prompt_for(dataset, expected, kind, date_field)
    resolved, mapping_errors = resolve(prompt, all_fields, expected)
    payload = simple_payload(resolved, kind, date_field) if not mapping_errors else {}
    table_id = int(dataset["table_id"])
    raw_dir = output / "raw" / f"table-{table_id}"
    raw_dir.mkdir(parents=True, exist_ok=True)
    if mapping_errors:
        result = {"success": False, "category": "natural_language_mapping", "error_code": "FIELD_MAPPING_AMBIGUOUS", "error_message": "；".join(mapping_errors)}
        process = {"exit_code": None, "duration_seconds": 0.0, "stdout": "", "stderr": "", "timed_out": False}
        response = None
        uuid = None
    else:
        command = ["python", str(QUERY), "simple", "--table-id", str(table_id), "--json", json.dumps(payload, ensure_ascii=False, separators=(",", ":")), "--run", "--pretty"]
        process = run(command, timeout)
        response = parse_json(process["stdout"])
        result = classify(process, response)
        uuid = None if result["success"] else feedback.submit(table_id, prompt, payload, result)
    raw_file = raw_dir / f"{case_id}.json"
    raw_file.write_text(json.dumps({"natural_language_request": prompt, "resolved_fields": [item["field_name"] for item in resolved], "mapping_errors": mapping_errors, "date_filter_field": date_field["field_name"] if date_field else None, "simple_payload": payload, "process": process, "response": response, "classification": result, "feedback_uuid": uuid}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "case_id": case_id,
        "kind": kind,
        "prompt": prompt,
        "expected_fields": [item["field_name"] for item in expected],
        "resolved_fields": [item["field_name"] for item in resolved],
        "payload_fields": [item["field"] for item in payload.get(kind, [])],
        "mapping_errors": mapping_errors,
        "classification": result,
        "duration_seconds": process["duration_seconds"],
        "raw_file": str(raw_file.relative_to(output)),
        "feedback_uuid": uuid,
    }


def groups(values: list[dict[str, Any]], size: int) -> list[list[dict[str, Any]]]:
    return [values[index:index + size] for index in range(0, len(values), size)]


def run_dataset(dataset: dict[str, Any], fields: list[dict[str, Any]], args: argparse.Namespace, output: Path, feedback: Feedback) -> dict[str, Any]:
    table_id = int(dataset["table_id"])
    unique = dedupe(fields)
    tested = targets(unique, table_id, args.field_ratio)
    specs: list[tuple[str, list[dict[str, Any]], str]] = []
    for index, batch in enumerate(groups([item for item in tested if item.get("field_type") == "dimension"], args.dimension_batch), 1):
        specs.append((f"d{index:03d}", batch, "dimensions"))
    for index, batch in enumerate(groups([item for item in tested if item.get("field_type") == "metric"], args.metric_batch), 1):
        specs.append((f"m{index:03d}", batch, "metrics"))
    cases: list[dict[str, Any]] = []
    states: dict[str, dict[str, Any]] = {}
    lookup = {item["field_name"]: item for item in tested}
    for case_id, expected, kind in specs:
        case = execute_case(case_id, dataset, unique, expected, kind, output, args.timeout, feedback)
        cases.append(case)
        for name in case["expected_fields"]:
            states[name] = {"passed": case["classification"]["success"] and name in case["resolved_fields"] and name in case["payload_fields"], "category": case["classification"]["category"], "error_code": case["classification"]["error_code"], "error_message": case["classification"]["error_message"], "case_id": case_id}
        if not case["classification"]["success"] and len(expected) > 1:
            for isolate_index, field in enumerate(expected[:args.failure_isolation_limit], 1):
                isolated = execute_case(f"{case_id}-i{isolate_index}", dataset, unique, [field], kind, output, args.timeout, feedback)
                cases.append(isolated)
                name = str(field["field_name"])
                states[name] = {"passed": isolated["classification"]["success"] and name in isolated["resolved_fields"] and name in isolated["payload_fields"], "category": isolated["classification"]["category"], "error_code": isolated["classification"]["error_code"], "error_message": isolated["classification"]["error_message"], "case_id": isolated["case_id"]}
            for field in expected[args.failure_isolation_limit:]:
                states[field["field_name"]].update({"category": "batch_not_isolated", "error_message": f"批次 {case_id} 失败；按每批最多 {args.failure_isolation_limit} 个字段的规则未单字段复测。"})
    rows = []
    for name in [item["field_name"] for item in tested]:
        metadata = lookup[name]
        rows.append({"field_name": name, "verbose_name": metadata.get("verbose_name"), "field_type": metadata.get("field_type"), "formula": formula(metadata), "snapshot": snapshot(metadata), "technical_hint": bool(metadata.get("technical_hint")), **states.get(name, {"passed": False, "category": "not_executed", "error_code": "NOT_EXECUTED", "error_message": "字段未进入查询用例", "case_id": ""})})
    passed = sum(1 for item in rows if item["passed"])
    successful_cases = sum(1 for item in cases if item["classification"]["success"])
    coverage = len(tested) / len(unique) if unique else 0.0
    success = passed / len(tested) if tested else 0.0
    return {
        "dataset": dataset,
        "unique_field_count": len(unique), "target_field_count": len(tested), "field_coverage_rate": coverage,
        "passed_field_count": passed, "failed_field_count": len(tested) - passed, "field_success_rate": success, "field_failure_rate": 1 - success if tested else 0.0,
        "coverage_passed": coverage >= 0.8, "dataset_passed": coverage >= 0.8 and success >= 0.8,
        "case_count": len(cases), "successful_case_count": successful_cases, "failed_case_count": len(cases) - successful_cases, "case_success_rate": successful_cases / len(cases) if cases else 0.0,
        "technical_hint_field_count": sum(item["technical_hint"] for item in rows), "formula_field_count": sum(item["formula"] for item in rows), "snapshot_field_count": sum(item["snapshot"] for item in rows),
        "field_results": rows, "cases": cases,
    }


def pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def slug(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "-", value).strip("-")[:80] or "dataset"


def md(value: Any) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ")


def dataset_report(result: dict[str, Any], output: Path) -> str:
    dataset = result["dataset"]
    name = str(dataset.get("description") or dataset.get("dataset_name") or dataset["dataset_alias"])
    path = output / "datasets" / f"{dataset['table_id']}-{slug(name)}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    failures = [item for item in result["field_results"] if not item["passed"]]
    categories = Counter(item["category"] for item in failures)
    lines = [
        f"# 数据集自然语言取数测试：{name}", "",
        f"> Skill {SKILL_VERSION}｜数据包 {BUNDLE_VERSION}｜table_id={dataset['table_id']}｜生成时间：{datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds')}", "",
        "## 结论", "",
        f"- 去重字段总数：**{result['unique_field_count']}**；被测字段：**{result['target_field_count']}**；字段覆盖率：**{pct(result['field_coverage_rate'])}**。",
        f"- 字段成功：**{result['passed_field_count']}**；失败：**{result['failed_field_count']}**；成功率：**{pct(result['field_success_rate'])}**；失败率：**{pct(result['field_failure_rate'])}**。",
        f"- 查询用例：**{result['case_count']}**；成功：**{result['successful_case_count']}**；失败：**{result['failed_case_count']}**；用例成功率：**{pct(result['case_success_rate'])}**。",
        f"- 80% 字段覆盖门槛：**{'通过' if result['coverage_passed'] else '未通过'}**；覆盖与字段成功率双 80%：**{'通过' if result['dataset_passed'] else '未通过'}**。", "",
        "## 数据集信息", "", "| 属性 | 值 |", "| --- | --- |",
        f"| 数据集名称 | {md(dataset.get('dataset_name'))} |", f"| 数据集别名 | {md(dataset.get('dataset_alias'))} |", f"| 类别 | {md(dataset.get('dataset_category'))} |", f"| 说明 | {md(dataset.get('description'))} |",
        f"| 公式字段（被测） | {result['formula_field_count']} |", f"| 快照字段（被测） | {result['snapshot_field_count']} |", f"| 需技术限定词字段 | {result['technical_hint_field_count']} |", "",
        "## 字段测试结果", "", "| 字段 | 中文名 | 类型 | 特殊规则 | 结果 | 失败分类 | 错误码 | 错误摘要 | 证据用例 |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in result["field_results"]:
        special = "公式" if item["formula"] else "快照" if item["snapshot"] else "普通"
        lines.append(f"| {md(item['field_name'])} | {md(item['verbose_name'])} | {md(item['field_type'])} | {special} | {'成功' if item['passed'] else '失败'} | {'-' if item['passed'] else md(item['category'])} | {'-' if item['passed'] else md(item['error_code'])} | {'-' if item['passed'] else md(item['error_message'])[:240]} | {md(item['case_id'])} |")
    lines.extend(["", "## 失败分析与优化建议", ""])
    if categories:
        lines.extend(f"- **{name}（{count} 个字段）**：{recommendation(name)}" for name, count in categories.most_common())
    else:
        lines.append("本轮被测字段全部执行成功。")
    lines.extend(["", "## 自然语言用例与证据", "", "| 用例 | 类型 | 目标字段数 | 映射字段数 | 结果 | 耗时（秒） | 原始证据 |", "| --- | --- | ---: | ---: | --- | ---: | --- |"])
    for case in result["cases"]:
        lines.append(f"| {case['case_id']} | {case['kind']} | {len(case['expected_fields'])} | {len(case['resolved_fields'])} | {'成功' if case['classification']['success'] else md(case['classification']['category'])} | {case['duration_seconds']:.3f} | [{Path(case['raw_file']).name}](../{case['raw_file']}) |")
    lines.extend(["", "## 测试口径", "", "- 自然语言请求使用数据集中文说明、table_id 和字段中文名；中文名重复或缺失时追加字段标识消歧。", f"- 元数据确认存在 `date_id` 时使用 {DATE_START} 至 {DATE_END} 主周期过滤；没有标准 `date_id` 时不限时间，不猜测其他日期口径。", "- Agent 按新版 Skill 元数据做唯一字段映射，再通过 Skill 自带 `scripts/query.py simple --run` 执行。", "- 普通指标使用 `SUM`；公式字段与快照字段不附加普通聚合；不使用未经验证的默认筛选条件。", "- 0 行结果算执行成功，但仅表示当前权限与查询范围没有返回记录，不代表业务值为 0。", "- 批次失败后最多抽取 2 个字段做单字段隔离，避免同一根因被重复查询和反馈放大。"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path.relative_to(output))


def summarize(results: list[dict[str, Any]], total_business: int, feedback: Feedback) -> dict[str, Any]:
    total_fields = sum(item["unique_field_count"] for item in results)
    tested = sum(item["target_field_count"] for item in results)
    passed = sum(item["passed_field_count"] for item in results)
    cases = sum(item["case_count"] for item in results)
    case_passed = sum(item["successful_case_count"] for item in results)
    return {
        "generated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"), "skill_name": "ops-dataset-query", "skill_version": SKILL_VERSION, "bundle_version": BUNDLE_VERSION,
        "coverage_contract": {"dataset_target": 0.8, "field_target_per_tested_dataset": 0.8, "dataset_denominator_excludes_category": "query_component", "field_deduplication": "field_name within each dataset"},
        "metrics": {
            "business_dataset_count": total_business, "tested_dataset_count": len(results), "dataset_coverage_rate": len(results) / total_business if total_business else 0.0,
            "field_coverage_compliant_dataset_count": sum(item["coverage_passed"] for item in results), "passed_dataset_count": sum(item["dataset_passed"] for item in results), "dataset_success_rate": sum(item["dataset_passed"] for item in results) / len(results) if results else 0.0,
            "unique_field_count": total_fields, "tested_field_count": tested, "field_coverage_rate": tested / total_fields if total_fields else 0.0,
            "passed_field_count": passed, "failed_field_count": tested - passed, "field_success_rate": passed / tested if tested else 0.0, "field_failure_rate": (tested - passed) / tested if tested else 0.0,
            "query_case_count": cases, "query_case_success_count": case_passed, "query_case_failure_count": cases - case_passed, "query_case_success_rate": case_passed / cases if cases else 0.0,
        },
        "feedback": feedback.records, "datasets": results,
    }


def analysis_report(summary: dict[str, Any], output: Path) -> None:
    metrics = summary["metrics"]
    failures = Counter(field["category"] for result in summary["datasets"] for field in result["field_results"] if not field["passed"])
    error_codes = Counter(field["error_code"] for result in summary["datasets"] for field in result["field_results"] if not field["passed"])
    lines = ["# ops-dataset-query 新版自然语言覆盖测试总结", "", f"> Skill {SKILL_VERSION}｜数据包 {BUNDLE_VERSION}｜{summary['generated_at']}", "", "## 总体结果", "", f"- 数据集覆盖：**{metrics['tested_dataset_count']} / {metrics['business_dataset_count']}（{pct(metrics['dataset_coverage_rate'])}）**。", f"- 字段覆盖：**{metrics['tested_field_count']} / {metrics['unique_field_count']}（{pct(metrics['field_coverage_rate'])}）**。", f"- 字段成功：**{metrics['passed_field_count']}**；失败：**{metrics['failed_field_count']}**；成功率 **{pct(metrics['field_success_rate'])}**；失败率 **{pct(metrics['field_failure_rate'])}**。", f"- 查询用例成功率：**{pct(metrics['query_case_success_rate'])}**（{metrics['query_case_success_count']} / {metrics['query_case_count']}）。", f"- 每数据集字段覆盖率达到 80%：**{metrics['field_coverage_compliant_dataset_count']} / {metrics['tested_dataset_count']}**。", "", "## 失败分类与优化建议", ""]
    lines.extend((f"- **{name}（{count} 个字段）**：{recommendation(name)}" for name, count in failures.most_common()) if failures else ["无字段级失败。"])
    lines.extend(["", "## 原始错误码分布", ""])
    lines.extend((f"- **{code}（{count} 个字段）**：{code_recommendation(code)}" for code, count in error_codes.most_common()) if error_codes else ["无失败错误码。"])
    lines.extend(["", "## 结论边界", "", "- 本测试验证自然语言字段表述能否依照 Skill 元数据唯一映射，并验证映射后的 simple 查询能否执行；新版 Skill 没有独立的自然语言规划命令，因此不把已废弃的 `query flow` 纳入结果。", f"- 含标准 `date_id` 的数据集统一使用 {DATE_START} 至 {DATE_END} 主周期过滤；其他数据集不猜测日期口径。", "- 0 行查询属于接口执行成功，不解释为业务值为 0。", "- `query_component` 数据集用于权限枚举，不进入业务数据集覆盖率分母。"])
    (output / "analysis-summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def html_report(summary: dict[str, Any], output: Path) -> Path:
    metrics = summary["metrics"]
    failures = Counter(field["category"] for result in summary["datasets"] for field in result["field_results"] if not field["passed"])
    error_codes = Counter(field["error_code"] for result in summary["datasets"] for field in result["field_results"] if not field["passed"])
    rows = []
    for result in summary["datasets"]:
        dataset = result["dataset"]
        name = str(dataset.get("description") or dataset.get("dataset_name") or dataset["dataset_alias"])
        state = "通过" if result["dataset_passed"] else "未通过"
        rows.append(f"<tr data-status='{state}'><td>{dataset['table_id']}</td><td><a href='{html.escape(result['report_file'])}'>{html.escape(name)}</a></td><td>{result['unique_field_count']}</td><td>{result['target_field_count']}</td><td>{pct(result['field_coverage_rate'])}</td><td>{result['passed_field_count']}</td><td>{result['failed_field_count']}</td><td>{pct(result['field_success_rate'])}</td><td><span class='status {'ok' if result['dataset_passed'] else 'bad'}'>{state}</span></td></tr>")
    failure_rows = "".join(f"<tr><td>{html.escape(name)}</td><td>{count}</td><td>{html.escape(recommendation(name))}</td></tr>" for name, count in failures.most_common()) or "<tr><td colspan='3'>无字段级失败</td></tr>"
    code_rows = "".join(f"<tr><td>{html.escape(code)}</td><td>{count}</td><td>{html.escape(code_recommendation(code))}</td></tr>" for code, count in error_codes.most_common()) or "<tr><td colspan='3'>无失败错误码</td></tr>"
    uuids = sorted({item.get("feedback_uuid") for item in summary["feedback"] if item.get("feedback_uuid")})
    feedback_text = "、".join(html.escape(item) for item in uuids) if uuids else "无"
    document = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ops-dataset-query 新版自然语言覆盖测试</title><style>
:root{{--ink:#17212b;--muted:#5e6b75;--line:#d8dee3;--paper:#fff;--soft:#f4f6f7;--teal:#087f73;--red:#b42318;--green:#176b42;--amber:#9a5b00}}*{{box-sizing:border-box}}body{{margin:0;background:var(--soft);color:var(--ink);font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;letter-spacing:0}}header{{background:#17212b;color:#fff;padding:30px 24px}}header div,main{{max-width:1280px;margin:auto}}h1{{margin:0 0 6px;font-size:27px;letter-spacing:0}}h2{{margin:0 0 14px;font-size:19px;letter-spacing:0}}p{{margin:6px 0}}.sub{{color:#c9d3da}}main{{padding:24px}}.metrics{{display:grid;grid-template-columns:repeat(4,minmax(160px,1fr));gap:12px;margin-bottom:22px}}.metric{{background:#fff;border:1px solid var(--line);border-radius:6px;padding:15px;min-height:102px}}.label,.detail{{color:var(--muted);font-size:12px}}.value{{font-size:26px;font-weight:700;margin:8px 0 2px}}section{{background:#fff;border-top:3px solid var(--teal);padding:20px;margin-bottom:18px}}.note{{border-left:3px solid var(--amber);background:#fff8e8;padding:10px 12px}}.toolbar{{display:flex;gap:8px;margin-bottom:12px}}button{{border:1px solid var(--line);background:#fff;border-radius:4px;padding:7px 11px;cursor:pointer}}button.active{{border-color:var(--teal);color:var(--teal);font-weight:600}}.wrap{{overflow:auto;border:1px solid var(--line)}}table{{width:100%;border-collapse:collapse;min-width:900px}}th,td{{padding:9px 11px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}}th{{background:#eef2f3;position:sticky;top:0}}a{{color:var(--teal);text-decoration:none}}.status{{display:inline-block;min-width:52px;text-align:center;border-radius:4px;padding:3px 7px;font-weight:600}}.ok{{color:var(--green);background:#e6f4ec}}.bad{{color:var(--red);background:#fdecea}}code{{font-family:SFMono-Regular,Consolas,monospace;font-size:12px}}@media(max-width:820px){{.metrics{{grid-template-columns:repeat(2,minmax(140px,1fr))}}main{{padding:14px}}header{{padding:24px 14px}}}}@media(max-width:480px){{.metrics{{grid-template-columns:1fr}}}}
</style></head><body><header><div><h1>ops-dataset-query 新版自然语言覆盖测试</h1><p class="sub">Skill {SKILL_VERSION}｜数据包 {BUNDLE_VERSION}｜{html.escape(summary['generated_at'])}</p></div></header><main><div class="metrics"><div class="metric"><div class="label">数据集覆盖率</div><div class="value">{pct(metrics['dataset_coverage_rate'])}</div><div class="detail">{metrics['tested_dataset_count']} / {metrics['business_dataset_count']}</div></div><div class="metric"><div class="label">字段覆盖率</div><div class="value">{pct(metrics['field_coverage_rate'])}</div><div class="detail">{metrics['tested_field_count']} / {metrics['unique_field_count']}</div></div><div class="metric"><div class="label">字段成功率</div><div class="value">{pct(metrics['field_success_rate'])}</div><div class="detail">成功 {metrics['passed_field_count']}，失败 {metrics['failed_field_count']}</div></div><div class="metric"><div class="label">查询用例成功率</div><div class="value">{pct(metrics['query_case_success_rate'])}</div><div class="detail">{metrics['query_case_success_count']} / {metrics['query_case_count']}</div></div></div><section><h2>验收结论</h2><p class="note">要求：业务数据集覆盖率 ≥80%，且每个被测数据集字段覆盖率 ≥80%。覆盖达标与执行成功分开统计。</p><p>字段失败率：<strong>{pct(metrics['field_failure_rate'])}</strong>；覆盖与字段成功率双 80% 的数据集：<strong>{metrics['passed_dataset_count']} / {metrics['tested_dataset_count']}</strong>。</p><p>失败反馈 UUID：<code>{feedback_text}</code></p></section><section><h2>数据集明细</h2><div class="toolbar"><button class="active" data-filter="全部">全部</button><button data-filter="通过">通过</button><button data-filter="未通过">未通过</button></div><div class="wrap"><table id="datasets"><thead><tr><th>ID</th><th>数据集</th><th>字段总数</th><th>被测</th><th>覆盖率</th><th>成功</th><th>失败</th><th>成功率</th><th>双80%</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></section><section><h2>失败分类与优化建议</h2><div class="wrap"><table><thead><tr><th>分类</th><th>字段数</th><th>建议</th></tr></thead><tbody>{failure_rows}</tbody></table></div></section><section><h2>原始错误码与优化建议</h2><div class="wrap"><table><thead><tr><th>错误码</th><th>字段数</th><th>建议</th></tr></thead><tbody>{code_rows}</tbody></table></div></section><section><h2>方法与边界</h2><p>用例以中文数据集说明和字段中文名生成自然语言请求，经新版 Skill 元数据唯一映射后，只通过 Skill 自带 <code>scripts/query.py simple --run</code> 执行。公式与快照字段不附加普通聚合。</p><p>0 行视为执行成功，但不解释为业务值为 0。权限枚举用 <code>query_component</code> 数据集不进入覆盖分母。</p></section></main><script>const buttons=[...document.querySelectorAll('[data-filter]')],rows=[...document.querySelectorAll('#datasets tbody tr')];buttons.forEach(button=>button.addEventListener('click',()=>{{buttons.forEach(item=>item.classList.remove('active'));button.classList.add('active');const filter=button.dataset.filter;rows.forEach(row=>row.hidden=filter!=='全部'&&row.dataset.status!==filter)}}));</script></body></html>'''
    path = output / "summary.html"
    path.write_text(document, encoding="utf-8")
    return path


def main() -> int:
    args = arguments()
    if not 0 < args.dataset_ratio <= 1 or not 0 < args.field_ratio <= 1:
        raise SystemExit("dataset-ratio 和 field-ratio 必须在 (0, 1] 范围内")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    datasets, fields = read_csv("datasets.csv"), read_csv("dataset_fields.csv")
    business = [item for item in datasets if item.get("dataset_category") != "query_component"]
    if args.table_id:
        wanted = set(args.table_id)
        selected = [item for item in business if int(item["table_id"]) in wanted]
    else:
        count = max(1, math.ceil(len(business) * args.dataset_ratio))
        selected = sorted(business, key=lambda item: hashlib.sha256(str(item["table_id"]).encode()).hexdigest())[:count]
    fields_by_table: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for field in fields:
        fields_by_table[int(field["table_id"])].append(field)
    feedback = Feedback(output)
    (output / "metadata-snapshot.json").write_text(json.dumps({"skill_version": SKILL_VERSION, "bundle_version": BUNDLE_VERSION, "dataset_rows": len(datasets), "field_rows": len(fields), "business_dataset_count": len(business)}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"phase": "start", "datasets": len(selected), "business_dataset_count": len(business), "field_ratio": args.field_ratio, "workers": args.workers, "output_dir": str(output)}, ensure_ascii=False), flush=True)
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(run_dataset, dataset, fields_by_table[int(dataset["table_id"])], args, output, feedback): dataset for dataset in selected}
        for future in concurrent.futures.as_completed(futures):
            dataset = futures[future]
            try:
                result = future.result()
            except Exception as exc:
                result = {"dataset": dataset, "unique_field_count": len(dedupe(fields_by_table[int(dataset["table_id"])])), "target_field_count": 0, "field_coverage_rate": 0.0, "passed_field_count": 0, "failed_field_count": 0, "field_success_rate": 0.0, "field_failure_rate": 0.0, "coverage_passed": False, "dataset_passed": False, "case_count": 0, "successful_case_count": 0, "failed_case_count": 0, "case_success_rate": 0.0, "technical_hint_field_count": 0, "formula_field_count": 0, "snapshot_field_count": 0, "field_results": [], "cases": [], "harness_error": repr(exc)}
            results.append(result)
            print(json.dumps({"phase": "dataset_complete", "table_id": dataset["table_id"], "name": dataset.get("description"), "coverage": pct(result["field_coverage_rate"]), "success": pct(result["field_success_rate"])}, ensure_ascii=False), flush=True)
    results.sort(key=lambda item: int(item["dataset"]["table_id"]))
    for result in results:
        result["report_file"] = dataset_report(result, output)
    summary = summarize(results, len(business), feedback)
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    analysis_report(summary, output)
    html_path = html_report(summary, output)
    print(json.dumps({"phase": "complete", "metrics": summary["metrics"], "summary_html": str(html_path)}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
