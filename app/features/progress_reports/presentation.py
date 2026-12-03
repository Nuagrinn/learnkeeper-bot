from __future__ import annotations

from datetime import datetime, timezone

from .evidence import ZONE
from app.features.learning_map.evidence import timestamp


def date(value):
    return timestamp(value).astimezone(ZONE).strftime('%d.%m.%Y') if value else 'нет'


def claim_text(claim):
    return ('Предварительно: ' if claim['kind']=='hypothesis' else '')+claim['text']


def render(report, cached=False, now=None):
    if report['status']=='invalidated':
        return 'Исходные ответы удалены или исправлены. Этот отчёт больше не показывается. Запроси новый /progress_report.'
    p,o=report['input'],report['output']
    f=p['facts']
    lines=[f"📊 Отчёт об обучении · {date(report['created_at'])}",p['scope_title'][:180]]
    if cached:
        lines += ['Сохранённый отчёт: новых данных для этого обзора нет.']
    if p.get('period_start'):
        lines += [f"Период: {date(p['period_start'])} — {date(p['period_end'])} · попыток: {f['period_attempts']}"]
    reason=o.get('reason')
    if reason:
        lines += ['',{'no_history':'В этой области ещё нет сохранённых учебных попыток. После теста или открытого ответа появятся основания для отчёта.',
            'no_usable_evidence':'Доступных исходных ответов недостаточно для содержательного разбора.',
            'no_new_attempts':'За выбранный период новых попыток не сохранено. По этой истории нельзя определить изменение знаний. Можно начать с короткой проверки знакомой темы.',
            'agent_unavailable':'Разбор агента сейчас не получился. Сохранил фактическую сводку; повторный запрос попробует подготовить разбор снова.'}[reason]]
        if f['attempts']:
            lines += [f"В доступной истории: {f['attempts']} попыток."]
    else:
        lines += ['',claim_text(o['summary'])]
        if o['progress']:
            lines += ['','Что изменилось:']+[f"• {claim_text(c)}" for c in o['progress']]
        if o['attention']:
            lines += ['','Точки внимания:']+[f"• {claim_text(c)}" for c in o['attention']]
        if o['recommendations']:
            lines += ['','На следующем занятии:']+[f"• {c['text']}" for c in o['recommendations']]
        if o['quality_notes']:
            lines += ['','Качество проверки: '+ ' '.join(c['text'] for c in o['quality_notes'])]
    if p.get('baseline_at') and (f['corrected_attempts'] or f['removed_attempts']):
        lines += ['','Часть исходных данных изменилась; это поправка истории, не изменение навыка.']
    changes=p.get('catalog_change',{})
    if changes.get('added') or changes.get('removed'):
        lines += ['','Состав программы изменился; новые и убранные темы не считаются изменением знаний.']
    if f.get('historical_records_added'):
        lines += ['','Добавились старые записи истории; они не считаются новыми занятиями за период.']
    if f['last_at']:
        lines += ['',f"🕒 Последняя попытка: {date(f['last_at'])}."]
        now=now or datetime.now(timezone.utc)
        if (now-timestamp(f['last_at'])).days>=30:
            lines += ['Это последние известные результаты. Текущую форму после перерыва лучше проверить заново.']
    if not reason:
        lines += ['Основания, ограничения и признаки успеха — по кнопке ниже.']
    return '\n'.join(lines)


def evidence_pages(report):
    if report['status']=='invalidated': return [render(report)]
    p,o=report['input'],report['output']
    claims=[]
    if 'summary' in o:
        claims=[o['summary'],*o['progress'],*o['attention'],*o['quality_notes']]
    intro=[f"Основания отчёта от {date(report['created_at'])}",
        f"Всего попыток: {p['facts']['attempts']}. В агентском разборе примеров: {p['sampling']['included']} из {p['sampling']['total_evidence']}.",
        'Счётчики учитывают всю доступную историю; примеры выбраны с ограничением объёма.']
    for c in claims:
        intro += ['',c['text']]
        if c['limitation']: intro += ['Ограничение: '+c['limitation']]
    for r in o.get('recommendations',[]):
        intro += ['',r['text'],'Признак успеха: '+r['success']]
    all_text='\n'.join(intro)
    pages=[all_text[i:i+3500] for i in range(0,len(all_text),3500)]
    wanted=list(dict.fromkeys(k for c in claims+o.get('recommendations',[]) for k in c['evidence_ids']))
    by_id={e['id']:e for e in p['evidence']}
    for key in wanted:
        e=by_id[key]
        lines=[f"{e['topic_title']} · {date(e['date'])}",f"Задание: {e['question']}",
               f"Твой ответ: {e['answer']}"]
        if not e['answer_complete']: lines += ['Показан фрагмент ответа.']
        if not e['question_complete']: lines += ['Показан фрагмент задания.']
        if 'grader_correct' in e:
            lines += ['По прежнему ключу: '+('верно' if e['grader_correct'] else 'ошибка'),
                      'Вариант из ключа: '+e['grader_expected'], 'Пояснение проверяющего: '+e['grader_explanation']]
        else: lines += ['Прежняя оценка: '+e.get('grader_summary','')]
        lines += ['Помощь: '+('неизвестно' if e['help_used'] is None else 'использовалась' if e['help_used'] else 'не зарегистрирована')]
        content='\n\n'.join(lines)
        pages.extend(content[i:i+3500] for i in range(0,len(content),3500))
    return pages
