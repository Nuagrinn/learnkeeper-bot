CREATE TABLE catalog_revisions (
    id TEXT PRIMARY KEY,
    repo_commit TEXT NOT NULL DEFAULT '',
    manifest_json TEXT NOT NULL,
    diff_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE catalog_node_registry (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL DEFAULT '',
    node_json TEXT NOT NULL,
    active INTEGER NOT NULL,
    first_revision TEXT NOT NULL,
    last_revision TEXT NOT NULL
);
CREATE INDEX idx_catalog_node_source ON catalog_node_registry(source_id);
CREATE TABLE learning_map_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE learning_map_focus (
    owner_id INTEGER PRIMARY KEY,
    node_id TEXT NOT NULL,
    scope_json TEXT NOT NULL,
    catalog_revision TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE catalog_criteria_registry (
    topic_id TEXT NOT NULL,
    criterion_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    definition_json TEXT NOT NULL,
    PRIMARY KEY (topic_id, criterion_id, version)
);
