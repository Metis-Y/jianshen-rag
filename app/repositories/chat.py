"""会话/消息/反馈与统计查询。"""
from datetime import date

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from app.db import Conversation, Document, Feedback, Message, WorkoutLog
from app.repositories.summary import progress_summary

_HISTORY_TURNS = 6
_HISTORY_MESSAGE_CHARS = 2000
_HISTORY_TOTAL_CHARS = 6000


def conversations_page(db: Session, user_id: int, page: int, size: int) -> tuple[int, list]:
    """会话分页：返回 (total, rows)。"""
    total = (
        db.scalar(
            select(func.count()).select_from(Conversation).where(Conversation.user_id == user_id)
        )
        or 0
    )
    rows = db.scalars(
        select(Conversation)
        .where(Conversation.user_id == user_id)
        .order_by(Conversation.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    ).all()
    return total, rows


def get_conversation(db: Session, conv_id: int) -> Conversation | None:
    return db.get(Conversation, conv_id)


def get_message(db: Session, message_id: int) -> Message | None:
    return db.get(Message, message_id)


def message_ids(db: Session, conv_id: int) -> list[int]:
    return list(db.scalars(select(Message.id).where(Message.conversation_id == conv_id)).all())


def conversation_history(db: Session, user_id: int, conv_id: int | None) -> list[dict[str, str]]:
    """仅供模型使用的近期对话，按归属过滤，并保留完整的问答对。"""
    if conv_id is None:
        return []
    rows = db.execute(
        select(Message.role, func.substr(Message.content, 1, _HISTORY_MESSAGE_CHARS))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.id == conv_id, Conversation.user_id == user_id)
        .order_by(Message.id.desc())
        .limit(2 * _HISTORY_TURNS)
    ).all()

    history: list[dict[str, str]] = []
    remaining = _HISTORY_TOTAL_CHARS
    for (reply_role, reply), (question_role, question) in zip(rows[::2], rows[1::2]):
        if (reply_role, question_role) != ("assistant", "user"):
            break
        if not reply or not question:
            continue
        size = len(question) + len(reply)
        if size > remaining:
            break
        remaining -= size
        history.extend(({"role": reply_role, "content": reply}, {"role": question_role, "content": question}))
    # 查询从最新一轮开始，模型仍按对话发生顺序读取。
    history.reverse()
    return history


def messages_with_feedback(db: Session, conv_id: int, user_id: int) -> tuple[list, dict]:
    """会话消息（升序）+ 当前用户对各消息的反馈 {message_id: bool}。"""
    rows = db.scalars(
        select(Message).where(Message.conversation_id == conv_id).order_by(Message.id.asc())
    ).all()
    fb_map: dict[int, bool] = {}
    if rows:
        fbs = db.scalars(
            select(Feedback).where(
                Feedback.message_id.in_([m.id for m in rows]),
                Feedback.user_id == user_id,
            )
        ).all()
        fb_map = {fb.message_id: fb.is_positive for fb in fbs}
    return rows, fb_map


def get_feedback(db: Session, user_id: int, message_id: int) -> Feedback | None:
    return db.scalar(
        select(Feedback).where(
            Feedback.message_id == message_id, Feedback.user_id == user_id
        )
    )


def stats(db: Session, user_id: int) -> dict:
    """首页统计及复盘数据，全部按用户过滤。"""
    doc_count = (
        db.scalar(
            select(func.count()).select_from(Document).where(Document.user_id == user_id)
        )
        or 0
    )
    log_days = (
        db.scalar(
            select(func.count(distinct(WorkoutLog.date))).where(WorkoutLog.user_id == user_id)
        )
        or 0
    )
    qa_count = (
        db.scalar(
            select(func.count())
            .select_from(Message)
            .join(Conversation, Message.conversation_id == Conversation.id)
            .where(Conversation.user_id == user_id, Message.role == "assistant")
        )
        or 0
    )
    fb_positive = (
        db.scalar(
            select(func.count())
            .select_from(Feedback)
            .where(Feedback.user_id == user_id, Feedback.is_positive.is_(True))
        )
        or 0
    )
    fb_total = (
        db.scalar(select(func.count()).select_from(Feedback).where(Feedback.user_id == user_id))
        or 0
    )
    positive_rate = round(fb_positive / fb_total, 2) if fb_total else None

    progress = progress_summary(db, user_id, date.today())
    latest = progress["weight"]["latest"]

    return {
        "docCount": doc_count,
        "logDays": log_days,
        "qaCount": qa_count,
        "positiveRate": positive_rate,
        "latestWeight": latest["value"] if latest else None,
        "weekVolume": progress["training"]["recent7"]["volume"] or 0,
        "progress": progress,
    }
