"""Whether the advisories CI's pip-audit step ignores are still worth ignoring.

The `pip-audit` step in .github/workflows/ci.yml passes `--ignore-vuln <ID>` for advisories that
have no fixed release yet (four against orjson 3.13.0 since 2026-12-12; the reasons are beside
them). Nothing there notices when a fix ships, so this does, weekly (the `audit-exceptions` job): it
reads the ignored IDs from ci.yml itself, so that file stays the one list, and compares them with a
`pip-audit -f json` report of the installed backend.

For each ignored ID:
- still reported, no fixed version: fine, the exception stands;
- still reported, a fixed version exists: bump the package, then remove the flag;
- no longer reported at all (withdrawn, or the package moved past it): remove the flag.

Exits 1 when any flag needs that attention, so the scheduled run fails and says why; nothing else
depends on that job, so it never blocks a push or the images.

Usage (from backend/):
    pip-audit -f json -o audit.json || true
    python scripts/check_audit_exceptions.py audit.json
"""

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

CI_FILE = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"
_IGNORE = re.compile(r"--ignore-vuln\s+([A-Za-z0-9._-]+)")

Verdict = Literal["still needed", "fix available", "no longer reported"]


@dataclass(frozen=True, slots=True)
class Review:
    vuln_id: str
    verdict: Verdict
    package: str | None = None
    version: str | None = None
    fixes: tuple[str, ...] = ()

    @property
    def needs_action(self) -> bool:
        return self.verdict != "still needed"

    def text(self) -> str:
        where = f" ({self.package} {self.version})" if self.package else ""
        if self.verdict == "still needed":
            return f"{self.vuln_id}{where}: still no fixed release; the exception stands."
        if self.verdict == "fix available":
            return (
                f"{self.vuln_id}{where}: fixed in {', '.join(self.fixes)}. Bump the pin in "
                f"backend/requirements.txt, then remove `--ignore-vuln {self.vuln_id}` from ci.yml."
            )
        return (
            f"{self.vuln_id}: no longer reported for any installed package. Remove "
            f"`--ignore-vuln {self.vuln_id}` from ci.yml."
        )


def ignored_ids(ci_text: str) -> list[str]:
    """The `--ignore-vuln` IDs in ci.yml, in order, each once."""
    return list(dict.fromkeys(_IGNORE.findall(ci_text)))


def review(ignored: list[str], report: dict[str, Any]) -> list[Review]:
    """One verdict per ignored ID, against a `pip-audit -f json` report. An ID matches an
    advisory's own ID or any of its aliases (a CVE or GHSA for the same finding)."""
    found: dict[str, Review] = {}
    for dep in report.get("dependencies", []):
        for vuln in dep.get("vulns", []):
            names = {vuln.get("id"), *(vuln.get("aliases") or [])}
            fixes = tuple(str(v) for v in vuln.get("fix_versions") or [])
            for vuln_id in ignored:
                if vuln_id in names:
                    found[vuln_id] = Review(
                        vuln_id,
                        "fix available" if fixes else "still needed",
                        dep.get("name"),
                        dep.get("version"),
                        fixes,
                    )
    return [found.get(v, Review(v, "no longer reported")) for v in ignored]


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(
            "Usage: python scripts/check_audit_exceptions.py <pip-audit report.json>",
            file=sys.stderr,
        )
        return 2
    try:
        report = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # pip-audit could not run (no network, a crash): that is not "nothing to report".
        print(f"::error::The pip-audit report could not be read: {exc}")
        return 1
    ignored = ignored_ids(CI_FILE.read_text(encoding="utf-8"))
    reviews = review(ignored, report)
    lines = [f"- {r.text()}" for r in reviews] or ["- ci.yml ignores no advisory."]
    for r in reviews:
        print(f"::{'error' if r.needs_action else 'notice'}::{r.text()}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write("### pip-audit exceptions\n\n" + "\n".join(lines) + "\n")
    return 1 if any(r.needs_action for r in reviews) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
