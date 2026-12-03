from __future__ import annotations

import re


def validate(payload, packet):
    """Structural and reference guarantees, not a proof of semantic correctness."""
    required = {'summary','progress','attention','recommendations','quality_notes'}
    if not isinstance(payload,dict) or set(payload) != required:
        raise ValueError('Нужны все поля отчёта из схемы.')
    evidence = {e['id']:e for e in packet['evidence']}
    actions = {a['id']:a for a in packet['available_actions']}
    total = 0

    def text(value, limit, empty=False):
        nonlocal total
        if not isinstance(value,str) or len(value)>limit or (not value.strip() and not empty):
            raise ValueError('Текст пуст или слишком длинный. Сократи отчёт.')
        if re.search(r'\d|https?://|<[^>]+>',value):
            raise ValueError('Убери цифры, даты, баллы, проценты, URL и HTML из текста; их добавляет приложение.')
        if re.search(r'\b(?:чаще|реже|уверенн\w*)\b|сразу после|после разбора',value,re.I):
            raise ValueError('Убери сравнение частот, уверенность и выдуманные условия занятия. Опиши конкретные ответы без обобщения по смещённой выборке.')
        total += len(value)

    def refs(value):
        if not isinstance(value,list) or not 1<=len(value)<=8 or any(not isinstance(k,str) or k not in evidence for k in value):
            raise ValueError('Используй только переданные evidence.id в каждом выводе.')
        return [evidence[k] for k in value]

    def claim(c):
        if not isinstance(c,dict) or set(c)!={'text','kind','evidence_ids','limitation','comparison_id'}:
            raise ValueError('Неверные поля содержательного вывода.')
        text(c['text'],400)
        rows=refs(c['evidence_ids'])
        if c['kind'] not in ('observation','interpretation','hypothesis'):
            raise ValueError('Неверный тип вывода.')
        text(c['limitation'],180,empty=c['kind']=='observation')
        if not isinstance(c['comparison_id'],str):raise ValueError('Некорректная ссылка на сравнение.')
        return rows

    claim(payload['summary'])
    for key,limit in (('progress',2),('attention',3),('quality_notes',2),('recommendations',3)):
        if not isinstance(payload[key],list) or len(payload[key])>limit:
            raise ValueError('Слишком много пунктов: прогресс до двух, внимание и действия до трёх.')
        for item in payload[key]:
            if key=='recommendations':
                if not isinstance(item,dict) or set(item)!={'text','success','evidence_ids','action_id'}:
                    raise ValueError('Неверные поля рекомендации.')
                text(item['text'],240); text(item['success'],180)
                related=refs(item['evidence_ids'])
                if item['action_id']:
                    action=actions.get(item['action_id'])
                    if not action or action['topic_id'] not in {e['topic_id'] for e in related}:
                        raise ValueError('action_id должен иметь тот же topic_id, что хотя бы одно основание. Для старой темы без доступного действия используй пустую строку.')
            else:
                related=claim(item)
                if key=='progress':
                    comparison=next((c for c in packet['comparisons'] if c['id']==item['comparison_id']),None)
                    if not comparison or not {comparison['before'],comparison['after']} <= {e['attempt_id'] for e in related}:
                        raise ValueError('Прогресс требует comparison_id из comparisons и обе попытки. Если comparisons пуст, оставь progress пустым.')
    if total>2600:
        raise ValueError('Сократи все текстовые поля вместе до двух тысяч ста символов.')
    return payload
