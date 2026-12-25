# The Black Book (industrytool)

A local web app that plans EVE Online industry: what to build each week, with which slots and
how much ISK, from live market data and the player's own characters. README.md covers setup and
layout, PLAN.md the design and game rules, ESI.md the ESI rules. Read the relevant one first.

## Working rules

- **Plan before building a feature.** For anything beyond a small fix, write up the design, a
  worked example and the open questions, then wait for approval. Bug fixes and small corrections
  to existing behaviour can go ahead.
- **Never change the user's saved settings.** They change them themselves. What-if runs use an
  in-memory copy: `st.save_settings = None` on an `AppState` before touching `st.settings`.
- **The repo is public.** Never commit or push anything personal: no email address, no ESI
  client ID or secret, nothing from `config/config.yaml` or `data/`.

## Git

- Work on a branch (currently `weekly-slot-plan`, draft PR #1), never on `main`.
- Commit each finished step once `make check` passes, one commit per step, with the GitHub
  noreply address:
  `git -c user.email=262031244+Crushim92@users.noreply.github.com commit ...`
  (rebases also need `-c user.name=Crushim92` so the committer is noreply too).
- Never push `main` or merge without asking. Push a branch only when the user agrees.
- Before any push, check that every new commit's author and committer email is the noreply
  address, and that `git diff main...HEAD | grep -iE "eat_|gmail|<client id prefix>"` finds
  nothing (test names containing "beat_" are known false matches).

## Checking work

- `make check` runs ruff, mypy and pytest; it must pass before every commit.
- Lint with `ruff check --fix -q src tests; ruff format -q src tests`, never on `.`:
  `.claude/worktrees` holds agent worktrees that must not be touched.
- Ruff flags the `×` sign in tests (RUF001): add `# noqa: RUF001`.
- No test makes a real network call.
- For changes to the planner, scheduler or weekly allocator, also check against the real data:
  `make check-real-save` before the change, `make check-real` after it (about a minute each).
  Say what changed and why. Save again over a worse result only when the user agrees.
- To see a change in the app, restart the server (`.venv/bin/industrytool serve`, port 8000).
  The weekly page sizes its candidates for about 40 s after a start.

## Code

- `engine/` is pure calculation: plain data in, results out, no I/O.
- Money is `Decimal`, never `float`.
- Game constants live in `config/game.yaml`, each with its source; don't hard-code them.
- Database changes go through a numbered migration (`PRAGMA user_version`). Back up
  `data/industrytool.sqlite3` before running a new one against the real database.

## Character data and security

- EVE logins use PKCE: the client secret is never needed, stored or used.
- Scopes are read-only. Tokens stay in the local database; nothing leaves the machine except
  calls to CCP's servers. Don't move this data, or work that needs it, to cloud services.

## UI

- Show ISK in full (10,906,202,542.95), never compact (10.9B).
- Keep the Shipping column in the Items table, even when it's all zero.
- When a page, button or setting changes, update GUIDE.md (the player's guide) to match.
- Write UI text in plain words a player understands; EVE terms are fine, code terms aren't.
