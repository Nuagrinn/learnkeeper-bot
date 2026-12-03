from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from datetime import timedelta
from zoneinfo import ZoneInfo

from app.features.learning_map.evidence import normalize, observation_time, parsed, timestamp
from app.features.learning_map.service import start_token

RULES_VERSION = 'progress-evidence-v1'
ZONE = ZoneInfo('Europe/Moscow')
MAX_INPUT_CHARS = 100_000


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def prompt_data(packet):
    # Full source hashes and fixed scope are private comparison bookkeeping,
    # not semantic evidence; their size must not grow the model context.
    result={k:v for k,v in packet.items() if k not in ('source_versions','scope_ids','attempt_topics','period_attempt_ids','previous_period_attempt_ids','evidence')}
    common={'attempt_id','topic_id','topic_title','date','help_used','independent','kind','result','criteria','case','material_fingerprint','generator','checker'}
    attempts={}
    evidence=[]
    for row in packet.get('evidence',[]):
        attempts[row['attempt_id']]={k:v for k,v in row.items() if k in common}
        evidence.append({k:v for k,v in row.items() if k not in common or k=='attempt_id'})
    result['attempts']=list(attempts.values())
    result['evidence']=evidence
    return result


def clipped(value, limit):
    value = str(value or '')
    return value[:limit], len(value) <= limit


def scope_for(graph, key, events):
    nodes = {n['id']: n for n in graph.get('nodes', [])}
    if key == 'all':
        return set(events) | {n['source_id'] for n in nodes.values() if n.get('learning_unit')}, 'Вся программа'
    if key not in nodes:
        raise ValueError('Раздел больше не входит в программу. Запроси общий отчёт /progress_report.')
    stack, visited, topics = [key], set(), set()
    while stack:
        item = stack.pop()
        if item in visited:
            continue
        visited.add(item)
        node = nodes[item]
        if node.get('learning_unit'):
            topics.add(node['source_id'])
        stack.extend(n['id'] for n in nodes.values() if n['parent_id'] == item)
    return topics, nodes[key]['title']


def _details(conn, topic, event, title):
    """Only answered questions. Grader judgments are labelled, never treated as truth."""
    rid = event['id'].split(':', 1)[1]
    common = dict(attempt_id=event['id'], topic_id=topic, topic_title=title,
                  date=event['date'], help_used=event['help'], independent=event['independent'],
                  kind=event['kind'], result=event['result'], criteria=event['criteria'], case=event['case'],
                  material_fingerprint=event['fingerprint'])
    if event['result'] == 'disputed':
        return [], []
    if event['kind'] == 'quiz':
        session = dict(conn.execute('SELECT * FROM quiz_sessions WHERE id=?', (rid,)).fetchone())
        rows = [dict(r) for r in conn.execute('''SELECT q.*,a.selected_index,a.is_correct,a.answered_at
            FROM questions q JOIN answers a ON a.question_id=q.id AND a.session_id=q.session_id
            WHERE q.session_id=? ORDER BY q.question_no''', (rid,))]
        result = []
        for r in rows:
            opts = parsed(r['options_json'], [])
            choice = lambda index: str(opts[index]) if isinstance(index, int) and 0 <= index < len(opts) else ''
            question, qc = clipped(r['text'], 1700)
            answer, ac = clipped(choice(r['selected_index']), 700)
            expected, ec = clipped(choice(r['correct_index']), 700)
            explanation, xc = clipped(r['explanation'], 700)
            result.append(dict(common, id='question:'+r['id'], question=question, answer=answer,
                question_complete=qc, answer_complete=ac, grader_expected=expected,
                grader_explanation=explanation, assessment_complete=ec and xc,
                grader_correct=bool(r['is_correct']), source_refs=parsed(r['source_refs_json'], []),
                generator=dict(provider=session['generator_provider'], model=session['generator_model'],
                               prompt=session['prompt_version'])))
        # Full source hash includes every row, even those not sampled into the prompt.
        return result, [session, rows]
    if event['kind'] == 'explanation':
        r = dict(conn.execute('SELECT * FROM explanation_checks WHERE id=?', (rid,)).fetchone())
        question = 'Объяснение темы своими словами'
        answer, ac = clipped(r['explanation_text'], 6000)
        assessment = {k: parsed(r[k], []) for k in ('covered_concepts_json', 'missing_concepts_json', 'false_models_json')}
        checker = dict(provider=r['agent_provider'], model=r['agent_model'], prompt=r['prompt_version'])
        source = [r]
        rubric = []
    else:
        r = dict(conn.execute('SELECT * FROM open_question_attempts WHERE id=?', (rid,)).fetchone())
        q = dict(conn.execute('SELECT * FROM open_questions WHERE id=?', (r['open_question_id'],)).fetchone())
        question = q['question_text']
        answer, ac = clipped(r['answer_text'], 6000)
        assessment = {k: parsed(r[k], []) for k in ('strong_points_json', 'missing_points_json', 'false_models_json')}
        checker = dict(provider=r['checker_provider'], model=r['checker_model'], prompt=r['check_prompt_version'])
        source, rubric = [r, q], parsed(q['rubric_json'], [])
    question, qc = clipped(question, 2500)
    assessment, complete = clipped(encoded(assessment), 2500)
    rubric, rc = clipped(encoded(rubric), 2500)
    return [dict(common, id=event['id'], question=question, answer=answer, answer_complete=ac,
        question_complete=qc, grader_summary=clipped(r['summary'], 700)[0],
        grader_assessment=assessment, assessment_complete=complete, rubric=rubric, rubric_complete=rc,
        checker=checker)], source


def build_snapshot(conn, scope_key, now):
    state = dict(conn.execute('SELECT key,value FROM learning_map_state'))
    revision = conn.execute('SELECT manifest_json FROM catalog_revisions WHERE id=?',
                            (state.get('active_revision', ''),)).fetchone()
    graph = parsed(revision[0]) if revision else {'nodes': [], 'metadata': {'aliases': {}}, 'revision': ''}
    events, canonical = normalize(conn, graph['metadata'].get('aliases', {}))
    topics, title = scope_for(graph, scope_key, events)
    names = {r['id']: r['title'] for r in conn.execute('SELECT id,title FROM topics')}
    active = {n['source_id']: n for n in graph['nodes'] if n.get('learning_unit') and n['source_id'] in topics}
    names.update({k: n['title'] for k, n in active.items()})
    rows = sorted([(t, e) for t, es in events.items() if t in topics for e in es
                   if timestamp(e['date']) <= now], key=lambda pair: (pair[1]['date'], pair[1]['id']))
    all_details, source_versions = [], {}
    for topic, event in rows:
        details, raw = _details(conn, topic, event, names.get(topic, topic))
        all_details.extend(details)
        source_versions[event['id']] = digest([event, raw])
    attempts = [dict(e, topic_id=t, topic_title=names.get(t, t)) for t, e in rows]
    counts = dict(Counter(e['kind'] for t, e in rows))
    actions = [dict(id='topic:'+k, title=names[k], topic_id=k,
                    url='https://t.me/learn_keeper_bot?start='+start_token('mapt', k))
               for k, n in active.items() if n.get('trainable') and n['status'] == 'ready']
    criteria_count = len({c['id'] for _, e in rows for c in e['criteria']})
    facts = dict(attempts=len(rows), by_kind=counts, active_topics=len(active),
        seen_active=len(set(t for t, _ in rows) & set(active)),
        historical_topics=len(set(t for t, _ in rows) - set(active)),
        last_at=rows[-1][1]['date'] if rows else None,
        days_with_attempts=len({timestamp(e['date']).astimezone(ZONE).date() for _, e in rows}),
        criteria_count=criteria_count, help_unknown=sum(e['help'] is None for _, e in rows))
    quiz_details=[e for e in all_details if e['kind']=='quiz']
    facts['quiz_answers']=len(quiz_details)
    facts['quiz_answers_marked_correct']=sum(e['grader_correct'] for e in quiz_details)
    facts['by_topic']=[dict(topic_id=t,title=names.get(t,t),attempts=sum(e['topic_id']==t for e in attempts),
        quiz_answers=sum(e['topic_id']==t for e in quiz_details),
        quiz_answers_marked_correct=sum(e['topic_id']==t and e['grader_correct'] for e in quiz_details)) for t in sorted(set(t for t,_ in rows))]
    identity = dict(source_versions=source_versions, scope_ids=sorted(topics),
                    catalog_revision=graph.get('revision', ''), rules=RULES_VERSION)
    return dict(as_of=now.isoformat(), scope_key=scope_key, scope_title=title,
        scope_ids=sorted(topics), active_ids=sorted(active), catalog_revision=graph.get('revision', ''),
        rules_version=RULES_VERSION, source_hash=digest(identity), source_versions=source_versions,
        facts=facts, attempts=attempts, details=all_details, available_actions=actions,
        catalog_available=bool(revision), sync_error=bool(state.get('sync_error')))


def prepare_packet(snapshot, mode, baseline=None):
    """All-event arithmetic, bounded primary evidence with positive counterexamples."""
    if mode not in ('since', 'overview', '7', '30'):
        raise ValueError('Неизвестный период отчёта.')
    now = timestamp(snapshot['as_of'])
    rows = snapshot['attempts']
    old = baseline or {}
    old_versions = old.get('source_versions', {})
    old_scope = set(old.get('scope_ids', []))
    start = now - timedelta(days=int(mode)) if mode in ('7', '30') else (
        timestamp(old['as_of']) if old and mode == 'since' else None)
    end = now
    current = [e for e in rows if (start is None or timestamp(e['date']) >= start) and timestamp(e['date']) < end]
    previous = [e for e in rows if start-(end-start) <= timestamp(e['date']) < start] if mode in ('7','30') else []
    changed = [key for key, value in snapshot['source_versions'].items()
               if key in old_versions and old_versions[key] != value]
    common_scope=old_scope & set(snapshot['scope_ids'])
    removed = sorted(k for k in set(old_versions)-set(snapshot['source_versions'])
                     if old.get('attempt_topics',{}).get(k) in common_scope)
    new_ids = [e['id'] for e in current if e['id'] not in old_versions] if old else []
    historical_added=len(set(snapshot['source_versions'])-set(old_versions)-set(new_ids)) if old else 0
    facts = dict(snapshot['facts'], period_attempts=len(current), previous_period_attempts=len(previous),
                 new_attempts=len(new_ids), historical_records_added=historical_added,
                 corrected_attempts=len(changed), removed_attempts=len(removed))
    packet = {k: snapshot[k] for k in ('as_of','scope_key','scope_title','catalog_revision','rules_version','catalog_available','sync_error')}
    packet.update(facts=facts, mode=mode, period_start=start.isoformat() if start else None,
        period_end=end.isoformat(), baseline_at=old.get('as_of'),
        period_attempt_ids=[e['id'] for e in current], previous_period_attempt_ids=[e['id'] for e in previous],
        catalog_change=dict(added=sorted(set(snapshot['scope_ids'])-old_scope) if old else [],
                            removed=sorted(old_scope-set(snapshot['scope_ids'])) if old else []),
        limits=['Старые попытки: использование помощи неизвестно.',
                'Оценка проверяющего может быть ошибочной; отсутствие детали не равно незнанию.',
                'Нет общего процента освоения; разные тесты не дают численную дельту навыка.',
                'Даты старых записей без timezone интерпретируются как Europe/Moscow.',
                'Работа вне бота не наблюдается.'],
        available_actions=snapshot['available_actions'], evidence=[], comparisons=[])
    # Current period topics first, then recent historical context; round-robin
    # prevents one large topic from consuming the entire context.
    focus = {e['topic_id'] for e in current}
    by_topic = defaultdict(list)
    for item in snapshot['details']:
        by_topic[item['topic_id']].append(item)
    topics = sorted(by_topic, key=lambda t: (t in focus, max(x['date'] for x in by_topic[t])), reverse=True)
    queues = []
    initial=[]
    for topic in topics:
        items = by_topic[topic]
        # Pair errors with successes from the SAME history. Keep free answers first.
        free = sorted([x for x in items if x['kind'] != 'quiz'], key=lambda x:x['date'], reverse=True)
        failures = sorted([x for x in items if x.get('grader_correct') is False], key=lambda x:x['date'], reverse=True)
        successes = sorted([x for x in items if x.get('grader_correct') is True], key=lambda x:x['date'], reverse=True)
        initial.append(free[:8]+failures[:1]+successes[:1])
        # Cover earlier mistakes before spending the budget on numerous easy
        # successes. The first pass already includes a successful counterexample.
        queue = failures[1:]+successes[-1:]+successes[1:-1]
        queues.append(queue)
    chosen=set()
    # Reserve space for comparisons and metadata. Round-robin both passes.
    for collection in (initial,queues):
        for index in range(max((len(q) for q in collection), default=0)):
            for queue in collection:
                if index >= len(queue): continue
                item=queue[index]
                if item['id'] in chosen: continue
                packet['evidence'].append(item)
                if len(encoded(prompt_data(packet)))>MAX_INPUT_CHARS-8000:
                    packet['evidence'].pop()
                else:chosen.add(item['id'])
    present = {x['attempt_id'] for x in packet['evidence']}
    groups = defaultdict(list)
    for e in rows:
        if e['id'] in present and e['result'] != 'disputed':
            for criterion in e['criteria']:
                groups[criterion['id']].append((e,criterion))
    for criterion_id,group in groups.items():
        if len(group) < 2: continue
        (before,old_criterion),(after,new_criterion) = group[0], group[-1]
        if start is not None and not start<=timestamp(after['date'])<end:
            continue
        packet['comparisons'].append(dict(id='compare:'+digest([criterion_id,before['id'],after['id']])[:12],
            before=before['id'], after=after['id'], topic_id=after['topic_id'],
            criterion_id=criterion_id,criterion=new_criterion['title'],
            before_status=old_criterion['status'],after_status=new_criterion['status'],
            comparability='partial', same_material=before['fingerprint']==after['fingerprint'],
            reason='Один фиксированный критерий. Учитывать помощь, новизну случая, источник и условия; сложность не калибрована.'))
    packet['comparisons'] = packet['comparisons'][:24]
    packet['sampling'] = dict(total_evidence=len(snapshot['details']), included=len(packet['evidence']),
        omitted=len(snapshot['details'])-len(packet['evidence']),
        strategy='Темы по очереди: открытые ответы, свежая ошибка и успех; затем предыдущие ошибки и дополнительные успехи.')
    # Snapshots retain hashes/all-event metadata, not copies of unsampled answers.
    packet['source_versions'] = snapshot['source_versions']
    packet['scope_ids'] = snapshot['scope_ids']
    packet['attempt_topics']={e['id']:e['topic_id'] for e in rows}
    relevant={e['topic_id'] for e in packet['evidence']}
    packet['available_actions']=[a for a in packet['available_actions'] if a['topic_id'] in relevant]
    while len(encoded(prompt_data(packet))) > MAX_INPUT_CHARS and packet['evidence']:
        packet['evidence'].pop()
        packet['sampling']['included'] -= 1; packet['sampling']['omitted'] += 1
    present = {x['attempt_id'] for x in packet['evidence']}
    packet['comparisons'] = [c for c in packet['comparisons'] if c['before'] in present and c['after'] in present]
    if len(encoded(prompt_data(packet)))>MAX_INPUT_CHARS:
        raise ValueError('Слишком большая область отчёта. Выбери раздел на карте.')
    return packet
