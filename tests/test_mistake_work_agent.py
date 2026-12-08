from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from app.core.claude_cli import sandbox_cwd
from app.features.mistake_work.agent import (
    ClaudeCliMistakeReviewAgent,
    FakeMistakeReviewAgent,
    MistakeReviewAgentError,
    MistakeReviewInput,
)


class RecordingUsageRecorder:
    def __init__(self):
        self.calls: list[dict[str, object]] = []

    def record(self, **kwargs):
        self.calls.append(kwargs)
        return None


def _request() -> MistakeReviewInput:
    return MistakeReviewInput(
        quiz_session_id="s1",
        topic_id="db01",
        topic_title="Индексы PostgreSQL",
        section="Базы данных",
        session_type="instant",
        score_percent=50,
        correct_count=1,
        total_count=2,
        mistakes=[
            {
                "question_no": 2,
                "question": "Как работает INCLUDE в PostgreSQL index?",
                "selected_label": "A",
                "selected_text": "Как часть ключа",
                "correct_label": "C",
                "correct_text": "Как покрывающая некластеризуемая колонка",
                "explanation": "INCLUDE хранится в leaf tuples и не участвует в сортировке.",
                "source_refs": ["db/indexes.md"],
            }
        ],
        material_context=[],
    )


class MistakeReviewAgentTest(unittest.TestCase):
    def test_fake_agent_returns_full_report(self) -> None:
        result = FakeMistakeReviewAgent().analyze(_request())

        self.assertEqual("fake", result.provider)
        self.assertEqual("normal", result.priority)
        self.assertIn("Индексы PostgreSQL", result.title)
        self.assertTrue(result.weak_concepts)
        self.assertTrue(result.questions_to_revisit)

    def test_claude_agent_parses_wrapper_output(self) -> None:
        calls = []

        def run_command(cmd, **kwargs):
            calls.append((cmd, kwargs))
            payload = {
                "title": "Разбор индексов PostgreSQL",
                "section": "Базы данных",
                "priority": "high",
                "summary": "Путается INCLUDE и ключ индекса.",
                "diagnosis": "Нужно доразобрать устройство B-tree leaf pages.",
                "weak_concepts": ["INCLUDE", "index-only scan"],
                "material_suggestion": {
                    "title": "Индексы PostgreSQL: INCLUDE",
                    "target_section": "Базы данных",
                    "details": "Добавить материал про leaf tuples и visibility map.",
                },
                "questions_to_revisit": [
                    {
                        "question_no": 2,
                        "missed_point": "INCLUDE не часть ключа.",
                        "correct_idea": "INCLUDE колонки хранятся для покрытия запроса.",
                        "practice_prompt": "Объяснить index-only scan на примере.",
                    }
                ],
            }
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {
                        "result": json.dumps(payload, ensure_ascii=False),
                        "total_cost_usd": 0.123456,
                        "usage": {
                            "input_tokens": 10,
                            "cache_creation_input_tokens": 20,
                            "cache_read_input_tokens": 30,
                            "output_tokens": 40,
                            "service_tier": "standard",
                        },
                    },
                    ensure_ascii=False,
                ),
                stderr="",
            )

        usage_recorder = RecordingUsageRecorder()
        agent = ClaudeCliMistakeReviewAgent(
            claude_bin="claude",
            allow_paid_api=True,
            run_command=run_command,
            usage_recorder=usage_recorder,
        )

        result = agent.analyze(_request())

        self.assertEqual("high", result.priority)
        self.assertEqual("Разбор индексов PostgreSQL", result.title)
        self.assertEqual(sandbox_cwd(), calls[0][1]["cwd"])
        self.assertIn("--json-schema", calls[0][0])
        self.assertNotIn("--permission-mode", calls[0][0])
        self.assertIn("--disallowedTools", calls[0][0])
        usage_call = usage_recorder.calls[0]
        self.assertEqual("claude_cli_reported", usage_call["usage_source"])
        self.assertEqual(60, usage_call["input_tokens"])
        self.assertEqual(40, usage_call["output_tokens"])
        self.assertEqual(0.123456, usage_call["estimated_usd"])


def _report_payload():
    return {
        "title": "Разбор индексов PostgreSQL",
        "section": "Базы данных",
        "priority": "normal",
        "summary": "Перепутаны ключ индекса и покрывающие колонки.",
        "diagnosis": "Нужно разделить порядок ключей и хранение дополнительных значений.",
        "weak_concepts": ["INCLUDE", "index-only scan"],
        "material_suggestion": {
            "title": "Покрывающий индекс",
            "target_section": "Базы данных",
            "details": "Добавить пример запроса с покрывающим индексом.",
        },
        "questions_to_revisit": [{
            "question_no": 2,
            "missed_point": "INCLUDE ошибочно принят за часть ключа.",
            "correct_idea": "Колонки INCLUDE хранятся для покрытия запроса.",
            "practice_prompt": "Объясни отличие ключа от покрывающих колонок.",
        }],
    }


def _placeholder_payload():
    payload = _report_payload()
    payload.update(title="Oshibki quiz b01", section="Bazovyi Go",
                   summary="test summary", diagnosis="test diagnosis", weak_concepts=["a", "b", "c"])
    payload["material_suggestion"]["details"] = "d"
    payload["questions_to_revisit"][0].update(missed_point="m", correct_idea="c", practice_prompt="p")
    return payload


class MistakeReviewResponseValidationTest(unittest.TestCase):
    def analyze(self, response, recorder=None):
        stdout = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)
        agent = ClaudeCliMistakeReviewAgent(
            allow_paid_api=True,
            run_command=lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=stdout, stderr=""),
            usage_recorder=recorder,
        )
        return agent.analyze(_request())

    def test_prefers_structured_report_over_text_placeholder(self):
        result = self.analyze({"type": "result", "subtype": "success", "is_error": False,
                               "result": json.dumps(_placeholder_payload()), "structured_output": _report_payload()})
        self.assertEqual(_report_payload()["diagnosis"], result.diagnosis)

    def test_accepts_structured_report_without_text_result(self):
        result = self.analyze({"structured_output": _report_payload()})
        self.assertEqual(_report_payload()["summary"].rstrip("."), result.summary)

    def test_error_envelope_cannot_become_successful_report(self):
        for error in ({"is_error": True}, {"subtype": "error_max_turns"}):
            with self.subTest(error=error), self.assertRaises(MistakeReviewAgentError):
                self.analyze({**error, "result": json.dumps(_report_payload()), "structured_output": _report_payload()})

    def test_invalid_structured_report_cannot_fall_back_to_result(self):
        for structured in (None, [], "invalid", {}, _placeholder_payload()):
            with self.subTest(structured=structured), self.assertRaises(MistakeReviewAgentError):
                self.analyze({"structured_output": structured, "result": json.dumps(_report_payload())})

    def test_placeholder_is_rejected_and_usage_is_unsuccessful(self):
        recorder = RecordingUsageRecorder()
        with self.assertRaises(MistakeReviewAgentError):
            self.analyze({"result": json.dumps(_placeholder_payload())}, recorder)
        self.assertEqual(1, len(recorder.calls))
        self.assertFalse(recorder.calls[0]["success"])
        self.assertEqual("validate", recorder.calls[0]["metadata"]["stage"])

    def test_missing_and_malformed_fields_are_rejected(self):
        changes = [
            {"summary": ""}, {"diagnosis": []}, {"diagnosis": "TODO"},
            {"weak_concepts": "a, b, c"}, {"weak_concepts": ["a", "b", "c"]},
            {"priority": "urgent"}, {"priority": []}, {"material_suggestion": {}},
            {"questions_to_revisit": []}, {"questions_to_revisit": ["question"]},
        ]
        for change in changes:
            payload = _report_payload()
            payload.update(change)
            with self.subTest(change=change), self.assertRaises(MistakeReviewAgentError):
                self.analyze(payload)

    def test_questions_must_refer_to_real_mistakes(self):
        for number in (9, 0, "2", True):
            payload = _report_payload()
            payload["questions_to_revisit"][0]["question_no"] = number
            with self.subTest(number=number), self.assertRaises(MistakeReviewAgentError):
                self.analyze(payload)
        payload = _report_payload()
        payload["questions_to_revisit"] *= 2
        with self.assertRaises(MistakeReviewAgentError):
            self.analyze(payload)

    def test_question_and_suggestion_placeholders_are_rejected(self):
        for field in ("missed_point", "correct_idea", "practice_prompt"):
            payload = _report_payload()
            payload["questions_to_revisit"][0][field] = "x"
            with self.subTest(field=field), self.assertRaises(MistakeReviewAgentError):
                self.analyze(payload)
        payload = _report_payload()
        payload["material_suggestion"]["details"] = "d"
        with self.assertRaises(MistakeReviewAgentError):
            self.analyze(payload)

    def test_invalid_json_raises_agent_error(self):
        for response in ('not JSON', '{"title":', {"result": '{"title":'}, {"content": [{"text": '{"title":'}]}):
            with self.subTest(response=response), self.assertRaises(MistakeReviewAgentError):
                self.analyze(response)


if __name__ == "__main__":
    unittest.main()
