# Hartman — Shalom Hartman Institute

This tenant contains agents built for the Shalom Hartman Institute.

## Agents

| Agent | Path | Purpose |
|-------|------|---------|
| Scholar | [agents/Scholar/](agents/Scholar/) | Generates scholarly articles in Reshit journal format via M365 Copilot |
| FHS | [agents/FHS/](agents/FHS/) | RAG-powered conversational search over the *For Heaven's Sake* podcast |

## Shared infrastructure

Both agents use the same Azure subscription and resource group. See each agent's `.env.example` for the required environment variables.
