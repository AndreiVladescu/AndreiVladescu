#!/usr/bin/env python3
"""Render a Basalt-style contributions dashboard as a standalone SVG.

Usage:
    GITHUB_TOKEN=... python3 basalt_calendar.py <login> <output.svg>
    python3 basalt_calendar.py <login> <output.svg> --data data.json   # offline

Standard library only, so it runs on a bare GitHub Actions runner.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import urllib.request
from collections import OrderedDict
from xml.sax.saxutils import escape

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

QUERY = """
query($login: String!) {
  user(login: $login) {
    login name createdAt
    followers { totalCount }
    repositories(ownerAffiliations: OWNER, privacy: PUBLIC) { totalCount }
    contributionsCollection {
      totalCommitContributions totalPullRequestContributions
      totalIssueContributions totalPullRequestReviewContributions
      totalRepositoriesWithContributedCommits restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date contributionCount contributionLevel weekday } }
      }
    }
  }
}
"""

# ── Palette (sampled from the Basalt console) ────────────────────────────────
BG = "#0c0c0c"
LINE = "#202020"
TEXT = "#ece9e4"
MUTED = "#8b8b8b"
DIM = "#5c5c5c"
ORANGE = "#f07f3c"
ORANGE_DEEP = "#3a1c0c"
GRAY_BAR = "#6b6b6b"
LEVELS = {
    "NONE": "#262626",
    "FIRST_QUARTILE": "#5e3219",
    "SECOND_QUARTILE": "#a8501e",
    "THIRD_QUARTILE": "#ec782c",
    "FOURTH_QUARTILE": "#ffb25e",
}
MONO = "'JetBrains Mono','IBM Plex Mono',ui-monospace,SFMono-Regular,Menlo,Consolas,monospace"
SANS = "Inter,-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"

W = 960
PAD = 32


# ── Data ─────────────────────────────────────────────────────────────────────
def gql(query: str, variables: dict, token: str) -> dict:
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {token}", "Content-Type": "application/json",
                 "User-Agent": "basalt-calendar"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        body = json.load(r)
    if body.get("errors"):
        raise SystemExit(f"GraphQL error: {body['errors']}")
    return body


def fetch(login: str, token: str) -> dict:
    return gql(QUERY, {"login": login}, token)



def stats(user: dict) -> dict:
    cc = user["contributionsCollection"]
    cal = cc["contributionCalendar"]
    weeks = cal["weeks"]
    days = [d for w in weeks for d in w["contributionDays"]]
    for d in days:
        d["d"] = dt.date.fromisoformat(d["date"])
    counts = [d["contributionCount"] for d in days]

    # Streaks (today not counted against the current streak until it's over)
    longest = run = 0
    for c in counts:
        run = run + 1 if c else 0
        longest = max(longest, run)
    current, i = 0, len(counts) - 1
    if i >= 0 and counts[i] == 0:
        i -= 1
    while i >= 0 and counts[i]:
        current += 1
        i -= 1

    best = max(days, key=lambda d: d["contributionCount"])
    weekly = [sum(d["contributionCount"] for d in w["contributionDays"]) for w in weeks]
    best_week_i = max(range(len(weekly)), key=weekly.__getitem__)

    months: "OrderedDict[str, int]" = OrderedDict()
    for d in days:
        key = d["d"].strftime("%Y-%m")
        months[key] = months.get(key, 0) + d["contributionCount"]
    months_list = list(months.items())[-12:]

    weekday = [0] * 7
    for d in days:
        weekday[d["weekday"]] += d["contributionCount"]

    last = next((d for d in reversed(days) if d["contributionCount"]), None)
    active = sum(1 for c in counts if c)
    return dict(
        login=user["login"],
        joined=user["createdAt"][:4],
        followers=user["followers"]["totalCount"],
        repos=user["repositories"]["totalCount"],
        total=cal["totalContributions"],
        commits=cc["totalCommitContributions"],
        prs=cc["totalPullRequestContributions"],
        issues=cc["totalIssueContributions"],
        reviews=cc["totalPullRequestReviewContributions"],
        contributed_to=cc["totalRepositoriesWithContributedCommits"],
        private=cc["restrictedContributionsCount"],
        weeks=weeks, days=days, weekly=weekly, months=months_list, weekday=weekday,
        active=active, longest=longest, current=current, best=best,
        best_week=weekly[best_week_i],
        best_week_start=weeks[best_week_i]["contributionDays"][0]["d"],
        last=last, today=days[-1],
        per_active=(sum(counts) / active) if active else 0.0,
        last30=sum(counts[-30:]), prev30=sum(counts[-60:-30]),
        **year_to_date(weeks, days[-1]["d"].year),
    )


def year_to_date(weeks: list, year: int) -> dict:
    """Calendar-year totals. The rolling calendar always covers Jan 1 onwards."""
    ytd = [d for w in weeks for d in w["contributionDays"] if d["d"].year == year]
    weekly = [sum(d["contributionCount"] for d in w["contributionDays"] if d["d"].year == year)
              for w in weeks if any(d["d"].year == year for d in w["contributionDays"])]
    if len(weekly) < 2:  # first days of January: give the chart two points
        weekly = [0] + weekly
    return dict(year=year, ytd_total=sum(d["contributionCount"] for d in ytd),
                ytd_active=sum(1 for d in ytd if d["contributionCount"]), ytd_weekly=weekly)


# ── SVG helpers ──────────────────────────────────────────────────────────────
def fmt(n: float, dec: int = 0) -> str:
    return f"{n:,.{dec}f}"


def text(x, y, s, size=12, fill=TEXT, font=SANS, anchor="start", weight=400, extra=""):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{font}" font-size="{size}" '
            f'fill="{fill}" text-anchor="{anchor}" font-weight="{weight}" {extra}>{s}</text>')


def label(x, y, title, sub=""):
    """Small caps section label: 'DECODE  all slots'."""
    out = text(x, y, escape(title.upper()), 10.5, TEXT, MONO, weight=600, extra='letter-spacing="1.2"')
    if sub:
        out += text(x + len(title) * 7.6 + 8, y, escape(sub), 10.5, MUTED, MONO)
    return out


def kv_rows(x, y, w, rows, step=22):
    out = []
    for i, (k, v, unit) in enumerate(rows):
        yy = y + i * step
        out.append(text(x, yy, escape(k), 12, "#bdbab5"))
        vx = x + w - (34 if unit is not None else 0)
        out.append(text(vx, yy, escape(v), 12, TEXT, MONO, "end"))
        if unit:
            out.append(text(x + w, yy, escape(unit), 11, MUTED, MONO, "end"))
    return "".join(out)


def hexagon(cx, cy, r):
    pts = []
    for k in range(6):
        a = math.radians(60 * k - 90)  # pointy-top
        pts.append(f"{cx + r * math.cos(a):.2f},{cy + r * math.sin(a):.2f}")
    return " ".join(pts)


def area_chart(x, y, w, h, values, fill_area=True, color=ORANGE):
    n = len(values)
    peak = max(values) or 1
    pts = [(x + i * w / (n - 1), y + h - v / peak * h) for i, v in enumerate(values)]
    line = " ".join(f"{px:.1f},{py:.1f}" for px, py in pts)
    out = []
    if fill_area:
        poly = f"{x:.1f},{y + h:.1f} {line} {x + w:.1f},{y + h:.1f}"
        out.append(f'<polygon points="{poly}" fill="url(#areaFill)"/>')
    out.append(f'<polyline points="{line}" fill="none" stroke="{color}" stroke-width="1.6" '
               f'stroke-linejoin="round" class="trace"/>')
    out.append(f'<line x1="{x}" y1="{y + h}" x2="{x + w}" y2="{y + h}" stroke="{LINE}"/>')
    out.append(text(x + w, y - 6, fmt(peak), 10, MUTED, MONO, "end"))
    return "".join(out)


# ── Render ───────────────────────────────────────────────────────────────────
def render(s: dict, now: dt.datetime) -> str:
    parts: list[str] = []
    add = parts.append
    col_a, col_b, col_c = PAD, 352, 652
    col_w_c = W - PAD - col_c

    # Header bar
    add(f'<polygon points="{hexagon(PAD + 7, 26, 8)}" fill="{ORANGE}"/>')
    add(f'<polygon points="{hexagon(PAD + 7, 26, 3.4)}" fill="{BG}"/>')
    add(text(PAD + 22, 31, escape(s["login"]), 15, TEXT, SANS, weight=700))
    hx = PAD + 22 + len(s["login"]) * 8.6 + 16
    add(text(hx, 31, "Contributions", 12.5, "#c9c6c1"))
    add(text(hx + 86, 31, "· Live", 12.5, MUTED))
    add(f'<circle cx="{hx + 130}" cy="27" r="3" fill="{ORANGE}" class="live"/>')
    tabs = [("Overview", None, True), ("Repos", s["repos"], False), ("Followers", s["followers"], False)]
    tx = 560
    for name, n, on in tabs:
        add(text(tx, 31, name, 12.5, TEXT if on else MUTED, weight=600 if on else 400))
        tx += len(name) * 7.4 + 6
        if n is not None:
            add(text(tx, 31, str(n), 11, DIM, MONO))
            tx += len(str(n)) * 7 + 4
        tx += 18
    add(f'<rect x="{W - PAD - 92}" y="13" width="54" height="26" rx="5" fill="none" stroke="{ORANGE}" stroke-opacity=".7"/>')
    add(text(W - PAD - 65, 30.5, "Follow", 12, ORANGE, anchor="middle"))
    add(f'<rect x="{W - PAD - 28}" y="13" width="28" height="26" rx="5" fill="none" stroke="#333"/>')
    add(text(W - PAD - 14, 29, "···", 12, TEXT, anchor="middle"))
    add(f'<line x1="0" y1="52" x2="{W}" y2="52" stroke="{LINE}"/>')

    # Row 1 ─ col A: big orange total + weekly area chart
    y0 = 84
    add(label(col_a, y0, "Contributions", f"in {s['year']}"))
    total_str = fmt(s["ytd_total"])
    add(text(col_a - 4, y0 + 82, total_str, 84, ORANGE, MONO, weight=500, extra='letter-spacing="-2"'))
    add(text(col_a + len(total_str) * 48.4 + 6, y0 + 82, "contrib", 13, MUTED, MONO))
    add(text(col_a, y0 + 108, f'{s["ytd_active"]} active days · {s["today"]["contributionCount"]} today', 11, MUTED, MONO))
    add(area_chart(col_a, y0 + 140, 284, 96, s["ytd_weekly"]))

    # Row 1 ─ col B: white big number + daily trace
    add(label(col_b, y0, "Last 30 days"))
    delta = s["last30"] - s["prev30"]
    add(text(col_b, y0 + 44, fmt(s["last30"]), 36, TEXT, MONO, weight=500))
    add(text(col_b + len(fmt(s["last30"])) * 21.8 + 8, y0 + 44, "contrib", 12, MUTED, MONO))
    sign = "+" if delta >= 0 else "−"
    add(text(col_b, y0 + 68,
             f'streak {s["current"]} d · best {s["longest"]} d · {sign}{abs(delta)} vs prior', 11, MUTED, MONO))
    daily = [d["contributionCount"] for d in s["days"][-90:]]
    add(area_chart(col_b, y0 + 140, 250, 96, daily, fill_area=False, color="#bdbab5"))

    # Row 1 ─ col C: totals
    add(label(col_c, y0, "Totals"))
    add(kv_rows(col_c, y0 + 30, col_w_c, [
        ("Commits", fmt(s["commits"]), None),
        ("Pull requests", fmt(s["prs"]), None),
        ("Issues opened", fmt(s["issues"]), None),
        ("Code reviews", fmt(s["reviews"]), None),
        ("Private contributions", fmt(s["private"]), None),
        ("Repos contributed to", fmt(s["contributed_to"]), None),
        ("Average per active day", fmt(s["per_active"], 1), "c/d"),
        ("Active", fmt(100 * s["active"] / max(len(s["days"]), 1), 1), "%"),
        ("Longest streak", fmt(s["longest"]), "d"),
    ]))

    # Row 2 ─ hex calendar
    y1 = 352
    add(f'<line x1="{PAD}" y1="{y1 - 22}" x2="{W - PAD}" y2="{y1 - 22}" stroke="{LINE}"/>')
    add(label(col_a, y1, "Calendar", f'{len(s["weeks"])} weeks'))
    lv = LEVELS
    hx_w = (W - 2 * PAD - 10) / (len(s["weeks"]) + 0.5)   # pointy-top hex width
    r = hx_w / math.sqrt(3)
    row_h = 1.5 * r
    gx, gy = PAD + hx_w / 2, y1 + 34
    cells, glows = [], []
    month_seen = None
    for wi, wk in enumerate(s["weeks"]):
        for d in wk["contributionDays"]:
            row = d["weekday"]
            cx = gx + wi * hx_w + (hx_w / 2 if row % 2 else 0)
            cy = gy + row * row_h
            fill = lv.get(d["contributionLevel"], lv["NONE"])
            title = f'<title>{d["date"]}: {d["contributionCount"]} contributions</title>'
            cells.append(f'<polygon points="{hexagon(cx, cy, r * 0.9)}" fill="{fill}">{title}</polygon>')
            if d["contributionLevel"] == "FOURTH_QUARTILE":
                glows.append(f'<polygon points="{hexagon(cx, cy, r * 0.9)}" fill="#ffc77a"/>')
            if row == 0 or (wi == 0 and d is wk["contributionDays"][0]):
                m = d["d"].strftime("%b")
                if m != month_seen and d["d"].day <= 7:
                    month_seen = m
                    add(text(cx - r, y1 + 18 + 4, m, 10, DIM, MONO))
    add(f'<g class="glow" filter="url(#glow)">{"".join(glows)}</g>')
    add("".join(cells))
    grid_bottom = gy + 6 * row_h + r
    add(text(col_a, grid_bottom + 24, "1 day a cell · Glow: busier than usual", 10.5, MUTED, MONO))
    lx = W - PAD - 4
    add(text(lx, grid_bottom + 24, "More", 10.5, MUTED, MONO, "end"))
    lx -= 44
    for key in reversed(list(LEVELS)):
        add(f'<polygon points="{hexagon(lx, grid_bottom + 20, 6)}" fill="{LEVELS[key]}"/>')
        lx -= 15
    add(text(lx - 2, grid_bottom + 24, "Less", 10.5, MUTED, MONO, "end"))

    # Row 3
    y2 = grid_bottom + 64
    add(f'<line x1="{PAD}" y1="{y2 - 24}" x2="{W - PAD}" y2="{y2 - 24}" stroke="{LINE}"/>')

    # col A: per-month bars (orange = above monthly average, gray = below)
    add(label(col_a, y2, "Per month", f"last {len(s['months'])}"))
    vals = [v for _, v in s["months"]]
    peak = max(vals) or 1
    avg = sum(vals) / len(vals)
    bx, by, bw, bh = col_a, y2 + 26, 270, 108
    slot = bw / len(vals)
    for i, (key, v) in enumerate(s["months"]):
        h = max(v / peak * bh, 1.5)
        color = ORANGE if v >= avg else GRAY_BAR
        add(f'<rect x="{bx + i * slot + 2:.1f}" y="{by + bh - h:.1f}" width="{slot - 5:.1f}" height="{h:.1f}" '
            f'fill="{color}"><title>{key}: {v}</title></rect>')
    add(f'<line x1="{bx}" y1="{by + bh}" x2="{bx + bw}" y2="{by + bh}" stroke="{LINE}"/>')
    add(text(bx, by + bh + 16, "Oldest", 10, MUTED, MONO))
    add(text(bx + bw, by + bh + 16, "Latest", 10, MUTED, MONO, "end"))
    add(text(bx + bw + 6, by + 4, fmt(peak), 10, MUTED, MONO))
    add(f'<rect x="{bx + 150}" y="{y2 - 8}" width="7" height="7" fill="{ORANGE}"/>')
    add(text(bx + 161, y2, "above avg", 10, MUTED))
    add(f'<rect x="{bx + 213}" y="{y2 - 8}" width="7" height="7" fill="{GRAY_BAR}"/>')
    add(text(bx + 224, y2, "below", 10, MUTED))

    # col B: last contribution + bests
    last = s["last"]
    add(label(col_b, y2, "Last contribution"))
    add(kv_rows(col_b, y2 + 26, 250, [
        ("Date", last["d"].strftime("%d %b %Y") if last else "—", None),
        ("Contributions", str(last["contributionCount"]) if last else "0", None),
        ("Current streak", fmt(s["current"]), "d"),
    ]))
    add(label(col_b, y2 + 104, "Best", "in the last year"))
    add(kv_rows(col_b, y2 + 130, 250, [
        ("Day", f'{s["best"]["contributionCount"]}  {s["best"]["d"].strftime("%d %b")}', None),
        ("Week", f'{s["best_week"]}  {s["best_week_start"].strftime("%d %b")}', None),
    ]))

    # col C: weekday split
    add(label(col_c, y2, "By weekday"))
    wd_names = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    wpeak = max(s["weekday"]) or 1
    for i, v in enumerate(s["weekday"]):
        yy = y2 + 26 + i * 20
        add(text(col_c, yy, wd_names[i], 12, "#bdbab5"))
        bar_w = (col_w_c - 100) * v / wpeak
        add(f'<rect x="{col_c + 40}" y="{yy - 9}" width="{max(bar_w, 1):.1f}" height="10" '
            f'fill="{ORANGE if v == wpeak else "#4a4a4a"}"/>')
        add(text(W - PAD, yy, fmt(v), 12, TEXT, MONO, "end"))

    # Status bar
    y3 = y2 + 190
    add(f'<line x1="0" y1="{y3}" x2="{W}" y2="{y3}" stroke="{LINE}"/>')
    add(text(PAD, y3 + 22,
             f'{now:%H:%M:%S}  github  live | updated {now:%Y-%m-%d} | joined {s["joined"]} | {s["year"]} {fmt(s["ytd_total"])}c',
             10.5, MUTED, MONO))
    add(text(W - PAD - 18, y3 + 22,
             f'{fmt(s["commits"])} commits · {s["prs"]} PRs · {s["contributed_to"]} repos', 10.5, MUTED, MONO, "end"))
    add(f'<path transform="translate({W - PAD - 10} {y3 + 13}) scale(.5)" '
        f'd="M10 18 1.5 9.5A4.8 4.8 0 0 1 10 3.3a4.8 4.8 0 0 1 8.5 6.2Z" fill="{MUTED}"/>')

    H = int(y3 + 36)
    defs = f"""<defs>
  <linearGradient id="areaFill" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0" stop-color="{ORANGE}" stop-opacity=".28"/>
    <stop offset="1" stop-color="{ORANGE_DEEP}" stop-opacity=".55"/>
  </linearGradient>
  <filter id="glow" x="-100%" y="-100%" width="300%" height="300%">
    <feGaussianBlur stdDeviation="3.2"/>
  </filter>
  <style>
    .glow {{ animation: pulse 3.2s ease-in-out infinite; }}
    .live {{ animation: blink 1.6s steps(2, start) infinite; }}
    @keyframes pulse {{ 0%,100% {{ opacity: .55 }} 50% {{ opacity: 1 }} }}
    @keyframes blink {{ to {{ visibility: hidden }} }}
    @media (prefers-reduced-motion: reduce) {{ .glow, .live {{ animation: none }} }}
  </style>
</defs>"""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
            f'role="img" aria-label="{escape(s["login"])} contributions: {s["ytd_total"]} in {s["year"]}">\n'
            f'{defs}\n<rect width="{W}" height="{H}" rx="10" fill="{BG}"/>\n'
            + "\n".join(parts) + "\n</svg>\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("login")
    ap.add_argument("output")
    ap.add_argument("--data", help="read GraphQL response from file instead of the API")
    ap.add_argument("--tz", default="Europe/Bucharest")
    ap.add_argument("--json", help="also write the daily counts as JSON (for the website's desklet)")
    a = ap.parse_args()
    if a.data:
        with open(a.data) as f:
            body = json.load(f)
    else:
        token = os.environ.get("GITHUB_TOKEN")
        if not token:
            raise SystemExit("GITHUB_TOKEN is not set")
        body = fetch(a.login, token)
    tz = ZoneInfo(a.tz) if ZoneInfo else dt.timezone.utc
    user = body["data"]["user"]
    st = stats(user)
    svg = render(st, dt.datetime.now(tz))
    os.makedirs(os.path.dirname(os.path.abspath(a.output)), exist_ok=True)
    with open(a.output, "w") as f:
        f.write(svg)
    print(f"wrote {a.output}")
    if a.json:
        # Only what the SVG already shows: daily counts and the derived totals. No repository names.
        out = dict(login=st["login"], generated=dt.datetime.now(tz).isoformat(timespec="minutes"),
                   year=st["year"], ytd_total=st["ytd_total"], ytd_active=st["ytd_active"],
                   total=st["total"], active=st["active"], longest=st["longest"], current=st["current"],
                   best=dict(date=st["best"]["date"], count=st["best"]["contributionCount"]),
                   months=st["months"], weekday=st["weekday"],
                   days=[[d["date"], d["contributionCount"]] for d in st["days"]])
        with open(a.json, "w") as f:
            json.dump(out, f, separators=(",", ":"))
        print(f"wrote {a.json}")


if __name__ == "__main__":
    main()
