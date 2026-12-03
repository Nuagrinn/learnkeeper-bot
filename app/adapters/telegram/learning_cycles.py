"""Telegram presentation for durable learning cycles; state lives in the service."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup as Markup

log = logging.getLogger(__name__)
PREFIX = "lc:"
PHASES = {"prepare": "Выбор цели", "diagnose": "Уточнение", "practice": "Тренировка",
          "wait_verify": "Ожидает самостоятельной проверки", "verify": "Самостоятельная проверка"}
REASONS = {"user": "Отложено пользователем", "disputed": "Оценка оспорена",
           "source_changed": "Материал изменился — нужно обновить план",
           "needs_help": "Две попытки требуют разбора. Можно изменить цель или продолжить после паузы"}


def service(context):
    return context.bot_data["services"].learning_cycles


def enabled(context):
    return bool(getattr(getattr(context.bot_data.get("services"), "learning_cycles", None), "enabled", False))


def source_button(kind, source_id):
    return [Button("Проработать / продолжить", callback_data=f"lc:source:{kind}:{source_id}")]


def clear_focus(context):
    for key in ("awaiting_review_topic", "awaiting_study_topic", "awaiting_explanation_topic_id",
                "awaiting_explanation_then_task_id", "awaiting_open_question_id", "awaiting_cycle_target"):
        context.user_data.pop(key, None)
    context.user_data.pop("pending_open_question_answer", None)


async def clear_target_on_navigation(update, context):
    context.user_data.pop("awaiting_cycle_target", None)


async def reply(update, text, keyboard=None):
    parts = [text[i:i + 3800] for i in range(0, len(text), 3800)] or ["Нет данных."]
    for i, part in enumerate(parts):
        await update.effective_message.reply_text(part, parse_mode=None,
            reply_markup=keyboard if i == len(parts) - 1 else None)


def date_text(value, svc):
    return datetime.fromisoformat(value).astimezone(svc.zone).strftime("%d.%m.%Y %H:%M") if value else "—"


def cycle_text(cycle, svc):
    plan = cycle["plan"]
    lines = [f"Проработка · {cycle['topic_title']}"]
    if plan:
        lines += ["", f"Цель: {plan['target']}", "Успех:"]
        lines += [f"• {c['criterion']}" for c in plan["criteria"]]
        if cycle["phase"] == "prepare":
            lines += ["", f"Основание: {plan['reason']}"]
            if plan.get("source_quote") and plan["evidence_kind"] == "error":
                lines += [f"В исходном ответе: «{plan['source_quote']}»"]
            if plan["evidence_kind"] != "error":
                lines += ["Начнём с уточнения: исходного ответа недостаточно, чтобы утверждать пробел."]
    status = cycle["status"]
    if status == "verified":
        lines += ["", f"Подтверждено в проверке от {date_text(cycle['verified_at'], svc)}."]
    elif status == "closed":
        lines += ["", "Закрыто без подтверждения."]
    elif status == "paused":
        lines += ["", f"Пауза: {REASONS.get(cycle['reason'], cycle['reason'])}."]
    else:
        lines += ["", PHASES[cycle["phase"]]]
        if cycle["phase"] == "wait_verify":
            lines += [f"На тренировке получилось. Проверка не раньше {date_text(cycle['eligible_at'], svc)}.",
                      f"Возврат: {date_text(cycle['due_at'], svc)}. Ранняя попытка считается тренировкой."]
    return "\n".join(lines)


def cycle_keyboard(cycle, svc):
    cid, revision = cycle["id"], cycle["revision"]
    def button(label, action):
        return [Button(label, callback_data=f"lc:{action}:{cid}:{revision}")]
    rows = []
    if cycle["status"] == "active":
        if cycle["phase"] == "prepare":
            rows.append(button("Начать" if cycle["plan"] else "Подготовить цель", "accept" if cycle["plan"] else "plan"))
            rows.append(button("Уточнить цель", "target"))
        elif cycle["phase"] == "wait_verify":
            ready = cycle["eligible_at"] <= svc.now().isoformat()
            rows.append(button("Начать проверку" if ready else "Потренироваться сейчас", "step" if ready else "early"))
            rows.append(button("Напомнить завтра", "postpone"))
        else:
            rows.append(button("Продолжить", "step"))
        rows.append(button("Пауза", "pause"))
        rows.append(button("Закрыть без подтверждения", "close"))
    elif cycle["status"] == "paused":
        if cycle["reason"] != "source_changed":
            rows.append(button("Возобновить", "resume"))
        rows.append(button("Обновить план", "refresh"))
        rows.append(button("Уточнить цель", "target"))
        rows.append(button("Закрыть без подтверждения", "close"))
    else:
        rows.append(button("Начать новый цикл", "restart"))
    if cycle["status"] != "closed":
        rows.append(button("Не согласен с оценкой", "dispute"))
    rows.append(button("История попыток", "history"))
    rows += [[Button("Все проработки", callback_data="lc:list")]]
    return Markup(rows)


async def show_cycle(update, context, cycle_id):
    clear_focus(context)
    svc = service(context)
    cycle = svc.get(cycle_id)
    await reply(update, cycle_text(cycle, svc), cycle_keyboard(cycle, svc))


async def show_list(update, context, *, archive=False, due=False):
    if not enabled(context):
        return
    clear_focus(context)
    svc = service(context)
    cycles = svc.list_cycles(archive=archive, due=due)
    rows, lines = [], ["Завершённые проработки" if archive else "Проработка пробелов"]
    for cycle in cycles:
        label = cycle["plan"].get("target", cycle["topic_title"])
        state = PHASES[cycle["phase"]] if cycle["status"] == "active" else {
            "paused": "Пауза", "verified": "Подтверждено в проверке", "closed": "Закрыто"}[cycle["status"]]
        lines += [f"• {label} — {state}" + (f" · {date_text(cycle['due_at'], svc)}" if cycle["due_at"] else "")]
        rows.append([Button(label[:60], callback_data=f"lc:show:{cycle['id']}")])
    if not cycles:
        lines += ["Здесь пока нет записей. Начать можно кнопкой «Проработать» в отчёте объяснения, открытого ответа или разбора ошибок."]
    rows.append([Button("Текущие" if archive else "Завершённые", callback_data="lc:list" if archive else "lc:archive")])
    await reply(update, "\n\n".join(lines), Markup(rows))


async def show_step(update, context, step):
    clear_focus(context)
    svc = service(context)
    cycle = svc.get(step["cycle_id"])
    context.user_data["awaiting_open_question_id"] = step["question_id"]
    if step["draft_text"]:
        await preview(update, context, step)
        return
    generated = step["context"]["generated"]
    lines = [f"{PHASES[step['kind']]} · {cycle['plan']['target']}"]
    if step["kind"] == "practice":
        lines += ["Короткий разбор:", cycle["plan"]["explanation"]]
    lines += [generated["question"], generated["answer_format_hint"], "Ответь текстом или голосом. Перед проверкой можно исправить текст."]
    sid = step["id"]
    await reply(update, "\n\n".join(lines), Markup([
        [Button("Подсказка", callback_data=f"lc:hint:{sid}"), Button("Показать разбор", callback_data=f"lc:solution:{sid}")],
        [Button("Сверялся с материалом", callback_data=f"lc:help:{sid}")],
        [Button("К проработке", callback_data=f"lc:show:{cycle['id']}")],
    ]))


async def preview(update, context, step):
    sid, rev = step["id"], step["draft_revision"]
    await reply(update, f"Ответ перед проверкой:\n\n{step['draft_text']}\n\nМожно исправить текст или отметить помощь.", Markup([
        [Button("Отправить на проверку", callback_data=f"lc:submit:{sid}:{rev}")],
        [Button("Редактировать", callback_data=f"lc:edit:{sid}:{rev}")],
        [Button("Сверялся с материалом", callback_data=f"lc:help:{sid}")],
        [Button("Позже — сохранить ответ", callback_data=f"lc:show:{step['cycle_id']}")],
    ]))


async def receive_answer(update, context, question_id, text, source):
    svc = service(context)
    with svc.db.session() as conn:
        row = conn.execute("SELECT id FROM learning_cycle_steps WHERE question_id=?", (question_id,)).fetchone()
    if not row:
        raise ValueError("Связанный шаг не найден.")
    step = svc.save_answer_draft(row["id"], text, source)
    await preview(update, context, step)


async def receive_target(update, context, cycle_id, text):
    clear_focus(context)
    await reply(update, "Уточняю цель и критерии…")
    try:
        await asyncio.to_thread(service(context).refresh_plan, cycle_id, text)
        await show_cycle(update, context, cycle_id)
    except Exception:
        log.exception("Learning cycle target refresh failed")
        await reply(update, "Не удалось обновить план. История сохранена; повтори через «Проработка».")


async def callback(update, context):
    from app.adapters.telegram.bot import _reject_non_owner
    if await _reject_non_owner(update, context):
        return
    query = update.callback_query
    await query.answer()
    if not enabled(context):
        await reply(update, "Проработка временно выключена. История сохранена.")
        return
    svc = service(context)
    parts = query.data.split(":")
    action = parts[1]
    try:
        if action in ("list", "archive"):
            await show_list(update, context, archive=action == "archive")
            return
        if action == "source":
            clear_focus(context)
            cycle = svc.start_from_source(parts[2], parts[3])
            if not cycle["plan"] and cycle["status"] == "active":
                await reply(update, "Готовлю одну цель и критерии по сохранённому отчёту…")
                cycle = await asyncio.to_thread(svc.prepare_plan, cycle["id"])
            await show_cycle(update, context, cycle["id"])
            return
        if action in ("hint", "solution", "help"):
            content = svc.record_help(parts[2], action)
            await reply(update, "Помощь учтена. Эта попытка тренировочная." + (f"\n\n{content}" if action != "help" else ""))
            return
        if action in ("submit", "edit"):
            step = svc.step(parts[2])
            if action == "edit":
                if step["status"] != "awaiting_answer" or step["draft_revision"] != int(parts[3]):
                    raise ValueError("Это превью устарело. Открой актуальное продолжение.")
                clear_focus(context)
                context.user_data["awaiting_open_question_id"] = step["question_id"]
                await reply(update, "Пришли исправленный ответ текстом или голосом.")
                return
            clear_focus(context)
            await reply(update, "Проверяю ответ по сохранённым критериям…")
            cycle, step = await asyncio.to_thread(svc.submit_answer, step["id"], int(parts[3]))
            result = step["result"]
            labels = {"met": "Получилось", "failed": "Ошибка", "unobserved": "Недостаточно данных"}
            lines = [str(result.get("summary", "Оценка требует уточнения."))]
            for row in result.get("criteria", []):
                if isinstance(row, dict):
                    lines += [f"{labels.get(row.get('status'), 'Нужна проверка')}: {row.get('reason', '')}"]
            lines += [str(result.get("better_answer", ""))]
            await reply(update, "\n\n".join(lines))
            await show_cycle(update, context, cycle["id"])
            return
        cycle_id = parts[2]
        cycle = svc.get(cycle_id)
        if action == "show":
            await show_cycle(update, context, cycle_id)
            return
        if len(parts) < 4 or cycle["revision"] != int(parts[3]):
            await show_cycle(update, context, cycle_id)
            return
        if action == "history":
            lines = ["История попыток"]
            for step in svc.history(cycle_id):
                if step["kind"] == "plan" or step["status"] != "checked":
                    continue
                attempt = svc.open_questions.latest_attempt(step["question_id"])
                lines += [f"{date_text(step['created_at'], svc)} · {PHASES[step['kind']]}",
                          step["context"]["generated"]["question"],
                          "Ответ: " + (attempt.answer_text if attempt else "—"),
                          str(step["result"].get("summary", "")),
                          "С помощью" if step["result"].get("help_used") else "Без отмеченной помощи"]
            await reply(update, "\n\n".join(lines), cycle_keyboard(cycle, svc))
            return
        if action == "target":
            clear_focus(context)
            context.user_data["awaiting_cycle_target"] = cycle_id
            await reply(update, "Напиши, какое узкое умение нужно проверить или что неверно в оценке. История прежних попыток сохранится.")
            return
        if action == "restart":
            clear_focus(context)
            cycle = svc.restart(cycle_id)
            await reply(update, "Готовлю новую диагностику. Прежняя история сохранена…")
            await asyncio.to_thread(svc.prepare_plan, cycle["id"])
            await show_cycle(update, context, cycle["id"])
            return
        clear_focus(context)
        if action in ("plan", "refresh"):
            await reply(update, "Подготавливаю цель по материалу…")
            await asyncio.to_thread(svc.prepare_plan if action == "plan" else svc.refresh_plan, cycle_id)
        elif action in ("accept", "step", "early"):
            if action == "accept":
                svc.accept_target(cycle_id)
            await reply(update, "Подготавливаю задание…")
            step = await asyncio.to_thread(svc.start_step, cycle_id, early=action == "early")
            await show_step(update, context, step)
            return
        elif action == "pause":
            svc.pause(cycle_id)
        elif action == "dispute":
            svc.pause(cycle_id, "disputed")
        elif action == "close":
            svc.close(cycle_id)
        elif action == "resume":
            svc.resume(cycle_id)
        elif action == "postpone":
            svc.postpone(cycle_id)
        else:
            raise ValueError("Неизвестное действие.")
        await show_cycle(update, context, cycle_id)
    except ValueError as exc:
        await reply(update, str(exc), Markup([[Button("К проработкам", callback_data="lc:list")]]))
    except Exception:
        log.exception("Learning cycle callback failed action=%s", action)
        await reply(update, "Не удалось завершить запрос. Черновик и история сохранены. Повтори через «Проработка».",
                    Markup([[Button("К проработкам", callback_data="lc:list")]]))
