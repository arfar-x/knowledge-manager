"""Loading sources.yaml: interpolation, coercion, the review gate.

These are the failures an operator hits at 9am with a half-configured file, so
each one has to say what is wrong and where.
"""

from __future__ import annotations

import pytest

from kb.sources_config import (
    ConfigError,
    GitLabSource,
    NotApproved,
    SourcesConfig,
    interpolate,
    load,
)

MINIMAL = """
approved: true
sources:
  - id: confluence-eng
    kind: confluence
    enabled: true
    spaces: [ENG, PRODUCT]
"""


def write(tmp_path, text: str):
    path = tmp_path / "sources.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_file_can_be_named_by_a_string_as_settings_do(tmp_path):
    # Covers: FR-CFG-01
    # `Settings.sources_file` is a string; the webhook receiver loads it as is,
    # and failed at startup when `load` insisted on a Path.
    path = write(tmp_path, MINIMAL)
    assert load(str(path)).sources == load(path).sources


def test_any_value_can_come_from_the_environment(tmp_path):
    # Covers: FR-CFG-01
    path = write(tmp_path, """
approved: true
sources:
  - id: gitlab
    kind: gitlab
    enabled: true
    base_url: ${GITLAB_BASE_URL}
    projects:
      - path: ${GITLAB_PROJECT:-platform/specs}
""")
    config = load(path, env={"GITLAB_BASE_URL": "https://gitlab.internal"})
    source = config.source("gitlab")
    assert isinstance(source, GitLabSource)
    assert source.base_url == "https://gitlab.internal"
    assert source.projects[0].path == "platform/specs"  # the default was used


def test_a_gitlab_group_is_optional_and_must_not_be_empty(tmp_path):
    # Covers: FR-SRC-08
    path = write(tmp_path, """
approved: true
sources:
  - id: gitlab
    kind: gitlab
    base_url: ${GITLAB_BASE_URL}
    group: datami
""")
    source = load(path, env={"GITLAB_BASE_URL": "https://gitlab.internal"}).source("gitlab")
    assert source.group == "datami"

    without = write(tmp_path, """
approved: true
sources:
  - id: gitlab
    kind: gitlab
    base_url: ${GITLAB_BASE_URL}
""")
    plain = load(without, env={"GITLAB_BASE_URL": "https://gitlab.internal"}).source("gitlab")
    assert plain.group is None, "omitted means no group"

    empty = write(tmp_path, """
approved: true
sources:
  - id: gitlab
    kind: gitlab
    base_url: ${GITLAB_BASE_URL}
    group: ""
""")
    with pytest.raises(ConfigError):
        load(empty, env={"GITLAB_BASE_URL": "https://gitlab.internal"})


def test_an_unset_variable_names_the_file_line_and_variable(tmp_path):
    # Covers: FR-CFG-02
    # An empty string here would produce a source pointed at nowhere that fails
    # much later, somewhere less obvious.
    path = write(tmp_path, """
approved: true
sources:
  - id: gitlab
    kind: gitlab
    base_url: ${GITLAB_BASE_URL}
""")
    with pytest.raises(ConfigError) as excinfo:
        load(path, env={})
    message = str(excinfo.value)
    assert "GITLAB_BASE_URL" in message
    assert "sources.yaml:6" in message, "the line the variable is actually on"


def test_an_empty_variable_is_treated_as_unset(tmp_path):
    # Covers: FR-CFG-02
    path = write(tmp_path, "approved: ${REVIEWED}\n")
    with pytest.raises(ConfigError):
        load(path, env={"REVIEWED": ""})
    assert load(path, env={"REVIEWED": "true"}).approved is True


def test_interpolated_values_become_the_type_the_field_expects(tmp_path):
    # Covers: FR-CFG-03
    path = write(tmp_path, """
approved: true
sources:
  - id: gitlab
    kind: gitlab
    enabled: ${GITLAB_ENABLED:-false}
    base_url: https://gitlab.internal
    mechanisms:
      webhook: { enabled: ${GITLAB_WEBHOOK:-false} }
""")
    source = load(path, env={"GITLAB_ENABLED": "true"}).source("gitlab")
    assert source.enabled is True, "a real boolean, not the string 'true'"
    assert source.mechanisms.webhook.enabled is False


def test_credentials_are_named_not_written(tmp_path):
    # Covers: FR-CFG-04
    source = load(write(tmp_path, """
approved: true
sources:
  - id: gitlab
    kind: gitlab
    base_url: https://gitlab.internal
    token_env: GITLAB_TOKEN
""")).source("gitlab")
    assert source.token_env == "GITLAB_TOKEN"
    assert not hasattr(source, "token"), "the config must have nowhere to put a secret"


def test_syncing_is_on_unless_something_switches_it_off(tmp_path):
    # Covers: FR-CFG-05
    # The gate that protects a freshly discovered space is per source
    # (`enabled: false`); this is the coarse switch on top of it.
    assert load(write(tmp_path, "sources: []\n")).approved is True
    load(write(tmp_path, MINIMAL)).require_approved()  # no raise

    off = load(write(tmp_path, "approved: false\nsources: []\n"))
    with pytest.raises(NotApproved) as excinfo:
        off.require_approved()
    assert "source configuration" in str(excinfo.value)


def test_the_environment_can_switch_syncing_off_without_editing_the_file(tmp_path):
    # Covers: FR-CFG-05
    # The switch you reach for during an incident. It wins over the file,
    # because a kill switch a stale file can overrule is not one.
    path = write(tmp_path, MINIMAL)
    config = load(path, env={"SOURCES_APPROVED": "false"})

    assert config.approved is False
    assert config.approved_from == "environment"
    with pytest.raises(NotApproved) as excinfo:
        config.require_approved()
    assert "SOURCES_APPROVED" in str(excinfo.value), "say where the value came from"


def test_the_environment_can_also_switch_it_back_on(tmp_path):
    path = write(tmp_path, "approved: false\nsources: []\n")
    assert load(path, env={"SOURCES_APPROVED": "true"}).approved is True


def test_where_the_value_came_from_is_always_reported(tmp_path):
    # An override nobody can see is how "why is my file being ignored?" starts.
    assert load(write(tmp_path, "sources: []\n"), env={}).approved_from == "default"
    assert load(write(tmp_path, "approved: true\nsources: []\n"), env={}).approved_from == "file"


def test_a_nonsense_environment_value_is_an_error_not_a_guess(tmp_path):
    with pytest.raises(ConfigError) as excinfo:
        load(write(tmp_path, MINIMAL), env={"SOURCES_APPROVED": "maybe"})
    assert "SOURCES_APPROVED" in str(excinfo.value)


def test_the_old_name_is_a_readable_error_not_a_schema_complaint(tmp_path):
    # A file that was correct last week deserves better than "extra fields not
    # permitted".
    with pytest.raises(ConfigError) as excinfo:
        load(write(tmp_path, "reviewed: true\nsources: []\n"))
    message = str(excinfo.value)
    assert "'reviewed' was renamed to 'approved'" in message
    assert "SOURCES_APPROVED" in message


def test_a_source_is_disabled_unless_it_says_otherwise(tmp_path):
    # Covers: FR-CFG-06
    # Discovery appends candidates; none of them may take effect unseen.
    config = load(write(tmp_path, """
approved: true
sources:
  - id: proposed
    kind: confluence
  - id: chosen
    kind: confluence
    enabled: true
"""))
    assert [s.id for s in config.enabled_sources()] == ["chosen"]


def test_source_mechanisms_override_the_defaults_field_by_field(tmp_path):
    # Covers: FR-CFG-07
    # Overriding one switch must not silently reset the others.
    config = load(write(tmp_path, """
approved: true
defaults:
  mechanisms:
    incremental: { enabled: true, every: 15m }
    full_scrape: { enabled: true, at: "03:00" }
    webhook: { enabled: false }
sources:
  - id: gitlab
    kind: gitlab
    base_url: https://gitlab.internal
    mechanisms:
      webhook: { enabled: true }
      incremental: { every: 5m }
"""))
    mechanisms = config.mechanisms_for(config.source("gitlab"))
    assert mechanisms.webhook.enabled is True
    assert mechanisms.incremental.every == "5m"
    assert mechanisms.incremental.enabled is True, "the default survived the override"
    assert mechanisms.full_scrape.at == "03:00"


def test_gitlab_scopes_default_to_markdown_across_the_whole_repo(tmp_path):
    # No Covers: this is the config shape only. FR-SRC-03 is claimed by the
    # GitLab adapter's own tests, once that adapter exists.
    config = load(write(tmp_path, """
approved: true
sources:
  - id: gitlab
    kind: gitlab
    base_url: https://gitlab.internal
    projects:
      - path: platform/specs
      - path: media-service
        ref: main
        scopes:
          - { dir: docs/ADRs, type: spec, tags: [adr] }
          - dir: docs
            patterns: ["**/*.md", "**/*.mdx"]
            exclude: ["**/CHANGELOG.md"]
"""))
    whole_repo, scoped = config.source("gitlab").projects
    assert whole_repo.scopes[0].dir == "." and whole_repo.scopes[0].patterns == ("**/*.md",)
    assert scoped.ref == "main"
    assert scoped.scopes[0].type == "spec" and scoped.scopes[0].tags == ("adr",)
    assert scoped.scopes[1].exclude == ("**/CHANGELOG.md",)


def test_an_unknown_source_kind_is_rejected_with_the_known_ones_listed(tmp_path):
    with pytest.raises(ConfigError) as excinfo:
        load(write(tmp_path, "approved: true\nsources:\n  - id: x\n    kind: sharepoint\n"))
    assert "kind" in str(excinfo.value)


def test_a_typo_in_a_field_name_is_rejected_rather_than_ignored(tmp_path):
    # Silently ignoring `space:` would mean a source that quietly reads nothing.
    with pytest.raises(ConfigError) as excinfo:
        load(write(tmp_path, "approved: true\nsources:\n  - id: x\n    kind: confluence\n    space: ENG\n"))
    assert "space" in str(excinfo.value)


def test_malformed_yaml_reports_where(tmp_path):
    with pytest.raises(ConfigError) as excinfo:
        load(write(tmp_path, "approved: true\nsources: [\n"))
    assert "sources.yaml" in str(excinfo.value)


def test_a_missing_file_says_how_to_create_it(tmp_path):
    with pytest.raises(ConfigError) as excinfo:
        load(tmp_path / "absent.yaml")
    assert "kb init" in str(excinfo.value)


def test_asking_for_an_unknown_source_lists_the_known_ones(tmp_path):
    config = load(write(tmp_path, MINIMAL))
    with pytest.raises(ConfigError) as excinfo:
        config.source("nope")
    assert "confluence-eng" in str(excinfo.value)


def test_interpolation_is_a_pure_function_of_text_and_env():
    assert interpolate("a ${X} b", {"X": "1"}) == "a 1 b"
    assert interpolate("${X:-fallback}", {}) == "fallback"
    assert interpolate("no variables here", {}) == "no variables here"


def test_an_empty_config_is_valid_and_does_nothing():
    # Approved, but with no sources enabled there is nothing to do -- which is
    # the shape a fresh install is in.
    config = SourcesConfig()
    assert config.approved is True
    assert config.enabled_sources() == ()


def test_a_variable_written_in_a_comment_is_left_alone(tmp_path):
    # Covers: FR-CFG-01
    # The file's own header explains ${VAR}; resolving that would make the
    # documentation break the file it documents.
    path = write(tmp_path, """
# ${VAR} and ${VAR:-default} work anywhere.
approved: true
sources:
  - id: confluence-eng   # ${ALSO_NOT_A_VARIABLE}
    kind: confluence
    enabled: true
""")
    assert load(path, env={}).source("confluence-eng").enabled is True


def test_a_hash_inside_a_quoted_value_does_not_hide_a_variable(tmp_path):
    path = write(tmp_path, """
approved: true
sources:
  - id: jira
    kind: jira
    jql: "project = PAY AND text ~ '#${TICKET}'"
""")
    assert "#42" in load(path, env={"TICKET": "42"}).source("jira").jql


def test_a_source_keeps_no_text_unless_it_says_so(tmp_path):
    # Covers: FR-CNT-01
    config = load(write(tmp_path, """
approved: true
sources:
  - id: confluence-eng
    kind: confluence
  - id: gitlab-adrs
    kind: gitlab
    base_url: https://gitlab.internal
    store_raw_content: true
"""))
    assert config.content_policy_for(config.source("confluence-eng")).store is False
    assert config.content_policy_for(config.source("gitlab-adrs")).store is True


def test_sharing_every_source_from_defaults_is_refused_by_name(tmp_path):
    # Covers: FR-CNT-01
    # Under defaults it would also share every source added later, by people
    # who never saw this line.
    path = write(tmp_path, """
approved: true
defaults:
  store_raw_content: true
sources: []
""")
    with pytest.raises(ConfigError) as excinfo:
        load(path)
    assert "store_raw_content" in str(excinfo.value)
    assert "per source" in str(excinfo.value)


def test_the_text_cap_comes_from_defaults_and_a_source_may_override_it(tmp_path):
    # Covers: FR-CNT-07
    config = load(write(tmp_path, """
approved: true
defaults:
  raw_content_max_bytes: 2097152
sources:
  - id: a
    kind: confluence
    store_raw_content: true
  - id: b
    kind: confluence
    store_raw_content: true
    raw_content_max_bytes: 4096
  - id: c
    kind: confluence
"""))
    assert config.content_policy_for(config.source("a")).max_bytes == 2097152
    assert config.content_policy_for(config.source("b")).max_bytes == 4096
    assert SourcesConfig().defaults.raw_content_max_bytes == 10 * 1024 * 1024


def test_a_text_cap_too_small_to_mean_anything_is_rejected(tmp_path):
    # Covers: FR-CNT-07
    path = write(tmp_path, """
approved: true
sources:
  - id: a
    kind: confluence
    raw_content_max_bytes: 10
""")
    with pytest.raises(ConfigError) as excinfo:
        load(path)
    assert "raw_content_max_bytes" in str(excinfo.value)


# -- parsing from text, leniently, and what a source may be called (§6.11) --------


def test_a_proposed_edit_is_read_by_the_same_rules_as_the_file():
    # Covers: FR-CFG-10
    from kb.sources_config import ConfigError, parse

    good = "sources:\n  - {id: a, kind: jira, jql: 'project = X'}\n"
    assert parse(good).sources[0].id == "a"
    with pytest.raises(ConfigError, match="jql"):
        parse("sources:\n  - {id: a, kind: jira}\n")


def test_a_lenient_read_leaves_a_variable_it_cannot_resolve_as_written():
    # Covers: FR-CFG-10
    # The console holds no source credentials, so it cannot resolve the
    # variables that carry them; it must still be able to read the file.
    from kb.sources_config import ConfigError, parse

    text = "sources:\n  - {id: g, kind: gitlab, base_url: '${GITLAB_BASE_URL}'}\n"
    assert parse(text, env={}, lenient=True).sources[0].base_url == "${GITLAB_BASE_URL}"
    # A default still resolves, and the scheduler's strict reading still refuses.
    assert parse(text.replace("}'", ":-https://gl}'"), env={}, lenient=True).sources[0].base_url == "https://gl"
    with pytest.raises(ConfigError, match="GITLAB_BASE_URL"):
        parse(text, env={})


def test_a_token_setting_must_be_the_name_of_a_variable_not_a_secret():
    # Covers: FR-CFG-04
    from kb.sources_config import ConfigError, parse

    ok = "sources:\n  - {id: g, kind: gitlab, base_url: https://gl, token_env: MY_GITLAB_TOKEN}\n"
    assert parse(ok, env={}).sources[0].token_env == "MY_GITLAB_TOKEN"
    for pasted in ("glpat-abc123XYZ", "ghp_a b", "has space", "1leading"):
        with pytest.raises(ConfigError, match="token_env"):
            parse(ok.replace("MY_GITLAB_TOKEN", f"'{pasted}'"), env={})


@pytest.mark.parametrize("bad", ["form", "has space", "-leading", "a/b"])
def test_a_source_id_is_a_slug_and_never_the_reserved_manual_records_id(bad):
    # Covers: FR-SRC-07
    from kb.sources_config import ConfigError, parse

    with pytest.raises(ConfigError, match="id"):
        parse(f"sources:\n  - {{id: '{bad}', kind: jira, jql: x}}\n", env={})


def test_a_source_carries_its_relation_vocabulary_and_without_one_extracts_nothing():
    # Covers: FR-REL-02
    from kb.sources_config import ConfigError, parse

    text = (
        "sources:\n"
        "  - id: wiki\n"
        "    kind: confluence\n"
        "    graph:\n"
        "      kinds: [depends_on, owned_by, part_of]\n"
        "      entity_types: [project, system, team]\n"
        "  - id: bare\n"
        "    kind: jira\n"
        "    jql: 'project = X'\n"
    )
    config = parse(text, env={})
    wiki, bare = config.sources
    vocab = config.vocabulary_for(wiki)
    assert vocab is not None
    assert vocab.kinds == ("depends_on", "owned_by", "part_of")
    assert vocab.entity_types == ("project", "system", "team")
    # No `graph:` (or no kinds) means no vocabulary: the funnel skips the
    # extractor for that source, but still chunks its documents.
    assert config.vocabulary_for(bare) is None

    # The vocabulary is validated where it is read: names are single tokens,
    # listed once, and the block refuses unknown keys like every other model.
    with pytest.raises(ConfigError):
        parse(
            "sources:\n  - {id: w, kind: confluence, graph: {kinds: ['two words']}}\n",
            env={},
        )
    with pytest.raises(ConfigError):
        parse(
            "sources:\n  - {id: w, kind: confluence, graph: {kinds: [x, x]}}\n",
            env={},
        )
    with pytest.raises(ConfigError):
        parse(
            "sources:\n  - {id: w, kind: confluence, graph: {knds: [x]}}\n",
            env={},
        )


def test_the_code_indexing_flag_is_off_by_default_and_per_source(tmp_path):
    # Covers: FR-CGR-01  (plan P-10: `extract_code` is a per-source switch,
    # off by default, so turning code indexing on is a deliberate act and one
    # source's choice never drags another's sync into running the tool.)
    from kb.sources_config import parse

    path = write(
        tmp_path,
        """
approved: true
sources:
  - id: code-on
    kind: gitlab
    base_url: https://git.example.com
    extract_code: true
    projects:
      - path: org/a
  - id: code-off
    kind: gitlab
    base_url: https://git.example.com
    projects:
      - path: org/b
""",
    )
    config = load(str(path), env={})
    assert config.source("code-on").extract_code is True
    assert config.source("code-off").extract_code is False
    # A non-boolean is refused like every other field, not coerced silently.
    with pytest.raises(ConfigError):
        parse(
            "sources:\n  - {id: w, kind: gitlab, base_url: 'https://x',"
            " extract_code: yes-please}\n",
            env={},
        )
