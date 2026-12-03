import copy
import unittest

from app.features.learning_cycles.agent import validate_plan, verdict_for
from app.features.open_questions.agent import _extract_payload


class LearningCycleAgentTest(unittest.TestCase):
    def setUp(self):
        self.criteria = [{"id": "c1"}, {"id": "c2"}]
        self.result = {"verdict": "pass", "critical_error": False, "answer_is_ambiguous": False, "criteria": [
            {"id": "c1", "status": "met", "evidence": "first", "reason": "First condition"},
            {"id": "c2", "status": "met", "evidence": "second", "reason": "Second condition"}]}

    def test_all_criteria_and_literal_evidence_are_required(self):
        self.assertEqual("pass", verdict_for(self.result, self.criteria, "first second"))
        for mutation in ("missing", "duplicate", "invented", "critical", "unknown"):
            result = copy.deepcopy(self.result)
            if mutation == "missing": result["criteria"].pop()
            if mutation == "duplicate": result["criteria"][1]["id"] = "c1"
            if mutation == "invented": result["criteria"][0]["evidence"] = "invented"
            if mutation == "critical": result["critical_error"] = True
            if mutation == "unknown": result["criteria"][1]["status"] = "unobserved"
            with self.subTest(mutation=mutation):
                self.assertEqual("uncertain", verdict_for(result, self.criteria, "first second"))

    def test_false_verdict_is_not_inferred_from_omission(self):
        self.result["verdict"] = "retry"
        self.result["criteria"][1].update(status="unobserved", evidence="")
        self.assertEqual("uncertain", verdict_for(self.result, self.criteria, "first"))

    def test_claude_structured_output_envelope(self):
        self.assertEqual({"target": "x"}, _extract_payload('{"structured_output":{"target":"x"}}', expected=("target",)))

    def test_ambiguity_cannot_be_a_confirmed_error_or_success(self):
        self.result["answer_is_ambiguous"] = True
        self.assertEqual("uncertain", verdict_for(self.result, self.criteria, "first second"))
