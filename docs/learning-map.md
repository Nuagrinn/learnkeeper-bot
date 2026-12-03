# Learning map

The private Telegram Mini App reads the same SQLite history as the bot. `/map`,
the main keyboard and the private chat menu open `/learning-map/`. Topic links
return to a choice of existing bot actions; cycle links open the existing cycle.
Opening a map never calls an LLM or creates a training attempt.

## Runtime

- `LEARNING_MAP_ENABLED=true`
- `LEARNING_MAP_URL=https://YOUR_HOST/learning-map/`
- `LEARNING_MAP_BOT_USERNAME=your_bot` (without `@`)
- Existing `DB_PATH`, `LK_PREP_PATH`, `TG_USER_ID`, `TELEGRAM_BOT_TOKEN` settings.

The bot publishes validated catalog snapshots at startup, after material reads,
and every five minutes. It reads a fixed committed Git tree via `git archive`;
uncommitted source edits do not enter production snapshots. Malformed sources
retain the last good revision and expose a non-sensitive warning in the UI.
Database migration 018 is additive; training topic IDs and attempts are untouched.

The web process (`python -m app.adapters.web.server`) only reads SQLite, using a
read-only connection and one transaction per response. It does not import
AppServices, migrate, poll Telegram, synchronize Git, or invoke agents. Focus
changes are sent to the bot with a signed-in private chat deep link. The bot
captures a fixed list of learning-unit IDs and its catalog revision.

The standard-library HTTP server is an **internal adapter**, not public ingress.
Put Caddy or another HTTPS proxy in front. Production uses a Unix socket; the
development fallback binds only `127.0.0.1:8787`. Set `LEARNING_MAP_PORT` to change
that development port. The included systemd unit binds a socket directory from
the existing Caddy `/config` mount into `/run/learnkeeper-map`. Provision that
directory owned by `learnkeeper:learnkeeper`, mode 0750, before enabling the unit.
The Caddy container must have permission to connect to the socket.

Add this handler before the existing fallback proxy, preserving its routes:

```caddy
@learning_map path /learning-map /learning-map/*
handle @learning_map {
    reverse_proxy unix//config/learning-map/http.sock
}
```

Do not use `handle_path` (the application expects the prefix). Validate Caddy's
configuration before reload. Verify the existing service still works afterward.
Install/enable `deploy/systemd/learnkeeper-map.service`; future deployments
restart it only if enabled. Back up SQLite before initial migration. Disable the
feature and stop the map service to roll back the UI; do not delete history.

## Authentication and privacy

`POST /learning-map/api/auth` validates Telegram initData using the bot-token HMAC,
rejects duplicates, checks auth_date (five minutes, at most 30 seconds in the
future), and requires the configured owner ID. A signed 12-hour HttpOnly Secure
SameSite=Strict cookie authorizes subsequent reads. For Telegram Web, the auth response includes the same signed
session, held only in page memory and sent as a Bearer header when third-party
cookies are blocked. No session is stored in localStorage. Telegram query parameters
and arbitrary browser-supplied user IDs do not authorize a request. Origin is
checked for authentication; no CORS is enabled. No credentials enter logs or URLs.
Static HTML is public but contains no learning data. API responses use no-store.
An ordinary browser without a valid session sees the Telegram entry screen.
Pending question solutions and complete user answers are never returned by the
map API; completed criterion evidence quotes are visible only to the owner.

GET endpoints:

- `/learning-map/api/state`: version, active/archive nodes, coverage, signals,
  current fixed focus, catalog diff and aliases/lineage.
- `/learning-map/api/node?id=entry:b01&offset=0`: same consistent snapshot plus
  criterion history, cycles and 20 completed observations. `next_offset` paginates.
- `/learning-map/healthz`: process liveness only, no private data.

## Catalog contract

ROOT.md blocks need a permanent marker, for example
`<!-- lk:block-id=go-basics -->`. Block names and ordering may change; IDs must not.
Reference blocks use `<!-- lk:block-id=go-idioms mode=reference -->`. Source IDs
are preserved; presentation IDs are `block:<id>` and `entry:<topic_id>`. Each node
has one primary parent. Indexes recurse using the shared catalog readers.
Planned study topics count in program coverage even when they have no files;
books/index containers and references do not count as study topics.

An intentionally empty source needs `<!-- lk:empty-catalog -->` (whole ROOT with
no blocks) or `<!-- lk:empty-index -->` (linked index). Existing empty blocks are
valid. Missing indexes, malformed table rows, conflicting IDs, parent cycles,
missing/outside-repository paths reject the whole candidate.

Optional `learning-map.json`:

```json
{
  "aliases": {"old01": "new01"},
  "lineage": [{"kind": "split", "from": ["old02"], "to": ["new02", "new03"]}],
  "criteria": [{"topic_id": "b01", "id": "append-aliasing", "version": 1,
                "text": "Предсказать изменения исходного слайса после append и объяснить их"}]
}
```

Examples are a schema illustration, not catalog entries to copy blindly. Alias
means proven identical identity: its source must be absent and target present.
Aliases aggregate distinct attempts once. Split/merge lineage is only navigation
context: it never transfers successes to new topics. Removed nodes and old
attempts remain accessible through the archive. A later reintroduction of the
same ID reattaches history. Historical topics older than the first map snapshot
are also exposed in the archive when they have observations.

Criterion meaning is immutable for `(topic_id,id,version)` across publications.
The cycle planner receives available definitions; an exact, unambiguous reuse of
the definition text binds a new criterion to its version. Otherwise it remains
local to that cycle and wording. No fuzzy semantic matching occurs. Historical
criteria are **not backfilled** into an invented common assessment framework.
Personal cycle IDs/bindings must never go into the public materials repository.
Catalog-wide criterion definitions can be added incrementally; without them the
matrix still compares attempts within each fixed-criterion learning cycle.

## Metric rules v1

- Coverage: active distinct study units with a completed non-fake observation /
  all active study units. This is not a mastery score.
- Quiz result: the score of that particular finished quiz. Derived mistake
  reports do not become additional observations. Cycle steps and their open
  answer records are normalized into one attempt.
- Repeat signal: at least two failures of one criterion in distinct cases since
  the last success without help. Persistent signal: at least three failures,
  two distinct cases and two Moscow calendar dates. Thresholds are explicit
  operational rules, not a statistical diagnosis.
- Aided success does not resolve an independent-skill concern. An ordinary
  no-hint success resets the current failure streak but does not mean delayed
  verification. Uncertain/disputed assessments do not count as failures.
- Dispute events continue excluding previous evidence after a cycle resumes.
  Deleted explanations/questions and fake provider results are excluded.
- Independent verification is the existing cycle service's delayed no-hint
  verification flag plus a pass. It applies to the checked criteria, not the
  entire topic. Help is unknown for older quizzes and explanations.
- Priority explains its reason: persistent/repeated criterion difficulty,
  due check/review, unfinished cycle. A single attempt is explicitly provisional.
  Old history shows its age; recency is not treated as measured forgetting.

The interface shows one catalog level, stable catalog ordering, search and
pagination (18 cards); secondary history is in the topic view. No free graph or
all-to-all edges are generated. Content is rendered with textContent, never
untrusted HTML. Mobile layout stacks cards and scrolls the criterion matrix.

Validation: `python -m unittest discover -s tests -q` and
`node --check web/learning-map/app.js`. Preview with synthetic data; production
smoke checks must verify owner authentication, unauthorized rejection, catalog
publication, HTTPS, bot menu and unchanged existing proxy routes.
