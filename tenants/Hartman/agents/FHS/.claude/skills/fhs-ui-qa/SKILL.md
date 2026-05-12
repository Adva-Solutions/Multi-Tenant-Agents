---
name: fhs-ui-qa
description: Run a live browser smoke test of the FHS Podcast Agent inside M365 Copilot using the cursor-ide-browser MCP — navigates to the agent, types a canonical prompt set into the Lexical composer (which requires the special mouse_click_xy + browser_type slowly:true recipe), captures screenshots and first-paragraph text, asserts expected response patterns (e.g. latest-episode title + date appears naturally for last-episode questions; the literal label "Metadata note:" must NEVER appear), and records the run in reports/REGISTRY.md tied to the deployed image tag. Use when the user says "smoke test the agent", "UI QA", "test in browser", "verify the deploy", "check FHS in copilot", "open the agent and try the prompts", or after any fhs-deploy invocation. Always locks the tab before typing and unlocks at the end. Never clicks Helpful / Not helpful (those write to production telemetry).
---

# fhs-ui-qa

## What this skill does

Drives the live M365 Copilot agent through the `cursor-ide-browser` MCP and
verifies the canonical prompt set produces the expected routing behaviour.
Used to validate a fresh deploy and to reproduce reported user issues.

## Hard rules

- **Always `browser_lock` (action `lock`) before typing.** The user may be in their own session in the same tab.
- **Always `browser_lock unlock` at the end** of the run, including failures (use a finalize step).
- **Never click the Helpful or Not helpful thumbs.** Those write a `feedback` event into the production Cosmos `fhs-audit-log` and would pollute future daily reports.
- **Never type into a tab whose URL is not an M365 Copilot agent URL** for this bot. Verify the URL contains `chat/agent/` and the bot's external app id `d7d39e17-ff1b-4eb1-bc6b-00cfdefba853` before locking.
- **Never use `browser_fill` on the composer.** It is a Lexical editor and silently no-ops. Use the recipe in [references/lexical-composer-recipe.md](references/lexical-composer-recipe.md) instead.
- **Never use a `browser_mouse_click_xy` coordinate that is older than the most recent viewport screenshot for that tab.** Capture fresh.

## Workflow

```
Task progress:
- [ ] 1. Locate or open the FHS agent tab
- [ ] 2. Lock the tab
- [ ] 3. Confirm version (Manifest 2.0.13 or whatever fhs-deploy just shipped)
- [ ] 4. Run each canonical prompt (see canonical-prompts.md)
- [ ] 5. For each, capture screenshot + first-paragraph text + assertion result
- [ ] 6. Unlock the tab
- [ ] 7. Hand result row to fhs-registry
```

### 1. Locate or open the agent tab

```text
browser_tabs(action="list")
```

If a tab already has `m365.cloud.microsoft/chat/agent/T_*.d7d39e17-ff1b-4eb1-bc6b-00cfdefba853` in its URL, target that. Otherwise:

```text
browser_navigate(url="https://m365.cloud.microsoft/chat/agent/T_<tenantSegment>.d7d39e17-ff1b-4eb1-bc6b-00cfdefba853/?ad-hoc=...")
```

If a fresh navigate is needed, ask the user for the agent URL — the
`tenantSegment` and `ad-hoc` query string vary per tenant.

### 2. Lock the tab

```text
browser_lock(action="lock")
```

### 3. Confirm version

Open the agent's "About" panel (header → kebab → About) and read the
version. Compare to the expected version (the value in
[appPackage/manifest.json](../../../appPackage/manifest.json) `version`). If
mismatch, surface this to the user and stop — Teams may have cached an old
version (per the icon-refresh notes in [CLAUDE.md](../../../CLAUDE.md)).

### 4. Run each canonical prompt

Use the prompt set in [references/canonical-prompts.md](references/canonical-prompts.md). For each:

1. Take a fresh viewport screenshot (`browser_take_screenshot`).
2. Find the composer textbox center; use the Lexical recipe ([references/lexical-composer-recipe.md](references/lexical-composer-recipe.md)).
3. Wait for the response to settle (poll `browser_snapshot` every 2-3 s until the loading indicator is gone, max ~60 s).
4. Capture screenshot of the response and the first paragraph of text from the snapshot.
5. Apply the prompt's assertion (e.g. mentions latest episode title + date naturally; literal label "Metadata note:" must NOT appear).

### 5. Capture results

Build a result struct per prompt:

```yaml
- prompt: "<verbatim prompt sent>"
  expected_pattern: "<from canonical-prompts.md>"
  observed_first_paragraph: "<text>"
  passed: true|false
  screenshot_path: "<path>"
```

### 6. Unlock

```text
browser_lock(action="unlock")
```

This must run even if step 4 errored. Wrap in a try/finally pattern.

### 7. Record

Hand to `fhs-registry` "Append a UI QA run row" with: image tag (from
`fhs-deploy` if just ran, or from `az containerapp show` recipe L1),
manifest version (from manifest.json), prompts_run summary like `"3/3
canonical pass"` or `"2/3 canonical (1 fail: <which>)"`, and notes.

If any prompt failed, also offer to open a GH issue via `fhs-registry`.

## Discovery hints

Trigger phrases: "smoke test the agent", "smoke test FHS", "UI QA",
"test in browser", "verify the deploy", "check FHS in copilot", "open the
agent and try", "reproduce the bug live", "live test the bot",
"is the bot working".
