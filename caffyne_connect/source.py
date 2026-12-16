"""Read-only search and reading of the site's own code (its installed apps, Server and Client Scripts), as the signed-in
person. Files that may hold secrets are never read."""

import fnmatch
import os
import re
import time

import frappe
from caffyne_connect.refusing import KeptOut, Misshapen, Unknown, Unsaid, refuse

from caffyne_connect.sandbox import SAID, within

LONGEST = 8
BIGGEST = 1_000_000
WINDOW = 200
WIDEST = 240
SKIP = {".git", "node_modules", "__pycache__", "dist", "build", ".github", "locale", "translations"}
# The kinds of file there are to read; any other kind is not read or listed.
CODE = frozenset((
	".py", ".pyi", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".json", ".html", ".htm", ".jinja", ".j2", ".css", ".scss",
	".sass", ".less", ".md", ".markdown", ".rst", ".txt", ".toml", ".cfg", ".ini", ".yml", ".yaml", ".xml", ".csv", ".sh", ".graphql", ".in",
))
DOCUMENTS = frozenset(("README", "LICENSE", "LICENCE", "COPYING", "NOTICE", "CHANGELOG", "AUTHORS", "Makefile", "Dockerfile", "Procfile"))
NOT_CODE = (".min.js", ".min.css")
# Never read: files that may hold secrets.
SECRET = re.compile(
	r"(secret|passw|credential|site_config|private[._-]?key|api[._-]?key|(^|/)id_(rsa|dsa|ecdsa|ed25519)|(^|[/._-])env([._-]|$)"
	r"|\.(pem|key|p12|pfx|jks|keystore|kdbx|gpg|asc|der|crt|cer|ovpn|sql|sqlite3?|db)(\.|$))", re.I)
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY|PuTTY-User-Key-File-\d+:")
SCRIPTS = {"Server Script": ("script", ["script_type", "reference_doctype", "doctype_event", "api_method", "disabled"]), "Client Script": ("script", ["dt", "view", "enabled"])}


def _apps():
	out = {}
	for app in frappe.get_installed_apps():
		try:
			out[app] = os.path.realpath(frappe.get_app_path(app, ".."))
		except Exception:  # noqa: BLE001 - an app whose folder cannot be found has nothing to read
			continue
	return out


def _place(path):
	"""Resolves "app/path/in/it" to (app, app folder, path on disk), confined to that app's folder."""
	app, _, rest = str(path or "").strip().strip("/").partition("/")
	apps = _apps()
	if app not in apps:
		# A path relative to an app's folder resolves to the one app that has it.
		whole = str(path or "").strip().strip("/")
		has = [a for a, root in apps.items() if whole and _inside(os.path.join(root, whole), root) and os.path.exists(os.path.join(root, whole))]
		if len(has) == 1:
			app, rest = has[0], whole
	if app not in apps:
		refuse(Unknown, what="app", name=app, among=list(apps), scripts=list(SCRIPTS))
	root = apps[app]
	full = os.path.realpath(os.path.join(root, rest))
	if not _inside(full, root):
		refuse(KeptOut, what="place", outside=True)
	if os.path.normpath(rest) not in ("", ".") and _kept_out(os.path.normpath(rest)):
		refuse(KeptOut, what="place")
	return app, root, full


def _inside(path, root):
	"""Whether a path, its links followed, is inside the app's folder."""
	full, root = os.path.realpath(path), os.path.realpath(root)
	return full == root or full.startswith(root + os.sep)


def _title(app):
	try:
		return str((frappe.get_hooks("app_title", app_name=app) or [app])[-1])
	except Exception:  # noqa: BLE001 - fall back to the folder name
		return app.replace("_", " ")


def _near(app, root, name):
	"""Folders and files of an app with this name, for a mistyped path."""
	found = []
	for folder, dirs, files in os.walk(root):
		dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
		for d in dirs:
			if d == name and not _kept_out(os.path.relpath(os.path.join(folder, d), root)):
				found.append(f"{app}/{os.path.relpath(os.path.join(folder, d), root)}/")
		for f in files:
			if f == name and _code_named(os.path.join(folder, f), root):
				found.append(f"{app}/{os.path.relpath(os.path.join(folder, f), root)}")
		if len(found) >= 8:
			break
	return found[:8]


def _kept_out(inside):
	"""Whether a path inside an app is never read or listed: dot names and names that may hold a secret."""
	inside = str(inside).replace(os.sep, "/")
	return any(part.startswith(".") for part in inside.split("/") if part not in ("", ".")) or bool(SECRET.search(inside))


def _code_named(path, root):
	"""Whether a path inside an app names a file to read."""
	name = os.path.basename(path)
	kind = os.path.splitext(name)[1].lower()
	return (kind in CODE or not kind and name in DOCUMENTS) and not name.endswith(NOT_CODE) and not _kept_out(os.path.relpath(path, root))


def _readable(full, root):
	"""Whether a file is one to read, by both the name asked and the file it leads to."""
	real, home = os.path.realpath(full), os.path.realpath(root)
	if not real.startswith(home + os.sep) or not os.path.isfile(real) or os.path.getsize(real) > BIGGEST:
		return False
	given = os.path.join(home, os.path.relpath(os.path.abspath(full), os.path.abspath(root)))
	return _code_named(given, home) and _code_named(real, home)


def _text(full, root, strict=False):
	"""A file's text, or None for one not to read. strict: non-text is None."""
	if not _readable(full, root):
		return None
	try:
		with open(os.path.realpath(full), encoding="utf-8", errors="strict" if strict else "replace") as f:
			opened, judged = os.fstat(f.fileno()), os.stat(os.path.realpath(full))
			if (opened.st_dev, opened.st_ino) != (judged.st_dev, judged.st_ino) or opened.st_size > BIGGEST:
				return None
			text = f.read()
	except (UnicodeDecodeError, OSError):
		return None
	return None if PRIVATE_KEY.search(text) else text


def app_text(path, root=None, strict=False):
	"""The text of an app's file, read through _text; None for a file of no app."""
	if root is not None:
		return _text(os.path.abspath(str(path or "")), os.path.realpath(root), strict)
	asked = os.path.abspath(str(path or ""))
	real = os.path.realpath(asked)
	roots = _apps().values()
	for root in roots:
		if asked.startswith(root + os.sep):
			return _text(asked, root, strict)
	for root in roots:
		if real.startswith(root + os.sep):
			return _text(real, root, strict)
	return None


TEXTS_MOST = 8


def texts(paths):
	"""Each app file named "app/path in it", whole, as open would read it (the kernel's code `texts`): {path: text},
	None for one that is not there or not one to read."""
	apps = _apps()
	out = {}
	for path in [str(p or "").strip().strip("/") for p in (paths or [])][:TEXTS_MOST]:
		app, _, rest = path.partition("/")
		root = apps.get(app)
		full = os.path.realpath(os.path.join(root, rest)) if root and rest else ""
		out[path] = _text(full, root, strict=True) if full and _inside(full, root) and not _kept_out(os.path.normpath(rest)) else None
	return out


def _files(root, start, wanted):
	if os.path.isfile(start):
		if _readable(start, root):
			yield start
		return
	if start != root and _kept_out(os.path.relpath(start, root)):
		return
	for folder, dirs, files in os.walk(start):
		dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
		for name in sorted(files):
			if wanted and not fnmatch.fnmatch(name, wanted):
				continue
			full = os.path.join(folder, name)
			if _readable(full, root):
				yield full


REFUSED = set()


def _scripts(kind=None):
	"""The site's scripts the person may read: (script DocType, name, code, where it applies)."""
	out = []
	REFUSED.clear()
	for doctype, (field, about) in SCRIPTS.items():
		if kind and doctype != kind:
			continue
		if not frappe.has_permission(doctype, "read"):
			REFUSED.add(doctype)
			continue
		try:
			rows = frappe.get_list(doctype, fields=["name", field, *about], limit_page_length=0, order_by="name asc")
		except frappe.PermissionError:
			REFUSED.add(doctype)
			continue
		except Exception:  # noqa: BLE001 - a DocType this site does not have
			continue
		for r in rows:
			out.append((doctype, r["name"], str(r.get(field) or ""), {k: r.get(k) for k in about if r.get(k) not in (None, "")}))
	return out


def _scripts_looked_at(kinds):
	"""Of the script kinds looked through, those the site has none of and those the person may not read."""
	refused = [k for k in kinds if k in REFUSED]
	none = [k for k in kinds if k not in REFUSED]
	return {**({"none": none} if none else {}), **({"refused": refused} if refused else {})}


BUILT = {"assets", "dist", "build", "vendor", "static", "bundles", "node_modules", "lib"}


def _rank(place):
	"""Sort key: server code first, then definitions, form scripts, the rest, and built files last."""
	parts = place.split("/")
	ext = os.path.splitext(parts[-1])[1].lower()
	built = any(p.lower() in BUILT for p in parts[1:-1]) or ".min." in parts[-1] or "bundle" in parts[-1]
	kind = {".py": 0, ".json": 1, ".js": 2, ".ts": 2, ".vue": 3, ".html": 4}.get(ext, 5)
	return (1 if built else 0, kind, len(parts), place)


def _clip(line):
	line = line.rstrip("\n").strip()
	return line if len(line) <= WIDEST else line[:WIDEST] + " …"


def search(pattern, path="", include="", show="places", context=0):
	"""Where a regular expression matches in this site's apps and scripts. show: "places" (default) or "lines"."""
	text = str(pattern or "")
	if not text.strip():
		refuse(Unsaid, needs="pattern", do="search")
	try:
		rx = re.compile(text)
	except re.error as err:
		refuse(Misshapen, what="pattern", why=str(err))
	lines_wanted = str(show or "places") == "lines"
	around = max(0, min(int(context or 0), 5))
	wanted = str(include or "").strip()
	path = str(path or "").strip().strip("/")
	kind = path.split("/")[0] if path.split("/")[0] in SCRIPTS else None
	began, stopped = time.monotonic(), False
	places, lines, total, kept = [], [], 0, 0

	def take(where, body):
		nonlocal total, kept
		rows = body.splitlines()
		hits = [n for n, row in enumerate(rows, 1) if rx.search(row)]
		if not hits:
			return
		total += len(hits)
		places.append({"place": where, "matches": len(hits), "first": f"{hits[0]}: {_clip(rows[hits[0] - 1])}"})
		if lines_wanted and kept < SAID:
			shown = set()
			for n in hits:
				for m in range(max(1, n - around), min(len(rows), n + around) + 1):
					if m not in shown and kept < SAID:
						shown.add(m)
						lines.append(f"{where}:{m}{':' if m == n else '-'} {_clip(rows[m - 1])}")
						kept += len(lines[-1]) + 4

	if not kind:
		targets = [_place(path)] if path else [(app, root, root) for app, root in _apps().items()]
		if path and not os.path.exists(targets[0][2]):
			app, root, full = targets[0]
			near = _near(app, root, os.path.basename(full))
			refuse(Unknown, what="path", name=path, file=os.path.basename(full), app=app, title=_title(app), near=list(near))
		for app, root, start in targets:
			for full in _files(root, start, wanted):
				if time.monotonic() - began > LONGEST:
					stopped = True
					break
				body = _text(full, root, strict=True)
				if body is None:
					continue
				if rx.search(body):
					take(f"{app}/{os.path.relpath(full, root)}", body)
			if stopped:
				break
	looked_at_scripts = [kind] if kind else (list(SCRIPTS) if not path else [])
	if kind or not path:
		for doctype, name, code, _about in _scripts(kind):
			if path and path != doctype and not path.startswith(f"{doctype}/{name}"):
				continue
			if rx.search(code):
				take(f"{doctype}/{name}", code)

	# The answer holds what fits its room, the site's own code first.
	places.sort(key=lambda p: _rank(p["place"]))
	out = {"matches": total, "in": len(places), "show": "lines" if lines_wanted else "places"}
	if path and not kind:
		out["app"] = _title(path.split("/")[0])
	given, _ = within(lines if lines_wanted else places)
	out["lines" if lines_wanted else "places"] = given
	cut = (lines_wanted and total > len(given)) or (not lines_wanted and len(places) > len(given))
	if stopped:
		out["stopped_after"] = LONGEST
	elif cut:
		out["cut"] = True
	if not places:
		out["scripts"] = _scripts_looked_at(looked_at_scripts)
		if not kind:
			out["apps"] = list(_apps())
	return out


def open_(path, start=1, lines=WINDOW):
	"""Opens an app file from a line, a folder, a script ("Server Script/<name>"), or a script DocType's scripts."""
	start, lines = max(1, int(start or 1)), max(1, min(int(lines or WINDOW), 1000))
	path = str(path or "").strip().strip("/")
	kind, _, name = path.partition("/")
	if kind in SCRIPTS:
		if not name:
			listed = [{"name": n, **about} for _k, n, _c, about in _scripts(kind)]
			if listed:
				return {"path": path, **_listed("scripts", listed)}
			return {"path": path, "none": kind, **({"refused": True} if kind in REFUSED else {})}
		doc = frappe.get_doc(kind, name)
		doc.check_permission("read")
		field, about = SCRIPTS[kind]
		rows = str(doc.get(field) or "").splitlines()
		return {"path": path, **{k: doc.get(k) for k in about if doc.get(k) not in (None, "")}, **_window(rows, start, lines)}
	_app, root, full = _place(path)
	title = _title(_app)
	if os.path.isdir(full):
		if full != root and _kept_out(os.path.relpath(full, root)):
			refuse(KeptOut, what="folder")
		items = sorted(i for i in os.listdir(full) if i not in SKIP and (_readable(os.path.join(full, i), root) if os.path.isfile(os.path.join(full, i)) else not _kept_out(os.path.relpath(os.path.join(full, i), root))))
		return {"path": path, "app": title, **_listed("folder", [i + ("/" if os.path.isdir(os.path.join(full, i)) else "") for i in items])}
	if not os.path.exists(full):
		name = os.path.basename(full)
		near = _near(_app, root, name)
		refuse(Unknown, what="path", name=path, file=name, app=_app, title=title, near=list(near))
	text = _text(full, root)
	if text is None:
		refuse(KeptOut, what="file")
	return {"path": path, "app": title, **_window(text.splitlines(), start, lines)}


# ---- skills: guidance that apps ship for working with them ----

# A skill is an app's `skills/<name>/` folder holding SKILL.md and the files it refers to.
SKILL_FILE = "SKILL.md"
MOST_SKILLS = 40
MOST_SKILL_FILES = 30
ABOUT = re.compile(r"\A\s*---\s*\n(.*?)\n---\s*\n?", re.S)


def _skill_said(text):
	"""A skill's front matter: its name and when to use it."""
	found = ABOUT.match(text)
	said, key = {}, ""
	for line in (found.group(1) if found else "").splitlines():
		if line[:1] in (" ", "\t") and key:
			said[key] = (said[key] + " " + line.strip()).strip()
			continue
		key, sep, value = line.partition(":")
		key = key.strip()
		if sep:
			said[key] = re.sub(r"^[>|][+-]?\s*", "", value.strip()).strip("\"'").strip()
	return said


def _skill_file(full, home):
	"""Whether a skill's file may be read, judged on its path inside the skill."""
	return _readable(full, home)


def _skill_files(folder, most=MOST_SKILL_FILES):
	"""A skill's other files; at most `most` for the list every desk is given (None: all of them)."""
	out = []
	for at, dirs, files in os.walk(folder):
		dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
		for name in sorted(files):
			full = os.path.join(at, name)
			if full != os.path.join(folder, SKILL_FILE) and _skill_file(full, folder):
				out.append(os.path.relpath(full, folder))
	return out if most is None else out[:most]


def skills():
	"""Every skill the installed apps ship: name ("app/skill"), description and other files."""
	out = []
	for app, root in _apps().items():
		home = os.path.join(root, "skills")
		if not os.path.isdir(home):
			continue
		for name in sorted(os.listdir(home)):
			full = os.path.join(home, name, SKILL_FILE)
			if name.startswith(".") or not _inside(full, root) or not _skill_file(full, os.path.join(home, name)):
				continue
			text = _text(full, os.path.join(home, name))
			if text is None:
				continue
			said = _skill_said(text[:6000])
			if not said.get("description"):
				continue
			# Angle brackets are removed.
			about = re.sub(r"[<>]", "", said["description"])[:1024].strip()
			out.append({"name": f"{app}/{name}", "description": about, "files": _skill_files(os.path.join(home, name))})
	return out[:MOST_SKILLS]


def skill(name, file=""):
	name = str(name or "").strip().strip("/")
	listed = {s["name"]: s for s in skills()}
	if name not in listed:
		refuse(Unknown, what="skill", name=name, among=list(listed))
	app, _, folder = name.partition("/")
	home = os.path.realpath(os.path.join(_apps()[app], "skills", folder))
	wanted = str(file or "").strip().lstrip("./") or SKILL_FILE
	full = os.path.realpath(os.path.join(home, wanted))
	if not full.startswith(home + os.sep) or not _inside(full, _apps()[app]) or not _skill_file(full, home):
		refuse(Unknown, what="skill_file", name=wanted, skill=name, among=list(listed[name]["files"]))
	text = _text(full, home)
	if text is None:
		refuse(Unknown, what="skill_file", name=wanted, skill=name, among=list(listed[name]["files"]))
	if wanted == SKILL_FILE:
		text = ABOUT.sub("", text, count=1)
	rows = text.strip().splitlines()
	shown, _ = within(rows)
	out = {"skill": name, "file": wanted, "text": "\n".join(shown)}
	if len(shown) < len(rows):
		out.update(of=len(rows), open=f"{app}/{os.path.relpath(full, _apps()[app])}", next_from=len(shown) + 1)
	others = _skill_files(home, None) if wanted == SKILL_FILE else []
	if others:
		out.update(_listed("its_other_files", others))
	return out


def _listed(key, items):
	"""As many items as one answer holds, and how many more there are."""
	shown, _ = within(items)
	return {key: shown, **({f"{key}_more": len(items) - len(shown)} if len(shown) < len(items) else {})}


def _window(rows, start, lines):
	"""The lines asked for from start, as many as one answer holds."""
	shown, _ = within([f"{n}: {r[:WIDEST * 2]}" for n, r in enumerate(rows[start - 1 : start - 1 + lines], start)])
	out = {"lines": shown, "of": len(rows), "from_line": start}
	if start - 1 + len(shown) < len(rows):
		out["next_from"] = start + len(shown)
	return out


# ---- the parts of what the site holds about a kind ----


def _pointing_kinds():
	"""Every non-child DocType with a field naming a DocType: (doctype, field)."""
	rows = frappe.get_all("DocField", filters={"fieldtype": "Link", "options": "DocType"}, fields=["parent", "fieldname"])
	rows += [{"parent": r.dt, "fieldname": r.fieldname} for r in frappe.get_all("Custom Field", filters={"fieldtype": "Link", "options": "DocType"}, fields=["dt", "fieldname"])]
	out = []
	for r in rows:
		try:
			meta = frappe.get_meta(r["parent"])
		except Exception:  # noqa: BLE001 - a definition left behind by an uninstalled app
			continue
		if meta.istable or meta.issingle or meta.is_virtual:
			continue
		df = meta.get_field(r["fieldname"])
		about = bool(df and df.reqd) and not meta.is_submittable
		out.append((r["parent"], r["fieldname"], about))
	return sorted(set(out))


def _hooks_about(doctype):
	"""Every app hook naming this DocType or "*", in install order."""
	out = []
	apps = frappe.get_installed_apps()
	for app in apps:
		try:
			hooks = frappe.get_hooks(app_name=app) or {}
		except Exception:  # noqa: BLE001
			continue
		for name, value in hooks.items():
			if isinstance(value, dict):
				for key in (doctype, "*"):
					if key == "*" and app == apps[0]:
						continue
					if key in value:
						said = value[key]
						if isinstance(said, dict):
							for event, target in said.items():
								out.append({"_app": app, "hook": name, "for": key, "on": event, "code": target if isinstance(target, (str, list)) else str(target)})
						else:
							out.append({"_app": app, "hook": name, "for": key, "code": said})
			elif isinstance(value, list) and doctype in [str(v) for v in value]:
				out.append({"_app": app, "hook": name, "lists": doctype})
	return out


CLASS_HOOKS = ("override_doctype_class", "extend_doctype_class")


def _controllers(doctype, meta):
	from frappe.modules import get_module_path, scrub

	files = []
	try:
		files.append(os.path.join(get_module_path(meta.module), "doctype", scrub(doctype), scrub(doctype) + ".py"))
	except Exception:  # noqa: BLE001 - a DocType made on the site has no controller file
		pass
	for app in frappe.get_installed_apps():
		for target in [t for hook in CLASS_HOOKS for t in (frappe.get_hooks(hook, app_name=app) or {}).get(doctype, []) or []]:
			try:
				files.append(os.path.realpath(frappe.get_attr(target.rsplit(".", 1)[0]).__file__))
			except Exception:  # noqa: BLE001
				continue
	return [f for f in files if os.path.isfile(f)]


def _where(full):
	apps = _apps()
	app = next((a for a, root in apps.items() if full.startswith(root + os.sep)), "")
	return f"{app}/{os.path.relpath(full, apps[app])}" if app else full


def _links_to(doctype):
	rows = [(r.parent, r.fieldname) for r in frappe.get_all("DocField", filters={"fieldtype": "Link", "options": doctype}, fields=["parent", "fieldname"])]
	rows += [(r.dt, r.fieldname) for r in frappe.get_all("Custom Field", filters={"fieldtype": "Link", "options": doctype}, fields=["dt", "fieldname"])]
	return sorted(set(r for r in rows if r[0] != doctype))


def _app_of_module(module):
	return frappe.db.get_value("Module Def", module, "app_name") if module else None


def _logs():
	"""DocTypes treated as logs."""
	out = set()
	for v in frappe.get_hooks("default_log_clearing_doctypes", {}) or {}:
		out.add(v)
	return out


# ---- what the site holds about a kind, as data (the kernel's code `about`) ----

ABOUT_FIELD_KEYS = ("fieldname", "label", "fieldtype", "options", "reqd", "mandatory_depends_on", "unique", "set_only_once", "depends_on")
# How long the scan for code that makes a kind runs before it says it stopped.
MAKING_SECONDS = LONGEST * 2


def _texts_of(files):
	"""Each file as [where it is, its text], for files that are ones to read."""
	out = []
	for full in files:
		root = next((r for r in _apps().values() if full.startswith(r + os.sep)), None)
		text = _text(full, root) if root else None
		if text is not None:
			out.append([_where(full), text])
	return out


def about_facts(doctype):
	"""What the site holds about a kind, for Caffyne to read what it and its apps change: the apps in install order,
	the kind's fields and naming, its Customize Form changes and custom fields with the app each came with, its
	controllers' code and every app hook naming it (with the classes they put in), the kinds whose records name a kind,
	the site's log kinds and modules, the kinds linking to it, and the code that makes one or takes away the standard
	way to make one, each file whole. Not found, or refused, for a kind the person may not read."""
	doctype = str(doctype or "").strip()
	if not frappe.db.exists("DocType", doctype):
		raise frappe.DoesNotExistError
	if not frappe.has_permission(doctype, "read"):
		raise frappe.PermissionError
	meta = frappe.get_meta(doctype)
	apps = frappe.get_installed_apps()
	hooks = _hooks_about(doctype)
	targets = [t for h in hooks if h["hook"] in CLASS_HOOKS for t in (h["code"] if isinstance(h["code"], list) else [h["code"]])]
	classes = {}
	for target in dict.fromkeys(str(t) for t in targets):
		try:
			full = os.path.realpath(frappe.get_module(target.rsplit(".", 1)[0]).__file__)
		except Exception:  # noqa: BLE001 - a class that cannot be found adds nothing
			continue
		got = _texts_of([full])
		if got:
			classes[target] = got[0]
	making, stopped = _making_files(doctype)
	removing = _removing_files(doctype)
	return {
		"doctype": doctype,
		"apps": [[a, _title(a)] for a in apps],
		"own": _app_of_module(meta.module),
		"module": meta.module,
		"custom": bool(meta.custom),
		"autoname": meta.autoname or "",
		"is_submittable": bool(meta.is_submittable),
		"fields": [{k: df.get(k) for k in ABOUT_FIELD_KEYS if df.get(k) not in (None, "", 0)} for df in meta.fields],
		"setters": [[p.field_name, p.property, p.value, _app_of_module(p.module) if p.module else None] for p in frappe.get_all("Property Setter", filters={"doc_type": doctype}, fields=["field_name", "property", "value", "module"])],
		"custom_fields": {r.fieldname: _app_of_module(r.module) for r in frappe.get_all("Custom Field", filters={"dt": doctype}, fields=["fieldname", "module"])},
		"controllers": _texts_of(_controllers(doctype, meta)),
		"hooks": hooks,
		"classes": classes,
		"pointing": [list(p) for p in _pointing_kinds()],
		"logs": sorted(_logs()),
		"modules": dict(frappe.get_all("Module Def", fields=["name", "app_name"], as_list=True)),
		"links_to": [list(r) for r in _links_to(doctype)],
		"overrides": {k: v[-1] for k, v in (frappe.get_hooks("override_whitelisted_methods") or {}).items() if v},
		"making": making,
		**({"making_stopped": True} if stopped else {}),
		"removing": removing,
		"client_scripts": [[name, where.get("dt", ""), code] for _kind, name, code, where in _scripts("Client Script") if code],
	}


def _making_files(doctype):
	"""Every app file of Python that names this kind where a record is made ([app, where, text]), and whether the scan
	stopped before it read them all."""
	d = re.escape(doctype)
	pattern = re.compile(rf"""["']doctype["']\s*:\s*["']{d}["']|\bdoctype\s*=\s*["']{d}["']|new_doc\(\s*["']{d}["']""")
	out, began = [], time.time()
	for app, root in _apps().items():
		for full in _files(root, root, "*.py"):
			if time.time() - began > MAKING_SECONDS:
				return out, True
			parts = full.split(os.sep)
			if {"tests", "test", "patches"} & set(parts) or os.path.basename(full).startswith("test_"):
				continue
			text = _text(full, root)
			if text is not None and pattern.search(text):
				out.append([app, _where(full), text])
	return out, False


def _removing_files(doctype):
	"""Every app form script that takes away the standard button making this kind ([where, text]), built files left out."""
	d = re.escape(doctype)
	pattern = re.compile(rf"""remove_(?:custom|inner)_button\(\s*(?:__\(\s*)?["']{d}["']""")
	out = []
	for _app, root in _apps().items():
		for full in _files(root, root, "*.js"):
			if _rank(_where(full))[0]:
				continue
			text = _text(full, root)
			if text is not None and pattern.search(text):
				out.append([_where(full), text])
	return out
