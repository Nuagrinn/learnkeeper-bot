import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from test_learning_cycle_service import CycleFixture
from app.adapters.telegram import learning_cycles as ui
from app.adapters.telegram import bot
from app.features.review_tasks.models import ReviewTask


class LearningCycleTelegramTest(CycleFixture):
    def context(self):
        services = SimpleNamespace(learning_cycles=self.svc, db=self.db, open_questions=self.oq)
        data = {"services": services, "owner_id": 12}
        return SimpleNamespace(bot_data=data, application=SimpleNamespace(bot_data=data), user_data={},
                               bot=SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=7))))

    def update(self, data=None, user=12):
        message = SimpleNamespace(reply_text=AsyncMock())
        query = SimpleNamespace(data=data, answer=AsyncMock(), message=message) if data else None
        return SimpleNamespace(effective_message=message, message=None if data else message,
                               effective_user=SimpleNamespace(id=user), callback_query=query)

    def test_voice_preview_is_durable_and_submission_recovers_without_user_data(self):
        cycle = self.cycle()
        step = self.svc.start_step(cycle["id"])
        context = self.context()
        update = self.update()
        asyncio.run(ui.receive_answer(update, context, step["question_id"], "Модель зависит от запросов", "voice"))
        saved = self.svc.step(step["id"])
        self.assertEqual("voice", saved["draft_source"])
        self.assertEqual(0, self.agent.check_calls)
        context.user_data = {}
        submit = self.update(f"lc:submit:{step['id']}:{saved['draft_revision']}")
        asyncio.run(ui.callback(submit, context))
        self.assertEqual("wait_verify", self.svc.get(cycle["id"])["phase"])

    def test_non_owner_and_disabled_feature_cannot_start(self):
        context = self.context()
        asyncio.run(ui.callback(self.update(f"lc:source:open:{self.question.id}", user=13), context))
        self.assertEqual([], self.svc.list_cycles())
        self.svc.enabled = False
        asyncio.run(ui.callback(self.update(f"lc:source:open:{self.question.id}"), context))
        self.assertEqual([], self.svc.list_cycles())

    def test_source_controls_and_callback_sizes(self):
        cycle = self.cycle()
        keyboards = [ui.cycle_keyboard(cycle, self.svc),
            bot._open_question_item_keyboard(self.oq.get_question(self.question.id), cycles_enabled=True),
            bot._explain_check_item_keyboard("abc123", status="active", cycles_enabled=True),
            bot._mistake_work_item_keyboard("abc123", status="active", cycles_enabled=True)]
        for keyboard in keyboards:
            for row in keyboard.inline_keyboard:
                for button in row:
                    self.assertLessEqual(len(button.callback_data.encode()), 64)
        self.assertTrue(any(b.callback_data.startswith("lc:source:open:") for row in keyboards[1].inline_keyboard for b in row))

    def test_notifications_group_cycle_and_quiz_and_mark_only_after_success(self):
        cycle = self.waiting()
        self.time += timedelta(hours=48)
        context = self.context()
        services = context.bot_data["services"]
        task = ReviewTask(id="r1", topic_id="db05", topic_title="Модели", created_at=datetime(2026, 12, 1),
            due_at=datetime(2026, 12, 5), stage=1, status="active", interval_days=1)
        services.review_tasks = SimpleNamespace(due_for_notification=Mock(return_value=[task]), mark_notified=Mock())
        services.quiz = SimpleNamespace(active_session_for_task=Mock(return_value=None))
        context.bot.send_message.side_effect = RuntimeError("network")
        with self.assertLogs(bot.log, level="ERROR"):
            asyncio.run(bot.notify_due_reviews(context))
        self.assertIsNone(self.svc.get(cycle["id"])["last_notified_date"])
        services.review_tasks.mark_notified.assert_not_called()
        context.bot.send_message.reset_mock(side_effect=True)
        asyncio.run(bot.notify_due_reviews(context))
        context.bot.send_message.assert_awaited_once()
        markup = context.bot.send_message.call_args.kwargs["reply_markup"]
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertTrue(any(v.startswith("lc:step:") for v in callbacks))
        self.assertIn(f"{bot.START_REVIEW_PREFIX}r1", callbacks)
        self.assertIsNotNone(self.svc.get(cycle["id"])["last_notified_date"])
