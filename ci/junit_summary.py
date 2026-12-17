"""Write a JUnit XML result as a Markdown block for the GitHub step summary.

Usage: python ci/junit_summary.py results.xml [more.xml ...]

Runs outside GitHub (no GITHUB_STEP_SUMMARY) it just prints the same block,
so the report can be checked locally. Stdlib only.
"""

import os
import sys
import xml.etree.ElementTree as ET


def summarize(path: str):
    root = ET.parse(path).getroot()
    # pytest writes a single <testsuite>; tolerate a wrapping <testsuites>.
    suites = root.findall("testsuite") or [root]
    tests = fails = errors = skipped = 0
    seconds = 0.0
    failed: list[str] = []
    for suite in suites:
        tests += int(suite.get("tests", 0))
        fails += int(suite.get("failures", 0))
        errors += int(suite.get("errors", 0))
        skipped += int(suite.get("skipped", 0))
        seconds += float(suite.get("time", 0))
        for case in suite.iter("testcase"):
            if case.find("failure") is not None or case.find("error") is not None:
                name = case.get("name", "?")
                cls = case.get("classname", "")
                failed.append(f"{cls}::{name}" if cls else name)
    return tests, fails, errors, skipped, seconds, failed


def block(path: str) -> str:
    tests, fails, errors, skipped, seconds, failed = summarize(path)
    mark = "❌" if fails or errors else "✅"
    lines = [
        f"### {mark} `{os.path.basename(path)}`",
        "",
        f"**{tests - skipped - fails - errors} passed** · {skipped} skipped · "
        f"{fails} failed · {errors} errors · {seconds:.1f}s",
    ]
    if failed:
        lines += ["", *(f"- `{name}`" for name in failed[:50])]
        if len(failed) > 50:
            lines.append(f"- … and {len(failed) - 50} more")
    return "\n".join(lines)


def main() -> None:
    text = "\n\n".join(block(path) for path in sys.argv[1:])
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    else:
        print(text)


if __name__ == "__main__":
    main()
