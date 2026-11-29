# Neo Skill Lifecycle (AstrBot)

A workflow that worked once becomes a reusable skill through Shipyard Neo's lifecycle: evidence → payload → candidate → evaluation → release. A stable release can be synced to a local AstrBot skill named `neo_<skill_key>`, which later conversations see like any other skill. Never create or patch skill folders by hand for this.

## Two Layers

1. **Evidence**: every command the sandbox ran is an immutable execution record (`astrbot_get_execution_history`). It answers "what actually happened".
2. **Control**: payloads hold the skill content, candidates bind a payload to evidence, evaluations record quality, releases (`canary` / `stable`) say what should be reused. Rollback creates a new release pointing back to an older one.

## Workflow

### 1. Do the task and find the evidence

Run the work normally with `exec_command`. Then look up the records that show it working. One `exec_command` call leaves several records sharing its 8-character session ID: the start record (your command, quoted in a wrapper script) and the polls holding its output; their `success` is the wrapper's, not your command's. Collect them by the session ID, check the output, and annotate those.

```
astrbot_get_execution_history {"exec_type": "shell", "limit": 20}
astrbot_get_execution_history {"exec_type": "shell", "tags": "csv-import"}
```

Annotate the ones that matter, so they can be found and explained later:

```
astrbot_annotate_execution {"execution_id": "exec-abc123", "description": "Load and validate the CSV", "tags": "etl,csv-import", "notes": "Fails fast on missing id/email columns"}
```

Tags are comma-separated, no spaces inside a tag; keep the vocabulary consistent (`etl`, `scraper`, `report`, ...).

### 2. Store the skill content (payload)

```
astrbot_create_skill_payload {"payload": {
  "skill_markdown": "---\nname: etl-csv-loader\ndescription: ...\n---\n\n# CSV loader\n...",
  "inputs": {"csv": "UTF-8 file with id, email"},
  "outputs": {"clean.csv": "rows without null id"},
  "meta": {"source": "chat 2026-11-29"}
}}
```

Returns `payload_ref` (`blob:...`). Use a JSON object: `skill_markdown` is what becomes the local `SKILL.md` (an array payload, or a candidate without `payload_ref`, cannot be synced to a local skill). Read one back with `astrbot_get_skill_payload {"payload_ref": "blob:..."}`.

### 3. Create the candidate

```
astrbot_create_skill_candidate {"skill_key": "etl-csv-loader", "source_execution_ids": ["exec-abc123", "exec-def456"], "scenario_key": "csv-import", "payload_ref": "blob:..."}
```

Returns `candidate_id`. `skill_key` is the stable identity of the skill across versions; `source_execution_ids` must be real records from step 1.

### 4. Evaluate it

Re-run the workflow (or a test of it) and record the result. Promotion needs a passing evaluation (`passed: true`); without one it is refused:

```
astrbot_evaluate_skill_candidate {"candidate_id": "cand-xyz", "passed": true, "score": 0.95, "report": "3/3 sample files cleaned, schema check works"}
```

### 5. Release

```
astrbot_promote_skill_candidate {"candidate_id": "cand-xyz", "stage": "canary"}
astrbot_promote_skill_candidate {"candidate_id": "cand-xyz", "stage": "stable", "sync_to_local": true}
```

`canary` keeps it Neo-side for trial. `stable` with `sync_to_local: true` (the default) writes `payload.skill_markdown` to the local skill `neo_etl-csv-loader`; if that sync fails, the new release is rolled back (the key's first release has nothing to roll back to: it stays active, and `astrbot_sync_skill_release` retries the sync). A `skill_key` has one active release at a time: promoting a canary deactivates the current stable one (the local `neo_*` skill keeps the stable content until the next stable sync). `astrbot_sync_skill_release {"skill_key": "etl-csv-loader"}` re-syncs the active stable release later.

### 6. Update or roll back

- **Update**: new payload, new candidate (same `skill_key`), evaluate, promote. Do not edit the old local folder.
- **Inspect**: `astrbot_list_skill_candidates {"skill_key": "etl-csv-loader"}`, `astrbot_list_skill_releases {"skill_key": "etl-csv-loader", "active_only": true}`.
- **Roll back**: `astrbot_rollback_skill_release {"release_id": "rel-002"}` creates a new release that points back to the previous one; then `astrbot_sync_skill_release {"skill_key": "etl-csv-loader"}` updates the local skill if the now active release is stable. Syncing by `skill_key` only looks for an active stable release; to sync a canary, pass its `release_id` with `require_stable: false`.

## Practices

1. Evaluate (required) before promoting; start with `canary` for anything others will rely on.
2. Keep evidence honest: candidates must point at executions that really did the work.
3. Put the reasoning (preconditions, pitfalls, what was tried) into `skill_markdown` and the annotations, not only the commands.
4. Browser-skill replay (`astrbot_run_browser_skill`) needs a Gull browser container, which this sandbox does not have; a skill that uses the browser describes its `camoufox-cli` steps in `skill_markdown` instead.
