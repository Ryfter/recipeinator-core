# Setting up AI in Recipeinator

Recipeinator works fully without AI. AI adds optional helpers: tidying a converted recipe, comparing two answers, and
"Suggest a week with AI" on the meal plan page. You choose where the AI runs.

## Choose where the AI runs

| Choice | Your recipes leave your computer? | Cost | Good for |
|---|---|---|---|
| **On this computer** (LM Studio, Ollama) | No | Free after you download a model | Privacy, no accounts, planning and tidying |
| **On another computer in your home** (a stronger PC or Mac running the same programs) | Only to your own network | Free | A weak laptop using a strong desktop |
| **Online provider** (an API key from a company) | Yes, the text you send goes to that company | Pay per use, usually small | Weak computers, or the best answers |

The app shows a warning before anything is sent to an online provider. You can tick "Don't ask again" for a provider
you trust. Local providers never show the warning.

## The easy way: add it in the app

Open **Settings**, then **AI models**, enter the address and model name (plus a key for an online service) and press
**Add and test**. No restart needed. The config-file way below also works.

## Option 1: run a model on your own computer

Recipeinator talks to any program that offers an OpenAI-compatible address. Two easy ones:

1. Install **LM Studio** (lmstudio.ai) or **Ollama** (ollama.com).
2. Download a model inside the program and start its local server. LM Studio: the "Developer" tab, Start Server
   (address `http://127.0.0.1:1234/v1`). Ollama: it serves `http://127.0.0.1:11434/v1` after you run a model once.
3. Add it to your Recipeinator config file (the one you start the app with):

```toml
[[ai_provider]]
id = "local"
label = "Local model"
base_url = "http://127.0.0.1:1234/v1"
model = "the-exact-model-name-shown-by-the-program"
timeout_seconds = 300
```

4. Restart Recipeinator. "Suggest a week with AI" now lists "Local model (on this computer)".

### What computers can do this
These are rough guides, because model sizes and programs change quickly. The model must fit in memory, so what matters
most is memory (RAM on a Mac, graphics-card memory on a PC):

- **8 GB of memory:** small models (around 3 to 4 billion parameters). Fine for tidying a recipe, weak for planning a week.
- **16 GB:** models around 7 to 12 billion parameters. A reasonable planner on many Macs and gaming PCs.
- **32 GB or more** (for example a recent Mac with 32 GB or more of unified memory, or a PC with a 24 GB graphics card):
  models around 20 to 30 billion parameters. The best local results.
- Older computers without a graphics card can run small models, slowly. If a request takes minutes, raise
  `timeout_seconds` or use an online provider.

For scale: on one 24 GB Mac a 26-billion model failed to load beside normal apps, while a 12-billion Gemma read a
recipe card correctly in under a minute. Reading photos needs a model that accepts images.

Start with a mid-size "instruct" model from the program's own catalog. If answers are poor, try a larger one.

### Using a stronger computer on your network
Run LM Studio or Ollama on the strong machine, turn on its "serve on local network" option, and use that machine's
name in `base_url`, for example `http://studio.local:1234/v1`. Recipeinator will label it "(on your network)".
Only do this on a network you trust.

## Option 2: use an online provider with an API key

1. Create an account with a provider and make an API key (OpenRouter, OpenAI, Google Gemini and others offer
   OpenAI-compatible addresses).
2. Put the key in an environment variable on the computer that runs Recipeinator. **Never paste the key into the
   config file.** Example for the current terminal session: `export OPENROUTER_API_KEY=your-key`.
3. Add the provider, naming the variable:

```toml
[[ai_provider]]
id = "cloud"
label = "Online provider"
base_url = "https://openrouter.ai/api/v1"
model = "the-model-name-from-the-provider"
api_key_env = "OPENROUTER_API_KEY"
timeout_seconds = 120
```

4. Restart Recipeinator. The first time you use it you get the privacy warning described above.

What an online provider receives for the meal planner: recipe titles, tags, serving counts, when you last made each
one, your household size, your pantry list and the note you type. It does not receive recipe text, sources or notes.

You can list up to two providers; the AI tidy-up screen can compare them side by side.

## If something goes wrong
- "Could not be reached": the program is not running, or the address or port is wrong.
- Timeouts: bigger models are slower; raise `timeout_seconds`.
- Odd or empty suggestions: the app only keeps suggestions that match real saved recipes and tells you how many it
  dropped. Try a larger model, or add a note such as "pick only from my saved recipes".
