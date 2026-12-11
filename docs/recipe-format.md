# Recipe Markdown Format

Each recipe is stored as a single Markdown file following one known-good layout. The format is strict enough for exact round-trip rendering and parsing without an external Markdown parser, while remaining clean and readable by hand.

## General Layout Rules

- Separate every top-level block (headings, tables, paragraphs, lists, image line, final blockquote) with **one blank line**.
- Do **not** put blank lines inside tables or inside the instructions list.
- End the file with **exactly one trailing newline** (`\n`).
- Inside any table cell, escape a literal pipe `|` as `\|`; it is unescaped when parsed.
- Surrounding whitespace on field values, table cells, and instructions is stripped as intended normalization on render and parse.
- Rendering raises `ValueError` for unrepresentable inputs: an empty or multi-line title, an empty `recipe_id`, an empty or multi-line instruction, an empty ingredient name, any table cell, Recipe Info value, or picture path containing a newline, extra pictures without a lead picture, a blank extra picture path, duplicate picture paths, or `story`/`notes` text with any line starting with `#` or a last paragraph starting with `> **Source note:**` (or `\> **Source note:**`).

## Sections (in order)

1. **Title** (required): `# {title}` on the first line.
2. **`## Recipe Info`** (required): a two-column table with header `| Field | Value |` and separator `|---|---|`.
   - `Recipe ID` always comes first and carries the recipe's identifier.
   - Remaining standard fields follow `INFO_FIELDS` order:
     `Recipe ID`, `Source type`, `Source`, `Source relation`, `Creator`, `Family`, `Friend of`, `Shared by`, `Book`, `Page`, `Video timestamp`, `Servings`, `Prep time`, `Cook time`, `Total time`, `Category`, `Cuisine`, `Difficulty`, `Status`, `Flag`, `Rating`, `Review`, `Made`, `Tags`, `Cookbooks`, `Variant of`, `Variant`, `Captured`, `Capture type`, `Conversion`, `Import review`.
   - `Source type` (optional): one of `Family`, `Friend`, `Video`, `Website`, `Cookbook`. The older value `Recipe book` is still read and becomes `Cookbook`.
   - `Book` (optional): the cookbook a recipe came from, shown on the recipe page as **Cookbook** (stored as `Book`, which is also the Google Sheet column). A recipe with Source type `Cookbook` and no `Book` shows `Unknown`. `Cookbooks` is separate: the owner's own collections.
   - `Capture type` (optional): how the recipe came in; one of `Photo`, `Web page`, `PDF`, `Document`, `Text`, `Video`, `Typed`, `Other app file`, `Zip import`. Set by the importers.
   - `Source relation` (optional): one of `Based on`, `Inspired by`, `Modified from`. Dropped on public export whenever `Source` is dropped. The converter fills `Source` and `Source relation` automatically from a leading "Based on / Inspired by / Adapted from / Modified from" line with a link.
   - `Conversion` (optional): one-line origin note written when the importer converted or an AI tidied the recipe (what it was converted from, the date, and anything to double-check). It is shown in Recipe info only, with no warning on the page. Imports that needed an AI step also carry `Import review: Needs review`.
   - `Flag` (optional): one of `Thumbs up`, `Thumbs down`.
   - `Rating` (optional): one of `1`, `2`, `3`, `4`, `5`.
   - `Review` (optional): single-line review note, up to 280 characters. Dropped on public export (`Flag` and `Rating` are kept).
   - `Made` (optional): comma-separated ISO dates (`YYYY-MM-DD`, separator `", "`), one entry per make, stored in append order (the order entries were added). Repeats on the same day are allowed and counted; the field is omitted when there are no makes (never an empty row). Validation reports `BAD_MADE` if any entry is blank, not `YYYY-MM-DD`, not a real calendar date, before `1900-01-01`, or if there are more than 1,000 entries (future dates pass validation; the store rejects them when adding). Dropped on public export and when creating new variants, kept when scaling, and read by Google Sheet sync for the read-only `Last made` and `Times made` columns.
   - `Variant of` records the original recipe's `Recipe ID`, and `Variant` holds a short label describing the variation (for example, `Instant Pot`).
   - Any additional custom fields appear after the standard fields in their original order.
   - **Never include a row with an empty value** — empty or whitespace-only fields are omitted.
3. **`## Story`** (optional): free-form text (may be multi-line or multi-paragraph). Omitted when unset.
4. **`## Picture`** (optional): a lead image line `![lead image](PATH)` followed by zero or more extra image lines `![picture](PATH)`, rendered as one block with no blank lines between (blank lines between entries are tolerated on parse and normalized away on render). Omitted when no lead picture is set. Managed pictures saved by Recipeinator use the path form `pictures/<recipe-id>/<hash>.<ext>` (16 lowercase hex chars and `.jpg`, `.png`, or `.webp`), relative to the database's media folder; legacy or hand-edited paths remain valid Markdown text.
5. **`## Ingredient List`** (required): a four-column table with header `| Amount | Unit | Ingredient | Preparation |` and separator `|---:|---|---|---|`.
   - Each row is formatted as `| amount | unit | name | preparation |`.
   - `Ingredient` is required; `Amount`, `Unit`, and `Preparation` may be empty.
   - An empty cell is rendered with exactly two spaces between pipes (`|  |`) and parsed back as `None`.
   - **Canonical measurements** (applied by all import parsers and by **Settings > Tidy measurements**):
     - **Amounts**: ASCII only — whole numbers (`2`), fractions (`1/2`), or mixed numbers with a single space (`1 1/2`). Unicode fraction glyphs (`¼ ½ ¾ ⅓ ⅔ ⅛ ⅜ ⅝ ⅞`, including combined forms like `1½`) and fraction slashes (`⁄`) become ASCII fractions. Decimals that equal a common fraction (`0.5`, `0.25`, `0.75`, `0.125`, `0.375`, `0.625`, `0.875`, `0.33`/`0.333`, `0.67`/`0.667`, and mixed forms like `1.5`) become fractions; other decimals (`0.4`, `1.2`) stay as written. Ranges use an ASCII hyphen (`a-b`, e.g., `2-3`, `1/2-3/4`).
     - **Units**: one lowercase singular spelling per unit: `cup`, `tbsp`, `tsp`, `fl oz`, `lb`, `oz`, `qt`, `pt`, `gal`, `g`, `kg`, `ml`, `l`, and singular count/container units (`can`, `package`, `clove`, `slice`, `stick`, `stalk`, `bunch`, `dash`, `pinch`, `jar`, `sprig`, `head`, `piece`, `bottle`, `box`, `bag`, `envelope`, `handful`). Variants map to the canonical spelling (`c.`/`cups` → `cup`, `tablespoons` → `tbsp`, `teaspoons` → `tsp`, `lb.`/`pounds` → `lb`, `pkg`/`packages` → `package`, `cans` → `can`, `cloves` → `clove`). Count units use singular canonical form everywhere; scaling, unit conversion, and shopping totals accept singular canonical units directly.
     - **Ambiguous `t`/`t.`/`T`/`T.`**: never guessed during library cleanup — **Tidy measurements** lists each occurrence under *Needs your choice* (`tsp`, `tbsp`, or `leave`, defaulting to `leave`). During new imports, lowercase `t`/`t.` maps to `tsp` and uppercase `T`/`T.` maps to `tbsp` only when letter case is preserved in the source text (not ALL CAPS).
     - **Ingredient names**: leading list bullets (`- `, `* `, `• `, `– `) are stripped on import and in library cleanup.
6. **`## Instructions`** (required): a numbered list (`1. ...`, `2. ...`) with one step per line and no blank lines between items.
7. **`## Notes`** (optional): free-form text (may be multi-line). Omitted when unset.
8. **Source note blockquote** (optional): a final blockquote `> **Source note:** TEXT`. A stray leading backslash (`\> **Source note:** TEXT`) is also accepted on parse and normalized to `>` on render.

## Sub-recipe Groups

Either `## Ingredient List` or `## Instructions` (independently of the other) may divide its items into named sub-recipe parts using `### <label>` subsection headings.

- **Ungrouped items first**: If a section has leading items before the first group, they appear directly under the `##` heading as a normal table or numbered list, followed by one blank line and the first `### <label>` heading. If the first group begins at index `0`, the `### <label>` heading appears directly after the `##` heading (separated by one blank line) with no leading table or list.
- **Layout**: Each `### <label>` heading is followed by one blank line and then its items.
  - Inside `## Ingredient List`, every group renders a full four-column table (including the `| Amount | Unit | Ingredient | Preparation |` header and `|---:|---|---|---|` separator).
  - Inside `## Instructions`, every group renders a numbered list whose numbering restarts at `1.` (on parse, both restarted and continuous numbering are accepted, and the blank line after `### <label>` is optional).
  - Every block is separated by one blank line, and when a section has no groups the output is identical to the flat format.
- **Model fields**: `Recipe.ingredient_groups` and `Recipe.instruction_groups` are `dict[int, str]` mappings from the 0-based index of the first item in each group (in `ingredients` / `instructions`) to its plain-text label (no trailing colon, no leading `#`). A group spans from its key up to the next key or the end of the list; items before the smallest key are ungrouped.
- **Render errors (`ValueError`)**: For either group dict, rendering rejects any key that is not an `int` (or is a `bool`), is `< 0`, or is `>= len(list)` (so groups cannot be empty or attached to an empty list); and any label that contains a newline, is empty/whitespace-only after stripping, or starts with `#` after stripping. Labels are stripped of surrounding whitespace on render.
- **Parse errors (`ValueError`)**: A `###` line with an empty label (`###` alone or whitespace-only) or a group with no items (no lines at all, or an ingredient table with zero data rows) raises `ValueError` referencing the 1-based line number of the `###` heading. Lines starting with `####` are not group headings and fail table/list parsing.

```markdown
## Ingredient List

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 1 | pinch | salt |  |

### For the crust

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 1 ½ | cups | flour |  |
| ½ | cup | butter | cold, cubed |

## Instructions

### Crust

1. Rub the butter into the flour.
2. Press into a tart pan and bake 15 minutes.
```

## Golden Example

```markdown
# Creamy Garlic Chicken

## Recipe Info

| Field | Value |
|---|---|
| Recipe ID | creamy-garlic-chicken |
| Source type | Video |
| Source | [YouTube video](https://youtube.com/watch?v=VIDEO_ID) |
| Creator | Channel Name |
| Video timestamp | 03:42–09:18 |
| Servings | 4 |
| Prep time | 15 minutes |
| Cook time | 30 minutes |
| Total time | 45 minutes |
| Category | Dinner |
| Cuisine | American |
| Difficulty | Easy |
| Status | Untested |
| Tags | chicken, weeknight, skillet |
| Captured | 2026-08-29 |

## Ingredient List

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 4 | whole | chicken breasts | pounded evenly |
| 1 | tsp | kosher salt | divided |
| ½ | tsp | black pepper |  |
| 2 | tbsp | olive oil |  |
| 4 | cloves | garlic | minced |
| 1 | cup | heavy cream |  |
| ½ | cup | Parmesan cheese | finely grated |

## Instructions

1. Pound the chicken breasts to an even thickness. Season with salt and black pepper.
2. Heat the olive oil in a large skillet over medium-high heat.
3. Cook the chicken for approximately five minutes per side. Remove it from the skillet.
4. Add the garlic and cook for 30 seconds.
5. Add the heavy cream and Parmesan. Simmer for five minutes, stirring occasionally.
6. Return the chicken to the skillet and cook until its internal temperature reaches 165°F.

> **Source note:** The creator did not state the exact quantity of Parmesan. The listed amount is estimated from the video.
```
