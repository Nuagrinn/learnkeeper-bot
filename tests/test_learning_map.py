from __future__ import annotations

import copy
import asyncio
import hashlib
import hmac
import json
import sqlite3
import tempfile
import time
import threading
import unittest
from datetime import datetime,timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from urllib.parse import urlencode

from app.adapters.web.auth import validate_init_data,AuthError,Sessions
from app.adapters.web.server import handler_for
from app.core.catalog import CatalogLoader
from app.core.catalog_graph import CatalogError
from app.core.catalog_registry import CatalogRegistry
from app.core.db import Database
from app.core.repo import RepoTopic
from app.features.learning_map.evidence import criterion_rows
from app.features.learning_map.service import LearningMapService,start_token
from app.features.learning_map.criteria import bind
from app.adapters.telegram.bot import _section_tree,_section_token,_section_selection,_map_start

NOW = datetime(2026,12,3,12,tzinfo=timezone.utc)
TABLE = '| # | Тема | Материал | Статус |\n|---|---|---|---|\n'


class MapFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root/'repo'; self.repo.mkdir()
        self.db = Database(self.root/'map.sqlite3'); self.db.migrate()
        (self.repo/'material.md').write_text('# Материал\nПравило.',encoding='utf-8')
        self.catalog()
        self.registry = CatalogRegistry(self.db,self.repo)
        self.assertTrue(self.registry.refresh())
        self.service = LearningMapService(self.db.path,42,now=lambda:NOW)
        with self.db.session() as c:
            c.execute("INSERT INTO topics(id,title,created_at,updated_at) VALUES ('b01','Тема',?,?)",(NOW.isoformat(),NOW.isoformat()))

    def tearDown(self): self.tmp.cleanup()

    def catalog(self,heading='Блок',block='stable',rows=None):
        if rows is None: rows='| B01 | Тема | [m](material.md) | Готово |\n| B02 | Новая тема | - | Планируется |\n'
        (self.repo/'ROOT.md').write_text(f'# Материалы\n## {heading}\n<!-- lk:block-id={block} -->\n\n'+TABLE+rows,encoding='utf-8')

    def quiz(self,id='q1'):
        with self.db.session() as c:
            c.execute("INSERT INTO quiz_sessions(id,topic_id,status,question_count,started_at,finished_at,score_percent,correct_count,total_count) VALUES (?,'b01','finished',4,?,?,50,2,4)",(id,NOW.isoformat(),NOW.isoformat()))

    def cycle_attempt(self,id='a1',verdict='retry',case='one',help=False,day=1,cycle='cycle1',independent=False):
        at=f'2026-12-0{day}T12:00:00+00:00'
        status={'retry':'failed','pass':'met','uncertain':'unobserved'}[verdict]
        ctx={'criteria':[{'id':'c1','criterion':'Объяснить поведение'}],'generated':{'case_key':case,'solution':'SECRET SOLUTION'}}
        result={'effective_verdict':verdict,'help_used':help,'independent':independent,'criteria':[{'id':'c1','status':status,'evidence':'ответ','reason':'Основание'}]}
        with self.db.session() as c:
            c.execute("INSERT OR IGNORE INTO learning_cycles(id,source_type,source_id,creation_key,topic_id,topic_title,source_json,created_at,updated_at) VALUES (?,'open','src',?,'b01','Тема','{}',?,?)",(cycle,cycle,at,at))
            c.execute("INSERT INTO open_questions(id,topic_id,topic_title,question_text,created_at,updated_at) VALUES (?,'b01','Тема','Задание',?,?)",('q'+id,at,at))
            c.execute("INSERT INTO open_question_attempts(id,open_question_id,answer_text,created_at) VALUES (?,?,'ответ',?)",(id,'q'+id,at))
            c.execute("INSERT INTO learning_cycle_steps(id,cycle_id,cycle_revision,kind,status,question_id,attempt_id,context_json,result_json,help_used,created_at,updated_at) VALUES (?,?,1,'practice','checked',?,?,?,?,?,?,?)",('s'+id,cycle,'q'+id,id,json.dumps(ctx),json.dumps(result),help,at,at))

    def test_population_and_fixed_focus(self):
        self.quiz()
        data=self.service.state(); self.assertEqual((1,2),(data['summary']['seen'],data['summary']['total']))
        self.service.set_focus(self.db,'block:stable')
        self.catalog(rows='| B01 | Тема | [m](material.md) | Готово |\n| B02 | Новая | - | Планируется |\n| B03 | Позже | - | Планируется |\n')
        self.registry.refresh(); data=self.service.state()
        self.assertEqual(3,data['summary']['total']); self.assertEqual(2,data['focus']['scope_total'])

    def test_rename_move_delete_restore_keeps_history(self):
        self.quiz(); self.catalog(heading='Другое имя'); self.registry.refresh()
        self.assertEqual('Другое имя',self.service.state()['nodes'][0]['title'])
        self.catalog(heading='Новый блок',block='other'); self.registry.refresh()
        data=self.service.state('entry:b01'); self.assertEqual(1,data['detail']['total'])
        self.assertIn('entry:b01',data['diff']['moved'])
        self.catalog(rows=''); self.registry.refresh()
        data=self.service.state('entry:b01'); self.assertEqual(1,data['detail']['total']); self.assertEqual(0,data['summary']['total'])
        self.catalog(); self.registry.refresh(); data=self.service.state('entry:b01')
        self.assertEqual(1,data['detail']['total']); self.assertFalse(next(n for n in data['nodes'] if n['id']=='entry:b01')['archived'])
        self.assertIn('entry:b01',data['diff']['added'])

    def test_invalid_source_retains_last_good_revision(self):
        before=self.service.state()['catalog_revision']
        for content in ['# broken','## Bad\n<!-- lk:block-id=x -->\n'+TABLE+'| B01 | broken | Готово |\n',
                        '## Bad\n<!-- lk:block-id=x -->\n'+TABLE+'| B01 | T | [m](missing.md) | Готово |\n']:
            (self.repo/'ROOT.md').write_text(content,encoding='utf-8')
            self.assertFalse(self.registry.refresh()); data=self.service.state()
            self.assertEqual(before,data['catalog_revision']);self.assertTrue(data['sync_error'])

    def test_explicit_empty_and_notification_scope(self):
        self.assertEqual({'b01'},self.registry.available_topic_ids())
        (self.repo/'ROOT.md').write_text('# Материалы\n<!-- lk:empty-catalog -->\n',encoding='utf-8')
        self.assertTrue(self.registry.refresh())
        self.assertEqual(set(),self.registry.available_topic_ids())
        self.assertEqual(0,self.service.state()['summary']['total'])

    def test_archived_cycle_link_offers_management_without_generation(self):
        self.cycle_attempt()
        self.catalog(rows='');self.registry.refresh()
        with self.db.session() as conn:
            cycle=dict(conn.execute("SELECT * FROM learning_cycles WHERE id='cycle1'").fetchone())
        cycle['plan']={}
        svc=SimpleNamespace(get=lambda value:cycle)
        services=SimpleNamespace(db=self.db,learning_cycles=svc,settings=SimpleNamespace(learning_map_enabled=True,tg_user_id=42,learning_map_bot_username='bot'))
        svc.enabled=True
        data={'services':services}
        context=SimpleNamespace(application=SimpleNamespace(bot_data=data),bot_data=data,user_data={})
        update=SimpleNamespace(effective_message=SimpleNamespace(reply_text=AsyncMock()))
        with patch('app.adapters.telegram.bot._sync_materials_repo',new=AsyncMock()):
            asyncio.run(_map_start(update,context,start_token('mapc','cycle1')))
        kwargs=update.effective_message.reply_text.call_args.kwargs
        callbacks=[b.callback_data for row in kwargs['reply_markup'].inline_keyboard for b in row]
        self.assertTrue(any(c.startswith('lc:close:') for c in callbacks))
        self.assertTrue(any(c.startswith('lc:history:') for c in callbacks))
        self.assertFalse(any(c.startswith(('lc:plan:','lc:step:','lc:restart:')) for c in callbacks))

    def test_book_reference_and_empty_blocks(self):
        (self.repo/'index.md').write_text('# Book\n| Topic id | Глава | Материал | Статус |\n|---|---|---|---|\n| DDIA01 | One | [m](material.md) | Готово |\n',encoding='utf-8')
        (self.repo/'ROOT.md').write_text('## Книги\n<!-- lk:block-id=books -->\n'+TABLE+'| BK01 | Book | [i](index.md) | Планируется |\n\n## Ref\n<!-- lk:block-id=ref mode=reference -->\n'+TABLE+'| GI01 | Ref | [m](material.md) | Планируется |\n\n## Empty\n<!-- lk:block-id=empty -->\n',encoding='utf-8')
        self.assertTrue(self.registry.refresh()); self.assertEqual(1,self.service.state()['summary']['total'])
        (self.repo/'index.md').write_text('# Missing table',encoding='utf-8')
        self.assertFalse(self.registry.refresh()); self.assertEqual(1,self.service.state()['summary']['total'])

    def test_cycle_is_one_attempt_not_two_and_has_no_solution(self):
        self.cycle_attempt()
        data=self.service.state('entry:b01')
        self.assertEqual(1,data['detail']['total']); self.assertEqual('single',data['detail']['criteria'][0]['state'])
        self.assertNotIn('SECRET SOLUTION',json.dumps(data))

    def test_repeated_distinct_cases_uncertain_and_help(self):
        self.cycle_attempt('a1',day=1); self.cycle_attempt('a2',case='two',day=2)
        self.cycle_attempt('a3',verdict='uncertain',case='three',day=2)
        self.cycle_attempt('a4',verdict='pass',case='four',help=True,day=3)
        row=self.service.state('entry:b01')['detail']['criteria'][0]
        self.assertTrue(row['repeated']); self.assertFalse(row['persistent']); self.assertEqual(2,row['failures'])
        self.cycle_attempt('a5',case='five',day=3)
        self.assertTrue(self.service.state('entry:b01')['detail']['criteria'][0]['persistent'])
        self.cycle_attempt('a6',verdict='pass',case='six',day=3,independent=True)
        row=self.service.state('entry:b01')['detail']['criteria'][0]
        self.assertFalse(row['repeated']);self.assertEqual(0,row['failures'])

    def test_local_criteria_do_not_merge_between_cycles(self):
        self.cycle_attempt('a1',cycle='one');self.cycle_attempt('a2',cycle='two')
        rows=self.service.state('entry:b01')['detail']['criteria']
        self.assertEqual(2,len(rows));self.assertFalse(any(c['repeated'] for c in rows))

    def test_dispute_stays_excluded_after_resume(self):
        self.cycle_attempt('a1'); self.cycle_attempt('a2',case='two')
        with self.db.session() as c:
            c.execute("INSERT INTO learning_cycle_events(cycle_id,kind,payload_json,created_at) VALUES ('cycle1','paused','{\"reason\":\"disputed\"}',?)",(NOW.isoformat(),))
        data=self.service.state('entry:b01');self.assertFalse(data['detail']['criteria'][0]['repeated'])
        self.assertTrue(all(e['result']=='disputed' for e in data['detail']['history']))

    def test_alias_dedupes_and_split_does_not_inherit_results(self):
        self.quiz();self.catalog(rows='| B03 | Renamed | [m](material.md) | Готово |\n')
        (self.repo/'learning-map.json').write_text(json.dumps({'aliases':{'b01':'b03'}}),encoding='utf-8')
        self.assertTrue(self.registry.refresh()); self.assertEqual(1,self.service.state('entry:b01')['detail']['total'])
        (self.repo/'learning-map.json').write_text(json.dumps({'lineage':[{'kind':'split','from':['b01'],'to':['b03']}]}),encoding='utf-8')
        self.assertTrue(self.registry.refresh()); self.assertEqual(0,self.service.state('entry:b03')['detail']['total'])

    def test_criterion_version_cannot_change_meaning(self):
        meta={'criteria':[{'topic_id':'b01','id':'prediction','version':1,'text':'Predict'}]}
        path=self.repo/'learning-map.json';path.write_text(json.dumps(meta),encoding='utf-8');self.assertTrue(self.registry.refresh())
        meta['criteria'][0]['text']='Different';path.write_text(json.dumps(meta),encoding='utf-8');self.assertFalse(self.registry.refresh())
        meta['criteria'][0]['version']=2;path.write_text(json.dumps(meta),encoding='utf-8');self.assertTrue(self.registry.refresh())
        plan={'criteria':[{'id':'c1','criterion':'Different'}]};self.assertEqual(2,bind(plan,meta['criteria'])['criteria'][0]['map_version'])

    def test_read_only_request_does_not_change_database(self):
        with self.db.session() as c: before=c.execute('SELECT total_changes()').fetchone()[0]
        self.service.state();self.assertEqual(0,before)
        with self.service.connection() as c:
            with self.assertRaises(sqlite3.OperationalError): c.execute("DELETE FROM topics")


def signed(owner=42,at=1000,extra=None):
    fields={'auth_date':str(at),'user':json.dumps({'id':owner}),**(extra or {})}
    key=hmac.new(b'WebAppData',b'token',hashlib.sha256).digest()
    fields['hash']=hmac.new(key,'\n'.join(f'{k}={v}' for k,v in sorted(fields.items())).encode(),hashlib.sha256).hexdigest()
    return urlencode(fields)


class AuthenticationTest(unittest.TestCase):
    def test_signed_owner_and_rejections(self):
        self.assertEqual(42,validate_init_data(signed(),'token',42,now=1001))
        for data,now in [(signed(owner=43),1001),(signed(),1500),(signed(),900),(signed()+'&user=x',1001),(signed().replace('1000','1001'),1001)]:
            with self.assertRaises(AuthError):validate_init_data(data,'token',42,now=now)

    def test_session_tampering_expiry_and_owner(self):
        session=Sessions('token',42);token=session.issue(now=1000)
        self.assertTrue(session.validate(token,now=1001));self.assertFalse(session.validate(token+'x',now=1001))
        self.assertFalse(session.validate(token,now=45000));self.assertFalse(Sessions('token',43).validate(token,now=1001))

    def test_http_private_and_no_traversal(self):
        fixture=MapFixture();fixture.setUp()
        settings=SimpleNamespace(telegram_bot_token='token',tg_user_id=42,db_path=fixture.db.path,learning_map_bot_username='bot',learning_map_url='https://example.test/learning-map/')
        server=ThreadingHTTPServer(('127.0.0.1',0),handler_for(settings))
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            conn=HTTPConnection('127.0.0.1',server.server_port)
            for path,code in [('/learning-map/',200),('/learning-map/api/state',401),('/learning-map/../.env',404),('/learning-map/healthz',200)]:
                conn.request('GET',path);response=conn.getresponse();self.assertEqual(code,response.status);response.read()
            conn.request('POST','/learning-map/api/auth',json.dumps({'initData':signed()}),{'Content-Type':'application/json','Origin':'https://evil.test'})
            response=conn.getresponse();self.assertEqual(403,response.status);response.read()
            conn.request('POST','/learning-map/api/auth',json.dumps({'initData':signed(at=int(time.time()))}),{'Content-Type':'application/json','Origin':'https://example.test'})
            response=conn.getresponse();self.assertEqual(200,response.status)
            self.assertIn('HttpOnly; Secure; SameSite=Strict',response.getheader('Set-Cookie'))
            session=json.loads(response.read())['session']
            conn.request('GET','/learning-map/api/state',headers={'Authorization':'Bearer '+session})
            response=conn.getresponse();self.assertEqual(200,response.status);self.assertEqual(2,json.loads(response.read())['summary']['total'])
            conn.request('GET','/learning-map/api/state',headers={'Authorization':'Bearer '+session+'x'})
            response=conn.getresponse();self.assertEqual(401,response.status);response.read();conn.close()
        finally:server.shutdown();server.server_close();thread.join();fixture.tearDown()


class StableNavigationTest(unittest.TestCase):
    def test_reorder_and_rename_keeps_callback_identity(self):
        grouped={'Old':[RepoTopic('b01','First',block_id='go')],'Other':[RepoTopic('db01','Second',block_id='db')]}
        token=_section_token(_section_tree(grouped).children['Old'])
        changed={'Other':grouped['Other'],'Renamed':grouped['Old']}
        node,path=_section_selection(changed,token)
        self.assertEqual('Renamed',node.label);self.assertEqual((1,),path)
        self.assertIsNone(_section_selection(changed,'0'))

    def test_telegram_payload_size(self):
        self.assertLessEqual(len(start_token('mapc','12345678-1234-1234-1234-123456789012')),64)
        self.assertEqual('',start_token('mapt','x'*100))


if __name__=='__main__': unittest.main()
