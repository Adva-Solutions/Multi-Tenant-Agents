---
name: fhs-deploy
description: Ship a new revision of the FHS Podcast Agent end-to-end — builds and pushes the Docker image to ACR (acragentspayg/hartman-fhs:vN+1), updates the Azure Container App in rg-agents-payg, and when appPackage/manifest.json has changed also bumps the Teams manifest version, rebuilds appPackage.zip, and uploads via Set-TeamsApp. Use when the user says "deploy FHS", "ship to production", "release new version", "push the bot", "rebuild container", "publish FHS", "deploy the fix". Requires user confirmation before bumping the manifest version, before pushing the image, and before invoking Set-TeamsApp. Hands off to fhs-ui-qa once deploy completes so the new revision is verified live. Never deploys from a dirty working tree (other than reports/) and never uses --force flags.
---

# fhs-deploy

## What this skill does

Releases a new container image, optionally a new Teams manifest, and hands
off to UI QA. Encapsulates the deploy commands and PowerShell quirks
documented in [CLAUDE.md](../../../CLAUDE.md), and the lessons learned
from the v31 / 2.0.13 deploy.

## Hard rules

- **Never deploy from a dirty working tree.** `git status` must be clean of code/config changes. Untracked or modified files under `reports/`, `fhs_downloads/`, `.firecrawl/` are OK.
- **Never bump the Teams manifest version without explicit user confirmation.** Confirm the new value first.
- **Never use `--force`** on any `az`, `docker`, or `gh` command in this flow.
- **Never deploy without first showing the user the planned image tag and current tag.** Use recipe D1.
- **Treat `Set-TeamsApp` `BadGateway` as "probably succeeded".** Re-run; a `Conflict: version X already exists` confirms the original call landed. Document this for the user every time.
- **Never run the build from `git bash` / WSL.** All recipes assume Windows PowerShell because of the `MSYS_NO_PATHCONV` and `Set-TeamsApp` dependencies.

## Workflow

```
Task progress:
- [ ] 1. Verify clean tree
- [ ] 2. Determine current and next image tag
- [ ] 3. Build + push + update container app (see docker-publish.md)
- [ ] 4. If appPackage/manifest.json changed, bump version + rebuild zip + Set-TeamsApp (see teams-app-package.md)
- [ ] 5. Confirm new image is live
- [ ] 6. Hand off to fhs-ui-qa
- [ ] 7. Bump the daily pipeline image via aca_job_update.ps1 (if the job exists)
```

### 1. Verify clean tree

```bash
git status --porcelain
```

Allowed untracked/modified paths (do not block deploy):

- `reports/**`
- `fhs_downloads/**`
- `.firecrawl/**`
- `appPackage.zip` (build output)
- `=` (git status weirdness on Windows)

Anything else under `src/`, `scripts/`, `tests/`, `appPackage/`, root files → block and tell the user to commit or stash first.

### 2. Image tag

Run recipe D1 ("current tag") from [references/docker-publish.md](references/docker-publish.md). Compute next as `vN+1`. Show both to the user and ask "Deploy v<current> → v<next>?"

### 3. Build + push + update

Execute recipes D2 (build), D3 (push), D4 (containerapp update) from [references/docker-publish.md](references/docker-publish.md). Each step uses PowerShell's `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` chaining (NOT `&&`).

### 4. Teams manifest (only if changed)

Check whether `appPackage/manifest.json` has changed since the last deploy
(use `git log -1 --format=%H -- appPackage/manifest.json` and compare to
the SHA recorded in REGISTRY.md UI QA notes). If changed:

- Read [references/teams-app-package.md](references/teams-app-package.md).
- Confirm the new version with the user (e.g. 2.0.13 → 2.0.14).
- Run the bump-and-zip recipe, then `Set-TeamsApp`.

If unchanged, skip this step entirely.

### 5. Confirm live

Wait ~30 s for the new revision to start, then run recipe D5
("verify image"). The `image` field should match the tag you just pushed.

### 6. Hand off

Tell the user "Image v<N> live. Recommend running `fhs-ui-qa` to verify
the canonical prompts." Do NOT auto-invoke; let the user trigger it (it's
a more expensive multi-step browser action).

After UI QA passes, hand to `fhs-registry` to mark any in-progress
issues as `verified` for this image tag.

### 7. Bump the daily pipeline image (if pipeline exists)

The daily ops pipeline runs from the same image as the bot, in an Azure
Container Apps Job (`hartman-fhs-daily-ops`, see "Daily ops pipeline" in
[CLAUDE.md](../../../CLAUDE.md)). Without this bump, the daily run will
keep using the previous image until the job is re-deployed manually.

```powershell
.\infrastructure\aca_job_update.ps1 -ImageTag vN
```

If the job does not exist yet, skip this step. If it exists, run the
update and ask the user whether to fire a one-off verification execution:

```powershell
az containerapp job start --name hartman-fhs-daily-ops --resource-group rg-agents-payg
```

## Discovery hints

Trigger phrases: "deploy FHS", "ship to production", "release new version",
"push the bot", "rebuild container", "publish FHS", "deploy the fix",
"bump and ship", "new revision".
