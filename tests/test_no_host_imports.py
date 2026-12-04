"""The app reaches Kiro Crew only through public surfaces.

An app outside Kiro Crew cannot rely on a private gateway name: it moves with the wheel,
and the pinned tree then breaks silently on the first release that moves it. So the
backend reaches the gateway through two public surfaces only, both in
``backend/_host.py``:

* the App Kit context its routes hook is handed (``ctx``), bound once by
  ``routes.register_routes``;
* the backend SDK, ``kiro_crew.apps.backend_sdk``, which ``backend/_host.py`` names by
  its one spelling and looks up by name (``sdk`` / ``require_sdk``).

So: no module has an ``import kiro_crew`` / ``from kiro_crew ...`` statement or an
``import_module("kiro_crew...")`` call outside the resolver; the only ``kiro_crew``
string in code is the SDK package name in the resolver; every name handed to ``sdk(...)``
is one the SDK publishes at or below the level the app requires; and nothing reads the
gateway's dashboard state, its Application, or a private attribute of either.
"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
CODE_DIRS = ("backend",)
_RESOLVER = APP_ROOT / "backend" / "_host.py"
_SDK = "kiro_crew.apps.backend_sdk"
_HOST_NAME = re.compile(r"kiro_crew(\.[A-Za-z_]+)*")


def _files() -> list[Path]:
    return sorted(p for d in CODE_DIRS for p in (APP_ROOT / d).rglob("*.py"))


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _imports(tree: ast.Module) -> list[str]:
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name.split(".")[0] == "kiro_crew"]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.split(".")[0] == "kiro_crew":
                found.append(node.module)
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if name in {"import_module", "__import__"} and node.args:
                arg = node.args[0]
                if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                    found.append(f"<computed import at line {node.lineno}>")
                elif arg.value.split(".")[0] == "kiro_crew":
                    found.append(arg.value)
    return found


def _docstrings(tree: ast.Module) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _code(tree: ast.Module) -> str:
    """The module's code with every docstring dropped (mutates *tree*, parsed per call)."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                node.body = body[1:] or [ast.Pass()]
    return ast.unparse(tree)


def _sdk_names(tree: ast.Module) -> list[str]:
    """Every literal name handed to ``sdk`` / ``require_sdk`` / ``_sandbox`` in *tree*."""
    names: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name not in {"sdk", "require_sdk", "_sandbox"}:
            continue
        if node.args and isinstance(node.args[0], ast.Constant):
            names.append(str(node.args[0].value))
    return names


class TestNoHostImports(unittest.TestCase):
    def test_no_module_imports_kiro_crew(self) -> None:
        files = _files()
        self.assertGreater(len(files), 30, "the scan found too few modules")
        for path in files:
            found = _imports(_tree(path))
            if path == _RESOLVER:
                # The resolver's one call is `importlib.import_module(SDK)`, on a name
                # this scan cannot see through.
                found = [f for f in found if not f.startswith("<computed import")]
            with self.subTest(module=path.relative_to(APP_ROOT).as_posix()):
                self.assertEqual(found, [])

    def test_the_only_host_name_is_the_backend_sdk_in_the_resolver(self) -> None:
        for path in _files():
            tree = _tree(path)
            allowed = _docstrings(tree)
            stray = [
                node.value
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and _HOST_NAME.fullmatch(node.value)
                and id(node) not in allowed
            ]
            expected = [_SDK] if path == _RESOLVER else []
            with self.subTest(module=path.relative_to(APP_ROOT).as_posix()):
                self.assertEqual(stray, expected)

    def test_every_sdk_name_is_published_at_the_level_the_app_requires(self) -> None:
        from kiro_crew.apps import backend_sdk

        from backend import _host

        published = set(backend_sdk.__all__)
        levels = getattr(backend_sdk, "_EXPORT_LEVELS", {})
        seen: set[str] = set()
        for path in _files():
            for name in _sdk_names(_tree(path)):
                seen.add(name)
                with self.subTest(name=name, module=path.relative_to(APP_ROOT).as_posix()):
                    self.assertIn(name, published)
                    self.assertLessEqual(
                        levels.get(name, backend_sdk.BACKEND_SDK_LEVEL), _host.REQUIRED_SDK_LEVEL
                    )
        self.assertEqual(seen, set(_host.SDK_NAMES), "SDK_NAMES must list every name used")

    def test_every_sdk_name_resolves_on_the_pinned_kiro_crew(self) -> None:
        from backend import _host

        for name in _host.SDK_NAMES:
            with self.subTest(name=name):
                self.assertIsNotNone(_host.sdk(name))
        self.assertEqual([m for m in _host.missing() if m.startswith("backend_sdk.")], [])

    def test_the_resolver_has_no_host_import_of_its_own(self) -> None:
        tree = _tree(_RESOLVER)
        names = sorted(
            {
                a.name if isinstance(node, ast.Import) else (node.module or "")
                for node in tree.body
                if isinstance(node, (ast.Import, ast.ImportFrom))
                for a in node.names
            }
        )
        self.assertEqual(
            names,
            [
                "__future__",
                "aiohttp",
                "contextlib",
                "dataclasses",
                "importlib",
                "json",
                "logging",
                "os",
                "pathlib",
                "typing",
            ],
        )

    def test_the_resolver_offers_no_lookup_of_an_arbitrary_module(self) -> None:
        from backend import _host

        for name in ("_attr", "host_name", "HOST_FUNCTIONS", "SURFACES", "module"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(_host, name))

    def test_nothing_reads_the_dashboard_state_or_the_gateways_application(self) -> None:
        private = re.compile(
            r"http_app|\.app\[|\.app\.get\(|DashboardState|\b_slots\b"
            r"|link_slack|notification_bus|notification_rate_limiter|get_slot"
        )
        for path in _files():
            with self.subTest(module=path.relative_to(APP_ROOT).as_posix()):
                self.assertIsNone(private.search(_code(_tree(path))))

    def test_nothing_names_the_builtin_package(self) -> None:
        for path in _files():
            text = path.read_text(encoding="utf-8")
            with self.subTest(module=path.relative_to(APP_ROOT).as_posix()):
                self.assertNotIn("apps.builtins", text)

    def test_the_scan_sees_each_import_form(self) -> None:
        sample = ast.parse(
            "import kiro_crew.sandbox\n"
            "from kiro_crew import security\n"
            "import importlib\n"
            "importlib.import_module('kiro_crew.apps.manager')\n"
            "importlib.import_module(name)\n"
        )
        self.assertEqual(
            _imports(sample),
            [
                "kiro_crew.sandbox",
                "kiro_crew",
                "kiro_crew.apps.manager",
                "<computed import at line 5>",
            ],
        )


if __name__ == "__main__":
    unittest.main()
