# Progress reports

`📊 Отчёт о прогрессе` and `/progress_report` generate a short Russian report in
the owner's private Telegram chat. First use reviews the available history;
later requests compare against the latest compatible successful overview.
`/progress_report 7`, `30`, and `overview` select a rolling week, month, or full
overview. The report keyboard exposes these periods, saved history, underlying
questions/answers, qualifications, success criteria, and existing topic actions.
The learning map links back to a report for the current topic/block or all topics.
There is no scheduled reporting and reports never change learning grades or plans.

## Data and interpretation

- Migration 019 adds private reports and durable request jobs. No new dependency
  or provider configuration is needed: the existing open-question Claude transport,
  structured output, timeout and `llm_usage` recording are reused.
- The shared map normalizer counts one observation per actual attempt, excludes
  fake/deleted sources, preserves unknown help and disputed criteria, and avoids
  counting a cycle answer twice. Legacy naive observation times are Moscow-local;
  timezone-bearing cycle dates keep their offsets. This fixes the map's former
  UTC interpretation of legacy naive observations as well.
- A consistent short SQLite read transaction collects all-event counts, catalog
  scope, source hashes and answered primary evidence. The LLM runs outside it.
  Periods are `[start,end)`. Current catalog coverage is not historical mastery.
  Previous report prose is never used as progress evidence.
- Prompt context is capped at 100,000 JSON characters. Metadata shared by quiz
  questions is emitted once per attempt. Sampling gives each topic free answers,
  a recent mistake and success, then older mistakes and further counterexamples.
  Aggregates count all events; the number of omitted examples and field clipping
  are explicit. Source hashes cover unsampled rows too. No pending task solutions,
  unrelated personal notes, production environment, or full repo enter the prompt.
- Automated progress claims require a pair tied to one persistent criterion;
  legacy answers can inform the overview and concerns, not a measured improvement.
  Comparisons remain partial. Even the same topic/material is not proof
  of equal task difficulty. No global knowledge percentage or difficulty-adjusted
  score is invented. Grader judgments are labelled as judgments, with instructions
  to recognize contradictory keys and requirements not actually asked.
- Output checks enforce references, real matching topic actions, size limits,
  at least two attempts for a progress claim and qualifications for hypotheses.
  Numeric prose is disallowed; dates/counts are rendered by code. Structural
  validation does not prove semantic correctness. One repair attempt is allowed.

## Reliability and privacy

Only the configured owner in a private chat can generate or read a report.
Generation runs in an application background task; the bot remains responsive.
Durable request IDs deduplicate Telegram updates and one active job per owner
prevents concurrent paid calls. Expired jobs cannot publish. Repeating an unchanged
request reuses the saved report with its original date; rolling-window caches also
check which observations are inside both intervals. Provider/prompt/rule versions
participate in cache identity. An agent failure is explicitly shown as a factual
fallback and may be retried on the next request, not mistaken for a full report.

No-history and no-new-observations periods skip the LLM. A first full overview
still interprets old history, with a stale-evidence footer after a long pause.
The source hash is checked again before saving to prevent publication of evidence
deleted or corrected during generation. Source deletion/correction triggers clear
all copied inputs and outputs conservatively and mark reports invalidated. Their
metadata remains in history so a user can request a fresh report. Old report
messages already delivered to Telegram cannot be retroactively erased by SQLite.

Generation and delivery have separate statuses. A Telegram timeout with uncertain
delivery is not automatically resent; the saved report is accessible in history.
No exactly-once delivery guarantee is claimed. Private answers, reports, previews
and snapshots must not be committed to this public repository.

## Verification

`python -m unittest discover -s tests -q` covers the feature and existing bot.
Report tests include source filtering, cycle deduplication/disputes, Moscow dates,
interval boundaries, cache changes, source deletion while generating, expired jobs,
provider fallback, source reference validation, bounded sampling and Telegram access.
Production preflight uses a separate SQLite backup/copy, applies migration there,
generates a real report with the configured provider, checks cache reuse and the
no-new-attempts path, and checks SQLite integrity before deployment.
