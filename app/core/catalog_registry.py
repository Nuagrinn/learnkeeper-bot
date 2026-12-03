from __future__ import annotations

import io
import json
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from app.core.catalog import CatalogLoader
from app.core.catalog_graph import canonical_json, SCHEMA_VERSION


class CatalogRegistry:
    def __init__(self, db, repo_path):
        self.db = db
        self.repo_path = Path(repo_path) if repo_path else None

    def refresh(self):
        """Publish an immutable Git revision; leave last-good state on failure."""
        try:
            if not self.repo_path:
                raise ValueError("Каталог не настроен")
            commit = ""
            if (self.repo_path / ".git").exists():
                commit = subprocess.check_output(["git", "-C", str(self.repo_path), "rev-parse", "HEAD"], text=True, timeout=15).strip()
                with self.db.session() as conn:
                    previous = dict(conn.execute("SELECT key,value FROM learning_map_state"))
                if previous.get('repo_commit') == commit and previous.get('parser_version') == str(SCHEMA_VERSION):
                    self._error("")
                    return False
                archive = subprocess.check_output(["git", "-C", str(self.repo_path), "archive", commit], timeout=60)
                with tempfile.TemporaryDirectory(prefix="lk-catalog-") as temp:
                    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                        tar.extractall(temp, filter="data")
                    graph = CatalogLoader(Path(temp)).load_map()
            else:
                graph = CatalogLoader(self.repo_path).load_map()
            return self.publish(graph, commit)
        except Exception as exc:
            self._error(f"Каталог не обновлён: {str(exc)[:240]}")
            return False

    def _error(self, value):
        with self.db.session() as conn:
            conn.execute("INSERT INTO learning_map_state VALUES ('sync_error',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (value,))

    def available_topic_ids(self):
        """None before first publication; otherwise the explicit training scope."""
        with self.db.session() as conn:
            if not conn.execute("SELECT 1 FROM learning_map_state WHERE key='active_revision'").fetchone():
                return None
            nodes = [json.loads(r[0]) for r in conn.execute('SELECT node_json FROM catalog_node_registry WHERE active=1')]
        return {n['source_id'] for n in nodes if n.get('learning_unit') and n.get('trainable') and n.get('status')=='ready'}

    def publish(self, graph, commit=""):
        now = datetime.now(timezone.utc).isoformat()
        revision = graph["revision"]
        with self.db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for c in graph['metadata'].get('criteria',[]):
                key = (c['topic_id'],c['id'],c['version'])
                old_criterion = conn.execute('SELECT definition_json FROM catalog_criteria_registry WHERE topic_id=? AND criterion_id=? AND version=?',key).fetchone()
                definition = canonical_json(c)
                if old_criterion and old_criterion[0]!=definition:
                    raise ValueError('Смысл критерия изменён без новой версии')
                conn.execute('INSERT OR IGNORE INTO catalog_criteria_registry VALUES (?,?,?,?)',(*key,definition))
            old_row = conn.execute("SELECT value FROM learning_map_state WHERE key='active_revision'").fetchone()
            if old_row and old_row[0] == revision:
                conn.execute("INSERT INTO learning_map_state VALUES ('repo_commit',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (commit,))
                conn.execute("DELETE FROM learning_map_state WHERE key='sync_error'")
                conn.execute("INSERT INTO learning_map_state VALUES ('parser_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(SCHEMA_VERSION),))
                return False
            old = {r["id"]: json.loads(r["node_json"]) for r in conn.execute("SELECT * FROM catalog_node_registry WHERE active=1")}
            new = {n["id"]: n for n in graph["nodes"]}
            diff = {"added": sorted(new.keys()-old.keys()), "removed": sorted(old.keys()-new.keys()),
                    "moved": [k for k in new.keys() & old.keys() if new[k]["parent_id"] != old[k]["parent_id"]],
                    "renamed": [k for k in new.keys() & old.keys() if new[k]["title"] != old[k]["title"]],
                    "materials_changed": [k for k in new.keys() & old.keys() if new[k].get('material_fingerprint') != old[k].get('material_fingerprint')],
                    "previous_units": sum(n.get("learning_unit",False) for n in old.values()),
                    "current_units": sum(n.get("learning_unit",False) for n in new.values())}
            conn.execute("INSERT OR IGNORE INTO catalog_revisions VALUES (?,?,?,?,?)", (revision,commit,canonical_json(graph),canonical_json(diff),now))
            conn.execute("UPDATE catalog_node_registry SET active=0")
            for node in graph["nodes"]:
                conn.execute("""INSERT INTO catalog_node_registry VALUES (?,?,?,1,?,?)
                    ON CONFLICT(id) DO UPDATE SET node_json=excluded.node_json,active=1,last_revision=excluded.last_revision""",
                    (node["id"],node["source_id"],canonical_json(node),revision,revision))
            for key, value in (("active_revision",revision),("repo_commit",commit),("sync_error",""),
                               ("parser_version",str(SCHEMA_VERSION)),("published_at",now),("diff",canonical_json(diff))):
                conn.execute("INSERT INTO learning_map_state VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,value))
        return True
