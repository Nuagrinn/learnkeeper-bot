CREATE TABLE progress_reports (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    scope_key TEXT NOT NULL,
    mode TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    version TEXT NOT NULL,
    input_json TEXT NOT NULL DEFAULT '{}',
    output_json TEXT NOT NULL DEFAULT '{}',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    delivery_status TEXT NOT NULL DEFAULT 'pending',
    delivered_at TEXT
);
CREATE INDEX progress_reports_owner ON progress_reports(owner_id, scope_key, created_at DESC);
CREATE TABLE progress_report_jobs (
    request_key TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    lease_until TEXT NOT NULL,
    report_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX progress_report_jobs_owner ON progress_report_jobs(owner_id, status);

-- Source removal/correction also removes copied personal text and interpretations.
-- Invalidate conservatively; a fresh report reconstructs only surviving evidence.
CREATE TRIGGER progress_explanation_delete AFTER DELETE ON explanation_checks BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_explanation_update AFTER UPDATE OF deleted_at,explanation_text,summary,missing_concepts_json,false_models_json,covered_concepts_json,agent_provider,material_fingerprint ON explanation_checks BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_open_delete AFTER DELETE ON open_questions BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_open_update AFTER UPDATE OF deleted_at,question_text,rubric_json,material_fingerprint,generator_provider ON open_questions BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_attempt_delete AFTER DELETE ON open_question_attempts BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_attempt_update AFTER UPDATE ON open_question_attempts BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_quiz_delete AFTER DELETE ON quiz_sessions BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_quiz_update AFTER UPDATE ON quiz_sessions WHEN OLD.status='finished' BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_question_update AFTER UPDATE ON questions BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_question_delete AFTER DELETE ON questions BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_answer_delete AFTER DELETE ON answers BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_answer_update AFTER UPDATE ON answers BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_cycle_dispute AFTER UPDATE OF reason ON learning_cycles WHEN NEW.reason='disputed' BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
CREATE TRIGGER progress_cycle_recheck AFTER UPDATE OF result_json,help_used,context_json ON learning_cycle_steps WHEN OLD.attempt_id IS NOT NULL BEGIN
    UPDATE progress_reports SET status='invalidated',input_json='{}',output_json='{}',source_hash='';
END;
