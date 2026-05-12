"""Non-interactive operational pipelines for the FHS Podcast Agent.

The interactive `.claude/skills/fhs-*` skills run with a human in the loop.
The modules in this package run unattended, typically from an Azure Container
Apps Job on a daily schedule. They reuse the same data sources (Cosmos
`fhs-audit-log`, Microsoft Graph) and the same report rendering code in
`scripts.daily_audit_report` so the human-driven and the automated paths
produce identical artifacts.
"""
