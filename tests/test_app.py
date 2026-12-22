"""End-to-end route and database tests; temporary database only."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import create_app


class StudentRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temp.name) / "students.db")
        self.app = self.new_app()
        self.client = self.app.test_client()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as session:
            self.token = session["_csrf_token"]

    def tearDown(self):
        self.temp.cleanup()

    def new_app(self):
        return create_app({
            "TESTING": True,
            "DATABASE": self.database,
            "SECRET_KEY": "test-only-secret",
        })

    def data(self, **overrides):
        data = {
            "student_number": "100001",
            "full_name": "Example Student",
            "email": "example@example.invalid",
            "department": "Artificial Intelligence",
            "year": "2",
            "status": "Active",
            "csrf_token": self.token,
        }
        data.update(overrides)
        return data

    def records(self):
        with sqlite3.connect(self.database) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute("SELECT * FROM students ORDER BY id").fetchall()

    def add(self, **changes):
        return self.client.post("/add", data=self.data(**changes))

    def test_health_and_empty_registry(self):
        health = self.client.get("/health")
        self.assertEqual(health.json, {"status": "ok", "database": "reachable"})
        self.assertEqual(len(self.records()), 0)

    def test_add_and_render(self):
        response = self.add()
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.records()[0]["student_number"], "100001")
        self.assertIn(b"Example Student", self.client.get("/").data)
        self.assertIn(b"Artificial Intelligence", self.client.get("/").data)

    def test_duplicate_student_number(self):
        self.assertEqual(self.add(student_number="DEMO-A").status_code, 303)
        self.assertEqual(self.add(student_number="demo-a").status_code, 409)
        self.assertEqual(len(self.records()), 1)

    def test_invalid_values(self):
        response = self.add(email="bad-address", year="99", department="Unknown", status="Unknown")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.records()), 0)

    def test_search_and_department_filter(self):
        self.add(full_name="Example Student")
        self.add(
            student_number="100002", full_name="Other Student",
            email="other@example.invalid", department="Cybersecurity",
        )
        page = self.client.get("/?q=100001").data
        self.assertIn(b"Example Student", page)
        self.assertNotIn(b"Other Student", page)
        page = self.client.get("/?department=Cybersecurity").data
        self.assertIn(b"Other Student", page)
        self.assertNotIn(b"Example Student", page)
        page = self.client.get("/?q=%25").data
        self.assertNotIn(b"Example Student", page)

    def test_edit_and_delete(self):
        self.add()
        record_id = self.records()[0]["id"]
        self.assertEqual(self.client.get(f"/edit/{record_id}").status_code, 200)
        response = self.client.post(
            f"/edit/{record_id}", data=self.data(full_name="Updated Student", status="Graduated")
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.records()[0]["full_name"], "Updated Student")
        self.assertEqual(self.records()[0]["status"], "Graduated")
        self.assertEqual(self.client.get(f"/delete/{record_id}").status_code, 405)
        self.assertEqual(
            self.client.post(f"/delete/{record_id}", data={"csrf_token": self.token}).status_code,
            303,
        )
        self.assertEqual(len(self.records()), 0)

    def test_csrf_blocks_invalid_posts(self):
        response = self.client.post("/add", data=self.data(csrf_token="invalid"))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.records()), 0)

    def test_database_survives_new_application_process(self):
        self.add()
        another_app = self.new_app()
        with another_app.test_client() as client:
            self.assertIn(b"Example Student", client.get("/").data)
        self.assertEqual(len(self.records()), 1)

    def test_escaping_and_parameterized_queries(self):
        suspicious = "<script>alert(1)</script>"
        self.assertEqual(self.add(full_name=suspicious).status_code, 303)
        response = self.client.get("/")
        self.assertNotIn(suspicious.encode(), response.data)
        self.assertIn(b"&lt;script&gt;", response.data)
        self.assertEqual(self.client.get("/?q=%27%20OR%201%3D1%20--").status_code, 200)
        self.assertEqual(len(self.records()), 1)

    def test_demo_seed_is_explicit_and_idempotent(self):
        runner = self.app.test_cli_runner()
        self.assertEqual(runner.invoke(args=["seed-demo"]).exit_code, 0)
        self.assertEqual(len(self.records()), 3)
        self.assertEqual(runner.invoke(args=["seed-demo"]).exit_code, 0)
        self.assertEqual(len(self.records()), 3)


if __name__ == "__main__":
    unittest.main()
