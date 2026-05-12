# Docker build / push / containerapp-update recipes

All recipes assume Windows PowerShell as the active shell. Replace `vN`
with the next tag computed in step 2 of the parent skill. Replace `vCURR`
with the current tag from D1.

## D1 — Current image tag

```powershell
az containerapp show `
  --name hartman-fhs `
  --resource-group rg-agents-payg `
  --query "properties.template.containers[0].image" `
  --output tsv
```

Output: `acragentspayg.azurecr.io/hartman-fhs:vCURR`. Strip prefix to get
`vCURR`. Next tag = `v` + `(int(CURR) + 1)`.

## D2 — Build the image

```powershell
docker build -t acragentspayg.azurecr.io/hartman-fhs:vN .
```

If this fails:
- Check that Docker Desktop is running (`docker version` returns server info).
- Check `.dockerignore` is not excluding `src/` accidentally.
- Check Python version matches `pyproject.toml`'s `requires-python`.

## D3 — Push to ACR (PowerShell-safe chaining)

```powershell
az acr login --name acragentspayg
if ($LASTEXITCODE -ne 0) { Write-Host "acr login failed"; exit $LASTEXITCODE }

docker push acragentspayg.azurecr.io/hartman-fhs:vN
if ($LASTEXITCODE -ne 0) { Write-Host "docker push failed"; exit $LASTEXITCODE }
```

**Do NOT use `&&` between commands.** PowerShell parses `&&` as a token
error. The `; if ($LASTEXITCODE -ne 0)` pattern is the equivalent.

## D4 — Update the container app

```powershell
$env:MSYS_NO_PATHCONV = "1"
az containerapp update `
  --name hartman-fhs `
  --resource-group rg-agents-payg `
  --image acragentspayg.azurecr.io/hartman-fhs:vN
```

Why `MSYS_NO_PATHCONV=1`: without it, `az` running under a Windows shell
that has Git's MSYS in PATH will mangle the Linux-style argument values
(turning `/` into Windows paths). The CLAUDE.md note documents this for
the same reason.

This call returns when Azure has accepted the new revision spec, NOT when
the new revision is healthy. Wait ~30 s before calling D5.

## D5 — Verify the new image is live

```powershell
az containerapp show `
  --name hartman-fhs `
  --resource-group rg-agents-payg `
  --query "properties.template.containers[0].image" `
  --output tsv
```

Should print `acragentspayg.azurecr.io/hartman-fhs:vN`. If it still shows
`vCURR`, the update did not apply — re-run D4 and inspect the response.

Optionally tail logs to watch the new revision start:

```powershell
az containerapp logs show `
  --name hartman-fhs `
  --resource-group rg-agents-payg `
  --tail 50 `
  --format text
```

Look for an `app starting` / `Uvicorn running on` line confirming the new
process came up cleanly.
