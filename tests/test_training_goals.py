"""Training and goal regressions against isolated SQLite databases."""

import json
from datetime import date
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import config
from app.auth import create_token
from app.db import BodyMetric, User, WorkoutExercise, WorkoutLog, WorkoutSetGroup, get_db
from app.migrations import initialize_database
from app.repositories.summary import progress_summary
from app.routers import goals, preference, workouts
from app.services import tools


class TrainingGoalsTests(TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        initialize_database(self.engine)
        self.sessions = sessionmaker(self.engine)
        with self.sessions.begin() as db:
            db.add_all([User(id=1, username="owner", password_hash="unused"),
                        User(id=2, username="other", password_hash="unused")])
        jwt = patch.object(config, "JWT_SECRET", "test-only-signing-key-with-sufficient-length")
        jwt.start()
        self.addCleanup(jwt.stop)
        self.owner = {"Authorization": f"Bearer {create_token(1)[0]}"}
        self.other = {"Authorization": f"Bearer {create_token(2)[0]}"}
        self.today = date.today()

        def session():
            with self.sessions() as db:
                yield db

        app = FastAPI()
        for module in (workouts, goals, preference):
            app.include_router(module.router)
        app.dependency_overrides[get_db] = session
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def request(self, method, path, payload=None, status=200):
        response = self.client.request(method, path, json=payload, headers=self.owner)
        self.assertEqual(response.status_code, status, response.text)
        return response.json().get("data")

    def test_grouped_workout_detail_and_stale_update(self):
        body = {"date": self.today.isoformat(), "requestId": str(uuid4()), "exercises": [
            {"name": "卧推", "groups": [{"weight": 60, "reps": 8, "sets": 2}, {"weight": 65, "reps": 6, "sets": 1}]},
            {"name": "引体向上"},
        ]}
        saved = self.request("POST", "/api/workouts", body)
        self.assertEqual(saved["volume"], 1350)
        self.assertEqual(len(saved["exerciseDetails"]), 2)
        self.assertEqual(len(saved["exerciseDetails"][0]["groups"]), 2)
        self.assertEqual(self.request("POST", "/api/workouts", body), saved)
        self.request("POST", "/api/workouts", {**body, "note": "变更"}, status=409)
        url = f"/api/workouts/{saved['id']}"
        self.assertEqual(self.request("GET", url), saved)
        self.assertEqual(self.client.get(url, headers=self.other).status_code, 403)

        edited = self.request("PUT", url, {**body, "version": saved["version"], "exercises": [{"name": "卧推"}]})
        self.assertIsNone(edited["recordedVolume"])
        self.assertEqual(edited["version"], saved["version"] + 1)
        self.request("PUT", url, {**body, "version": saved["version"]}, status=409)
        self.request("DELETE", url + f"?version={saved['version']}", status=409)
        self.assertEqual(self.request("GET", url), edited)
        self.request("DELETE", url + f"?version={edited['version']}")
        self.request("POST", "/api/workouts", body, status=409)
        with self.sessions() as db:
            for model in (WorkoutLog, WorkoutExercise, WorkoutSetGroup):
                self.assertEqual(db.scalar(select(func.count()).select_from(model)), 0)

    def test_form_agent_and_weekly_summary_share_the_volume_calculation(self):
        exercises = [{"name": "卧推", "groups": [{"weight": 60, "sets": 2, "reps": 8}, {"weight": 65, "sets": 1, "reps": 6}]}]
        self.request("POST", "/api/workouts", {"date": self.today.isoformat(), "exercises": exercises})
        self.request("POST", "/api/workouts", {"date": self.today.isoformat(), "exercises": [{"name": "跑步"}]})
        with self.sessions() as db:
            result = tools.execute(db.get(User, 1), db, "log_workout", {"exercises": exercises}, today=self.today)
            self.assertIn("1350kg", result["data"]["message"])
            week = progress_summary(db, 1, self.today)["training"]["recent7"]
            self.assertEqual((week["sessions"], week["sessionsWithVolume"], week["volume"]), (3, 2, 2700))
        self.assertEqual(self.request("GET", "/api/workouts")["totalVolume"], 2700)

    def test_goals_are_independent_and_archive_is_reversible_by_creating_a_new_goal(self):
        base = "/api/goals"
        self.request("POST", "/api/workouts", {"date": self.today.isoformat(), "exercises": [
            {"name": "深蹲", "weight": 80}, {"name": "保加利亚深蹲", "weight": 120},
        ]})
        squat = self.request("POST", base, {"kind": "strength", "exerciseName": "深蹲", "target": 90})
        bench = self.request("POST", base, {"kind": "strength", "exerciseName": "卧推", "target": 70})
        self.assertEqual((squat["current"], squat["remaining"]), (80, 10))
        self.request("POST", base, {"kind": "strength", "exerciseName": "卧推", "target": 75}, status=409)
        self.request("PATCH", f"{base}/{bench['id']}", {"target": 75})
        self.assertEqual(self.client.delete(f"{base}/{bench['id']}", headers=self.other).status_code, 403)
        with self.sessions() as db:
            outcome = tools.execute(db.get(User, 1), db, "set_goal", {"strength_goals": [{"name": "卧推", "value": 85}]})
            self.assertIn("力量目标", outcome["data"]["message"])
        self.request("PUT", "/api/preference", {"goal": "增肌"})
        self.assertEqual(self.request("GET", "/api/preference")["strengthGoals"],
                         [{"name": "深蹲", "value": 90}, {"name": "卧推", "value": 85}])
        with self.sessions() as db:
            outcome = tools.execute(db.get(User, 1), db, "archive_goal", {"kind": "strength", "exercise_name": "卧推"})
            self.assertIn("已归档", outcome["data"]["message"])
        self.request("DELETE", f"{base}/{bench['id']}")
        self.assertEqual(len(self.request("GET", base)["goals"]), 1)
        self.request("POST", base, {"kind": "strength", "exerciseName": "卧推", "target": 100})
        statuses = [row["status"] for row in self.request("GET", base + "?includeArchived=true")["goals"]]
        self.assertEqual(statuses.count("archived"), 1)

    def test_weight_direction_uses_latest_measurement_and_legacy_target_needs_direction(self):
        with self.sessions.begin() as db:
            db.add_all([BodyMetric(user_id=1, date=self.today, weight=80),
                        BodyMetric(user_id=1, date=self.today, weight=72)])
        self.request("PUT", "/api/preference", {"targetWeight": 75})
        goal = self.request("GET", "/api/goals")["goals"][0]
        self.assertEqual((goal["status"], goal["remaining"]), ("needs_direction", 3))
        path = f"/api/goals/{goal['id']}"
        self.assertEqual(self.request("PATCH", path, {"direction": "at_most"})["status"], "achieved")
        self.request("POST", "/api/goals", {"kind": "weight", "target": 70, "direction": "at_most"}, status=409)
        saved = self.request("PATCH", path, {"direction": "at_least"})
        self.assertEqual((saved["status"], saved["remaining"]), ("active", 3))

    def test_migration_preserves_legacy_training_and_goal_formats(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql("DELETE FROM schema_migration WHERE version LIKE '01-%' OR version LIKE '02-%'")
            conn.exec_driver_sql("ALTER TABLE workout_log DROP COLUMN version")
            conn.exec_driver_sql("INSERT INTO workout_log(id,user_id,date,exercises,note,created_at) VALUES (?,?,?,?,?,?)",
                                 (17, 1, self.today.isoformat(), json.dumps([{"name": "深蹲", "weight": 80}]),
                                  "旧备注", "2026-01-01 00:00:00"))
            for user_id, targets in enumerate((
                {"weight": 75, "strength": [{"name": "深蹲", "value": 90}]},
                {"strength": {"name": "卧推", "value": 80}},
                {"squat": 120},
            ), start=1):
                conn.exec_driver_sql(
                    "INSERT INTO preference(user_id,allergies,targets,updated_at) VALUES (?,?,?,?)",
                    (user_id, "[]", json.dumps(targets), "2026-01-01 00:00:00"),
                )
        initialize_database(self.engine)
        initialize_database(self.engine)
        workout = self.request("GET", "/api/workouts/17")
        self.assertEqual((workout["note"], workout["recordedVolume"], workout["version"]), ("旧备注", None, 1))
        self.assertEqual(workout["exerciseDetails"][0]["groups"], [{"weight": 80, "sets": None, "reps": None}])
        with self.engine.connect() as conn:
            rows = conn.exec_driver_sql(
                "SELECT user_id,target,direction FROM fitness_goal ORDER BY user_id,target"
            ).fetchall()
        self.assertEqual(rows, [(1, 75, None), (1, 90, None), (2, 80, None), (3, 120, None)])

    def test_failed_migration_rolls_back_the_schema_and_can_be_retried(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql("DELETE FROM schema_migration WHERE version='03-food-catalog'")
            conn.exec_driver_sql("ALTER TABLE food_catalog DROP COLUMN active")
            conn.exec_driver_sql("ALTER TABLE food_catalog DROP COLUMN raw_ingredient")
        with patch("app.migrations.read_catalog", side_effect=ValueError("invalid seed")):
            with self.assertRaisesRegex(ValueError, "invalid seed"):
                initialize_database(self.engine)
        with self.engine.connect() as conn:
            versions = conn.exec_driver_sql("SELECT version FROM schema_migration").scalars().all()
            columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info('food_catalog')")}
        self.assertNotIn("03-food-catalog", versions)
        self.assertNotIn("active", columns)
        initialize_database(self.engine)
        with self.engine.connect() as conn:
            self.assertGreaterEqual(conn.exec_driver_sql("SELECT COUNT(*) FROM food_catalog WHERE active").scalar(), 100)
