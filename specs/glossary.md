# Glossary

The canonical names used across every spec in this repository. Where code uses
a different identifier, the **Code names** column says so; the **Avoid**
column lists the synonyms and near-misses that must not be used for the
concept.

| Term | Definition | Code names | Avoid |
|---|---|---|---|
| **Catalog** | The derived, searchable set of entries: what knowledge exists in the organization and where it lives. Rebuildable from sources at any time. | `entry` + `entry_search` tables; `SearchCatalog` | index (for the whole), database |
| **Entry** | One record describing one source document: what it is, what it is about in each language, who owns it, and where it lives. An entry never holds the document's body. | `Entry`, `entry` table | — |
| **Effective entry** | An entry with its override applied — what search returns and `kb_get` serves. | result of `apply_override` | — |
| **Indexed row** | The derived, normalized search row built from the effective entry. Rebuilt, never patched. | `entry_search` table, `_rebuild_search` | search index (as a thing to patch) |
| **Source** | A configured system the catalog reads: wiki spaces, an issue-tracker query, repository scopes, or the built-in manual-records source. | `sources.yaml`, `KnowledgeSource` port, source config models | endpoint, integration |
| **Source document** | One item as its source describes it, before the catalog forms an opinion. The input to reconciliation. | `SourceDocument` | document (ambiguous with kept text) |
| **Fetch hint** | The tool name and arguments a client uses to read the real document: a live per-source tool, or `kb_get` when the catalog keeps the text. | `fetch_hint`, the `fetch` field in results | — |
| **Override** | A human correction applied on top of a generated entry. Stored separately; re-applied after every sync; survives every later sync of its source. | `Override`, `entry_override` table | correction, edit |
| **Reconcile** | Compare one source document against the catalog and update it: the single write funnel every freshness mechanism passes through. | `ReconcileDocument` | sync (that is the whole run), upsert |
| **Stale** | The catalog's summary of an entry may lag the document; the document itself is always read live. A stale entry is returned and flagged, never hidden. | `is_stale`, `stale` flag, `STALE_AFTER_HOURS` | old, outdated |
| **Missing** (soft-deleted) | An entry whose document the source no longer yields. The row is kept and reported, leaves search, loses its stored text; one that returns is revived, not duplicated. | `deleted_at`, `mark_missing`, `is_missing` | deleted, retired, gone |
| **Hidden** | An entry that search must not return because it is missing or excluded. A direct read still returns it, flagged `hidden`. | `is_indexable`, `EntryView.hidden`, `entry_search.indexable` | — |
| **Excluded** | An entry an operator retired through an override. Changes nothing at the source. | `Override.exclude` | hidden (a different state), retired |
| **Invisible** | An entry whose caller lacks visibility of its source. Indistinguishable from nonexistent — the same answer either way. | `source_visibility`, `Caller.can_see`, `get_visible` | restricted (describes the source, not the answer) |
| **Stored text** | One document's text, kept beside its entry only for a source marked `store_raw_content`, at the source version the entry describes. Derived, like the rest of the catalog. | `entry_content` table, `RawContent`, `ContentPage`, `ContentPolicy`, `store_raw_content` | raw content (in prose), body |
| **Gap** | A search that matched nothing — evidence of knowledge nobody has written down. Recorded, most frequent first. | `search_miss` table, `log_miss`, "the gap log" | miss (as a count), zero-results |
| **Checkpoint** | The per-source cursor marking what an incremental run has seen; opaque to the caller, stored after a successful run only. | `source_checkpoint.cursor`, `KnowledgeSource.checkpoint` | cursor (in prose) |
| **Mechanism** | One freshness method — incremental, full scrape, webhook, lazy refresh — switchable globally and per source. The word names both the configuration switch and the label on a run. | `MechanismConfig`, `RunRecord.mechanism` | mode (that is full vs incremental) |
| **Mode** | Whether a run lists everything (`full`) or only what changed (`incremental`). A full run's mechanism label is `full_scrape`. | `Mode`, `SyncRequest.mode`, `RunRecord.mode` | — |
| **Run** | One execution of a mechanism or request, recorded from its start: counters, rejected documents, error, checkpoint, final status (`running`, `success`, `warning`, `error`). | `sync_run` table, `RunRecord`, `RunStatus` | job (in prose) |
| **Trigger** | What started a run: `scheduled`, `manual`, `webhook` or `cli`. | `Trigger` | — |
| **Request** | Operator work queued for the scheduler: sync, purge of stored text, or retirement of a source's entries. States: `queued`, `running`, `done`, `failed`, `cancelled`. | `sync_request` table, `SyncRequest`, `RequestKind` | task, job |
| **Config revision** | One recorded change to the source configuration: what, when, before and after. Append-only history; the file remains the authority. | `kb_source_revision` table, `SourceHistory` port | revision (bare — ambiguous, see next) |
| **Record revision** | A manual record's version number. Moves on every save, summary-only included; becomes the document version and an input to the content hash. | `form_record.revision` | revision (bare) |
| **Manual record** | A short record an operator writes in the admin console for knowledge with no home anywhere else, published through the reserved `form` source. | `form_record` table, `FormRecord`, `FormKnowledgeSource`, `FORM_SOURCE_ID` | form entry, form source (for the record itself) |
| **Caller** | Whoever a front door resolved a request to: a set of group names, a set of role names, and the operator flag. The catalog never authenticates anyone itself. | `Caller`, `resolve_caller` | user (there is no user store) |
| **Operator** | A caller that sees every source regardless of visibility: the CLI, the scheduler, the console, and any verified caller holding the fixed `admin` role. | `Caller.operator`, `Caller.operator_tool()` | admin (ambiguous with `kb_admin`) |
| **Owner** (database) | The connecting `DATABASE_URL` user that owns every table. Used by the scheduler, CLI, webhook, `kb init`; no role by this name is created. | `POSTGRES_USER`, `grants.sql` | admin (that is `kb_admin`) |
| **Derived** | Rebuildable from sources rather than authoritative: the indexed rows and the stored text. The catalog itself is rebuilt from sources at any time. | `_rebuild_search`, `entry_content` | cache, copy |
| **Heartbeat** | The singleton row the scheduler rewrites on every tick: when it last ran, whether syncing is approved and from where, the summarizer's verdict, and which credential variables are set — names and yes/no only. | `scheduler_heartbeat` table, `Heartbeat`, `beat` | status (for this) |
| **Approved** (syncing) | The global switch that lets anything sync at all: the file's `approved:` or the environment's `SOURCES_APPROVED`, the environment winning. Defaults to on; the gate that protects a newly discovered source is that source's own `enabled: false`. | `SourcesConfig.approved`, `approved_from`, `require_approved` | reviewed (the retired name; rejected with guidance) |
| **Enabled** | Whether one source participates at all. Every source starts disabled; discovery proposes candidates disabled. | `_BaseSource.enabled`, `enabled_sources()` | approved (that is global) |
| **Scope** | A GitLab source's directory walk: a directory, file patterns, exclusions, and the entry type and tags everything beneath inherits. | `GitLabScope` | visibility scope, access scope |
| **Audience** | An informational field on an entry (default `all`). The service never enforces it: who may see an entry is decided by its source's groups and roles, never by this field. | `Entry.audience` | groups, roles |
| **Etag** | The source configuration file's fingerprint — a hash of its exact bytes — carried by a console preview and required by the apply that follows a preview. A changed fingerprint refuses the apply. | `FileSnapshot.etag` | fingerprint (in prose), version |
| **Touch** | The store verb for "checked, still there": moves `last_seen_at` and the source version, never `updated_at`. Its counterpart **upsert** rewrites the entry and rebuilds its indexed row. | `EntryStore.touch`, `EntryStore.upsert` | update (ambiguous) |
| **Full pass** | The nightly reconciliation: lists every document a source yields and soft-deletes entries it no longer yields. The only mechanism that may conclude something is gone. | `full_scrape` mechanism, `Mode.FULL` | nightly sync (informal) |
