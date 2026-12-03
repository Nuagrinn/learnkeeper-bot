from __future__ import annotations

from dataclasses import asdict

from app.features.explain_check.service import ExplainCheckService
from app.features.mistake_work.service import MistakeWorkService


def load_source(db, open_questions, kind: str, source_id: str) -> dict:
    if kind == "open":
        question = open_questions.get_question(source_id)
        if not question or question.origin == "learning_cycle" or question.status != "answered":
            raise ValueError("Выбери проверенный обычный открытый вопрос.")
        attempt = open_questions.latest_attempt(question.id)
        if not attempt:
            raise ValueError("Исходный ответ не найден.")
        return {"type": kind, "id": attempt.id, "question_id": question.id,
                "topic_id": question.topic_id, "topic_title": question.topic_title,
                "question": question.question_text, "answer_text": attempt.answer_text,
                "report": asdict(attempt)}
    if kind == "explain":
        item = ExplainCheckService(db).get_item(source_id)
    elif kind == "mistake":
        item = MistakeWorkService(db).get_item(source_id)
    else:
        raise ValueError("Неизвестный источник проработки.")
    if not item or item.status == "deleted":
        raise ValueError("Исходный отчёт не найден.")
    return {"type": kind, "id": item.id, "topic_id": item.topic_id,
            "topic_title": item.topic_title,
            "answer_text": item.explanation_text if kind == "explain" else "",
            "report": asdict(item)}
