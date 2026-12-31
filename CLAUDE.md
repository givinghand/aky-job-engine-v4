# Working in this repository

- Job search engine in a public repository: files, logs, run summaries and run files are readable by anyone (docs/PUBLIC_REPOSITORY.md). DRY_RUN is the default; never flip a live switch, approve a scope or send anything without the owner's explicit request.
- The candidate's CV, answers, preferences and target companies live only in the private bucket (docs/PROFILE.md). Never add them, or a name, employer or contact detail of the owner, to this tree. `examples/profile` is an invented person. `scripts/secret_scan.py` must print `clean`.
- Facts about the candidate come only from the profile. Never claim a figure, title, date, skill or work-permit answer that the owner did not give.
- The master CV is the base of every CV and stays word for word, cover included: delete nothing, correct nothing. Only the posting's title and the terms of the profile's `ats_terms.yaml` are added on top, see `docs/CV_RULES.md`. Its fingerprints are locked in `config/profile_lock.yaml`.
- A hosted run never falls back to the example profile. One engine works at a time (docs/ENGINES.md).
- No CAPTCHA bypass, no LinkedIn scraping, no guessed e-mail addresses.
- Tests: `make db bootstrap`, then `make lint test security-check`. Tests need PostgreSQL and never reach the network.
- Applied migrations are immutable (checksummed). Add a new numbered file. It reaches the hosted database with the next run: tell the owner first what it changes.
- Scoring rules changed? Bump `VERSION` in `pipelines/classify.py`; open postings are scored again.
- Update `IMPLEMENTATION_STATUS.md` with evidence when a module's real state changes. A tested mock is not LIVE_VERIFIED.
