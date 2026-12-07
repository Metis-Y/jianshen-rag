"""请求/响应模型（docs/05 契约的载体）。"""
import datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=64)


class LoginIn(RegisterIn):
    pass


class TokenOut(BaseModel):
    token: str
    exp: int


class UserOut(BaseModel):
    id: int
    username: str


class MeOut(BaseModel):
    id: int
    username: str
    goal: str | None = None
    allergies: list = []


# ---------- 记录：训练 / 体征 / 饮食 ----------


class ExerciseIn(BaseModel):
    """单个动作：name 必填；weight/sets/reps 可选正整数，三项齐全才计入训练量。"""

    name: str = Field(min_length=1, max_length=100)
    weight: float | None = Field(default=None, gt=0)
    sets: int | None = Field(default=None, ge=1)
    reps: int | None = Field(default=None, ge=1)


class WorkoutIn(BaseModel):
    date: datetime.date
    exercises: list[ExerciseIn] = Field(min_length=1)
    note: str | None = Field(default=None, max_length=500)


class MetricIn(BaseModel):
    """体重、体脂、睡眠和酸痛均可独立记录。"""

    model_config = ConfigDict(populate_by_name=True)

    date: datetime.date
    weight: float | None = Field(default=None, gt=0)
    body_fat: float | None = Field(default=None, gt=0, alias="bodyFat")
    sleep_hours: float | None = Field(default=None, ge=0, alias="sleepHours")
    soreness: int | None = Field(default=None, ge=1, le=5)

    @model_validator(mode="after")
    def require_measurement(self) -> Self:
        values = (self.weight, self.body_fat, self.sleep_hours, self.soreness)
        if all(value is None for value in values):
            raise ValueError("至少填写体重、体脂、睡眠、酸痛中的一项")
        return self


class DietItemIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    item_id: int | None = Field(default=None, alias="itemId", gt=0)
    food_id: str | None = Field(default=None, alias="foodId", min_length=1, max_length=64)
    name: str | None = Field(default=None, max_length=100)
    grams: float = Field(gt=0, le=10000, allow_inf_nan=False)
    kcal: float | None = Field(default=None, ge=0, le=90000, allow_inf_nan=False)
    protein_g: float | None = Field(default=None, alias="proteinG", ge=0, le=10000, allow_inf_nan=False)

    @model_validator(mode="after")
    def require_food(self) -> Self:
        if self.food_id is None and not (self.name or "").strip():
            raise ValueError("请填写食物名或选择食物库条目")
        return self


class DietPreviewIn(BaseModel):
    date: datetime.date
    meal: str | None = Field(default=None, max_length=16)   # 前端必选餐次，接口允许旧客户端省略
    content: str = Field(min_length=1, max_length=2000)


class DietIn(DietPreviewIn):
    model_config = ConfigDict(populate_by_name=True)

    content: str = Field(default="", max_length=2000)
    avoid: list[str] | None = None   # 历史兼容字段，前端表单已不提交
    items: list[DietItemIn] | None = Field(default=None, max_length=20)
    request_id: UUID | None = Field(default=None, alias="requestId")

    @model_validator(mode="after")
    def require_diet_content(self) -> Self:
        if not self.content.strip() and not self.items:
            raise ValueError("请填写饮食描述或添加食物明细")
        return self


class StrengthGoalIn(BaseModel):
    """单条力量目标：动作名（如深蹲、卧推）+ 目标重量 kg。"""

    name: str = Field(min_length=1, max_length=16)
    value: float = Field(gt=0)


class PreferenceIn(BaseModel):
    """PUT 整体覆盖：字段均可选，缺省即清空。
    目标里程碑：targetWeight 目标体重；strengthGoals 力量目标列表（可多条、可增删）。"""

    model_config = ConfigDict(populate_by_name=True)

    goal: str | None = Field(default=None, max_length=32)
    allergies: list[str] | None = None
    target_weight: float | None = Field(default=None, gt=0, alias="targetWeight")
    strength_goals: list[StrengthGoalIn] | None = Field(default=None, max_length=10, alias="strengthGoals")


# ---------- 问答（docs/API.md 第 5、6 节） ----------


class ChatIn(BaseModel):
    """POST /api/chat：documentIds 限定检索范围；conversationId 不传则新建会话。"""

    model_config = ConfigDict(populate_by_name=True)

    question: str = Field(min_length=1, max_length=2000)
    conversation_id: int | None = Field(default=None, alias="conversationId")
    document_ids: list[int] | None = Field(default=None, alias="documentIds")


class FeedbackIn(BaseModel):
    """POST /api/messages/{id}/feedback 入参：true 有帮助 / false 没帮助 / null 取消。"""

    positive: bool | None = None
