"""The Settings pages have one set of names: the server's messages, and the web app's menu."""

import ast
import re
from pathlib import Path

from src.core.operator_settings import SETTINGS_PAGES

BACKEND = Path(__file__).resolve().parents[1]
WEB_NAMES = BACKEND.parent / "frontend" / "lib" / "settings-view.ts"
# "Settings > F&O stocks", wherever a message or a comment sends somebody to a page.
_PLACE = re.compile(r"Settings\s*>\s*#?\s*([A-Z][A-Za-z&]*(?: [A-Za-z&]+)?)")


def _sources() -> list[Path]:
    return sorted((BACKEND / "src").rglob("*.py")) + sorted((BACKEND / "scripts").glob("*.py"))


def _strings(path: Path) -> list[str]:
    """Every string in a module, adjacent ones already joined, docstrings included."""
    return [
        node.value
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def test_every_settings_page_the_server_names_exists():
    names = set(SETTINGS_PAGES.values())
    unknown = []
    for path in _sources():
        for text in _strings(path):
            for found in _PLACE.findall(text):
                words = found.split()
                if not {" ".join(words[:n]) for n in (1, 2)} & names:
                    unknown.append(f"{path.relative_to(BACKEND)}: Settings > {found}")
    assert not unknown, "These name a Settings page that does not exist:\n" + "\n".join(unknown)


def test_the_web_app_calls_every_page_what_the_server_does():
    web = WEB_NAMES.read_text(encoding="utf-8")
    named = dict(re.findall(r"^\s*'?([a-z-]+)'?: \{ label: '([^']+)'", web, re.MULTILINE))
    assert named == SETTINGS_PAGES
