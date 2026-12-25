# The Black Book (Black Omega Security)

(Python package and CLI: `industrytool`.)

A local web app for EVE Online industry. It works out the full build tree, job costs and profit of
every buildable item, using live Jita prices and your own facilities, skills and blueprints.
Then it plans builds from your stockpiles.

**New here? Read the [player's guide](GUIDE.md):** how to set it up and use it, step by step.

- **Items:** one searchable, sortable table of every item that can be built: cost, revenue, fees,
  profit, ROI and ISK/hour. Expand a row to see its build tree, with build-or-buy at every step.
- **Covers:** T1, T2 (invention with decryptors), T3 (reverse engineering), capitals and
  components, and every reaction from moon goo to composites.
- **This week:** jobs finished and running, output against your build plan, what to list and
  reprice, and what's left over. **Week done** starts the next week.
- **Build plan:** suggests an operation that fits your ISK and job slots, and shows how
  each item's market (and your own sales) is doing, so items can be rotated out.
- **Daily jobs:** what to start on each day of the week once the operation is running, by slot
  or by character: each job goes to a logged-in character with a free slot and the blueprint's
  skills, invention to your best inventor, each character at one facility where possible.
- **Results:** what your characters' wallets say you made each week (sales, purchases, broker
  fees, sales tax, job fees, contracts, net), and each item's sales against the build plan's
  forecast. Needs a character login; the history grows beyond EVE's 30 days while the app runs.
- **Product lines:** groups of items that share components and reactions.
- **Projects:** pick items and units. It pools shared components, uses stock first, and lists the
  build order, invention attempts, a buy list (Multibuy format) and a haul list per facility.
- **Stock:** paste a hangar per facility, or take it from your characters' hangars in EVE.
- **Characters:** optional EVE login, read only, for jobs, orders, assets, skills, blueprints and
  wallets, of the characters and their corporations.

It runs on your own machine (127.0.0.1). Without an EVE login, skills, slots, facilities and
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

## Character login (optional)

Logging characters in lets the app read their industry jobs, market orders, assets, skills,
blueprints and wallet transactions and journal, and their corporation's where their roles allow. It only
reads; it can't change anything in the game.

1. At https://developers.eveonline.com/ go to **Applications**, then **Create New Application**.
   Connection type: **Authentication & API Access**. Callback URL:
   `http://127.0.0.1:8000/sso/callback`. Tick these scopes and no others:

   ```
   esi-markets.read_character_orders.v1      esi-markets.read_corporation_orders.v1
   esi-industry.read_character_jobs.v1       esi-industry.read_corporation_jobs.v1
   esi-assets.read_assets.v1                 esi-assets.read_corporation_assets.v1
   esi-skills.read_skills.v1                 esi-corporations.read_blueprints.v1
   esi-characters.read_blueprints.v1         esi-wallet.read_corporation_wallets.v1
   esi-wallet.read_character_wallet.v1       esi-characters.read_corporation_roles.v1
   esi-universe.read_structures.v1
   ```

2. Copy the app's **Client ID** into `config/config.yaml` under `sso: client_id:` and restart.
   The app logs in with PKCE, so it never needs the client secret: don't put it anywhere.
3. On the **Characters** page, click **Add character** once per character.
4. On the **Stock** page, choose which hangars count as each facility's stock. On the **Settings**
   page, tick "from my characters" for skills, slots and blueprints if you want those too.

Corporation data needs an in-game role as well: Accountant or Trader for market orders,
Factory_Manager for industry jobs, Director for assets and blueprints, Accountant or
Junior_Accountant for wallets. One character with the role covers the whole corporation; the
Characters page shows who can read what.

Logins are kept in the local database (`data/`, readable only by your user) and used only to
call EVE's servers. Characters are read every hour while the app runs. To cut the app off,
remove the character on the Characters page and revoke it at
https://community.eveonline.com/support/third-party-applications/. Wallet history already
stored for the Results page stays when a character is removed.

## Command line

```bash
.venv/bin/industrytool cost "Hound" --runs 10 --depth 2   # cost tree and profit of one item
.venv/bin/industrytool sde status                         # SDE release in use
```

## Development

```bash
make check            # ruff, mypy and pytest; run before every commit
make check-real-save  # save the build plan's results on a frozen copy of your data
make check-real       # after a code change: compare with what was saved
```

`check-real` fails when the plan's profit, batch time, ISK, slot use or a page's loading
time got worse than its limit (see `realcheck.py`). It takes about a minute. The copy is in
`data/check`, never committed, and holds no login tokens. When a change was meant, save again.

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
