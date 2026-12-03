"""Explicit criterion reuse; no fuzzy matching of previous personal answers."""
import json


def definitions(db, topic_id):
    with db.session() as conn:
        row = conn.execute("SELECT manifest_json FROM catalog_revisions WHERE id=(SELECT value FROM learning_map_state WHERE key='active_revision')").fetchone()
    if not row:
        return []
    latest = {}
    for c in json.loads(row[0])['metadata'].get('criteria',[]):
        if c['topic_id']==topic_id and (c['id'] not in latest or c['version']>latest[c['id']]['version']):
            latest[c['id']] = c
    return list(latest.values())


def bind(plan, candidates):
    for criterion in plan['criteria']:
        matches = [c for c in candidates if c['text']==criterion['criterion']]
        if len(matches)==1:
            criterion['map_id'] = matches[0]['id']
            criterion['map_version'] = matches[0]['version']
    return plan
