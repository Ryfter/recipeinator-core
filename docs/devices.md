# Using Recipeinator on phones, watches, speakers and glasses

One server, several ways in. Cooking position is shared: turn the page on one device and the others follow.
None of the device recipes below have been tried on real watches or glasses yet; the pages and endpoints are tested
in a desktop browser.

| Device | What to open or set up | Address needed |
|---|---|---|
| Phone, tablet, computer | The normal pages; "Add to Home Screen" makes an app icon | any |
| Talking to it on a phone or computer | **Ask** page, "Talk" and "Hands free" | https (microphone rule) |
| Meta Ray-Ban Display (screen in the lens) | `/hud` added as a web app | public https |
| Audio glasses or earbuds, no screen | A phone voice shortcut (below), or the Ask page with "Hands free" | shortcut: any; page: https |
| Watch | The same voice shortcut, run from the watch | reachable from the phone |
| Wall tablet or TV | `/hud` | any |

## Display glasses (heads-up view)
`/hud` is black (see-through on the lens), shows one step in large text, and works with arrows and Enter, which the
glasses send for swipes and pinch. On Meta Ray-Ban Display, per Meta's web app documentation (a developer preview):
turn on Developer Mode, then in the Meta AI app choose Devices, Display Glasses settings, App connections, Web apps,
Add a web app, and enter your `https://.../hud` address. The glasses load only public https addresses and give web
apps no microphone; use the Ask box (it opens the glasses' dictation) or the voice shortcut below.

A public address means anyone with it can use your copy. Set a password first (`recipeinator password set`), and keep
guest records off a public copy (`RECIPEINATOR_GUESTS=off`).

## Talking without a screen (iPhone shortcut; works through any Bluetooth glasses)
1. Make a token: `recipeinator token create voice --scope write --db /path/to/recipes.db`
2. In the Shortcuts app, make a shortcut named for what you will say, for example **Kitchen**:
   - **Dictate Text**
   - **Get Contents of URL**: `http://YOUR-HOST:8765/api/v1/ask`, method POST, header `Authorization` =
     `Bearer YOUR-TOKEN`, request body JSON with `text` = Dictated Text
   - **Get Dictionary Value** `result.reply`
   - **Speak Text**
3. Say "Hey Siri, Kitchen", then "what's for dinner", "add eggs to the list", "next" or "repeat".

"Next", "back" and "repeat" answer at once. Other questions go to the AI model on your own computer and take some
seconds. The token can change your recipe box, so delete the shortcut and revoke the token if a phone is lost.
On Android, any automation app that can send the same POST and speak the reply will do.

## Saving a recipe from your phone's share sheet (iPhone shortcut)
1. Make a token with write scope: `recipeinator token create share --scope write --db /path/to/recipes.db`
2. In the Shortcuts app, make a shortcut that **Receives URLs from Share Sheet**, then add:
   - **Get Contents of URL**: `http://YOUR-HOST:8765/api/v1/call/import_recipe_url`, method POST, header
     `Authorization` = `Bearer YOUR-TOKEN`, request body JSON with `url` = Shortcut Input
   - **Get Dictionary Value** `result.title`
   - **Show Notification** "Saved: " followed by the title
3. In a browser, tap Share on a recipe page and pick the shortcut.

The token needs write scope. The recipe arrives marked Needs review, so a person checks it before trusting it. If the
page has no recipe on it, nothing is saved and the reply says why. On Android, any automation app that can POST the same
body will do.
