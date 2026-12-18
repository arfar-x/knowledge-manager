-- A run's expected document count when the source could state one up front
-- (FR-ADM-23): a first full pass has no previous completed full run to be
-- measured against, and without this column the console shows its progress
-- with no denominator. Nullable: no total is a valid answer (FR-SRC-09).
ALTER TABLE sync_run ADD COLUMN IF NOT EXISTS docs_total INTEGER;