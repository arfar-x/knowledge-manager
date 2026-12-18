"""The extractor adapter: the tool's graph.json onto this layer's validated
draft (specs/010-cross-repo-facts).

Two halves: the mapping rules proven on hand-built graphs (kind mapping,
evidence from the file and line, blob identity from the archive itself,
concept nodes borrowing evidence from their first referencing edge), and one
end-to-end run through a fake `graphify` binary proving the archive is
materialized, the tool is invoked with the documented flags, and its output
becomes the draft.
"""

from __future__ import annotations

import hashlib
import io
import json
import stat
import tarfile
from pathlib import Path

import pytest

from kb.adapters.outbound.graphify_extractor import (
    GraphifyExtractor,
    _build_draft,
    blob_sha,
)
from kb.application.ports.code_extractor import ExtractionUnavailable

# The well-known git blob hash of empty content.
EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"


def node(id: str, label: str, *, file: str = "a.py", location: str = "L3",
         file_type: str = "code", **extra) -> dict:
    return {
        "id": id, "label": label, "file_type": file_type,
        "source_file": file, "source_location": location, **extra,
    }


def edge(source: str, target: str, relation: str = "calls", *,
         file: str = "a.py", location: str = "L7", confidence: str = "EXTRACTED") -> dict:
    return {
        "source": source, "target": target, "relation": relation,
        "confidence": confidence, "source_file": file, "source_location": location,
    }


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    """A materialized tree with one known file."""
    (tmp_path / "a.py").write_bytes(b"print(1)\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "b.ts").write_bytes(b"export const x = 1;\n")
    return tmp_path


# -- mapping rules ---------------------------------------------------------------


def test_the_blob_hash_is_gits_own(tree):
    assert blob_sha(b"") == EMPTY_BLOB
    content = (tree / "a.py").read_bytes()
    assert blob_sha(content) == hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()


def test_kinds_map_from_the_tools_node_shape(tree):
    graph = {
        "nodes": [
            node("cls", "Repo", _callable=True, _callable_class=True),
            node("fn", "load()", _callable=True),
            node("file-node", "a.py"),  # label == file basename
            node("sym", "some.constant"),
            node("ext", "https://api.example.com", file="", file_type="concept",
                 type="external", external=True),
        ],
        "edges": [edge("fn", "ext", file="a.py")],  # gives the concept a ref
    }
    draft = _build_draft(graph, root=tree, commit="c1")
    kinds = {n.node_key: n.kind for n in draft.nodes}
    assert kinds == {
        "cls": "class", "fn": "function", "file-node": "file",
        "sym": "symbol", "ext": "external",
    }


def test_a_node_carries_its_files_evidence_with_the_line(tree):
    graph = {"nodes": [node("fn", "load()", file="pkg/b.ts", location="L42")], "edges": []}
    evidence = _build_draft(graph, root=tree, commit="c1").nodes[0].evidence
    assert evidence.file == "pkg/b.ts"
    assert evidence.line == 42
    assert evidence.blob == blob_sha((tree / "pkg" / "b.ts").read_bytes())


def test_an_unreadable_line_is_unknown_not_fatal(tree):
    graph = {"nodes": [node("fn", "load()", location="nonsense")], "edges": []}
    assert _build_draft(graph, root=tree, commit="c1").nodes[0].evidence.line is None


def test_a_concept_node_borrows_evidence_from_its_first_referencing_edge(tree):
    graph = {
        "nodes": [node("ext", "Some API", file="", file_type="concept", type="external", external=True)],
        "edges": [edge("fn", "ext", file="pkg/b.ts", location="L9")],
    }
    evidence = _build_draft(graph, root=tree, commit="c1").nodes[0].evidence
    assert evidence.file == "pkg/b.ts"
    assert evidence.line == 9


def test_an_unreferenced_concept_node_is_dropped(tree):
    # No file of its own, no referencing edge: no evidence, no row.
    graph = {
        "nodes": [node("ext", "Some API", file="", file_type="concept", type="external", external=True)],
        "edges": [],
    }
    assert _build_draft(graph, root=tree, commit="c1").nodes == ()


def test_a_file_type_outside_the_kept_set_is_dropped(tree):
    # Rationale nodes and anything else the tool grows never enter (plan P-5).
    graph = {
        "nodes": [
            node("fn", "load()"),
            node("why", "because", file_type="rationale"),
        ],
        "edges": [],
    }
    draft = _build_draft(graph, root=tree, commit="c1")
    assert [n.node_key for n in draft.nodes] == ["fn"]


def test_a_dangling_or_malformed_edge_is_dropped_not_fatal(tree):
    graph = {
        "nodes": [node("a", "a()"), node("b", "b()")],
        "edges": [
            edge("a", "ghost"),           # endpoint not in the graph
            edge("a", "a"),               # self edge
            edge("a", "b", "does not"),   # relation not a single token
            edge("a", "b", confidence="SOMETHING"),  # unknown confidence
            edge("a", "b"),               # the one that holds
        ],
    }
    draft = _build_draft(graph, root=tree, commit="c1")
    assert [(e.from_key, e.to_key) for e in draft.edges] == [("a", "b")]


def test_confidence_maps_onto_the_domain_enum(tree):
    graph = {
        "nodes": [node("a", "a()"), node("b", "b()")],
        "edges": [
            edge("a", "b", confidence="EXTRACTED"),
            edge("b", "a", confidence="INFERRED"),
        ],
    }
    draft = _build_draft(graph, root=tree, commit="c1")
    assert [e.confidence.value for e in draft.edges] == ["extracted", "inferred"]


def test_a_missing_file_hashes_as_the_empty_blob(tree):
    # The tool named a file the tree does not hold: deterministic evidence,
    # honest about what there is.
    graph = {"nodes": [node("fn", "load()", file="gone.py", location="L1")], "edges": []}
    evidence = _build_draft(graph, root=tree, commit="c1").nodes[0].evidence
    assert evidence.blob == EMPTY_BLOB


def test_the_draft_is_keyed_by_the_commit_it_was_handed(tree):
    graph = {"nodes": [node("a", "a()")], "edges": []}
    assert _build_draft(graph, root=tree, commit="deadbeef").commit == "deadbeef"


# -- end to end, through a fake tool ----------------------------------------------


FAKE_GRAPH = {
    "nodes": [
        {"id": "srv::main", "label": "main()", "file_type": "code",
         "source_file": "srv.py", "source_location": "L1", "_callable": True},
        {"id": "srv::api", "label": "api.example.com", "file_type": "concept",
         "type": "external", "external": True, "source_file": "", "source_location": ""},
    ],
    "edges": [
        {"source": "srv::main", "target": "srv::api", "relation": "references",
         "confidence": "EXTRACTED", "source_file": "srv.py", "source_location": "L4"},
    ],
}


def fake_tool(tmp_path: Path, graph: dict, *, fail: bool = False) -> GraphifyExtractor:
    """A stand-in `graphify`: writes the given graph.json where the real one
    writes it, or fails."""
    script = tmp_path / "fake-graphify"
    if fail:
        body = "#!/bin/sh\necho 'boom' >&2\nexit 3\n"
    else:
        payload = json.dumps(graph)
        body = (
            "#!/bin/sh\n"
            'out=""; prev=""\n'
            'for arg in "$@"; do\n'
            '  if [ "$prev" = "--out" ]; then out="$arg"; fi\n'
            '  prev="$arg"\n'
            "done\n"
            'mkdir -p "$out/graphify-out"\n'
            f"printf '%s' '{payload}' > \"$out/graphify-out/graph.json\"\n"
        )
    script.write_text(body)
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return GraphifyExtractor(command=(str(script),), timeout=30)


def make_archive(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content in files.items():
            info = tarfile.TarInfo(f"repo-xyz/{name}")
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def test_an_archive_becomes_a_draft_through_the_real_invocation(tmp_path):
    extractor = fake_tool(tmp_path, FAKE_GRAPH)
    archive = make_archive({"srv.py": b"def main():\n    call('api')\n"})

    draft = extractor.extract(archive, project="org/repo", commit="ca1")

    assert draft.commit == "ca1"
    kinds = {n.node_key: n.kind for n in draft.nodes}
    assert kinds == {"srv::main": "function", "srv::api": "external"}
    # The function's evidence hashes the archive's own bytes.
    main = next(n for n in draft.nodes if n.node_key == "srv::main")
    assert main.evidence.blob == blob_sha(b"def main():\n    call('api')\n")
    # The concept node borrowed the edge's file and line.
    api = next(n for n in draft.nodes if n.node_key == "srv::api")
    assert (api.evidence.file, api.evidence.line) == ("srv.py", 4)


def test_a_missing_tool_is_unavailable_not_a_crash(tmp_path):
    extractor = GraphifyExtractor(command=("kb-no-such-extractor-xyz",))
    with pytest.raises(ExtractionUnavailable):
        extractor.extract(b"", project="org/repo", commit="ca1")


def test_a_failing_tool_surfaces_per_repository(tmp_path):
    extractor = fake_tool(tmp_path, FAKE_GRAPH, fail=True)
    archive = make_archive({"srv.py": b"x"})
    with pytest.raises(RuntimeError, match="boom"):
        extractor.extract(archive, project="org/repo", commit="ca1")