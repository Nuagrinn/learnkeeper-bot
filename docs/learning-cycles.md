# Targeted learning cycles

Learning cycles link a saved explanation check, open-question answer or quiz mistake
report to one narrow target, practice and a delayed independent check. They are
separate from whole-topic quiz scheduling. A quiz score never resolves a cycle.

## Configuration and UI

- `LEARNING_CYCLES_ENABLED=false` by default. Enable explicitly after migration and checks.
- `LEARNING_CYCLE_VERIFY_DELAY_HOURS=48`, integer 1–720. The delay is a product default.
- Uses the open-question Claude provider/model/timeout and the existing restricted
  subprocess transport and usage recorder. Fake/disabled configuration cannot run
  the real feature. The fake provider cannot certify a cycle.
- Notification window and timezone use `DAILY_QUIZ_TIME` / `DAILY_QUIZ_TIMEZONE`;
  the daily random quiz does not have to be enabled.

Start with «Проработать / продолжить» on a saved report, or return via
«🗂 Проработка» → «Проработка пробелов». Text and voice use a durable editable
preview. Goal correction is text-based. Old report buttons may need reopening the
saved report to display the new control. `/due` and `/schedule` include cycles.

One target has 1–3 fixed criteria supported by literal material quotes. Explicit
wrong claims require a literal quote from the source answer. Missing evidence and
multiple-choice mistakes start with diagnosis, not an asserted false model.
Criteria results are `met`, `failed`, `unobserved`; missing or fabricated evidence
and contradictory verdicts are treated as uncertain. Two unsuccessful/uncertain
attempts pause the cycle for help or goal correction.

Immediate success schedules a later check. A new case after the delay, without
recorded help and meeting every criterion, records a dated verification. Hints,
solutions and self-reported help make the attempt practice. Early work also stays
practice. Closing a cycle does not certify anything. The bot cannot observe help
outside the cycle unless the learner reports it.

## Persistence and failure handling

Migration 017 adds cycles, steps and events. Questions/answers reuse
`open_questions` / `open_question_attempts` with `origin=learning_cycle`.
Legacy lists exclude these questions; legacy check/delete operations reject them.
This guard applies even when the feature flag is off.

The service owns transitions. Generation/checking reserves a leased operation in
a short transaction, calls the provider outside the transaction, then checks the
token and cycle revision before committing. A checked answer, closed question,
step result, cycle transition and event commit together. Stale results cannot
change a paused/revised cycle. Model transport timeouts can still cause remote
duplicate work; only local result application is idempotent.

The step keeps the exact material text, criteria and generated task. Checks use
that snapshot. Relevant material drift pauses completion until an explicit plan
refresh. Earlier evidence remains in history. Drafts survive restart; users must
press Continue to restore input focus. No live personal records are written to
the public material repository.

Notifications combine topic reviews and up to three due cycles for the same topic,
respect active quizzes, and record successful sends. Telegram delivery and SQLite
cannot commit together; an ambiguous network result can duplicate a notification,
but its button points to the same step. A cycle is notified at most once per local
day after successful delivery.

## Validation and release

Run `python -m unittest discover -s tests`. New tests cover full delayed cycles,
hints, premature answers, uncertain assessments, stale previews, restart, transaction
failure, leases, source drift, source adapters, legacy routing and Telegram controls.

An explicit real-provider evaluation uses only synthetic data:

```
python -m tools.evaluate_learning_cycles --settings-root /path/to/configured/repo --output /tmp/cycle-evaluation.json
```

This makes provider calls but does not open the learner DB or send Telegram messages.
Review the generated plan/task as well as the twelve labeled answer results.
It is a smoke evaluation, not proof of educational effectiveness.

Before deployment, make and validate a SQLite backup. Migration is additive;
existing reports are not regraded. Start with the flag disabled, verify migration
and service health, then enable. Quick rollback is disabling the flag while retaining
the new version's origin guards. Do not blindly roll back to a build that treats
cycle questions as ordinary open questions. Preserve the DB; restoring an old
backup can discard subsequent learner activity.

## Initial validation (2026-12-03)

- 169 unit/integration tests pass locally, including 29 cycle-specific tests.
- The pre-release suite also passed under the server's Python 3.12 environment.
- Claude Sonnet 5 checker evaluation: 12/12 labeled synthetic cases produced the
  expected conservative verdict. An initial ambiguous-answer misclassification
  led to an explicit ambiguity field and clarification handling.
- Generated practice/verification examples were reviewed against the same criteria.
  Pre-answer format instructions are deterministic: generated examples can leak
  the solution. Questions must supply any auxiliary facts outside the target skill.
- These checks establish implementation behavior; real delayed learning outcomes
  still require the owner's use of the feature.
