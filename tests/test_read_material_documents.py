from __future__ import annotations

import codecs
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telegram.error import TimedOut

from app.adapters.telegram import bot
from app.core.repo import RepoService


class MaterialDocumentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = RepoService(self.root)

    def test_markdown_preserves_utf8_tables_code_and_newlines(self):
        raw = '# Слайсы\r\n\r\n| A | Б |\r\n|---|---|\r\n```go\r\ns := []int{1}\r\n```\r\n'.encode('utf-8')
        source = self.root / 'review.md'
        source.write_bytes(raw)
        document = bot._read_material_input_file(self.repo, 'b01', 'review.md')
        self.assertEqual('b01-review.md', document.filename)
        self.assertEqual('text/markdown', document.mimetype)
        self.assertEqual(codecs.BOM_UTF8 + raw, document.input_file_content)
        self.assertEqual(raw, source.read_bytes())

    def test_existing_bom_and_markdown_extension_are_supported(self):
        raw = codecs.BOM_UTF8 + '# Тема'.encode('utf-8')
        (self.root / 'review.MARKDOWN').write_bytes(raw)
        document = bot._read_material_input_file(self.repo, 'b01', 'review.MARKDOWN')
        self.assertEqual('text/markdown', document.mimetype)
        self.assertEqual(raw, document.input_file_content)

    def test_non_markdown_is_not_reencoded(self):
        raw = b'%PDF-1.7\r\n\xff'
        (self.root / 'review.pdf').write_bytes(raw)
        document = bot._read_material_input_file(self.repo, 'b01', 'review.pdf')
        self.assertEqual(raw, document.input_file_content)
        self.assertEqual('application/pdf', document.mimetype)

    def test_missing_and_invalid_utf8_markdown_are_not_uploaded(self):
        (self.root / 'bad.md').write_bytes(b'\xff')
        for path in ('missing.md', 'bad.md'):
            self.assertIsNone(bot._read_material_input_file(self.repo, 'b01', path))

    def test_attachment_cannot_escape_repository(self):
        nested = self.root / 'repo'
        nested.mkdir()
        (self.root / 'private.md').write_text('private', encoding='utf-8')
        repo = RepoService(nested)
        self.assertIsNone(repo.read_material_bytes('../private.md'))
        self.assertIsNone(repo.read_material_bytes(str(self.root / 'private.md')))
        (nested / 'inside.md').write_bytes(b'# Inside')
        self.assertEqual(b'# Inside', repo.read_material_bytes('inside.md'))


class ReadMaterialCallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = RepoService(self.root)
        self.topic = SimpleNamespace(id='b01', title='Слайсы <и> массивы', source_paths=['review.md'])
        (self.root / 'review.md').write_text('# Материал', encoding='utf-8')
        self.repo.get_topic = Mock(return_value=self.topic)
        self.query = SimpleNamespace(
            from_user=SimpleNamespace(id=42), data='read_material_topic:b01',
            answer=AsyncMock(), edit_message_text=AsyncMock(),
        )
        self.update = SimpleNamespace(callback_query=self.query)
        self.context = SimpleNamespace(
            application=SimpleNamespace(bot_data={'owner_id': 42, 'services': SimpleNamespace(repo=self.repo)}),
            bot=SimpleNamespace(send_document=AsyncMock()),
        )
        self.sync = AsyncMock(return_value=None)
        self.patcher = patch.object(bot, '_sync_materials_repo', self.sync)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    async def test_sends_each_document_once_excludes_practice_and_keeps_mime(self):
        (self.root / 'extra.markdown').write_text(
            '---\nlk:\n  assessment: false\n---\n# Дополнение', encoding='utf-8')
        (self.root / 'practice.go').write_text('package main', encoding='utf-8')
        self.topic.source_paths = ['review.md', 'extra.markdown', 'practice.go', 'review.md']
        await bot.read_material_topic_callback(self.update, self.context)
        calls = self.context.bot.send_document.await_args_list
        self.assertEqual(2, len(calls))
        self.assertEqual(['b01-review.md', 'b01-extra.markdown'], [c.kwargs['document'].filename for c in calls])
        for call in calls:
            self.assertEqual(42, call.kwargs['chat_id'])
            self.assertEqual('text/markdown', call.kwargs['document'].mimetype)
            self.assertTrue(call.kwargs['disable_content_type_detection'])
            self.assertIsNone(call.kwargs['parse_mode'])
        result = self.query.edit_message_text.await_args.args[0]
        self.assertIn('Материал отправлен', result)
        self.assertNotIn('github', result)

    async def test_resolves_topic_after_sync_and_uses_updated_file(self):
        (self.root / 'new.md').write_text('# Новый материал', encoding='utf-8')
        async def sync(*args):
            self.repo.get_topic.return_value = SimpleNamespace(id='b01', title='Новая тема', source_paths=['new.md'])
        self.sync.side_effect = sync
        await bot.read_material_topic_callback(self.update, self.context)
        document = self.context.bot.send_document.await_args.kwargs['document']
        self.assertEqual('b01-new.md', document.filename)
        self.assertIn('Новый материал'.encode('utf-8'), document.input_file_content)

    async def test_non_owner_cannot_send_files(self):
        self.query.from_user.id = 99
        await bot.read_material_topic_callback(self.update, self.context)
        self.context.bot.send_document.assert_not_awaited()
        self.sync.assert_not_awaited()
        self.assertTrue(self.query.answer.await_args.kwargs['show_alert'])

    async def test_timeout_does_not_retry_or_claim_success(self):
        self.context.bot.send_document.side_effect = TimedOut()
        await bot.read_material_topic_callback(self.update, self.context)
        self.context.bot.send_document.assert_awaited_once()
        self.assertIn('Не удалось подтвердить', self.query.edit_message_text.await_args.args[0])

    async def test_missing_file_is_reported_without_empty_upload(self):
        self.topic.source_paths = ['missing.md']
        await bot.read_material_topic_callback(self.update, self.context)
        self.context.bot.send_document.assert_not_awaited()
        self.assertIn('не найдены', self.query.edit_message_text.await_args.args[0])

    async def test_partially_missing_material_does_not_hide_the_failure(self):
        self.topic.source_paths += ['missing.md']
        await bot.read_material_topic_callback(self.update, self.context)
        self.context.bot.send_document.assert_awaited_once()
        self.assertIn('Часть файлов темы недоступна', self.query.edit_message_text.await_args.args[0])


if __name__ == '__main__':
    unittest.main()
