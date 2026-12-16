-- Role-based source visibility (spec §6.12, FR-VIS-13). A source that names
-- roles is visible only to callers holding one of them; its `groups` are then
-- ignored for access. Empty `roles` keeps the group rule (FR-VIS-06), so this
-- column defaults to empty and changes nothing for existing sources.
ALTER TABLE source_visibility
    ADD COLUMN IF NOT EXISTS roles TEXT[] NOT NULL DEFAULT '{}';