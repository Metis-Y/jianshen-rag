"""Agent 工具注册中心：检索资料、保存记录与更新偏好。

新增一个工具只需两步：
1. 在 TOOL_SCHEMAS 登记 function 定义（模型看到的）；
2. 登记参数模型和执行函数。写工具登记到 _WRITE_TOOLS，支持在同一请求内复用回执。

执行函数统一返回 {"data": {"message": "..."}} 或 {"error": "..."}。
检索结果还会携带原始切片，由 Agent 为本轮引用编号。
"""
import logging
from datetime import date

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.db import Preference
from app.repositories import records, users
from app.schemas import DietIn, DietPreviewIn, MetricIn, WorkoutIn
from app.services import index, nutrition, records as record_service

log = logging.getLogger("app")


class StrengthGoalIn(BaseModel):
    name: str = Field(min_length=1, max_length=16)
    value: float = Field(gt=0)


class SetGoalArgs(BaseModel):
    """偏好部分更新：只回填模型提供的字段，缺省保持原值。"""

    goal: str | None = Field(default=None, max_length=32)  # 增肌/减脂/维持
    allergies: list[str] | None = None
    target_weight: float | None = Field(default=None, gt=0)
    strength_goals: list[StrengthGoalIn] | None = None


class KnowledgeSearchArgs(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    query: str = Field(min_length=1, max_length=400, description="包含完整主题、可独立检索的查询")


TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "检索本人资料和公共健身知识库，回答训练原理、方法、计划或要求引用资料的问题。"
                           "追问时把主题和指代补进查询，检索范围由应用控制。",
            "parameters": KnowledgeSearchArgs.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_workout",
            "description": "记录一次训练：动作列表（name 必填；weight/sets/reps 可选，三项齐全才计入训练量）。date 用 YYYY-MM-DD，省略记今天。",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "训练日期 YYYY-MM-DD，省略=今天"},
                    "exercises": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "description": "动作名，如 深蹲/卧推"},
                                "weight": {"type": "number", "description": "重量 kg"},
                                "sets": {"type": "integer", "description": "组数"},
                                "reps": {"type": "integer", "description": "每组次数"},
                            },
                            "required": ["name"],
                        },
                    },
                    "note": {"type": "string", "description": "训练感受（可选）"},
                },
                "required": ["exercises"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_metric",
            "description": "记录体征：体重(kg)/睡眠(小时)/酸痛(1-5)/体脂(%)，至少填一项。date 用 YYYY-MM-DD，省略记今天。",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "日期 YYYY-MM-DD，省略=今天"},
                    "weight": {"type": "number", "description": "体重 kg"},
                    "sleep_hours": {"type": "number", "description": "睡眠时长 小时"},
                    "soreness": {"type": "integer", "description": "酸痛度 1-5"},
                    "body_fat": {"type": "number", "description": "体脂率 %"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_diet",
            "description": "记录一餐饮食。date 用 YYYY-MM-DD，省略记今天；meal 为 早餐/午餐/晚餐/夜宵（可选）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "日期 YYYY-MM-DD，省略=今天"},
                    "meal": {"type": "string", "description": "早餐/午餐/晚餐/夜宵，可选；宵夜写成夜宵"},
                    "content": {"type": "string", "description": "吃了什么"},
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "preview_diet",
            "description": "生成饮食营养确认卡片。用户要求记录包含食物份量的饮食或计算这一餐营养时使用。仅预览，由用户确认保存。",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "饮食日期 YYYY-MM-DD，省略=今天"},
                    "meal": {"type": "string", "description": "餐次，如 早餐/午餐/晚餐/夜宵，可选；宵夜写成夜宵"},
                    "content": {"type": "string", "description": "逐字保留用户的食物描述、份量、生熟和做法"},
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_goal",
            "description": "更新长期目标与偏好：goal=增肌/减脂/维持；allergies=忌口列表；target_weight=目标体重kg；strength_goals=力量目标列表（动作名+目标重量kg）。只回填用户明确提到的字段。",
            "parameters": {
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "enum": ["增肌", "减脂", "维持"]},
                    "allergies": {"type": "array", "items": {"type": "string"}},
                    "target_weight": {"type": "number", "description": "目标体重 kg"},
                    "strength_goals": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "description": "动作名"},
                                "value": {"type": "number", "description": "目标重量 kg"},
                            },
                            "required": ["name", "value"],
                        },
                    },
                },
                "required": [],
            },
        },
    },
]


def _with_record_date(args: dict, today: date | None) -> dict:
    """给省略日期的工具请求补上今天，沿用用户明确填写的日期。"""
    return {**args, "date": args.get("date") or today or date.today()}


def _search_knowledge(user, db, body: KnowledgeSearchArgs, document_ids=None) -> dict:
    """返回用户有权访问的资料切片。"""
    # 范围取自已认证请求，模型只能提供检索词。
    chunks = index.retrieve(user.id, body.query, document_ids=document_ids)
    return {"data": {"message": f"检索到 {len(chunks)} 条资料片段", "chunks": chunks}}


def _log_workout(user, db, body: WorkoutIn, document_ids=None) -> dict:
    """保存一笔训练，并返回包含训练量的确认消息。"""
    # 聊天和记录页复用同一个训练保存服务。
    row = record_service.save_workout(db, user.id, body)
    volume = records.exercise_volume(row.exercises)
    message = f"已记录 {row.date.isoformat()} 训练（{len(row.exercises)} 个动作，训练量 {volume}kg）"
    return {"data": {"message": message}}


def _log_metric(user, db, body: MetricIn, document_ids=None) -> dict:
    """保存体征，并在确认消息里列出实际写入的指标。"""
    row = record_service.save_metric(db, user.id, body)
    parts = []
    if row.weight is not None:
        parts.append(f"体重 {row.weight}kg")
    if row.sleep_hours is not None:
        parts.append(f"睡眠 {row.sleep_hours}h")
    if row.soreness is not None:
        parts.append(f"酸痛 {row.soreness}/5")
    if row.body_fat is not None:
        parts.append(f"体脂 {row.body_fat}%")
    return {"data": {"message": f"已记录 {row.date.isoformat()} 体征：" + "、".join(parts)}}


def _log_diet(user, db, plain: DietPreviewIn, document_ids=None) -> dict:
    """保存纯文字饮食，返回日期、餐次和记录摘要。"""
    # 转成饮食保存服务使用的入参，文字内容也走统一写入路径。
    body = DietIn.model_validate(plain.model_dump())
    row = record_service.save_diet(db, user.id, body)
    meal_txt = f"（{row.meal}）" if row.meal else ""
    return {"data": {"message": f"已记录 {row.date.isoformat()}{meal_txt} 饮食：{row.content[:60]}"}}


def _preview_diet(user, db, body: DietPreviewIn, document_ids=None) -> dict:
    """生成需要用户确认的饮食草稿。"""
    try:
        # 复用饮食表单的营养预览服务，返回确认卡所需的数据。
        draft = nutrition.preview_meal(db, body)
    except HTTPException as exc:
        return {"error": str(exc.detail)}
    return {"data": {"message": "已生成营养预览，请打开卡片确认食物和份量。", "dietPreview": draft}}


def _set_goal(user, db, p: SetGoalArgs, document_ids=None) -> dict:
    """按本轮提供的字段更新用户目标与偏好。"""
    pref = users.get_preference(db, user.id)
    if pref is None:
        pref = Preference(user_id=user.id)
        db.add(pref)
    changed = []
    if p.goal is not None:
        pref.goal = p.goal
        changed.append("目标")
    if p.allergies is not None:
        pref.allergies = p.allergies
        changed.append("忌口")
    # 从已有目标开始合并，保留本轮未提供的目标项。
    targets = dict(pref.targets or {})
    if p.target_weight is not None:
        targets["weight"] = p.target_weight
        changed.append("目标体重")
    if p.strength_goals is not None:
        targets["strength"] = [{"name": g.name.strip(), "value": g.value} for g in p.strength_goals]
        changed.append("力量目标")
    pref.targets = targets
    db.commit()
    if not changed:
        return {"data": {"message": "未识别到可更新的目标字段"}}
    return {"data": {"message": "已更新偏好：" + "、".join(changed)}}


_WRITE_TOOLS = {
    "log_workout": (WorkoutIn, _log_workout),
    "log_metric": (MetricIn, _log_metric),
    "log_diet": (DietPreviewIn, _log_diet),
    "set_goal": (SetGoalArgs, _set_goal),
}

_EXECUTORS = {
    **_WRITE_TOOLS,
    "search_knowledge": (KnowledgeSearchArgs, _search_knowledge),
    "preview_diet": (DietPreviewIn, _preview_diet),
}


def execute(
    user, db, name: str, args: dict, document_ids: list[int] | None = None, *,
    today: date | None = None, write_receipts: dict[str, str] | None = None,
) -> dict:
    """校验并执行工具。可在当前请求内复用相同写入的成功回执。"""
    entry = _EXECUTORS.get(name)
    if entry is None:
        return {"error": f"未知工具：{name}"}
    schema, handler = entry
    try:
        values = args or {}
        if "date" in schema.model_fields:
            values = _with_record_date(values, today)
        body = schema.model_validate(values)

        if write_receipts is None or name not in _WRITE_TOOLS:
            return handler(user, db, body, document_ids)

        key = f"{name}:{body.model_dump_json()}"
        if key in write_receipts:
            return {"data": {"message": write_receipts[key]}}
        result = handler(user, db, body, document_ids)
        if result.get("data"):
            write_receipts[key] = result["data"]["message"]
        return result
    except ValidationError as exc:
        return {"error": f"参数错误：{exc}"}
    except Exception:
        db.rollback()
        log.exception("工具 %s 执行失败", name)
        return {"error": "工具执行失败，请稍后重试"}
