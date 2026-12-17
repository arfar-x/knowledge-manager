-- The lines a run records about itself (FR-ADM-23): start, per-document
-- progress, rejections, failure and completion, so the console can show a
-- running run's progress without anyone opening the scheduler's stdout.
-- Append-only, like the run it belongs to.
CREATE TABLE IF NOT EXISTS sync_run_line (
    run_id  BIGINT  NOT NULL REFERENCES sync_run (id) ON DELETE CASCADE,
    seq     INTEGER NOT NULL,
    line    TEXT    NOT NULL,
    PRIMARY KEY (run_id, seq)
);
