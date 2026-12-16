"""Tools other apps on this site give Caffyne, declared under their hook caffyne_tools."""

import json
import re

import frappe
from caffyne_connect.refusing import Unknown, refuse

HOOK = "caffyne_tools"
EFFECTS = ("read", "write", "submit", "cancel", "delete")
# The apps whose tools a System Manager switched on.
APPS_ON = "caffyne_tool_apps"
NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
LONGEST_DESCRIPTION = 1024
LONGEST_SCHEMA = 8000
MOST_PER_APP = 40


def _problem(tool, app):
	if not isinstance(tool, dict):
		return "is not a dict"
	name = tool.get("name")
	if not isinstance(name, str) or not NAME.match(name):
		return "needs a name of lowercase letters, digits and _"
	method = tool.get("method")
	if not isinstance(method, str) or "." not in method:
		return "needs the dotted path of its function as method"
	try:
		fn = frappe.get_attr(method)
	except Exception:  # noqa: BLE001 - not importable: said as missing
		return f"names {method}, which this site cannot find"
	if fn not in frappe.whitelisted:
		return f"names {method}, which is not whitelisted"
	if not str(method).startswith(f"{app}."):
		return f"names {method}, which is not in {app}"
	description = tool.get("description")
	if not isinstance(description, str) or not description.strip():
		return "needs a description"
	effects = tool.get("effects")
	if not isinstance(effects, (list, tuple)) or not effects or any(e not in EFFECTS for e in effects):
		return f"needs effects, each one of {', '.join(EFFECTS)}"
	schema = tool.get("input_schema", {"type": "object", "properties": {}})
	if not isinstance(schema, dict) or schema.get("type") != "object":
		return "needs an input_schema of type object"
	if len(json.dumps(schema, default=str)) > LONGEST_SCHEMA:
		return "has an input_schema longer than this site takes"
	doctypes = tool.get("doctypes", [])
	if not isinstance(doctypes, (list, tuple)) or any(not isinstance(d, str) for d in doctypes):
		return "needs doctypes as a list of DocType names"
	missing = [d for d in doctypes if not frappe.db.exists("DocType", d)]
	if missing:
		return f"names {', '.join(missing)}, which this site does not have"
	return ""


def _shaped(tool, app):
	"""One declaration as Caffyne reads it: its name inside its app ("app/name"), and its parts as declared."""
	return {
		"name": f"{app}/{tool['name']}",
		"app": app,
		"method": tool["method"],
		"description": " ".join(str(tool["description"]).split())[:LONGEST_DESCRIPTION],
		"input_schema": tool.get("input_schema") or {"type": "object", "properties": {}},
		# In the order of EFFECTS, each once.
		"effects": [e for e in EFFECTS if e in tool["effects"]],
		"doctypes": list(dict.fromkeys(tool.get("doctypes") or [])),
	}


def declared():
	"""Every installed app's tool declarations: {app: {title, tools, problems}}."""
	out = {}
	for app in frappe.get_installed_apps():
		try:
			listed = frappe.get_hooks(HOOK, app_name=app) or []
		except Exception:  # noqa: BLE001 - an app whose hooks do not load declares nothing
			continue
		if not listed:
			continue
		tools, problems, seen = [], [], set()
		for tool in listed[:MOST_PER_APP]:
			wrong = _problem(tool, app)
			if not wrong and tool["name"] in seen:
				wrong = "has the same name as another of its tools"
			if wrong:
				problems.append({"tool": str(tool.get("name") if isinstance(tool, dict) else "") or "?", "problem": f"This tool {wrong}."})
				continue
			seen.add(tool["name"])
			tools.append(_shaped(tool, app))
		title = (frappe.get_hooks("app_title", app_name=app) or [app])[-1]
		out[app] = {"title": str(title), "tools": tools, "problems": problems}
	return out


def apps_on():
	from caffyne_connect.settings import stored

	try:
		got = json.loads(stored(APPS_ON) or "[]")
	except ValueError:
		return set()
	return {str(a) for a in got if isinstance(a, str)} if isinstance(got, list) else set()


def on():
	"""The tools of the apps switched on, in the site's app order."""
	switched = apps_on()
	return [t for app, said in declared().items() if app in switched for t in said["tools"]]


def offered():
	"""The tools offered for the signed-in person, within their Caffyne access."""
	from caffyne_connect import access

	return [t for t in on() if all(access.allowed(e, {"type": d} if d else None) for e in t["effects"] for d in (t["doctypes"] or [""]))]


def by_method(method):
	wanted = str(method or "")
	return next((t for t in on() if t["method"] == wanted), None)


def declared_read(fn):
	"""Whether a function is the method of a switched-on tool whose only effect is read."""
	for tool in on():
		if tool["effects"] == ["read"]:
			try:
				if frappe.get_attr(tool["method"]) is fn:
					return True
			except Exception:  # noqa: BLE001 - gone since: not this one
				continue
	return False


# ---- the Caffyne page: a System Manager switches each app on ----


@frappe.whitelist()
def listed():
	"""What the Caffyne page shows: each app that declares tools, whether it is on, its tools with their effects, and
	what is wrong with any that cannot be offered. Any desk user may read it; only a System Manager may switch."""
	switched = apps_on()
	return {
		"apps": [{"app": app, "title": said["title"], "on": app in switched, "tools": said["tools"], "problems": said["problems"]} for app, said in declared().items()],
		"may_change": "System Manager" in frappe.get_roles(),
	}


@frappe.whitelist(methods=["POST"])
def switch(app, on):
	"""Switches one app's tools on or off for Caffyne, for a System Manager."""
	frappe.only_for("System Manager")
	app = str(app or "")
	if app not in declared():
		refuse(Unknown, what="tools", name=app)
	switched = apps_on()
	if str(on).lower() in ("1", "true", "yes", "on"):
		switched.add(app)
	else:
		switched.discard(app)
	frappe.db.after_rollback.add(frappe.clear_cache)
	frappe.db.set_global(APPS_ON, json.dumps(sorted(switched)))
	return listed()
