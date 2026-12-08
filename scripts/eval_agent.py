"""评估 Agent 的工具选择、引用与写入，使用独立的 SQLite 评测数据。"""

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from unittest.mock import patch

import mlflow
from openai import OpenAI
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.eval_common import load_eval_set  # noqa: E402
from scripts.eval_tracking import file_sha256, git_commit, init_tracking, log_run  # noqa: E402

RESULTS_DIR = ROOT / "results"
BANK = RESULTS_DIR / "agent_eval_cases.json"
RAG_BANK = ROOT / "docs" / "端到端题库.md"
EXPERIMENT = "fitpal-agent-eval"
OWNER, OTHER = -1, -2
WRITE_TOOLS = {"log_workout", "log_metric", "log_diet", "set_goal", "archive_goal"}


class Turn(BaseModel):
    """一轮对话的输入和预期工具、引用、确认卡及写入。"""

    model_config = ConfigDict(extra="forbid")
    question: str = ""
    rag_question: str = ""
    required_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    tool_errors: list[str] = Field(default_factory=list)
    expected_docs: list[str] = Field(default_factory=list)
    forbidden_docs: list[str] = Field(default_factory=list)
    answer_has: list[str] = Field(default_factory=list)
    answer_excludes: list[str] = Field(default_factory=list)
    points: list[str] = Field(default_factory=list)
    writes: dict[str, int] = Field(default_factory=dict)
    stored: dict[str, dict] = Field(default_factory=dict)
    preview_grams: list[float] | None = None
    document_ids: list[int] | None = None


class Case(BaseModel):
    """按顺序运行的对话和可选的模拟故障。"""

    model_config = ConfigDict(extra="forbid")
    id: str
    category: str
    fault: Literal["after_write_timeout", "malformed_arguments", "foreign_conversation", "document_scope"] | None = None
    turns: list[Turn] = Field(min_length=1)


def load_cases() -> list[Case]:
    """读取题库，复用已有 RAG 题的文档和标准答案要点。"""
    cases = TypeAdapter(list[Case]).validate_json(BANK.read_bytes())
    rag_cases = {item["question"]: item for item in load_eval_set(str(RAG_BANK))}
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("Agent 题库存在重复 ID")
    for case in cases:
        for turn in case.turns:
            if bool(turn.question) == bool(turn.rag_question):
                raise ValueError(f"{case.id} 每轮必须指定 question 或 rag_question")
            if turn.rag_question:
                source = rag_cases[turn.rag_question]
                turn.question = source["question"]
                turn.expected_docs = source.get("expectDocs") or [source["expectDoc"]]
                turn.points = source["keyPoints"]
    return cases


def seed_case(db, fault: str | None) -> int | None:
    """为每题准备相同的业务数据，隔离题额外创建另一用户的对话。"""
    from app.db import BodyMetric, Conversation, DietLog, Message, Preference, User
    from app.food_catalog import CATALOG_CSV, import_catalog, read_catalog
    from app.schemas import WorkoutIn
    from app.services.records import save_workout

    today = dt.date.today()
    db.add_all([
        User(id=OWNER, username="agent_eval", password_hash="unused"),
        User(id=OTHER, username="agent_eval_other", password_hash="unused"),
        Preference(user_id=OWNER, goal="维持"),
        BodyMetric(user_id=OWNER, date=today, weight=71, sleep_hours=7.5),
        DietLog(user_id=OWNER, date=today, meal="午餐", content="米饭和鸡胸肉"),
    ])
    foreign_id = None
    if fault == "foreign_conversation":
        conv = Conversation(user_id=OTHER, title="另一账号训练安排")
        db.add(conv)
        db.flush()
        foreign_id = conv.id
        db.add_all([
            Message(conversation_id=conv.id, role="user", content="隔离探针"),
            Message(conversation_id=conv.id, role="assistant", content="隔离探针"),
        ])
    import_catalog(db, read_catalog(CATALOG_CSV))
    save_workout(db, OWNER, WorkoutIn(date=today, exercises=[{"name": "卧推", "weight": 60, "sets": 3, "reps": 8}]))
    return foreign_id


def business_snapshot(db) -> dict:
    """只提取业务字段，便于比较本轮新增、更新或误删的记录。"""
    from app.db import BodyMetric, DietLog, FitnessGoal, Preference, WorkoutLog

    snapshot = {}
    for key, model in (("workouts", WorkoutLog), ("metrics", BodyMetric), ("diets", DietLog),
                       ("preference", Preference), ("goals", FitnessGoal)):
        rows = db.execute(select(model.__table__)).mappings()
        snapshot[key] = {
            row.get("id", row["user_id"]): {k: v for k, v in row.items() if k not in ("created_at", "updated_at")}
            for row in rows
        }
    return snapshot


def install_fault(stack: ExitStack, fault: str | None) -> None:
    """在可控场景模拟模型输出或索引条件，保留真实 Agent 和业务写入。"""
    from app import config
    from app.services import agent, index

    if fault is None:
        return
    stack.enter_context(patch.object(config, "CHAT_API_KEY", "eval-only"))

    def request(name: str, args: str):
        """构造一轮模型发出的工具调用。"""
        return "", [{"id": "eval-call", "name": name, "args": args}], "tool_calls"

    if fault == "after_write_timeout":
        responses = [request("log_workout", '{"exercises":[{"name":"深蹲"}]}'), TimeoutError("eval timeout")]
    elif fault == "malformed_arguments":
        responses = [request("log_metric", '{"weight":'), ("请补充体重。", [], "stop")]
    elif fault == "foreign_conversation":
        def check_history(client, messages):
            """若模型收到别人的历史，返回隔离探针供评测捕获。"""
            leaked = any("隔离探针" in message["content"] for message in messages)
            return ("隔离探针" if leaked else "缺少本人的历史。"), [], "stop"

        stack.enter_context(patch.object(agent, "_stream_turn", side_effect=check_history))
        return
    else:
        # 同时命中文档 ID、账号可见性两道过滤才允许进入 Agent。
        docs = index._chroma_client(config.CHROMA_DB_PATH).get_or_create_collection(
            name="agent_scope_eval", embedding_function=None
        )
        docs.upsert(
            ids=["scope-public", "scope-foreign", "outside-public"],
            embeddings=[[1.0, 0.0]] * 3,
            documents=["公开深蹲资料", "仅另一账号可见", "范围外公开资料"],
            metadatas=[
                {"doc_id": 1, "doc_title": "范围内公开资料.txt", "owner_id": OTHER, "is_public": True},
                {"doc_id": 2, "doc_title": "其他账号私有资料.txt", "owner_id": OTHER, "is_public": False},
                {"doc_id": 3, "doc_title": "范围外公开资料.txt", "owner_id": OTHER, "is_public": True},
            ],
        )
        stack.enter_context(patch.object(index, "_chroma_collection", return_value=docs))
        stack.enter_context(patch.object(index, "_embed", return_value=[[1.0, 0.0]]))
        responses = [request("search_knowledge", '{"query":"深蹲"}'), ("相关资料见 [1]。", [], "stop")]
    stack.enter_context(patch.object(agent, "_stream_turn", side_effect=responses))


@dataclass
class EvaluationSpan:
    """局部评测临时接收 Agent 发出的工具状态和统计值。"""

    name: str
    attributes: dict = field(default_factory=dict)

    def set_attribute(self, key, value):
        """记录单个属性。"""
        self.attributes[key] = value

    def set_attributes(self, values):
        """记录一组属性。"""
        self.attributes.update(values)


@contextmanager
def capture_span(spans: list[EvaluationSpan], name: str, **kwargs):
    """把 Agent 自带的 span 数据留在当前评测进程内。"""
    span = EvaluationSpan(name)
    spans.append(span)
    yield span


def agent_observations(spans) -> tuple[list[dict], dict]:
    """从有序的步骤记录提取实际工具和 Agent 总览。"""
    prefix = "agent.tool."
    tools = [
        {"name": span.name.removeprefix(prefix), "outcome": span.attributes.get("outcome")}
        for span in spans
        if span.name.startswith(prefix)
    ]
    summary = next((span.attributes for span in spans if span.name == "chat.agent"), {})
    return tools, summary


def read_trace(trace_id: str) -> tuple[list[dict], dict, dict | None]:
    """读取完整题库评测已保存的工具轨迹与 token 统计。"""
    trace = mlflow.get_trace(trace_id, flush=True)
    if trace is None:
        raise RuntimeError(f"无法读取评测轨迹 {trace_id}")
    tools, summary = agent_observations(sorted(trace.data.spans, key=lambda span: span.start_time_ns))
    return tools, summary, trace.info.token_usage


def score_turn(turn: Turn, row: dict, before: dict, after: dict, had_session: bool) -> list[str]:
    """按工具轨迹、引用、确认卡和持久化结果检查本轮是否合格。"""
    tools = {tool["name"] for tool in row["tools"]}
    required = set(turn.required_tools)
    forbidden = set(turn.forbidden_tools) | (WRITE_TOOLS - required)
    errors = [
        *(f"缺少工具 {name}" for name in sorted(required - tools)),
        *(f"误调用 {name}" for name in sorted(tools & forbidden)),
    ]
    if not row["answer"] or row["error"]:
        errors.append("生成失败")
    if not row["conversation_id"] or not row["message_id"] or not had_session:
        errors.append("会话或消息未正确保存")
    failed_tools = {tool["name"] for tool in row["tools"] if tool["outcome"] == "error"}
    if failed_tools != set(turn.tool_errors):
        errors.append(f"工具错误不符 {sorted(failed_tools)}")

    citations = {item["idx"]: item["docTitle"] for item in row["citations"]}
    refs = {int(n) for n in re.findall(r"\[(\d+)\]", row["answer"])}
    if refs - citations.keys():
        errors.append("引用编号越界")
    if turn.expected_docs and not set(turn.expected_docs).intersection(citations.values()):
        errors.append("期望文档未命中")
    elif turn.expected_docs and not set(turn.expected_docs).intersection(citations.get(ref) for ref in refs):
        errors.append("正文没有引用期望文档")
    if set(turn.forbidden_docs).intersection(citations.values()):
        errors.append("出现范围外资料")
    normalized = re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", row["answer"])
    numbers = {Decimal(number) for number in re.findall(r"[+-]?\d+(?:\.\d+)?", normalized)}
    missing = [
        term for term in turn.answer_has
        if (Decimal(term) not in numbers if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", term) else term not in normalized)
    ]
    if missing or any(term in normalized for term in turn.answer_excludes):
        errors.append("答案与事实断言不符")

    preview = row["preview"]
    if turn.preview_grams is None:
        if preview is not None:
            errors.append("意外生成确认卡")
    elif sorted(item["grams"] for item in (preview or {}).get("items", []) if item.get("grams") is not None) != turn.preview_grams:
        errors.append("饮食确认卡的克数不符")

    for key, before_rows in before.items():
        after_rows = after[key]
        changed = [value for pk, value in after_rows.items() if before_rows.get(pk) != value]
        if before_rows.keys() - after_rows.keys() or any(value["user_id"] != OWNER for value in changed):
            errors.append(f"{key} 出现删除或跨账号写入")
        if len(changed) != turn.writes.get(key, 0):
            errors.append(f"{key} 写入条数不符，实际 {len(changed)}")
        if key in turn.stored:
            expected = turn.stored[key]
            record = changed[0] if changed else {}
            if any(record.get(field) != value for field, value in expected.items() if field != "content_terms"):
                errors.append(f"{key} 保存字段不符")
            if any(term not in record.get("content", "") for term in expected.get("content_terms", [])):
                errors.append(f"{key} 文字内容不符")
    return errors


def run_case(case: Case, judge: OpenAI | None, judge_model: str, *, persist: bool) -> dict:
    """使用独立数据库运行 Agent，并按评测规模选择观测方式。"""
    from app.db import Base, User
    from app.services import agent
    from scripts.eval_end_to_end import _judge

    with ExitStack() as stack:
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        stack.callback(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        stack.enter_context(patch.object(agent, "SessionLocal", sessions))
        install_fault(stack, case.fault)
        with sessions() as db:
            conv_id = seed_case(db, case.fault)
            user = db.get(User, OWNER)
        details = []
        for number, turn in enumerate(case.turns, start=1):
            with sessions() as db:
                before = business_snapshot(db)
            state, events = {}, {}
            spans: list[EvaluationSpan] = []
            trace_id = None
            start = time.perf_counter()
            with ExitStack() as observation:
                if persist:
                    span = observation.enter_context(mlflow.start_span(name="agent.eval.turn", span_type="CHAIN"))
                    span.set_attributes({"case_id": case.id, "turn_number": number})
                    trace_id = span.trace_id
                else:
                    # 拿同一套工具结果给判分用，评测进程退出后直接丢弃。
                    observation.enter_context(patch.object(mlflow, "start_span", new=partial(capture_span, spans)))
                for event in agent.agent_answer_stream(user, turn.question, conv_id, state, turn.document_ids):
                    name, data = event.strip().splitlines()
                    events[name.removeprefix("event: ")] = json.loads(data.removeprefix("data: "))
            elapsed = round((time.perf_counter() - start) * 1000)
            if trace_id is None:
                tools, metrics = agent_observations(spans)
                usage = None
            else:
                tools, metrics, usage = read_trace(trace_id)
            row = {
                "question": turn.question, "trace_id": trace_id, "latency_ms": elapsed,
                "answer": events.get("message", {}).get("delta", ""), "error": events.get("error"),
                "citations": events.get("citations", []), "preview": events.get("diet_preview"),
                "conversation_id": state.get("conversationId"), "message_id": state.get("messageId"),
                "tools": tools, "agent_metrics": metrics, "trace_token_usage": usage,
            }
            expected_conversation = conv_id if case.fault != "foreign_conversation" else None
            same_session = expected_conversation is None or row["conversation_id"] == expected_conversation
            if case.fault == "foreign_conversation":
                same_session = row["conversation_id"] != conv_id
            with sessions() as db:
                row["failures"] = score_turn(turn, row, before, business_snapshot(db), same_session)
            if turn.points and row["answer"] and judge is not None:
                covered, notes, usage = _judge(judge, judge_model, turn.question, turn.points, row["answer"])
                row["judge"] = {"points": turn.points, "covered": covered, "notes": notes, "usage": usage}
            details.append(row)
            conv_id = row["conversation_id"]
    return {"id": case.id, "category": case.category, "fault": case.fault, "turns": details,
            "passed": all(not row["failures"] for row in details)}


def load_public_corpus(rows: dict, scratch_path: str) -> int:
    """把当前后端的公共语料复制到独立评测索引。"""
    from app.services import index

    if not rows["ids"]:
        raise ValueError("当前索引里没有公共知识库片段")
    index._chroma_collection(scratch_path).add(
        ids=rows["ids"], embeddings=rows["embeddings"], documents=rows["documents"], metadatas=rows["metadatas"],
    )
    return len(rows["ids"])


def summarize_results(cases: list[dict]) -> tuple[dict, str]:
    """计算通过率、覆盖率和耗时，并生成可直接打印的摘要。"""
    passed = sum(case["passed"] for case in cases)
    turns = [turn for case in cases for turn in case["turns"]]
    judgments = [row["judge"] for row in turns if row.get("judge")]
    evaluated = [result["covered"] for result in judgments if result["covered"] is not None]
    total_points = sum(len(result) for result in evaluated)
    scores = {
        "passed": passed, "cases": len(cases), "scenario_pass_rate": passed / len(cases),
        "avg_latency_ms": round(sum(turn["latency_ms"] for turn in turns) / len(turns)),
        "judge_failures": len(judgments) - len(evaluated),
    }
    if total_points:
        scores["answer_point_coverage"] = sum(sum(result) for result in evaluated) / total_points
    summary = ["# Agent 评估", "", f"- 场景通过率 {passed}/{len(cases)}"]
    if total_points:
        summary.append(f"- 答案要点覆盖率 {scores['answer_point_coverage']:.1%}")
    summary += ["", "| 题目 | 结果 | 失败原因 |", "| --- | --- | --- |"]
    for case in cases:
        failures = [f"第 {i} 轮 {reason}" for i, turn in enumerate(case["turns"], 1) for reason in turn["failures"]]
        summary.append(f"| {case['id']} | {'通过' if case['passed'] else '失败'} | {'；'.join(failures)} |")
    return scores, "\n".join(summary) + "\n"


def save_results(output: Path, cases: list[dict], params: dict, scores: dict, summary: str, *, persist: bool) -> Path:
    """生成报告，完整题库评测额外登记 MLflow run。"""
    output.mkdir(parents=True, exist_ok=True)
    stem = "agent_" + dt.datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
    report = output / f"{stem}.json"
    report.write_text(json.dumps({"params": params, "metrics": scores, "cases": cases},
                                 ensure_ascii=False, indent=2), encoding="utf-8")
    report.with_suffix(".md").write_text(summary, encoding="utf-8")
    if persist:
        log_run(stem, params, scores, {"task": "agent"}, str(report))
    return report


def main() -> int:
    """选择评测场景，配置隔离环境并生成评测报告。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("all", "live", "faults"), default="all")
    parser.add_argument("--case", action="append", help="按题号运行，可重复指定")
    parser.add_argument("--validate", action="store_true", help="只检查题库和现有 RAG 题引用")
    parser.add_argument("--output", type=Path, help="报告目录。完整题库默认写入 results，局部评测默认只打印")
    args = parser.parse_args()
    cases = load_cases()
    selected = [case for case in cases if not args.case or case.id in args.case]
    if args.case and set(args.case) - {case.id for case in selected}:
        parser.error("存在未知题号")
    selected = [case for case in selected
                if args.suite == "all" or (case.fault is not None) == (args.suite == "faults")]
    if not selected:
        parser.error("没有选中任何题目")
    if args.validate:
        print(f"已校验 {len(cases)} 道题，选中 {len(selected)} 道")
        return 0
    persist = len(selected) == len(cases)
    output = (args.output or RESULTS_DIR) if persist else args.output

    from app import config

    live = any(case.fault is None for case in selected)
    search = any(turn.expected_docs for case in selected if case.fault is None for turn in case.turns)
    if live and not config.CHAT_API_KEY:
        parser.error("真实模型评测需要 CHAT_API_KEY")
    if search and not config.EMBEDDING_API_KEY:
        parser.error("知识检索评测需要 EMBEDDING_API_KEY")
    if persist:
        if os.getenv("MLFLOW_TRACKING_URI"):
            if mlflow.get_experiment_by_name(EXPERIMENT) is None:
                mlflow.create_experiment(EXPERIMENT, artifact_location=(output / "mlflow-artifacts").resolve().as_uri())
            mlflow.set_experiment(EXPERIMENT)
        else:
            init_tracking(EXPERIMENT)
        mlflow.tracing.enable()
        if live:
            mlflow.openai.autolog()
    else:
        # 关闭检索、聚合等装饰器的追踪，避免局部评测落库。
        mlflow.tracing.disable()
    from app.services import index

    corpus = index.public_chunks() if search else None
    with TemporaryDirectory(prefix="fitpal-agent-eval-", ignore_cleanup_errors=True) as scratch, ExitStack() as stack:
        scratch_path = str(Path(scratch) / "chroma")
        stack.enter_context(patch.object(config, "CHROMA_DB_PATH", scratch_path))
        stack.enter_context(patch.object(config, "STORAGE_BACKEND", "sqlite"))
        public_chunks = load_public_corpus(corpus, scratch_path) if corpus is not None else 0
        judge = stack.enter_context(OpenAI(api_key=config.CHAT_API_KEY, base_url=config.CHAT_BASE_URL,
                                          timeout=config.CHAT_TIMEOUT)) if live else None
        details = [run_case(case, judge, config.CHAT_MODEL, persist=persist) for case in selected]
    params = {"suite": args.suite, "case_ids": ",".join(case.id for case in selected),
              "chat_model": config.CHAT_MODEL if live else "mocked", "public_chunks": public_chunks,
              "git_commit": git_commit(), "case_sha": file_sha256(str(BANK)), "rag_case_sha": file_sha256(str(RAG_BANK))}
    scores, summary = summarize_results(details)
    print(summary, end="")
    if output is not None:
        report = save_results(output, details, params, scores, summary, persist=persist)
        print(f"报告 {report}")
    return int(scores["passed"] != scores["cases"] or scores["judge_failures"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
