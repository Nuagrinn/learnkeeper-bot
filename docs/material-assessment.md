# Reading references and assessment sources

Catalog links serve both discovery and reading. A linked Markdown file may opt
out of assessment using frontmatter:

```yaml
---
lk:
  assessment: false
---
```

The default is `true`; only boolean spellings `true` and `false` are supported.
An invalid value raises a configuration error instead of silently including the
file. Other `lk` fields retain their existing meaning.

`RepoService.get_topic_materials` excludes these files before constructing agent
context. This covers quizzes (instant, scheduled and block), open questions,
explanation checks and learning cycles. Quiz generation also filters explicit
`TopicMaterials` inputs before selecting documentation or falling back to code.
A topic without assessment sources cannot start a new quiz. Excluded files do
not appear in new quiz source snapshots or allowed answer references.

The reading flow still uses the full catalog `source_paths` and sends the original
files. Keep references in the catalog; do not remove or reclassify the topic just
to exclude one deep dive. Links inside a review do not recursively load files.
Catalog fingerprints continue to cover all linked content.

Existing questions, answers and active quizzes remain historical artifacts.
When assembling fresh feedback context from an old quiz snapshot, the current
reference exclusion is respected. Previously generated cycle context is not
rewritten; the rule applies when new context is loaded.

For maps, B02 keeps the compact `review.md` as its assessment source and the
complete `internals.md` as an optional reading attachment.
