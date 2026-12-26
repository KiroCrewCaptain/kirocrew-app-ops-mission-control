# Porting notes: built-in → external app

This repository was ported from Kiro Crew's built-in Ops Mission Control at
KiroCrew `main` `55439d8770`:

- the backend, `src/kiro_crew/apps/builtins/ops_mission_control/` (`app.json`,
  every module under `backend/`, and the 38 test modules and two helpers under
  its `tests/`);
- the skill and its six SOPs, `src/kiro_crew/builtin_skills/ops-mission-control/`;
- the dashboard page, `website/src/apps/ops-mission-control/` (`api.ts`,
  `OpsMissionControlPage.tsx`, `SignalsPanel.tsx`, `HandoverPanel.tsx`,
  `SettingsPanel.tsx`, `IncidentChat.tsx` and their five co-located tests), the
  four page tests under `website/src/test/` (`opsMissionControl.test.ts`,
  `OpsMissionControlPageCoverage.test.tsx`,
  `OpsMissionControlSettings.coverage.test.tsx`, `OpsSignalsPanelCoverage.test.tsx`)
  and the browser spec `website/playwright/ops-mission-control.spec.ts`;
- the `apps.opsMissionControl.*` strings of `website/src/i18n/locales/*.json`
  (all 12 dashboard locales);
- the store art, `website/public/app-assets/ops-mission-control/`;
- the app's own core tests, `test/test_omc_ledger_sync_coverage.py` and
  `test/test_ops_mission_control_sop_facts.py`;
- the module spec, `docs/system-specs/modules/ops-mission-control.md`, now
  `docs/spec.md` (as on KiroCrew `main` `2e2503671f`, unchanged: it records the
  built-in's design, and the paths it names are the built-in's).

The wheel copy's changes since, up to KiroCrew `main` `2e2503671f`, are ported (see
[Synced with the wheel copy](#synced-with-the-wheel-copy)), and the pinned test
dependency is that commit. Paths with a line number below refer to `55439d8770`. A **gap** is something
the built-in gets from Kiro Crew that an external app has no public way to get
yet; closing one is a Kiro Crew change (a generic, app-agnostic App Kit seam),
never a change here, and no Kiro Crew API was invented for this port.

## What carried over unchanged

- `app.json` `name` (`ops-mission-control`), `version` (`0.1.0` at the port, `0.1.1`
  at this copy's first release, `0.1.2` since the sync up to KiroCrew `main` `2e2503671f`;
  the adoption pin bumps the wheel copy to match), `author`,
  `permissions` (the app API, `/api/chat*`, `/api/approvals*`, the `slots` and
  `notification` events, `network`, `storage`, `cron`, and the six MCP tools),
  `notifications` (the three channels), `dependencies`, `platform`,
  `defaultEnabled: false`, and every display field. `tests/test_manifest_contract.py`
  compares them with the built-in's manifest (`tests/fixtures/builtin-app.json`),
  because adoption refuses a manifest that widens a grant or forces the app off.
- The four crons: names, schedules, `enabled`, `silent` and
  `persistent_session` are the built-in's. Each prompt differs only in where it
  finds its SOP (below).
- The whole domain: the incident store and its legal transitions, the knowledge
  ledger and its git sync, the vector projection of the ledger, rotation and the
  tier map, the autonomy gate and the propose/decide loop, the eight provider
  adapters and the companion registry, the Slack and local-notification sinks,
  the handover digest. Every module is the built-in's file with its imports
  changed and the few call sites below.
- Every route's method, path, validation, status codes and response shape. The
  registry serves the paths under `/api/apps/ops-mission-control`, the
  built-in's URLs, so the SOPs, the crons and the core MCP tool reach the same
  routes.
- Where data lives: incidents, the ledger, the vector-index cursor and the
  non-secret config under `<data home>/apps/ops-mission-control/data/` (the
  built-in's `app_data_dir`, and the directory adoption keeps); the autonomy
  ceiling in `<data home>/ops_mission_control_policy.json`, at the same name, so
  Kiro Crew's existing masks still cover it. The provider secrets moved (gap 1).
- The skill and SOPs, byte for byte except the SOP path in each cron prompt.
- The page's markup, class strings and behaviour (`ui/src/`), and its strings in
  all 12 dashboard locales.

## What changed, and why

| Built-in | Here | Why |
|---|---|---|
| `"backend": {"routes": "backend.routes:register_routes"}` (`app.json:121-123`) | `"backend": {"hooks": {"routes": "backend.routes:register_routes"}}` | Top-level `backend.routes` is read only by the built-in boot loop (`BUILTIN_NAMES`). An installed app's routes go through the gateway's `RouteRegistry`. |
| `register_routes(app)` adding 25 absolute routes to `app.router` (`backend/routes.py:399-436`) | `register_routes(ctx) -> list[Route]` over `routes.ROUTE_TABLE`, handlers `(request, ctx)` | The `hooks.routes` contract. `Route` is the app's own frozen dataclass (`backend/_host.py`), accepted structurally from App Kit level 1. Each record calls `routes.<handler>` looked up by name per call, so a patch on `routes` still reaches the served route. The warm-up of the provider registry stays in `register_routes`. |
| `_require_enabled` on every route (`backend/routes.py:173-188`, private `apps.manager.is_app_enabled`) | Removed | The registry serves an app's records only while it is enabled, so a disabled app answers 404. The `app_disabled` 403 is gone. |
| GET routes answered HEAD too (aiohttp's `add_get`) | GET only | The registry dispatches the method a record names. Nothing sends HEAD. |
| `require_owner_dashboard_request(request, "ops_mission_control.<op>")` (`http_routes/configuration.py:38`, `:126`, `:289`, `:729`, `:800`) | `ctx.require_owner(request, "<op>")` (`_host.require_owner`) | The level-1 owner gate. The host prefixes the app's own name, so a denial is audited as `ops-mission-control.put_secret` (was `ops_mission_control.put_secret`). A gateway without the seam refuses every dashboard caller of the four owner-only writes, the owner included. From level 115 the token writes, and a change of the settings `http_routes/configuration.py` lists, ask with `host_only=True`: the owner of the machine alone. |
| `sel().log_api_access(caller=..., operation=..., ...)` (14 call sites: `secrets.py:49`, `dispatch.py:64`, `rotation.py:47`, `ledger_sync.py:61`, `ledger_index.py:48`, `companion.py:67`, `routes.py:158`) | `ctx.audit.record(operation, outcome, resources=, error=)` through the same call shape (`_host.sel`) | The level-0 audit seam. Rows now read caller `app:ops-mission-control` and operation `ops-mission-control.<verb>`; the built-in wrote `core:ops-mission-control` / `ops-mission-control` and a bare verb. No audit seam is a logged warning. |
| `platform.context.redact_via_context` (`routes.py:157`, `store.py:128`, `slack_out.py:76`, `notify_out.py:229`, `registry.py:420`, `dispatch.py:999`, `providers/github_issues.py:41`) | `ctx.scrub.outbound(text).text` (`_host.redact_via_context`), still followed by the app's own `redact_tokens` | The level-0 scrub seam: the baseline credential and URL passes, then the same active-policy pass the built-in called. It removes at least what the built-in removed. No scrubber, or one that returns no text: every non-empty string becomes `[REDACTED]`. A host whose companion failed to compose still raises, so nothing is published. |
| `embeddings.make_sync_embed_fn()` bound as the vector store's `embed_fn` (`dispatch.py:238-253`) | `ctx.embed.embed_sync` (`_host.embedder`), filling this app's own ledger index | The level-1 embed seam, the same shared embedder the host's memory uses (ruling D6: the index is the app's, not Crew's memory). No seam: rows stay keyword-only and recall falls back to fingerprints and keywords, the built-in's documented fallback. |
| `apps.manager.app_data_dir(APP_NAME)` (`store.py:61`, `ledger.py:46`, `ledger_index.py:46`, `providers/__init__.py:22`) | `ctx.data_dir` (`_host.app_data_dir`), created owner-only | The same directory (`<data home>/apps/<name>/data`). Without a bound context: refused. |
| `apps.manager.get_app_manifest(APP_NAME)` for the notification channels (`notify_out.py:77`, `:156`) | This copy's own `app.json` (`_host.own_manifest`) | The installed tree is the manifest the gateway parsed. An omitted `defaultPriority` reads as the parser's own default, `"default"` (`tests/test_notify_out.py` checks against the host parser). |
| Notification deep link `/ops-mission-control` (`notify_out.py:101`) | `/apps/ops-mission-control` | The installed page's AppHost route. The built-in route exists only for the compiled page (or, after adoption, as the pin's legacy nav alias). |
| `imessage.plaintext._grapheme_boundary` (private, `notify_out.py:78`) | `backend/_text.py`, the same function | Pure: it only picks where a clip may cut. |
| SOPs under `builtin_skills/` and cron prompts naming `~/.kiro/crew/skills/ops-mission-control/sops/` (`app.json:90-114`) | `skills/ops-mission-control/` in this tree, `"skills": ["skills/ops-mission-control"]`, prompts naming `~/.kiro/crew/skills/ops-mission-control/ops-mission-control/sops/` | An installed app's skill is linked on enable under the app's namespace, `skills/<app>/<skill>`; the flat `skills/<skill>` link is skipped because the skill has the app's own name. `tests/test_config_routes.py::TestSkillDelivery` resolves every prompt's path. |
| Absolute self-imports `kiro_crew.apps.builtins.ops_mission_control.backend.*` | Relative imports | Hook files load into a synthetic package named after the app; `tests/test_manifest_contract.py` loads the hook through the gateway's own module loader. |
| Logger `kiro_crew.apps.builtins.ops_mission_control.backend.routes` for the HTTP surface (`http_routes/_shared.py:24`) | `<package>.routes` | The module's own package. An operator filter on the old name needs the new one. |
| `iconUrl` / `heroImage*` as `/app-assets/...` SVGs, `screenshots` an `/app-assets` PNG (`app.json:134-140`) | `iconPath` / `heroImage` / `heroImageDark` / `screenshots` as repo-relative PNGs under `assets/` | A registry app's art is repo-relative, and the catalog refuses SVG for a non-builtin source. The PNGs were rendered from the built-in SVGs (kept beside them): the icon at 512×512 on an opaque tile with `--ico-a` / `--ico-b` resolved to fixed colours, the heroes at 1200×675. |
| `ui.pages` `[{"route": "/ops-mission-control", "label": "Mission Control", "icon": "Radio"}]`, page compiled into the dashboard (`app.json:125-131`, `website/src/apps/builtinRegistry.ts:71`) | `ui.entry: "dist/index.mjs"` (committed ESM bundle built from `ui/src/`), `ui.pages` `[{"route": "/apps/ops-mission-control", "label": "Mission Control"}]` | An installed app ships its page as a bundle AppHost loads. The legacy route and glyph of an adopted record come from Kiro Crew's adoption pin, never from this manifest. |
| App Store copy keys in the dashboard catalogs (`website/src/components/appstore/appManifest.ts:304-318`) | `l10n` block in `app.json` for the 11 non-English locales | The listing copy travels with the app. It is the `apps.opsMissionControl.manifest` subtree of `ui/i18n/<locale>.json`, kept equal by a test. |
| No `license`, no `minKiroCrewVersion` | `"license": "Apache-2.0"`, `"minKiroCrewVersion": "0.16.0"` | The repository's licence. The floor is the first Kiro Crew release at App Kit level 59, the level Kiro Crew's adoption pin of this tree names (`ownerCeilings`, kirodotdev/KiroCrew#47902; `ctx.slack.link_thread` is 58 and `ctx.data_home` 26). No shipped release reaches it: the 0.15.0 release branch is at 56, so the store would otherwise offer a 0.13 to 0.15 host a release whose ceiling page, thread link and pin it cannot serve. Kiro Crew compares only the numeric release (`apps/version.py`, `parse_version`): `0.16.0.<n>` and `0.16.0rc<n>` insider builds and `0.16.0-nightly.<stamp>` count as 0.16.0, so a build cut before level 59 reached `main` is offered this release too; its Settings names the ceiling file instead of linking to Kiro Crew's page. The floor is not later than the first release without the built-in copy, so no host that drops the copy is refused the app. Until 0.2.5 the floor was 0.13.0, the first line with App Kit level 1. |
| The core MCP tool `ops_mission_control_api` (`mcp_tools/apps.py:117-146`, `:660-707`), its allowlist and query rule (`validation_parts/app_schemas.py:38-90`) and its channel deny of `POST /rotation/arm` (`channel.py:126-145`, enforced in `mcp_core_parts/governance.py`) | `app.json` `agentTools` declares the same tool (name, title, description, argument names, enums, `maxLength` 512 and 32,768, `maxResultChars` 60,000), and `POST /agent-tools` (`backend/http_routes/agent_tool.py`) serves it: the allowlist, the query rule, GET-only query and POST-only body, the JSON-object body walked through the host's hidden-character sanitizer then the redaction pass (`routes._scrub_inbound`), the hold of `POST /rotation/arm` for a caller whose forwarded `X-Session-Key` is a `channel:` key (403 `channel_agent_refused`, audited), then the route's own served handler over an `AgentCall` view of the request | App Kit seam level 2 (KiroCrew #32660). On a Kiro Crew that still ships the core tool, the core keeps the name and serves every call (a declared name a core tool has is never the app's), so nothing changes for an agent; on one whose wheel copy serves it on the same seam, the declared tool is every agent's. `tests/test_agent_tool_route.py` pins parity with whichever the host ships and drives a validated call through the host's own `/api/app-tools/call` handler and `RouteRegistry`. See gap 2 for what Kiro Crew still has to change |
| Provider tokens in `<data home>/ops_mission_control_secrets.json`, published through the host's auth-store staging (`secrets.py:47-48`) | `<data dir>/secrets/secrets.json`, declared `"credentialMasks": ["secrets/"]`, written beside itself inside the masked directory; the built-in's file carried over once and removed on the first change | The owner ruling on kirodotdev/KiroCrew#26967 (2026-11-13, item 2) moves the store into the app's own data directory under `credentialMasks`, so no core row has to name it once the built-in is gone (gap 1); ruling D11 gives the app no staged publish onto a data-home leaf, so the old file is removed rather than rewritten |
| A refused host function surfaced as aiohttp's 500 | `503 {"code": "host_unsupported"}` from the record adapter | A route that reaches a missing host function is refused by its stand-in before any write; the page and the agent can tell that from a crash. |

## Every host surface is public (0.2.0)

Nothing in `backend/` but `_host.py` names `kiro_crew`, and `_host.py` names one host
module, the public backend SDK `kiro_crew.apps.backend_sdk`, looked up by name. Every
other host reach is a member of the App Kit context the routes hook is handed. An SDK
older than App Kit level 27, or a context without a seam, counts as providing none of
it, and every stand-in refuses. `tests/test_no_host_imports.py` pins all of this, each
SDK name with the level that published it, and that nothing reads the gateway's
dashboard state or Application; `tests/test_host_stand_ins.py` takes each one away.

| 0.1.2 (private, looked up by name) | 0.2.0 (public) |
|---|---|
| `platform_compat.acquire_lock`, `release_lock`, `open_create_or_existing` (five lock classes) | `backend_sdk.open_lock_file` (22) and `backend_sdk.file_lock` (7), in `_host.locked` |
| `platform_compat.chmod_safe` (the incidents directory) | a POSIX `os.chmod` in `store.py`; nothing to ask the host |
| `platform_compat.kill_and_reap`, `sandbox.create_subprocess_limited`, `sandboxed_spawn_argv`, `sandboxed_spawn_argv_async`, `run_limited`, `SandboxUnavailableError` | `backend_sdk.run_sandboxed_async` / `run_sandboxed` at the `standard` tier, which reap the child's tree past the timeout, and `backend_sdk.SandboxUnavailableError` (7) |
| `atomic_write.atomic_write`, `owner_only_files.ensure_directory`, `owner_only_opener_for` | `backend_sdk.atomic_write`, `ensure_owner_only_dir` (7), `owner_only_opener_for` (22) |
| `config.loader.config_dir`, `apps.manager.app_data_dir` | `ctx.data_home` (26) and `ctx.data_dir`; no fallback before a context is bound |
| `hidden_leaf_staging.publish_through_auth_store_staging` | none: ruling D11 (below). The ceiling is read, never written; the data-home secret backup is removed on the first change instead of rewritten |
| `security.iter_credential_matches` | `backend_sdk.iter_credential_matches` (17) |
| `validation.sanitize_json_values` | `backend_sdk.sanitize_json_values` (22) |
| `webhook_sources.source_refusal` | `ctx.webhook_source` (7) only; without it every delivery is refused |
| `platform.admission.evaluate_admission`, `load_admission_policy`, `seed_default_policy` | `ctx.entry_point_admission` (26): read-only, fail-closed, audited by the gateway; seeding stays the gateway's first-run job |
| `apps.manager.is_app_enabled` | none: the push endpoint refuses a disabled app itself |
| `notifications.bus.NotificationPayload`, `NotificationValidationError`, `state.notification_bus`, `state.notification_rate_limiter` | `POST /api/notifications/push` with `ctx.app_token()` (5), which every app may call: the gateway names the source, refuses an undeclared channel and a disabled app, and rate-limits (`backend/gateway_api.py`) |
| `cron.CronStoreUnreadable`, `state.crons` | `ctx.cron` (`list_jobs_async`, `raise_if_store_unreadable`, `set_enabled_async`, 27), this app's own jobs only, and `backend_sdk.CronStoreUnreadable` (27) |
| `vector_memory.VectorMemoryStore`, `config.loader.KiroCrewConfig`, `config.memory_sections.memory_writes_off_key`, `memory_provider.resolver`, `embeddings.*` | this app's own index, `<data dir>/ledger_index.json`, embedded with `ctx.embed` (ruling D6, below) |
| `state.get_slot` | `GET /api/chat/slots` with the app token (`/api/chat` is declared): the gateway lists only the slots this app owns |
| `state.slack_client`, `state.link_slack` | `ctx.slack` (`permissions.slack`, kirodotdev/KiroCrew#47401, ruling D7, below) |

### The three rulings this release builds (kirodotdev/KiroCrew#26967)

- **D6 = A, the ledger index is this app's own.** The built-in projected the ledger
  into Crew's shared episodic memory. The index now lives in this app's data
  directory and is embedded with the gateway's shared embedder, so the vectors match
  what the host's memory uses and nothing new is reached. A row waiting for its
  vector is still found by keyword.
- **D7 = A, Slack through a declared, scoped seam.** `ctx.slack` posts and edits only
  in a channel the owner configured in Kiro Crew's own Slack settings, edits only a
  message this app posted, and links a thread only to a slot this app owns. The
  manifest declares `permissions.slack`, shown at install, as the built-in copy now
  does. On a Kiro Crew without the seam Slack is unavailable and Settings says why;
  the app detects the seam by its presence, never by a level number.
- **D11 = A, no write path to the autonomy ceiling.** `mode` and `autonomy_rules`
  stay in `<data home>/ops_mission_control_policy.json`, which Kiro Crew keeps a
  READONLY leaf; this app reads it on every decision and never writes it, and
  `PUT /settings` refuses a request naming either with `403
  autonomy_ceiling_read_only`, changing nothing. The other operator-only values
  (the Slack channel and switch, the ledger remote and switch, the rotation
  identities, strict gating, the primary flag) move to
  `<data dir>/secrets/operator.json`, inside the `credentialMasks` directory, which
  every agent sandbox hides and the agent's file tools refuse; a value not there yet
  is read from the ceiling file, where the built-in wrote it. CloudWatch's AWS
  profile, the webhook switch and the ledger branch moved there from `config.json`
  (`providers.settle_operator_fields`); a version before the move reads them as not set.

## What a person loses, and why

- **The autonomy ceiling is not editable in the app** (D11). Settings shows the mode
  and the act rules read-only. From App Kit level 59 the owner changes them on the
  app's page in Kiro Crew (`ownerCeilings` in `app.json`, kirodotdev/KiroCrew#47902,
  linked from Settings as `/apps/detail/ops-mission-control#owner-ceilings`); on an
  older Kiro Crew only in the ceiling file by hand (README, "The autonomy ceiling"). A
  `PUT /settings` naming either half is still refused `autonomy_ceiling_read_only`,
  and the refusal names the page or the file. Kiro Crew's page checks each field's
  shape, but not that a rule carries a resource pattern or a label match: a rule saved
  with neither is ignored here (it can only narrow, never widen), and the field help
  says so. An "at least one of" check in Kiro Crew's form is a later core change.
- **A ledger lesson no longer comes up in an ordinary chat's memory recall** (D6), only
  in this app's investigation briefs. The rows the built-in wrote into Crew's memory
  stay there; this app never touches Crew's memory.
- **Slack needs the channel in Kiro Crew's own Slack settings, and a Kiro Crew with the seam**
  (D7). Until the owner adds it there, the board is not posted and Settings names the
  channel to add. A board thread is linked for replies only to a slot this app owns,
  so the thread of an investigation slot an agent created is not linked
  (`slack_thread_replyable: false`), and the board reads live state only for this
  app's own slots.
- **A board message the built-in posted is not edited in place.** The gateway lets an
  app edit only a message it posted through `ctx.slack`, so the first change to an
  incident the built-in mirrored posts a fresh line; the old one stays as it was.
- **Slack waits for the owner's approval of `permissions.slack`** on a record that
  predates it: an update that adds the declaration is held until the owner approves it
  on the app's page, and Settings says so.
- **The data-home token backup is removed on the first change**, not kept equal: a
  downgrade to the built-in after that change finds no tokens and asks for them.

## Remaining gaps

1. **Core names the app's policy ceiling and the old token store.** The provider
   tokens live in `<data dir>/secrets/secrets.json`, and `app.json` declares
   `"credentialMasks": ["secrets/"]` (KiroCrew #32652, and #36346 for a directory entry,
   App Kit level 8), so every agent sandbox hides the whole directory, including the temp
   an atomic rewrite stages beside the store, and refuses hard links into it. The
   built-in kept them at `<data home>/ops_mission_control_secrets.json`, so the first
   access with no store in the data directory copies that file's bytes there, under the
   store's lock (`backend/secrets.py`, `tests/test_secret_store_location.py`). The
   data-home file is left as it was until the first save or revoke, which removes it,
   so a revoked token leaves no copy on disk. It is never created or rewritten. Kiro Crew keeps masking that name
   (`sandbox_leaves.py`, `security/paths_lists.py`, `sandbox_aliases.py`), which it
   must do while the backup can be on disk (KiroCrew #32681 keeps it as a retired leaf).
   From App Kit level 10 (kirodotdev/KiroCrew#37459) Kiro Crew's agent file-tool gate
   also reads an installed app's declaration (`app-kit-platform.md` section 37), so the
   agent's file tools refuse the live store of an adopted record as they refuse the
   built-in's file, with or without a sandbox backend; that is why the pin needs level
   10. Below it the store is fenced by the sandbox mask alone, as every installed app's
   credential file was. The autonomy ceiling stays
   at `ops_mission_control_policy.json`: it is a READONLY leaf (the agent may read it,
   never write it), which a mask does not express. Ruling D11 gives the app no write
   path to it, so this app only reads it and Kiro Crew keeps the leaf's rows.
2. **The agent's API tool: the core rows are gone, one question stays.** This copy
   declares `ops_mission_control_api` in `agentTools` and serves it at
   `POST /agent-tools` with the allowlist and the channel-agent hold. KiroCrew #33542 put
   the wheel copy on the same seam (its `app.json` declares the same block, route
   included) and deleted the core rows: the `TOOL_APPS` row, descriptor and handler, the
   validation schema and allowlist, the internal-secret admission and the `channel.py`
   operation deny. The declared tool is the one every agent calls, built-in and adopted
   records alike: KiroCrew #33141 keeps an adopted former built-in's tools listed, read
   from the adopted record's own `app.json`, while its block equals the wheel copy's.
   `tests/test_agent_tool_route.py` checks parity against either host: the core tool
   where it still exists, the wheel copy's declaration and rules where it does not.
   Still open in Kiro Crew:
   - **a verified caller on the forwarded call.** The channel-agent hold, here and in
     the wheel copy, reads the `X-Session-Key` the gateway's MCP client sends (the
     lenient resolver, which tries the strict resolver's sources in the same order
     before its ancestor walk, so it names a channel agent whenever the strict one
     does). The header is not a documented App Kit contract: `/api/app-tools/call`
     handing the app a gateway-verified caller kind, or a manifest-declared
     per-operation channel-agent deny, would make it one.
   - the tool's title row in `data/mcp_tool_titles.json` stays until the app leaves
     (a remote session's whole-server grant is expanded from it).
3. **Dashboard internals (closed in 0.2.0).** Every state object the built-in read
   off `request.app["state"]` has a public replacement (above).
4. **Webhook source (closed by KiroCrew #36359).** `app.json` declares
   `permissions.webhookSource`, so a Kiro Crew at App Kit level 7 or above governs the
   ingress under the app's name through `ctx.webhook_source` (KiroCrew
   `app-kit-platform.md` section 42) and names no app in core;
   `providers/webhook.py` asks it first (`_host.webhook_source`) and asks
   `source_refusal` by name only on an older gateway. The source id is the app's name,
   so every existing policy keeps working.
5. **Adoption was refused while core named the app (closed by KiroCrew #36359).**
   `builtin_adoption_checks.core_named_apps()` collects the `SOURCE_*` constants of
   `webhook_sources`, and `pinned_tree_refusal` answers `pinned_feature_unsupported` for
   any app in it. Those are now only the core's own ids, so this app is no longer refused
   there.
6. **The skill ships twice while the built-in does (closed by Kiro Crew's adoption).**
   Kiro Crew copies `builtin_skills/ops-mission-control/` into the data home at every
   start; this copy links its own at `skills/ops-mission-control/ops-mission-control/`.
   For an adopted record Kiro Crew neither installs nor updates the core copy (its
   `app: ops-mission-control` line names a released app) and its skill catalog hides one
   already on disk (`app-kit-platform.md` section 33), so only this copy shows.
7. **Execution trust.** A built-in's in-gateway Python is exempt from the
   third-party execution gate; this copy's hooks load only when the operator
   trusts it. Adoption writes that grant for an existing user's record.
8. **Audit attribution.** Rows move from caller `core:ops-mission-control` to
   `app:ops-mission-control` and their operation gains the app prefix
   (`ops-mission-control.secret_put`). A SEL query or alert keyed on the old
   caller needs the new one.
9. **Vector index (closed in 0.2.0, ruling D6).** The index is this app's own over
   `ctx.embed`; nothing private is reached.
10. **Styles.** The page keeps the built-in's Tailwind utility class strings and
    reads the dashboard's CSS custom properties. They render because the
    dashboard's stylesheet carries them while the compiled built-in ships.
11. **Store listing localization.** The catalog's publish step does not carry
    `l10n` yet, so a store row that is not installed shows English.
12. **Sidebar icon on a fresh install.** The `Radio` glyph and the
    `/ops-mission-control` route are shown only for an adopted record (from Kiro
    Crew's pin). A fresh install lives at `/apps/ops-mission-control` with the
    `iconPath` image.
13. **Built-in-only references left in core.** Beyond gaps 1, 2, 4 and 6:
    `apps/builtins/__init__.py:15` (`BUILTIN_NAMES`),
    `website/src/apps/builtinRegistry.ts:71`, `website/src/shell/nav/navRow.tsx:286`,
    `website/src/components/appstore/appManifest.ts:304`, the
    `apps.opsMissionControl.*` catalog keys, `setup.cfg:582-583`, `:627-628`,
    `scripts/docs_lint.py:309-367`, `builtin_skills/security-conductor/golden-paths.json:406`, `:413`,
    `metrics/feature_usage.py:207`, `vector_memory_runtime/write_outcomes.py:63`,
    `git_tmp_packs.py:16`, `docs/apps.md:83`, `docs/skills.md:53` and the spec
    `docs/system-specs/modules/ops-mission-control.md`. They go when the
    built-in does.

## UI

The page is `ui/src/`, ported from `website/src/apps/ops-mission-control/`
with the same markup, class strings and behaviour. `npm run build` in `ui/`
writes the committed `ui/dist/index.mjs`; CI rebuilds it and fails on a
difference. Every request goes through the host's scoped client
(`useAppApi().raw`, bound once by the page root), so a path outside
`permissions.api` is refused in the browser; the backend's `error` sentence and
`code` are read back out of the client's refusal, as the dashboard's `fetch`
gave the built-in page. Strings are `t()` over `ui/i18n/<locale>.json` for all
12 dashboard locales, under the dashboard's own key paths
(`apps.opsMissionControl.*`), plural forms by `Intl.PluralRules`.

| Built-in | Here |
|---|---|
| plain same-origin `fetch` to `/api/apps/ops-mission-control/*` (`api.ts:1091`) | `ui/src/api.ts` over the scoped client (`ui/src/appApi.ts`) |
| `IncidentChat` mounting its own `AppScopedApiProvider` around `app-sdk/ChatEmbed` (`IncidentChat.tsx:26-27`) | `ChatEmbed` from `@kirocrew/app-sdk`, under the scoped layer AppHost mounts from the manifest's grants |
| `components/ui` (`Badge`, `Btn`, `Card`, `CardTitle`, `EmptyState`, `PageHeader`, `StatCard`, `Input`, `SendBtn`, `Toggle`), `components/SegmentedControl`, `components/ErrorNotice` | the same components from `@kirocrew/app-sdk/ui` |
| `components/SimpleSelect` | `Select` from `@kirocrew/app-sdk/ui`, feature-detected (`ui/src/hostSdk.ts`; a native `<select>` on an older host) |
| `hooks/useImeGuard` | `useImeGuard` from `@kirocrew/app-sdk` |
| `i18n/format.{fmtUnit, fmtDateFields}` | `ui/src/format.ts`, over the SDK's `fmtNumber` and `activeLocale` |
| `lib/safeUrl.safeHttpUrl` | `ui/src/safeUrl.ts`, copied |
| `utils/clipboard.copyToClipboard` | `ui/src/clipboard.ts`: the async clipboard API, else `execCommand('copy')`; it drops the dashboard's embedded-pane relay |
| `lib/basePath.withBase` for the embed's navigation, later `utils/errorReport.hardNavigate` (KiroCrew #31314, an exit from an app pop-out goes to the main window) | the host's own navigation (AppHost's provider); in an app pop-out the frame's pinned navigator (`pages/AppPopoutFrame.tsx`) forwards an exit to the main window, so the fix is the host's |
| `i18n/t.i18nT` with keys in the dashboard's catalogs | `ui/src/i18n.ts` over the app's own catalogs |

## Tests

| Built-in test | Here | Change |
|---|---|---|
| the 38 modules and two helpers of the built-in's `tests/` | `tests/`, same names | Module paths are `backend.*`. `tests/conftest.py` pins the data home, the workspace and git's global config, and binds a context with the host's real `ScrubSDK`, `AuditSDK` and `EmbedSDK` and its real owner gate; `tests/harness.py` serves `register_routes(ctx)` the way the registry does. Kiro Crew (one pinned public commit) is a test dependency, so the sandbox, the keystone staging, the cron service, the notification bus and the vector store are the real ones. The `_require_enabled` cases (`test_routes.py::TestEnabledGate`, the composition contract's `TestTheEnableGateAnswersFirst` and its `is_app_enabled` seam row) became `TestRegistrationIsTheHooksRoutesContract`; the frozen route table lost its `HEAD` twins; the packaging cases (`setup.cfg` globs, `BUILTIN_NAMES`, `builtinRegistry.ts`) became checks on this tree; the skill and spec paths point here; two log captures name the app's `backend` logger; the notification deep link is the AppHost route. |
| `test/test_omc_ledger_sync_coverage.py`, `test/test_ops_mission_control_sop_facts.py` | `tests/`, same names | Paths point at this tree. |
| `website` tests (9 files) | `ui/tests/`, same names | Run by vitest with SDK stand-ins (`ui/tests/stubs/`) carrying the host components' roles and test ids; no Redux store or router. The tab switch clicks the segment radio (the stand-in does not collapse to a dropdown), the source picker sets the native `<select>`'s value, a language switch goes through the SDK stand-in, and the IncidentChat cases that tested the dashboard's own scoped provider (its navigate and notify defaults) became a check that the manifest grants the embed's APIs. |
| `website/playwright/ops-mission-control.spec.ts` | `ui/e2e/ops-mission-control.spec.ts` | The page is `/apps/ops-mission-control` and the record is not a built-in. Runs against a live, isolated gateway with this repository installed (`npm run e2e`); CI does not boot one. |
| `test_webhook_governance.py`, `test_notify_clip.py`, `test_github_issues_stderr_excerpts.py`, `test_masked_leaf_staged_publish.py` (carved out of core tests into the built-in's `tests/` by KiroCrew #30061) | `tests/`, same names | Module paths are `backend.*`; the staged-publish case covers this app's two leaves only. |
| `website/src/test/bootRequests.test.ts`'s Ops Mission Control row (moved to `settingsStaleTime.test.ts` by #30061) | `ui/tests/settingsStaleTime.test.ts` | Reads `ui/src/SettingsPanel.tsx`. |
| (none) | `tests/test_agent_tool_route.py` | The `agentTools` declaration parses on the host and matches the built-in's tool, core or wheel copy (description, arguments, enums, allowlist, query rule, body cap, title, result cap, channel hold); every refusal lands before a handler; every allowed call answers as its direct route; the body is sanitized and redacted; a channel agent cannot arm the rotation and keeps the reads; a validated call reaches the route through the host's `/api/app-tools/call` and `RouteRegistry`. |
| (none) | `tests/test_no_host_imports.py`, `tests/test_host_stand_ins.py`, `tests/test_manifest_contract.py` | The pinned host table and that each name exists on the pinned Kiro Crew; every stand-in and seam failing closed; manifest parity with the built-in, the bundle's imports, the hook loading through the gateway's module loader, no hardcoded model id, an adoptable tree. |

Core tests that use `ops-mission-control` only as a sample app name, slot key
or table row (governance, the MCP tool's own coverage, sandbox masks, internal
paths, channel tools and the other rows of gap 13) stay in Kiro Crew and
follow the gaps above.

## Synced with the wheel copy

Every change to the built-in since `55439d8770`, up to KiroCrew `main` `2e2503671f`:

| KiroCrew | Built-in change | Here |
|---|---|---|
| #31445 | the pre-push ledger scan uses `security.iter_credential_matches` (linear on a long line) instead of the raw patterns | `backend/ledger_sync.py` through `_host.iter_credential_matches`; the coverage and git tests carry the change and the new linear-scan case |
| #32049 | Refresh (Handover) and Poll now (Signals) use `aria-disabled` plus a guard, so a keyboard user keeps focus | `ui/src/HandoverPanel.tsx`, `ui/src/SignalsPanel.tsx`, the two focus cases |
| #31314 | an incident chat exit in an app pop-out goes to the main window | the host's (UI table above) |
| #30061 | core tests that pinned the app moved into its `tests/` | ported (Tests table) |
| #31715, #32660 | spec wording about the core tool | `docs/spec.md` is the spec at `6d07df11cf` |
| `fix/adoption-omc-tools` | the wheel copy serves `ops_mission_control_api` on the `agentTools` seam and the core rows go | already served here; the tests that read the core rows (`test_agent_api_tool.py`, the SOP facts, the parity class) now read this copy's own allowlist, the declared schema through the host's field engine, or the wheel copy where the core tool is gone |
| #33542 | `fix/adoption-omc-tools` as merged: the core tool's module (`mcp_tools/apps.py`) is gone | the parity class reads the wheel copy when that module is absent |
| #13428 | the board's on-call card also shows incident.io's roster of this operator's shifts, and Settings refuses an unknown incident.io user id | `backend/providers/incidentio.py`, `backend/rotation.py`, `backend/http_routes/configuration.py`, `ui/src/OpsMissionControlPage.tsx`, `ui/src/SettingsPanel.tsx`, `ui/src/api.ts`, the ten strings in every locale, `ui/tests/OpsMissionControlRoster.test.tsx` and the backend cases |
| #33131, #33673 | Poll & claim, the Settings Save buttons and the Signals actions use `aria-disabled` plus a guard while busy, so a keyboard user keeps focus | `ui/src/OpsMissionControlPage.tsx`, `ui/src/SettingsPanel.tsx`, `ui/src/SignalsPanel.tsx`, the focus cases |
| #34193 | dispatch and reconcile stay paused while no signal source is configured, and the rotation-check cron always calls `POST /rotation/arm` | `backend/registry.py`, `backend/rotation.py`, `backend/secrets.py`, `backend/providers/__init__.py`, `backend/http_routes/configuration.py`, the `rotation-check` prompt and SOP, the arming cases |
| #26064 | the Spanish and Portuguese strings that were English passthroughs are translated | `ui/i18n/es.json`, `ui/i18n/pt.json` |
| #32970 | the Enterprise Edition is the LTS Edition | the webhook comment and `tests/test_webhook_governance.py` |
| #36359 | the wheel copy declares `permissions.webhookSource` and asks `app_source_refusal` under its own name | already declared here (`ctx.webhook_source`, else `source_refusal` by name); `tests/fixtures/builtin-app.json` is the merged manifest |
| #31863, #33394 | the redaction fixtures use synthetic GitHub tokens (an AWS key ID is an identifier the host's scrubber keeps visible since #29423); the lockdown-order tests ignore other threads | the matching tests here, including `tests/test_host_stand_ins.py` and `tests/test_agent_tool_route.py` |
| #37218 | the ledger's episode import into Crew's memory is skipped while a memory provider replaces Crew's memory (`memory_provider.resolver.builtin_writes_allowed`), with the resolver's skip log line | `backend/ledger_index.py` through `_host.host_name("memory_provider", ...)` at call time; a gateway without the resolver indexes nothing, as with no memory gate (host table above); `tests/test_ledger_index.py` covers the skip, the switch back and the missing resolver |
| #38368 | the Japanese strings lose the source line breaks left inside sentences | `ui/i18n/ja.json` (45 strings); every locale's `apps.opsMissionControl.*` strings equal the dashboard catalogs at `2e2503671f` apart from `settingsPanel.credential_retention_note` (gap 1) |
| #37469 | a `LedgerEntry.v` comment names the test that pins it | `backend/models.py` |
| #37953 | the host's settings switch is a real button; the comment above the Instance switch says so | `ui/src/SettingsPanel.tsx` (comment only; the switch is the host's `Toggle`) |
| #37408 | the host's scrubber masks a token by its published format and no longer by a looser pattern, so the fixtures use full-length synthetic tokens; `docs/spec.md` names what `redact` knows | the same fixtures in `tests/test_dispatch.py`, `tests/test_github_issues_stderr_excerpts.py`, `tests/test_providers.py`, `tests/test_routes.py`, `tests/test_security.py`, `tests/test_slack_out.py`, `tests/test_store_and_gate.py`, and the wheel copy's full-length token in `tests/test_agent_tool_route.py`; `docs/spec.md` |
| #37597 | the truncation test pins the `gh` PATH probe | `tests/test_providers_adapters.py` |
| kirodotdev/KiroCrew#38867 | the four crons name one of the app's own two agents (`ops-mission-control-heartbeat` for `rotation-check`, `reconcile` and `ledger-hygiene`; `ops-mission-control-dispatch` for `dispatch` and the investigations it launches), because a host refuses an app's model-turn cron that names no agent | `agents/heartbeat.json`, `agents/dispatch.json` (each prompt names this tree's SOP path), the `agents` list and each cron's `agent` in `app.json`, `tests/fixtures/builtin-app.json`, the manifest contract case, and the spec's section on the crons' agents in `docs/spec.md` |
| #38037, #38040, #38041 | the test homes come from pytest's `tmp_path`, so a failing `setUp` leaves nothing for the core suite's temp-dir residue guard | not ported: test-only, and this repository runs no residue guard; its tests already isolate the data home (`tests/conftest.py`) |
| kirodotdev/KiroCrew#46840 | `rotation-check` runs as a script (`backend/crons/rotation_check.py`), so an idle install starts no model turn every 5 minutes, and its entry sets `auto_pause_after_failures: 0`, so a run of failed arm calls never pauses the job that resumes the others | `backend/crons/rotation_check.py`, the entry's `script` and `auto_pause_after_failures` in `app.json`, `tests/fixtures/builtin-app.json` (the wheel copy's manifest at #46840's head), the SOP's note, the script's section of `docs/spec.md`, and `tests/test_rotation_check_script.py`, which registers this tree as an installed record instead of the shipped package. A host without #46840 ignores `auto_pause_after_failures` and keeps its default of 5; the script runs on it all the same |

### Since the 0.1.2 pin (0.2.0)

Every Kiro Crew commit since the adoption pin of `0872a9dd` (kirodotdev/KiroCrew#38867,
core `fb28a3d3f77`) that touched `src/kiro_crew/apps/builtins/ops_mission_control/`,
`website/src/apps/ops-mission-control/`, `website/public/app-assets/ops-mission-control/`,
`src/kiro_crew/builtin_skills/ops-mission-control/`, the module spec or the app's core tests
(`git log fb28a3d3f77..origin/main -- <those paths>`, main at `9cfaec34dd1`):

| KiroCrew | Built-in change | Here |
|---|---|---|
| kirodotdev/KiroCrew#44417 | the ledger pull merges and the unpushed count reads `refs/remotes/origin/<branch>`, never a short `origin/<branch>` a local namesake could shadow | present since #8 (`9599180`), byte for byte in `backend/ledger_sync.py` and `tests/test_omc_ledger_sync_coverage.py` |
| kirodotdev/KiroCrew#47007 | four lines of the module spec that named Code Review Sage as a sibling | not ported: `docs/spec.md` is the archived design record |
| kirodotdev/KiroCrew#32243 (open when ported, by @lazarus-boop) | an automated resolve of a push-only (webhook) incident needs an explicit cleared event: `POST /incident/transition` from the agent tool answers 409 `recovery_evidence_required` without one, and the dispatch heartbeat resolves the incident itself on its cleared delivery before the spool ack | `backend/dispatch.py`, `backend/store.py` (`transition`'s `require_open` and `check` hooks, `open_signal_ids`), `backend/http_routes/lifecycle.py`, `backend/http_routes/agent_tool.py` (`is_automated_call`), `backend/providers/webhook.py`, `backend/registry.py`, `backend/routes.py`, the reconcile cron prompt in `app.json` and `tests/fixtures/builtin-app.json`, the three SOP and skill texts, `README.md`, `docs/spec.md`, `tests/test_push_only_resolve.py`, the SOP facts and the route contract cases (0.2.4) |

The `apps.opsMissionControl.*` subtree of every dashboard catalog is unchanged since the
pin. The pre-pin commits #45179, #45006, #43986 and #43881 changed only core's copy of
the tests and need nothing here. The #37218 row above no longer applies: the ledger index
is this app's own (ruling D6), so Crew's memory-provider switch has nothing to skip.

Open Kiro Crew pull requests that still edit the wheel copy, as of this release:
kirodotdev/KiroCrew#47170 (a draft rewording the two poll notes, in the page and the
catalogs, not here), kirodotdev/KiroCrew#46840 (the rotation-check script, already here
since #10) and kirodotdev/KiroCrew#32243 (keeping push-only incidents open until cleared,
here since 0.2.4, row above).

## What Kiro Crew keeps doing

The release that adds adoption still ships the built-in. A user's built-in
record moves onto this repository at the commit Kiro Crew pins; a record that
cannot move keeps running the built-in copy, unchanged. Gaps 2 (the tool listing), 4,
5 and 6 are closed in Kiro Crew, and the token store has moved (gap 1), so nothing
in Kiro Crew holds the pin back. The tree declares a `credentialMasks` directory entry,
and the agent's file-tool gate fences it only from App Kit level 10
(kirodotdev/KiroCrew#37459), and `ownerCeilings` needs level 59
(kirodotdev/KiroCrew#47902), so the pin needs `--min-sdk-level 59`: a host below it
keeps the built-in.

## Release handoff: one commit for both pins

The adoption pin and the catalog row must name the same commit, and that
commit must be the ported tree.

1. Call the full 40-hex SHA of this repository's `main` `C`
   (`git rev-parse HEAD`).
2. In the Kiro Crew release PR that adds adoption, run
   `python3 scripts/adoption_pin.py compute <this URL> C --min-sdk-level 10` and add
   the row it prints to `src/kiro_crew/apps/adoption-pins.json`; then
   `python3 scripts/adoption_pin.py verify`.
3. The KiroCrewApps row for `ops-mission-control` switches to `"type": "git"`,
   this URL, `"ref": "C"`. Never a branch name or a placeholder.
4. Check that both files name the same `C`, and that GitHub serves it: in a
   fresh clone, `git fetch origin C` succeeds and `git cat-file -t C` prints
   `commit`.
5. The catalog PR stays a draft, labelled hold-for-release, until the Kiro Crew
   release that ships adoption and the App Kit level-1 seams is published.
