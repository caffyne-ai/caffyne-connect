"""The site's whitelisted server methods, read from the installed apps' code, for find and describe. Each person sees
only what they may read."""

import ast
import inspect
import os
import re
import time

import frappe
from caffyne_connect.refusing import Gone, NotAllowed, refuse

from caffyne_connect import timed
from caffyne_connect.source import app_text

# The most of a call's docstring given with it.
ABOUT = 400
# How often the list is read again.
KEPT_FOR = 86400
SKIP = {"tests", "test", "patches", "node_modules", "__pycache__", ".git", "locale", "translations", "dist", "build"}


# ---- the list, read from the code ----


def _decorated(node, name):
	for d in node.decorator_list:
		f = d.func if isinstance(d, ast.Call) else d
		if (isinstance(f, ast.Attribute) and f.attr == name and isinstance(f.value, ast.Name) and f.value.id == "frappe") or (isinstance(f, ast.Name) and f.id == name):
			return d
	return None


def _http(d):
	if not isinstance(d, ast.Call):
		return []
	for k in d.keywords:
		if k.arg == "methods" and isinstance(k.value, (ast.List, ast.Tuple)):
			return [str(e.value).upper() for e in k.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
	return []


def _takes(node):
	a = node.args
	names = [x.arg for x in [*getattr(a, "posonlyargs", []), *a.args, *a.kwonlyargs] if x.arg not in ("self", "cls")]
	if a.vararg:
		names.append("*" + a.vararg.arg)
	if a.kwarg:
		names.append("**" + a.kwarg.arg)
	return names


def _entry(module, node, folder="", doctype="", cls=""):
	d = _decorated(node, "whitelist")
	http = _http(d)
	return {
		"path": ".".join(x for x in (module, cls, node.name) if x),
		"name": node.name,
		"module": module,
		**({"cls": cls} if cls else {}),
		**({"folder": folder} if folder and not doctype else {}),
		**({"doctype": doctype} if doctype else {}),
		"takes": _takes(node),
		"about": str(ast.get_docstring(node) or "")[:ABOUT],
		"http": http,
		"reads": bool(_decorated(node, "read_only")) or (bool(http) and set(http) == {"GET"}),
		"line": node.lineno,
		**_writes(node),
	}


# The names and calls a call's own code holds, for the platform's own_action.
NAMED = re.compile(r"^[A-Za-z][\w ]{0,59}$")
NAMES_MOST = 40


def _writes(node):
	"""For a call that acts on whoever calls it (reads the session's user): the names its code holds and the functions it
	calls."""
	names, calls, own = set(), set(), False
	for n in ast.walk(node):
		if isinstance(n, ast.Constant) and isinstance(n.value, str) and NAMED.match(n.value):
			names.add(n.value)
		elif isinstance(n, ast.Attribute):
			names.add(n.attr)
			own = own or (n.attr == "user" and isinstance(n.value, ast.Attribute) and n.value.attr == "session")
		elif isinstance(n, ast.keyword) and n.arg:
			names.add(n.arg)
		if isinstance(n, ast.Call):
			f = n.func
			calls.add(f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else "")
	if not own:
		return {}
	return {"own": True, "names": sorted(names)[:NAMES_MOST] if len(names) <= NAMES_MOST else [], "calls": sorted(c for c in calls if c)[:NAMES_MOST * 2]}


def _classes_of_kinds():
	"""Classes apps register to replace or extend a DocType's controller, mapped to that DocType."""
	out = {}
	for hook in ("override_doctype_class", "extend_doctype_class"):
		for doctype, paths in (frappe.get_hooks(hook) or {}).items():
			for p in paths if isinstance(paths, (list, tuple)) else [paths]:
				out[str(p)] = doctype
	return out


def _roots():
	out = []
	for app in frappe.get_installed_apps():
		try:
			out.append((app, os.path.realpath(frappe.get_app_path(app))))
		except Exception:  # noqa: BLE001 - an app whose folder cannot be found has nothing to read
			continue
	return out


# Frappe's base document classes; their standard methods are not listed.
STANDARD = ("frappe.model.document.Document", "frappe.model.base_document.BaseDocument")


class _Reader:
	"""The apps' code, each file read once."""

	def __init__(self, roots):
		self.roots = dict(roots)
		self.files = {}

	def module_file(self, module):
		parts = module.split(".")
		root = self.roots.get(parts[0])
		if not root:
			return None
		base = os.path.join(root, *parts[1:])
		for path in (base + ".py", os.path.join(base, "__init__.py")):
			if os.path.isfile(path):
				return path
		return None

	def read(self, module, path=None, text=None):
		if module in self.files:
			return self.files[module]
		self.files[module] = None
		path = path or self.module_file(module)
		if not path:
			return None
		try:
			text = text if text is not None else app_text(path, strict=True)
			if text is None:
				return None
			tree = ast.parse(text)
		except (SyntaxError, ValueError):
			return None
		app = module.split(".")[0]
		names, classes, functions = {}, {}, []
		for node in tree.body:
			if isinstance(node, ast.ImportFrom) and node.module and not node.level:
				for a in node.names:
					names[a.asname or a.name] = f"{node.module}.{a.name}"
			elif isinstance(node, ast.Import):
				for a in node.names:
					names[a.asname or a.name.split(".")[0]] = a.asname and a.name or a.name.split(".")[0]
			elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _decorated(node, "whitelist"):
				functions.append(node)
			elif isinstance(node, ast.ClassDef):
				bases = []
				for b in node.bases:
					try:
						bases.append(ast.unparse(b))
					except Exception:  # noqa: BLE001 - a base written some other way is not followed
						continue
				methods = [m for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and not m.name.startswith("_") and _decorated(m, "whitelist")]
				classes[node.name] = {"bases": bases, "methods": methods, "names": {m.name for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}}
		root = self.roots.get(app, "")
		self.files[module] = {"names": names, "classes": classes, "functions": functions, "file": os.path.relpath(path, os.path.dirname(root)) if root else path}
		return self.files[module]

	def base_of(self, module, written):
		"""A base as its file writes it, as a dotted class path, or None."""
		got = self.read(module)
		if not got:
			return None
		head, _, rest = written.partition(".")
		if head in got["classes"] and not rest:
			return f"{module}.{head}"
		if head in got["names"]:
			return got["names"][head] + (f".{rest}" if rest else "")
		return None

	def methods_of(self, path, seen=None):
		"""The whitelisted methods a class has, in Python's lookup order: [(method node, defining class path, file)]."""
		seen = set() if seen is None else seen
		if path in seen or path in STANDARD:
			return [], set()
		seen.add(path)
		module, _, name = path.rpartition(".")
		got = self.read(module)
		klass = (got or {}).get("classes", {}).get(name)
		if not klass:
			return [], set()
		out, named = [], set(klass["names"])
		out.extend((m, path, got["file"]) for m in klass["methods"])
		for written in klass["bases"]:
			base = self.base_of(module, written)
			if not base:
				continue
			theirs, their_names = self.methods_of(base, seen)
			out.extend(x for x in theirs if x[0].name not in named)
			named |= their_names
		return out, named


def built():
	"""Every whitelisted method in the installed apps' code."""
	roots = _roots()
	reader = _Reader(roots)
	classes = _classes_of_kinds()
	entries = []
	for app, root in roots:
		for here, dirs, files in os.walk(root):
			dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
			for f in sorted(files):
				if not f.endswith(".py") or f.startswith("test_"):
					continue
				path = os.path.join(here, f)
				rel = os.path.relpath(path, root)[:-3].split(os.sep)
				parts = [app, *(rel[:-1] if rel[-1] == "__init__" else rel)]
				module = ".".join(parts)
				folder = parts[-1] if len(parts) >= 3 and parts[-3] == "doctype" and parts[-2] == parts[-1] else ""
				text = app_text(path, strict=True)
				if text is None:
					continue
				if not folder and "whitelist" not in text:
					continue
				got = reader.read(module, path, text)
				if not got:
					continue
				for node in got["functions"]:
					entries.append({**_entry(module, node, folder), "file": got["file"], "app": app})
				if not folder:
					continue
				for name in got["classes"]:
					if name.lower() == folder.replace("_", ""):
						entries.extend(_record_methods(reader, f"{module}.{name}", module, folder, "", app))
	for path, doctype in classes.items():
		module = path.rpartition(".")[0]
		entries.extend(_record_methods(reader, path, module, "", doctype, module.split(".")[0]))
	return entries


def _record_methods(reader, path, module, folder, doctype, app):
	out = []
	got = reader.read(module) or {}
	cls = path.rpartition(".")[2]
	for node, defined_in, file in reader.methods_of(path)[0]:
		out.append({**_entry(module, node, folder, doctype, cls), "record": True, "file": got.get("file") or file, "defined_in": defined_in, "app": app})
	return out


def _version(app):
	for at in (f"{app}.__version__", f"{app}.hooks.app_version"):
		try:
			return str(frappe.get_attr(at))
		except Exception:  # noqa: BLE001 - an app without a version
			continue
	return ""


def _stamp():
	"""The mark of this site's code: its apps and their versions, on this site alone (kernel._stamped)."""
	from caffyne_connect.kernel import _stamped

	return _stamped("apis", *[(app, _version(app)) for app in frappe.get_installed_apps()])


def _in_a_trial():
	from caffyne_connect.transaction import _held

	return _held() is not None


def _entries(stamp):
	key = f"{timed.READ}apis|{stamp}"
	entries = frappe.cache().get_value(key)
	if not isinstance(entries, list):
		entries = built()
		if not _in_a_trial():
			timed.keep(key, entries, KEPT_FOR)
	return entries


def methods(unless=None):
	"""Every whitelisted method in the apps' code, as data (the kernel's code `methods`): {stamp, entries}, or {stamp,
	same} when the stamp is one of unless."""
	stamp = _stamp()
	if isinstance(unless, list) and stamp in unless:
		return {"stamp": stamp, "same": True}
	return {"stamp": stamp, "entries": _entries(stamp)}


def screen(unless=None):
	"""Where the apps' own screen code names each method (the kernel's code `screen`): {stamp, places: {path: [[file,
	line], ...]}}, or {stamp, same} when the stamp is one of unless."""
	stamp = _stamp()
	if isinstance(unless, list) and stamp in unless:
		return {"stamp": stamp, "same": True}
	return {"stamp": stamp, "places": _screen_places()}


def function(path):
	"""One server method the person may call, by its dotted path (the kernel's code `function`): what it takes, its
	docstring and code, whether it is declared a read, the HTTP methods it allows, the method it runs as, where it is
	written, and for a record's method its kind. Not found for any other."""
	from caffyne_connect import act

	path = str(path or "").strip()
	e = next((x for x in _entries(_stamp()) if x["path"] == path), None)
	kind = ""
	if e and e.get("record"):
		from frappe.model.base_document import get_controller

		kind = e.get("doctype") or {frappe.scrub(k): k for k in frappe.get_user().get_can_read()}.get(e.get("folder") or "") or ""
		if not kind or not frappe.has_permission(kind, "read"):
			refuse(Gone, what="server_call", name=path)
		fn = getattr(get_controller(kind), e["name"], None)
		fn = getattr(fn, "__func__", fn)
		if not callable(fn) or fn not in frappe.whitelisted:
			refuse(Gone, what="server_call", name=path)
		runs = path
	else:
		try:
			fn = act._function(path)
		except Exception:  # noqa: BLE001 - a method this person may not call is reported as not found, without detail
			refuse(Gone, what="server_call", name=path)
		runs = act._in_its_place(path)
	at = _defined_at(e, fn)
	return {
		"path": path,
		"record": bool(e and e.get("record")),
		"kind": kind,
		"params": _params(fn),
		"doc": inspect.getdoc(inspect.unwrap(fn)) or "",
		"source": _source(fn),
		"reads": act._declared_read(fn),
		"http": list(frappe.allowed_http_methods_for_whitelisted_func.get(fn) or []),
		"runs_as": runs,
		**({"defined_at": at} if at else {}),
	}


def record_methods(doctype):
	"""The whitelisted methods a kind's records have, as its controller holds them (the kernel's code
	`record_methods`): [{name, takes, own, frameworks, fill?}]; own: written in a class of the site's apps, frameworks: the
	framework's own Document method, fill: the label of one a make may fill its record with (act.fill_ways)."""
	from frappe.model.base_document import get_controller
	from frappe.model.document import Document

	from caffyne_connect import act

	if not frappe.has_permission(doctype, "read"):
		refuse(NotAllowed, right="read", doctype=doctype)
	cls = get_controller(doctype)
	own = {n for k in cls.__mro__ if not issubclass(Document, k) for n in vars(k)}
	whitelisted = set(frappe.whitelisted)
	fills = {w["name"]: w["label"] for w in act.fill_ways(doctype)}
	out = []
	for name in sorted(n for n in dir(cls) if not n.startswith("_")):
		fn = getattr(cls, name, None)
		bare = getattr(fn, "__func__", fn)
		if not callable(fn) or (fn not in whitelisted and bare not in whitelisted):
			continue
		out.append({"name": name, "takes": act._takes(bare), "own": name in own, "frameworks": fn is getattr(Document, name, None), **({"fill": fills[name]} if name in fills else {})})
	return out


# ---- what the person may see ----


def _params(fn):
	try:
		signature = inspect.signature(inspect.unwrap(fn))
	except (TypeError, ValueError):
		return []
	out = []
	for name, p in signature.parameters.items():
		if name in ("self", "cls"):
			continue
		one = {"name": ("*" if p.kind == p.VAR_POSITIONAL else "**" if p.kind == p.VAR_KEYWORD else "") + name}
		if p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
			one["required"] = p.default is inspect.Parameter.empty
			if p.default is not inspect.Parameter.empty:
				d = p.default
				one["default"] = d if isinstance(d, (str, int, float, bool)) or d is None else repr(d)
		if p.annotation is not inspect.Parameter.empty:
			one["type"] = p.annotation if isinstance(p.annotation, str) else inspect.formatannotation(p.annotation)
		out.append(one)
	return out


def _source(fn):
	try:
		return inspect.getsource(inspect.unwrap(fn))
	except (OSError, TypeError):
		return ""


_JS_KEPT = {}
_QUOTED = re.compile(r"""['"`]([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){2,})['"`]""")
SCREEN_CODE = (".js", ".ts", ".vue", ".html")


def _screen_files():
	for app, root in _roots():
		top = os.path.dirname(root)
		for here, dirs, files in os.walk(root):
			dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
			for f in sorted(files):
				if f.endswith(SCREEN_CODE) and not f.endswith(".min.js") and ".bundle." not in f:
					yield top, os.path.join(here, f)


def _screen_places():
	site, stamp = frappe.local.site, _stamp()
	kept = _JS_KEPT.get(site)
	if kept and kept[0] == stamp and time.monotonic() - kept[2] < KEPT_FOR:
		return kept[1]
	key = f"{timed.READ}apis_js|{stamp}"
	places = frappe.cache().get_value(key)
	if not isinstance(places, dict):
		places = {}
		apps = tuple(f"{a}." for a in frappe.get_installed_apps())
		for top, path in _screen_files():
			text = app_text(path, top, strict=True)
			if text is None:
				continue
			for m in _QUOTED.finditer(text):
				if m.group(1).startswith(apps):
					places.setdefault(m.group(1), []).append((os.path.relpath(path, top), text.count("\n", 0, m.start()) + 1))
		if not _in_a_trial():
			timed.keep(key, places, KEPT_FOR)
	_JS_KEPT.pop(site, None)
	_JS_KEPT[site] = (stamp, places, time.monotonic())
	return places


def _defined_at(entry, fn):
	"""Where a method is written: {path, line}; None where it is not in an app."""
	if entry and entry.get("file") and entry.get("line") and entry.get("app"):
		return {"path": f"{entry['app']}/{entry['file']}", "line": entry["line"]}
	try:
		real = inspect.unwrap(fn)
		file, line = os.path.realpath(inspect.getsourcefile(real) or ""), inspect.getsourcelines(real)[1]
	except (TypeError, OSError):
		return None
	for app, root in _roots():
		if file.startswith(root + os.sep):
			return {"path": f"{app}/{os.path.relpath(file, os.path.dirname(root))}", "line": line}
	return None


