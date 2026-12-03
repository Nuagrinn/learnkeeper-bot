from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.features.learning_cycles.agent import VERSION, validate_plan, verdict_for
from app.features.learning_cycles.source_adapters import load_source
from app.features.open_questions.models import OpenQuestion, OpenQuestionAttempt
from app.features.open_questions.service import _material_context

UTC = timezone.utc
OPEN_STATES = ("pending", "generating", "awaiting_answer", "checking")


def uid():
    return uuid.uuid4().hex[:12]


def dumps(value):
    return json.dumps(value, ensure_ascii=False, default=lambda x: x.isoformat())


def decode(row):
    if row is None:
        return None
    result = dict(row)
    for key in list(result):
        if key.endswith("_json"):
            result[key[:-5]] = json.loads(result.pop(key))
    return result


class LearningCycleService:
    def __init__(self, db, repo, open_questions, agent, *, enabled=False, delay_hours=48,
                 timezone_name="Europe/Moscow", notify_hour=10, notify_minute=20, clock=None):
        if not 1 <= delay_hours <= 720:
            raise ValueError("Интервал проверки должен быть от 1 до 720 часов.")
        self.db, self.repo, self.open_questions, self.agent = db, repo, open_questions, agent
        self.enabled, self.delay_hours = enabled, delay_hours
        self.zone = ZoneInfo(timezone_name)
        self.notify_hour, self.notify_minute = notify_hour, notify_minute
        self.clock = clock or (lambda: datetime.now(UTC))
        self.lease_seconds = max(600, getattr(getattr(agent, "transport", None), "timeout_seconds", 240) + 60)

    def now(self):
        now = self.clock()
        if now.tzinfo is None:
            raise ValueError("Learning cycle clock must be timezone aware")
        return now.astimezone(UTC).replace(microsecond=0)

    def _enabled(self):
        if not self.enabled:
            raise ValueError("Проработка временно выключена. Сохранённая история остаётся доступна после включения.")

    def get(self, cycle_id):
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM learning_cycles WHERE id=?", (cycle_id,)).fetchone()
        if not row:
            raise ValueError("Проработка не найдена.")
        return decode(row)

    def step(self, step_id):
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM learning_cycle_steps WHERE id=?", (step_id,)).fetchone()
        if not row:
            raise ValueError("Шаг не найден.")
        return decode(row)

    def current_step(self, cycle_id):
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM learning_cycle_steps WHERE cycle_id=? "
                               "AND status IN ('pending','generating','awaiting_answer','checking') "
                               "ORDER BY rowid DESC LIMIT 1", (cycle_id,)).fetchone()
        return decode(row)

    def history(self, cycle_id):
        with self.db.session() as conn:
            rows = conn.execute("SELECT * FROM learning_cycle_steps WHERE cycle_id=? ORDER BY rowid", (cycle_id,)).fetchall()
        return [decode(r) for r in rows]

    def list_cycles(self, *, archive=False, due=False, limit=20):
        where = "status IN ('verified','closed')" if archive else "status IN ('active','paused')"
        params = []
        if due:
            where += " AND status='active' AND phase='wait_verify' AND due_at<=? AND eligible_at<=?"
            params.extend([self.now().isoformat(), self.now().isoformat()])
        with self.db.session() as conn:
            rows = conn.execute(f"SELECT * FROM learning_cycles WHERE {where} ORDER BY updated_at DESC LIMIT ?",
                                (*params, min(max(limit, 1), 100))).fetchall()
        return [decode(r) for r in rows]

    def _event(self, conn, cycle_id, kind, payload=None, step_id=None):
        conn.execute("INSERT INTO learning_cycle_events(cycle_id,step_id,kind,payload_json,created_at) VALUES(?,?,?,?,?)",
                     (cycle_id, step_id, kind, dumps(payload or {}), self.now().isoformat()))

    def start_from_source(self, kind, source_id):
        self._enabled()
        source = load_source(self.db, self.open_questions, kind, source_id)
        key = f"{kind}:{source['id']}:initial"
        stamp = self.now().isoformat()
        with self.db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT id FROM learning_cycles WHERE source_type=? AND source_id=? ORDER BY rowid DESC LIMIT 1",
                                    (kind, source["id"])).fetchone()
            if existing:
                cycle_id = existing["id"]
            else:
                cycle_id = uid()
                conn.execute("INSERT INTO learning_cycles(id,source_type,source_id,creation_key,topic_id,topic_title,"
                             "source_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                             (cycle_id, kind, source["id"], key, source["topic_id"], source["topic_title"],
                              dumps(source), stamp, stamp))
                self._event(conn, cycle_id, "created")
        return self.get(cycle_id)

    def _materials(self, topic_id):
        topic = self.repo.get_topic(topic_id)
        if not topic:
            raise ValueError("Тема отсутствует в каталоге. Обнови источник перед продолжением.")
        context = _material_context(self.repo.get_topic_materials(topic))
        remaining, result = 48000, []
        for item in context:
            if remaining <= 0:
                break
            excerpt = item["excerpt"][:remaining]
            remaining -= len(excerpt)
            if excerpt.strip():
                result.append({**item, "excerpt": excerpt})
        if not result:
            raise ValueError("У темы нет читаемого материала.")
        return result

    def _source_unchanged(self, cycle):
        try:
            current = {m["source_path"]: m["excerpt"] for m in self._materials(cycle["topic_id"])}
        except ValueError:
            return False
        return all(current.get(m["source_path"], "")[:len(m["excerpt"])] == m["excerpt"] for m in cycle["material"])

    def _reserve(self, cycle_id, kind, *, step_id=None):
        self._enabled()
        now = self.now()
        with self.db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cycle = decode(conn.execute("SELECT * FROM learning_cycles WHERE id=?", (cycle_id,)).fetchone())
            if not cycle or cycle["status"] != "active":
                raise ValueError("Сначала возобнови проработку.")
            row = conn.execute("SELECT * FROM learning_cycle_steps WHERE cycle_id=? "
                               "AND status IN ('pending','generating','awaiting_answer','checking')", (cycle_id,)).fetchone()
            step = decode(row)
            if step_id and (not step or step["id"] != step_id):
                raise ValueError("Этот шаг уже завершён. Открой актуальное продолжение.")
            if step:
                if step["lease_until"] and step["lease_until"] > now.isoformat():
                    raise ValueError("Этот запрос уже обрабатывается. Результат появится здесь.")
                if step["kind"] != kind or step["cycle_revision"] != cycle["revision"]:
                    raise ValueError("Шаг устарел. Открой актуальную проработку.")
                if not step_id and step["question_id"]:
                    return step, None
            else:
                step = {"id": uid()}
                conn.execute("INSERT INTO learning_cycle_steps(id,cycle_id,cycle_revision,kind,status,created_at,updated_at) "
                             "VALUES(?,?,?,?,'pending',?,?)", (step["id"], cycle_id, cycle["revision"], kind, now.isoformat(), now.isoformat()))
            token = uid()
            state = "checking" if step_id else "generating"
            conn.execute("UPDATE learning_cycle_steps SET status=?,operation_token=?,lease_until=?,updated_at=? WHERE id=?",
                         (state, token, (now + timedelta(seconds=self.lease_seconds)).isoformat(), now.isoformat(), step["id"]))
        return self.step(step["id"]), token

    def _claim_result(self, conn, step_id, token):
        step = decode(conn.execute("SELECT * FROM learning_cycle_steps WHERE id=?", (step_id,)).fetchone())
        cycle = decode(conn.execute("SELECT * FROM learning_cycles WHERE id=?", (step["cycle_id"],)).fetchone())
        if step["operation_token"] != token or cycle["status"] != "active" or step["cycle_revision"] != cycle["revision"]:
            raise ValueError("Результат устарел; состояние проработки уже изменилось.")
        return cycle, step

    def _release(self, step_id, token):
        with self.db.session() as conn:
            conn.execute("UPDATE learning_cycle_steps SET status=CASE WHEN question_id IS NULL THEN 'pending' ELSE 'awaiting_answer' END,"
                         "operation_token=NULL,lease_until=NULL WHERE id=? AND operation_token=?", (step_id, token))

    def prepare_plan(self, cycle_id):
        self._enabled()
        cycle = self.get(cycle_id)
        if cycle["plan"]:
            return cycle
        step, token = self._reserve(cycle_id, "plan")
        try:
            self.open_questions._sync_repo()
            material = self._materials(cycle["topic_id"])
            from app.features.learning_map.criteria import definitions, bind
            catalog_criteria = definitions(self.db,cycle['topic_id'])
            plan = validate_plan(self.agent.plan({"topic_title": cycle["topic_title"], "source": cycle["source"],
                                                  "target_request": cycle["source"].get("target_request", ""),
                                                  "catalog_criteria": catalog_criteria,
                                                  "material": material}), cycle["source"], material)
            plan = bind(plan,catalog_criteria)
            paths = {c["source_ref"] for c in plan["criteria"]}
            material = [m for m in material if m["source_path"] in paths]
            with self.db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._claim_result(conn, step["id"], token)
                conn.execute("UPDATE learning_cycles SET plan_json=?,material_json=?,updated_at=? WHERE id=?",
                             (dumps(plan), dumps(material), self.now().isoformat(), cycle_id))
                conn.execute("UPDATE learning_cycle_steps SET status='checked',result_json=?,operation_token=NULL,lease_until=NULL WHERE id=?",
                             (dumps(plan), step["id"]))
                self._event(conn, cycle_id, "plan_prepared", step_id=step["id"])
        except Exception:
            self._release(step["id"], token)
            raise
        return self.get(cycle_id)

    def accept_target(self, cycle_id):
        self._enabled()
        cycle = self.get(cycle_id)
        if not cycle["plan"]:
            raise ValueError("Сначала подготовь цель.")
        with self.db.session() as conn:
            phase = "practice" if cycle["plan"]["evidence_kind"] == "error" else "diagnose"
            changed = conn.execute("UPDATE learning_cycles SET phase=?,updated_at=? WHERE id=? AND phase='prepare' AND status='active'",
                                   (phase, self.now().isoformat(), cycle_id)).rowcount
            if changed:
                self._event(conn, cycle_id, "target_accepted")
        return self.get(cycle_id)

    def start_step(self, cycle_id, *, early=False):
        self._enabled()
        cycle = self.get(cycle_id)
        if cycle["status"] != "active" or cycle["phase"] == "prepare":
            raise ValueError("Сначала прими цель или возобнови проработку.")
        current = self.current_step(cycle_id)
        if current and current["question_id"]:
            return current
        self.open_questions._sync_repo()
        if not self._source_unchanged(cycle):
            self.pause(cycle_id, "source_changed")
            raise ValueError("Материал изменился. Обнови план; прежние попытки сохранены.")
        kind = current["kind"] if current else cycle["phase"]
        if kind == "wait_verify":
            if cycle["eligible_at"] and cycle["eligible_at"] <= self.now().isoformat():
                kind = "verify"
            elif early:
                kind = "practice"
            else:
                raise ValueError("Срок самостоятельной проверки ещё не наступил. Можно выбрать тренировку.")
        step, token = self._reserve(cycle_id, kind)
        if token is None:
            return step
        try:
            history = self.history(cycle_id)
            previous = [s["context"].get("generated", {}) for s in history if s["question_id"]]
            generated = self.agent.generate({"topic_title": cycle["topic_title"], "target": cycle["plan"]["target"],
                                             "criteria": cycle["plan"]["criteria"], "kind": kind,
                                             "material": cycle["material"], "previous_cases": previous[-12:]})
            for key in ("question", "answer_format_hint", "hint", "solution", "case_key"):
                if not isinstance(generated.get(key), str) or not generated[key].strip() or len(generated[key]) > 3000:
                    raise ValueError("Не удалось получить корректное задание. Повтори попытку.")
            paths = {m["source_path"] for m in cycle["material"]}
            if not generated.get("source_refs") or not set(generated["source_refs"]).issubset(paths):
                raise ValueError("Задание ссылается на неизвестный материал.")
            if any(generated["question"].strip() == p.get("question", "").strip() or generated["case_key"] == p.get("case_key") for p in previous):
                raise ValueError("Агент повторил прежний случай. Повтори генерацию нового задания.")
            # A model's format example may accidentally reveal the actual solution.
            # Keep the pre-answer instruction deterministic and answer-free.
            generated["answer_format_hint"] = "Ответь своими словами: результат, причина и важные ограничения."
            now = self.now()
            question = OpenQuestion(id=uid(), topic_id=cycle["topic_id"], topic_title=cycle["topic_title"], section="",
                quiz_session_id="", origin="learning_cycle", status="active", question_kind=kind,
                question_text=generated["question"], answer_format_hint=generated["answer_format_hint"],
                expected_points=[c["criterion"] for c in cycle["plan"]["criteria"]], rubric=cycle["plan"]["criteria"],
                source_refs=generated["source_refs"], material_fingerprint="", material_snapshot={"context": cycle["material"]},
                generator_provider=self.agent.provider, generator_model=self.agent.model, generate_prompt_version=VERSION,
                created_at=now, updated_at=now)
            context = {"material": cycle["material"], "criteria": cycle["plan"]["criteria"], "generated": generated}
            with self.db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._claim_result(conn, step["id"], token)
                self.open_questions._insert_question(question, conn=conn)
                conn.execute("UPDATE learning_cycle_steps SET status='awaiting_answer',question_id=?,context_json=?,operation_token=NULL,lease_until=NULL WHERE id=?",
                             (question.id, dumps(context), step["id"]))
                conn.execute("UPDATE learning_cycles SET phase=?,due_at=NULL,updated_at=? WHERE id=?", (kind, now.isoformat(), cycle_id))
                self._event(conn, cycle_id, "question_created", {"kind": kind}, step["id"])
        except Exception:
            self._release(step["id"], token)
            raise
        return self.step(step["id"])

    def save_answer_draft(self, step_id, text, source="text"):
        self._enabled()
        if not text.strip() or len(text) > 16000:
            raise ValueError("Ответ должен содержать от 1 до 16000 символов.")
        with self.db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            step = decode(conn.execute("SELECT * FROM learning_cycle_steps WHERE id=?", (step_id,)).fetchone())
            if not step:
                raise ValueError("Шаг не найден.")
            cycle = conn.execute("SELECT status FROM learning_cycles WHERE id=?", (step["cycle_id"],)).fetchone()
            if cycle["status"] != "active" or step["status"] != "awaiting_answer":
                raise ValueError("Этот шаг сейчас не ожидает ответа. Нажми «Продолжить».")
            conn.execute("UPDATE learning_cycle_steps SET draft_text=?,draft_source=?,draft_revision=draft_revision+1,updated_at=? WHERE id=?",
                         (text.strip(), source, self.now().isoformat(), step_id))
        return self.step(step_id)

    def submit_answer(self, step_id, draft_revision):
        self._enabled()
        step = self.step(step_id)
        if step["status"] == "checked":
            return self.get(step["cycle_id"]), step
        if step["draft_revision"] != draft_revision or not step["draft_text"]:
            raise ValueError("Превью устарело. Открой текущий ответ перед отправкой.")
        step, token = self._reserve(step["cycle_id"], step["kind"], step_id=step_id)
        try:
            if step["draft_revision"] != draft_revision:
                raise ValueError("Ответ изменился; открой новое превью.")
            cycle = self.get(step["cycle_id"])
            context = step["context"]
            result = self.agent.check({"topic_title": cycle["topic_title"], "question": context["generated"]["question"],
                "criteria": context["criteria"], "material": context["material"],
                "answer_text": step["draft_text"], "answer_source": step["draft_source"]})
            verdict = verdict_for(result, context["criteria"], step["draft_text"])
            result = {**result, "effective_verdict": verdict}
            if verdict == "uncertain":
                # Preserve the raw assessment for audit, but do not present unsupported
                # claims or a guessed model answer as confident learner feedback.
                result["reported_assessment"] = dict(result)
                clarification = str(result.get("uncertainty_reason") or "Нужно уточнить ответ по указанным критериям.")
                result["summary"] = "Недостаточно данных для уверенной оценки. " + clarification
                result["better_answer"] = ""
                result["criteria"] = [{"id": c["id"], "status": "unobserved", "evidence": "",
                                       "reason": c["criterion"]} for c in context["criteria"]]
            now = self.now()
            source_changed = not self._source_unchanged(cycle)
            rows = result.get("criteria") if isinstance(result.get("criteria"), list) else []
            rows = [r for r in rows if isinstance(r, dict)]
            attempt = OpenQuestionAttempt(id=uid(), open_question_id=step["question_id"], answer_text=step["draft_text"],
                answer_source=step["draft_source"], score_percent=100.0 if verdict == "pass" else 0.0, layer_reached=0,
                summary=str(result.get("summary", "Оценка требует уточнения."))[:2000],
                strong_points=[str(r.get("reason", "")) for r in rows if r.get("status") == "met"],
                missing_points=[str(r.get("reason", "")) for r in rows if r.get("status") != "met"], false_models=[],
                better_answer=str(result.get("better_answer", ""))[:3000], next_drill="Продолжи проработку по сохранённой цели.",
                should_create_mistake_work=False, checker_provider=self.agent.provider, checker_model=self.agent.model,
                check_prompt_version=VERSION, raw_report=result, created_at=now)
            with self.db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")
                cycle, current = self._claim_result(conn, step_id, token)
                independent = (step["kind"] == "verify" and not current["help_used"] and cycle["eligible_at"]
                               and cycle["eligible_at"] <= step["created_at"] and self.agent.provider != "fake")
                status, phase, reason = "active", "practice", ""
                eligible, due, verified_at, verified_id = None, None, None, None
                failures = 0 if verdict == "pass" else cycle["failures"] + 1
                if source_changed:
                    status, reason = "paused", "source_changed"
                elif verdict == "pass" and independent:
                    status, phase, verified_at, verified_id = "verified", "verify", now.isoformat(), attempt.id
                elif verdict == "pass":
                    phase = "wait_verify"
                    eligible = (now + timedelta(hours=self.delay_hours)).isoformat()
                    due = eligible
                elif failures >= 2:
                    status, reason = "paused", "needs_help"
                elif verdict == "uncertain":
                    phase = "diagnose"
                result["independent"] = bool(independent)
                result["help_used"] = bool(current["help_used"])
                self.open_questions._insert_attempt(attempt, conn=conn)
                self.open_questions._mark_answered(step["question_id"], now=now, conn=conn)
                conn.execute("UPDATE learning_cycle_steps SET status='checked',attempt_id=?,result_json=?,draft_text='',"
                             "operation_token=NULL,lease_until=NULL,updated_at=? WHERE id=?",
                             (attempt.id, dumps(result), now.isoformat(), step_id))
                conn.execute("UPDATE learning_cycles SET status=?,phase=?,reason=?,failures=?,eligible_at=?,due_at=?,"
                             "verified_at=?,verified_attempt_id=?,last_notified_date=NULL,updated_at=? WHERE id=?",
                             (status, phase, reason, failures, eligible, due, verified_at, verified_id, now.isoformat(), cycle["id"]))
                self._event(conn, cycle["id"], "answer_checked", {"verdict": verdict, "independent": bool(independent)}, step_id)
        except Exception:
            self._release(step_id, token)
            raise
        return self.get(step["cycle_id"]), self.step(step_id)

    def record_help(self, step_id, kind="hint"):
        self._enabled()
        step = self.step(step_id)
        with self.db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute("UPDATE learning_cycle_steps SET help_used=1 WHERE id=? AND status IN ('awaiting_answer','checking')",
                                   (step_id,)).rowcount
            if not changed:
                raise ValueError("Шаг уже закрыт. Открой его результат в истории.")
            self._event(conn, step["cycle_id"], "help_used", {"kind": kind}, step_id)
        return step["context"]["generated"].get("solution" if kind == "solution" else "hint", "")

    def pause(self, cycle_id, reason="user"):
        return self._change_state(cycle_id, "paused", reason)

    def close(self, cycle_id):
        return self._change_state(cycle_id, "closed", "user")

    def _change_state(self, cycle_id, status, reason):
        self._enabled()
        with self.db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cycle = decode(conn.execute("SELECT * FROM learning_cycles WHERE id=?", (cycle_id,)).fetchone())
            if not cycle or cycle["status"] in ("closed", "verified") and reason != "disputed":
                raise ValueError("Проработка уже завершена.")
            conn.execute("UPDATE learning_cycles SET status=?,reason=?,revision=revision+1,updated_at=? WHERE id=?",
                         (status, reason, self.now().isoformat(), cycle_id))
            if reason == "disputed":
                conn.execute("UPDATE learning_cycles SET phase='practice',eligible_at=NULL,due_at=NULL,"
                             "verified_at=NULL,verified_attempt_id=NULL WHERE id=?", (cycle_id,))
                conn.execute("UPDATE learning_cycle_steps SET status='void',operation_token=NULL,lease_until=NULL "
                             "WHERE cycle_id=? AND status IN ('pending','generating','awaiting_answer','checking')", (cycle_id,))
            conn.execute("UPDATE learning_cycle_steps SET cycle_revision=cycle_revision+1,operation_token=NULL,lease_until=NULL,"
                         "status=CASE WHEN ?='closed' THEN 'void' WHEN question_id IS NULL THEN 'pending' ELSE 'awaiting_answer' END "
                         "WHERE cycle_id=? AND status IN ('pending','generating','awaiting_answer','checking')", (status, cycle_id))
            self._event(conn, cycle_id, status, {"reason": reason})
        return self.get(cycle_id)

    def resume(self, cycle_id):
        self._enabled()
        cycle = self.get(cycle_id)
        if cycle["reason"] == "source_changed":
            raise ValueError("Сначала обнови план по изменившемуся источнику.")
        with self.db.session() as conn:
            changed = conn.execute("UPDATE learning_cycles SET status='active',reason='',failures=0,updated_at=? WHERE id=? AND status='paused'",
                                   (self.now().isoformat(), cycle_id)).rowcount
            if changed:
                self._event(conn, cycle_id, "resumed")
        return self.get(cycle_id)

    def refresh_plan(self, cycle_id, target_request=""):
        self._enabled()
        cycle = self.get(cycle_id)
        if cycle["status"] == "closed":
            raise ValueError("Закрытый цикл остаётся в истории; начни новый из свежего отчёта.")
        source = dict(cycle["source"])
        if target_request:
            source["target_request"] = target_request[:2000]
        with self.db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE learning_cycle_steps SET status='void',operation_token=NULL,lease_until=NULL "
                         "WHERE cycle_id=? AND status IN ('pending','generating','awaiting_answer','checking')", (cycle_id,))
            conn.execute("UPDATE learning_cycles SET status='active',phase='prepare',reason='',revision=revision+1,source_json=?,"
                         "plan_json='{}',material_json='[]',failures=0,eligible_at=NULL,due_at=NULL,verified_at=NULL,"
                         "verified_attempt_id=NULL,updated_at=? WHERE id=?", (dumps(source), self.now().isoformat(), cycle_id))
            self._event(conn, cycle_id, "plan_refresh_requested", {"target_request": target_request})
        return self.prepare_plan(cycle_id)

    def postpone(self, cycle_id):
        self._enabled()
        cycle = self.get(cycle_id)
        due_at = max((self.now() + timedelta(days=1)).isoformat(), cycle["eligible_at"] or "")
        with self.db.session() as conn:
            conn.execute("UPDATE learning_cycles SET due_at=?,last_notified_date=NULL,updated_at=? "
                         "WHERE id=? AND status='active' AND phase='wait_verify'",
                         (due_at, self.now().isoformat(), cycle_id))
        return self.get(cycle_id)

    def restart(self, cycle_id):
        self._enabled()
        cycle = self.get(cycle_id)
        if cycle["status"] not in ("verified", "closed"):
            raise ValueError("Продолжи текущую проработку.")
        key, new_id = f"restart:{cycle_id}:{cycle['revision']}", uid()
        source = {**cycle["source"], "fresh_diagnosis": True,
                  "target_request": cycle["plan"].get("target", "")}
        stamp = self.now().isoformat()
        with self.db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT id FROM learning_cycles WHERE creation_key=?", (key,)).fetchone()
            if existing:
                new_id = existing["id"]
            else:
                conn.execute("INSERT INTO learning_cycles(id,source_type,source_id,creation_key,topic_id,topic_title,"
                             "source_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                             (new_id, cycle["source_type"], cycle["source_id"], key, cycle["topic_id"], cycle["topic_title"],
                              dumps(source), stamp, stamp))
                self._event(conn, new_id, "restarted", {"previous_cycle_id": cycle_id})
        return self.get(new_id)

    def due_for_notification(self):
        if not self.enabled:
            return []
        local = self.now().astimezone(self.zone)
        if (local.hour, local.minute) < (self.notify_hour, self.notify_minute):
            return []
        return [c for c in self.list_cycles(due=True, limit=100)
                if c["last_notified_date"] != local.date().isoformat() and not self.current_step(c["id"])]

    def topic_has_active_quiz(self, topic_id):
        cutoff = (self.now().astimezone(self.zone) - timedelta(hours=24)).replace(tzinfo=None).isoformat()
        with self.db.session() as conn:
            return bool(conn.execute("SELECT 1 FROM quiz_sessions WHERE topic_id=? AND status='in_progress' AND started_at>=? LIMIT 1",
                                     (topic_id, cutoff)).fetchone())

    def mark_notified(self, cycle_id, message_id=None):
        with self.db.session() as conn:
            conn.execute("UPDATE learning_cycles SET last_notified_date=?,notification_message_id=? WHERE id=?",
                         (self.now().astimezone(self.zone).date().isoformat(), str(message_id or ""), cycle_id))
