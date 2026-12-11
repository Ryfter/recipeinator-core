# How to use Recipeinator

This guide walks a new household member through everyday jobs, one task at a time. For more detail
on any screen, see the [user guide](user-guide.md). The person who installed Recipeinator for your
household (here called the "setup person") can find the setup and command-line details in the
[README](../README.md), [AI setup](ai-setup.md), [agents](agents.md) and [devices](devices.md).

Every screenshot uses invented sample recipes and placeholder pictures.

## Contents

1. [First start and install](#1-first-start-and-install)
2. [Adding recipes](#2-adding-recipes)
3. [The recipe page](#3-the-recipe-page)
4. [Cooking mode](#4-cooking-mode)
5. [Finding recipes](#5-finding-recipes)
6. [The weekly menu and the shopping list](#6-the-weekly-menu-and-the-shopping-list)
7. [Prices and purchases](#7-prices-and-purchases)
8. [Pantry](#8-pantry)
9. [Printing and exports](#9-printing-and-exports)
10. [Tidy measurements and cooking-method tagging](#10-tidy-measurements-and-cooking-method-tagging)
11. [Sharing, guests and allergy checks](#11-sharing-guests-and-allergy-checks)
12. [AI setup](#12-ai-setup)
13. [Backup and restore](#13-backup-and-restore)
14. [Password and login](#14-password-and-login)
15. [Troubleshooting](#15-troubleshooting)

## 1. First start and install

Most household members never install anything: open the address the setup person gives you in any
browser, on a phone, tablet or computer. On a phone, use your browser's **Add to Home Screen** to
get an app icon.

If you are the setup person:

1. Install Python 3.12 or newer, then install Recipeinator into a virtual environment as the
   [README](../README.md#install-with-a-python-venv) shows.
2. Start it:

   ```bash
   recipeinator serve --db ./data/recipes.db
   ```

   The startup lines print the address to open, where pictures are kept, whether a browser was
   found for PDF and PNG downloads, and where each AI model sends its requests.
3. Open the printed address. By default only this computer can reach it. To use it from phones
   and tablets on your own trusted network, start it with `--host 0.0.0.0` and add
   `--allow-host NAME` for each name other devices use to reach this computer. Set a password first
   (see [Password and login](#14-password-and-login)).
4. Already have a folder of recipe files? `recipeinator import` and `recipeinator load` bring a
   whole folder in at once (see the README). Otherwise add recipes from the web page, as below.
5. On macOS, `recipeinator autostart install` starts it at login.

The top bar has every main page: **Recipes**, **Ask**, **Top 10**, **Suggest**, **Pantry**,
**Plan**, **Shopping list**, **Prices**, **Import**, **Sheet** and **Settings**.

![The recipe list, the first page you see.](images/01-recipe-list.png)
*The recipe list: search and filters on top, cooking-method icons, ratings, times made and last made.*

## 2. Adding recipes

Open **Import**. Nothing you import is saved until you have looked at it, and new imports are
marked **Needs review** until you tap **Mark reviewed** in the recipe's **Menu**.

![The Import page.](images/07-import.png)
*Import: choose files (or a share zip) at the top; the AI tidy-up for pasted text is below.*

### Typing a recipe

There is no blank "new recipe" form. To type one in:

1. Type the recipe in any text editor or word processor: the title on the first line, then the
   ingredients one per line, then the steps. Save it as a text (`.txt`) or Word file.
2. Import that file as described next. Recipeinator recognises the title, ingredients and steps.
3. To fix anything later, open the recipe and use **Menu → Edit**. Edit shows the recipe as plain
   text in Recipeinator's own layout (see [recipe format](recipe-format.md)); press **Save**.
   **Menu → History** keeps every earlier version, so you can restore one.

### From files (photos, Word, PDF, text, Paprika)

1. Open **Import** and tap **Choose files**. You can pick several: photos, Word, RTF, PDF, text,
   HTML or Paprika export files, or a Recipeinator share zip.
2. If the pages come from one cookbook, pick it under **Cookbook** (see below).
3. Tap **Import**. A photo can take a minute or two to read. Keep the page open.
4. Check each recipe, then save it. Every amount is worth comparing with the original.

### Photo import, and choosing how photos are read

Open **Import → Choose how photos are read** to see the **Import from files** page. Under **Read
photos and untidy text with** you choose the reader:

- **Basic reader (on this computer)** reads printed text without any AI. It appears when the
  setup person has installed the free Tesseract text reader. Without it, this choice says
  **Documents only** and handles Word, PDF and text files only.
- Any AI models the setup person added appear too, each labelled with where it runs: on this
  computer, on your network, or online. A model on this computer is used first. A model online
  shows a warning before anything is sent (see [AI setup](#12-ai-setup)).

![Import from files with the reader choice.](images/34-import-files.png)
*Import from files: pick files, an optional cookbook, and which reader to use.*

### Teach a cookbook its layout

Pages from one cookbook usually share a layout: a page header, the title, who sent the recipe,
ingredients, steps, then "Serves 6". Teach it once and the rest of the book follows.

1. On **Import from files**, choose the pages. Under **Cookbook**, pick the book or **A new
   cookbook**, and give its title (and its ISBN, if it has one).
2. Tap **Read files**. The first page is shown line by line, each with a guess: Title, Submitter
   (Shared by), Servings, Ingredient, Step, Note or Ignore.
3. Fix every wrong guess with the list beside the line. In the example below, the book's header
   was taken for the title; change it to **Ignore**, the recipe name to **Title**, and the club
   line to **Submitter**.
4. Tap **Apply to the other files**. The same change is made on every other page where a line
   sits in the same place and looks alike. Nothing is saved yet.
5. Check the recipes and tap **Save selected recipes**. The cookbook keeps these rules for next
   time. No AI is used for any of this.

![Teaching a cookbook layout, line by line.](images/45-cookbook-layout.png)
*Each line has a guess. Fix the wrong ones, then apply them to the other pages.*

### From a web address

1. Open **Import → From a web page**, paste the address of a recipe page, and tap **Fetch
   recipe**.
2. Most recipe sites come straight through. Check the recipe and tap **Save recipe**.
3. If the page has no recipe markup (a blog post written as plain paragraphs), you get two
   choices: **Read the page text with AI** (only the page's text and its address go to your
   reader; a model online asks first), or **Show me the page text** so you can copy the recipe
   part yourself and paste it as described next.

![Import from a web page.](images/33-import-web.png)
*Paste a recipe page's address, then review before saving.*

### Paste recipe text

Use the **AI tidy-up for pasted recipe text** box on **Import** when you have recipe text that did
not convert well:

1. Paste the text into **Pasted source recipe** and tap **Build copy-paste prompt**.
2. Copy the prompt into any AI chat you use. Recipeinator itself does not call an AI service here.
3. Paste the AI's answer into **Pasted AI answer** and tap **Validate and preview**. Fix any
   problems it lists, then save.

## 3. The recipe page

The title, the ingredients and the picture come first. On a wide screen the instructions sit
beside the ingredients; on a phone everything stacks into one column.

![A recipe page on a computer.](images/02-recipe-page.png)
*A recipe page: title with its cooking-method icon and stars, the facts line, ingredients and steps.*

![The same recipe page on a phone.](images/10-recipe-phone.png)
*On a phone the page stacks into one column.*

Beside the title are **Start cooking**, **+ Made it** and **Add to...**. Everything else lives in
the **Menu** at the top right. The Menu stays open until you press **Close**.

![The recipe Menu.](images/03-recipe-menu.png)
*The Menu: Edit, History, Check for guests, Cook mode, Scale, Units, Print, AI, Details, Rate,
Make history, story, pictures, and quick links.*

### The facts line

The quiet line under the title shows a few chosen details, for example `Cooking method: Oven
Servings: 4  Total time: 1 hour 15 minutes`. A detail with nothing filled in is left out. Choose
what it shows in **Settings → On the recipe page** (below). Everything else is in **Recipe info**,
under the picture, which always lists every detail.

![Recipe info, open.](images/12-recipe-info.png)
*Recipe info lists every detail. Notes and Story sit at its top when they are not shown on the page.*

### Cooking-method icons

Each cooking method (Sous vide, Grill, Smoker, Pressure cooker, Slow cooker, Air fryer, Oven,
Stovetop, Deep fry, No cook, Microwave) has an icon. Up to three sit right after the recipe's name;
tap one to see every recipe cooked that way. The facts line shows them as small links too.

To change a recipe's methods, open **Menu → Details**, tick or untick the boxes under **Cooking
method** and press **Save details**. Only the method tags change.

When a recipe offers more than one way to cook, its steps show the shared steps first, then
**Choose one** and a block for each method.

![Method-grouped instructions.](images/15-method-groups.png)
*Shared steps first, then one block per cooking method.*

### Units in the Menu

Open **Menu → Units** and choose **Original**, **Metric** or **US**. This only changes what you see;
the saved recipe never changes, and a note under the ingredients says the amounts were converted.
To convert every recipe automatically, pick Metric or US under **Settings → Home zip and units**.

![Units in the Menu, showing Metric.](images/43-units.png)
*Units: Original, Metric or US, for display only.*

### Scaling

Open **Menu → Scale**, type a scale factor (such as `2` or `1/2`) or the servings you want, and
press **Scale**. A blue banner shows the change, and **Show unscaled original** goes back. Times,
temperatures and pan sizes in the steps are not scaled, so read the steps once before you cook.

![A recipe scaled by two.](images/14-recipe-scaled.png)
*Scaled x2: the amounts and servings change; the saved recipe does not.*

### Notes

Under the steps, type into **Add a note** (for example "Next time: less salt") and press **Save
note**. Each note is dated and always shows on the page.

![Cook's notes under the steps.](images/46-recipe-notes.png)
*Cook's notes are dated and always shown.*

### Rating

Open **Menu → Rate**. Tap the stars (or thumbs up or down), then write a short reason, such as "kids
loved it", and press **Save**. Pick **Like** or **Stars** as your rating style there or in
Settings. Point at the stars by the title to read the reason.

![Rating a recipe with a reason.](images/16-recipe-rate.png)
*Rate: stars or thumbs, plus a one-line reason.*

### Made history

When you cook a recipe, tap **+ Made it** beside the title (or the **+** in the recipe list). Each
tap adds today's date. **Menu → Make history** shows how many times and when, lets you **Add a past
date**, and has **Undo last entry** for a mistaken tap.

![The Make history panel.](images/42-made-history.png)
*Make history: count, dates, add a past date, undo the last entry.*

### Pictures

Open **Menu → Add picture** (or **Edit pictures**), choose JPEG, PNG or WebP files and press
**Upload**. Choose **Make lead** to pick the main picture, or **Delete** to remove one. **Show
pictures: On/Off** in the Menu, or **Settings → Show pictures**, hides or shows them.

### "On the recipe page" settings

**Settings → On the recipe page** picks which details appear in the facts line and on the page:
Creator, Shared by, Status, Cooking method, Tags, Category, Cuisine, Difficulty, Servings, Cost per
serving, Prep time, Cook time, Total time, Rating, Cookbook, Source, Source icon, Capture type,
Notes and Story. Tick what you want and press **Save recipe page**. Cooking method, Servings, Total
time and Rating are ticked to start with.

![On the recipe page settings.](images/41-recipe-page-settings.png)
*Tick what shows on the recipe page. Recipe info still lists everything.*

## 4. Cooking mode

Tap **Start cooking** (or **Menu → Cook mode**). You see one big step at a time.

- **Previous** and **Next** (or the left and right arrow keys) move between steps.
- **Ingredients** opens a drawer with checkboxes to tick as you go.
- Where your browser allows it, the screen stays awake.
- **Add a note** saves a cook's note without leaving cooking mode.

![Cooking mode with a timer running.](images/17-cook-mode.png)
*Cooking mode: one step at a time, with a timer running for this step.*

### Timers

When a step mentions a time, tap its **Start timer** button. A range such as "60 to 70 minutes"
uses the larger number. **Pause** and **Reset** control it, and **Time is up** shows when it ends.

### Voice

Tap **Hands-free: off** to turn it on, then say **next**, **back**, **repeat** or **start timer**.
Voice uses your browser's own speech service; some browsers send the audio to their maker. A
microphone only works on an `https` address.

### Shared session

Tick **Share my place** and other devices follow along: open the same recipe on a tablet, or
**Glasses and big-screen view** (`/hud`) on a wall screen or display glasses, and they show the
same step. A voice shortcut or an agent can move the shared step too (see [devices](devices.md)).

![Cooking mode on a phone.](images/18-cook-phone.png)
*Cooking mode on a phone, with Hands-free and Share my place.*

## 5. Finding recipes

### Search and filters

On **Recipes**, type part of a name or an ingredient into **Search recipes...** and press
**Search**. The same row has **Category**, **Tag / method** and **Sort** (title, category,
status, rating, flag, shared by, times made or last made). **More filters** opens Ingredient, Status, Shared by, Cookbook, Review,
Flag, Rating and Private over the list; press **Apply**, or **Clear** to start again.

![More filters, open over the list.](images/13-list-filter.png)
*More filters open over the list and never push recipes down.*

### The cooking-methods legend

Under the search bar, the **Cooking methods** legend shows each icon with its name. Tap a method to
filter the list to that way of cooking. **Show all** shows every icon; **Show used** shows only the
ones your recipes use. It remembers whether you left it open.

![The list filtered to Oven.](images/19-method-legend.png)
*Tap a method in the legend to see only those recipes.*

### Tags and categories

Each recipe has one **Category** (Dinner, Side, Soup...) and any number of **Tags** (vegetarian,
make-ahead...). Cooking methods are tags too. Change them in **Menu → Details**. To tag many recipes
at once, tick their rows in the list and use **Bulk apply** (Tag, Cookbook, Category, Status or
Flag).

### Same-name recipes

Two recipes can share a name. **Same-name recipes** (above the list) shows them side by side so you
can give each a **Version**, such as "slow cooker". Nothing is ever merged or deleted there.

![Same-name recipes side by side.](images/05-same-name.png)
*Give same-name recipes a Version to tell them apart.*

### Top 10

**Top 10** lists the most-made recipes for All time, 12 months, 6 months, 90 days or 30 days, with a
**Not made in a while** list underneath.

![Top 10.](images/04-top-10.png)
*Top 10 and Not made in a while.*

### Suggest and Pick one for me

**Suggest** shows favourites you have not made lately, recipes never made, and one pick for
tonight; **Shuffle** picks again. **Pick one for me** chooses at random from Anything, Never made,
Made before or 4 stars and up, and can insist on ingredients you have (all of them, or any).

![Suggest.](images/20-suggest.png)
*Suggest: favourites not made lately, never made, and a pick for tonight.*

![Pick one for me.](images/21-pick-for-me.png)
*Pick one for me: choose a pool and, if you like, ingredients you have.*

### Ask

**Ask** answers plain questions such as "What can I make for dinner tonight?" or "Add milk to the
shopping list". It uses an AI model on your own computers; without one, only "next", "back" and
"repeat" work. **Talk** uses the microphone (needs `https`).

![Ask your recipe box.](images/39-ask.png)
*Ask: type or talk.*

## 6. The weekly menu and the shopping list

### Add to the weekly menu or the shopping list

On a recipe, tap **Add to...**:

- **Weekly menu**: pick a day (today is chosen for you) and tap **Add to weekly menu**.
- **Shopping list**: a page lists every ingredient, all ticked. Untick what you already have and
  tap **Add selected to shopping list**. If you scaled the recipe, the amounts follow.

![Add to... on a recipe page.](images/23-add-to.png)
*Add to...: the shopping list, or a day on the weekly menu.*

![Picking which ingredients to buy.](images/24-shopping-pick.png)
*Untick what you already have, then add the rest.*

You can also tick several rows on the recipe list and press **Add to shopping list**.

### The meal plan

**Plan** shows a week, Monday to Sunday. Add a recipe to a day, **Remove** it when plans change,
and tick **Needs lunch** where needed. **Add this week to the shopping list** puts the whole week
on the list. **Ways to save effort** points out ingredients shared between days, and **Suggest a
week with AI** asks your AI model for a plan you review first.

![The meal plan.](images/22-meal-plan.png)
*The meal plan with shared-ingredient hints.*

### Working the shopping list

- Amounts for the same ingredient and unit are merged into one line. Units are never converted.
- Items are grouped by **aisle** (Produce, Dairy and eggs, ...). If an item is in the wrong aisle,
  pick the right one and press **Move**; it is remembered next time.
- **Add an item** adds things that are not in a recipe (paper towels, coffee).
- Tick items as you shop. **Uncheck all** starts again, **Print** makes a paper copy and **Clear
  the list** empties it.
- A recipe with unticked ingredients says **Skipping 2 ingredients**; tap it to change your picks.
- If someone else changes the list, an open list page refreshes on its own.

![The shopping list, grouped by aisle.](images/25-shopping-list.png)
*The shopping list: recipes on top, then items by aisle with prices you have paid before.*

### The Paid button

Tap **Paid** beside an item to record what you paid: store (the last store you used is filled in),
price, size, unit, quantity and date, then **Save**. When an item matches a recorded purchase, the
list shows your latest unit price, the cheapest store, and an estimated total.

![Recording a price with Paid.](images/26-shopping-paid.png)
*Paid: record a price right from the shopping list.*

**Plan the trip** splits the list across stores using your own recorded prices, and keeps
**Buying rules** for items you buy on a schedule.

![Planning a shopping trip.](images/27-shopping-trip.png)
*Plan the trip: which store for which items, based on what you have paid.*

### Receipts

**Prices → Add from a receipt** takes pasted receipt text, a receipt photo (read by your vision
model), or a barcode. You always get an editable table first; tick the rows you want and press
**Save purchases**.

![Add from a receipt.](images/29-receipt.png)
*Paste receipt lines, read a photo, or look up a barcode. Nothing saves until you review.*

### Fred Meyer prices (optional)

If you shop at Fred Meyer (a Kroger company), the shopping list can check current prices.

1. The setup person signs up for a Kroger developer account and makes a client ID and secret.
   **This key is the owner's own**: each household uses its own key, and it is never shared with
   anyone else.
2. In **Settings → Prices → Fred Meyer & price settings**, paste the client ID and secret, press
   **Save credentials**, then find and choose your local store by ZIP code. The key is stored on
   this computer only, never shown again, never logged, and left out of backups and exports.
3. On the shopping list, tap **Check Fred Meyer prices**. Only generic item names (such as
   "butter") and the store's ZIP code are sent. Pick the best match for each item; it is
   remembered.

Without a key, the button is hidden and every other price feature still works.

![Prices and Fred Meyer settings.](images/30-settings-prices.png)
*The Kroger key stays on this computer; only item names and the store ZIP go to Kroger.*

## 7. Prices and purchases

**Prices** keeps what you paid for groceries. Add a purchase by hand (item, store, date, price,
quantity, size), filter by item or store, compare unit prices between stores, and **Download CSV**.
Tap an item to see its price history; **Store overview** compares stores.

![Recent purchases with unit prices.](images/28-prices.png)
*Recent purchases, with unit prices worked out for you.*

Tick **Cost per serving** in **Settings → On the recipe page** to show an estimate such as "About
$2.40 per serving" on recipes where at least half the ingredients have a recorded price. All prices
are estimates.

## 8. Pantry

### What you have

On **Pantry**, type what you have in **What do you have?**, one per line, and press **Find**. Recipes
are grouped into **Ready to cook**, **Almost there** and **More shopping**, each listing what is
missing. Tick **Remember this list** to keep it. **Always on hand** lists staples (salt, pepper,
water...) that never hold a recipe back; change it and press **Save**, or **Reset to defaults**.

![The Pantry page.](images/31-pantry.png)
*Pantry: what you have, barcode scanning, photo reading, and use-by dates.*

### Use-by dates

Under **Use these first**, add an item and its **Use by** date and press **Add date**. The soonest is
at the top and anything within three days is highlighted. **Find recipes that use what is about to
go off** searches for them.

### From a photo (AI)

Under **From a photo**, take or choose photos of the fridge, a pantry shelf or a receipt and press
**Read photo**. Photos go only to a reader on this computer or your network unless you choose an
online one and approve its host. Every item found appears in a checklist; ones the AI was unsure of
start unticked and say **Unsure**. Press **Add selected** to add them. No vision model? Open **Or use
any outside AI**, copy the prompt, send it with your photo to any AI, and paste its reply back.

### Barcode scan: Use or Toss

Tap **Scan a barcode** (needs an `https` address and a browser with barcode support), or type the
number, paste it, or use a USB scanner, then **Look up**. Only the barcode number goes to Open Food
Facts, once; the answer is kept on this computer. Then tap **Use** (removes it from your list),
**Toss** (removes it and counts it as waste) or **Add to pantry**.

![Scanning a barcode on a phone.](images/32-pantry-phone.png)
*On a phone: scan or type a barcode, or read a photo.*

### Device label

Open **Settings → This device** and give the phone or tablet a short name such as "Kitchen phone".
Each scan then records which device logged it. The **Activity** list at the bottom of Pantry shows
recent adds, uses and tosses, a **Wasted this month** count, filters, and **Export CSV**.

![Pantry activity.](images/44-pantry-activity.png)
*Activity: what was added, used or tossed, and on which device.*

## 9. Printing and exports

### Print, PDF and PNG

Open **Menu → Print** on a recipe. Pick a size (**4x6 card**, **Half page**, **Full page**) and a
style (**Plain** or **Cute**). Then **Print / Save as PDF**, **Download PDF** or **Download PNG** (the
first page only; use PDF for long recipes). PDF and PNG downloads need a Chrome or Edge browser on
the computer running Recipeinator.

![The print view.](images/08-print-view.png)
*The print view: size, style, and PDF or PNG download.*

### Cooklang

**Menu → Print → Cooklang** downloads the recipe as a Cooklang text file for other recipe apps.

### Export and import zips

On **Recipes**, tick the recipes you want, tap **Export**, and press **Export zip** to download
them as a zip, with or without pictures. Instead of ticked rows you can pick one of your
**Cookbooks** collections under **Recipes**. **Import zip** (or the Import page) brings a zip back in. Tick **Public export**
for a copy you can give away: names are dropped and recipes marked **Private** are left out.

![The Export panel.](images/40-export.png)
*Export: ticked recipes or a Cookbooks collection, a public copy, with or without pictures.*

## 10. Tidy measurements and cooking-method tagging

Both tools are in **Settings**. Each shows every change first and saves nothing until you confirm.

**Tidy measurements on my recipes** removes leading bullets from ingredient names, turns `½` and
`0.5` into `1/2`, and standardises unit spellings (`cups` to `cup`, `tablespoons` to `tbsp`).
Ambiguous `T` or `t` units are listed under **Needs your choice**. Untick any recipe to skip it, then
press **Apply selected changes**. A database backup is made first, and steps are never touched.

![Tidy measurements preview.](images/36-tidy-measurements.png)
*Tidy measurements: every proposed change, grouped, before anything is saved.*

**Tag cooking methods on my recipes** finds recipes with no cooking method whose title, steps or
ingredients mention one ("grill", "crock pot"), shows how many would get each tag, and adds them
when you press **Add these tags**. It only adds tags.

![Tag cooking methods preview.](images/35-tag-methods.png)
*Tag cooking methods: see what would be added, then confirm.*

## 11. Sharing, guests and allergy checks

### Sharing within the household

Everyone on your network uses the same copy, so a recipe, rating, note or shopping-list change is
there for everyone at once. To give recipes to someone outside, use **Export** (above); tick
**Public export** to leave out names and Private recipes. Mark a recipe **Private** in **Menu →
Details** (or several at once from the list).

### Guests and allergies

**Settings → Guests** keeps guests with their **Allergies** and **Dislikes**, one per line. On a
recipe, **Menu → Check for guests** lists which ingredients may clash with each guest and gives a
message you can send. **This check can miss things. It never means a dish is safe**: always read
the ingredients yourself and ask your guest.

![Guests with allergies and dislikes.](images/37-guests.png)
*Guests: allergies and dislikes, one per line.*

![Checking a recipe for guests.](images/38-guest-check.png)
*Check for guests: possible clashes, and a message to send.*

**Plan → Invitations** prepares an invitation message and a reply link for a planned dinner.
Recipeinator sends nothing itself; you send the message. On a copy strangers can reach, the setup
person can turn the guest pages off with `RECIPEINATOR_GUESTS=off`.

## 12. AI setup

Recipeinator works fully without AI. AI only helps with reading photos and messy pages, the pantry
photo, Ask, and "Suggest a week with AI". Full details: [AI setup](ai-setup.md).

1. **Prefer a model on your own computer.** Install LM Studio or Ollama, download a model, and start
   its local server. Nothing leaves your home.
2. Open **Settings → AI models → Add a local model or an API key**. Enter the address (LM Studio:
   `http://127.0.0.1:1234/v1`, Ollama: `http://127.0.0.1:11434/v1`) and the model name, then press
   **Add and test**. Leave the API key empty for a local model.
3. A stronger computer on your network works the same way, using its network name in the address.
4. **Online models are the last choice.** They need an API key. Before anything is sent to an
   online ("internet") reader, Recipeinator shows a warning naming the host, and you approve it.
   You can tick **Don't ask again** for a host you trust. Models on this computer or your network
   never ask.

**Settings → AI models → What agents changed** lists changes made by outside agents. The setup
person can hide the AI models page with `RECIPEINATOR_AI_SETUP=off`.

## 13. Backup and restore

**Back up:** open **Settings → Backup** and press **Download backup zip**. The zip holds the database
and all pictures. Keep it somewhere other than this computer, and treat it as private. The setup
person can also run `recipeinator backup ./backups` on a schedule; if automatic backups are set up,
Settings shows when the last one ran. Saved AI keys and the Kroger key are never in backups.

**Restore:**

1. Stop Recipeinator.
2. Unzip the backup into a safe folder.
3. Start Recipeinator pointing at the restored database (and its pictures folder, if it is not
   beside the database): `recipeinator serve --db PATH --media-dir PATH`.

## 14. Password and login

There is no password until the setup person sets one. Anyone who can reach a copy without a
password can view and edit recipes, so set one before letting other devices in.

- **Set or change it** on the computer running Recipeinator: `recipeinator password set`.
- **Check it:** `recipeinator password status`. **Remove it:** `recipeinator password clear`.
- Once it is set, each browser shows **Log in** the first time; type the password and press
  **Log in**. **Settings → Session → Log out** signs this browser out.
- Never type passwords or keys into a recipe or a note.

## 15. Troubleshooting

| Problem | What to try |
|---|---|
| Other devices cannot open the page | The server must be started with `--host 0.0.0.0` and `--allow-host NAME` for the name devices use. Check both are on the same trusted network. |
| Download PDF or PNG says no browser was found | The setup person sets `browser_path` to Chrome or Edge in `config.toml`. Meanwhile use **Print / Save as PDF**. |
| Microphone, Talk or Hands-free does nothing | Microphones need an `https` address. Typing and your keyboard's dictation key still work. |
| Scan a barcode shows a message instead of the camera | The camera needs `https` and a browser with barcode support. Type or paste the number, or use a USB scanner. |
| "No reader computer is awake" or "could not be reached" | The AI program is not running, or its address or port is wrong. Start it, or use **Show me the page text** / the outside-AI prompt instead. |
| An import says "No recipe was built" | Paste the text into the **AI tidy-up** on Import, or retype it into a text file. |
| An amount looks wrong after scaling or converting | Use **Show unscaled original** or **Units → Original**. The saved recipe never changes. |
| Tapped **+ Made it** by mistake | **Menu → Make history → Undo last entry**. |
| A recipe change went wrong | **Menu → History** restores an earlier version. Deleted recipes are kept too. |
| Forgot the password | On the computer running Recipeinator, run `recipeinator password set` again (or `password clear`). |
| Something else looks broken | Note what you tapped and tell the setup person. |

See the [user guide](user-guide.md) for more detail on every screen.
