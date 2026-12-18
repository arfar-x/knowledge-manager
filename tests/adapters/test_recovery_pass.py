"""The recovery pass: what the extractor's tool drops, the adapter recovers
deterministically from the checkout itself (specs/010-cross-repo-facts, plan
P-2).

Three recoveries, all regex-deterministic over source files:

- route registrations -> `endpoint` nodes, labelled with the path as written
  (matching normalizes both sides -- the domain's rule, proven elsewhere),
- task decorators -> `job` nodes, labelled with the decorated function,
- path-like string literals at call sites -> recorded url references,
  attributed to the node whose file and line contain them.

A concrete segment never matches a parameter one and vice versa -- that
matching rule is the domain's (`normalize_path`), already proven in
`tests/domain/test_code_graph.py`; these tests prove what the pass *finds*.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kb.adapters.outbound.graphify_extractor import blob_sha, recover
from kb.domain.code_graph import (
    CodeMapDraft,
    CodeNodeDraft,
    Evidence,
    UrlRef,
)


def ev(file: str, line: int) -> Evidence:
    return Evidence(file=file, line=line, blob="b" * 40)


def fn(key: str, file: str, line: int) -> CodeNodeDraft:
    return CodeNodeDraft(
        node_key=key, kind="function", label=f"{key}()", evidence=ev(file, line)
    )


def draft(*nodes: CodeNodeDraft) -> CodeMapDraft:
    return CodeMapDraft(commit="c1", nodes=nodes)


def tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp_path


# -- route registrations -> endpoint nodes --------------------------------------


def test_a_flask_route_decorator_becomes_an_endpoint_node(tmp_path):
    # Covers: FR-CGR-04
    root = tree(tmp_path, {"app.py": '@app.route("/v1/things")\ndef list_things():\n    pass\n'})
    result = recover(root, draft())
    endpoints = [n for n in result.nodes if n.kind == "endpoint"]
    assert len(endpoints) == 1
    assert endpoints[0].label == "/v1/things"
    assert endpoints[0].evidence.file == "app.py"
    assert endpoints[0].evidence.line == 1
    assert endpoints[0].evidence.blob == blob_sha((root / "app.py").read_bytes())


def test_a_fastapi_and_an_express_registration_also_become_endpoints(tmp_path):
    root = tree(
        tmp_path,
        {
            "main.py": '@router.get("/v1/{id}/list", response_model=Page)\ndef lst():\n    pass\n',
            "server.js": 'app.post(\'/v1/things\', handler);\n',
        },
    )
    labels = {n.label for n in recover(root, draft()).nodes if n.kind == "endpoint"}
    assert labels == {"/v1/{id}/list", "/v1/things"}


def test_a_laravel_route_becomes_an_endpoint(tmp_path):
    root = tree(
        tmp_path, {"routes/api.php": "Route::get('/v1/things', [Controller::class, 'index']);\n"}
    )
    endpoints = [n for n in recover(root, draft()).nodes if n.kind == "endpoint"]
    assert [n.label for n in endpoints] == ["/v1/things"]


def test_a_path_literal_that_is_not_a_path_is_not_an_endpoint(tmp_path):
    # A query string or a bare word is not a route; the pass stays quiet.
    root = tree(
        tmp_path,
        {"app.py": 'msg = "hello world"\nurl = "not a path"\n'},
    )
    assert [n for n in recover(root, draft()).nodes if n.kind == "endpoint"] == []


# -- task decorators -> job nodes ------------------------------------------------


def test_a_celery_task_decorator_becomes_a_job_node_labelled_with_its_function(tmp_path):
    # Covers: FR-CGR-04 (the job half: what runs on a schedule, found the
    # same deterministic way as a route)
    root = tree(
        tmp_path,
        {"tasks.py": "@shared_task\ndef sync_resource():\n    pull()\n"},
    )
    jobs = [n for n in recover(root, draft()).nodes if n.kind == "job"]
    assert len(jobs) == 1
    assert jobs[0].label == "sync_resource"
    assert jobs[0].evidence.file == "tasks.py"
    assert jobs[0].evidence.line == 1


def test_an_async_function_under_a_decorator_is_found_too(tmp_path):
    root = tree(
        tmp_path,
        {"tasks.py": "@app.task(bind=True)\nasync def run_report():\n    pass\n"},
    )
    jobs = [n for n in recover(root, draft()).nodes if n.kind == "job"]
    assert [n.label for n in jobs] == ["run_report"]


def test_a_decorator_with_no_function_after_it_still_yields_a_job(tmp_path):
    # The decorator line is the evidence; the label falls back to the place.
    root = tree(tmp_path, {"tasks.py": "@shared_task\n# a comment swallowed the def?\n"})
    jobs = [n for n in recover(root, draft()).nodes if n.kind == "job"]
    assert len(jobs) == 1
    assert jobs[0].label  # some usable label, whatever it is


# -- call-site url literals -> url references ------------------------------------


def test_a_path_literal_at_a_call_site_is_recorded_against_its_node(tmp_path):
    # Covers: FR-CGR-04
    # The literal rides the node whose file and line contain it: the nearest
    # preceding definition in the same file.
    root = tree(
        tmp_path,
        {"client.py": 'def fetch_thing():\n    return client.get("/v1/things")\n'},
    )
    nodes = (fn("fetch_thing", "client.py", 1),)
    result = recover(root, draft(*nodes))
    assert len(result.url_refs) == 1
    ref = result.url_refs[0]
    assert ref.value == "/v1/things"
    assert ref.node_key == "fetch_thing"
    assert ref.file == "client.py"
    assert ref.line == 2
    assert ref.blob == blob_sha((root / "client.py").read_bytes())


def test_a_route_declarations_literal_is_not_also_a_call_site(tmp_path):
    # The same literal is an endpoint on the decorator line; only call sites
    # become url references, so matching does not double-count a declaration.
    root = tree(tmp_path, {"app.py": '@app.route("/v1/things")\ndef lst():\n    pass\n'})
    result = recover(root, draft(fn("lst", "app.py", 2)))
    assert result.url_refs == ()


def test_a_literal_in_a_file_with_no_node_to_own_it_is_dropped(tmp_path):
    # A url reference points at a node by construction (the draft's
    # validator); one it cannot attribute is dropped, never invented.
    root = tree(tmp_path, {"config.py": 'ENDPOINT = "/v1/things"\n'})
    result = recover(root, draft())
    assert result.url_refs == ()


def test_a_literal_owned_by_a_file_node_is_attributed_to_it(tmp_path):
    # A call site outside any function still belongs to its file.
    root = tree(
        tmp_path,
        {"script.py": 'TARGET = "/v1/things"\n'},
    )
    file_node = CodeNodeDraft(
        node_key="file:script.py", kind="file", label="script.py",
        evidence=ev("script.py", 1),
    )
    result = recover(root, draft(file_node))
    assert [r.node_key for r in result.url_refs] == ["file:script.py"]


# -- what the pass never touches -------------------------------------------------


def test_vendor_directories_are_never_scanned(tmp_path):
    root = tree(
        tmp_path,
        {
            "node_modules/leftpad/routes.py": '@app.route("/v1/never")\n',
            "app.py": '@app.route("/v1/real")\n',
        },
    )
    labels = {n.label for n in recover(root, draft()).nodes if n.kind == "endpoint"}
    assert labels == {"/v1/real"}


def test_a_recovered_node_never_collides_with_an_existing_one(tmp_path):
    # The draft rejects duplicate keys; the pass skips what is already there
    # instead of building a map that cannot be stored.
    existing = CodeNodeDraft(
        node_key="endpoint:app.py:1", kind="endpoint", label="/v1/other",
        evidence=ev("app.py", 1),
    )
    root = tree(tmp_path, {"app.py": '@app.route("/v1/things")\n'})
    result = recover(root, draft(existing))
    keys = [n.node_key for n in result.nodes]
    assert keys.count("endpoint:app.py:1") == 1
    assert len(result.nodes) == 1  # the existing row stands; no duplicate


def test_an_empty_tree_yields_an_unchanged_draft(tmp_path):
    original = draft(fn("f", "a.py", 1))
    assert recover(tree(tmp_path, {}), original) == original
