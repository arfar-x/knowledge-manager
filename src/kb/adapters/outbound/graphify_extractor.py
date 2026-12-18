"""The code extractor: graphify's headless extraction behind the port
(specs/010-cross-repo-facts, plan P-5).

`extract` materializes the archive, runs `graphify extract <dir> --code-only
--no-cluster --out <dir>` -- local AST only, no API key, no clustering -- and
parses the `graph.json` it writes into a validated `CodeMapDraft`. The
tool's output schema stops here: node kinds are mapped to this layer's
vocabulary (class, function, file, symbol, external), every row gets
evidence computed from the archive itself -- the git blob identity of the
file it was read from, at no extra request -- and anything the tool grows
that the draft cannot hold (rationale nodes, dangling edges, malformed
relations) is dropped and counted, never fatal.

The recovery pass that recovers endpoints, jobs and call-site url references
is US2's work on this adapter; the tool alone drops URL literals (spike
finding, plan P-2).
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import ValidationError

from kb.application.ports.code_extractor import ExtractionUnavailable
from kb.domain.code_graph import (
    CodeEdgeDraft,
    CodeMapDraft,
    CodeNodeDraft,
    Confidence,
    Evidence,
    UrlRef,
)

logger = logging.getLogger(__name__)

#: The file types the draft holds. The spike's graph emitted only these two;
#: anything else the tool grows (rationale nodes among them) is dropped
#: defensively rather than stored (plan P-5).
_KEPT_FILE_TYPES = ("code", "concept")

#: graphify's confidence tags, mapped case-insensitively onto the domain's.
_CONFIDENCE = {
    "extracted": Confidence.EXTRACTED,
    "inferred": Confidence.INFERRED,
    "ambiguous": Confidence.AMBIGUOUS,
}


def blob_sha(content: bytes) -> str:
    """Git's blob identity of content -- the same hash git itself computes.
    Computed from the archive's own bytes, so pinning a version costs no
    request (FR-CGR-03)."""
    return hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()


def _line_of(source_location: Any) -> int | None:
    """`L12` -> 12; anything unreadable is an unknown line, which the
    evidence shape allows (FR-CGR-03)."""
    text = str(source_location or "").strip()
    if text.startswith("L"):
        text = text[1:]
    try:
        line = int(text)
    except ValueError:
        return None
    return line if line >= 1 else None


def _kind_of(node: dict[str, Any]) -> str:
    """The tool's node shape onto this layer's vocabulary: concept/external
    nodes are external; a callable that is a class is a class; other
    callables are functions; a node whose label is its own file name is a
    file; the rest are symbols."""
    if node.get("file_type") == "concept" or node.get("external") or node.get("type") == "external":
        return "external"
    if node.get("_callable_class"):
        return "class"
    if node.get("_callable"):
        return "function"
    file = str(node.get("source_file") or "")
    if file and node.get("label") == PurePosixPath(file).name:
        return "file"
    return "symbol"


def _materialize(archive: bytes, dest: Path) -> Path:
    """The archive's tree into `dest`. GitLab wraps a repository archive in
    one top-level directory, so that directory is the repository root when
    there is exactly one thing inside. Zip members are sanitized by the
    stdlib; tar members pass the `data` filter, which refuses absolute
    paths and links escaping the directory -- the archive is untrusted
    input."""
    dest.mkdir(parents=True)
    if archive[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            zf.extractall(dest)
    else:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as tf:
            tf.extractall(dest, filter="data")
    entries = list(dest.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return dest


class GraphifyExtractor:
    """Implements `kb.application.ports.code_extractor.CodeExtractor`."""

    def __init__(
        self,
        *,
        command: tuple[str, ...] = ("graphify",),
        timeout: float = 600.0,
    ) -> None:
        self._command = command
        self._timeout = timeout

    def extract(self, archive: bytes, *, project: str, commit: str) -> CodeMapDraft:
        if shutil.which(self._command[0]) is None:
            raise ExtractionUnavailable(
                f"the extraction tool {self._command[0]!r} is not installed on this host"
            )
        with tempfile.TemporaryDirectory(prefix="kb-code-") as work:
            root = _materialize(archive, Path(work) / "repo")
            out = Path(work) / "out"
            self._run(root, out)
            try:
                graph = json.loads(
                    (out / "graphify-out" / "graph.json").read_text(encoding="utf-8")
                )
            except (OSError, ValueError) as exc:
                raise RuntimeError(
                    f"the extraction produced no readable graph.json: {exc}"
                ) from exc
            # Built while the tree still exists: evidence hashes the files
            # the rows point into (FR-CGR-03), and the recovery pass scans
            # the same tree for what the tool drops (plan P-2).
            return recover(root, _build_draft(graph, root=root, commit=commit))

    def _run(self, root: Path, out: Path) -> None:
        argv = [*self._command, "extract", str(root),
                "--code-only", "--no-cluster", "--out", str(out)]
        try:
            proc = subprocess.run(
                argv, capture_output=True, text=True, timeout=self._timeout
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"the extraction timed out after {self._timeout:.0f}s"
            ) from exc
        except FileNotFoundError as exc:  # vanished between check and run
            raise ExtractionUnavailable(
                f"the extraction tool {self._command[0]!r} is not installed on this host"
            ) from exc
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
            raise RuntimeError(
                "the extraction failed: " + ("; ".join(line.strip() for line in tail) or f"exit {proc.returncode}")
            )


def _build_draft(graph: Any, *, root: Path, commit: str) -> CodeMapDraft:
    """The tool's graph.json into a validated draft. Rows the draft cannot
    hold are dropped and counted -- one malformed edge must not cost a
    repository its whole code layer."""
    if not isinstance(graph, dict):
        raise RuntimeError("the extraction's graph.json is not an object")
    raw_nodes = [
        node for node in graph.get("nodes") or []
        if isinstance(node, dict) and node.get("file_type") in _KEPT_FILE_TYPES
    ]
    raw_edges = [edge for edge in graph.get("edges") or [] if isinstance(edge, dict)]

    # A concept node carries no file of its own: its evidence comes from the
    # first edge that references it. Unreferenced, it has none and is dropped
    # -- a row without evidence cannot be constructed (FR-CGR-03).
    first_ref: dict[str, dict[str, Any]] = {}
    for edge in raw_edges:
        for end in (edge.get("source"), edge.get("target")):
            if end and edge.get("source_file") and end not in first_ref:
                first_ref[str(end)] = edge

    blobs: dict[str, str] = {}

    def evidence_for(file: Any, location: Any) -> Evidence | None:
        file = str(file or "")
        if not file:
            return None
        if file not in blobs:
            path = root / file
            content = path.read_bytes() if path.is_file() else b""
            # A file the tool named but the tree does not hold hashes as the
            # empty blob: deterministic, and honest about what there is.
            blobs[file] = blob_sha(content)
        return Evidence(file=file, line=_line_of(location), blob=blobs[file])

    nodes: list[CodeNodeDraft] = []
    seen: set[str] = set()
    dropped_nodes = 0
    for node in raw_nodes:
        key = str(node.get("id") or "")
        label = str(node.get("label") or "")
        if not key or not label or key in seen:
            dropped_nodes += 1
            continue
        seen.add(key)
        evidence = evidence_for(node.get("source_file"), node.get("source_location"))
        if evidence is None:
            ref = first_ref.get(key)
            if ref is not None:
                evidence = evidence_for(ref.get("source_file"), ref.get("source_location"))
        if evidence is None:
            dropped_nodes += 1
            continue
        nodes.append(
            CodeNodeDraft(node_key=key, kind=_kind_of(node), label=label, evidence=evidence)
        )

    edges: list[CodeEdgeDraft] = []
    dropped_edges = 0
    for edge in raw_edges:
        source, target = str(edge.get("source") or ""), str(edge.get("target") or "")
        if source not in seen or target not in seen:
            dropped_edges += 1
            continue
        confidence = _CONFIDENCE.get(str(edge.get("confidence") or "").lower())
        evidence = evidence_for(edge.get("source_file"), edge.get("source_location"))
        if confidence is None or evidence is None:
            dropped_edges += 1
            continue
        try:
            edges.append(
                CodeEdgeDraft(
                    relation=str(edge.get("relation") or ""),
                    from_key=source,
                    to_key=target,
                    confidence=confidence,
                    evidence=evidence,
                )
            )
        except ValidationError:
            # A relation the draft cannot hold (empty, multi-token, a
            # self-edge): dropped, counted, never fatal.
            dropped_edges += 1
    if dropped_nodes or dropped_edges:
        logger.warning(
            "code extraction dropped %d node(s) and %d edge(s) the draft cannot hold",
            dropped_nodes, dropped_edges,
        )
    return CodeMapDraft(commit=commit, nodes=tuple(nodes), edges=tuple(edges))

# -- the recovery pass (plan P-2) -------------------------------------------------
#
# The tool's graph carries no HTTP semantics: route decorators, task
# decorators and call-site url literals are invisible to it. The adapter,
# which alone sees the checkout, recovers them deterministically -- regex
# over source files, no inference -- so path-based questions match endpoints
# without a model (FR-CGR-04).

#: Source files the pass reads. A framework whose registration syntax is not
#: here is simply not recovered yet: a missed endpoint, never a wrong one.
_SOURCE_SUFFIXES = (".py", ".js", ".jsx", ".ts", ".tsx", ".php")

#: Directories never scanned: dependencies and build output are not the
#: project's own contracts.
_SKIP_DIRS = frozenset({
    "node_modules", "vendor", "dist", "build", "target", "out",
    ".venv", "venv", "__pycache__", ".tox", "site-packages", ".git",
})

#: A route declaration's file is small; a giant "source" file is not one.
_MAX_SOURCE_BYTES = 1 << 20

_ROUTE_PATTERNS = (
    # @app.route("/x"), @router.get('/x'), @bp.post("/x", ...)
    re.compile(
        r"@(?:[\w.]+\.)?(?:route|get|post|put|patch|delete|head|options)"
        r"\(\s*(['\"])([^'\"]+)\1"
    ),
    # app.get("/x", handler), router.post('/x', ...)
    re.compile(
        r"\b(?:app|router)\.(?:get|post|put|patch|delete|all)"
        r"\(\s*(['\"])([^'\"]+)\1"
    ),
    # Route::get('/x', ...), Route::resource('/x', ...)
    re.compile(
        r"\bRoute::(?:get|post|put|patch|delete|any|match|resource)"
        r"\(\s*(['\"])([^'\"]+)\1"
    ),
)

#: Celery's @shared_task / @app.task / @celery.task, APScheduler's
#: @scheduler.scheduled_job, and their periodic siblings.
_JOB_DECORATOR = re.compile(
    r"@(?:[\w.]+\.)?(?:task|shared_task|scheduled_job|periodic_task|cron)\b"
)

#: The function a decorator labels: the next definition line within a few
#: lines of it.
_JOB_NAME = re.compile(
    r"^\s*(?:export\s+)?(?:(?:async\s+)?def|function)\s+(\w+)"
    r"|^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*="
)

#: A path-like string literal: starts with `/`, holds the characters a route
#: or url path is made of. What it *means* is the matcher's business (plan
#: P-2): a literal that matches no endpoint simply produces no edge.
_PATH_LITERAL = re.compile(
    r"(['\"])(/[A-Za-z0-9_\-./${}:%<>?=&~+]+)\1"
)


def _source_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix.lower() not in _SOURCE_SUFFIXES:
                continue
            try:
                if path.stat().st_size > _MAX_SOURCE_BYTES:
                    continue
            except OSError:
                continue
            found.append(path)
    return sorted(found)


def _job_label(lines: list[str], index: int) -> str:
    """The name the decorated function carries, when the lines after the
    decorator give one up; the place itself otherwise."""
    for line in lines[index + 1:index + 13]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("@"):
            continue
        match = _JOB_NAME.match(line)
        if match:
            return next(group for group in match.groups() if group)
    return ""


def recover(root: Path, draft: CodeMapDraft) -> CodeMapDraft:
    """The deterministic recovery pass over the checkout (plan P-2):
    route registrations become `endpoint` nodes, task decorators `job`
    nodes, and path-like literals at call sites become url references --
    each with the file, line and blob identity the draft's rules demand
    (FR-CGR-03, FR-CGR-04). What is already in the draft is never touched;
    a recovered key that collides is skipped, not renamed."""
    if not root.is_dir():
        return draft
    nodes = list(draft.nodes)
    url_refs = list(draft.url_refs)
    taken = {node.node_key for node in nodes}
    # Attribution map: every node the tool placed, by file and line. A call
    # site belongs to the nearest preceding definition in its file -- or to
    # the file itself, or it is dropped (a url reference points at a node by
    # construction).
    placed: dict[str, list[tuple[int, str]]] = {}
    file_nodes: dict[str, str] = {}
    for node in nodes:
        if node.evidence.line is not None:
            placed.setdefault(node.evidence.file, []).append(
                (node.evidence.line, node.node_key)
            )
        if node.kind == "file":
            file_nodes[node.evidence.file] = node.node_key
    for locations in placed.values():
        locations.sort()

    blobs: dict[str, str] = {}

    def owner_for(file: str, line: int) -> str | None:
        best: str | None = None
        for candidate_line, key in placed.get(file, ()):
            if candidate_line <= line:
                best = key  # sorted: the last one that fits is the nearest
            else:
                break
        return best or file_nodes.get(file)

    for path in _source_files(root):
        try:
            content = path.read_bytes()
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        if rel not in blobs:
            blobs[rel] = blob_sha(content)
        blob = blobs[rel]
        lines = content.decode("utf-8", errors="replace").splitlines()
        route_lines: set[int] = set()
        for number, line in enumerate(lines, 1):
            for pattern in _ROUTE_PATTERNS:
                match = pattern.search(line)
                if not match or not match.group(2).startswith("/"):
                    continue
                route_lines.add(number)
                key = f"endpoint:{rel}:{number}"
                if key in taken:
                    continue
                taken.add(key)
                nodes.append(CodeNodeDraft(
                    node_key=key, kind="endpoint", label=match.group(2),
                    evidence=Evidence(file=rel, line=number, blob=blob),
                ))
            if _JOB_DECORATOR.search(line):
                key = f"job:{rel}:{number}"
                if key not in taken:
                    taken.add(key)
                    nodes.append(CodeNodeDraft(
                        node_key=key, kind="job",
                        label=_job_label(lines, number - 1) or f"job {rel}:{number}",
                        evidence=Evidence(file=rel, line=number, blob=blob),
                    ))
        for number, line in enumerate(lines, 1):
            if number in route_lines:
                continue  # a declaration, not a call site
            for match in _PATH_LITERAL.finditer(line):
                owner = owner_for(rel, number)
                if owner is None:
                    continue
                url_refs.append(UrlRef(
                    value=match.group(2), node_key=owner, file=rel,
                    line=number, blob=blob,
                ))
    return CodeMapDraft(
        commit=draft.commit, nodes=tuple(nodes), edges=draft.edges,
        url_refs=tuple(url_refs),
    )
