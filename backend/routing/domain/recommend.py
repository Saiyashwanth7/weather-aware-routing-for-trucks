from __future__ import annotations

# this is the actual recommendation engine
""" The order of comparion of routes:
1) Fewest Severe miles.
2) Fewest High miles (miles without a forecast count here too: unknown is not safe).
3) Lowest average risk.
4) Shortest travel time."""


def _high_or_unknown(summary: dict) -> float:
    miles = summary["miles_by_level"]["high"] + summary["miles_without_forecast"]
    return round(miles, 1)


# based on this order, we will define a ranking key (which will be later used to sort the routes)
def rank_key(route: dict) -> tuple:
    s = route["summary"]
    m = s["miles_by_level"]
    return (
        m["no_travel"],
        m["severe"],
        _high_or_unknown(s),
        s["avg_risk"] or 0.0,  # None when the route has no forecast at all
        route["duration_minutes"],
    )


# removes trailing zeroes from a float and converts the float into a string
def _fmt(x: float) -> str:
    return f"{x:g}"


def recommend(
    routes: list[dict],
) -> tuple[str, dict]:  # (recommended_route_id, explanation_dict)
    no_forecast = all(r["summary"]["avg_risk"] is None for r in routes)
    if no_forecast:  # nothing to compare, so only the travel time is left
        ranked = sorted(routes, key=lambda r: r["duration_minutes"])
    else:
        ranked = sorted(routes, key=rank_key)
    best = ranked[0]
    best["is_recommended"] = True
    min(routes, key=lambda r: r["duration_minutes"])["is_fastest"] = True
    all_booked = all(r["summary"]["blocked"] for r in routes)

    # reasoning about the route choice
    if no_forecast:
        reason = (
            f"There is no forecast for this trip, so the weather could not be compared. "
            f"{best['name']} is the quickest."
        )
    elif len(ranked) == 1:  # if there is only one route available
        reason = f"{best['name']} is the only route available."
    elif all_booked:  # if none of the routes are available or all routes are blocked
        reason = (
            f"Every route hits No Travel conditions at this departure time. {best['name']} has the "
            f"least ({_fmt(best['summary']['miles_by_level']['no_travel'])} mi). Consider leaving later."
        )
    else:  # now, if len(ranked)>1, we will compare the best route and the second best route for reasoning
        other = ranked[1]
        b, o = best["summary"]["miles_by_level"], other["summary"]["miles_by_level"]
        unknown = (
            best["summary"]["miles_without_forecast"]
            or other["summary"]["miles_without_forecast"]
        )
        checks = [
            ("fewer No Travel miles", b["no_travel"], o["no_travel"], "mi"),
            ("fewer Severe miles", b["severe"], o["severe"], "mi"),
            (
                "fewer High or unknown miles" if unknown else "fewer High miles",
                _high_or_unknown(best["summary"]),
                _high_or_unknown(other["summary"]),
                "mi",
            ),
            (
                "a lower average risk",
                best["summary"]["avg_risk"] or 0.0,
                other["summary"]["avg_risk"] or 0.0,
                "",
            ),
        ]
        reason = f"{best['name']} and {other['name']} carry the same weather risk; {best['name']} is quicker."
        for label, mine, their, unit in checks:
            if mine < their:
                unit = f"{unit}" if unit else ""
                reason = (
                    f"{best['name']} has {label} than {other['name']} "
                    f"({_fmt(mine)}{unit} vs {_fmt(their)}{unit})."
                )
                break
    return best["id"], {"reason": reason, "all_blocked": all_booked}
