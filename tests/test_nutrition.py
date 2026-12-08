"""Exercise the nutrition API against an isolated SQLite database."""

import json
from datetime import date
from hashlib import sha256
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
from app.db import Base, DietLog, DietLogItem, DietSubmission, FoodCatalog, User, get_db
from app.diet_migration import migrate_diet_items
from app.food_catalog import CATALOG_CSV, import_catalog, read_catalog
from app.routers import diets
from app.services import nutrition, tools


class DietNutritionTests(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.engine = engine
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        with self.sessions() as db:
            db.add_all([User(id=1, username="owner", password_hash="unused"),
                        User(id=2, username="other", password_hash="unused")])
            import_catalog(db, read_catalog(CATALOG_CSV))
            db.commit()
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

    def test_default_catalog_match_uses_cooked_food_and_leaves_unknown_portions_open(self):
        draft = self.preview("鸡胸肉150克和一碗饭，零食50克",
                             {"name": "鸡胸肉", "portion": "150克"},
                             {"name": "饭", "portion": "一碗"},
                             {"name": "零食", "portion": "25克"})
        first, second, third = draft["items"]
        self.assertEqual(first["foodId"], "usda-171477")
        self.assertEqual(first["grams"], 150)
        self.assertIsNone(second["grams"])
        self.assertIsNone(third["grams"])
        self.assertIsNone(draft["nutrition"])

    def test_preview_requires_a_cooked_weight_only_for_the_raw_item(self):
        draft = self.preview("鸡胸肉生重150克，米饭100克和香蕉80克",
                             {"name": "鸡胸肉", "portion": "150克"},
                             {"name": "米饭", "portion": "100克"},
                             {"name": "香蕉", "portion": "80克"})
        chicken, rice, banana = draft["items"]
        self.assertTrue(chicken["rawWeight"])
        self.assertIsNone(chicken["grams"])
        self.assertEqual(rice["grams"], 100)
        self.assertEqual(banana["foodId"], "usda-173944")
        self.assertEqual(banana["grams"], 80)
        self.assertIsNone(draft["nutrition"])

    def test_preview_rejects_swapped_and_shared_portions(self):
        swapped = self.preview("鸡胸肉150克、米饭100克",
                               {"name": "鸡胸肉", "portion": "100克"},
                               {"name": "米饭", "portion": "150克"})
        self.assertEqual([item["grams"] for item in swapped["items"]], [None, None])
        self.assertIsNone(swapped["nutrition"])
        shared = self.preview("鸡胸肉150克米饭",
                              {"name": "鸡胸肉", "portion": "150克"},
                              {"name": "米饭", "portion": "150克"})
        self.assertEqual([item["grams"] for item in shared["items"]], [None, None])

    def test_raw_weight_label_does_not_hide_another_food_with_the_same_number(self):
        draft = self.preview("鸡胸肉150克（生重），米饭150克",
                             {"name": "鸡胸肉", "portion": "150克"},
                             {"name": "米饭", "portion": "150克"})
        self.assertTrue(draft["items"][0]["rawWeight"])
        self.assertIsNone(draft["items"][0]["grams"])
        self.assertEqual(draft["items"][1]["grams"], 150)

    def test_csv_import_retires_absent_foods_and_preserves_the_saved_snapshot(self):
        rows = read_catalog(CATALOG_CSV)
        self.assertGreaterEqual(sum(row.active for row in rows), 100)
        food_id = "usda-169757"
        body = {"date": self.today, "items": [{"foodId": food_id, "grams": 100}]}
        saved = self.client.post("/api/diets", headers=self.owner, json=body).json()["data"]
        reduced = [row for row in rows if row.id != food_id]
        with self.sessions() as db:
            import_catalog(db, reduced)
            import_catalog(db, reduced)
            db.commit()
            self.assertEqual(db.scalar(select(func.count()).select_from(FoodCatalog)), len(rows))
        enabled = self.client.get("/api/diets/foods", headers=self.owner).json()["data"]["foods"]
        self.assertNotIn(food_id, {row["id"] for row in enabled})
        self.assertEqual(self.client.post("/api/diets", headers=self.owner, json=body).status_code, 400)
        edited = self.client.put(f"/api/diets/{saved['id']}", headers=self.owner, json=body).json()["data"]
        self.assertEqual(edited["nutrition"], saved["nutrition"])

    def test_raw_catalog_food_is_unavailable_for_new_records_but_old_snapshot_can_be_edited(self):
        raw_food = "usda-171077"
        active = self.client.get("/api/diets/foods", headers=self.owner).json()["data"]["foods"]
        self.assertNotIn(raw_food, {food["id"] for food in active})
        payload = {"date": self.today, "items": [{"foodId": raw_food, "grams": 150}]}
        self.assertEqual(self.client.post("/api/diets", headers=self.owner, json=payload).status_code, 400)
        payload["items"] = [{"name": "生鸡胸肉", "grams": 150}]
        self.assertEqual(self.client.post("/api/diets", headers=self.owner, json=payload).status_code, 400)

        with self.sessions() as db:
            meal = DietLog(user_id=1, date=date.today(), content="原来的记录")
            meal.items = [nutrition._snapshot(db.get(FoodCatalog, raw_food), 150)]
            db.add(meal)
            db.commit()
            diet_id, item_id = meal.id, meal.items[0].id
        payload["items"] = [{"itemId": item_id, "foodId": raw_food, "grams": 150, "proteinG": 34}]
        response = self.client.put(f"/api/diets/{diet_id}", headers=self.owner, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["nutrition"], {"kcal": 180, "proteinG": 34})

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
            "itemsMissingNutrition": 0,
        })
        self.assertNotIn("营养", listed["records"][0]["content"])

    def test_chat_tool_returns_preview_without_writing_a_meal(self):
        parsed = nutrition.ParsedMeal.model_validate({"items": [{"name": "米饭", "portion": "100克"}]})
        with self.sessions() as db, patch.object(nutrition, "_parse_meal", return_value=parsed):
            result = tools.execute(db.get(User, 1), db, "preview_diet", {"content": "米饭100克"})
            self.assertEqual(result["data"]["dietPreview"]["nutrition"]["kcal"], 130)
            self.assertEqual(db.scalar(select(func.count()).select_from(DietLog)), 0)

    def test_night_meal_can_be_recognized_and_saved(self):
        parsed = nutrition.ParsedMeal.model_validate({"meal": "宵夜", "items": []})
        body = {"date": self.today, "content": "宵夜吃了米饭"}
        with patch.object(nutrition, "_parse_meal", return_value=parsed):
            preview = self.client.post("/api/diets/preview", headers=self.owner, json=body).json()["data"]
            self.assertEqual(preview["meal"], "夜宵")
            explicit = self.client.post("/api/diets/preview", headers=self.owner, json={**body, "meal": "午餐"})
            self.assertEqual(explicit.json()["data"]["meal"], "午餐")
        saved = self.client.post("/api/diets", headers=self.owner, json={**body, "meal": preview["meal"]})
        self.assertEqual(saved.status_code, 200, saved.text)
        records = self.client.get("/api/diets", headers=self.owner).json()["data"]["records"]
        self.assertEqual(records[0]["meal"], "夜宵")

    def test_unlisted_food_can_be_saved_and_edited_without_a_model(self):
        body = {"date": self.today, "items": [{"name": "自制拌面", "grams": 180}, {"name": "米饭", "grams": 100}]}
        with patch.object(config, "CHAT_API_KEY", ""):
            response = self.client.post("/api/diets", headers=self.owner, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        record_id = response.json()["data"]["id"]
        listed = self.client.get("/api/diets", headers=self.owner).json()["data"]
        row = listed["records"][0]
        self.assertIn("自制拌面 180克", row["content"])
        first, rice = row["items"]
        self.assertIsNone(first["foodId"])
        self.assertIsNone(first["kcal"])
        self.assertEqual(row["itemsMissingNutrition"], 1)
        self.assertEqual(row["nutrition"], {"kcal": 130, "proteinG": 2.69})
        self.assertEqual(listed["nutritionByDate"][0]["itemsMissingNutrition"], 1)

        body["items"][0].update(itemId=first["itemId"], kcal=320, proteinG=0)
        body["items"][1]["itemId"] = rice["itemId"]
        url = f"/api/diets/{record_id}"
        self.assertEqual(self.client.put(url, headers=self.other, json=body).status_code, 403)
        with patch.object(nutrition, "_model_json") as model:
            edited = self.client.put(url, headers=self.owner, json=body).json()["data"]
            model.assert_not_called()
        self.assertEqual(edited["items"][0]["nutritionSource"], "manual")
        self.assertEqual(edited["nutrition"], {"kcal": 450, "proteinG": 2.69})
        self.assertEqual(edited["itemsMissingNutrition"], 0)

        del body["items"][0]["proteinG"]
        body["items"][0]["kcal"] = None
        cleared = self.client.put(url, headers=self.owner, json=body).json()["data"]
        self.assertIsNone(cleared["items"][0]["kcal"])
        self.assertEqual(cleared["items"][0]["proteinG"], 0)
        self.assertEqual(cleared["nutrition"]["kcal"], 130)

    def test_model_estimates_unlisted_food_and_retries_reuse_record(self):
        body = {"date": self.today, "requestId": str(uuid4()), "items": [{"name": "自制拌面", "grams": 180}]}
        raw = '{"items":[{"index":0,"kcal":320,"protein_g":12}]}'
        with patch.object(config, "CHAT_API_KEY", "mock-key"), patch.object(nutrition, "_model_json", return_value=raw) as model:
            first = self.client.post("/api/diets", headers=self.owner, json=body)
            repeated = self.client.post("/api/diets", headers=self.owner, json=body)
            self.assertEqual(model.call_count, 1)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["data"], repeated.json()["data"])
        self.assertEqual(first.json()["data"]["nutrition"], {"kcal": 320, "proteinG": 12})
        row = self.client.get("/api/diets", headers=self.owner).json()["data"]["records"][0]
        self.assertEqual(row["items"][0]["nutritionSource"], "ai")

    def test_overriding_a_catalog_item_does_not_change_the_public_catalog(self):
        body = {"date": self.today, "items": [{"foodId": "usda-169757", "grams": 100}]}
        saved = self.client.post("/api/diets", headers=self.owner, json=body).json()["data"]
        body["items"][0]["kcal"] = 150
        edited = self.client.put(f"/api/diets/{saved['id']}", headers=self.owner, json=body)
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["data"]["nutrition"], {"kcal": 150, "proteinG": 2.69})
        self.assertEqual(edited.json()["data"]["items"][0]["nutritionSource"], "manual")
        other = self.client.post("/api/diets", headers=self.other, json=body).json()["data"]
        self.assertEqual(other["nutrition"], {"kcal": 130, "proteinG": 2.69})

    def test_model_failure_does_not_block_record(self):
        body = {"date": self.today, "items": [{"name": "自制拌面", "grams": 180}]}
        with patch.object(config, "CHAT_API_KEY", "mock-key"), patch.object(nutrition, "_model_json", side_effect=TimeoutError):
            response = self.client.post("/api/diets", headers=self.owner, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["data"]["nutrition"])

    def test_retries_with_a_pre_upgrade_request_id_still_reuse_the_record(self):
        request_id = str(uuid4())
        body = {
            "date": self.today, "content": "米饭", "requestId": request_id,
            "items": [{"foodId": "usda-169757", "grams": 100}],
        }
        saved = self.client.post("/api/diets", headers=self.owner, json=body).json()["data"]
        legacy = json.dumps({
            "date": self.today, "meal": None, "content": "米饭", "avoid": None,
            "items": [{"food_id": "usda-169757", "grams": 100.0}],
        }, ensure_ascii=False, separators=(",", ":"))
        with self.sessions() as db:
            db.get(DietSubmission, (1, request_id)).payload_hash = sha256(legacy.encode("utf-8")).hexdigest()
            db.commit()
        response = self.client.post("/api/diets", headers=self.owner, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"], saved)

    def test_sqlite_migration_preserves_legacy_item_and_is_repeatable(self):
        with self.sessions() as db:
            db.add(DietLog(id=1, user_id=1, date=date.today(), content="原来的一餐"))
            db.commit()
        with self.engine.begin() as conn:
            DietLogItem.__table__.drop(conn)
            conn.exec_driver_sql("""CREATE TABLE diet_log_item (
                id INTEGER PRIMARY KEY, diet_log_id INTEGER NOT NULL, food_id TEXT NOT NULL,
                food_name TEXT NOT NULL, grams FLOAT NOT NULL, kcal_per_100g FLOAT NOT NULL,
                protein_per_100g FLOAT NOT NULL, source TEXT NOT NULL
            )""")
            conn.exec_driver_sql("CREATE INDEX ix_diet_log_item_diet_log_id ON diet_log_item (diet_log_id)")
            conn.exec_driver_sql("INSERT INTO diet_log_item VALUES (7, 1, 'rice', '米饭', 150, 130, 2.69, 'source')")
        migrate_diet_items(self.engine)
        migrate_diet_items(self.engine)
        with self.sessions() as db:
            row = db.get(DietLogItem, 7)
            self.assertEqual(row.source, "source")
            self.assertEqual(row.nutrition_source, "catalog")
            self.assertEqual(nutrition.totals([row]), {"kcal": 195, "proteinG": 4.04})
