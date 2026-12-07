"""Exercise conversation context through the chat endpoint and its history query."""

import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import call, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import config
from app.auth import get_current_user
from app.db import Base, Conversation, DietLog, Message, User, WorkoutLog
from app.repositories.chat import conversation_history
from app.routers import chat
from app.services import agent, nutrition, rag


class ChatContextTests(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        self.topic = "深蹲应该怎么安排组数？"
        self.reply = "先看两种安排，再按训练目标选择。[3]"
        self.question = "那第二种呢？"
        self.conv_id = self.add_conversation(1, [(self.topic, self.reply)])
        self.other_id = self.add_conversation(2, [("另一位用户的负重", "另一位用户的答复")])

        app = FastAPI()
        app.include_router(chat.router)
        app.dependency_overrides[get_current_user] = lambda: User(id=1, username="owner", password_hash="unused")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

        chunk = {"doc_title": "深蹲资料", "source": "", "text": "本轮检索出的建议"}
        snapshot = {
            "progress": {
                "weight": {"latest": None},
                "recovery": {"sleep": {"recordedDays": 0}, "soreness": None},
            },
            "has_any_workout": False,
            "goal": "维持",
            "allergies": [],
        }
        self.start_patch(config, "CHAT_API_KEY", "test-only")
        self.start_patch(config, "OUTPUT_GUARD", False)
        for service in (agent, rag):
            self.start_patch(service, "SessionLocal", self.sessions)
            self.start_patch(service, "summarize", return_value=snapshot)
        self.retrieve = self.start_patch(rag.index, "retrieve", return_value=[chunk])

    def start_patch(self, target, name, *args, **kwargs):
        patcher = patch.object(target, name, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def add_conversation(self, user_id, turns):
        with self.sessions() as db:
            conversation = Conversation(user_id=user_id, title="训练")
            db.add(conversation)
            db.flush()
            conv_id = conversation.id
            for question, reply in turns:
                db.add_all([
                    Message(conversation_id=conv_id, role="user", content=question),
                    Message(conversation_id=conv_id, role="assistant", content=reply),
                ])
            db.commit()
        return conv_id

    def post_chat(self, conversation_id, question=None):
        return self.client.post("/api/chat", json={
            "conversationId": conversation_id, "documentIds": [27], "question": question or self.question,
        })

    def send(self, conversation_id, question=None):
        response = self.post_chat(conversation_id, question)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("event: error", response.text)
        done = response.text.split("event: done\ndata: ", 1)[1].splitlines()[0]
        return json.loads(done)

    def assert_context(self, messages):
        self.assertEqual([message["role"] for message in messages], ["system", "user", "assistant", "user"])
        self.assertEqual(messages[1]["content"], self.topic)
        self.assertEqual(messages[2]["content"], self.reply)
        self.assertNotIn("本轮检索出的建议", messages[-1]["content"])
        self.assertIn("目标：维持", messages[-1]["content"])
        self.assertTrue(messages[-1]["content"].endswith(self.question))

    def test_agent_reads_history_and_retrieves_a_follow_up_with_the_same_document_scope(self):
        search = {"id": "search-1", "name": "search_knowledge",
                  "args": json.dumps({"query": "深蹲组数的第二种安排"})}
        with patch.object(config, "AGENT_MODE", True), patch.object(
            agent, "_stream_turn", side_effect=[("", [search], "tool_calls"), ("本轮答复 [1]", [], "stop")],
        ) as model:
            done = self.send(self.conv_id)
        self.assert_context(model.call_args_list[0].args[1])
        tool_message = model.call_args_list[1].args[1][-1]
        self.assertEqual(tool_message["tool_call_id"], "search-1")
        self.assertIn("[1]《深蹲资料》", tool_message["content"])
        self.assertEqual(done["conversationId"], self.conv_id)
        self.retrieve.assert_called_once_with(1, "深蹲组数的第二种安排", document_ids=[27])
        with self.sessions() as db:
            latest_question = db.scalar(
                select(Message.content).where(Message.conversation_id == self.conv_id, Message.role == "user")
                .order_by(Message.id.desc()).limit(1)
            )
            self.assertEqual(db.get(Message, done["messageId"]).citations[0]["idx"], 1)
        self.assertEqual(latest_question, self.question)

    def test_fixed_pipeline_keeps_its_single_turn_retrieval(self):
        with patch.object(config, "AGENT_MODE", False), patch.object(rag, "OpenAI") as client:
            create = client.return_value.chat.completions.create
            create.return_value = [SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content="本轮答复"))],
            )]
            self.assertEqual(self.send(self.conv_id)["conversationId"], self.conv_id)
            messages = create.call_args.kwargs["messages"]
            self.assertEqual([message["role"] for message in messages], ["system", "user"])
            self.assertIn("本轮检索出的建议", messages[-1]["content"])
            self.assertNotIn(self.topic, messages[-1]["content"])
            self.retrieve.assert_called_once_with(1, self.question, document_ids=[27])

    def test_agent_uses_records_without_retrieval_and_protects_foreign_history(self):
        question = "我的训练目标是什么？"
        with patch.object(config, "AGENT_MODE", True), patch.object(
            agent, "_stream_turn", return_value=("本轮答复", [], "stop"),
        ) as model:
            done = self.send(self.other_id, question)
        self.assertNotEqual(done["conversationId"], self.other_id)
        messages = model.call_args.args[1]
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        self.assertIn("目标：维持", messages[-1]["content"])
        self.retrieve.assert_not_called()

    def test_valid_write_survives_bad_arguments_and_later_model_error(self):
        workout = {"id": "write-1", "name": "log_workout", "args": '{"exercises":[{"name":"深蹲"}]}'}
        invalid = {"id": "bad", "name": "log_metric", "args": '{"weight":'}
        duplicate = {**workout, "id": "write-2"}
        with patch.object(config, "AGENT_MODE", True), patch.object(
            agent, "_stream_turn", side_effect=[("", [workout, invalid, duplicate], "tool_calls"), TimeoutError("test")],
        ) as model:
            done = self.send(self.conv_id, "记录一次深蹲")
        replies = model.call_args_list[1].args[1][-3:]
        self.assertEqual([reply["tool_call_id"] for reply in replies], ["write-1", "bad", "write-2"])
        self.assertIn("有效的 JSON", replies[1]["content"])
        with self.sessions() as db:
            saved = db.scalars(select(WorkoutLog)).all()
            self.assertEqual(len(saved), 1)
            self.assertIn("已记录", db.get(Message, done["messageId"]).content)
        self.retrieve.assert_not_called()

    def test_multiple_searches_keep_citations_unique_and_in_order(self):
        queries = [
            {"id": f"search-{i}", "name": "search_knowledge", "args": json.dumps({"query": query})}
            for i, query in enumerate(("深蹲组数", "深蹲组数", "负重选择"))
        ]
        shared = self.retrieve.return_value[0]
        new = {"doc_title": "负重资料", "source": "", "text": "第二个来源"}
        self.retrieve.side_effect = [[shared], [shared, new]]
        with patch.object(config, "AGENT_MODE", True), patch.object(
            agent, "_stream_turn", side_effect=[("", queries, "tool_calls"), ("本轮答复 [1][2]", [], "stop")],
        ) as model:
            done = self.send(self.conv_id)
        self.assertEqual(self.retrieve.call_args_list, [
            call(1, "深蹲组数", document_ids=[27]), call(1, "负重选择", document_ids=[27]),
        ])
        self.assertIn("[2]《负重资料》", model.call_args_list[1].args[1][-1]["content"])
        with self.sessions() as db:
            cites = db.get(Message, done["messageId"]).citations
            self.assertEqual([item["idx"] for item in cites], [1, 2])

    def test_diet_preview_emits_confirm_card_and_suppresses_direct_write(self):
        calls = [
            {"id": "preview", "name": "preview_diet", "args": '{"content":"鸡胸肉"}'},
            {"id": "write", "name": "log_diet", "args": '{"content":"鸡胸肉"}'},
        ]
        draft = {"requestId": "mock", "items": [{"name": "鸡胸肉", "grams": 150}]}
        with patch.object(config, "AGENT_MODE", True), patch.object(
            agent, "_stream_turn", return_value=("", calls, "tool_calls"),
        ) as model, patch.object(nutrition, "preview_meal", return_value=draft) as preview:
            response = self.post_chat(self.conv_id, "帮我记录午餐的150克熟鸡胸肉")
        self.assertIn("event: diet_preview", response.text)
        self.assertIn("event: done", response.text)
        self.assertEqual(preview.call_args.args[1].content, "帮我记录午餐的150克熟鸡胸肉")
        model.assert_called_once()
        with self.sessions() as db:
            self.assertIsNone(db.scalar(select(DietLog.id)))

    def test_recent_history_is_chronological_and_bounded_by_turns_and_length(self):
        short = self.add_conversation(1, [(f"问题{i}", f"回答{i}") for i in range(8)])
        long = self.add_conversation(1, [("甲" * 2000, "乙" * 3000)] * 2)
        with self.sessions() as db:
            self.assertEqual(conversation_history(db, 1, None), [])
            history = conversation_history(db, 1, short)
            self.assertEqual([m["content"] for m in history[::2]], [f"问题{i}" for i in range(2, 8)])
            history = conversation_history(db, 1, long)
            self.assertEqual([len(m["content"]) for m in history], [2000, 2000])
