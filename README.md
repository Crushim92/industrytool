# The Black Book (Black Omega Security)

(Python package and CLI: `industrytool`.)

A local web app for EVE Online industry. It works out the full build tree, job costs and profit of
every buildable item, using live Jita prices and your own facilities, skills and blueprints.
Then it plans builds from your stockpiles.

- **Items:** one searchable, sortable table of every item that can be built: cost, revenue, fees,
  profit, ROI and ISK/hour. Expand a row to see its build tree, with build-or-buy at every step.
- **Covers:** T1, T2 (invention with decryptors), T3 (reverse engineering), capitals and
  components, and every reaction from moon goo to composites.
- **Plan:** pick items and units. It pools shared components, uses stock first, and lists the
  build order, invention attempts, a buy list (Multibuy format) and a haul list per build site.
- **Stock:** paste a hangar per build site.

It runs on your own machine (127.0.0.1) and doesn't need an EVE login. Skills, facilities and
blueprint ME/TE are entered on the Settings page.

**Status:** working test version. Check a build in the in-game industry window before committing
ISK to it.

## Requirements

- Python 3.11 or newer
- An internet connection for the first data download (CCP's static data and ESI)

## Setup

```bash
git clone https://github.com/Crushim92/industrytool.git
cd industrytool
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp config/config.example.yaml config/config.yaml
```

Edit `config/config.yaml` and set `esi.contact`. CCP asks every app that calls ESI to identify
itself. Use an email address or your character name.

## First run

```bash
.venv/bin/industrytool sde update    # download and import the static data (SDE)
.venv/bin/industrytool prices        # fetch prices, cost indices and Jita orders from ESI
.venv/bin/industrytool serve         # start the app
```

Open http://127.0.0.1:8000. Before trusting the numbers:

1. **Settings:** add your build facilities (structure, rigs, system, tax, and which activities
   each one runs) and set your skills. By default it assumes all skills at V and a Jita NPC
   station, which can't run reactions.
2. **Items:** use **Refresh prices** when the price age shown at the top turns amber or red (1 h / 6 h old).
3. **Data:** shows the SDE release and the age of each data set, and checks for SDE updates.
   **Fetch history** there fills the Sold/day column (units sold per day, from ESI market history)
   for the most promising items. It runs in the background within CCP's rate limit.

Data is stored in `data/`, and your config in `config/config.yaml`. Neither is committed.

## Command line

```bash
.venv/bin/industrytool cost "Hound" --runs 10 --depth 2   # cost tree and profit of one item
.venv/bin/industrytool sde status                         # SDE release in use
```

## Development

```bash
make check     # ruff, mypy and pytest; run before every commit
```

```
config/           config.example.yaml (copy to config.yaml); game.yaml: game constants with sources
src/industrytool/
  esi/            ESI client: cache, rate limits, error budget (the only ESI network code)
  sde/            SDE release check, download and import into SQLite
  market/         prices, cost indices and order books
  engine/         pure calculations: materials, time, job cost, build tree, invention, planner
  catalog/        the item list, settings and facilities, costing every row
  stock/          hangar paste parser
  store/          SQLite schema, migrations, settings, stock and projects
  web/            FastAPI + Jinja2 + htmx UI
tests/            no test makes a real network call
```

Principles:

- The calculation engine does no I/O: it takes plain data and returns results.
- Money is `Decimal`, never `float`.
- Game constants live in `config/game.yaml`, each with its source, and are not hard-coded.

See [PLAN.md](PLAN.md) for the design and the game rules it follows, and [ESI.md](ESI.md) for the
ESI rules.
