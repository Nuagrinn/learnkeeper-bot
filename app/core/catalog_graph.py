"""Validated graph adapter for the existing Markdown/JSON catalog readers."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from pathlib import Path

from app.core.catalog import (
    JsonCatalogSource, RootMarkdownCatalogSource, NestedIndexCatalogSource,
    _section_heading, _index_paths, _table_cells, _is_topic_row,
)

SCHEMA_VERSION = 1
MARKER = re.compile(r"<!--\s*lk:block-id=([a-z0-9][a-z0-9_-]{0,47})(?:\s+mode=(study|reference))?\s*-->")


class CatalogError(ValueError):
    pass


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _read(repo: Path, relative: str) -> str:
    path = (repo / relative).resolve()
    if not path.is_relative_to(repo.resolve()) or not path.is_file():
        raise CatalogError(f"Источник каталога недоступен: {relative}")
    return path.read_text(encoding="utf-8-sig")


def _validate_table(text: str, name: str):
    """Fail closed on damaged catalog rows, rather than silently dropping them."""
    width = 0
    count = 0
    for line in text.splitlines():
        cells = _table_cells(line)
        if cells and cells[0].lower() in ("topic id", "#", "id"):
            width = len(cells)
            if width < 4 or cells[-1].lower() not in ("статус", "status"):
                raise CatalogError(f"Повреждён заголовок таблицы: {name}")
            continue
        if not cells:
            width = 0
        if not re.match(r"^\s*\|\s*[A-Za-zА-Яа-я]{1,4}\d{1,3}\s*\|", line):
            if width and cells and not re.fullmatch(r"[:\- ]+", cells[0]):
                raise CatalogError(f"Некорректный ID строки: {name}")
            continue
        if not width or len(cells) != width or not _is_topic_row(cells) or not cells[1].strip() or cells[-1].strip() not in ("Готово", "Планируется", "В процессе", "ready", "planned", "learning"):
            raise CatalogError(f"Повреждённая строка каталога: {name}")
        count += 1
    return count


def load_graph(repo: Path) -> dict:
    root = _read(repo, "ROOT.md")
    root_count = _validate_table(root, "ROOT.md")
    groups, by_heading, current = [], {}, None
    for line in root.splitlines():
        heading = _section_heading(line)
        if heading:
            current = heading
        elif line.lstrip().startswith("## "):
            current = None
        match = MARKER.fullmatch(line.strip())
        if match:
            if not current or current in by_heading:
                raise CatalogError("ID блока должен следовать за уникальным заголовком")
            node = {"id": "block:" + match[1], "title": current, "kind": "block", "parent_id": "",
                    "order_index": len(groups), "learning_mode": match[2] or "study", "source_id": "", "status": "", "paths": []}
            groups.append(node)
            by_heading[current] = node
    if not groups and "<!-- lk:empty-catalog -->" not in root:
        raise CatalogError("В каталоге отсутствуют постоянные ID блоков")
    rows = RootMarkdownCatalogSource(repo).load()
    if len(rows) != root_count:
        raise CatalogError("ROOT.md прочитан не полностью")
    json_rows = []
    if (repo / "topics.json").exists():
        raw = json.loads(_read(repo, "topics.json"))
        items = raw if isinstance(raw, list) else raw.get("topics") if isinstance(raw, dict) else None
        if not isinstance(items, list) or any(not isinstance(x, dict) or not x.get("id") or not x.get("title") for x in items):
            raise CatalogError("Некорректный topics.json")
        json_rows = JsonCatalogSource(repo).load()
    rows += json_rows
    # Validate every linked index before using the shared nested reader.
    expanded, seen_indexes = [], set()
    queue = list(rows)
    while queue:
        parent = queue.pop(0)
        for path in _index_paths(parent.source_paths):
            if path in seen_indexes:
                raise CatalogError(f"Повторный или циклический индекс: {path}")
            seen_indexes.add(path)
            content = _read(repo, path)
            expected = _validate_table(content, path)
            if not re.search(r"\|\s*(?:Topic id|#|ID)\s*\|", content, re.I) and "<!-- lk:empty-index -->" not in content:
                raise CatalogError(f"Не распознана таблица индекса: {path}")
            children = NestedIndexCatalogSource(repo, [parent])._load_index(parent, path)
            if len(children) != expected or not children and "<!-- lk:empty-index -->" not in content:
                raise CatalogError(f"Индекс прочитан не полностью: {path}")
            expanded.extend(children)
            queue.extend(children)
    rows += expanded
    nodes = list(groups)
    by_id = {}
    for row in rows:
        if row.id in by_id:
            # Multiple sources may repeat an identical definition, never merge
            # conflicting definitions by whichever source happened to win.
            old = asdict(by_id[row.id]); new = asdict(row)
            old.pop("source", None); new.pop("source", None)
            if old != new:
                raise CatalogError(f"Конфликт ID: {row.id}")
            continue
        by_id[row.id] = row
        if not row.parent_id and row.section not in by_heading:
            raise CatalogError(f"Блоку «{row.section}» нужен lk:block-id")
        parent_id = "entry:" + row.parent_id if row.parent_id else by_heading[row.section]["id"]
        mode = by_heading.get(row.section, {}).get("learning_mode", "study")
        for path in row.source_paths:
            _read(repo, path)
        if row.status == "ready" and not row.source_paths:
            raise CatalogError(f"У готовой темы нет материала: {row.id}")
        nodes.append({"id": "entry:" + row.id, "source_id": row.id, "title": row.title,
                      "kind": row.kind, "parent_id": parent_id, "order_index": row.order_index or 0,
                      "learning_mode": "reference" if row.kind == "reference" else mode,
                      "status": row.status, "paths": row.source_paths, "material_fingerprint": row.material_fingerprint,
                      "trainable": row.trainable})
    ids = {n["id"] for n in nodes}
    if len(ids) != len(nodes):
        raise CatalogError("Повторяющийся ID блока")
    lookup = {n["id"]: n for n in nodes}
    for node in nodes:
        trail, cursor = set(), node
        while cursor["parent_id"]:
            if cursor["id"] in trail or cursor["parent_id"] not in lookup:
                raise CatalogError("Цикл вложенности или отсутствующий родитель")
            trail.add(cursor["id"])
            cursor = lookup[cursor["parent_id"]]
        if cursor.get("learning_mode") == "reference":
            node["learning_mode"] = "reference"
        node["learning_unit"] = node["kind"] in ("topic", "chapter") and node["learning_mode"] == "study"
    metadata = {"aliases": {}, "lineage": [], "criteria": [], "criterion_bindings": []}
    if (repo / "learning-map.json").exists():
        value = json.loads(_read(repo, "learning-map.json"))
        if not isinstance(value, dict):
            raise CatalogError("Некорректный learning-map.json")
        metadata.update(value)
    _validate_metadata(metadata, lookup)
    graph = {"schema_version": SCHEMA_VERSION, "nodes": nodes, "metadata": metadata}
    graph["revision"] = hashlib.sha256(canonical_json(graph).encode()).hexdigest()
    return graph


def _validate_metadata(meta, nodes):
    aliases = meta.get("aliases")
    if not isinstance(aliases, dict):
        raise CatalogError("aliases должен быть объектом")
    for old, new in aliases.items():
        if not isinstance(new, str) or old == new or "entry:" + old in nodes:
            raise CatalogError("Alias должен заменять отсутствующий старый ID")
        trail = {old}
        while new in aliases:
            if new in trail:
                raise CatalogError("Цикл aliases")
            trail.add(new); new = aliases[new]
        if "entry:" + new not in nodes:
            raise CatalogError("Цель alias отсутствует")
    for row in meta.get("lineage", []):
        if not isinstance(row, dict) or row.get("kind") not in ("split", "merge") or not row.get("from") or not row.get("to"):
            raise CatalogError("Некорректная связь split/merge")
        if any("entry:" + key not in nodes for key in row["to"]):
            raise CatalogError("Цель split/merge отсутствует")
    keys = set()
    for c in meta.get("criteria", []):
        if not isinstance(c, dict) or "entry:" + str(c.get("topic_id")) not in nodes or not c.get("id") or not c.get("text") or not isinstance(c.get("version"), int) or c["version"] < 1:
            raise CatalogError("Некорректный критерий")
        key = (c["topic_id"], c["id"], c["version"])
        if key in keys:
            raise CatalogError("Повтор версии критерия")
        keys.add(key)
    # Personal cycle bindings belong in SQLite, never in the public catalog.
    if meta.get("criterion_bindings"):
        raise CatalogError("Личные привязки критериев нельзя хранить в каталоге")
