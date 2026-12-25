# How to use The Black Book

The Black Book helps you make ISK by building things in EVE Online. It answers three questions:

1. **What should I build?** It works out the cost and profit of everything you can build.
2. **What do I buy and which jobs do I start?** It gives you a shopping list and a job list.
3. **Did it work?** It shows what you really sold and earned.

You need to know how to start an industry job in EVE. You don't need to know anything about
programming, apart from copying a few commands to install it.

**It can't touch your game.** The app only reads data. It never starts jobs, buys, sells or moves
anything: you do that in EVE, using its lists. It runs on your own computer.

**Contents**

- [Words you'll see](#words-youll-see)
- [Install it (once)](#install-it-once)
- [Set it up (once)](#set-it-up-once)
- [Open it from another computer](#open-it-from-another-computer)
- [Make your first build plan](#make-your-first-build-plan)
- [Your weekly routine](#your-weekly-routine)
- [Build just one thing](#build-just-one-thing)
- [What each page is for](#what-each-page-is-for)
- [When something looks wrong](#when-something-looks-wrong)
- [Privacy, backups and updates](#privacy-backups-and-updates)

## Words you'll see

| Word | What it means |
|---|---|
| **Build plan** | The list of items you build again and again, and how many of each. |
| **Cycle** | How often you start a new round of that list. Normally 7 days. |
| **Batch** | One round of the list, from its first job to its last. A batch can take longer than a cycle, so you often have two running at once. That's normal. |
| **Slot** | One job a character can run at a time. Manufacturing, reactions, and copy & invent have separate slots. |
| **Facility** | A station or structure where you run jobs. |
| **ISK tied up** | ISK you've spent on things that haven't sold yet. |
| **Market share** | How much of an item's daily sales you expect to make yourself. 5% means 1 of every 20 sold. |
| **Project** | Any saved list of items to build. Your build plan is one too. |
| **ME / TE** | A blueprint's material and time research. |

## Install it (once)

You need [Python](https://www.python.org/downloads/) 3.11 or newer, and
[Git](https://git-scm.com/downloads). The app is developed and used on Linux. The Windows and Mac steps
should work but haven't been tested yet: if one fails, please
[tell us](https://github.com/Crushim92/industrytool/issues). On Windows, tick **Add Python to PATH** in Python's installer.

1. Open a terminal (on Windows: **PowerShell**) and run these one at a time.

   Windows:

   ```powershell
   git clone https://github.com/Crushim92/industrytool.git
   cd industrytool
   python -m venv .venv
   .venv\Scripts\pip install -e .
   copy config\config.example.yaml config\config.yaml
   ```

   Linux or Mac:

   ```bash
   git clone https://github.com/Crushim92/industrytool.git
   cd industrytool
   python3 -m venv .venv
   .venv/bin/pip install -e .
   cp config/config.example.yaml config/config.yaml
   ```

2. Open `config/config.yaml` in a text editor (Notepad is fine). Replace `you@example.com` with your
   email address or character name, and save. CCP asks every app to say who is using it.

3. Download the game data and prices. The first time takes a few minutes.

   Windows:

   ```powershell
   .venv\Scripts\industrytool sde update
   .venv\Scripts\industrytool prices
   ```

   Linux or Mac:

   ```bash
   .venv/bin/industrytool sde update
   .venv/bin/industrytool prices
   ```

4. Start the app.

   Windows:

   ```powershell
   .venv\Scripts\industrytool serve
   ```

   Linux or Mac:

   ```bash
   .venv/bin/industrytool serve
   ```

5. Open **http://127.0.0.1:8000** in your browser.

Keep the terminal open while you use the app. Press **Ctrl+C** in it to stop. Next time, go to the
`industrytool` folder and do only steps 4 and 5.

## Set it up (once)

Do this before you trust any number. A new install assumes perfect skills and a Jita station, and
that is probably not you.

### 1. Settings: tell it about you

Open **Settings**, fill in these parts, and press **Save settings** at the bottom.

- **Facilities:** where you build. For each place, enter its structure, rigs, system and tax, and
  tick the activities and ship sizes you use it for. If two places can do the same job, the app
  uses the first one. Reactions need a refinery in low or null sec.
- **Skills:** the level of your skills. Use *Exceptions* for any that differ.
- **Job slots:** the total over all your characters, and how often you log in to start each kind
  of job. Be honest: a slot that finishes while you're away sits empty until you're back.
- **Market:** where you buy and sell, your trade skills, and what hauling costs you.
- **Blueprints:** the usual ME/TE of your blueprints, with exceptions listed by name.
- **Build plan:**
  - **Most ISK tied up** is the most important one. It starts at 20,000,000,000. Set it to what
    you can really afford to have tied up.
  - **Build only these** limits it to the kinds of item you want to make.

You can leave everything else as it is for now. Hold the mouse over a label to see what it does.

### 2. Data: get the sales history

The app needs to know how many of each item really sell. Open **Data** and press
**Fetch history**. Each press covers about 300 items and takes about 4 minutes. Press it a few more
times to cover more items. An item without history can't be put in your build plan.

### 3. Characters: log in (optional, but worth it)

Without a login you can still plan. With one, the app can fill in your skills, slots, blueprints
and stock for you, and the **This week** and **Results** pages work.

Setting it up takes about ten minutes, once. Follow
[Character login in the README](README.md#character-login-optional). Then:

1. On **Characters**, press **Add character** once for each character.
2. On **Settings**, tick **From my logged-in characters** for skills and slots, and
   **Use my characters' blueprint originals**.
3. On **Stock**, choose which facility each of your hangars belongs to.

### 4. Stock: what you already have

Plans use what you own before telling you to buy more. If you logged in and chose your hangars
above, this is done. If not, open the hangar in EVE as a list, press Ctrl+A and Ctrl+C, and paste it
on the **Stock** page. Paste again whenever it has changed a lot.

### 5. Check it against the game

Pick one item you know well on the **Items** page and press **▸** to open it. Compare its
materials, job cost and time with EVE's own industry window. If they don't match, look at your
facilities, skills and ME/TE again. **Do this before you spend real ISK.**

## Open it from another computer

Skip this if you use the app on the computer it runs on.

You can run it on one computer, such as a home server, and open it from another on the same home
network, whatever system that one uses. Start it like this, with your server's own network address
in place of `192.168.1.50`:

```bash
.venv/bin/industrytool serve --host 0.0.0.0 --allow-host 192.168.1.50
```

Then open `http://192.168.1.50:8000` on the other computer. If it doesn't open, the server's
firewall may be blocking port 8000.

- **There is no password.** Anyone on your network can open it, see your data and change your
  settings. Only do this on a network you trust, and never open it to the internet.
- **Add characters on the computer that runs the app,** at `http://127.0.0.1:8000`. EVE sends you
  back to that address after you log in, so it doesn't work from another computer. Once added, they
  show up everywhere.

## Make your first build plan

1. Press **Refresh** at the top of the page if the price age is amber or red.
2. Open **Build plan**. If it says it's still costing items, wait a minute and reload.
3. Look at the suggestion:
   - **profit** is what one cycle should make once everything sells.
   - **spends** is the ISK you need each cycle.
   - **peak ISK tied up** is the most you'll have out at once. You need this much, not only one
     cycle's worth, because you start new batches before the first one has sold.
   - **slots busy** shows how full your slots are.
   - **Limited by** says why it doesn't build more of an item: often its market is full.
4. Don't like something? Change it in **Settings** and come back.
5. Happy? Press **Make this your build plan**. The **Projects** page opens with your shopping list.

**The first few weeks are slower.** You pay for everything at the start, and nothing sells until the
first batch is finished. A new builder can start with a small *Most ISK tied up* and raise it later.

## Your weekly routine

This is for a 7-day cycle. If yours is different, do it once per cycle.

### Once a week

1. **Refresh prices** (button at the top), then **Data → Fetch history**.
2. **Characters → Read again**, or paste your hangars on **Stock**.
3. **Build plan:** check how your items are doing.

   | Status | What to do |
   |---|---|
   | OK | Nothing. |
   | Watch | Keep going, and look again next week. |
   | Rotate out | Its market has turned bad. Press **Rotate out** to stop building it for a few weeks. |

   Below that are **Suggested changes**. If they make sense to you, press
   **Apply these changes**. If not, ignore them: nothing changes until you press.
4. **Projects:** open your build plan and go to **To buy**. Click the box, copy, and paste it into
   **Multibuy** in EVE. The list already leaves out what you have in stock.
5. Haul the materials to your facilities. If things have to move between them, **Hauling** says what.
6. **This week:** press **Week done**, so the app starts counting a new week.

### Each time you log in

1. Deliver your finished jobs in EVE.
2. Open **Daily jobs**, find today, and start the jobs listed. Day 1 is the first day of your cycle.
   Press **By character** to see who should start what (needs logins).
3. Open **This week** and look at **To do**: what to put up for sale, and which sell orders have been
   undercut.

Jobs marked *last cycle's* belong to the batch you started before. Start them as well: they finish it.

**Daily jobs shows a normal week, once everything is running.** In the first weeks some jobs can't
start yet, because the parts for them aren't made. Skip those, and follow **Build order** on the
Projects page.

### Every few weeks

Open **Results** to see what you really earned. One bad week means little: a week when you stock up
looks like a loss, and later sales make up for it. Look at several weeks together.

## Build just one thing

You don't need a build plan for a single build.

1. Open **Projects**, type a name, and press **New project**. Do this first: **+** and
   **Add to plan** on the Items page add to the project you changed last, and that could be your
   build plan.
2. Type the item's name under **Add an item by name**, set how many you want, and press
   **Save and plan**.
3. Work down the page: **To buy**, then **Invention** if there is any, then **Build order** from top
   to bottom.

**Is an item worth building?** Don't look at *Profit* alone. On the Items page, also check:

- **Sold/day:** a big profit is no use if nobody buys it.
- **ROI:** the profit compared with what you spent.
- **ISK/slot-day:** the profit for each day a slot is used, with every step counted. This is the
  fairest way to compare two items when your slots are full.

## What each page is for

| Page | Use it to |
|---|---|
| **This week** | See finished and running jobs, what to list, and what to reprice. |
| **Build plan** | Decide what to build each cycle, and check how your items are selling. |
| **Daily jobs** | See which jobs to start on which day. |
| **Results** | See what you really sold and earned. |
| **Items** | Look up the cost and profit of anything. |
| **Product lines** | Find groups of items that share the same parts, for a simpler operation. |
| **Projects** | Get the shopping list, build order and hauling list. |
| **Stock** | Tell the app what you already have. |
| **Characters** | Log characters in or remove them. |
| **Settings** | Your facilities, skills, slots, market and limits. |
| **Data** | See how old the game data is, and fetch sales history. |

## When something looks wrong

| What you see | What to do |
|---|---|
| The browser can't open the page | The app isn't running. Start it again (step 4 of the install) and keep the terminal open. |
| "No static data yet" or "No prices yet" | Do step 3 of the install. |
| The build plan is empty or very short | Open **Why aren't some items here?** on that page. Most often you need to fetch more history on **Data**, or *Build only these* in Settings is too strict. |
| An item makes a huge profit | Be careful: it's often a price nobody pays. Check *Sold/day* and *On market*, and look at the market in EVE. |
| A red **!** next to an item | Something about it is missing or unsure. Hold the mouse over it to see what. |
| "Your slots can't keep up" | You're planning more than your slots can build. Plan fewer units, or check your slots in Settings. |
| The list says to buy things you have | Your stock is out of date, or that hangar isn't matched to a facility on **Stock**. After *Read again*, EVE's own list can be up to an hour old. |
| A character says "log in again" | Press **Add character** and log in with it once more. |
| Corporation data is missing | One of your characters needs the right role. **Characters** shows which. |
| The costs don't match EVE | Check the facility, its rigs and tax, your skills, and the blueprint's ME/TE. |

**Profits are estimates.** Prices move, other people undercut you, and invention is partly luck. The
app plans on today's prices and average luck.

## Privacy, backups and updates

- **Your data stays with you.** It's in the `data` folder on your computer. The app only talks to
  CCP's servers.
- **Never share the `data` folder or `config/config.yaml`.** `data` contains your EVE logins.
- **To remove a character,** press **Remove** on the Characters page. To cut the app off completely,
  also remove it on
  [EVE's third-party applications page](https://community.eveonline.com/support/third-party-applications/).
- **To make a backup,** stop the app and copy the `data` folder somewhere safe and private.
- **To update,** stop the app, make a backup, and run these in the `industrytool` folder. Then start
  it again:

  ```
  git pull
  .venv/bin/pip install -e .
  ```

  On Windows, the second line is `.venv\Scripts\pip install -e .`
