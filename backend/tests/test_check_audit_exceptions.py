"""The weekly check that CI's ignored pip-audit advisories are still worth ignoring
(scripts/check_audit_exceptions.py): it reads the IDs from ci.yml itself, and fails when one has a
fixed release or is no longer reported."""

import json

import pytest

from scripts import check_audit_exceptions as check


def _report(*vulns: tuple[str, str, str, list[str], list[str]]) -> dict:
    """(package, version, id, aliases, fix versions) per advisory."""
    deps: dict[tuple[str, str], list[dict]] = {}
    for name, version, vuln_id, aliases, fixes in vulns:
        deps.setdefault((name, version), []).append(
            {"id": vuln_id, "aliases": aliases, "fix_versions": fixes}
        )
    return {
        "dependencies": [
            {"name": name, "version": version, "vulns": found}
            for (name, version), found in deps.items()
        ]
        + [{"name": "tradingos-backend", "skip_reason": "not on PyPI"}]
    }


def test_the_ids_come_from_ci_yml_itself():
    ids = check.ignored_ids(check.CI_FILE.read_text(encoding="utf-8"))
    assert ids == ["PYSEC-2026-4404", "PYSEC-2026-4406", "PYSEC-2026-4403", "PYSEC-2026-4405"]


def test_ids_are_read_in_order_and_once():
    text = "pip-audit --ignore-vuln A-1\n  --ignore-vuln GHSA-x24x-6cph-g679 --ignore-vuln A-1"
    assert check.ignored_ids(text) == ["A-1", "GHSA-x24x-6cph-g679"]
    assert check.ignored_ids("run: pip-audit") == []


def test_each_ignored_id_gets_its_verdict():
    report = _report(
        ("orjson", "3.13.0", "PYSEC-1", ["CVE-1"], []),
        ("orjson", "3.13.0", "PYSEC-2", ["GHSA-2"], ["3.13.1"]),
        ("other", "1.0", "PYSEC-9", [], []),
    )
    reviews = check.review(["PYSEC-1", "GHSA-2", "PYSEC-3"], report)
    assert [(r.vuln_id, r.verdict) for r in reviews] == [
        ("PYSEC-1", "still needed"),
        ("GHSA-2", "fix available"),  # matched through an alias
        ("PYSEC-3", "no longer reported"),
    ]
    assert [r.needs_action for r in reviews] == [False, True, True]
    assert "still no fixed release" in reviews[0].text()
    assert "fixed in 3.13.1" in reviews[1].text() and "requirements.txt" in reviews[1].text()
    assert "Remove `--ignore-vuln PYSEC-3`" in reviews[2].text()


def _run(tmp_path, monkeypatch, report: dict | str, ci_text: str) -> int:
    path = tmp_path / "audit.json"
    path.write_text(report if isinstance(report, str) else json.dumps(report))
    ci = tmp_path / "ci.yml"
    ci.write_text(ci_text)
    monkeypatch.setattr(check, "CI_FILE", ci)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    return check.main([str(path)])


def test_the_run_passes_while_every_exception_still_stands(tmp_path, monkeypatch, capsys):
    report = _report(("orjson", "3.13.0", "PYSEC-1", [], []))
    assert _run(tmp_path, monkeypatch, report, "pip-audit --ignore-vuln PYSEC-1") == 0
    assert "::notice::PYSEC-1 (orjson 3.13.0): still no fixed release" in capsys.readouterr().out
    assert "### pip-audit exceptions" in (tmp_path / "summary.md").read_text()


def test_the_run_fails_and_says_what_to_do_when_a_fix_ships(tmp_path, monkeypatch, capsys):
    report = _report(("orjson", "3.13.0", "PYSEC-1", [], ["3.13.1"]))
    assert _run(tmp_path, monkeypatch, report, "pip-audit --ignore-vuln PYSEC-1") == 1
    assert "::error::PYSEC-1 (orjson 3.13.0): fixed in 3.13.1" in capsys.readouterr().out


def test_an_unreadable_report_fails_rather_than_passing_quietly(tmp_path, monkeypatch, capsys):
    assert _run(tmp_path, monkeypatch, "not json", "pip-audit --ignore-vuln PYSEC-1") == 1
    assert "could not be read" in capsys.readouterr().out


def test_with_nothing_ignored_there_is_nothing_to_do(tmp_path, monkeypatch):
    assert _run(tmp_path, monkeypatch, _report(), "pip-audit") == 0
    assert "ignores no advisory" in (tmp_path / "summary.md").read_text()


def test_the_usage_is_explained(capsys):
    assert check.main([]) == 2
    assert "Usage" in capsys.readouterr().err


@pytest.mark.parametrize("args", [["a", "b"]])
def test_more_than_one_argument_is_refused(args):
    assert check.main(args) == 2
