"""SQLAlchemy 业务模型和应用会话。"""
import datetime as dt
from datetime import datetime

from sqlalchemy import (
    JSON, CheckConstraint, ForeignKey, Index, String, Text, UniqueConstraint, text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from app.storage import create_app_engine

engine = create_app_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)


class Preference(Base):
    """用户长期档案：目标 + 忌口。一人一行。"""

    __tablename__ = "preference"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    goal: Mapped[str | None] = mapped_column(String(32), default=None)   # 减脂/增肌/维持
    allergies: Mapped[list] = mapped_column(JSON, default=list)          # ["牛奶", ...]
    targets: Mapped[dict] = mapped_column(JSON, default=dict)            # {"weight": 目标体重kg, "strength": [{"name","value"}]}（力量目标可多条）
    updated_at: Mapped[datetime] = mapped_column(default=datetime.now, onupdate=datetime.now)


class Document(Base):
    """训练计划/营养资料等文档（状态机：PROCESSING → READY / FAILED / DELETED）。"""

    __tablename__ = "document"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    filename: Mapped[str] = mapped_column(String(255))
    file_md5: Mapped[str] = mapped_column(String(32), index=True)
    size_bytes: Mapped[int] = mapped_column(default=0)
    category: Mapped[str] = mapped_column(String(16), default="other")   # plan / diet / other
    is_public: Mapped[bool] = mapped_column(default=False, index=True)   # True=公共知识库，全体用户可检索
    status: Mapped[str] = mapped_column(String(16), default="PROCESSING")
    fail_reason: Mapped[str | None] = mapped_column(String(500), default=None)
    chunk_count: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(default=datetime.now, onupdate=datetime.now)


class WorkoutLog(Base):
    """一次训练记录。exercises 保留给旧版读取，动作和组次以明细表为准。"""

    __tablename__ = "workout_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    date: Mapped[dt.date] = mapped_column(index=True)
    exercises: Mapped[list] = mapped_column(JSON, default=list)
    note: Mapped[str | None] = mapped_column(String(500), default=None)   # 感受
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    details: Mapped[list["WorkoutExercise"]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="WorkoutExercise.position"
    )


class Exercise(Base):
    """同一用户的动作标识，供训练和力量目标引用。"""

    __tablename__ = "exercise"
    __table_args__ = (UniqueConstraint("user_id", "key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    key: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(100))


class WorkoutExercise(Base):
    __tablename__ = "workout_exercise"

    id: Mapped[int] = mapped_column(primary_key=True)
    workout_id: Mapped[int] = mapped_column(ForeignKey("workout_log.id", ondelete="CASCADE"), index=True)
    exercise_id: Mapped[int] = mapped_column(ForeignKey("exercise.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    position: Mapped[int]
    groups: Mapped[list["WorkoutSetGroup"]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="WorkoutSetGroup.position"
    )


class WorkoutSetGroup(Base):
    __tablename__ = "workout_set_group"
    __table_args__ = (
        CheckConstraint("weight >= 0"), CheckConstraint("sets > 0"), CheckConstraint("reps > 0"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    workout_exercise_id: Mapped[int] = mapped_column(ForeignKey("workout_exercise.id", ondelete="CASCADE"), index=True)
    position: Mapped[int]
    weight: Mapped[float | None]
    sets: Mapped[int | None]
    reps: Mapped[int | None]


class WorkoutSubmission(Base):
    __tablename__ = "workout_submission"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workout_id: Mapped[int | None] = mapped_column(index=True)
    payload_hash: Mapped[str] = mapped_column(String(64))


class FitnessGoal(Base):
    __tablename__ = "fitness_goal"
    __table_args__ = (
        CheckConstraint("target > 0"),
        CheckConstraint("direction IS NULL OR direction IN ('at_most', 'at_least')"),
        CheckConstraint(
            "(kind = 'weight' AND exercise_id IS NULL) OR "
            "(kind = 'strength' AND exercise_id IS NOT NULL AND direction IS NULL)"
        ),
        Index("uq_goal_weight_active", "user_id", unique=True,
              sqlite_where=text("kind = 'weight' AND archived_at IS NULL"),
              postgresql_where=text("kind = 'weight' AND archived_at IS NULL")),
        Index("uq_goal_strength_active", "user_id", "exercise_id", unique=True,
              sqlite_where=text("kind = 'strength' AND archived_at IS NULL"),
              postgresql_where=text("kind = 'strength' AND archived_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    kind: Mapped[str] = mapped_column(String(8))
    exercise_id: Mapped[int | None] = mapped_column(ForeignKey("exercise.id"))
    target: Mapped[float]
    direction: Mapped[str | None] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)
    archived_at: Mapped[datetime | None]
    exercise: Mapped[Exercise | None] = relationship(lazy="joined")


class BodyMetric(Base):
    """体重/体脂等体征记录（body_fat 预留；sleep_hours/soreness 已启用，恢复线问答用）。"""

    __tablename__ = "body_metric"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    date: Mapped[dt.date] = mapped_column(index=True)
    weight: Mapped[float | None] = mapped_column(default=None)
    body_fat: Mapped[float | None] = mapped_column(default=None)   # 预留
    sleep_hours: Mapped[float | None] = mapped_column(default=None)  # 睡眠时长（M1 启用，恢复线问答）
    soreness: Mapped[int | None] = mapped_column(default=None)      # 1~5 酸痛度（M1 启用，恢复线问答）
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)


class DietLog(Base):
    """饮食记录：meal 餐次（早餐/午餐/晚餐，可选），content 记吃了什么；
    avoid 为历史兼容字段（表单已不再提交，忌口只走偏好长期忌口）。"""

    __tablename__ = "diet_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    date: Mapped[dt.date] = mapped_column(index=True)
    meal: Mapped[str | None] = mapped_column(String(16), default=None)   # 早餐/午餐/晚餐（可选）
    content: Mapped[str] = mapped_column(String(2000))
    avoid: Mapped[list | None] = mapped_column(JSON, default=None)   # 历史兼容
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)
    items: Mapped[list["DietLogItem"]] = relationship(
        back_populates="diet", cascade="all, delete-orphan", lazy="selectin", order_by="DietLogItem.id"
    )


class FoodCatalog(Base):
    __tablename__ = "food_catalog"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list)
    kcal_per_100g: Mapped[float]
    protein_per_100g: Mapped[float]
    source: Mapped[str] = mapped_column(String(500))
    active: Mapped[bool] = mapped_column(default=False, server_default="0")
    raw_ingredient: Mapped[bool] = mapped_column(default=False, server_default="0")


class DietLogItem(Base):
    """保留确认时的食物营养数据，食物库更新后历史结果仍可追溯。"""

    __tablename__ = "diet_log_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    diet_log_id: Mapped[int] = mapped_column(ForeignKey("diet_log.id", ondelete="CASCADE"), index=True)
    food_id: Mapped[str | None] = mapped_column(String(64))
    food_name: Mapped[str] = mapped_column(String(100))
    grams: Mapped[float]
    kcal_per_100g: Mapped[float | None]
    protein_per_100g: Mapped[float | None]
    source: Mapped[str | None] = mapped_column(String(500))
    # 这两列表示用户实际吃的这一份。NULL 表示未估算或用户主动清空。
    kcal: Mapped[float | None]
    protein_g: Mapped[float | None]
    nutrition_source: Mapped[str | None] = mapped_column(String(16))  # catalog / ai / manual
    diet: Mapped[DietLog] = relationship(back_populates="items")


class DietSubmission(Base):
    """同一用户重复确认草稿时复用原记录。"""

    __tablename__ = "diet_submission"

    user_id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    diet_log_id: Mapped[int | None] = mapped_column(index=True)
    payload_hash: Mapped[str] = mapped_column(String(64))


class Conversation(Base):
    """一次问答会话（D4）：title 取首次提问前 30 字。"""

    __tablename__ = "conversation"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    title: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)


class Message(Base):
    """会话消息：role 为 user/assistant；assistant 消息携带 citations（引用数组 JSON）。"""

    __tablename__ = "message"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    citations: Mapped[list | None] = mapped_column(JSON, default=None)
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)


class Feedback(Base):
    """回答反馈：is_positive 正/负评；user_id 冗余存储便于按用户统计正评率。"""

    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(index=True)
    user_id: Mapped[int] = mapped_column(index=True)
    is_positive: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(default=datetime.now)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
