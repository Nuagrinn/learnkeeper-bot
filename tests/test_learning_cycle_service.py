from __future__ import annotations

import copy
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.core.db import Database
from app.core.repo import RepoService
from app.features.learning_cycles.service import LearningCycleService
from app.features.open_questions.agent import FakeOpenQuestionAgent
from app.features.open_questions.service import OpenQuestionService
from app.features.explain_check.agent import ExplainCheckResult
from app.features.explain_check.service import ExplainCheckService


class ScriptedAgent:
    provider, model = "test", "scripted"

    def __init__(self):
        self.calls = 0
        self.check_calls = 0
        self.verdict = "pass"
        self.on_check = None
        self.quote = "Graph is always best."

    def plan(self, payload):
        return {"target": "Выбрать модель данных", "evidence_kind": "error", "source_quote": self.quote,
                "reason": "Нужен выбор под ограничение", "explanation": "Relational, document, graph.",
                "criteria": [{"id": "c1", "criterion": "Объясняет выбор модели", "source_ref": "material.md",
                              "source_quote": "Relational, document, graph."}]}

    def generate(self, payload):
        self.calls += 1
        return {"question": f"Выбери модель в случае {self.calls} и объясни причину.",
                "answer_format_hint": "Объясни выбор.", "hint": "Учитывай запросы.",
                "solution": "Модель зависит от запросов.", "case_key": str(self.calls), "source_refs": ["material.md"]}

    def check(self, payload):
        self.check_calls += 1
        self.last_check = copy.deepcopy(payload)
        if self.on_check:
            self.on_check()
        status = {"pass": "met", "retry": "failed", "uncertain": "unobserved"}[self.verdict]
        return {"verdict": self.verdict, "summary": "Результат примера", "critical_error": self.verdict == "retry",
                "answer_is_ambiguous": False, "uncertainty_reason": "",
                "better_answer": "Выбор зависит от запросов.", "criteria": [{"id": "c1", "status": status,
                    "evidence": payload["answer_text"] if status != "unobserved" else "", "reason": "Обоснование результата"}]}


class CycleFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = Database(self.root / "state.sqlite3")
        self.db.migrate()
        self.repo_path = self.root / "repo"
        self.repo_path.mkdir()
        (self.repo_path / "ROOT.md").write_text("# Prep\n\n## Базы данных\n\n"
            "| # | Тема | Материал | Практика | Статус |\n|---|---|---|---|---|\n"
            "| DB05 | Модели | [m](material.md) | - | Готово |\n", encoding="utf-8")
        self.material = self.repo_path / "material.md"
        self.material.write_text("# Models\nRelational, document, graph.\n", encoding="utf-8")
        self.repo = RepoService(self.repo_path)
        self.oq = OpenQuestionService(self.db, self.repo, FakeOpenQuestionAgent())
        self.question = self.oq.generate_for_topic("db05")
        self.oq.check_answer(self.question.id, "Graph is always best.")
        self.agent = ScriptedAgent()
        self.time = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)
        self.svc = self.service()

    def service(self):
        return LearningCycleService(self.db, self.repo, self.oq, self.agent, enabled=True,
                                    clock=lambda: self.time)

    def tearDown(self):
        self.tmp.cleanup()

    def cycle(self):
        cycle = self.svc.start_from_source("open", self.question.id)
        self.svc.prepare_plan(cycle["id"])
        return self.svc.accept_target(cycle["id"])

    def answer(self, step, text="Модель зависит от запросов."):
        draft = self.svc.save_answer_draft(step["id"], text)
        return self.svc.submit_answer(step["id"], draft["draft_revision"])

    def waiting(self):
        cycle = self.cycle()
        return self.answer(self.svc.start_step(cycle["id"]))[0]


class LearningCycleServiceTest(CycleFixture):
    def test_complete_cycle_requires_new_delayed_attempt_and_is_idempotent(self):
        cycle = self.cycle()
        self.assertEqual("practice", cycle["phase"])
        first = self.svc.start_step(cycle["id"])
        self.assertEqual(first["id"], self.svc.start_step(cycle["id"])["id"])
        cycle, result = self.answer(first)
        self.assertEqual("wait_verify", cycle["phase"])
        with self.assertRaises(ValueError):
            self.svc.start_step(cycle["id"])
        self.time += timedelta(hours=48)
        second = self.svc.start_step(cycle["id"])
        self.assertNotEqual(first["question_id"], second["question_id"])
        cycle, result = self.answer(second)
        self.assertEqual("verified", cycle["status"])
        self.assertEqual(result["attempt_id"], cycle["verified_attempt_id"])
        calls = self.agent.check_calls
        self.svc.submit_answer(second["id"], 1)
        self.assertEqual(calls, self.agent.check_calls)

    def test_hint_and_early_training_cannot_confirm(self):
        cycle = self.waiting()
        self.time += timedelta(hours=10)
        early = self.svc.start_step(cycle["id"], early=True)
        self.assertEqual("practice", early["kind"])
        cycle, _ = self.answer(early)
        self.assertEqual("wait_verify", cycle["phase"])
        self.time += timedelta(hours=48)
        check = self.svc.start_step(cycle["id"])
        self.svc.record_help(check["id"])
        cycle, step = self.answer(check)
        self.assertEqual("active", cycle["status"])
        self.assertTrue(step["result"]["help_used"])
        self.assertFalse(step["result"]["independent"])

    def test_invented_source_quote_starts_diagnosis(self):
        self.agent.quote = "Invented wrong statement"
        cycle = self.cycle()
        self.assertEqual("diagnose", cycle["phase"])
        self.assertEqual("untested", cycle["plan"]["evidence_kind"])

    def test_durable_preview_and_stale_submission(self):
        cycle = self.cycle()
        step = self.svc.start_step(cycle["id"])
        old = self.svc.save_answer_draft(step["id"], "old", "voice")
        new = self.svc.save_answer_draft(step["id"], "corrected", "text")
        self.svc = self.service()
        self.assertEqual("corrected", self.svc.start_step(cycle["id"])["draft_text"])
        with self.assertRaises(ValueError):
            self.svc.submit_answer(step["id"], old["draft_revision"])
        self.assertEqual(0, self.agent.check_calls)
        self.svc.submit_answer(step["id"], new["draft_revision"])

    def test_check_persistence_is_atomic_and_retryable(self):
        cycle = self.cycle()
        step = self.svc.start_step(cycle["id"])
        draft = self.svc.save_answer_draft(step["id"], "answer")
        with patch.object(self.oq, "_mark_answered", side_effect=RuntimeError("disk failure")):
            with self.assertRaises(RuntimeError):
                self.svc.submit_answer(step["id"], draft["draft_revision"])
        self.assertIsNone(self.oq.latest_attempt(step["question_id"]))
        self.assertEqual("active", self.oq.get_question(step["question_id"]).status)
        self.assertEqual("answer", self.svc.step(step["id"])["draft_text"])
        self.assertEqual("practice", self.svc.get(cycle["id"])["phase"])
        self.svc.submit_answer(step["id"], draft["draft_revision"])
        self.assertIsNotNone(self.oq.latest_attempt(step["question_id"]))

    def test_timeout_preserves_draft_and_paused_late_result_is_not_saved(self):
        cycle = self.cycle()
        step = self.svc.start_step(cycle["id"])
        draft = self.svc.save_answer_draft(step["id"], "answer")
        with patch.object(self.agent, "check", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.svc.submit_answer(step["id"], draft["draft_revision"])
        self.agent.on_check = lambda: self.svc.pause(cycle["id"])
        with self.assertRaises(ValueError):
            self.svc.submit_answer(step["id"], draft["draft_revision"])
        self.assertEqual("paused", self.svc.get(cycle["id"])["status"])
        self.assertIsNone(self.oq.latest_attempt(step["question_id"]))
        self.assertEqual("answer", self.svc.step(step["id"])["draft_text"])

    def test_double_check_reservation_prevents_second_model_call(self):
        cycle = self.cycle()
        step = self.svc.start_step(cycle["id"])
        draft = self.svc.save_answer_draft(step["id"], "answer")
        def duplicate():
            with self.assertRaises(ValueError):
                self.svc.submit_answer(step["id"], draft["draft_revision"])
        self.agent.on_check = duplicate
        self.svc.submit_answer(step["id"], draft["draft_revision"])
        self.assertEqual(1, self.agent.check_calls)

    def test_source_drift_checks_frozen_context_and_requires_refresh(self):
        cycle = self.cycle()
        step = self.svc.start_step(cycle["id"])
        self.material.write_text("# Changed\nRelational, document, graph.\n", encoding="utf-8")
        cycle, _ = self.answer(step)
        self.assertIn("# Models", self.agent.last_check["material"][0]["excerpt"])
        self.assertEqual("source_changed", cycle["reason"])
        with self.assertRaises(ValueError):
            self.svc.resume(cycle["id"])
        self.svc.refresh_plan(cycle["id"])
        self.assertEqual("prepare", self.svc.get(cycle["id"])["phase"])

    def test_legacy_routes_do_not_bypass_cycle(self):
        cycle = self.cycle()
        step = self.svc.start_step(cycle["id"])
        self.assertNotIn(step["question_id"], [q.id for q in self.oq.list_active()])
        with self.assertRaises(ValueError):
            self.oq.check_answer(step["question_id"], "answer")
        with self.assertRaises(ValueError):
            self.oq.delete_question(step["question_id"])
        self.svc.close(cycle["id"])
        self.assertIsNone(self.svc.get(cycle["id"])["verified_at"])

    def test_uncertain_is_not_failure_proof_and_two_attempts_pause(self):
        cycle = self.cycle()
        self.agent.verdict = "uncertain"
        cycle, _ = self.answer(self.svc.start_step(cycle["id"]))
        self.assertEqual("diagnose", cycle["phase"])
        latest = self.svc.history(cycle["id"])[-1]
        self.assertEqual("", latest["result"]["better_answer"])
        self.assertTrue(all(c["status"] == "unobserved" for c in latest["result"]["criteria"]))
        self.assertIn("reported_assessment", latest["result"])
        cycle, _ = self.answer(self.svc.start_step(cycle["id"]))
        self.assertEqual("paused", cycle["status"])
        self.assertIsNone(cycle["verified_at"])

    def test_notifications_use_local_window_and_daily_deduplication(self):
        cycle = self.waiting()
        self.time += timedelta(hours=48)
        self.assertEqual([cycle["id"]], [c["id"] for c in self.svc.due_for_notification()])
        self.svc.mark_notified(cycle["id"], 15)
        self.assertEqual([], self.svc.due_for_notification())
        self.time += timedelta(days=1)
        self.assertEqual(1, len(self.svc.due_for_notification()))
        self.svc.pause(cycle["id"])
        self.assertEqual([], self.svc.due_for_notification())

    def test_disputed_confirmation_requires_training_again(self):
        cycle = self.waiting()
        self.time += timedelta(hours=48)
        cycle, _ = self.answer(self.svc.start_step(cycle["id"]))
        self.svc.pause(cycle["id"], "disputed")
        cycle = self.svc.resume(cycle["id"])
        self.assertEqual("practice", cycle["phase"])
        self.assertIsNone(cycle["verified_at"])

    def test_migrations_repeat_and_restart_does_not_duplicate_source(self):
        cycle = self.cycle()
        self.db.migrate()
        self.svc = self.service()
        same = self.svc.start_from_source("open", self.question.id)
        self.assertEqual(cycle["id"], same["id"])
        self.svc.close(cycle["id"])
        new = self.svc.restart(cycle["id"])
        self.assertEqual(new["id"], self.svc.restart(cycle["id"])["id"])
        self.assertNotEqual(cycle["id"], new["id"])
        with self.db.session() as conn:
            self.assertEqual([], conn.execute("PRAGMA foreign_key_check").fetchall())

    def test_explanation_source_and_administrative_done_are_independent(self):
        explains = ExplainCheckService(self.db)
        result = ExplainCheckResult(layer_reached=2, priority="normal", summary="Needs checking",
            covered_concepts=[], missing_concepts=["model"], false_models=[], follow_up_question="Why?",
            provider="test", model="test")
        item = explains.create_item(topic=self.repo.get_topic("db05"), source="text", explanation_text="Graph is always best.", result=result)
        cycle = self.svc.start_from_source("explain", item.id)
        self.svc.prepare_plan(cycle["id"])
        explains.mark_done(item.id)
        self.assertEqual("active", self.svc.get(cycle["id"])["status"])
        self.assertIsNone(self.svc.get(cycle["id"])["verified_at"])

    def test_disabled_feature_rejects_mutation_and_suppresses_notifications(self):
        self.svc.enabled = False
        with self.assertRaises(ValueError):
            self.svc.start_from_source("open", self.question.id)
        self.assertEqual([], self.svc.due_for_notification())

    def test_quiz_mistake_source_starts_diagnosis_without_false_model_claim(self):
        from app.features.review_tasks.service import ReviewTaskService
        from app.features.quiz.service import QuizService
        from app.features.quiz.generator import FakeQuizGenerator
        from app.features.mistake_work.service import MistakeWorkService
        from app.features.mistake_work.agent import MistakeReviewResult
        reviews = ReviewTaskService(self.db, self.repo)
        quiz = QuizService(self.db, self.repo, reviews, FakeQuizGenerator())
        session = quiz.start_instant_topic_session("db05", question_count=1).session
        report = MistakeReviewResult(title="Выбор модели", section="", priority="normal", summary="Уточнить",
            diagnosis="Нужна диагностика", weak_concepts=["model"], material_suggestion={},
            questions_to_revisit=[], provider="test", model="test")
        item = MistakeWorkService(self.db).create_item(session=session, report=report, questions=[])
        cycle = self.svc.start_from_source("mistake", item.id)
        self.svc.prepare_plan(cycle["id"])
        cycle = self.svc.accept_target(cycle["id"])
        self.assertEqual("diagnose", cycle["phase"])
        self.assertEqual("untested", cycle["plan"]["evidence_kind"])

    def test_failed_generation_can_resume_after_eligibility_boundary(self):
        cycle = self.waiting()
        with patch.object(self.agent, "generate", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.svc.start_step(cycle["id"], early=True)
        self.time += timedelta(hours=48)
        step = self.svc.start_step(cycle["id"])
        self.assertEqual("practice", step["kind"])
        self.assertEqual("active", self.answer(step)[0]["status"])

    def test_fake_provider_never_certifies(self):
        cycle = self.waiting()
        self.time += timedelta(hours=48)
        self.agent.provider = "fake"
        cycle, _ = self.answer(self.svc.start_step(cycle["id"]))
        self.assertEqual("active", cycle["status"])

    def test_postpone_cannot_offer_a_premature_verification(self):
        cycle = self.waiting()
        self.svc.postpone(cycle["id"])
        self.time += timedelta(hours=24)
        self.assertEqual([], self.svc.list_cycles(due=True))
        self.assertEqual([], self.svc.due_for_notification())

    def test_interrupted_additive_migration_can_be_replayed(self):
        from app.core.db import MIGRATIONS_DIR
        old = self.root / "old_migrations"
        old.mkdir()
        for path in MIGRATIONS_DIR.glob("*.sql"):
            if path.name < "017":
                (old / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        db = Database(self.root / "upgrade.sqlite3")
        with patch("app.core.db.MIGRATIONS_DIR", old):
            db.migrate()
        script = (MIGRATIONS_DIR / "017_learning_cycles.sql").read_text(encoding="utf-8")
        with db.session() as conn:
            conn.executescript(script.split("CREATE INDEX", 1)[0])
        result = db.migrate()
        self.assertIn("017_learning_cycles", result.applied)
        self.assertIn("017_learning_cycles", db.migrate().skipped)
        with db.session() as conn:
            self.assertEqual([], conn.execute("PRAGMA foreign_key_check").fetchall())

    def test_format_instruction_cannot_leak_model_solution(self):
        cycle = self.cycle()
        generated = self.agent.generate({})
        generated["answer_format_hint"] = "Например: правильный ответ 9 2."
        with patch.object(self.agent, "generate", return_value=generated):
            step = self.svc.start_step(cycle["id"])
        question = self.oq.get_question(step["question_id"])
        self.assertNotIn("9 2", question.answer_format_hint)
        self.assertNotIn("9 2", step["context"]["generated"]["answer_format_hint"])
