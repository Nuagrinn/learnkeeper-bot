CREATE TABLE IF NOT EXISTS learning_cycles (
    id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL,
    source_id TEXT NOT NULL,
    creation_key TEXT NOT NULL UNIQUE,
    topic_id TEXT NOT NULL,
    topic_title TEXT NOT NULL,
    source_json TEXT NOT NULL,
    plan_json TEXT NOT NULL DEFAULT '{}',
    material_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','paused','verified','closed')),
    phase TEXT NOT NULL DEFAULT 'prepare' CHECK(phase IN ('prepare','diagnose','practice','wait_verify','verify')),
    reason TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    failures INTEGER NOT NULL DEFAULT 0,
    eligible_at TEXT,
    due_at TEXT,
    verified_at TEXT,
    verified_attempt_id TEXT REFERENCES open_question_attempts(id),
    last_notified_date TEXT,
    notification_message_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_learning_cycles_due ON learning_cycles(status,due_at);
CREATE INDEX IF NOT EXISTS idx_learning_cycles_source ON learning_cycles(source_type,source_id);
CREATE TABLE IF NOT EXISTS learning_cycle_steps (
    id TEXT PRIMARY KEY,
    cycle_id TEXT NOT NULL REFERENCES learning_cycles(id),
    cycle_revision INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('plan','diagnose','practice','verify')),
    status TEXT NOT NULL CHECK(status IN ('pending','generating','awaiting_answer','checking','checked','void')),
    question_id TEXT UNIQUE REFERENCES open_questions(id),
    attempt_id TEXT UNIQUE REFERENCES open_question_attempts(id),
    context_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    draft_text TEXT NOT NULL DEFAULT '',
    draft_source TEXT NOT NULL DEFAULT 'text',
    draft_revision INTEGER NOT NULL DEFAULT 0,
    help_used INTEGER NOT NULL DEFAULT 0,
    operation_token TEXT,
    lease_until TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_learning_cycle_open_step
ON learning_cycle_steps(cycle_id) WHERE status IN ('pending','generating','awaiting_answer','checking');
CREATE INDEX IF NOT EXISTS idx_learning_cycle_steps_history ON learning_cycle_steps(cycle_id,created_at);
CREATE TABLE IF NOT EXISTS learning_cycle_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id TEXT NOT NULL REFERENCES learning_cycles(id),
    step_id TEXT REFERENCES learning_cycle_steps(id),
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
