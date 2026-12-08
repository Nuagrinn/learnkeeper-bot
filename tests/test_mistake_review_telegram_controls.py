from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.adapters.telegram import bot
from app.features.mistake_work.agent import MistakeReviewAgentError


class MistakeReviewTelegramTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.query = SimpleNamespace(
            from_user=SimpleNamespace(id=42), data='mistake_review:s1',
            answer=AsyncMock(), edit_message_text=AsyncMock(),
        )
        self.session = SimpleNamespace(id='s1', topic_id='b01')
        self.services = SimpleNamespace(
            quiz=SimpleNamespace(get_session=Mock(return_value=self.session),
                                 questions=Mock(return_value=[]), answers=Mock(return_value=[])),
            mistake_review_agent=SimpleNamespace(analyze=Mock(side_effect=MistakeReviewAgentError('Invalid report'))),
            mistake_work=SimpleNamespace(create_item=Mock()),
        )
        self.context = SimpleNamespace(
            application=SimpleNamespace(bot_data={'owner_id': 42, 'services': self.services}),
            user_data={'pending_mistake_reports': {'s1': {'report': 'old unusable report'}}},
        )
        self.update = SimpleNamespace(callback_query=self.query)

    async def test_invalid_report_has_retry_and_cannot_save_stale_preview(self):
        request = SimpleNamespace(mistakes=[{'question_no': 2}])
        with patch.object(bot, '_mistake_questions', return_value=[object()]), \
             patch.object(bot, '_mistake_review_input', return_value=request), \
             patch.object(bot, '_send_long_preview', new_callable=AsyncMock) as preview:
            await bot.mistake_review_callback(self.update, self.context)
        preview.assert_not_awaited()
        self.assertNotIn('s1', self.context.user_data['pending_mistake_reports'])
        self.services.mistake_work.create_item.assert_not_called()
        last = self.query.edit_message_text.await_args
        self.assertIn('Не удалось разобрать ошибки', last.args[0])
        button = last.kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual('Повторить разбор', button.text)
        self.assertEqual('mistake_review:s1', button.callback_data)

    async def test_expired_preview_can_retry_same_session_without_saving(self):
        self.query.data = bot.SAVE_MISTAKE_REPORT_PREFIX + 's1'
        self.context.user_data.clear()
        await bot.save_mistake_report_callback(self.update, self.context)
        self.services.mistake_work.create_item.assert_not_called()
        last = self.query.edit_message_text.await_args
        self.assertIn('проходить его заново не нужно', last.args[0])
        self.assertEqual('mistake_review:s1', last.kwargs['reply_markup'].inline_keyboard[0][0].callback_data)

    async def test_non_owner_cannot_retry_or_clear_pending_report(self):
        self.query.from_user.id = 99
        await bot.mistake_review_callback(self.update, self.context)
        self.services.mistake_review_agent.analyze.assert_not_called()
        self.assertIn('s1', self.context.user_data['pending_mistake_reports'])
        self.query.edit_message_text.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
