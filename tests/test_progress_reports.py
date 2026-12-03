from __future__ import annotations

import asyncio
import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.core.db import Database
from app.core.catalog_registry import CatalogRegistry
from app.features.progress_reports.evidence import build_snapshot, prepare_packet, encoded, prompt_data, MAX_INPUT_CHARS
from app.features.progress_reports.service import ProgressReportService, ReportBusy
from app.features.progress_reports.validation import validate
from app.features.progress_reports.presentation import render, evidence_pages
from app.adapters.telegram import progress_reports as ui

NOW=datetime(2026,12,3,12,tzinfo=timezone.utc)


class Agent:
    provider='test'
    model='test-model'
    timeout_seconds=10

    def __init__(self):self.calls=[];self.hook=None

    def generate(self,packet,correction=''):
        self.calls.append(packet)
        if self.hook:self.hook()
        evidence=packet['evidence'][0]
        claim=dict(text='В сохранённом ответе есть основание для проверки.',kind='observation',
                   evidence_ids=[evidence['id']],limitation='',comparison_id='')
        action=next((a['id'] for a in packet['available_actions'] if a['topic_id']==evidence['topic_id']),'')
        return dict(summary=claim,progress=[],attention=[],quality_notes=[],recommendations=[dict(
            text='Проверь объяснение на новом примере.',success='Самостоятельно объяснить результат.',
            evidence_ids=[evidence['id']],action_id=action)])


class Reports(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.db=Database(self.root/'test.sqlite3');self.db.migrate()
        self.repo=self.root/'repo';self.repo.mkdir()
        (self.repo/'material.md').write_text('# Material',encoding='utf-8')
        self.catalog()
        self.registry=CatalogRegistry(self.db,self.repo);self.registry.refresh()
        with self.db.session() as c:
            for tid in ('b01','b02'):
                c.execute('INSERT INTO topics(id,title,created_at,updated_at) VALUES (?,?,?,?)',(tid,tid,NOW.isoformat(),NOW.isoformat()))
        self.agent=Agent();self.now=NOW
        self.service=ProgressReportService(self.db,self.agent,42,clock=lambda:self.now)

    def tearDown(self):self.tmp.cleanup()

    def catalog(self,extra=''):
        (self.repo/'ROOT.md').write_text('# Materials\n## Go\n<!-- lk:block-id=go -->\n'
            '| # | Тема | Материал | Статус |\n|---|---|---|---|\n'
            '| B01 | Первая тема | [m](material.md) | Готово |\n'
            '| B02 | Вторая тема | - | Планируется |\n'+extra,encoding='utf-8')

    def quiz(self,sid='s1',at='2026-12-01T12:00:00',provider='real',topic='b01',count=2):
        with self.db.session() as c:
            c.execute('''INSERT INTO quiz_sessions(id,topic_id,status,question_count,started_at,finished_at,
                correct_count,total_count,score_percent,generator_provider,generator_model,prompt_version)
                VALUES (?,?,'finished',?,?,?,?,?,50,?,'model','v1')''',
                (sid,topic,count,at,at,count//2,count,provider))
            for i in range(count):
                qid=f'{sid}q{i}'
                c.execute('INSERT INTO questions VALUES (?,?,?,?,?,?,?,?)',(qid,sid,i+1,'Что произойдёт?',
                    json.dumps(['Правильный вариант','Иной вариант']),0,'Пояснение','[]'))
                c.execute('INSERT INTO answers VALUES (?,?,?,?,?,?)',(qid,sid,qid,i%2,int(i%2==0),at))

    def explanation(self,rid='e1',at='2026-12-02T12:00:00',text='Моё объяснение',deleted=None,provider='real'):
        with self.db.session() as c:
            c.execute('''INSERT INTO explanation_checks(id,topic_id,topic_title,explanation_text,created_at,updated_at,deleted_at,agent_provider)
                VALUES (?,'b01','Первая тема',?,?,?,?,?)''',(rid,text,at,at,deleted,provider))

    def open(self,rid='o1',deleted=None,provider='real',cycle=False):
        at='2026-12-02T09:00:00+00:00'
        with self.db.session() as c:
            c.execute('''INSERT INTO open_questions(id,topic_id,topic_title,question_text,created_at,updated_at,deleted_at,generator_provider)
                VALUES (?,'b01','Первая тема','Объясни поведение',?,?,?,?)''',('q'+rid,at,at,deleted,provider))
            c.execute('''INSERT INTO open_question_attempts(id,open_question_id,answer_text,checker_provider,created_at)
                VALUES (?,?,'Исходный ответ','real',?)''',(rid,'q'+rid,at))
            if cycle:
                c.execute('''INSERT INTO learning_cycles(id,source_type,source_id,creation_key,topic_id,topic_title,source_json,created_at,updated_at)
                    VALUES (?,'open','source',?,'b01','Первая тема','{}',?,?)''',('c'+rid,rid,at,at))
                ctx={'criteria':[{'id':'c1','criterion':'Объяснить'}],'generated':{'solution':'NEVER PENDING SOLUTION','case_key':'one'}}
                result={'effective_verdict':'pass','independent':True,'criteria':[{'id':'c1','status':'met','evidence':'Исходный ответ','reason':'ясно'}]}
                c.execute('''INSERT INTO learning_cycle_steps(id,cycle_id,cycle_revision,kind,status,question_id,attempt_id,context_json,result_json,help_used,created_at,updated_at)
                    VALUES (?,?,1,'verify','checked',?,?,?,?,0,?,?)''',('step'+rid,'c'+rid,'q'+rid,rid,json.dumps(ctx),json.dumps(result),at,at))

    def test_normalization_exclusions_and_unknown_help(self):
        self.quiz();self.quiz('fake',provider='fake');self.explanation();self.explanation('deleted',deleted='2026-12-02')
        self.open();self.open('removed',deleted='2026-12-02');self.open('fake',provider='fake');self.open('cycle',cycle=True)
        snap=self.service.snapshot();packet=prepare_packet(snap,'overview')
        self.assertEqual(4,snap['facts']['attempts'])
        self.assertEqual({'quiz':1,'explanation':1,'open':1,'cycle':1},snap['facts']['by_kind'])
        self.assertEqual(3,snap['facts']['help_unknown'])
        self.assertNotIn('NEVER PENDING SOLUTION',encoded(packet))
        self.assertNotIn('open:removed',encoded(packet))
        cycle=next(e for e in packet['evidence'] if e['kind']=='cycle')
        self.assertTrue(cycle['independent']);self.assertFalse(cycle['help_used'])

    def test_moscow_calendar_and_period_boundaries(self):
        self.quiz('boundary',at='2026-11-26T15:00:00')
        self.quiz('before',at='2026-11-26T14:59:59')
        self.quiz('end',at='2026-12-03T15:00:00')
        p=prepare_packet(self.service.snapshot(),'7')
        self.assertEqual(1,p['facts']['period_attempts'])
        self.assertEqual(1,p['facts']['previous_period_attempts'])
        self.explanation(at='2026-12-02T23:59:00')
        s=self.service.snapshot()
        e=next(e for e in s['attempts'] if e['id']=='explain:e1')
        self.assertEqual('2026-12-02T20:59:00+00:00',e['date'])

    def test_initial_cache_and_new_attempt_since_baseline(self):
        self.quiz();r,cached=self.service.generate('one')
        self.assertFalse(cached);self.assertEqual('ready',r['status']);self.assertEqual(1,len(self.agent.calls))
        same,cached=self.service.generate('two')
        self.assertTrue(cached);self.assertEqual(r['id'],same['id']);self.assertEqual(1,len(self.agent.calls))
        same,cached=self.service.generate('one')
        self.assertTrue(cached);self.assertEqual(r['id'],same['id'])
        self.now+=timedelta(days=1)
        self.explanation(at='2026-12-04T12:00:00')
        fresh,_=self.service.generate('three')
        self.assertEqual(1,fresh['input']['facts']['new_attempts'])
        self.assertEqual(1,fresh['input']['facts']['period_attempts'])
        self.assertEqual(r['created_at'],fresh['input']['baseline_at'])

    def test_no_recent_activity_and_empty_history_skip_agent(self):
        r,_=self.service.generate('empty');self.assertEqual('no_history',r['output']['reason'])
        self.quiz(at='2026-07-01T12:00:00')
        r,_=self.service.generate('week',mode='7')
        self.assertEqual('no_new_attempts',r['output']['reason']);self.assertEqual([],self.agent.calls)
        self.assertIn('Последняя попытка: 01.07.2026',render(r,now=NOW))

    def test_source_correction_removes_copied_answers(self):
        self.explanation(text='PRIVATE ORIGINAL');r,_=self.service.generate('one')
        self.assertIn('PRIVATE ORIGINAL',encoded(r['input']))
        with self.db.session() as c:c.execute("UPDATE explanation_checks SET deleted_at='2026-12-03' WHERE id='e1'")
        old=self.service.get(r['id'])
        self.assertEqual('invalidated',old['status']);self.assertEqual({},old['input']);self.assertEqual({},old['output'])
        self.assertNotIn('PRIVATE ORIGINAL',render(old))

    def test_question_and_answer_edits_invalidate(self):
        self.quiz();r,_=self.service.generate('one')
        with self.db.session() as c:c.execute("UPDATE questions SET correct_index=1 WHERE id='s1q0'")
        self.assertEqual('invalidated',self.service.get(r['id'])['status'])

    def test_change_during_generation_cannot_publish(self):
        self.explanation()
        def remove():
            with self.db.session() as c:c.execute("DELETE FROM explanation_checks WHERE id='e1'")
        self.agent.hook=remove
        with self.assertRaisesRegex(ValueError,'История изменилась'):self.service.generate('one')
        self.assertEqual([],self.service.history())

    def test_one_running_job_and_no_cross_owner_read(self):
        with self.db.session() as c:
            c.execute('INSERT INTO progress_report_jobs VALUES (?,?,?,?,?,?)',('running',42,'running',(NOW+timedelta(minutes=5)).isoformat(),None,NOW.isoformat()))
        with self.assertRaises(ReportBusy):self.service.generate('next')
        with self.assertRaises(ReportBusy):self.service.generate('running')
        with self.assertRaises(ValueError):self.service.get('unknown')

    def test_failed_agent_returns_honest_fallback_and_retries_next_request(self):
        self.quiz()
        def fail():raise RuntimeError('private provider error')
        self.agent.hook=fail
        r,_=self.service.generate('fail')
        self.assertEqual('factual',r['status']);self.assertIn('Разбор агента сейчас не получился',render(r))
        self.assertNotIn('private provider',encoded(r))
        self.agent.hook=None
        r,cached=self.service.generate('retry');self.assertFalse(cached);self.assertEqual('ready',r['status'])

    def test_catalog_scope_change_is_separate_from_learning(self):
        self.quiz();r,_=self.service.generate('one')
        self.catalog('| B03 | Добавлена | - | Планируется |\n');self.registry.refresh()
        s=self.service.snapshot();p=prepare_packet(s,'since',r['input'])
        self.assertEqual(['b03'],p['catalog_change']['added']);self.assertEqual(0,p['facts']['new_attempts'])
        node=self.service.snapshot('block:go');self.assertEqual({'b01','b02','b03'},set(node['scope_ids']))
        with self.assertRaises(ValueError):self.service.snapshot('block:gone')

    def test_bounded_sampling_keeps_successes_and_full_counts(self):
        self.quiz(count=140)
        self.explanation(text='длинный ответ '*1000)
        p=prepare_packet(self.service.snapshot(),'overview')
        self.assertLessEqual(len(encoded(prompt_data(p))),MAX_INPUT_CHARS)
        self.assertEqual(141,p['sampling']['total_evidence'])
        self.assertTrue(any(e.get('grader_correct') is True for e in p['evidence']))
        self.assertTrue(any(e.get('grader_correct') is False for e in p['evidence']))
        self.assertFalse(next(e for e in p['evidence'] if e['kind']=='explanation')['answer_complete'])
        self.assertEqual(2,p['facts']['attempts'])

    def test_validation_rejects_fake_refs_numbers_progress_and_actions(self):
        self.quiz();p=prepare_packet(self.service.snapshot(),'overview');good=self.agent.generate(p)
        validate(good,p)
        for mutate in (
            lambda x:x['summary'].update(evidence_ids=['invented']),
            lambda x:x['summary'].update(text='Освоено 90%'),
            lambda x:x.update(progress=[x['summary']]),
            lambda x:x['recommendations'][0].update(action_id='topic:missing'),
            lambda x:x['summary'].update(kind='hypothesis',limitation=''),
        ):
            bad=copy.deepcopy(good);mutate(bad)
            with self.assertRaises(ValueError):validate(bad,p)

    def test_expired_generation_cannot_publish(self):
        self.quiz()
        self.agent.hook=lambda:setattr(self,'now',NOW+timedelta(hours=1))
        with self.assertRaisesRegex(ValueError,'прервана'):self.service.generate('expired')
        self.assertEqual([],self.service.history())

    def test_dispute_purges_old_report_and_excludes_answer_content(self):
        self.open(cycle=True);r,_=self.service.generate('one')
        with self.db.session() as c:c.execute("UPDATE learning_cycles SET reason='disputed' WHERE id='co1'")
        self.assertEqual({},self.service.get(r['id'])['input'])
        p=prepare_packet(self.service.snapshot(),'overview')
        self.assertNotIn('Исходный ответ',encoded(p))

    def test_rolling_window_cache_updates_when_event_leaves_window(self):
        self.quiz(at='2026-11-26T15:30:00')
        first,_=self.service.generate('first',mode='7')
        self.assertEqual(1,first['input']['facts']['period_attempts'])
        self.now+=timedelta(hours=1)
        second,cached=self.service.generate('second',mode='7')
        self.assertFalse(cached);self.assertEqual(0,second['input']['facts']['period_attempts'])

    def test_private_chat_and_owner_required_before_generation(self):
        context=SimpleNamespace(application=SimpleNamespace(bot_data={'owner_id':42}))
        for uid,chat in ((13,'private'),(42,'group')):
            update=SimpleNamespace(effective_user=SimpleNamespace(id=uid),effective_chat=SimpleNamespace(type=chat),
                callback_query=None,effective_message=SimpleNamespace(reply_text=AsyncMock()))
            self.assertFalse(asyncio.run(ui.allowed(update,context)))
        update.effective_user.id=42;update.effective_chat.type='private'
        self.assertTrue(asyncio.run(ui.allowed(update,context)))

    def test_command_schedules_background_generation_and_edits_placeholder(self):
        self.quiz()
        scheduled=[]
        app=SimpleNamespace(bot_data={'owner_id':42,'services':SimpleNamespace(progress_reports=self.service)},
                            create_task=lambda task,**kwargs:scheduled.append(task))
        context=SimpleNamespace(application=app,user_data={},args=[])
        placeholder=SimpleNamespace(edit_text=AsyncMock())
        update=SimpleNamespace(update_id=123,effective_user=SimpleNamespace(id=42),
            effective_chat=SimpleNamespace(type='private'),callback_query=None,
            effective_message=SimpleNamespace(reply_text=AsyncMock(return_value=placeholder)))
        async def run():
            await ui.command(update,context)
            self.assertEqual([],self.agent.calls)
            self.assertEqual(1,len(scheduled))
            await scheduled[0]
        asyncio.run(run())
        self.assertIn('Отчёт об обучении',placeholder.edit_text.call_args.args[0])
        self.assertEqual('sent',self.service.history()[0]['delivery_status'])

    def test_progress_requires_same_persistent_criterion_pair(self):
        self.open('a',cycle=True);self.open('b',cycle=True)
        with self.db.session() as c:c.execute("UPDATE learning_cycle_steps SET cycle_id='ca' WHERE id='stepb'")
        p=prepare_packet(self.service.snapshot(),'overview')
        self.assertEqual(1,len(p['comparisons']))
        result=self.agent.generate(p)
        claim=copy.deepcopy(result['summary'])
        claim.update(evidence_ids=['open:a','open:b'],comparison_id=p['comparisons'][0]['id'])
        result['progress']=[claim]
        validate(result,p)
        result['progress'][0]['comparison_id']='invented'
        with self.assertRaises(ValueError):validate(result,p)
        self.now=NOW+timedelta(days=20)
        p=prepare_packet(self.service.snapshot(),'7')
        self.assertEqual([],p['comparisons'])

    def test_report_and_evidence_fit_telegram_and_delivery_is_separate(self):
        self.quiz();r,_=self.service.generate('one')
        self.assertLess(len(render(r)),3800)
        self.assertTrue(all(len(p)<3800 for p in evidence_pages(r)))
        callbacks=[b.callback_data for row in ui.keyboard(r).inline_keyboard for b in row if b.callback_data]
        self.assertTrue(all(len(c.encode())<=64 for c in callbacks))
        self.service.delivery(r['id'],'unknown')
        self.assertEqual('unknown',self.service.get(r['id'])['delivery_status'])
        self.assertEqual(1,len(self.agent.calls))


if __name__=='__main__':unittest.main()
