#!/usr/bin/env python3 -S

"""
Alfred UI pulse script for the `lu` panel: reads `~/.cache/llm-usage.json` and prints
a JSON Action that rebuilds the `body` view of ui.json.

Each limit is a row: name, a bar of % used with a tick at how far through its reset
window we are (the pace marker), % used, and time to reset. A bar is orange when
usage is ahead of pace (on course to run out before the reset) and red at 80% used.
"""

import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from llm_usage import DATA_FILE, LOG_FILE, NAMES, RING_FULL_USD, STALE_SECS, human_duration, parse_time  # noqa: E402

LABELS = {
	"session": "Session",
	"weekly_all": "Weekly",
	"premium_interactions": "Premium requests",
	"balance": "Balance",
}
# Length of each limit's reset window, to place the pace marker. Monthly limits are
# worked out from the reset date instead (see window_start).
WINDOWS = {"session": timedelta(hours=5), "weekly": timedelta(days=7)}
NAME_WIDTH = 130
PCT_WIDTH = 48
RESET_WIDTH = 120
BAR_HEIGHT = 8


def label(name):
	if name in LABELS:
		return LABELS[name]
	# e.g. "weekly_scoped (Fable)" -> "Weekly · Fable"
	if name.startswith("weekly_scoped (") and name.endswith(")"):
		return f"Weekly · {name[len('weekly_scoped ('):-1]}"
	return name.replace("_", " ").capitalize()


def window_start(provider, name, resets_at):
	"""Start of the window ending at `resets_at`, or None if unknown."""
	for prefix, length in WINDOWS.items():
		if name.startswith(prefix):
			return resets_at - length
	if provider == "copilot":
		# Monthly, resetting on the 1st.
		month_before = (resets_at.replace(day=1) - timedelta(days=1)).replace(day=1)
		return month_before.replace(hour=resets_at.hour, minute=resets_at.minute, second=0, microsecond=0)
	return None


def until_text(resets_at, now):
	secs = resets_at.timestamp() - now
	if secs <= 0:
		return "resetting"
	if secs < 24 * 3600:
		return human_duration(secs)
	return f"{resets_at.astimezone():%a %d %b}"


def text(s, colour=None, width=None, align=None, **font):
	c = {"type": "label", "text": s}
	if colour:
		c["colour"] = colour
	if font:
		c["font"] = font
	if align:
		c["textalign"] = align
	if width:
		c["constraints"] = {"size": {"width": width}}
	return c


def bar(used, pace, colour):
	"""A progress bar, with a thin tick at `pace` (0..1) if known."""
	layers = [{
		"type": "progress",
		"progress": max(0.0, min(1.0, used)),
		"colour": colour,
		"background": "quaternaryLabelColor",
		"thickness": BAR_HEIGHT,
		"constraints": {"position": "centre", "stretch": "horizontal"},
	}]
	if pace is not None:
		# Two flex columns weighted elapsed : remaining; the tick sits at the left edge of the second.
		p = max(0.002, min(0.998, pace))
		layers.append({
			"type": "view",
			"layout": "flex",
			"cols": 2,
			"rows": 1,
			"components": [
				{"constraints": {"grid": {"col": 0, "colweight": p}}},
				{
					"constraints": {"grid": {"col": 1, "colweight": 1 - p}},
					"components": [{
						"background": "labelColor",
						"cornerradius": 1,
						"constraints": {"position": "left", "size": {"width": 2, "height": BAR_HEIGHT + 8}},
					}],
				},
			],
		})
	return {"type": "view", "layout": "stack", "components": layers}


def row(name, used, pace, colour, right, tooltip=None):
	r = {
		"type": "view",
		"layout": "border",
		"spacing": 12,
		"components": [
			{**text(name, width=NAME_WIDTH), "constraints": {"region": "left", "size": {"width": NAME_WIDTH}, "position": "centre", "stretch": "horizontal"}},
			{**bar(used, pace, colour), "constraints": {"region": "centre"}},
			{
				"type": "view",
				"layout": "inline",
				"spacing": 8,
				"constraints": {"region": "right"},
				"components": right,
			},
		],
	}
	if tooltip:
		r["tooltip"] = tooltip
	return r


def limit_row(provider, l, now):
	used = l["used_pct"] / 100
	resets_at = datetime.fromisoformat(l["resets_at"].replace("Z", "+00:00")) if l.get("resets_at") else None
	pace = None
	tooltip = None
	if resets_at:
		start = window_start(provider, l["name"], resets_at)
		if start:
			length = (resets_at - start).total_seconds()
			pace = (now - start.timestamp()) / length
			if pace > 0.02 and used > 0:
				projected = used / pace * 100
				tooltip = f"{pace * 100:.0f}% of the window gone · on course for {projected:.0f}% by the reset"
	if used >= 0.8:
		colour = "systemRedColor"
	elif pace is not None and used > pace + 0.05:
		colour = "systemOrangeColor"
	else:
		colour = "controlAccentColor"
	if "entitlement" in l:
		tooltip = f"{l['used']:g} of {l['entitlement']:g} used" + (f" · {tooltip}" if tooltip else "")
	right = [
		text(f"{l['used_pct']:.0f}%", width=PCT_WIDTH, align="right", monospaced="digits", weight="semibold"),
		text(until_text(resets_at, now) if resets_at else "", "secondaryLabelColor", RESET_WIDTH, "right", monospaced="digits"),
	]
	return row(label(l["name"]), used, pace, colour, right, tooltip)


def credit_row(provider, c, now):
	full = c["limit_usd"] or RING_FULL_USD.get(provider)
	used = 1 - c["remaining_usd"] / full if full else 0
	of = f" of ${c['limit_usd']:g}" if c["limit_usd"] is not None else ""
	colour = "systemRedColor" if used >= 0.8 else "controlAccentColor"
	ends = until_text(datetime.fromisoformat(c["resets_at"].replace("Z", "+00:00")), now) if c.get("resets_at") else ""
	right = [
		text(f"${c['remaining_usd']:.2f}{of} left", align="right", monospaced="digits", weight="semibold"),
		text(ends, "secondaryLabelColor", RESET_WIDTH if ends else None, "right", monospaced="digits"),
	]
	right = [r for r in right if r["text"]]
	tooltip = None if c["limit_usd"] else f"Bar drawn against ${full:g}" if full else None
	return row(label(c["name"]), used, None, colour, right, tooltip)


def header(provider, data, index):
	name = NAMES.get(provider, provider)
	url = data.get("dashboard_url", "")
	left = {
		"type": "button",
		"bordered": False,
		"text": name,
		"font": {"weight": "bold", "size": "medium"},
		"tooltip": f"Open {url} (⌘{index})",
		"shortcut": f"⌘{index}",
		"events": [{"triggers": "actioned", "action": {"type": "json", "src": {"open": {"type": "url", "src": url}}}}],
		"constraints": {"region": "left"},
	}
	right = []
	if data.get("plan"):
		right.append(text(data["plan"], "tertiaryLabelColor", size="small"))
	if data["status"] != "ok":
		right.append(text(f"⚠︎ update failed: {data['error']}", "systemRedColor", size="small"))
	if data.get("suspended"):
		right.append(text("account suspended", "systemRedColor", size="small", weight="bold"))
	return {
		"type": "view",
		"layout": "border",
		"components": [
			left,
			{"type": "view", "layout": "inline", "spacing": 8, "constraints": {"region": "right", "position": "right"}, "components": right},
		],
	}


def section(provider, data, index, now):
	rows = [limit_row(provider, l, now) for l in data.get("limits", [])]
	rows += [credit_row(provider, c, now) for c in data.get("credits", [])]
	if not rows:
		rows = [text("No data yet", "secondaryLabelColor")]
	return {
		"type": "view",
		"layout": "inline",
		"direction": "vertical",
		"spacing": 6,
		"components": [header(provider, data, index), *rows],
	}


def footer(d, now):
	fetched = parse_time(d["fetched_at"])
	age = now - fetched
	failed = sum(p["status"] != "ok" for p in d["providers"].values())
	stale = age > STALE_SECS
	ok = not failed and not stale
	if failed:
		status = f"{failed} of {len(d['providers'])} providers failed"
	elif stale:
		status = "stale: is the com.shri.llm-usage LaunchAgent running?"
	else:
		status = "all providers OK"
	return {
		"type": "button",
		"bordered": False,
		"text": f"Updated {human_duration(age)} ago ({datetime.fromtimestamp(fetched):%H:%M}) · {status}",
		"image": {"type": "symbol", "src": "checkmark.circle.fill" if ok else "exclamationmark.triangle.fill"},
		"contenttintcolour": "systemGreenColor" if ok else "systemRedColor",
		"font": {"size": "small"},
		"tooltip": "Open the log (⌘L)",
		"shortcut": "⌘L",
		"events": [{"triggers": "actioned", "action": {"type": "json", "src": {"open": {"type": "file", "src": str(LOG_FILE)}}}}],
		"constraints": {"position": "left"},
	}


def main():
	now = time.time()
	if not DATA_FILE.exists():
		components = [text(f"{DATA_FILE} not found. Is the com.shri.llm-usage LaunchAgent loaded?", "systemRedColor")]
	else:
		d = json.loads(DATA_FILE.read_text())
		components = [section(p, data, i, now) for i, (p, data) in enumerate(d["providers"].items(), 1)]
		components.append(footer(d, now))
	print(json.dumps({"update": {"relayout": True, "ids": {"body": {"components": components}}}}))


if __name__ == "__main__":
	main()
