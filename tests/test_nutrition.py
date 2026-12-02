"""Exercise the nutrition API against an isolated SQLite database."""

from datetime import date
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import config
from app.auth import create_token
from app.db import Base, DietLog, DietLogItem, FoodCatalog, User, get_db
from app.routers import diets
from app.services import nutrition, tools


class DietNutritionTests(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        with self.sessions() as db:
            db.add_all([User(id=1, username="owner", password_hash="unused"),
                        User(id=2, username="other", password_hash="unused")])
            nutrition.seed_catalog(db)
        jwt = patch.object(config, "JWT_SECRET", "test-only-signing-key-with-sufficient-length")
        jwt.start()
        self.addCleanup(jwt.stop)
        self.owner = {"Authorization": f"Bearer {create_token(1)[0]}"}
        self.other = {"Authorization": f"Bearer {create_token(2)[0]}"}
        self.today = date.today().isoformat()

        def session():
            with self.sessions() as db:
                yield db

        app = FastAPI()
        app.include_router(diets.router)
        app.dependency_overrides[get_db] = session
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def preview(self, content, *items):
        parsed = nutrition.ParsedMeal.model_validate({"meal": "午餐", "items": items})
        with patch.object(nutrition, "_parse_meal", return_value=parsed):
            response = self.client.post("/api/diets/preview", headers=self.owner, json={
                "date": self.today, "content": content,
            })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["data"]

    def test_preview_then_confirm_and_retry(self):
        draft = self.preview("午饭吃了150克熟鸡胸肉和100克米饭",
                             {"name": "熟鸡胸肉", "portion": "150克"},
                             {"name": "米饭", "portion": "100克"})
        self.assertEqual(draft["nutrition"], {"kcal": 377.5, "proteinG": 49.22})
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(DietLog)), 0)
        body = {key: draft[key] for key in ("requestId", "date", "meal", "content")}
        body["items"] = [{"foodId": row["foodId"], "grams": row["grams"], "kcal": 1} for row in draft["items"]]
        response = self.client.post("/api/diets", headers=self.owner, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        saved = response.json()["data"]
        self.assertEqual(saved["nutrition"], draft["nutrition"])
        self.assertEqual(self.client.post("/api/diets", headers=self.owner, json=body).json()["data"], saved)
        changed = {**body, "content": "编辑请使用原记录"}
        self.assertEqual(self.client.post("/api/diets", headers=self.owner, json=changed).status_code, 409)

        url = f"/api/diets/{saved['id']}"
        self.assertEqual(self.client.put(url, headers=self.other, json=body).status_code, 403)
        self.assertEqual(self.client.delete(url, headers=self.other).status_code, 403)
        self.assertEqual(self.client.delete(url, headers=self.owner).status_code, 200)
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(DietLogItem)), 0)
        self.assertEqual(self.client.post("/api/diets", headers=self.owner, json=body).status_code, 409)

    def test_ambiguous_food_and_unknown_portion_stay_unresolved(self):
        draft = self.preview("鸡胸肉150克和一碗饭，零食50克",
                             {"name": "鸡胸肉", "portion": "150克"},
                             {"name": "饭", "portion": "一碗"},
                             {"name": "零食", "portion": "25克"})
        first, second, third = draft["items"]
        self.assertIsNone(first["foodId"])
        self.assertEqual(len(first["candidates"]), 2)
        self.assertIsNone(second["grams"])
        self.assertIsNone(third["grams"])
        self.assertIsNone(draft["nutrition"])
        self.assertIsNone(nutrition._portion_grams("50克", "150克熟鸡胸肉"))

    def test_existing_text_record_can_be_enriched_without_duplication(self):
        plain = {"date": self.today, "content": "熟鸡胸肉100克", "meal": "午餐"}
        record_id = self.client.post("/api/diets", headers=self.owner, json=plain).json()["data"]["id"]
        self.client.post("/api/diets", headers=self.owner, json={**plain, "content": "外卖"})
        details = {**plain, "items": [{"foodId": "usda-171477", "grams": 100}]}
        enriched = self.client.put(f"/api/diets/{record_id}", headers=self.owner, json=details)
        self.assertEqual(enriched.status_code, 200, enriched.text)
        self.assertEqual(enriched.json()["data"]["nutrition"]["kcal"], 165)
        unknown = {**details, "items": [{"foodId": "missing", "grams": 100}]}
        self.assertEqual(self.client.put(f"/api/diets/{record_id}", headers=self.owner, json=unknown).status_code, 400)

        with self.sessions() as db:
            db.get(FoodCatalog, "usda-171477").kcal_per_100g = 200
            db.commit()
        listed = self.client.get("/api/diets", headers=self.owner).json()["data"]
        self.assertEqual(len(listed["records"]), 2)
        self.assertEqual(listed["nutritionByDate"][0], {
            "date": self.today, "nutrition": {"kcal": 165, "proteinG": 31.02},
            "mealsWithNutrition": 1, "mealsWithoutNutrition": 1,
        })
        self.assertNotIn("营养", listed["records"][0]["content"])

    def test_chat_tool_returns_preview_without_writing_a_meal(self):
        parsed = nutrition.ParsedMeal.model_validate({"items": [{"name": "米饭", "portion": "100克"}]})
        with self.sessions() as db, patch.object(nutrition, "_parse_meal", return_value=parsed):
            result = tools.execute(db.get(User, 1), db, "preview_diet", {"content": "米饭100克"})
            self.assertEqual(result["data"]["dietPreview"]["nutrition"]["kcal"], 130)
            self.assertEqual(db.scalar(select(func.count()).select_from(DietLog)), 0)
