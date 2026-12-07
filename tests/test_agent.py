"""Agent workflow regressions with simulated model responses and isolated SQLite."""

import json
from datetime import date
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import config
from app.db import Base, BodyMetric, User, WorkoutLog
from app.services import agent


def _chunk(*, text=None, arguments=None, name=None, call_id=None, finish=None):
    calls = []
    if arguments is not None:
        function = SimpleNamespace(name=name, arguments=arguments)
        calls.append(SimpleNamespace(index=0, id=call_id, function=function))
    delta = SimpleNamespace(content=text, tool_calls=calls)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish)])


class AgentWorkflowTests(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        self.user = User(id=1, username="owner", password_hash="unused")
        with self.sessions() as db:
            db.add(User(id=1, username="owner", password_hash="unused"))
            db.commit()

        snapshot = {
            "progress": {
                "weight": {"latest": None},
                "recovery": {"sleep": {"recordedDays": 0}, "soreness": None},
            },
            "has_any_workout": False,
            "goal": None,
            "allergies": [],
        }
        self.enterContext(patch.object(config, "CHAT_API_KEY", "test-only"))
        self.enterContext(patch.object(agent, "SessionLocal", self.sessions))
        self.enterContext(patch.object(agent, "summarize", return_value=snapshot))
        self.enterContext(patch.object(agent.mlflow, "start_span"))
        factory = self.enterContext(patch.object(agent, "OpenAI"))
        self.model = factory.return_value.__enter__.return_value.chat.completions.create

    def answer(self, question):
        state = {}
        events = {}
        for frame in agent.agent_answer_stream(self.user, question, state=state):
            event, data = frame.strip().splitlines()
            events[event.removeprefix("event: ")] = json.loads(data.removeprefix("data: "))
        self.assertFalse(state["errored"], events)
        self.assertIsNotNone(state["messageId"])
        return events["message"]["delta"]

    def test_streamed_arguments_are_assembled_before_workout_write(self):
        self.model.side_effect = [
            [
                _chunk(name="log_workout", call_id="write", arguments='{"exercises":[{"name":"卧推",'),
                _chunk(arguments='"weight":60,"sets":3,"reps":8}]}'),
                _chunk(finish="tool_calls"),
            ],
            [_chunk(text="已记好卧推。"), _chunk(finish="stop")],
        ]
        reply = self.answer("记卧推 60 公斤，3 组，每组 8 次")
        self.assertIn("已记录", reply)
        self.assertIn("1440", reply)
        with self.sessions() as db:
            record = db.scalars(select(WorkoutLog)).one()
            self.assertEqual(record.user_id, 1)
            self.assertEqual(record.exercises, [{"name": "卧推", "weight": 60, "sets": 3, "reps": 8}])

    def test_truncated_tool_call_uses_text_only_fallback(self):
        self.model.side_effect = [
            [
                _chunk(name="log_workout", call_id="partial", arguments='{"exercises":[{"name":"深蹲"}]}'),
                _chunk(finish="length"),
            ],
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="请确认训练详情。"))]),
        ]
        self.assertEqual(self.answer("帮我记一次深蹲"), "请确认训练详情。")
        self.assertFalse(self.model.call_args.kwargs["stream"])
        self.assertEqual(self.model.call_args.kwargs["tool_choice"], "none")
        with self.sessions() as db:
            self.assertIsNone(db.scalar(select(WorkoutLog.id)))

    def test_equivalent_sleep_calls_in_the_same_turn_write_once(self):
        first = {"id": "first", "name": "log_metric", "args": '{"sleep_hours":7}'}
        second = {
            "id": "second",
            "name": "log_metric",
            "args": json.dumps({"date": date.today().isoformat(), "sleep_hours": 7}),
        }
        with patch.object(agent, "_stream_turn", side_effect=[
            ("", [first], "tool_calls"), ("", [second], "tool_calls"), ("已记录睡眠。", [], "stop"),
        ]):
            self.answer("记今天睡了 7 小时")
        with self.sessions() as db:
            records = db.scalars(select(BodyMetric)).all()
            self.assertEqual(len(records), 1, "两次调用指向同一天、同一条睡眠记录")

    def test_successful_workout_write_is_not_reported_as_failed(self):
        workout = {"id": "write", "name": "log_workout", "args": '{"exercises":[{"name":"深蹲"}]}'}
        with patch.object(agent, "_stream_turn", side_effect=[
            ("", [workout], "tool_calls"), ("保存失败，请重试。", [], "stop"),
        ]):
            reply = self.answer("记今天练了深蹲")
        with self.sessions() as db:
            self.assertIsNotNone(db.scalar(select(WorkoutLog.id)))
        self.assertIn("已记录", reply)
        self.assertNotIn("保存失败", reply)
