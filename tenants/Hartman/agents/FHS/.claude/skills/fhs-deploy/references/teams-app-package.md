# Teams app package: bump, zip, upload

Only run this when `appPackage/manifest.json` has changed since the last
deploy. Container-only deploys do NOT need a manifest update.

## Constants

- Teams catalog app id: `8dff144f-a01f-4734-94c6-19c43d40d259` (stable)
- Bot external id: `d7d39e17-ff1b-4eb1-bc6b-00cfdefba853`
- Home tenant: `86804602-62ad-45b3-94ba-f4b22d000e86`

## T1 — Bump the version

The Teams Admin Center silently rejects same-version updates and downgrades.
Bump even for tiny manifest changes.

```powershell
$manifestPath = "appPackage/manifest.json"
$manifest = Get-Content $manifestPath -Raw | ConvertFrom-Json
$old = $manifest.version
# Confirm with user before this line
$parts = $old.Split(".")
$parts[2] = ([int]$parts[2] + 1).ToString()
$manifest.version = ($parts -join ".")
$manifest | ConvertTo-Json -Depth 50 | Set-Content $manifestPath -Encoding UTF8
Write-Host "Bumped: $old -> $($manifest.version)"
```

## T2 — Build appPackage.zip

**Avoid the `python -c "..."` PowerShell escaping trap.** PowerShell
interprets `$` and double quotes inside `-c` and Python string literals
get mangled. Use either a heredoc-style file write or pure PowerShell.
Pure PowerShell version:

```powershell
$botAppId = "d7d39e17-ff1b-4eb1-bc6b-00cfdefba853"
$manifestText = (Get-Content appPackage/manifest.json -Raw).Replace('${{BOT_APP_ID}}', $botAppId)

# Stage the substituted manifest into a temp dir alongside the static assets
$staging = Join-Path $env:TEMP "fhs-app-package"
if (Test-Path $staging) { Remove-Item -Recurse -Force $staging }
New-Item -ItemType Directory -Path $staging | Out-Null
New-Item -ItemType Directory -Path "$staging/copilotAgents" | Out-Null

Set-Content -Path "$staging/manifest.json" -Value $manifestText -Encoding UTF8
Copy-Item appPackage/color.png "$staging/color.png"
Copy-Item appPackage/outline.png "$staging/outline.png"
Copy-Item appPackage/copilotAgents/customEngineAgent.json "$staging/copilotAgents/customEngineAgent.json"

if (Test-Path appPackage.zip) { Remove-Item appPackage.zip }
Compress-Archive -Path "$staging/*" -DestinationPath appPackage.zip
Remove-Item -Recurse -Force $staging
Write-Host "Built appPackage.zip"
```

Verify the zip contains exactly: `manifest.json`, `color.png`,
`outline.png`, `copilotAgents/customEngineAgent.json`. No extras, no
nested top-level folder.

## T3 — Upload via Set-TeamsApp

```powershell
Import-Module MicrosoftTeams
Connect-MicrosoftTeams -TenantId "86804602-62ad-45b3-94ba-f4b22d000e86"
Set-TeamsApp -Id "8dff144f-a01f-4734-94c6-19c43d40d259" -Path ".\appPackage.zip"
```

### Expected response patterns

- **Success** — silent return, exit code 0.
- **`BadGateway`** — Microsoft Graph hiccup. **The upload often actually succeeded.** Re-run `Set-TeamsApp`. If the second call returns `Conflict: An app with version X already exists`, the original `BadGateway` was the success — the version landed. Treat as success.
- **`Conflict` on first call** — the version is already in the catalog. Bump again (T1) and re-run.
- **`Forbidden`** — your account doesn't have Teams app management rights in the target tenant. The Hartman org tenant (`1bdfe490-...`) is known to require manual upload via Teams Admin Center. Tell the user.
- **`Unauthorized`** — `Connect-MicrosoftTeams` token expired. Re-run the connect line.

### Cross-tenant note

`Set-TeamsApp` only updates the catalog of the tenant you connected to.
For the bot to appear in another tenant's Copilot, that tenant's admin
must publish the same zip via their Teams Admin Center. There is no
remote-publish primitive.

## T4 — Verify version landed

After ~2-5 minutes (Teams CDN refresh delay), open the agent's About
panel in Copilot and read the version. Or query via Graph:

```powershell
Get-TeamsApp -Id "8dff144f-a01f-4734-94c6-19c43d40d259"
```

If the version still shows the old value, wait another 5 minutes — the
Teams catalog cache can take a while. Multiple icon/version layers cache
independently (per [CLAUDE.md](../../../CLAUDE.md) "Icon refresh after
upload" notes).
