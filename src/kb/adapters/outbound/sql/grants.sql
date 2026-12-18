-- Who may do what (NFR-DEP-05, FR-ADM-04). Applied by `kb init`, after the
-- schema and after the roles exist; idempotent, so it is safe on every upgrade.
--
-- The point of three roles is that a process can only damage what it is for:
--
--   owner       the scheduler, the CLI and the webhook receiver. Hold the source
--               credentials, so they are the only writers of the catalog.
--   kb_reader   the MCP server. Reads the catalog and appends to the gap log and
--               the refresh queue; nothing else.
--   kb_admin    the admin console (only when one is configured). Reads
--               everything, writes only its own tables; it asks the scheduler
--               for anything that would change the catalog, through a queue.

-- kb_reader ------------------------------------------------------------------
GRANT USAGE ON SCHEMA public TO kb_reader;
GRANT SELECT ON entry, entry_override, entry_search, entry_content,
                source_checkpoint, source_visibility, refresh_queue,
                graph_chunk, graph_edge, graph_extraction TO kb_reader;
-- The code layer (specs/010-cross-repo-facts): the query path reads it --
-- the impact walk and the answer tools run on this role (FR-CGR-07).
GRANT SELECT ON code_map, code_node, code_edge, fact, review_decision TO kb_reader;
GRANT INSERT ON search_miss, refresh_queue TO kb_reader;
GRANT USAGE, SELECT ON SEQUENCE search_miss_id_seq TO kb_reader;
