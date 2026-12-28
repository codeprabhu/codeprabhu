#!/usr/bin/env python3
"""Generate a lightweight animated isometric GitHub contribution city SVG.

Uses only the Python standard library. Fetches the last 365 days from GitHub's
GraphQL contributionCalendar and emits a self-contained SVG (no JS, CSS, fonts,
external assets, raster textures, or blur filters).
"""
from __future__ import annotations

import argparse
import datetime as dt
import heapq
import json
import math
import os
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

API = "https://api.github.com/graphql"
SVG = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

QUERY = """
query ContributionCity($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            date
            contributionCount
          }
        }
      }
    }
  }
}
"""


def qname(name: str) -> str:
    return f"{{{SVG}}}{name}"


def node(parent: ET.Element, name: str, **attrs: Any) -> ET.Element:
    return ET.SubElement(parent, qname(name), {k.replace("_", "-"): str(v) for k, v in attrs.items()})


def iso_date(value: dt.date) -> str:
    return value.isoformat()


def fetch_calendar(username: str, token: str, today: dt.date) -> tuple[dict[dt.date, int], int, dt.date, dt.date]:
    if not token:
        raise RuntimeError("Missing GH_TOKEN/GITHUB_TOKEN. Run inside GitHub Actions or set GH_TOKEN locally.")

    first_day = today - dt.timedelta(days=364)  # inclusive 365-day window
    # GitHub calendar weeks are Sunday-first. Query complete weeks, then trim
    # the contribution data back to the exact 365-day reporting window.
    calendar_start = first_day - dt.timedelta(days=(first_day.weekday() + 1) % 7)
    calendar_end = today + dt.timedelta(days=(5 - today.weekday()) % 7)
    variables = {
        "login": username,
        "from": dt.datetime.combine(calendar_start, dt.time.min, dt.timezone.utc).isoformat(),
        "to": dt.datetime.combine(calendar_end, dt.time.max, dt.timezone.utc).isoformat(),
    }
    payload = json.dumps({"query": QUERY, "variables": variables}).encode()
    req = urllib.request.Request(
        API,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
            "User-Agent": "contribution-city-generator/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:1200]
        raise RuntimeError(f"GitHub GraphQL returned HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach GitHub GraphQL: {exc}") from exc

    if result.get("errors"):
        raise RuntimeError("GitHub GraphQL error: " + json.dumps(result["errors"], ensure_ascii=False))
    user = (result.get("data") or {}).get("user")
    if not user:
        raise RuntimeError(f"GitHub user '{username}' was not found or is not visible.")
    calendar = user["contributionsCollection"]["contributionCalendar"]

    counts: dict[dt.date, int] = {}
    for week in calendar.get("weeks", []):
        for day in week.get("contributionDays", []):
            date = dt.date.fromisoformat(day["date"])
            if first_day <= date <= today:
                counts[date] = int(day.get("contributionCount", 0))
    # Fill any missing dates defensively. The graph is always exactly 365 days.
    cursor = first_day
    while cursor <= today:
        counts.setdefault(cursor, 0)
        cursor += dt.timedelta(days=1)
    return counts, int(sum(counts.values())), calendar_start, calendar_end


def astar(start: tuple[int, int], goal: tuple[int, int], blocked: set[tuple[int, int]], weeks: int) -> list[tuple[int, int]]:
    if start == goal:
        return [start]
    moves = ((1, 0), (-1, 0), (0, 1), (0, -1))
    queue: list[tuple[int, int, tuple[int, int]]] = []
    heuristic = abs(start[0] - goal[0]) + abs(start[1] - goal[1])
    heapq.heappush(queue, (heuristic, 0, start))
    came_from: dict[tuple[int, int], tuple[int, int]] = {}
    cost = {start: 0}
    visited: set[tuple[int, int]] = set()
    while queue:
        _, current_cost, current = heapq.heappop(queue)
        if current in visited:
            continue
        if current == goal:
            path = [current]
            while current in came_from:
                current = came_from[current]
                path.append(current)
            return list(reversed(path))
        visited.add(current)
        for dx, dy in moves:
            nxt = (current[0] + dx, current[1] + dy)
            if not (0 <= nxt[0] < weeks and 0 <= nxt[1] < 7):
                continue
            if nxt in blocked and nxt != goal:
                continue
            new_cost = current_cost + 1
            if new_cost < cost.get(nxt, 10**9):
                cost[nxt] = new_cost
                came_from[nxt] = current
                h = abs(nxt[0] - goal[0]) + abs(nxt[1] - goal[1])
                heapq.heappush(queue, (new_cost + h, new_cost, nxt))
    raise RuntimeError(f"No path from {start} to {goal}; contribution grid is unexpectedly blocked.")


def add_text(parent: ET.Element, x: float, y: float, value: str, *, size: int = 12,
             fill: str = "#c9bdd4", weight: str = "normal", anchor: str = "start",
             spacing: str | None = None) -> ET.Element:
    attrs = {"x": f"{x:.1f}", "y": f"{y:.1f}", "fill": fill,
             "font-family": "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
             "font-size": str(size), "font-weight": weight, "text-anchor": anchor}
    if spacing:
        attrs["letter-spacing"] = spacing
    el = node(parent, "text", **attrs)
    el.text = value
    return el


def build_svg(username: str, counts: dict[dt.date, int], total: int,
              calendar_start: dt.date, calendar_end: dt.date,
              output: Path) -> dict[str, int | float]:
    weeks = ((calendar_end - calendar_start).days + 1) // 7
    # One coordinate per calendar date; (week, weekday), Sunday-first.
    day_data: list[dict[str, Any]] = []
    for date, count in sorted(counts.items()):
        offset = (date - calendar_start).days
        day_data.append({"date": date, "count": count, "cell": (offset // 7, offset % 7)})
    active = [d for d in day_data if d["count"] > 0]
    max_count = max((d["count"] for d in active), default=1)
    active_cells = {d["cell"] for d in active}

    # Isometric projection: equal-length steps in either calendar axis.
    tile_x, tile_y = 11.2, 5.6
    origin_x, origin_y = 280.0, 194.0
    def centre(cell: tuple[int, int]) -> tuple[float, float]:
        w, d = cell
        return origin_x + (w - d) * tile_x, origin_y + (w + d) * tile_y

    start = (0, 3)
    route: list[tuple[int, int]] = [start]
    arrivals: dict[tuple[int, int], int] = {}
    remaining = set(active_cells)
    current = start
    for item in active:
        target = item["cell"]
        remaining.discard(target)
        part = astar(current, target, remaining, weeks)
        route.extend(part[1:])
        current = target
        arrivals[target] = len(route) - 1
    # Close the route to make the snake loop smoothly.
    if current != start:
        route.extend(astar(current, start, set(), weeks)[1:])
    if len(route) < 2:
        route = [start, (1, 3), (1, 4), (0, 4), start]

    steps = max(1, len(route) - 1)
    duration = max(28.0, min(78.0, steps * 0.13))
    step_seconds = duration / steps

    svg = ET.Element(qname("svg"), {
        "width": "1080", "height": "650", "viewBox": "0 0 1080 650",
        "role": "img", "aria-labelledby": "city-title city-desc",
        "preserveAspectRatio": "xMidYMid meet", "shape-rendering": "geometricPrecision",
    })
    title = node(svg, "title", id="city-title")
    title.text = f"{username}'s GitHub contribution city"
    desc = node(svg, "desc", id="city-desc")
    desc.text = "A low-overhead isometric city built from the last 365 days of GitHub contributions. A faceless purple and silver voxel snake follows an A-star route and crumbles each active-day tower."

    defs = node(svg, "defs")
    bg = node(defs, "linearGradient", id="background", x1="0", y1="0", x2="0", y2="1")
    node(bg, "stop", offset="0", **{"stop-color": "#100a1c"})
    node(bg, "stop", offset="1", **{"stop-color": "#080711"})
    front = node(defs, "linearGradient", id="tower-front", x1="0", y1="0", x2="1", y2="1")
    node(front, "stop", offset="0", **{"stop-color": "#35283f"})
    node(front, "stop", offset="1", **{"stop-color": "#191321"})
    side = node(defs, "linearGradient", id="tower-side", x1="0", y1="0", x2="1", y2="0")
    node(side, "stop", offset="0", **{"stop-color": "#211827"})
    node(side, "stop", offset="1", **{"stop-color": "#100d18"})
    roof = node(defs, "linearGradient", id="tower-roof", x1="0", y1="0", x2="1", y2="1")
    node(roof, "stop", offset="0", **{"stop-color": "#9b78b7"})
    node(roof, "stop", offset="1", **{"stop-color": "#513a69"})
    snake_top = node(defs, "linearGradient", id="snake-top", x1="0", y1="0", x2="1", y2="1")
    node(snake_top, "stop", offset="0", **{"stop-color": "#d2cbd9"})
    node(snake_top, "stop", offset=".55", **{"stop-color": "#9a8aa9"})
    node(snake_top, "stop", offset="1", **{"stop-color": "#776582"})
    snake_left = node(defs, "linearGradient", id="snake-left", x1="0", y1="0", x2="1", y2="1")
    node(snake_left, "stop", offset="0", **{"stop-color": "#78658b"})
    node(snake_left, "stop", offset="1", **{"stop-color": "#493a5c"})
    snake_right = node(defs, "linearGradient", id="snake-right", x1="0", y1="0", x2="1", y2="0")
    node(snake_right, "stop", offset="0", **{"stop-color": "#574866"})
    node(snake_right, "stop", offset="1", **{"stop-color": "#30263d"})

    node(svg, "rect", x="0", y="0", width="1080", height="650", fill="url(#background)")
    # Sparse static stars: no filters, blur, or animated particles.
    stars = node(svg, "g", fill="#b9a6cc", opacity=".48")
    for i in range(34):
        x = (i * 173 + 71) % 1040 + 20
        y = (i * 97 + 33) % 160 + 18
        node(stars, "circle", cx=x, cy=y, r=(0.55 if i % 3 else 0.85))
    node(svg, "rect", x="12", y="12", width="1056", height="626", fill="none", stroke="#70577f", stroke_width="1", opacity=".78")
    add_text(svg, 42, 44, "~/ contribution-city", size=20, fill="#e9d8f4", weight="bold")
    add_text(svg, 1038, 42, "// 03 · ACTIVITY MAP", size=11, fill="#a99ab7", anchor="end", spacing="3")
    node(svg, "path", d="M42 60H1038", stroke="#493653", fill="none")
    add_text(svg, 42, 91, "$ ./city --full-range  # one tile per date", size=12, fill="#b6a5c3")
    add_text(svg, 42, 124, "CONTRIBUTION TRACE", size=10, fill="#a99ab7", spacing="2")
    add_text(svg, 42, 154, f"{total:,}", size=23, fill="#f1e5f7", weight="bold")
    add_text(svg, 106, 154, "contributions", size=13, fill="#c7b8d0")
    add_text(svg, 42, 177, f"{len(active)} active days · peak {max_count} · {username}", size=11, fill="#a99ab7")

    # Calendar ground plane, drawn once: exactly one diamond per date.
    plane = node(svg, "g", id="calendar-ground", stroke="#3a2c46", stroke_width=".55", stroke_linejoin="round")
    count_by_cell = {d["cell"]: d["count"] for d in day_data}
    for w in range(weeks):
        for weekday in range(7):
            x, y = centre((w, weekday))
            count = count_by_cell.get((w, weekday), 0)
            if count == 0:
                fill = "#211a2c"
            else:
                ratio = count / max_count
                fill = "#4c365e" if ratio < .25 else "#634579" if ratio < .5 else "#805b9c" if ratio < .75 else "#a17abd"
            node(plane, "polygon", points=f"{x:.2f},{y-tile_y:.2f} {x+tile_x:.2f},{y:.2f} {x:.2f},{y+tile_y:.2f} {x-tile_x:.2f},{y:.2f}", fill=fill)

    # A* route is deliberately faint; snake geometry is the visible path.
    path_points = [centre(cell) for cell in route]
    path_origin_x, path_origin_y = path_points[0]
    relative_points = [(x - path_origin_x, y - path_origin_y) for x, y in path_points]
    path_d = "M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in relative_points)
    # Keep one shared motion path instead of embedding a long path string in
    # every snake segment. This materially reduces SVG size and parse work.
    node(svg, "path", id="motion-path", d=path_d, fill="none", stroke="none", visibility="hidden")
    node(svg, "path", id="snake-route", d=path_d, transform=f"translate({path_origin_x:.2f} {path_origin_y:.2f})",
         fill="none", stroke="#aa96bd", stroke_width="1", opacity=".075", stroke_dasharray="2 7")

    buildings = node(svg, "g", id="buildings")
    # Back-to-front painter ordering keeps towers from drawing over nearer towers.
    for index, item in enumerate(sorted(active, key=lambda d: (centre(d["cell"])[1], centre(d["cell"])[0]))):
        cell = item["cell"]
        cx, cy = centre(cell)
        count = item["count"]
        # Linear height mapping: 0 stays empty; max daily count reaches 82px.
        height = max(6.0, 82.0 * count / max_count)
        floors = max(1, min(11, int(height // 7.5)))
        floor_h = height / floors
        rx, ry = 6.25, 3.15
        impact_index = arrivals.get(cell, 0)
        impact = min(.965, max(.001, impact_index / steps))
        crumble_span = min(.045, 1.35 / duration)
        middle = min(.992, impact + crumble_span * .48)
        finish = min(.997, impact + crumble_span)
        key_times = f"0;{impact:.6f};{middle:.6f};{finish:.6f};.999;1"

        tower = node(buildings, "g", id=f"tower-{index}", **{"data-date": item["date"].isoformat(), "data-count": count})
        node(tower, "ellipse", cx=f"{cx+1:.2f}", cy=f"{cy+1.6:.2f}", rx="7.2", ry="3.5", fill="#05030a", opacity=".42")
        structure = node(tower, "g", id=f"tower-{index}-structure")
        # Two dark facades and a clean roof cap.
        node(structure, "polygon", points=f"{cx-rx:.2f},{cy-height:.2f} {cx:.2f},{cy-height+ry:.2f} {cx:.2f},{cy+ry:.2f} {cx-rx:.2f},{cy:.2f}", fill="url(#tower-front)", stroke="#4a3858", stroke_width=".55")
        node(structure, "polygon", points=f"{cx:.2f},{cy-height+ry:.2f} {cx+rx:.2f},{cy-height:.2f} {cx+rx:.2f},{cy:.2f} {cx:.2f},{cy+ry:.2f}", fill="url(#tower-side)", stroke="#382941", stroke_width=".55")
        # Floor ledges consolidated into one path per tower.
        ledges: list[str] = []
        left_windows: list[str] = []
        right_windows: list[str] = []
        for floor in range(floors):
            ybase = cy - height + floor * floor_h + 2.1
            for u in (.30, .69):
                wx = cx - rx + u * rx
                wy = ybase + u * ry
                left_windows.append(f"M{wx-1.0:.2f},{wy:.2f}h1.7v3.15h-1.7z")
            for u in (.33, .72):
                wx = cx + u * rx
                wy = ybase + (1-u) * ry
                right_windows.append(f"M{wx-1.0:.2f},{wy:.2f}h1.7v3.15h-1.7z")
            if floor:
                yy = cy - height + floor * floor_h
                ledges.append(f"M{cx-rx:.2f},{yy:.2f}L{cx:.2f},{yy+ry:.2f}L{cx+rx:.2f},{yy:.2f}")
        if ledges:
            node(structure, "path", d=" ".join(ledges), fill="none", stroke="#594365", stroke_width=".42", opacity=".8")
        node(structure, "path", d=" ".join(left_windows), fill="#d3a4d9", opacity=".84")
        node(structure, "path", d=" ".join(right_windows), fill="#c391d0", opacity=".76")
        node(structure, "polygon", points=f"{cx-rx:.2f},{cy-height:.2f} {cx:.2f},{cy-height-ry:.2f} {cx+rx:.2f},{cy-height:.2f} {cx:.2f},{cy-height+ry:.2f}", fill="url(#tower-roof)", stroke="#a17dbb", stroke_width=".55")
        # A tiny rooftop cap gives high-rises a less generic silhouette.
        if floors >= 5:
            cap_h = 4.0
            node(structure, "polygon", points=f"{cx-2.2:.2f},{cy-height-ry*.12-cap_h:.2f} {cx:.2f},{cy-height-ry*.12-cap_h+1.1:.2f} {cx+2.2:.2f},{cy-height-ry*.12-cap_h:.2f} {cx:.2f},{cy-height-ry*.12-cap_h-1.1:.2f}", fill="#30243c", stroke="#77608a", stroke_width=".3")

        # One structure fade/sink animation per building.
        node(structure, "animate", attributeName="opacity", values=f"1;1;0;0;0;1", keyTimes=key_times,
             dur=f"{duration:.3f}s", repeatCount="indefinite")
        node(structure, "animateTransform", attributeName="transform", type="translate",
             values=f"0 0;0 0;0 7;0 7;0 7;0 0", keyTimes=key_times,
             dur=f"{duration:.3f}s", repeatCount="indefinite", additive="sum")

        # Two small isometric chunks break away from the tower at impact.
        rubble = node(tower, "g", id=f"tower-{index}-rubble", opacity="0")
        for shard_index, (ox, oy, dx, dy, shade) in enumerate((
            (-2.4, -2.0, -9.0, -13.0, "#a48ab8"),
            (2.0, 1.0, 10.0, -9.0, "#756184"),
        )):
            sx, sy = cx + ox, cy - height * .52 + oy
            shard = node(rubble, "g", transform=f"translate({sx:.2f} {sy:.2f})")
            node(shard, "polygon", points="-2.0,-2.8 0,-4.0 2.0,-2.8 0,-1.6", fill=shade, stroke="#c0afca", stroke_width=".25")
            node(shard, "polygon", points="-2.0,-2.8 0,-1.6 0,1.5 -2.0,.3", fill="#4d3d5b", stroke="#7e6a8f", stroke_width=".2")
            node(shard, "polygon", points="0,-1.6 2.0,-2.8 2.0,.3 0,1.5", fill="#30273a", stroke="#65536f", stroke_width=".2")
        # The debris cluster moves as one compact group. The fragments are
        # already separated in local space, avoiding per-shard animation nodes.
        dx, dy = (-2.0, -12.0)
        node(rubble, "animateTransform", attributeName="transform", type="translate",
             values=f"0 0;0 0;{dx:.1f} {dy:.1f};{dx:.1f} {dy:.1f};{dx:.1f} {dy:.1f};0 0",
             keyTimes=key_times, dur=f"{duration:.3f}s", repeatCount="indefinite", additive="sum")
        node(rubble, "animate", attributeName="opacity", values="0;0;1;0;0;0", keyTimes=key_times,
             dur=f"{duration:.3f}s", repeatCount="indefinite")

    # Snake: eight compact isometric blocks. No eyes, mouth, or face.
    snake = node(svg, "g", id="isometric-snake")
    palette = [
        ("url(#snake-top)", "url(#snake-left)", "url(#snake-right)"),
        ("#a99bb6", "#756386", "#493a5c"),
        ("#a294b0", "#705e81", "#453653"),
        ("#9b8aa9", "#6a587b", "#40324e"),
        ("#93819f", "#635173", "#3b2e49"),
        ("#8b7997", "#5c4b6c", "#382b44"),
        ("#83718f", "#564664", "#34283f"),
        ("#7b6987", "#50415d", "#30263a"),
    ]
    def voxel(parent: ET.Element, scale: float, colours: tuple[str, str, str], head: bool = False) -> None:
        top, left, right = colours
        rxv, ryv, hv = 5.8 * scale, 2.9 * scale, 6.5 * scale
        g = node(parent, "g")
        node(g, "polygon", points=f"{-rxv:.2f},{-hv:.2f} 0,{-hv+ryv:.2f} 0,{ryv:.2f} {-rxv:.2f},0", fill=left, stroke="#b7aabd", stroke_width=".38")
        node(g, "polygon", points=f"0,{-hv+ryv:.2f} {rxv:.2f},{-hv:.2f} {rxv:.2f},0 0,{ryv:.2f}", fill=right, stroke="#5b4d68", stroke_width=".38")
        node(g, "polygon", points=f"{-rxv:.2f},{-hv:.2f} 0,{-hv-ryv:.2f} {rxv:.2f},{-hv:.2f} 0,{-hv+ryv:.2f}", fill=top, stroke="#d1c7d8", stroke_width=".48")
        node(g, "path", d=f"M{-rxv+1:.2f},{-hv-.1:.2f}L0,{-hv+ryv-.2:.2f}L{rxv-1:.2f},{-hv-.1:.2f}", fill="none", stroke="#e0d9e5" if head else "#b9aec5", stroke_width=".42", opacity=".62")

    # Static fallback pose: rasterizers and previewers that do not execute
    # SMIL still show a complete isometric voxel snake instead of eight
    # overlapping blocks at the motion-path origin. In browsers that support
    # SMIL, this fallback fades out after the animated snake takes over.
    fallback = node(svg, "g", id="snake-static-fallback")
    for segment in range(8):
        route_index = max(0, steps - segment)
        fallback_x, fallback_y = centre(route[route_index])
        fallback_block = node(
            fallback,
            "g",
            transform=f"translate({fallback_x:.2f} {fallback_y:.2f})",
        )
        voxel(
            fallback_block,
            1.05 if segment == 0 else 1.0 - segment * .018,
            palette[segment],
            head=(segment == 0),
        )
    node(
        fallback,
        "animate",
        attributeName="opacity",
        values="1;0",
        dur="0.45s",
        begin="0s",
        fill="freeze",
    )

    for segment in range(8):
        colours = palette[segment]
        block = node(snake, "g", id=f"snake-block-{segment}",
                     transform=f"translate({path_origin_x:.2f} {path_origin_y:.2f})")
        voxel(block, 1.05 if segment == 0 else 1.0 - segment * .018, colours, head=(segment == 0))
        offset = segment * step_seconds
        begin = -(duration - offset) if segment else -duration
        motion = node(block, "animateMotion", dur=f"{duration:.3f}s", begin=f"{begin:.3f}s",
                      repeatCount="indefinite", calcMode="linear", rotate="0", additive="sum")
        ET.SubElement(motion, qname("mpath"), {"{http://www.w3.org/1999/xlink}href": "#motion-path"})

    # Footer and metadata.
    add_text(svg, 42, 618, "quiet", size=10, fill="#c0b2cc")
    for i, colour in enumerate(("#211a2c", "#4c365e", "#634579", "#805b9c", "#a17abd")):
        node(svg, "rect", x=91 + i * 19, y=608, width="15", height="9", fill=colour)
    add_text(svg, 196, 618, "more activity", size=10, fill="#c0b2cc")
    add_text(svg, 1038, 618, f"{first_day_label(counts)} — {today_label(counts)}", size=10, fill="#c0b2cc", anchor="end")

    output.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(svg).write(output, encoding="utf-8", xml_declaration=True)
    return {
        "total": total,
        "active_days": len(active),
        "peak": max_count,
        "weeks": weeks,
        "route_steps": steps,
        "duration_seconds": round(duration, 2),
        "svg_bytes": output.stat().st_size,
    }


def first_day_label(counts: dict[dt.date, int]) -> str:
    return min(counts).isoformat() if counts else ""


def today_label(counts: dict[dt.date, int]) -> str:
    return max(counts).isoformat() if counts else ""


def make_demo(today: dt.date) -> tuple[dict[dt.date, int], int, dt.date, dt.date]:
    """Deterministic fixture for local renderer tests only; never used in Actions."""
    first = today - dt.timedelta(days=364)
    start = first - dt.timedelta(days=(first.weekday() + 1) % 7)
    end = today + dt.timedelta(days=(5 - today.weekday()) % 7)
    data: dict[dt.date, int] = {}
    cursor = first
    while cursor <= today:
        week = (cursor - first).days // 7
        weekday = cursor.weekday()
        value = 0
        if (week * 13 + weekday * 7) % 17 in (0, 1, 2):
            value = ((week * 11 + weekday * 5) % 12) + 1
        if cursor == today - dt.timedelta(days=8):
            value = 28
        data[cursor] = value
        cursor += dt.timedelta(days=1)
    return data, sum(data.values()), start, end


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", default=os.getenv("GITHUB_USERNAME") or os.getenv("GITHUB_REPOSITORY_OWNER"),
                        help="GitHub login; defaults to GITHUB_USERNAME/GITHUB_REPOSITORY_OWNER")
    parser.add_argument("--output", default="assets/contribution-city.svg", help="Output SVG path")
    parser.add_argument("--demo", action="store_true", help="Generate deterministic test data (not real GitHub activity)")
    args = parser.parse_args()
    if not args.username:
        parser.error("--username is required (or set GITHUB_USERNAME)")
    today = dt.datetime.now(dt.timezone.utc).date()
    if args.demo:
        counts, total, calendar_start, calendar_end = make_demo(today)
    else:
        token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
        counts, total, calendar_start, calendar_end = fetch_calendar(args.username, token or "", today)
    stats = build_svg(args.username, counts, total, calendar_start, calendar_end, Path(args.output))
    print(json.dumps({"username": args.username, **stats}, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
