# Recipeinator

Recipeinator is a local-first recipe manager for a household collection. It turns a folder of
recipes in mixed formats into consistent Markdown, loads those recipes into a local SQLite
database, and serves a small web app for finding, scaling, printing, rating, and downloading
recipes as PDFs. It can also track how often a recipe is made, list the most-made recipes, keep
recipe pictures, optionally sync recipe metadata with a Google Sheet, and optionally use an AI
provider as a fallback when deterministic parsing is incomplete. A recipe page also offers Cook
mode, an Original / Metric / US display toggle, and a Conversion note and Origin box for converted
recipes. The web app also has a shopping list (`/shopping`), a **What can I make?** page
(`/pantry`), a weekly meal plan (`/plan`), and **Suggestions** (`/suggest`).

For everyday use — finding and scaling a recipe, printing, rating, **Made it**, the **Top 10**,
same-name versions, and downloading a PDF — see the
[plain-language user guide](docs/user-guide.md). For step-by-step tasks with screenshots (adding
recipes, cooking mode, the weekly menu and shopping list, prices, pantry, backups), see
[How to use Recipeinator](docs/how-to-use.md).


## Screenshots

Sample data only. See [How to use Recipeinator](docs/how-to-use.md) for the full visual tour.

![Recipe list](docs/images/01-recipe-list.png)

![A recipe page](docs/images/02-recipe-page.png)

![The menu](docs/images/03-recipe-menu.png)

## Install with a Python venv

Recipeinator needs Python 3.12 or newer. It is early software (pre-alpha): keep backups.

```bash
git clone https://github.com/Ryfter/recipeinator-core.git
cd recipeinator-core
```

 Create a virtual environment and install the project
into it:

```bash
# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate

# Windows (PowerShell/Command Prompt)
# python -m venv .venv
# .venv\Scripts\activate

python -m pip install --upgrade pip
python -m pip install .
recipeinator --help
```

Run these commands from the project folder. Activate `.venv` in each new terminal before using
the `recipeinator` command; use `deactivate` to leave it.

Optional: Google Sheet sync needs the `sheets` extra (which includes `cryptography` for
service-account signing):

```bash
python -m pip install ".[sheets]"
```

## First import of a folder of recipes

Importing is a two-step first run: convert source files to Recipeinator Markdown, then load that
Markdown into the database.

```bash
# 1. Convert a folder of source recipes into canonical Markdown.
#    Also writes import-report.md (and a prompts folder when using prompt_file).
recipeinator import ./incoming-recipes ./recipes

# 2. Load the converted Markdown into the SQLite database.
recipeinator load ./recipes --db ./data/recipes.db

# 3. Start the web app and open the address printed in the terminal.
recipeinator serve --db ./data/recipes.db
```

- `import INPUT OUTPUT` prints a summary (files, converted, awaiting AI, skipped menu plans,
  duplicate groups, failed) and writes `import-report.md` in the output folder. Read the report
  before loading, and fix or leave out anything marked failed or awaiting AI rather than loading
  it blind.
- `load DIR` searches the folder recursively and prints Added / Updated / Unchanged / Conflicts /
  Overwritten / Invalid / Duplicates counts. Leave `--overwrite` off for a first load; use it only
  when you deliberately want files on disk to replace recipes already edited in the app.
- If a folder already contains Recipeinator canonical Markdown, you can start at the `load` step.

Stop the server with Ctrl-C when you are done.

## Running the server: `--host` and `--allow-host`

By default `recipeinator serve` binds to loopback only (`127.0.0.1`, port 8000), so only the
computer running Recipeinator can open it. The startup banner prints the address to open.

```bash
# This computer only (the default):
recipeinator serve

# Also reachable from other devices on your own trusted network:
recipeinator serve --host 0.0.0.0 --port 8000 --allow-host NAME
```

| Flag | Meaning |
| --- | --- |
| `--db PATH` | SQLite database file (default: `RECIPEINATOR_DB` or the per-user `recipes.db`). |
| `--config FILE` | `config.toml` file (see Configuration below). |
| `--media-dir PATH` | Folder for recipe pictures (default: `RECIPEINATOR_MEDIA` or `<db>-media`). |
| `--host ADDRESS` | Address to bind to. Default is loopback only. `0.0.0.0` listens on all interfaces. |
| `--port NUMBER` | Port to listen on (default: 8000). |
| `--allow-host NAME` | Additional `Host` header name to accept. Repeatable; names other devices use to reach this copy. |

Use `--allow-host NAME` when other devices reach the server by a name rather than by the loopback
address — replace `NAME` with that name (for example a private-network name for this computer).
There is no password until you set one with `recipeinator password set`, and without it anyone who
can reach the server can view and edit recipes. Only use a non-loopback `--host` on a network you
trust. Do not put it on the public internet without a password and https.

The startup banner also lists each configured AI provider and where its requests go (this computer,
a computer on your network, or the internet), whether a browser was found for PDF/PNG rendering,
and an altitude note when `home_zip` is set.

## Backup

```bash
recipeinator backup ./backups --db ./data/recipes.db
# Optional: --media-dir PATH if your pictures are not beside the database.
```

This writes a timestamped ZIP into the folder you name, containing the database and the media
(picture) files, and prints the ZIP path. Treat the ZIP as private — it holds the full collection.
To restore, stop the server, unzip into a safe place, and point `--db` (and `--media-dir` if
needed) at the restored database and media folder. Keep backup copies somewhere other than the
only copy of the collection.

## Configuration: `config.toml`

No configuration is required: defaults are private and local, and the AI supplier is off. When a
`--config FILE` is given it is used; otherwise `RECIPEINATOR_CONFIG` is honoured, and otherwise
the per-user `config.toml` (`recipeinator/config.toml` under the platform application-data or
config folder) is used when present.

| Key | Meaning |
| --- | --- |
| `ai_supplier` | Import AI fallback: `"none"` (default), `"prompt_file"`, or `"openai_compat"`. |
| `openai_base_url` | OpenAI-compatible chat-completions base URL. Required for `openai_compat`. |
| `openai_model` | Model name for that endpoint. Required for `openai_compat`. |
| `openai_api_key_env` | Name of the environment variable holding the API key. Never put the key itself in `config.toml`; config keys named like API/private keys are ignored with a warning. |
| `ai_provider` | One or more provider entries read from the same file for `serve` (see AI below). |
| `plugins_dir` | Folder of extra converter plugin `.py` files; a relative path is resolved beside the config file. |
| `browser_path` | Path to a Chrome/Edge browser used for PDF/PNG rendering. |
| `home_zip` | 5-digit US ZIP code in quotes, used for the elevation/altitude note. Remove it before sharing a config example. |
| `sheet_key_file` | Path to the Google service-account JSON key file (keep it outside any repository). |
| `sheet_id` | Google Sheet link or bare sheet ID. |
| `sheet_tab` | Tab name in the Sheet (default: `"Recipes"`). |

Example — invented values only; replace anything you actually use:

```toml
ai_supplier = "none"
sheet_tab = "Recipes"

# Optional, commented out. Uncomment and replace with your own values:
# plugins_dir = "plugins"
# openai_base_url = "https://example.invalid/v1"
# openai_model = "invented-model-name"
# openai_api_key_env = "RECIPEINATOR_EXAMPLE_API_KEY"
# home_zip = "<your-5-digit-us-zip>"
# browser_path = "/path/to/your-browser"
# sheet_key_file = ".private/example-key.json"
# sheet_id = "invented-sheet-id-from-the-sheet-link"
```

Environment variables override the corresponding settings where applicable, including
`RECIPEINATOR_CONFIG`, `RECIPEINATOR_DB`, `RECIPEINATOR_MEDIA`, `RECIPEINATOR_PLUGINS_DIR`,
`RECIPEINATOR_AI_SUPPLIER`, `RECIPEINATOR_OPENAI_BASE_URL`, `RECIPEINATOR_OPENAI_MODEL`,
`RECIPEINATOR_OPENAI_API_KEY_ENV`, `RECIPEINATOR_SHEET_KEY_FILE`, `RECIPEINATOR_SHEET_ID`,
`RECIPEINATOR_SHEET_TAB`, and `RECIPEINATOR_HOME_ZIP`. To use an API key without storing it in a
file, set the environment variable named by `openai_api_key_env` (or `api_key_env` on a provider
entry) in your shell before starting Recipeinator.

## AI providers and the confirm step

AI is a fallback, never the first step, and it is off unless you configure it:

- `ai_supplier = "none"` — deterministic parsing only.
- `ai_supplier = "prompt_file"` — during `import`, incomplete recipes produce prompt files under
  `<output>/prompts/` (the summary prints that path) for a human or an external tool to complete.
- `ai_supplier = "openai_compat"` — during `import`, incomplete recipes are sent to the configured
  OpenAI-compatible endpoint (`openai_base_url` + `openai_model`, key taken from the environment
  variable named by `openai_api_key_env`).

For `serve`, one or more `[[ai_provider]]` entries in the same config file define additional named
providers. Invented example shape (uncomment and use your own values):

```toml
# [[ai_provider]]
# label = "Example provider"
# base_url = "https://example.invalid/v1"
# model = "invented-model-name"
# api_key_env = "RECIPEINATOR_EXAMPLE_API_KEY"
```

At startup `serve` prints one line per provider, such as its label and the host it talks to,
classified as this computer, a computer on your network, or the internet — check that line before
enabling an internet provider, because the recipe text needed for the task is sent there.

**The confirm step:** AI output is a proposal, not a silent edit. Review the suggested result and
choose Confirm/Accept to save it; cancel (or, for `import`, simply do not load the affected files
until you have reviewed the generated Markdown and `import-report.md`) and nothing is applied. If
you do not confirm, the existing recipe stays as it was.

## Add an AI model from the app

Open **Settings**, then **AI models**. Give the server's address and the model name, plus an API key for an online
service. Saved models go in `ai-providers.json` beside the database, readable only by you, and are not part of
backups. A copy reachable from outside without a password cannot change them, and
`RECIPEINATOR_AI_SETUP=off` turns the page off.

## Google Sheet sync (outline)

Recipeinator can explicitly push recipe metadata to a Google Sheet and pull edits back with a
three-way diff. SQLite remains the primary store, nothing runs in the background, and pull never
creates or deletes recipes.

One-time setup:

1. Install the extra: `python -m pip install ".[sheets]"`.
2. In Google Cloud: create a project, **enable the Google Sheets API**, create a service account,
   add a JSON key, and save it outside any repository (for example `.private/example-key.json`).
3. Create a Google Sheet with a tab named `Recipes` (or set `sheet_tab` to another tab name).
4. **Share the Sheet with the service-account address named by the `client_email` entry in the key
   file, as Editor.** Without Editor access, calls return HTTP 403. Others can be Viewers.
5. Set `sheet_key_file` and `sheet_id` in `config.toml`, or use the `RECIPEINATOR_SHEET_*`
   environment variables above.

Push and pull:

- **Web:** open `/sheet` while the server is running to preview a push or check for changes.
- **CLI:**
  - `recipeinator sheet status [--db PATH] [--config PATH]` — shows configuration and last push.
  - `recipeinator sheet push [--db PATH] [--config PATH] [--force]` — `--force` overwrites unseen
    Sheet edits or structural warnings; without it, a blocked push tells you to re-run with `--force`.
  - `recipeinator sheet pull [--db PATH] [--config PATH] [--accept ID ...] [--accept-changes]` —
    previews Sheet changes first; `--accept` applies named recipe IDs, and `--accept-changes`
    applies all non-conflicting changes (never conflicts).

Privacy in the Sheet: it holds metadata columns, including source-detail values, plus the
read-only `Last made` and `Times made` columns, so anyone the Sheet is shared with sees those
values. Recipe bodies — ingredients, instructions, story, notes, source note, and pictures — never
leave Recipeinator. Older 20-column Sheets without `Times made` are accepted and upgraded on the
next push.

## Autostart on macOS

On macOS only, Recipeinator can install a per-user LaunchAgent that starts the server at login:

```bash
recipeinator autostart install --dry-run   # print the plist; write/load nothing
recipeinator autostart install             # write the plist and load it with launchctl
recipeinator autostart status              # report whether it is installed and loaded
recipeinator autostart remove              # unload it and delete the plist
```

`install` accepts the same network and path choices as `serve` — `--host`, `--port`,
`--allow-host`, `--db`, `--config`, `--media-dir` — plus `--python-path` (defaults to the current
interpreter) and `--log-path` (defaults to the per-user Logs folder). Use `--dry-run` first to see
exactly what would be installed. Removal unloads the agent and deletes its plist; your database,
media, and config files are not deleted.

## Privacy notes

- **Private by default.** The server binds to loopback unless you choose otherwise, the database
  and pictures stay on your machine, no account or cloud service is required, the AI supplier is
  off until configured, and Google Sheet sync runs only when you explicitly push or pull.
- **No password until you set one.** If you bind beyond loopback with `--host`, anyone who can reach
  the server can view and edit recipes unless you run `recipeinator password set`.
- **Secrets stay out of config files.** API keys come from the environment variable named in the
  config, and the Google service-account key stays in its own JSON file outside the repository.
  Backup ZIPs and a config containing `home_zip` are also private.
- **Public export drops names and Private recipes.** When a public export is made, identifying
  names are dropped and recipes marked Private are excluded entirely, so a public copy does not
  carry the household's private source details or private recipes.
- **Sheet sharing is the exception.** Anything pushed to a shared Google Sheet's metadata columns
  is visible to the people that Sheet is shared with; recipe bodies and pictures are never pushed.

## Everyday tracking

Each recipe page has a **+ Made it** button, and the recipes table has a quick **+** button with
sortable **Times made** and **Last made** columns. The **Top 10** page (`/top`) ranks most-made
recipes over All time, 12 months, 6 months, 90 days, or 30 days, alongside a **Not made in a
while** list. See the [user guide](docs/user-guide.md) for the plain-language version.

## Cook mode, shopping, planning, and suggestions

- **Cook mode** (**Menu → Cook mode** on a recipe page, `/recipes/ID/cook`) shows one big step at
  a time. Move with **Previous**/**Next** or the arrow keys, tap a step's **Start timer** button to begin a countdown
  (a range uses the larger number), and check ingredients off in the Ingredients drawer. Where the
  browser allows it, the screen stays awake.
- **Shopping list** (`/shopping`) accepts recipes from a recipe's **Menu** or from selected rows on
  the main list. Amounts merge only for the same ingredient and unit — units are never converted.
  Tick items off, **Print** the list, or **Clear** it.
- **What can I make?** (`/pantry`) takes what you have and groups recipes as **Ready to cook**,
  **Almost there**, or **More shopping**. Salt, pepper, water, ice, and cooking spray are assumed
  to be on hand.
- **Units toggle:** on a recipe page, Original / Metric / US changes the display only; it is never
  saved.
- **Origin box:** recipes converted by the importer (rule-based or AI) show a Conversion note and an
  Origin box above the Instructions. **Needs review** appears when something may have changed;
  **Mark reviewed** clears that flag but keeps the origin note.
- **Meal plan** (`/plan`) is a Monday-to-Sunday grid for adding and removing recipes each day, with
  **Add this week to the shopping list**.
- **Suggestions** (`/suggest`) lists favorites not made lately and recipes never made, gives one
  pick for tonight, and has **Shuffle**.

## Ask, agents and devices

- **Ask** page: type or talk to your recipe box, answered by a model on your own computers (`docs/ai-setup.md`).
- Outside agents: MCP, network MCP and an HTTP API (`docs/agents.md`).
- Phones, watches, speakers and display glasses (`docs/devices.md`).

## License

MIT. See [LICENSE](LICENSE).

## Command summary

| Command | Purpose |
| --- | --- |
| `recipeinator import INPUT OUTPUT [--config FILE] [--ai none\|prompt_file\|openai_compat] [--plugins-dir DIR] [--openai-base-url URL] [--openai-model MODEL]` | Convert a folder of source recipes to canonical Markdown plus `import-report.md`. |
| `recipeinator load DIR [--db PATH] [--overwrite]` | Load canonical Markdown recursively into SQLite. |
| `recipeinator serve [--db PATH] [--config FILE] [--media-dir PATH] [--host ADDRESS] [--port NUMBER] [--allow-host NAME ...]` | Run the web app. |
| `recipeinator backup DEST_DIR [--db PATH] [--media-dir PATH]` | Write a timestamped ZIP of the database and media. |
| `recipeinator export-examples FILE.jsonl [--db PATH]` | Write the corrected import examples, one JSON object per line; never overwrites. |
| `recipeinator sheet status\|push\|pull ...` | Check, push, or pull Google Sheet metadata. |
| `recipeinator autostart install\|remove\|status [--dry-run]` | Manage the macOS login LaunchAgent. |
