"""Owner-only, on-demand reports. Generation does not block Telegram updates."""
from __future__ import annotations

import asyncio
import logging

from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup as Markup
from telegram.error import TelegramError

from app.features.progress_reports.presentation import render, evidence_pages, date
from .learning_cycles import clear_focus

log=logging.getLogger(__name__)
BUTTON='📊 Отчёт о прогрессе'


def service(context):
    return context.application.bot_data['services'].progress_reports


async def allowed(update,context):
    owner=context.application.bot_data['owner_id']
    ok=bool(update.effective_user and update.effective_user.id==owner and
            update.effective_chat and update.effective_chat.type=='private')
    if not ok:
        if update.callback_query:
            await update.callback_query.answer('Отчёт доступен владельцу в личном чате с ботом.',show_alert=True)
        elif update.effective_message:
            await update.effective_message.reply_text('Отчёт доступен владельцу в личном чате с ботом.')
    return ok


def keyboard(report):
    rid=report['id']
    rows=[]
    if report['status']!='invalidated':
        actions={a['id']:a for a in report['input']['available_actions']}
        used=set()
        for rec in report['output'].get('recommendations',[]):
            action=actions.get(rec['action_id'])
            if action and action['id'] not in used:
                rows.append([Button('Открыть: '+action['title'][:45],url=action['url'])]);used.add(action['id'])
        rows.append([Button('Основания и подробности',callback_data=f'pr:e:{rid}:0')])
    rows += [[Button('За неделю',callback_data=f'pr:run:{rid}:7'),Button('За месяц',callback_data=f'pr:run:{rid}:30')],
             [Button('Обзор всей истории',callback_data=f'pr:run:{rid}:overview')],
             [Button('Обновить отчёт',callback_data=f'pr:run:{rid}:since'),Button('История отчётов',callback_data='pr:list')]]
    return Markup(rows)


async def command(update,context,scope='all',mode='since'):
    if not await allowed(update,context): return
    clear_focus(context)
    if getattr(context,'args',None) and scope=='all':
        arg=context.args[0]
        if arg in ('7','30','overview','since'): mode=arg
    message=await update.effective_message.reply_text('Собираю историю и готовлю краткий отчёт. Можно продолжать пользоваться ботом.')
    request_key=f'tg:{update.update_id}'
    context.application.create_task(_generate(context,message,request_key,scope,mode),update=update)


async def _generate(context,message,request_key,scope,mode):
    svc=service(context)
    report=None
    try:
        report,cached=await asyncio.to_thread(svc.generate,request_key,scope,mode)
        # Re-read so a concurrent deletion cannot deliver an already-invalidated snapshot.
        report=await asyncio.to_thread(svc.get,report['id'])
        await message.edit_text(render(report,cached),parse_mode=None,reply_markup=keyboard(report))
        await asyncio.to_thread(svc.delivery,report['id'],'sent')
    except TelegramError:
        if report:
            await asyncio.to_thread(svc.delivery,report['id'],'unknown')
        log.warning('Progress report Telegram delivery uncertain; no automatic resend')
    except ValueError as exc:
        await message.edit_text(str(exc),parse_mode=None)
    except Exception:
        log.exception('Progress report failed')
        await message.edit_text('Не удалось подготовить отчёт. Попробуй ещё раз командой /progress_report.',parse_mode=None)


async def callback(update,context):
    if not await allowed(update,context): return
    query=update.callback_query
    await query.answer()
    parts=query.data.split(':')
    svc=service(context)
    try:
        if parts==['pr','list']:
            reports=await asyncio.to_thread(svc.history)
            rows=[[Button(f"{date(r['created_at'])} · {r['input'].get('scope_title','Изменённые данные')}"[:60],
                          callback_data='pr:show:'+r['id'])] for r in reports]
            await query.message.reply_text('Последние отчёты' if reports else 'Отчётов пока нет. Нажми «Отчёт о прогрессе».',reply_markup=Markup(rows) if rows else None)
            return
        if len(parts)<3: raise ValueError('Некорректная кнопка отчёта.')
        report=await asyncio.to_thread(svc.get,parts[2])
        if parts[1]=='run' and len(parts)==4:
            await command(update,context,scope=report['scope_key'],mode=parts[3])
        elif parts[1]=='show' and len(parts)==3:
            await query.message.reply_text(render(report),parse_mode=None,reply_markup=keyboard(report))
        elif parts[1]=='e' and len(parts)==4:
            pages=evidence_pages(report)
            offset=int(parts[3])
            if not 0<=offset<len(pages): raise ValueError('Страница не найдена.')
            nav=[]
            if offset:nav.append(Button('←',callback_data=f'pr:e:{report["id"]}:{offset-1}'))
            if offset+1<len(pages):nav.append(Button('→',callback_data=f'pr:e:{report["id"]}:{offset+1}'))
            rows=([nav] if nav else [])+[[Button('К отчёту',callback_data='pr:show:'+report['id'])]]
            await query.message.edit_text(pages[offset]+f'\n\nСтраница {offset+1}/{len(pages)}',parse_mode=None,reply_markup=Markup(rows))
        else:raise ValueError('Некорректная кнопка отчёта.')
    except (ValueError,KeyError) as exc:
        await query.message.reply_text(str(exc),parse_mode=None)
