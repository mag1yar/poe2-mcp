"""Is a craft worth it: one action repeated until success, cost vs sale price.

Model (Craft of Exile cost calculator, crafting.md §3): independent attempts with
chance p (craft_sim), attempt cost c = currency + omens + restoring the item. Cost is
c x attempts: mean c/p, median and p90 from the geometric distribution. Break-even:
the sale price that covers the mean cost, and the chance per attempt that would.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from . import craft_sim
    from .api import currency_exchange as cx
except ImportError:
    from src import craft_sim
    from src.api import currency_exchange as cx

UNITS = tuple(cx.QUOTES)  # exalted, chaos, divine

_ORB_NAMES = {
    "transmutation": "Orb of Transmutation",
    "augmentation": "Orb of Augmentation",
    "regal": "Regal Orb",
    "exalted": "Exalted Orb",
    "chaos": "Chaos Orb",
    "annulment": "Orb of Annulment",
}


def currency_name(key: str) -> str:
    """English item name of a craft_sim currency key (greater_exalted -> Greater Exalted Orb)."""
    tier, _, family = key.rpartition("_")
    name = _ORB_NAMES[family]
    return f"{tier.title()} {name}" if tier else name


def omen_name(key: str) -> str:
    return "Omen of " + key.replace("_", " ").title()


def profit(
    p: float, attempt_cost: float, sell_price: Optional[float] = None, restore: float = 0.0
) -> Optional[Dict[str, Any]]:
    """Cost and risk of repeating one action until success. None if p == 0.

    attempt_cost: currency + omens of one attempt; restore: paid after each failure
    only, so n attempts cost n * attempt_cost + (n - 1) * restore.
    """
    tries = craft_sim.attempts(p)
    if tries is None:
        return None

    def cost(n: float) -> float:
        return n * attempt_cost + (n - 1) * restore

    out: Dict[str, Any] = {
        "attempts": tries,
        "cost_mean": cost(tries["mean"]),
        "cost_median": cost(tries["median"]),
        "cost_p90": cost(tries["p90"]),
        "break_even_price": cost(tries["mean"]),
    }
    if sell_price is not None:
        out["profit_mean"] = sell_price - out["cost_mean"]
        out["profit_p90"] = sell_price - out["cost_p90"]
        step = attempt_cost + restore
        # mean cost = step / p - restore <= sell  <=>  p >= step / (sell + restore)
        need = step / (sell_price + restore)
        out["break_even_chance"] = need if need <= 1 else None  # None: never pays off
        # n attempts fit when n * step - restore <= sell; with step = 0 any number fits
        n = math.floor((sell_price + restore) / step) if step > 0 else None
        out["affordable_attempts"] = n
        out["chance_in_budget"] = 1.0 if n is None else 1 - (1 - p) ** n
    return out


async def exchange_prices(
    names: Iterable[str], league: Optional[str], unit: str, exchange=None
) -> Tuple[Dict[str, Optional[float]], str, str]:
    """({name: price in unit or None}, league, note) from the newest Currency Exchange hour.

    Uses the exchange cache (at most a few requests, no new network path). A pair with
    no direct market is converted through another quote currency.
    """
    exchange = exchange or cx.default_exchange()
    snapshots, note = await exchange.load(hours=3, only_newest=True)
    snapshots = {h: m for h, m in snapshots.items() if m}
    names = list(names)
    if not snapshots:
        return {n: None for n in names}, league or "", note or "no Currency Exchange data"
    hour = max(snapshots)
    markets = snapshots[hour]
    found, _ = cx._pick_league({hour: markets}, league)
    if found is None:
        return (
            {n: None for n in names},
            league or "",
            f"league '{league or cx._env_league()}' not on the exchange",
        )
    quote = cx.QUOTES[unit]

    def rate(item: str, q: str) -> Optional[float]:
        if item == q:
            return 1.0
        m = cx.market_quote(markets, found, item, q)
        if m and m["rate"]:
            return m["rate"]
        back = cx.market_quote(markets, found, q, item)  # GGG may list it the other way
        return 1 / back["rate"] if back and back["rate"] else None

    prices: Dict[str, Optional[float]] = {}
    for name in names:
        ids = [
            i
            for i in cx._match_items({hour: markets}, found, name)
            if cx.item_name(i).lower() == name.lower()
        ]
        price = None
        if len(ids) == 1:
            price = rate(ids[0], quote)
            for via in cx.QUOTES.values():
                if price is not None:
                    break
                a, b = rate(ids[0], via), rate(via, quote)
                price = a * b if a and b else None
        prices[name] = price
    return prices, found, f"hour {cx.hour_label(hour)}" + (f"; {note}" if note else "")


def _num(value: float) -> str:
    return f"{value:,.2f}" if value >= 1 else f"{value:.3g}"


def report(
    title: str,
    p: float,
    parts: List[Tuple[str, float, str]],
    unit: str,
    sell_price: Optional[float],
    restore: Tuple[float, str] = (0.0, "not given, counted as 0"),
    warnings: Iterable[str] = (),
    estimate: str = "",
) -> str:
    """Markdown answer. parts: (what, price per attempt, where the price is from);
    restore: (cost after each failure, where from). warnings make the chance uncertain:
    they go bold on top and the verdict is marked NOT CONFIRMED. estimate: where the
    chance comes from, shown bold on top."""
    c = sum(price for _, price, _ in parts)
    warnings = list(warnings)
    out = f"# Craft profit: {title}\n\n" + (f"**{estimate}**\n\n" if estimate else "")
    out += "".join(f"**NOT CONFIRMED:** {w}\n\n" for w in warnings)
    out += "## Cost of one attempt\n\n"
    out += "".join(f"- {what}: {_num(price)} {unit} ({src})\n" for what, price, src in parts)
    out += f"- **Total: {_num(c)} {unit}**\n"
    out += (
        f"- After each failed attempt, restoring the item: {_num(restore[0])} {unit} "
        f"({restore[1]})\n\n"
    )
    r = profit(p, c, sell_price, restore[0])
    if r is None:
        return out + "Chance per attempt is 0: this action cannot give the target.\n"
    a = r["attempts"]
    out += (
        f"## Cost until success (chance per attempt {p:.2%})\n\n"
        f"| | attempts | cost, {unit} |\n|---|---|---|\n"
        f"| mean | {a['mean']:.1f} | **{_num(r['cost_mean'])}** |\n"
        f"| median | {a['median']} | {_num(r['cost_median'])} |\n"
        f"| 90% done within | {a['p90']} | {_num(r['cost_p90'])} |\n\n"
        f"Break-even sale price (mean cost): **{_num(r['break_even_price'])} {unit}**.\n\n"
    )
    if sell_price is None:
        return out + (
            f"## Verdict\n\nNo sale price given: pass `sell_price` (in {unit}). For a rare, "
            "look it up on trade (evaluate_item builds a search link).\n"
        )
    verdict = "profitable on average" if r["profit_mean"] > 0 else "NOT profitable on average"
    if warnings:
        verdict = f"NOT CONFIRMED, {verdict} only if the chance above holds"
    out += (
        f"## Verdict at {_num(sell_price)} {unit}: {verdict}\n\n"
        f"- Expected profit: {r['profit_mean']:+,.2f} {unit}; "
        f"if unlucky (p90): {r['profit_p90']:+,.2f} {unit}\n"
    )
    if r["affordable_attempts"] == 0 or r["break_even_chance"] is None:
        return out + "- One attempt costs more than the sale price: never pays off.\n"
    out += f"- Chance per attempt needed to break even: {r['break_even_chance']:.2%}\n"
    if r["affordable_attempts"] is not None:
        out += (
            f"- The sale price pays for {r['affordable_attempts']} attempts; chance to "
            f"succeed within them: **{r['chance_in_budget']:.0%}**\n"
        )
    return out
