from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def parsed(value, default=None):
    try:
        return json.loads(value) if value else (default if default is not None else {})
    except (ValueError, TypeError):
        return default if default is not None else {}


def timestamp(value):
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result
    except (ValueError, TypeError, AttributeError):
        return datetime.min.replace(tzinfo=timezone.utc)


def observation_time(value):
    """Legacy quiz/explanation timestamps were written in the bot's Moscow TZ.

    Cycle timestamps already carry UTC offsets. Do not shift legacy calendar days
    by treating their naive local timestamps as UTC.
    """
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None:
            result = result.replace(tzinfo=ZoneInfo('Europe/Moscow'))
        return result.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        return datetime.min.replace(tzinfo=timezone.utc)


def normalize(conn, aliases):
    """One observation per actual attempt, never one per derived report."""
    events = defaultdict(list)
    disputed_at = {}
    for r in conn.execute("SELECT cycle_id,payload_json,created_at FROM learning_cycle_events ORDER BY created_at"):
        if parsed(r['payload_json']).get('reason')=='disputed':
            disputed_at[r['cycle_id']] = timestamp(r['created_at'])

    def canonical(key):
        seen = set()
        while key in aliases and key not in seen:
            seen.add(key); key = aliases[key]
        return key

    def add(topic, event):
        event['original_topic_id'] = topic
        event['date'] = observation_time(event['date']).isoformat()
        events[canonical(topic)].append(event)

    for r in conn.execute("SELECT * FROM quiz_sessions WHERE status='finished' AND finished_at IS NOT NULL AND generator_provider!='fake'"):
        add(r['topic_id'], dict(id='quiz:'+r['id'], kind='quiz', date=r['finished_at'],
            score=r['score_percent'], result='quiz', summary=f"Тест: {r['correct_count'] or 0} из {r['total_count'] or r['question_count']}",
            help=None, independent=False, criteria=[], case=r['id'], fingerprint=r['material_fingerprint']))
    for r in conn.execute("SELECT * FROM explanation_checks WHERE deleted_at IS NULL AND agent_provider!='fake'"):
        missing = parsed(r['missing_concepts_json'], [])
        false = parsed(r['false_models_json'], [])
        add(r['topic_id'], dict(id='explain:'+r['id'], kind='explanation', date=r['created_at'],
            score=None, result='needs_check' if missing or false else 'observed', summary=r['summary'],
            help=None, independent=False, criteria=[], case=r['id'], fingerprint=r['material_fingerprint']))
    sql = """SELECT a.*,q.topic_id,q.material_fingerprint,q.generator_provider,q.deleted_at,
        s.id step_id,s.cycle_id,s.context_json,s.result_json,s.help_used,s.kind step_kind,
        c.reason cycle_reason,c.status cycle_status
        FROM open_question_attempts a JOIN open_questions q ON q.id=a.open_question_id
        LEFT JOIN learning_cycle_steps s ON s.attempt_id=a.id
        LEFT JOIN learning_cycles c ON c.id=s.cycle_id
        WHERE q.deleted_at IS NULL AND a.checker_provider!='fake' AND q.generator_provider!='fake'"""
    for r in conn.execute(sql):
        criteria = []
        result = 'needs_check' if parsed(r['missing_points_json'],[]) or parsed(r['false_models_json'],[]) else 'observed'
        help_used, independent, case = None, False, r['open_question_id']
        if r['step_id']:
            context, report = parsed(r['context_json']), parsed(r['result_json'])
            disputed = r['cycle_reason'] == 'disputed' or timestamp(r['created_at'])<=disputed_at.get(r['cycle_id'],datetime.min.replace(tzinfo=timezone.utc))
            result = 'disputed' if disputed else report.get('effective_verdict', 'uncertain')
            help_used = bool(r['help_used'])
            independent = bool(report.get('independent')) and not help_used and not disputed
            case = context.get('generated',{}).get('case_key') or case
            assessments = {c.get('id'):c for c in report.get('criteria',[]) if isinstance(c,dict)}
            for c in context.get('criteria', []):
                # Local c1 is never equated with another cycle's c1. Changed
                # wording in a refreshed plan also creates a separate scope.
                definition = str(c.get('criterion',''))
                digest = hashlib.sha256(definition.encode()).hexdigest()[:16]
                key = (f"criterion:{canonical(r['topic_id'])}:{c['map_id']}:{c['map_version']}"
                       if c.get('map_id') and c.get('map_version')
                       else f"cycle:{r['cycle_id']}:{c.get('id')}:{digest}")
                assessment = assessments.get(c.get('id'), {})
                status = assessment.get('status', 'unobserved')
                if result in ('uncertain','disputed'):
                    status = 'unobserved'
                criteria.append(dict(id=key, title=definition, scope='catalog' if c.get('map_id') else 'cycle',
                                     status=status, evidence=assessment.get('evidence','') if status!='unobserved' else '',
                                     reason=assessment.get('reason','')))
        add(r['topic_id'], dict(id='open:'+r['id'], kind='cycle' if r['step_id'] else 'open', date=r['created_at'],
            score=None if r['step_id'] else r['score_percent'], result=result, summary=r['summary'],
            help=help_used, independent=independent, criteria=criteria, case=case, cycle_id=r['cycle_id'],
            fingerprint=r['material_fingerprint']))
    for rows in events.values():
        rows.sort(key=lambda e: (timestamp(e['date']),e['id']))
    return events, canonical


def criterion_rows(events):
    groups = {}
    for e in events:
        for c in e['criteria']:
            row = groups.setdefault(c['id'], dict(id=c['id'],title=c['title'],scope=c['scope'],attempts=[]))
            row['attempts'].append(dict(event_id=e['id'],date=e['date'],status=c['status'],
                help=e['help'],independent=e['independent'],case=e['case'],evidence=c['evidence'],reason=c['reason']))
    for row in groups.values():
        failures = []
        for a in row['attempts']:
            if a['status']=='met' and a['help'] is False:
                failures = []
            elif a['status']=='failed':
                failures.append(a)
        days = {timestamp(a['date']).astimezone(ZoneInfo('Europe/Moscow')).date() for a in failures}
        cases = {a['case'] for a in failures}
        repeated = len(failures)>=2 and len(cases)>=2
        persistent = len(failures)>=3 and len(days)>=2 and len(cases)>=2
        row.update(failures=len(failures),cases=len(cases),days=len(days),
                   repeated=repeated,persistent=persistent,
                   state='persistent' if persistent else 'repeated' if repeated else 'single' if failures else 'observed')
    return list(groups.values())
