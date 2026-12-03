from __future__ import annotations

import base64
import json
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .evidence import normalize, criterion_rows, parsed, timestamp

RULES_VERSION = '1'


def start_token(kind, value):
    token = kind + '_' + base64.urlsafe_b64encode(value.encode()).decode().rstrip('=')
    if len(token)>64:
        return ''
    return token


class LearningMapService:
    def __init__(self, path, owner_id, bot_username='learn_keeper_bot', now=None):
        self.path, self.owner_id, self.bot_username = Path(path), owner_id, bot_username
        self.now = now or (lambda: datetime.now(timezone.utc))

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro', uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute('BEGIN')
        try:
            yield conn
        finally:
            conn.close()

    def link(self, kind, value):
        token = start_token(kind,value)
        return f'https://t.me/{quote(self.bot_username)}?start={token}' if token else ''

    def state(self, detail_id=None, offset=0, limit=20):
        now = self.now()
        with self.connection() as conn:
            state = dict(conn.execute('SELECT key,value FROM learning_map_state'))
            rev = conn.execute('SELECT * FROM catalog_revisions WHERE id=?',(state.get('active_revision',''),)).fetchone()
            if not rev:
                raise ValueError('Карта готовится. Каталог ещё не опубликован.')
            graph = json.loads(rev['manifest_json'])
            nodes = {n['id']:{**n,'archived':False} for n in graph['nodes']}
            for r in conn.execute('SELECT * FROM catalog_node_registry WHERE active=0'):
                nodes[r['id']] = {**json.loads(r['node_json']),'archived':True}
            events, canonical = normalize(conn,graph['metadata']['aliases'])
            # History that predates the first snapshot is still discoverable.
            topic_titles = {r['id']:r['title'] for r in conn.execute('SELECT id,title FROM topics')}
            for topic in events:
                if 'entry:'+topic not in nodes:
                    nodes['entry:'+topic] = dict(id='entry:'+topic,source_id=topic,title=topic_titles.get(topic,topic),
                        kind='topic',parent_id='',order_index=0,learning_mode='study',learning_unit=True,
                        status='',paths=[],trainable=False,archived=True)
            cycles = defaultdict(list)
            for r in conn.execute("SELECT id,topic_id,status,phase,reason,due_at,updated_at,verified_at FROM learning_cycles ORDER BY updated_at DESC"):
                item = dict(r); item['url'] = self.link('mapc',r['id'])
                cycles[canonical(r['topic_id'])].append(item)
            due = defaultdict(int)
            for r in conn.execute("SELECT topic_id,due_at FROM review_tasks WHERE status='active'"):
                if timestamp(r['due_at']) <= now:
                    due[canonical(r['topic_id'])]+=1
            profiles = {}
            for node in nodes.values():
                topic = canonical(node['source_id'])
                rows = events.get(topic,[]) if node['source_id'] else []
                criteria = criterion_rows(rows)
                active_cycles = [c for c in cycles[topic] if c['status'] in ('active','paused')]
                verify_due = sum(c['status']=='active' and c['due_at'] is not None and timestamp(c['due_at'])<=now for c in active_cycles)
                repeated = sum(c['repeated'] for c in criteria)
                persistent = sum(c['persistent'] for c in criteria)
                # Never report a complete topic as mastered from one verified gap.
                verified = sum(e['result']=='pass' and e['independent'] for e in rows)
                reasons = []
                if persistent: reasons.append(f'Устойчивое затруднение по критериям: {persistent}')
                elif repeated: reasons.append(f'Повторная ошибка по критериям: {repeated}')
                if verify_due: reasons.append('Наступила самостоятельная проверка')
                if due[topic]: reasons.append('Наступил плановый повтор')
                if not rows: reasons.append('Пока нет наблюдений')
                elif len(rows)==1: reasons.append('Одна попытка: вывод предварительный')
                elif active_cycles: reasons.append('Есть незавершённая проработка')
                latest = rows[-1] if rows else None
                age = (now-timestamp(latest['date'])).days if latest else None
                if age is not None and age>=30: reasons.append(f'Последняя попытка {age} дн. назад')
                profiles[node['id']] = dict(attempts=len(rows),last_at=latest['date'] if latest else None,
                    last_kind=latest['kind'] if latest else None,last_score=latest['score'] if latest else None,
                    repeated=repeated,persistent=persistent,verified=verified,
                    due=due[topic]+verify_due,active_cycles=len(active_cycles),reasons=reasons,
                    state='persistent' if persistent else 'repeated' if repeated else 'due' if due[topic]+verify_due else 'limited' if len(rows)<2 else 'observed',
                    priority=4 if persistent else 3 if repeated else 2 if due[topic]+verify_due else 1 if active_cycles else 0,
                    history=rows,criteria=criteria,cycles=cycles[topic],
                    url=self.link('mapt',topic) if node.get('trainable') and node['status']=='ready' and node['learning_mode']=='study' and not node['archived'] else '')
            children = defaultdict(list)
            for node in nodes.values():
                if not node['archived']:
                    children[node['parent_id']].append(node['id'])

            def units(key):
                found, stack = set(), list(children.get(key,[]))
                if key in nodes: stack.insert(0,key)
                visited = set()
                while stack:
                    item = stack.pop()
                    if item in visited: continue
                    visited.add(item)
                    n = nodes[item]
                    if n.get('learning_unit') and not n['archived']: found.add(item)
                    stack.extend(children.get(item,[]))
                return found

            def aggregate(ids):
                return dict(total=len(ids),seen=sum(profiles[k]['attempts']>0 for k in ids),
                    ready=sum(nodes[k]['status']=='ready' for k in ids),
                    repeated=sum(profiles[k]['repeated']>0 for k in ids),
                    due=sum(profiles[k]['due']>0 for k in ids),
                    active=sum(profiles[k]['active_cycles']>0 for k in ids))

            result = dict(catalog_revision=graph['revision'],metrics_rules_version=RULES_VERSION,
                as_of=now.isoformat(),published_at=state.get('published_at',rev['created_at']),
                sync_error=state.get('sync_error',''),diff=parsed(state.get('diff'),{}),
                summary=aggregate(units('')),nodes=[],focus=None,bot_url='https://t.me/'+self.bot_username,
                lineage=graph['metadata'].get('lineage',[]),aliases=graph['metadata']['aliases'],
                report_url=self.link('mapr','all'))
            result['recent'] = [n['id'] for n in sorted(nodes.values(),key=lambda n:timestamp(profiles[n['id']]['last_at']),reverse=True)
                                if n.get('learning_unit') and not n['archived'] and profiles[n['id']]['last_at']][:5]
            for node in nodes.values():
                p = profiles[node['id']]
                result['nodes'].append({**node,'metrics':{k:v for k,v in p.items() if k not in ('history','criteria','cycles')},
                    'coverage':aggregate(units(node['id'])), 'focus_url':self.link('mapf',node['id']) if not node['archived'] else '',
                    'report_url':self.link('mapr',node['id']) if not node['archived'] else ''})
            focus = conn.execute('SELECT * FROM learning_map_focus WHERE owner_id=?',(self.owner_id,)).fetchone()
            if focus:
                scope = {'entry:'+canonical(k[6:]) if k.startswith('entry:') else k for k in json.loads(focus['scope_json'])}
                active = {k for k in scope if k in nodes and not nodes[k]['archived']}
                result['focus'] = dict(node_id=focus['node_id'],scope_total=len(scope),
                    scope=sorted(scope),clear_url=self.link('mapf','clear'),
                    archived=len(scope)-len(active),catalog_revision=focus['catalog_revision'],coverage=aggregate(active),
                    title=nodes.get(focus['node_id'],{}).get('title','Прежний фокус'))
            if detail_id:
                if detail_id.startswith('entry:'):
                    detail_id = 'entry:'+canonical(detail_id[6:])
                if detail_id not in nodes: raise KeyError(detail_id)
                p = profiles[detail_id]
                history = list(reversed(p['history']))
                result['detail'] = dict(node_id=detail_id,criteria=p['criteria'],cycles=p['cycles'],
                    history=history[offset:offset+limit],offset=offset,total=len(history),next_offset=offset+limit if offset+limit<len(history) else None)
            return result

    def set_focus(self, db, node_id):
        """Only called from the authenticated bot; captures a fixed ID scope."""
        if node_id=='clear':
            with db.session() as conn:
                conn.execute('DELETE FROM learning_map_focus WHERE owner_id=?',(self.owner_id,))
            return ''
        data = self.state()
        nodes = {n['id']:n for n in data['nodes'] if not n['archived']}
        if node_id not in nodes: raise ValueError('Этот узел уже исключён из программы.')
        scope, stack = set(), [node_id]
        while stack:
            key = stack.pop()
            if nodes[key]['learning_unit']: scope.add(key)
            stack.extend(k for k,n in nodes.items() if n['parent_id']==key)
        with db.session() as conn:
            conn.execute('INSERT INTO learning_map_focus VALUES (?,?,?,?,?) ON CONFLICT(owner_id) DO UPDATE SET '
                'node_id=excluded.node_id,scope_json=excluded.scope_json,catalog_revision=excluded.catalog_revision,updated_at=excluded.updated_at',
                (self.owner_id,node_id,json.dumps(sorted(scope)),data['catalog_revision'],self.now().isoformat()))
        return nodes[node_id]['title']
