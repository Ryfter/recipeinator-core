# Connecting agents to Recipeinator

Agents can search recipes, read one, plan the week, work the shopping list, read the pantry, suggest a dinner and record
that something was made. Several ways in, same operations.

## MCP (an agent running on the same computer)
Add a stdio MCP server to your agent with command `recipeinator` and arguments
`["mcp", "--db", "/full/path/to/recipes.db"]`. Add `"--read-only"` to forbid changes. The agent acts on your database as
you; only connect agents you trust.

## HTTP API (an agent elsewhere on your network)
1. Make a token. It is shown once: `recipeinator token create kitchen-bot --scope write --db /path/recipes.db`
   (`--scope read` cannot change anything). Revoke with `recipeinator token list` and `recipeinator token revoke ID`.
2. List the operations and their arguments:
   `curl -H "Authorization: Bearer $TOKEN" http://your-host:8765/api/v1/operations`
3. Call one:
   `curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"name":"milk"}' http://your-host:8765/api/v1/call/shopping_add_item`

The API always needs a token, even when no password is set. Keep tokens out of chat logs and shared files. Over a network
you do not control, use HTTPS (for example a tailnet).

## MCP over the network
Agents that speak MCP "streamable HTTP" can connect to `http://your-host:8765/api/mcp` with the header
`Authorization: Bearer TOKEN`. A read token only sees the read tools. Nothing to install on the agent's machine.

## Ask in plain words
`POST /api/v1/ask` with `{"text": "what is on the shopping list"}` (write token) returns `result.reply`, a sentence to
speak, and `result.did`, the changes made. It uses a model on your own computers. See `devices.md` for voice and glasses.

## Invitations
`prepare_invitation` makes a message and a reply link for a planned dinner; `list_invitations` reads the replies. The
app sends nothing. Send the message yourself, or let your agent send it only after you say so.

## Guests and allergies
Agents can list guests, check a recipe against their allergies and add an allergy. No agent operation removes an allergy
or deletes a guest; a person does that in the web page. The check can miss things and never means a dish is safe.

On a copy that strangers can reach, set `RECIPEINATOR_GUESTS=off` to turn the guest pages off.

## Cook along
An agent can start a recipe (`cook_start`), say `next`, `back`, `repeat` or a step number (`cook_step`), and read the
current step (`cook_current`). Turn on "Share my place" in cook mode and the page follows along.
