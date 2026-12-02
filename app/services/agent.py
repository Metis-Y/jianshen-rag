"""Agent 问答：固定读（检索 + 聚合）→ 模型调用业务工具或直接回答。

检索与聚合不再作为工具暴露给模型，由本层固定调用：先检索得到【资料】块、再聚合得到
【我的数据】块，拼进首条 user 消息。工具支持保存记录和生成饮食营养确认草稿。
多轮循环里，本轮有 tool_calls 就执行并继续，否则本轮正文即
最终答案（只生成一次，不二次流式）。

共享的 SSE 帧、系统提示词、数据块渲染、落库从 rag.py 复用；异常降级回固定管道。
"""
import datetime as dt
import json
import logging
from typing import Iterator

from openai import OpenAI

from app import config
from app.db import SessionLocal, User
from app.repositories.summary import summarize
from app.services import index, tools
from app.services.rag import (
    _SYSTEM_PROMPT,
    _materials_block,
    _my_data_block,
    _persist,
    answer_stream,
    sse,
)

log = logging.getLogger("app")

# 追加到系统提示词之后的写工具说明（轮数上限与 _MAX_ROUNDS 保持一致）
_AGENT_TOOL_HINT = (
    "你可以调用写工具帮用户记录：log_workout 记训练、log_metric 记体重/睡眠/酸痛、"
    "log_diet 记饮食、set_goal 改目标/忌口/目标体重/力量目标。"
    "用户要求计算某餐营养或记录包含份量的饮食，用 preview_diet 生成确认草稿，勿再调用 log_diet。"
    "只有用户明确要记录或改目标时才调用写工具；其它问题直接用上面的资料与数据回答。"
)

# 工具循环轮数上限：超过后强制生成最终回答
_MAX_ROUNDS = 5


def _stream_turn(client: OpenAI, messages: list[dict]) -> tuple[str, list[dict], str | None]:
    """流式跑一轮：攒正文 + 拼工具调用片段；返回 (正文, 工具调用列表, finish_reason)。"""
    stream = client.chat.completions.create(
        model=config.CHAT_MODEL,
        messages=messages,
        tools=tools.TOOL_SCHEMAS,
        stream=True,
        max_tokens=config.AGENT_MAX_OUTPUT_TOKENS,
        extra_body={"thinking": {"type": config.CHAT_THINKING}} if config.CHAT_THINKING else None,
    )
    text = ""
    finish: str | None = None
    calls: dict[int, dict] = {}
    for chunk in stream:
        if not chunk.choices:
            continue
        choice = chunk.choices[0]
        if choice.finish_reason:
            finish = choice.finish_reason
        delta = choice.delta
        if delta.content:
            text += delta.content
        for tc in delta.tool_calls or []:
            slot = calls.setdefault(tc.index or 0, {"id": "", "name": "", "args": ""})
            if tc.id:
                slot["id"] = tc.id
            if tc.function and tc.function.name:
                slot["name"] = tc.function.name
            if tc.function and tc.function.arguments:
                slot["args"] += tc.function.arguments
    return text, [calls[i] for i in sorted(calls)], finish


def agent_answer_stream(
    user: User,
    question: str,
    conversation_id: int | None = None,
    state: dict | None = None,
    document_ids: list[int] | None = None,
) -> Iterator[str]:
    state = state if state is not None else {}
    state["errored"] = False
    db = SessionLocal()
    try:
        if not config.CHAT_API_KEY:
            state["errored"] = True
            yield sse("error", {"message": "CHAT_API_KEY 未配置"})
            return

        # 1) 固定读：检索 + 聚合（不经过模型）
        try:
            chunks = index.retrieve(user.id, question, document_ids=document_ids)
        except Exception:
            log.exception("写模式检索失败 user=%s", user.id)
            state["errored"] = True
            yield sse("error", {"message": "检索服务异常，请稍后重试"})
            return
        snap = summarize(db, user.id)

        citations = [
            {
                "idx": i,
                "docTitle": c["doc_title"],
                "source": c["source"],
                "text": (c["text"] or "")[:80],
            }
            for i, c in enumerate(chunks, start=1)
        ]

        # 2) Prompt 组装（与固定管道同款双块 + 问题）
        blocks: list[str] = []
        if chunks:
            blocks.append(_materials_block(chunks))
        my_data = _my_data_block(snap)
        if my_data:
            blocks.append(f"【我的数据】\n{my_data}")
        prompt = "\n\n".join(blocks + [f"问题：{question}"]) if blocks else question

        # 注入今日日期，让模型能正确填"昨天/前天"的 date
        today = dt.date.today().isoformat()
        messages = [
            {"role": "system", "content": _SYSTEM_PROMPT + _AGENT_TOOL_HINT + f"（今天是 {today}）"},
            {"role": "user", "content": prompt},
        ]

        client = OpenAI(
            api_key=config.CHAT_API_KEY,
            base_url=config.CHAT_BASE_URL,
            timeout=config.CHAT_TIMEOUT,
        )

        # 3) 写工具循环：本轮无 tool_calls 即最终答案
        final_text = ""
        diet_result = None
        try:
            for _ in range(_MAX_ROUNDS):
                turn_text, tool_calls, finish = _stream_turn(client, messages)
                if not tool_calls:
                    final_text = turn_text
                    break
                if finish == "length":
                    # 被 max_tokens 截断：工具调用不可靠，放弃本轮，转兜底最终生成
                    final_text = ""
                    break

                for i, c in enumerate(tool_calls):
                    c["_cid"] = c["id"] or f"call_{i}"
                has_diet_preview = any(call["name"] == "preview_diet" for call in tool_calls)
                messages.append(
                    {
                        "role": "assistant",
                        "content": turn_text or None,
                        "tool_calls": [
                            {
                                "id": c["_cid"],
                                "type": "function",
                                "function": {"name": c["name"], "arguments": c["args"]},
                            }
                            for c in tool_calls
                        ],
                    }
                )
                for c in tool_calls:
                    args = json.loads(c["args"] or "{}")
                    if c["name"] == "preview_diet":
                        if diet_result is None:
                            args["content"] = question
                            diet_result = tools.execute(user, db, "preview_diet", args, document_ids)
                            if diet_result.get("data"):
                                yield sse("diet_preview", diet_result["data"]["dietPreview"])
                        result = diet_result
                    elif c["name"] == "log_diet" and (has_diet_preview or diet_result is not None):
                        result = {"data": {"message": "本餐由用户通过营养草稿确认保存。"}}
                    else:
                        result = tools.execute(user, db, c["name"], args, document_ids)
                    content = (
                        result["data"]["message"]
                        if result.get("data")
                        else f"工具执行失败：{result.get('error')}"
                    )
                    messages.append({"role": "tool", "tool_call_id": c["_cid"], "content": content})
                if has_diet_preview and all(call["name"] in ("preview_diet", "log_diet") for call in tool_calls):
                    final_text = diet_result["data"]["message"] if diet_result.get("data") else diet_result["error"]
                    break
        except Exception:
            log.warning("写工具循环失败，降级固定管道 user=%s", user.id)
            yield from answer_stream(user, question, document_ids, conversation_id, state)
            return

        yield sse("citations", citations)

        # 多轮一直在调工具、始终没给正文时，强制生成一次兜底答案
        if not final_text:
            try:
                resp = client.chat.completions.create(
                    model=config.CHAT_MODEL,
                    messages=messages,
                    tools=tools.TOOL_SCHEMAS,
                    tool_choice="none",
                    stream=False,
                    max_tokens=config.AGENT_MAX_OUTPUT_TOKENS,
                    extra_body={"thinking": {"type": config.CHAT_THINKING}} if config.CHAT_THINKING else None,
                )
                final_text = resp.choices[0].message.content or ""
            except Exception:
                log.exception("写模式兜底生成失败 user=%s", user.id)
                state["errored"] = True
                yield sse("error", {"message": "回答生成失败，请重试"})
                return

        yield sse("message", {"delta": final_text})

        try:
            conv_id, msg_id = _persist(db, user.id, question, final_text, citations, conversation_id)
            state["conversationId"] = conv_id
            state["messageId"] = msg_id
        except Exception:
            log.exception("问答落库失败 user=%s", user.id)
            state["conversationId"] = None
            state["messageId"] = None
    finally:
        db.close()
