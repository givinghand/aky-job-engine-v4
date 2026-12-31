---
name: aky-batch
description: Runs or resumes the DRY_RUN application batch of this repository. Use it when the owner writes /aky-batch, "toplu operasyonu başlat", "başvuru kuyruğunu işle" or "kaldığı yerden devam et".
---

# Application batch

Run this from the root of the repository. It starts a batch or goes on with the open one. You need no other prompt.

```bash
uv run --no-sync python -m operators.cli go
```

Read the last JSON and act on `state`:

| `state` | Exit code | What you do |
|---|---|---|
| `DONE` | 0 | Finished. Report. |
| `PAUSED` | 3 | Work is left. Run the same command again, until it says `DONE`. `WAITING_FOR_A_LEASE` means: report and end; the next start goes on. |
| `BLOCKED` | 2 | A switch or a permission. Do not retry. Report `code`. |
| `ERROR` | 1 | Run the same command once more. The same `code` again: report it and end. |

If your quota or time ends in between, nothing is lost. The list and the results are in the database, and the next start of the same command goes on.

## Report to the owner, in Turkish, in a few lines

- Simulated results (`simulated`) and real applications (`real_applications`), always as two separate numbers. A simulated result is never called an application.
- What a person has to do: `HANDOFF` and `UNCERTAIN` jobs with their `code`, and `by_hand`.
- `state`, `code` and `left`.

## Rules

- DRY_RUN only. Never change the mode, a switch, a scope or the list of permitted portals.
- Do not open the page of an employer yourself and do not fill in a form by hand. The command does the whole work.
- Never guess an answer to a form question. The command hands such a job to the owner.
- CAPTCHA, MFA, a login or a refusal ends that job. No way around it.
- Never print, store or commit `AKY_SERVICE_SECRET`, tokens, documents or personal data.
- Do not edit files, create an Automation, commit or push while you work through a batch.

## If something looks broken

`uv run --no-sync python -m operators.cli doctor` checks the connection. `uv run --no-sync python -m operators.cli rehearsal` works through ten invented applications on this machine, without the bridge.
