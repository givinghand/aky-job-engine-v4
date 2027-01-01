# For agents

- For postings, documents and the application queue, use the skill in `.agents/skills/aky-batch/SKILL.md`. One command: `uv run --no-sync python -m operators.cli run`.
- DRY_RUN is the only mode. Never send an application or a mail, flip a switch or approve a scope.
- This repository is public. No personal data, secret, token or document goes into a file, a log or a commit.
- Changing code? The rules are in `CLAUDE.md`.
