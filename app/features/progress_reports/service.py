from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

from .agent import VERSION
from .evidence import build_snapshot, prepare_packet, encoded, RULES_VERSION, ZONE
from .validation import validate

log = logging.getLogger(__name__)


class ReportBusy(ValueError):
    pass


class ProgressReportService:
    def __init__(self, db, agent, owner_id, clock=None):
        self.db, self.agent, self.owner_id = db, agent, owner_id
        self.clock = clock or (lambda:datetime.now(timezone.utc))

    @property
    def version(self):
        return '|'.join((RULES_VERSION,VERSION,self.agent.provider,self.agent.model))

    def snapshot(self, scope='all'):
        with self.db.session() as conn:
            conn.execute('BEGIN')
            return build_snapshot(conn,scope,self.clock())

    def _row(self, row):
        result=dict(row)
        result['input']=json.loads(result.pop('input_json'))
        result['output']=json.loads(result.pop('output_json'))
        return result

    def get(self, report_id):
        with self.db.session() as conn:
            row=conn.execute('SELECT * FROM progress_reports WHERE id=? AND owner_id=?',
                             (report_id,self.owner_id)).fetchone()
        if not row:
            raise ValueError('Отчёт не найден.')
        return self._row(row)

    def history(self, limit=8):
        with self.db.session() as conn:
            rows=conn.execute('SELECT * FROM progress_reports WHERE owner_id=? ORDER BY created_at DESC LIMIT ?',
                              (self.owner_id,limit)).fetchall()
        return [self._row(r) for r in rows]

    def delivery(self, report_id, status):
        if status not in ('sent','unknown','failed'): raise ValueError('Неверный статус доставки')
        with self.db.session() as conn:
            conn.execute('UPDATE progress_reports SET delivery_status=?,delivered_at=? WHERE id=? AND owner_id=?',
                (status,self.clock().isoformat() if status=='sent' else None,report_id,self.owner_id))

    def generate(self, request_key, scope='all', mode='since'):
        if mode not in ('since','overview','7','30'): raise ValueError('Неизвестный период отчёта.')
        now=self.clock()
        lease=now+timedelta(seconds=max(600,2*getattr(self.agent,'timeout_seconds',240)+120))
        with self.db.session() as conn:
            conn.execute('BEGIN IMMEDIATE')
            job=conn.execute('SELECT * FROM progress_report_jobs WHERE request_key=?',(request_key,)).fetchone()
            if job:
                if job['owner_id']!=self.owner_id: raise ValueError('Запрос недоступен.')
                if job['status']=='complete': return self.get(job['report_id']), True
                if job['status']=='running' and job['lease_until']>now.isoformat():
                    raise ReportBusy('Отчёт уже готовится. Пришлю его в этом чате.')
                raise ValueError('Этот запрос прерван. Нажми «Отчёт о прогрессе» ещё раз.')
            running=conn.execute("SELECT 1 FROM progress_report_jobs WHERE owner_id=? AND status='running' AND lease_until>?",
                                 (self.owner_id,now.isoformat())).fetchone()
            if running: raise ReportBusy('Отчёт уже готовится. Пришлю его в этом чате.')
            conn.execute("UPDATE progress_report_jobs SET status='failed' WHERE owner_id=? AND status='running'",
                         (self.owner_id,))
            conn.execute('INSERT INTO progress_report_jobs VALUES (?,?,?,?,?,?)',
                         (request_key,self.owner_id,'running',lease.isoformat(),None,now.isoformat()))
        try:
            return self._generate(request_key,scope,mode)
        except Exception:
            with self.db.session() as conn:
                conn.execute("UPDATE progress_report_jobs SET status='failed' WHERE request_key=?",(request_key,))
            raise

    def _generate(self, request_key, scope, mode):
        snap=self.snapshot(scope)
        with self.db.session() as conn:
            rows=conn.execute("SELECT * FROM progress_reports WHERE owner_id=? AND scope_key=? AND version=? AND status IN ('ready','factual') ORDER BY created_at DESC",
                              (self.owner_id,scope,self.version)).fetchall()
        baseline=next((self._row(r)['input'] for r in rows if r['status']=='ready' and r['mode'] in ('since','overview')),None)
        packet=prepare_packet(snap,mode,baseline if mode=='since' else None)
        # Cache dates stay unchanged. Window reports reuse only identical event
        # counts/evidence and the same Moscow date, never slide an old period silently.
        for row in rows:
            if row['source_hash']!=snap['source_hash'] or row['mode']!=mode: continue
            old=self._row(row)
            if mode in ('7','30'):
                same_day=datetime.fromisoformat(old['input']['as_of']).astimezone(ZONE).date()==datetime.fromisoformat(packet['as_of']).astimezone(ZONE).date()
                if not same_day or any(old['input'].get(k)!=packet[k] for k in ('period_attempt_ids','previous_period_attempt_ids')): continue
            if old['output'].get('reason')=='agent_unavailable': continue
            with self.db.session() as conn:
                conn.execute("UPDATE progress_report_jobs SET status='complete',report_id=? WHERE request_key=?",(row['id'],request_key))
            return old,True
        reason=''
        if not packet['facts']['attempts']:
            reason='no_history'
        elif not packet['evidence']:
            reason='no_usable_evidence'
        elif packet['period_start'] and not packet['facts']['period_attempts']:
            reason='no_new_attempts'
        output={'reason':reason} if reason else None
        if output is None:
            feedback=''
            for attempt in range(2):
                try:
                    output=validate(self.agent.generate(packet,feedback),packet)
                    break
                except ValueError as exc:
                    feedback=str(exc)
                    log.warning('Progress report validation/provider unavailable attempt=%s error_type=%s',attempt+1,type(exc).__name__)
                except Exception as exc:
                    log.warning('Progress report provider failed type=%s',type(exc).__name__)
                    break
            else:
                output=None
            if output is None:
                output={'reason':'agent_unavailable'}
        # Source may be corrected/deleted while the model was running. Never
        # publish an answer based on stale or removed personal evidence.
        with self.db.session() as conn:
            conn.execute('BEGIN IMMEDIATE')
            job=conn.execute('SELECT status,lease_until FROM progress_report_jobs WHERE request_key=?',(request_key,)).fetchone()
            if not job or job['status']!='running' or job['lease_until']<=self.clock().isoformat():
                raise ValueError('Подготовка отчёта прервана. Запроси его ещё раз.')
            fresh=build_snapshot(conn,scope,self.clock())
            if fresh['source_hash']!=snap['source_hash']:
                raise ValueError('История изменилась во время подготовки. Запроси новый отчёт.')
            rid=uuid.uuid4().hex[:16]
            status='factual' if 'reason' in output else 'ready'
            conn.execute('''INSERT INTO progress_reports
                (id,owner_id,scope_key,mode,created_at,status,source_hash,version,input_json,output_json,provider,model)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                (rid,self.owner_id,scope,mode,snap['as_of'],status,snap['source_hash'],self.version,
                 encoded(packet),encoded(output),self.agent.provider,self.agent.model))
            conn.execute("UPDATE progress_report_jobs SET status='complete',report_id=? WHERE request_key=?",(rid,request_key))
        return self.get(rid),False
