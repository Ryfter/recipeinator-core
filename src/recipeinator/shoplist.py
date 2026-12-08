"""Shopping-list extras, checked state, aisle lookup, and versioning."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

AISLES: tuple[str, ...] = (
    "Produce",
    "Meat and fish",
    "Dairy and eggs",
    "Bakery",
    "Dry goods and pasta",
    "Cans and jars",
    "Spices and baking",
    "Oils and sauces",
    "Frozen",
    "Drinks",
    "Household",
    "Other",
)
AISLE_ORDER = AISLES

_EXTRAS_KEY = "shopping_extras"
_CHECKED_KEY = "shopping_checked"
_OVERRIDES_KEY = "aisle_overrides"
_LIST_KEY = "shopping_list"

_KEYWORDS_RAW: dict[str, str] = {
    "Produce": (
        "apple, banana, orange, lemon, lime, grape, strawberry, blueberry, "
        "raspberry, blackberry, cherry, cranberry, pear, peach, plum, mango, "
        "pineapple, melon, watermelon, kiwi, avocado, tomato, potato, "
        "sweet potato, onion, red onion, white onion, yellow onion, "
        "spring onion, garlic, carrot, celery, cucumber, lettuce, "
        "butter lettuce, spinach, kale, cabbage, broccoli, cauliflower, "
        "zucchini, courgette, squash, butternut squash, pumpkin, corn, "
        "sweetcorn, pea, green bean, runner bean, broad bean, french bean, "
        "bell pepper, pepper, capsicum, chili, chilli, jalapeno, jalapeño, "
        "poblano, habanero, mushroom, ginger, ginger root, basil, cilantro, "
        "coriander, parsley, mint, rosemary, thyme, sage, dill, chives, "
        "scallion, leek, shallot, radish, beet, beetroot, turnip, parsnip, "
        "eggplant, aubergine, artichoke, asparagus, brussels sprout, "
        "bok choy, arugula, rocket, salad, spring green, salad green, "
        "fresh herb, herb, fruit, vegetable, fig, date, apricot, nectarine, "
        "tangerine, clementine, grapefruit, passion fruit, pomegranate, "
        "coconut, plantain, lychee, persimmon, quince, rhubarb, watercress, "
        "endive, radicchio, fennel, okra, rutabaga, yam, cassava, taro, "
        "lemongrass, lemon grass, curry leaf, horseradish, sprout, "
        "microgreen, guacamole, coleslaw, mange tout"
    ),
    "Meat and fish": (
        "chicken, chicken breast, chicken thigh, chicken drumstick, beef, "
        "ground beef, beef mince, mince, pork, ground pork, pork chop, lamb, "
        "lamb chop, turkey, ground turkey, duck, bacon, ham, sausage, "
        "salami, pepperoni, prosciutto, pancetta, chorizo, meatball, steak, "
        "beef steak, meat, fish, seafood, salmon, tuna, cod, haddock, "
        "tilapia, trout, sea bass, bass, sardine, anchovy, shrimp, prawn, "
        "crab, lobster, mussel, clam, oyster, squid, calamari, scallop, "
        "halibut, sole, mackerel, herring, eel, monkfish, snapper, "
        "swordfish, flounder, catfish, perch, roe, caviar, liver, kidney, "
        "tongue, brisket, sirloin, tenderloin, fillet, filet, drumstick, "
        "rib, spare rib, pate"
    ),
    "Dairy and eggs": (
        "milk, oat milk, almond milk, soy milk, rice milk, cheese, cheddar, "
        "mozzarella, parmesan, feta, goat cheese, cottage cheese, "
        "cream cheese, blue cheese, brie, camembert, gouda, edam, "
        "gorgonzola, ricotta, mascarpone, paneer, halloumi, quark, butter, "
        "salted butter, cream, double cream, single cream, heavy cream, "
        "whipped cream, sour cream, crème fraîche, creme fraiche, yogurt, "
        "yoghurt, egg, egg white, egg yolk, buttermilk, kefir, custard, whey"
    ),
    "Bakery": (
        "bread, white bread, brown bread, wholemeal bread, rye bread, "
        "sourdough, loaf, roll, dinner roll, sausage roll, burger bun, "
        "hot dog bun, bun, cinnamon bun, garlic bread, banana bread, "
        "soda bread, cornbread, bagel, croissant, muffin, english muffin, "
        "baguette, ciabatta, brioche, focaccia, tortilla, wrap, pita, pitta, "
        "naan, chapati, paratha, pretzel, donut, doughnut, biscuit, scone, "
        "cookie, cookies, brownie, cake, pastry, puff pastry, filo pastry, "
        "phyllo, pizza dough, dough, crumpet, panettone, challah, babka"
    ),
    "Dry goods and pasta": (
        "pasta, spaghetti, penne, fusilli, macaroni, linguine, linguini, "
        "fettuccine, rigatoni, ziti, orecchiette, farfalle, orzo, noodle, "
        "ramen, udon, soba, rice, basmati rice, jasmine rice, brown rice, "
        "wild rice, arborio rice, quinoa, couscous, bulgur, bulgur wheat, "
        "barley, farro, millet, semolina, polenta, oat, oatmeal, porridge, "
        "porridge oat, rolled oat, cornflake, bran, lentil, chickpea, "
        "chick pea, bean, black bean, kidney bean, cannellini bean, "
        "borlotti bean, adzuki bean, mung bean, butter bean, lima bean, "
        "split pea, almond, walnut, pecan, cashew, pistachio, hazelnut, "
        "peanut, sunflower seed, pumpkin seed, chia seed, flaxseed, linseed, "
        "sesame seed, seed, nut, trail mix, raisin, sultana, currant, "
        "dried fruit, dried apricot, dried mango, dried cranberry, cereal, "
        "granola, muesli, cracker, oatcake, rice cake, crisp, potato crisp, "
        "tortilla chip, corn chip, popcorn, breadcrumb, lasagne sheet, "
        "pasta sheet"
    ),
    "Cans and jars": (
        "canned, tinned, jarred, pickled, coconut milk, canned coconut milk, "
        "evaporated milk, condensed milk, sweetened condensed milk, "
        "chicken broth, beef broth, vegetable broth, chicken stock, "
        "beef stock, vegetable stock, stock cube, stock, broth, bouillon, "
        "tomato soup, chicken soup, soup, tomato paste, tomato puree, "
        "tomato purée, tomato sauce, pasta sauce, pesto sauce, apple sauce, "
        "apple butter, chopped tomato, passata, canned tomato, canned tuna, "
        "canned salmon, canned chicken, canned corn, canned pea, "
        "canned bean, canned chickpea, canned mushroom, canned green bean, "
        "tinned tomato, tinned tuna, tin of tuna, tin of tomato, tin of bean, "
        "jam, jelly, marmalade, honey, maple syrup, syrup, peanut butter, "
        "almond butter, cashew butter, tahini, hummus, miso, curry paste, "
        "chili paste, chilli paste, harissa, pesto, salsa, olive, caper, "
        "pickle, gherkin, cornichon, chutney, relish, lemon curd, "
        "applesauce, pie filling, sun dried tomato, artichoke heart"
    ),
    "Spices and baking": (
        "cinnamon, cinnamon stick, ground cinnamon, cumin, ground cumin, "
        "paprika, smoked paprika, turmeric, ground turmeric, oregano, "
        "dried oregano, dried basil, dried parsley, dried thyme, "
        "dried sage, dried mint, dried herb, mixed herb, dried mixed herb, "
        "black pepper, white pepper, peppercorn, salt, sea salt, table salt, "
        "kosher salt, garlic powder, onion powder, garlic salt, onion salt, "
        "chili flake, chilli flake, red pepper flake, cayenne, nutmeg, "
        "ground nutmeg, clove, allspice, cardamom, saffron, star anise, "
        "fennel seed, mustard seed, coriander seed, ground coriander, "
        "ground ginger, garam masala, curry powder, chili powder, "
        "chilli powder, taco seasoning, seasoning, mixed spice, "
        "pumpkin pie spice, five spice, chinese five spice, "
        "herbes de provence, bay leaf, vanilla, vanilla extract, "
        "vanilla essence, vanilla bean, almond extract, lemon extract, "
        "baking powder, baking soda, bicarbonate of soda, bicarbonate, "
        "cream of tartar, yeast, flour, plain flour, self raising flour, "
        "wholemeal flour, almond flour, oat flour, rice flour, "
        "chickpea flour, gram flour, cornflour, corn starch, cornmeal, "
        "potato starch, arrowroot, cocoa powder, cocoa, cocoa butter, "
        "chocolate chip, chocolate, milk chocolate, dark chocolate, "
        "white chocolate, ground almond, sugar, brown sugar, caster sugar, "
        "icing sugar, powdered sugar, granulated sugar, demerara sugar, "
        "golden syrup, treacle, molasses, malt, gelatin, gelatine, agar, "
        "pectin, food colouring, food coloring, sprinkle, icing, frosting, "
        "marzipan, fondant, rose water"
    ),
    "Oils and sauces": (
        "oil, olive oil, extra virgin olive oil, sunflower oil, vegetable oil, "
        "coconut oil, sesame oil, canola oil, rapeseed oil, avocado oil, "
        "walnut oil, peanut oil, grapeseed oil, safflower oil, mustard oil, "
        "chili oil, chilli oil, garlic oil, cooking spray, oil spray, "
        "spray oil, soy sauce, fish sauce, worcestershire sauce, hot sauce, "
        "chili sauce, chilli sauce, garlic sauce, ketchup, tomato ketchup, "
        "mustard, dijon mustard, wholegrain mustard, english mustard, "
        "mayonnaise, mayo, vinegar, balsamic vinegar, red wine vinegar, "
        "white wine vinegar, apple cider vinegar, cider vinegar, "
        "rice vinegar, malt vinegar, salad dressing, vinaigrette, "
        "barbecue sauce, bbq sauce, teriyaki sauce, hoisin sauce, "
        "oyster sauce, sriracha, tabasco, mirin, ponzu, cooking wine, "
        "aioli, chimichurri, steak sauce, cocktail sauce, gravy, sauce"
    ),
    "Frozen": (
        "frozen, ice cream, chocolate ice cream, vanilla ice cream, "
        "strawberry ice cream, frozen pea, frozen corn, frozen vegetable, "
        "frozen fruit, frozen berry, frozen pizza, gelato, sorbet, "
        "popsicle, ice pop, ice, ice cube, crushed ice, fish finger, "
        "fish stick, french fry, hash brown, frozen yogurt, frozen yoghurt, "
        "potato waffle"
    ),
    "Drinks": (
        "drink, coffee, coffee bean, ground coffee, decaf coffee, "
        "instant coffee, tea, green tea, black tea, herbal tea, "
        "chamomile tea, peppermint tea, juice, apple juice, orange juice, "
        "cranberry juice, grape juice, pineapple juice, tomato juice, "
        "grapefruit juice, soda, cream soda, soda water, cola, root beer, "
        "ginger beer, ginger ale, lemonade, fizzy drink, energy drink, "
        "sports drink, sparkling water, mineral water, water, tonic, "
        "tonic water, beer, ale, lager, stout, porter, wine, red wine, "
        "white wine, rose wine, champagne, prosecco, cider, apple cider, "
        "whisky, whiskey, vodka, gin, rum, tequila, brandy, cognac, "
        "liqueur, spirit, smoothie, milkshake, kombucha, hot chocolate, "
        "drinking chocolate, cordial, lemon squash, orange squash, "
        "fruit squash, coconut water, seltzer"
    ),
    "Household": (
        "detergent, laundry detergent, washing powder, laundry liquid, "
        "laundry pod, fabric conditioner, stain remover, bleach, cleaner, "
        "cleaning spray, disinfectant, antiseptic, soap, hand soap, "
        "dish soap, washing up liquid, dishwashing liquid, dishwasher tablet, "
        "dishwasher pod, dishwasher salt, rinse aid, shampoo, conditioner, "
        "hair conditioner, body wash, shower gel, toothpaste, toothbrush, "
        "dental floss, floss, toilet paper, toilet roll, kitchen roll, "
        "paper towel, kitchen towel, tissue, cotton pad, cotton ball, "
        "bin bag, trash bag, rubbish bag, bin liner, cling film, plastic wrap, "
        "foil, aluminium foil, aluminum foil, baking paper, parchment paper, "
        "baking tray, sponge, scourer, air freshener, candle, match, "
        "lighter fluid, battery, light bulb, bulb, broom, mop, dustpan, "
        "glove, rubber glove, cleaning glove, zip bag, freezer bag, "
        "storage bag, sandwich bag, deodorant, antiperspirant, razor, "
        "shaving foam, sunscreen, sun cream, nappy, diaper, window cleaner, "
        "oven cleaner, drain cleaner, toilet cleaner, bathroom cleaner, "
        "floor cleaner, glass cleaner, furniture polish, washing soda, borax"
    ),
    "Other": "",
}

_BOOST_WORDS = frozenset({"frozen", "canned", "tinned", "jarred", "pickled"})


def _singular(word: str) -> str:
    if word in {"cookies", "brownies"}:
        return word[:-1]
    if word == "pies":
        return "pie"
    if word == "leaves":
        return "leaf"
    if word == "loaves":
        return "loaf"
    if len(word) <= 2:
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith(("oes", "ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _tokens(text: Any) -> tuple[str, ...]:
    words = re.findall(r"[^\W_]+", str(text or "").lower(), flags=re.UNICODE)
    return tuple(_singular(word) for word in words)


_MATCHES: tuple[tuple[tuple[str, ...], str, int], ...] = tuple(
    (tokens, aisle, aisle_index)
    for aisle_index, aisle in enumerate(AISLES)
    for keyword in _KEYWORDS_RAW.get(aisle, "").split(",")
    if (tokens := _tokens(keyword))
)


def aisle_for(name: Any) -> str:
    tokens = _tokens(name)
    if not tokens:
        return "Other"
    best_aisle = "Other"
    best_score: tuple[int, int, int, int] | None = None
    for keyword, aisle, aisle_index in _MATCHES:
        width = len(keyword)
        if width > len(tokens):
            continue
        if not any(
            tokens[start : start + width] == keyword
            for start in range(len(tokens) - width + 1)
        ):
            continue
        boost = (
            1
            if width == 1 and len(tokens) > 1 and keyword[0] in _BOOST_WORDS
            else 0
        )
        score = (boost, width, sum(len(part) for part in keyword), -aisle_index)
        if best_score is None or score > best_score:
            best_score = score
            best_aisle = aisle
    return best_aisle


def _setting(store: Any, key: str) -> str:
    getter = getattr(store, "get_setting", None)
    if not callable(getter):
        return ""
    try:
        value = getter(key)
    except TypeError:
        try:
            value = getter(key, "")
        except Exception:
            return ""
    except Exception:
        return ""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _save_setting(store: Any, key: str, value: str) -> None:
    setter = getattr(store, "set_setting", None)
    if not callable(setter):
        raise AttributeError("store.set_setting is required")
    setter(key, value)


def _load_json(raw: str) -> Any:
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def list_extras(store: Any) -> list[dict[str, str]]:
    data = _load_json(_setting(store, _EXTRAS_KEY))
    if not isinstance(data, list):
        return []
    by_key: dict[str, dict[str, str]] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        name = _clean(item.get("name", ""))
        if not name or len(name) > 80:
            continue
        note = _clean(item.get("note", ""))[:120]
        by_key[name.casefold()] = {"name": name, "note": note}
    return list(by_key.values())[:300]


def _save_extras(store: Any, extras: list[dict[str, str]]) -> None:
    _save_setting(store, _EXTRAS_KEY, json.dumps(extras, ensure_ascii=False))


def add_extra(store: Any, name: Any, note: Any = "") -> bool:
    clean_name = _clean(name)
    clean_note = _clean(note)
    if not 1 <= len(clean_name) <= 80 or len(clean_note) > 120:
        return False
    extras = list_extras(store)
    key = clean_name.casefold()
    for extra in extras:
        if extra["name"].casefold() == key:
            extra["note"] = clean_note
            _save_extras(store, extras)
            return True
    if len(extras) >= 300:
        return False
    extras.append({"name": clean_name, "note": clean_note})
    _save_extras(store, extras)
    return True


def remove_extra(store: Any, name: Any) -> bool:
    key = _clean(name).casefold()
    if not key:
        return False
    extras = list_extras(store)
    remaining = [extra for extra in extras if extra["name"].casefold() != key]
    if len(remaining) == len(extras):
        return False
    _save_extras(store, remaining)
    return True


def item_key(name: Any) -> str:
    return " ".join(str(name or "").lower().split())


def checked_keys(store: Any) -> set[str]:
    data = _load_json(_setting(store, _CHECKED_KEY))
    if not isinstance(data, list):
        return set()
    keys: set[str] = set()
    for item in data:
        key = item_key(item)
        if key:
            keys.add(key)
    return keys


def _save_checked(store: Any, keys: set[str]) -> None:
    _save_setting(
        store, _CHECKED_KEY, json.dumps(sorted(keys), ensure_ascii=False)
    )


def set_checked(store: Any, name: Any, checked: bool) -> None:
    key = item_key(name)
    if not key:
        return
    keys = checked_keys(store)
    if checked:
        keys.add(key)
    else:
        keys.discard(key)
    _save_checked(store, keys)


def clear_checked(store: Any) -> None:
    _save_setting(store, _CHECKED_KEY, "[]")


def _canonical_aisle(value: Any) -> str | None:
    clean = _clean(value).casefold()
    for aisle in AISLES:
        if clean == aisle.casefold():
            return aisle
    return None


def _load_overrides(store: Any) -> dict[str, str]:
    data = _load_json(_setting(store, _OVERRIDES_KEY))
    if not isinstance(data, dict):
        return {}
    overrides: dict[str, str] = {}
    for key, value in data.items():
        aisle = _canonical_aisle(value)
        clean_key = item_key(key)
        if clean_key and aisle:
            overrides[clean_key] = aisle
    return overrides


def set_aisle(store: Any, name: Any, aisle: Any) -> None:
    canonical = _canonical_aisle(aisle)
    if canonical is None:
        raise ValueError(f"Unknown aisle: {aisle!r}")
    key = item_key(name)
    if not key:
        return
    overrides = _load_overrides(store)
    overrides[key] = canonical
    _save_setting(
        store,
        _OVERRIDES_KEY,
        json.dumps(overrides, ensure_ascii=False, sort_keys=True),
    )


def aisle_of(store: Any, name: Any) -> str:
    override = _load_overrides(store).get(item_key(name))
    if override:
        return override
    return aisle_for(name)


def version(store: Any) -> str:
    raw_list = _setting(store, _LIST_KEY)
    try:
        shopping_list: Any = json.loads(raw_list) if raw_list.strip() else ""
    except (TypeError, ValueError):
        shopping_list = raw_list.strip()
    payload = {
        "shopping_list": shopping_list,
        "extras": list_extras(store),
        "checked": sorted(checked_keys(store)),
        "aisle_overrides": _load_overrides(store),
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:12]
