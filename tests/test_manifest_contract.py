"""What an existing user's copy of the built-in needs from this repository.

Kiro Crew adopts a user's built-in record onto this repository in place, at a
pinned commit, with no consent dialog, so the tree must be something it can take
over unchanged:

- the same name, permissions, platform and ``defaultEnabled`` as the
  built-in (``tests/fixtures/builtin-app.json`` is its manifest at the Kiro Crew
  commit PORTING.md names, at the version Kiro Crew pins, which bumps the wheel
  copy to match). A widened grant would be held back or force the app off, and
  adoption refuses that;
- the same crons (name, schedule, ``enabled``, ``silent``) and notification
  channels; a cron prompt differs only in where it finds its SOP, because the
  skill now ships in this tree;
- hooks that load the way the gateway loads them: from their file path into a
  synthetic package, with the ``providers`` and ``http_routes`` subpackages
  reached relatively;
- nothing that needs a build at install time, and no symlinks or file names a
  Windows checkout cannot hold;
- a committed UI bundle that imports only the seven modules the dashboard
  provides, and from the two SDK modules only names every supported host exports
  (a named import of a missing export fails the whole bundle at load);
- ``minKiroCrewVersion`` set, so a host without the App Kit seams refuses a
  fresh install instead of serving a half-working app;
- no hardcoded model id anywhere: every agent turn runs on the host's default,
  never a literal that fails for an account not entitled to it.
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
BUNDLE = APP_ROOT / "ui" / "dist" / "index.mjs"

HOST_MODULES = {
    "react",
    "react-dom",
    "react/jsx-runtime",
    "lucide-react",
    "@tanstack/react-query",
    "@kirocrew/app-sdk",
    "@kirocrew/app-sdk/ui",
}

# What a host BEFORE App Kit level 1 exports from each SDK module (its
# public/vendor/*.mjs stubs). A named import from these modules must stay in this
# set; a level-1 name is read off a namespace import in ui/src/hostSdk.ts.
LEVEL0_EXPORTS = {
    "@kirocrew/app-sdk": {
        "useAppApi",
        "useAppEvents",
        "useTheme",
        "useAppInfo",
        "useNavigate",
        "useNotify",
        "useNavBadge",
        "useChatLauncher",
        "AppApiProvider",
        "useImeGuard",
        "useLanguageGeneration",
        "activeLocale",
        "fmtNumber",
        "fmtDate",
        "fmtTime",
        "fmtDateTime",
        "fmtRelative",
        "compareText",
        # The chat surfaces the 0.12 vendor stub already re-exports.
        "useChatSession",
        "ChatPanel",
        "ChatEmbed",
        "ChatMessageList",
    },
    "@kirocrew/app-sdk/ui": {
        "Card",
        "CardTitle",
        "Btn",
        "SendBtn",
        "Input",
        "SearchInput",
        "Badge",
        "SourceBadge",
        "StatCard",
        "Skeleton",
        "ContentSkeleton",
        "EmptyState",
        "PageHeader",
        "Toggle",
        "InfoTip",
        "SegmentedControl",
        "MarkdownRenderer",
        "Clickable",
        "Modal",
        "ErrorNotice",
        "SettingsSection",
        "SettingsCard",
        "SettingsInput",
        "SettingsToggle",
        "SettingsSelect",
    },
}

# Directories git ignores here (see .gitignore): never part of a clone.
_UNTRACKED_DIRS = {".git", "node_modules", "__pycache__", ".pytest_cache", ".venv"}
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])$", re.IGNORECASE)
_STATIC_IMPORT = re.compile(
    r"^import\s+(?:(?P<clause>[^'\"]+?)\s+from\s+)?[\"'](?P<spec>[^\"']+)[\"'];?\s*$",
    re.MULTILINE,
)


def _manifest() -> dict:
    return json.loads((APP_ROOT / "app.json").read_text(encoding="utf-8"))


def _builtin() -> dict:
    return json.loads((APP_ROOT / "tests" / "fixtures" / "builtin-app.json").read_text("utf-8"))


def _bundle_imports() -> list[tuple[str, str]]:
    return [(m["spec"], (m["clause"] or "").strip()) for m in _STATIC_IMPORT.finditer(_text())]


def _text() -> str:
    return BUNDLE.read_text(encoding="utf-8")


def _named(clause: str) -> set[str]:
    """The imported names of ``{ a, b as c }``; empty for a namespace import."""
    match = re.search(r"\{([^}]*)\}", clause)
    if not match:
        return set()
    return {part.split(" as ")[0].strip() for part in match.group(1).split(",") if part.strip()}


def _tree() -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(APP_ROOT):
        dirnames[:] = [d for d in dirnames if d not in _UNTRACKED_DIRS]
        files += [Path(dirpath) / name for name in filenames]
        files += [Path(dirpath) / d for d in dirnames if (Path(dirpath) / d).is_symlink()]
    return files


class TestTheBundle(unittest.TestCase):
    def test_the_entry_the_manifest_names_is_committed(self) -> None:
        ui = _manifest()["ui"]
        self.assertEqual(ui["entry"], "dist/index.mjs")
        # ui.entry is relative to ui/.
        self.assertTrue((APP_ROOT / "ui" / ui["entry"]).is_file(), "run `npm run build` in ui/")

    def test_it_imports_only_what_the_host_provides(self) -> None:
        imports = _bundle_imports()
        self.assertTrue(imports, "no import statements found; the scan is broken")
        # Every top-level import statement is one the pattern read in full.
        starts = re.findall(r"^import\b", _text(), re.MULTILINE)
        self.assertEqual(len(starts), len(imports), "an import the scan could not parse")
        self.assertLessEqual({spec for spec, _ in imports}, HOST_MODULES)
        self.assertNotRegex(_text(), r"\bimport\s*\(", "a dynamic import would load a second file")

    def test_named_sdk_imports_exist_on_every_supported_host(self) -> None:
        for spec, clause in _bundle_imports():
            if spec in LEVEL0_EXPORTS:
                with self.subTest(module=spec):
                    self.assertLessEqual(_named(clause), LEVEL0_EXPORTS[spec])

    def test_level_1_names_are_feature_detected(self) -> None:
        text = _text()
        for name in ("Select", "APP_SDK_LEVEL"):
            with self.subTest(name=name):
                self.assertIn(f'"{name}" in ', text)

    def test_no_build_machine_path_is_baked_in(self) -> None:
        self.assertNotRegex(_text(), r"/(?:home|Users|workplace)/|[A-Za-z]:\\\\")


class TestTheManifest(unittest.TestCase):
    def test_declares_the_first_kiro_crew_with_the_seams(self) -> None:
        self.assertRegex(_manifest().get("minKiroCrewVersion", ""), r"^\d+\.\d+\.\d+$")

    def test_what_adoption_compares_is_the_builtins(self) -> None:
        manifest, builtin = _manifest(), _builtin()
        # Not the version: the pin row carries this tree's own, and the wheel copy it
        # replaces is deleted at that pin.
        for key in ("name", "permissions", "dependencies", "defaultEnabled"):
            with self.subTest(field=key):
                self.assertEqual(manifest.get(key), builtin.get(key))
        self.assertEqual(manifest["platform"], builtin["platform"])

    def test_declares_its_ceiling_for_kiro_crews_owner_page(self) -> None:
        """App Kit level 59: the owner edits the ceiling file on this app's page in Kiro Crew.

        The block names the one file ``policy_store`` reads, exactly the two keys that are
        the ceiling, and a rule row with exactly the fields ``rotation.AutonomyRule`` reads,
        with the choices the gate accepts (``models.MODE_ORDER``, ``models.VALID_ACTIONS``); a rule with neither a resource pattern nor a
        label match is dropped, and the help says so where the owner fills them in.
        """
        from backend import models, policy_store

        ceilings = _manifest()["ownerCeilings"]
        self.assertEqual([c["file"] for c in ceilings], [policy_store.POLICY_FILENAME])
        fields = {f["key"]: f for f in ceilings[0]["fields"]}
        self.assertEqual(set(fields), set(policy_store.CEILING_KEYS))
        self.assertEqual({c["value"] for c in fields["mode"]["choices"]}, set(models.MODE_ORDER))
        rules = fields["autonomy_rules"]
        row = {f["key"]: f for f in rules["fields"]}
        self.assertEqual(set(row), {"source", "mode", "resource_glob", "label_match", "actions"})
        self.assertEqual({c["value"] for c in row["mode"]["choices"]}, set(models.MODE_ORDER))
        self.assertEqual({c["value"] for c in row["actions"]["choices"]}, set(models.VALID_ACTIONS))
        needs = "A rule needs a resource pattern or a label match."
        for field_ in (rules, row["resource_glob"], row["label_match"]):
            with self.subTest(field=field_["key"]):
                self.assertIn(needs, field_["help"])

    def test_declares_nothing_adoption_cannot_carry(self) -> None:
        manifest = _manifest()
        self.assertNotIn("mcpServers", manifest)
        self.assertNotIn("overlays", manifest["ui"])
        self.assertNotIn("sessionApproval", manifest)
        self.assertIs(manifest["defaultEnabled"], False)

    def test_the_page_carries_no_glyph_of_its_own(self) -> None:
        """The legacy route and sidebar glyph come from Kiro Crew's pin, not from here."""
        pages = _manifest()["ui"]["pages"]
        self.assertEqual(pages, [{"route": "/apps/ops-mission-control", "label": "Mission Control"}])

    def test_crons_and_channels_are_the_builtins(self) -> None:
        manifest, builtin = _manifest(), _builtin()
        self.assertEqual(manifest["notifications"], builtin["notifications"])
        old = "~/.kiro/crew/skills/ops-mission-control/sops/"
        new = "~/.kiro/crew/skills/ops-mission-control/ops-mission-control/sops/"
        self.assertEqual(len(manifest["crons"]), len(builtin["crons"]))
        for mine, theirs in zip(manifest["crons"], builtin["crons"]):
            with self.subTest(cron=theirs["name"]):
                self.assertEqual(mine["message"], theirs["message"].replace(old, new))
                self.assertEqual(
                    {k: v for k, v in mine.items() if k != "message"},
                    {k: v for k, v in theirs.items() if k != "message"},
                )

    def test_the_skill_ships_in_this_tree(self) -> None:
        self.assertEqual(_manifest()["skills"], ["skills/ops-mission-control"])
        self.assertTrue((APP_ROOT / "skills" / "ops-mission-control" / "SKILL.md").is_file())

    def test_listing_copy_matches_the_bundled_catalogs(self) -> None:
        """One source per string: the l10n block is the catalogs' ``manifest`` subtree,
        and the English fields are the built-in's own."""
        manifest, builtin = _manifest(), _builtin()
        catalogs = {
            p.stem: json.loads(p.read_text(encoding="utf-8"))["apps"]["opsMissionControl"]["manifest"]
            for p in sorted((APP_ROOT / "ui" / "i18n").glob("*.json"))
        }
        english = catalogs.pop("en")
        for key in ("displayName", "description", "highlights", "useCases", "configuration"):
            with self.subTest(field=key):
                self.assertEqual(manifest[key], builtin[key])
        self.assertEqual(manifest["displayName"], english["display_name"])
        self.assertEqual(manifest["description"], english["description"])
        self.assertEqual(manifest["ui"]["pages"][0]["label"], english["page_label"])
        count = len(manifest["highlights"])
        self.assertEqual(manifest["highlights"], [english[f"highlight_{i}"] for i in range(1, count + 1)])
        self.assertEqual(set(manifest["l10n"]), set(catalogs))
        for locale, strings in catalogs.items():
            with self.subTest(locale=locale):
                self.assertEqual(
                    manifest["l10n"][locale],
                    {
                        "displayName": strings["display_name"],
                        "description": strings["description"],
                        "pageLabel": strings["page_label"],
                        "highlights": [strings[f"highlight_{i}"] for i in range(1, count + 1)],
                    },
                )

    def test_art_is_repo_relative_png(self) -> None:
        manifest = _manifest()
        for key in ("iconPath", "heroImage", "heroImageDark"):
            with self.subTest(field=key):
                self.assertRegex(manifest[key], r"^assets/[a-z0-9-]+\.png$")
                self.assertTrue((APP_ROOT / manifest[key]).is_file())
        for shot in manifest["screenshots"]:
            self.assertTrue((APP_ROOT / shot).is_file(), shot)

    def test_hooks_name_callables(self) -> None:
        import importlib

        for hook, target in _manifest()["backend"]["hooks"].items():
            with self.subTest(hook=hook):
                module, _, attr = target.partition(":")
                self.assertTrue(callable(getattr(importlib.import_module(module), attr)))

    def test_declares_no_mcp_server(self) -> None:
        """The built-in declares none, so neither does this copy."""
        self.assertNotIn("mcpServers", _manifest())
        self.assertNotIn("mcpServers", _builtin())

    def test_every_cron_runs_on_one_of_the_apps_own_agents(self) -> None:
        """A cron that names no agent would run on the owner's default agent, which a
        host refuses for an app's job. The agents are the built-in's, by name."""
        manifest = _manifest()
        self.assertEqual(manifest["agents"], _builtin()["agents"])
        declared = {
            json.loads((APP_ROOT / path).read_text(encoding="utf-8"))["name"]
            for path in manifest["agents"]
        }
        self.assertEqual(declared, {"ops-mission-control-heartbeat", "ops-mission-control-dispatch"})
        for cron in manifest["crons"]:
            with self.subTest(cron=cron["name"]):
                self.assertIn(cron.get("agent"), declared)

    def test_the_dispatch_agent_can_only_spawn_itself(self) -> None:
        """An unattended run that reads alert text must not start a child on a
        wider agent, the owner's default included."""
        spec = json.loads((APP_ROOT / "agents/dispatch.json").read_text(encoding="utf-8"))
        self.assertEqual(
            spec["toolsSettings"]["subagent"]["availableAgents"], [spec["name"]]
        )

    def test_hooks_load_the_way_the_gateway_loads_them(self) -> None:
        """Through the gateway's own module loader: a synthetic package, relative imports."""
        from unittest import mock

        from kiro_crew.apps import module_loader
        from kiro_crew.apps.module_loader import load_app_module, unload_app_modules

        name = "ops-mission-control-loadcheck"
        # Unloading also purges any module imported from the app's own files
        # under its real name, which is how this suite imports ``backend``; put
        # those back so the rest of the run keeps one copy of each module.
        ours = {
            key: module
            for key, module in sys.modules.items()
            if key == "backend" or key.startswith("backend.")
        }
        try:
            # The operator's trust decision is not what this checks; loading is.
            with mock.patch.object(module_loader, "app_execution_denied", return_value=None):
                self._load_each_hook(name, load_app_module, unload_app_modules)
        finally:
            sys.modules.update(ours)

    def _load_each_hook(self, name, load_app_module, unload_app_modules) -> None:
        try:
            loaded = {
                hook: load_app_module(name, APP_ROOT, target)
                for hook, target in _manifest()["backend"]["hooks"].items()
            }
            for hook, fn in loaded.items():
                with self.subTest(hook=hook):
                    self.assertTrue(callable(fn))
                    self.assertTrue(fn.__module__.startswith(f"_kirocrew_app_{name}."))
            records = loaded["routes"](_LoadCtx())
            self.assertEqual(
                [(r.method, r.path) for r in records],
                [(m, p) for m, p, _name in loaded["routes"].__globals__["ROUTE_TABLE"]],
            )
            for sub in ("providers.webhook", "http_routes.configuration", "_host"):
                self.assertIn(f"_kirocrew_app_{name}.backend.{sub}", sys.modules)
        finally:
            unload_app_modules(name)

    def test_l10n_is_within_the_host_parser_limits(self) -> None:
        """A locale over a limit is dropped by the host, silently for the reader."""
        l10n = _manifest()["l10n"]
        self.assertLessEqual(len(l10n), 32)
        for locale, entry in l10n.items():
            with self.subTest(locale=locale):
                self.assertRegex(locale, r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")
                self.assertLessEqual(
                    set(entry), {"displayName", "description", "pageLabel", "highlights"}
                )
                self.assertLessEqual(len(entry["displayName"]), 120)
                self.assertLessEqual(len(entry["description"]), 1000)
                self.assertLessEqual(len(entry["pageLabel"]), 60)
                self.assertLessEqual(len(entry["highlights"]), 12)
                self.assertTrue(all(len(h) <= 300 for h in entry["highlights"]))


class _LoadCtx:
    """The least context the routes hook needs: no seams, so it reports itself degraded."""

    name = "ops-mission-control"
    sdk_level = 1

    class health:  # noqa: N801 - an attribute bag standing in for AppHealthStatus
        @staticmethod
        def mark_degraded(_issue: str) -> None:
            return None


# A model id literal in code: the families Kiro Crew's own review gate refuses.
_MODEL_LITERAL = re.compile(r"""["'`](?:claude-|opus|sonnet|haiku|gpt-|fable)[\w.:-]*["'`]""", re.I)


class TestNoHardcodedModel(unittest.TestCase):
    def test_no_model_id_literal_in_the_backend_the_page_or_the_skill(self) -> None:
        roots = [APP_ROOT / "backend", APP_ROOT / "ui" / "src", APP_ROOT / "skills"]
        found = []
        for root in roots:
            for path in sorted(root.rglob("*")):
                if path.suffix in {".py", ".ts", ".tsx", ".md"} and "__pycache__" not in path.parts:
                    for m in _MODEL_LITERAL.finditer(path.read_text(encoding="utf-8")):
                        found.append(f"{path.relative_to(APP_ROOT)}: {m.group(0)}")
        self.assertEqual(found, [])

    def test_no_cron_pins_a_model(self) -> None:
        for cron in _manifest()["crons"]:
            with self.subTest(cron=cron["name"]):
                self.assertNotIn("model", cron)


class TestTheTreeIsAdoptable(unittest.TestCase):
    def test_no_root_build_file(self) -> None:
        for name in (
            "package.json",
            "pyproject.toml",
            "setup.py",
            "requirements.txt",
            ".gitattributes",
        ):
            with self.subTest(name=name):
                self.assertFalse((APP_ROOT / name).exists())

    def test_no_link_and_no_unportable_name(self) -> None:
        seen: dict[str, str] = {}
        for path in _tree():
            rel = path.relative_to(APP_ROOT).as_posix()
            with self.subTest(path=rel):
                self.assertFalse(path.is_symlink(), "a link is refused by adoption")
                self.assertTrue(path.is_file(), "only regular files")
                self.assertNotRegex(rel, r"[\\:]")
                for part in rel.split("/"):
                    self.assertFalse(part.endswith((".", " ")), part)
                    self.assertIsNone(_WINDOWS_RESERVED.match(part.split(".")[0]), part)
                self.assertNotIn(
                    rel.lower(), seen, f"differs only in case from {seen.get(rel.lower())}"
                )
                seen[rel.lower()] = rel

    def test_the_tree_is_within_the_adoption_caps(self) -> None:
        files = _tree()
        self.assertLessEqual(len(files), 5000)
        self.assertLessEqual(sum(p.stat().st_size for p in files), 64 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
