# industrytool plan

## Goal

A local web app that answers one question: **which items are profitable to build right now,
and why.** Given market prices, static data and my own build setup, it costs every buildable
item, including its full component tree, in one searchable, filterable table.

## Scope

In:
- Manufacturing: T1, T2, T3, capitals (including capital components) and supercapitals
- Reactions: the full chain from moon materials to intermediates to composites, plus polymers
- Invention (T2), including decryptors
- Reverse engineering (T3) from relics
- Build or buy at every step of the tree
- Job install costs, sales tax and broker fees
- Market liquidity, from history volume
- Automatic detection and import of new SDE releases

Out:
- Character data and EVE SSO. Skills, blueprint ME/TE and facilities are entered as settings.
- Planetary Interaction planning. PI goods are market inputs, like minerals.
- Stock and inventory tracking, for now (see Later).
- Hosting or multiple users. The app runs on localhost for one person.

## Principles (from README, still binding)

- The engine does no I/O: plain data in, results out.
- Money is `Decimal`.
- Every game constant (SCC surcharge, rig security multipliers, invention formula terms) lives in
  config with a source note. CCP changes these.
- Every result shows the SDE release and the age of the prices it used.
- ESI rules in [ESI.md](ESI.md). SDE rules will go in `SDE.md` (phase 1).

## Architecture

```
src/industrytool/
  esi/        ESI client (exists). Only network code for ESI.
  sde/        SDE release check, download, import into SQLite
  market/     price snapshots, order books, pricing strategies, history, cost indices
  engine/     PURE: materials, time, job cost, build tree, build/buy, invention, RE, fees
  catalog/    the list of buildable items, their filters, and costing every row
  store/      SQLite (WAL) schema, versioned migrations, repositories
  jobs/       in-process background refresh (SDE, prices, orders, history)
  web/        FastAPI + Jinja2 + htmx, served on 127.0.0.1
```

Stack additions: `fastapi`, `uvicorn`, `jinja2`, and htmx (one vendored static file). There is no
JS build step.

Data flow: `jobs` refresh `store` from `sde` and `market`. The web layer loads a snapshot
(static data, prices and settings) from `store`, passes it to `engine` or `catalog`, and renders
the result.

## SDE: source and update detection

Verified against CCP docs on 2026-12-16 (https://developers.eveonline.com/docs/services/static-data/):

- Served from `https://sde.evetech.net/`, not ESI, and not affected by downtime. Gzip on transfer.
- `GET /tranquility/latest/` redirects to the current release. The JSON has `release` (for
  example `20261216T110833Z`), `buildNumber`, `releaseDate`, and `tables`. Each table has a
  `version` hash and a `jsonl.url`.
- **Key releases by `release`, not `buildNumber`**: several releases can share one build.
- Per-table `version` changes only when that table's data changes, so we download only the
  changed tables.
- `_changes.jsonl` lists what changed since the previous release. `_schemaChangelog.jsonl` lists
  schema changes.
- ETag / `If-None-Match` is supported on every resource.
- Only the current and previous releases are kept. Always pin a download to the release URL
  returned by `latest/`, so a mid-download release cannot mix files.

Update process:
1. Check `latest/` on startup and then every N hours, using the ETag. Schedule each check
   relative to when the last one finished.
2. If `release` differs from the stored one, download the changed tables (`version` differs) from
   the pinned release URL.
3. Import into staging tables, validate (row counts, required tables present, records parse
   against our models), then swap in one transaction. A failed import leaves the old data live.
4. Record the release, build and date, and keep the `_changes` summary. The UI shows "SDE
   updated to X" and flags blueprints whose data changed.
5. On a `_schemaChangelog` entry for a table we use, stop the import and report it. Don't guess.

Tables needed (exact usage to confirm during phase 1): `types`, `groups`, `categories`,
`metaGroups`, `marketGroups`, `blueprints`, `typeDogma`, `dogmaAttributes`,
`industryActivities`, `industryModifierSources`, `industryTargetFilters`,
`industryInstallationTypes`, `mapSolarSystems`, `mapRegions`, `npcStations`.
Structure and rig bonuses should come from `industryModifierSources` / `industryTargetFilters`
plus dogma, not hand-written tables, if those tables hold what they appear to.

## Market data (ESI)

| Data | Endpoint | Refresh | Used for |
|---|---|---|---|
| Adjusted/average prices | `/markets/prices/` | per Expires | Estimated item value (job cost) |
| System cost indices | `/industry/systems/` | per Expires | Job cost |
| Order book, hub region | `/markets/{region}/orders/` | per Expires | Buy/sell prices, depth |
| History | `/markets/{region}/history/` | daily | Volume and liquidity, price trends |

- **System cost indices:** `/industry/systems/` returns, for each solar system, an index per
  activity (manufacturing, reaction, invention, copying, ME and TE research). Store the whole
  list with its fetch time. Each manufacturing profile names a system per activity, and the job
  cost uses that system's index for that activity. The UI shows the index next to the system
  name and its age, with a system picker that can sort by index. Verify the activity names and
  what the endpoint returns for systems with no industry activity.
- The default hub is Jita 4-4 (The Forge, station 60003760). Hubs can be configured.
- Pricing strategies: lowest sell, highest buy, a percentile, or a price that walks the book
  for the quantity needed. Inputs and outputs choose a strategy separately.
- History is limited to 100 req/min/IP and needs its own throttle. Fetch it lazily, giving
  priority to items that look profitable, and cache it for a day.
- Check the order endpoint's pagination type (X-Pages or cursor) against the live spec.

## Engine

All formulas are tested against numbers from the in-game industry window (golden tests). The
constants are in config.

- **Materials:** per-run quantity from base quantity, blueprint ME, structure role bonus, and rig
  bonus × security multiplier. Apply the minimum of 1 per run and round as the game does.
- **Time:** base time with blueprint TE, skills, structure and rigs.
- **Job install cost:** estimated item value (adjusted prices × base quantities) ×
  (system cost index × structure modifiers + facility tax + SCC surcharge).
- **Reactions:** the same model without ME/TE. Reaction rigs and Tatara bonuses apply.
- **Invention:** chance = base × skill terms × decryptor modifier. The cost per successful run
  includes the copy job, datacores, decryptor and the invention job cost. The resulting
  blueprint copy's ME/TE and runs come from the decryptor. The engine evaluates every decryptor
  and picks the best (or one I choose).
- **Reverse engineering:** relic type (intact, malfunctioning, wrecked) × decryptor, the same way.
- **Capitals:** facility rules limit where each class can be built (XL ship rigs; supercapitals
  only in sovereignty null in a Sotiyo). A product with no valid facility in my settings is shown
  as "no facility", not as zero profit.
- **Build tree:** recursive over manufacturing and reactions. At each step, build or buy,
  whichever is cheaper. Working bottom-up, this is optimal for a tree. Each step can be forced
  to build or buy. Batch runs of sub-components across the whole tree, and count leftover
  material as cost or as value at market price (configurable).
- **Selling:** sales tax and broker fee from the settings. Choose instant sale to buy orders or
  a listed sell order.
- **Outputs per product:** unit cost, unit sale price, profit, margin, profit per hour of job
  time, capital needed, and leftover materials.

## Settings (replace character data)

- **Skills:** default all level V, with per-skill overrides.
- **Facilities:** named profiles (structure type, rigs, system, facility tax), and which profile
  each activity or product group uses.
- **Blueprints:** T1 defaults to ME10/TE20 with per-item overrides. T2 and T3 come from
  invention or reverse engineering. Blueprint purchase price is ignored (optional amortisation
  later).
- **Market:** hub, strategies for inputs and outputs, and fees.

## Main view: the item table

The app is built around one searchable, filterable table of every item that can be built, not a
separate ranking page. Each row is one item costed with the current settings; expand it to see its
build tree.

**Search and filters (top bar):**
- Free-text search on name, group and category.
- Category checkboxes: ships, modules, charges, drones, rigs, structures, reactions, boosters,
  components, implants, deployables, misc.
- Tech level (I / II / III), faction and storyline, and size (S / M / L / XL / capital).
- Favorites only, blacklist (hidden), whitelist (only these).
- Advanced filters: minimum demand per day, maximum days of supply, minimum profit and ROI,
  maximum cost, profit per hour.

**Controls (top bar, apply to every row):**
- Manufacturing profile (named set of facilities, rigs, system and tax).
- Skills profile.
- Decryptor for T2 (fixed, or "optimal" = best per item).
- Relic type and decryptor for T3.
- Buy price and sell price source (for example Jita buy, Jita sell, or a percentile).
- Custom price overrides on or off.
- **Refresh prices** button: fetches prices, cost indices and hub orders now, within ESI's
  `Expires` rules (anything not yet expired is served from cache). Shows the price age.

**Columns** (sortable; choose which to show):
Name, task, duration, demand/day, days of supply, quantity, runs, ROI, cost, shipping, revenue,
sales tax, profit, ISK/hour, ISK/m³, ME, TE, group, category. Quantity, runs, ME and TE can be
edited per row and are remembered per item.

**Expanded row: the cost tree.** Every component with its quantity, price source and build or buy
choice, each overridable. Also the invention or RE options compared side by side, and the market
for the item: hub orders (sell and buy), 180-day high, volume, and average price.

**Shopping list.** For the checked rows: total materials to buy after build/buy decisions, copyable
in the in-game multibuy format.

**Sanity flags, not silent numbers.** A row whose input has no market price, whose blueprint
cannot be obtained (for example special-edition ships), or whose product has no market is marked
and kept out of sorting by default. It never shows a huge ROI from a missing cost.

**Speed.** Changing a setting recomputes every row. Target: the full table in under a couple of
seconds. If needed, cache subtree costs per data snapshot and settings hash.

**Liquidity.** Demand/day and days of supply come from region history (daily) and the hub order
book. History is fetched lazily under the 100/min limit, starting with favorites and rows that
look profitable. Rows show "loading" until their history arrives.

## Other pages

- **Settings:** manufacturing profiles, skills profiles, per-item blueprint ME/TE, custom prices,
  fees, shipping (ISK per m³ plus collateral %), favorites, blacklist and whitelist.
- **Data:** SDE release and changes, age of each dataset, refresh buttons, ESI error and rate
  status.

## Phases

0. **Foundation fixes.** First commit; CI running `make check`.
   - The `get_all_pages` retry must actually refetch (today it rereads cached pages).
   - Honour `X-ESI-Error-Limit-Remain/Reset` and `420`.
   - Parse `Retry-After` in both formats, and guard the `X-Ratelimit-Remaining` parse.
   - Raise a clear error on a 304 with no cached copy.
   - Add SQLite migrations, logging, and an app entry point.
1. **SDE.** Release check, changed-table download, staged import and swap, `SDE.md`, and type
   search.
2. **Engine: manufacturing and reactions.** Materials, time, job cost, build tree, build/buy,
   fees, shipping and sanity flags. It needs SDE blueprints but no live prices: tests feed in
   the prices and indices shown in the in-game screenshots, and must match the game exactly
   (see Reference cases).
3. **Market data.** Prices, cost indices, hub orders, history throttle, pricing strategies, and
   the background refresh job.
4. **Item table v1.** Search, category and tech filters, sortable columns, expandable cost tree,
   settings and data pages. Covers T1, capitals and reactions.
5. **Invention and reverse engineering.** T2 and T3 in the engine and the table, with decryptor
   and relic controls.
6. **Liquidity and advanced filters.** Demand/day, days of supply, history, and the advanced
   filters that use them.
7. **Workflow.** Favorites, blacklist and whitelist, custom prices, per-row overrides, shopping
   list, and SDE-change flags on affected items.

### Later

8. **Stockpiles and the build planner.** Decided with the user on 2026-12-19. Built
   2026-12-20 (engine/plan.py, catalog/planning.py, stock/, the Stock and Plan pages).
   Job run limits (EVE University wiki): originals and reaction formulas have no cap on runs
   per job; a copy's job is limited to the copy's runs, so invented copies split the work.

   **Stockpiles, one per build site.** Each facility in settings (e.g. the Tatara and the
   Sotiyo) has its own stockpile. You paste a hangar into a site's stockpile to replace it or
   add to it. Accepted formats: the hangar list view copy (tab-separated, blank quantity = 1),
   `Name 123`, `Name x 123`, `123 x Name`, and Multibuy text. Quantities may use `,` `.` space
   or `'` as thousands separators. The same item on several lines is summed. Lines that aren't
   recognised, and blueprints, are listed back rather than dropped silently. Stored in the app
   database (new migration), with each item valued at current prices.

   **Planner.** You give an item and a number of units. The planner works top-down through
   the build chain:
   - Shared components are pooled into one requirement per item across the whole tree.
   - At each item, stock is used first, and only the shortfall is built or bought. Composites
     in stock mean no reaction and no goo for them; partial stock means only the shortfall
     is reacted, rounded up to whole runs.
   - Build or buy for the shortfall follows the current price-based choice and the
     force-build/buy settings. An option builds every component that can be built.
   - Materials are rounded per job, as the game does. Invented copies split the work into
     one job per copy.
   - Finished units of the item being planned are never taken from stock.
   - Blueprints: you own the originals or copies of every T1 item, component and reaction
     formula, at the ME/TE in settings, so the planner never flags "not owned". T2
     blueprints are always invented, and their datacores and decryptors go on the supply
     list (from stock first).

   **Stock and site.** Each job runs at the facility settings choose for it, e.g. reactions
   at the Tatara and manufacturing at the Sotiyo. Stock is used from that job's own site
   first, then from other sites; anything that has to be moved shows on a haul list ("move
   4,000 Titanium Carbide from Tatara to Sotiyo"). Products of a job at one site that feed a
   job at another site show there too. The buy list is split by the site where each item is
   used.

   **Invention margin.** The number of attempts is set so that all needed copies succeed with
   a set probability (default 90%, editable), using the binomial distribution, not just the
   expected value. The plan shows both the expected and the planned number of attempts.
   Datacores and decryptors for the planned attempts come from stock first.

   **Plan page.** Shows:
   - a summary: cash to spend (purchases plus all job fees), market value of the stock used,
     revenue and fees, and profit both in cash and including stock at market value;
   - the build order (reactions, then components, then the final item), each step with site,
     runs, number of jobs, ME/TE, time and fee;
   - invention: copies, chance, expected and planned attempts, decryptor, fees and time;
   - stock used per site, the haul list, the buy list per site (with Multibuy text), and
     leftovers from batch rounding.
   It opens from the menu, or from "Plan this build" in any item's row.

   **Tests.** Hand-worked cases: stock covering a component skips its whole sub-tree; partial
   stock; pooling across branches; per-job rounding with 1-run copies; the invention margin
   (attempts from the binomial); stock taken from the right site and the haul list; and
   parsing of every paste format, including bad lines.

   **Projects (decided 2026-12-20).** A project is several items planned together, e.g.
   Basilisks and Scimitars, each with its own number of units and decryptor (or "best
   profit"). One plan covers the whole project: shared components are pooled, stock is
   shared out across it, and there is one haul list and one buy list per site. Projects are
   saved; the most recently changed one is current. The item table gets "+ Plan" on each row
   and "Add checked to plan" (replacing "Shopping list for checked"); the expanded row's
   button adds to the current project. Units are set by hand on the plan page (defaulting to
   the row's quantity). Invented copies whose runs aren't all used (an 8-run copy used for 4
   ships) show their unused runs and ME/TE as a leftover, and the whole invention cost is
   charged to the project. Profit is shown for the project as a whole, since pooled jobs
   and stock can't be split between items exactly; revenue is shown per item. Built
   2026-12-20.

   **Later still.** An "I built it" button (take used stock off, add products and leftovers),
   blueprints from the paste (owned copies with their ME/TE), and reading assets through ESI
   in place of pasting (needs EVE SSO).

9. **Weekly slot plan.** Decided with the user on 2026-12-22. Goal: given slots per activity,
   a capital limit and a 7-day cycle, suggest a steady weekly operation that maximises profit
   and can actually be run and sold, then change it slowly over time. The chosen builds go to
   the existing Plan page for buy lists, build order and hauls.

   Decisions:
   - All skills at V until characters come in through ESI (needs EVE SSO). Until then slots
     are entered as counts per activity, optionally per character, without per-character
     skills.
   - Products are sold on Jita sell orders. The key number is days to sell at our share of
     daily volume. Order-book depth matters mainly for buying inputs at this scale.
   - Steady state, changed slowly: a saved weekly plan is the standing operation. Each week
     the allocator starts from it and suggests a short diff (drop, add, change batches), with
     a limit on changes per week. The first plan is built from scratch.
   - Selection is greedy then local search (no LP solver): rank batches by profit per unit
     of the scarcest resource, add them under market caps, check the whole set with the real
     pooled planner and the scheduler, then keep small swaps that raise profit and still fit.
     A linear program would need fixed per-unit profit and slot use, which pooling, per-job
     rounding and build-or-buy at scale break.

   Why not simpler: profit is not linear in units (pooling, rounding, invented copies' runs,
   build or buy flips at scale); slots are discrete jobs with precedence (copy, invention,
   manufacturing; reaction, component, hull), not a pool of hours; capital is tied up across
   the pipeline, including goods still on the market, so the limit is peak working capital,
   not one week's spend.

   - **A. Batch metrics** (Items table). A batch is one natural unit of production: one
     invented copy's runs (T2), otherwise one job of the item. Through the pooled planner:
     slot-days per activity (manufacturing, reaction, copying, invention; copy and invention
     split), cash per batch, lead time (longest chain), capital-days (cash x days held), and
     profit per slot-day for a chosen scarce activity. ISK/hour stays, labelled as counting
     the final job only.
     Built 2026-12-22 (engine/slots.py; Slot-days, ISK/slot-day, Lead time and ROI/day
     columns), with four simplifications: metrics use each row's runs, not a separate batch
     (a second costing pass would double table time, and the ratios barely move with runs;
     batches come with D); ISK/slot-day sums all slot kinds (the scarce activity needs slot
     counts, so it comes with C or D); only the item's own invention is counted, not invented
     components; lead time follows the tree's job times, so jobs the planner would split
     show a little long. ROI/day leaves out time to sell until B.
   - **B. History and depth.** Region history (own 100/min throttle, cached a day, lazy,
     profitable rows first): average units sold per day and a trend. Hub order price levels
     stored (new migration). Inputs priced by walking the sell orders at the planned
     quantity; days to sell = units / (share x daily volume), share a setting (default 15%, 5% since
     2026-12-24).
     Built 2026-12-22 in four steps: B1 history (market/history.py, Data page button, Sold/day
     column; fetching is manual, like price refresh, so the app never calls ESI unasked);
     B2 sell price levels stored at each refresh (cheapest 100 per item); B3 the Plan page
     walks the book for its purchases (engine/depth.py; build-or-buy still uses the cheapest
     price, since quantity-dependent prices through the whole engine would be a large,
     risky change; only what the plan buys is repriced); B4 market share setting, Days to
     sell in the table and the Plan page, and ROI/day over lead time plus days to sell.
   - **C. Slots and scheduler.** Slots per activity (and per character later). Discrete jobs
     placed with precedence, longest chain first, earliest free slot; jobs over the max job
     length split. Simulated for about 4 repeated weeks; week 3 onwards reports slot use per
     activity, weekly output and peak working capital. A Schedule section on the Plan page.
     Built 2026-12-22: C1 slot totals and cycle length in Settings (default 11 each, 7 days);
     C2 engine/schedule.py (event-driven, longest chain first, 4 repeated batches, slot use
     over the third cycle); C3 engine/plan_schedule.py (plan steps keep each job's time and
     the recipe's inputs; a step waits for all of its inputs' jobs, so batch times are a
     little long; one copy job per invented item, one job per attempt); C4 the Plan page's
     Schedule section: keeps up or not, load and busy share per slot kind, batch time, peak
     ISK tied up (batches out at once x ISK per batch, out until the last item is sold).
   - **D. Weekly allocator page.** Inputs: slots, peak capital, cycle length, market share
     cap, max capital share per item, candidate filters. Output: batches per item, slot use,
     peak capital, weekly profit, market share, and as a diff against the standing plan.
     "Send to Plan" fills a project.
     Built 2026-12-22: D1 engine/allocate.py (greedy by profit per scarcity-weighted
     slot-day, bounded by market share, ISK, item share and slots; "Limited by" says which);
     D2 candidates from the Items table (needs market history; capital held for lead time
     plus one cycle) and a Weekly section in Settings (capital 20b, item share 25%, 3
     changes); D3 the Weekly page checks the pick with the real planner and scheduler and
     cuts it until it fits (at most 4 rounds; 6 since item 10), then "Replace the standing plan" saves it as a
     project; D4 the standing plan's diff: at most N item changes (singles, then pairs) that
     move it furthest towards the best plan, checked the same way, and "Apply these changes".
     Not yet: swap-based local search beyond the diff, candidate filters, per-character
     slots. Nothing here has been checked against live ESI data yet.

   Out of scope: reading jobs or assets (needs SSO), price prediction, supercapitals.

10. **A standing T2 operation that rotates what doesn't sell.** Decided with the user on
    2026-12-24, after research on their real data (10 characters, 100 slots of each kind,
    20b ISK, 300 ISK/m3 hauling each way, Jita sell orders). Findings that shape it: ISK
    is the limit, not slots (peak ISK runs about 4x a week's spend); each item is sold at
    5% of its weekly Jita sales (the market share default is now 5%), so a setup is about
    a dozen T2 modules and ships; items worth fewer than ~4M per job cost more clicks than
    they earn; building the components and composites while buying the reaction products
    below them keeps about 16 reactions for a little less profit.

    Steps, in this order (the user chose to defer the manual parts to character login):
    1. **The Weekly page picks like the research.** Built 2026-12-24: market screen
       (market/signals.py: price over its 30-day average, days of supply listed, days
       traded, sales trend) and a minimum profit per job for invented items, each a
       setting; rigs left out; "buy intermediate materials" saves the build/buy choices
       on the standing project. The item table costs one unit, which misses a week's
       costs (thin sell orders for inputs, hauling), so each candidate is planned again at
       its weekly size in a background job and the Weekly page uses those numbers; when
       the real peak ISK is over the estimate, items' ISK is rescaled and the plan picked
       again instead of shrinking every item. On the user's data it picks 14 items making
       about 2.2b a week on 19b, close to the research's 2.3b on 19.8b.
    2. **Health check** on each standing item from the market signals: OK, watch, or
       rotate out, with the reason. Built 2026-12-24 (market/signals.health; a table on
       the Weekly page). Limits for leaving are looser than the screen for entering, so
       items don't flip week to week: watch at price 10% under its average, sales under
       70%, 12 days listed, traded under 20 days, or over 15 close sellers; rotate out at
       20% under, 50%, 20 days, under 10 days, or losing money at its weekly size.
    3. **Rotation**: rotating an item out benches it for some weeks; the weekly changes
       replace it, preferring items that use components and reactions already run.
       Built 2026-12-24: "Rotate out" on each standing item removes it from the standing
       project and benches it (Settings: weeks, default 4; the dates live in the weekly
       settings); benched items are left out of suggestions and listed with "Allow again
       now". With a standing plan, the allocator ranks each candidate down by 10% per
       component or composite the plan doesn't already build (a ranking weight, not a
       profit change), so changes keep the same chains running.
    4. **Weekly routine view**: what to start on reaction day, invention day and each
       build day, what to buy and what to sell. Built 2026-12-24 (engine/routine.py,
       the Routine page): the scheduler's steady state already overlaps several weekly
       batches, so the routine is the jobs that start in one settled cycle, grouped by
       day, slot kind and item, with runs per job and job length. Long chains are
       simulated for more cycles so the measured one has every stage. Buying stays on
       the Plan page (multibuy, hauls); the Routine page links to it and lists sales.
    5. **Character login (EVE SSO)**, then unsold tracking and "Week done" (leftovers into
       stock) from the characters' orders, jobs and assets. Both character and
       corporation scopes, read only; tokens stay in the local database.
       - 5a, login: built 2026-12-24 (esi/sso.py, store/character_store.py, the
         Characters page). PKCE with the client ID only; tokens checked against CCP's
         published keys, issuer and audience.
       - 5b, reading with a login: built 2026-12-24 (esi/characters.py). Access tokens
         in memory, renewed from the stored refresh token; a refused login is marked
         "log in again". The check reads each character's corporation and roles, and the
         Characters page shows who can do each corporation read (a Director counts for
         every role: to confirm against a real corporation read in 5c).
       - 5c, readers: built 2026-12-24 (esi/character_data.py, store/snapshot_store.py).
         Orders, jobs (with completed), assets, skills, blueprints and wallet
         transactions per character; the same but skills per corporation, through the
         first character whose roles allow each. Saved as ESI sends them; a failed read
         keeps the last good copy. Corporation jobs include every member's: filter by
         installer_id to the user's characters when using them.

    6. **Using character data** (planned 2026-12-24; the user sells through a mix of
       personal and corporation orders):
       - 6a, hangars become stock: built 2026-12-24 (stock/assets.py, the Stock page's
         "Hangars in EVE"). Assets roll up to the station or structure they sit in
         (packaged and stacked only); each hangar can feed one build site, whose
         stockpile is then replaced on every read. Station names are public; structure
         names need esi-universe.read_structures.v1, added to the login scopes.
       - 6b, unsold tracking: built 2026-12-24 (market/sales.py, the Weekly page's
         health table). Own and corporation sell orders (corporation orders
         filtered to the user's characters by issued_by; corporation sales counted for
         the standing plan's items only), sold in 7 days, undercut, and weeks of unsold
         stock as a health signal (watch over 2, rotate over 4).
       - 6c, Week done: built 2026-12-24 (stock/jobs.py, the Week page). Jobs finished
         and running per slot kind, made against the standing plan, other output, and
         leftovers at build sites; Week done starts a new week (last 8 kept in
         settings.weekly.week_marks). Running and uncollected jobs' output counts as
         stock at the build site they run in. ESI's job lists say reactions are
         activity 9.

Each phase ends with `make check` passing, then a commit once the user approves it.

## Reference cases (golden tests)

The engine is checked against numbers from the in-game industry window. Each case records the
date, blueprint ME/TE/runs, facility, rigs, system, relevant skills, and every number the window
shows. They live in `tests/golden/` with the screenshots. Cases: an NPC station baseline (runs 1
and 10), the same blueprint in a rigged structure, a T2 build, a capital component, a reaction,
invention with and without a decryptor, a copy job, T3 reverse engineering, and sales tax and
broker fee.

## Game rules: status (checked 2026-12-16)

Confirmed by the EVE University wiki (pages Manufacturing, Invention, Research, Reactions,
Skills:Production, Tech_3_Production, Upwell_structure) or read directly from the SDE:

| Rule | Status | Source |
|---|---|---|
| Job cost = EIV × (SCI × structure bonus + facility tax + SCC 4% + alpha 0.25%); EIV at ME 0, no bonuses | confirmed | wiki Manufacturing |
| NPC facility tax 0.25% | confirmed | wiki Manufacturing |
| Advanced Industry (3%/level) applies to manufacturing, research, copying, invention, not reactions | confirmed | wiki Skills:Production, Manufacturing |
| Reactions skill 4%/level reaction time | confirmed | wiki Reactions |
| Reactions only in Athanor/Tatara, security 0.4 or lower; formulas have no ME/TE | confirmed | wiki Reactions |
| Tatara −25% reaction time, Athanor none | confirmed | SDE (0.75 multiplier); wiki Upwell_structure |
| Structure and rig bonuses, rig high/low/null multipliers | from SDE data | industryModifierSources + hiSec/lowSec/nullSecModifier |
| Invented T2 BPC: ME 2 / TE 4; decryptors change chance, runs, ME, TE | confirmed | wiki Invention |
| Invention and copy job cost based on the final item's manufacturing inputs; copy uses 0.02 × SCI × runs | confirmed | wiki Research |
| Capitals (carrier, dread, FAX, Rorqual) cannot be built in high sec; freighters can, anywhere | confirmed, enforced | wiki Manufacturing |
| Capitals in a structure need a Capital Shipyard: Azbel, Sotiyo, Fortizar, Keepstar only | confirmed, enforced | wiki Manufacturing |
| Supercapitals: Sotiyo with Supercapital Shipyard, owner's sovereignty | confirmed; null sec enforced, sovereignty can't be checked | wiki Manufacturing |
| Wormhole systems use the null-sec rig multiplier | confirmed by user; all J-space systems are below 0.0 in the SDE | user, 2026-12-16 |
| T3 BPCs from relics start at ME 2 / TE 4 (e.g. Tengu) | confirmed by user | user, 2026-12-16 |
| T3 relic chance and runs (Intact 26%/20, Malfunctioning 21%/10, Wrecked 14%/3) | from SDE data, matches wiki | wiki Tech_3_Production |
| Job cost rounded to whole ISK at each step: EIV, SCI part, structure reduction (SCI part only), facility tax, SCC, alpha | adopted | EveGuru decompile notes (WEB_TOOL_HANDOFF.md) |
| Job time: ceil(base × runs), then × multipliers rounded to the nearest second, ties to even | adopted | EveGuru decompile notes |
| Systems ESI doesn't list get a 0.14% cost index | adopted | EveGuru decompile notes |
| Thukker rigs: material bonus in attributeThukkerEngRigMatBonus (2653), checked before the usual attribute | adopted; checked in SDE (Basic Capital Component rig has only 2653) | EveGuru decompile notes, SDE |
| Buying through buy orders pays the broker fee; selling into buy orders pays none | adopted (derived from the input/output price sides) | EveGuru decompile notes |
| Shipping charged on bought materials in (ISK per m³) and on product out | adopted, setting | EveGuru decompile notes |
| Jobs longer than 30 days are split in the planner | adopted, setting (max_job_days, 0 = none) | EveGuru decompile notes |
| Composite reaction inputs are reduced by the reactor rig (L-Set Reactor Efficiency II: 100 Reinforced Carbon Fiber runs need 19,472 Carbon Fiber = 20,000 × 0.9736) | confirmed in game | user, 2026-12-21 |
| Item costs are pooled: shared inputs planned once, runs rounded once, materials per job, surplus charged (not credited); item table = one-item project for every non-invented item (checked on 3,250 real items) | adopted | engine/pooled.py; user chose "charge surplus", 2026-12-21 |
| Systems with 0 < security < 0.05 (13, mostly Aridia) are low sec, not rounded down to null | confirmed by user; EveGuru's 1-decimal rounding not adopted | user, 2026-12-20 |

Still assumed:

- A reverse-engineering job is costed like invention: 2% of the T3 product's EIV per attempt.

Check this against a real job's install cost when convenient.

- Market order pagination type, and whether `X-Compatibility-Date` is required.
