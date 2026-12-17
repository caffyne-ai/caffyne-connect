"""What a routine may do on this site: what its Caffyne Routine Grant allows, made when a person publishes it."""

import json

import frappe


ROUTINE_HEADER = "X-Caffyne-Routine"
DOCTYPE = "Caffyne Routine Grant"
READING = frozenset(("read", "select", "report", "print", "export"))
IMPLIED = {"select": ("read",), "report": ("read",), "print": ("read",), "export": ("read",)}


class NoGrant(frappe.PermissionError):
	"""A call for a routine whose grant is missing, revoked or exceeded. facts: {why}, a code."""

	refused_for = "grant"

	def __init__(self, why):
		super().__init__(why)
		self.facts = {"why": why}


def header(name):
	"""A header of the request, "" when there is none."""
	if getattr(frappe.local, "request", None) is None:
		return ""
	return str(frappe.get_request_header(name) or "")


def routine(name, wanted=""):
	"""What a routine's grant lets a call do: (user to act as, scope, routine id). A grant acts as the one person who
	published it, with their own rights; its readers only narrow what that person reads for them (held_by), so a
	role others hold never widens what a routine reads."""
	if not name or not frappe.db.exists(DOCTYPE, name):
		raise NoGrant("no_grant")
	g = frappe.db.get_value(DOCTYPE, name, ["user", "routine", "scope", "revoked"], as_dict=True)
	if g.revoked:
		raise NoGrant("revoked")
	wanted = str(wanted or "").strip().lower()
	if wanted and wanted != str(g.user).lower():
		raise NoGrant("only_its_person")
	return g.user, json.loads(g.scope or "{}"), g.routine


def reader(given):
	"""A reader the routine's grant in force names (a person it names, or one holding a role it names): their user,
	for narrowing what its person reads for them (held_by)."""
	scope = frappe.local.flags.get("caffyne_scope")
	if scope is None:
		raise NoGrant("held_by_needs_a_grant")
	wanted = str(given or "").strip().lower()
	user = frappe.db.get_value("User", {"name": wanted, "user_type": "System User", "enabled": 1}, "name") if wanted else None
	if not user:
		raise NoGrant("not_a_reader")
	readers = scope.get("readers") or {}
	named = {str(u).lower() for u in readers.get("users") or []}
	roles = set(readers.get("roles") or [])
	if wanted in named or (roles and frappe.db.exists("Has Role", {"parenttype": "User", "parent": user, "role": ["in", list(roles)]})):
		return user
	raise NoGrant("not_a_reader")


class as_reader:
	"""While a reader's own rights are asked, inside this call only (what they may read narrows what the grant's person
	reads for them; nothing read as them leaves the site but what both may read). Reads only."""

	def __init__(self, user):
		self.user = user

	def __enter__(self):
		self.was = frappe.session.user
		self.scope = frappe.local.flags.get("caffyne_scope")
		frappe.set_user(self.user)
		frappe.local.flags.caffyne_scope = {**(self.scope or {}), "reading": True}
		return self

	def __exit__(self, *exc):
		frappe.set_user(self.was)
		frappe.local.flags.caffyne_scope = self.scope
		return False


def _linked(kinds):
	out = set()
	for doctype in kinds:
		# Existence first.
		if not frappe.db.exists("DocType", doctype):
			continue
		meta = frappe.get_meta(doctype)
		for df in meta.get_link_fields() + meta.get_table_fields():
			if df.fieldtype == "Link":
				out.add(df.options)
			else:
				out.update(f.options for f in frappe.get_meta(df.options).get_link_fields())
	return out


def allows(scope, doctype, ptype, parent_doctype=None):
	"""Whether a routine's scope allows this permission on this kind."""
	kinds = scope.get("kinds") or {}
	ptype = ptype or "read"
	if scope.get("reading") and ptype not in READING:
		return False
	# A report the grant names reads what it reads with the person's own rights, as when they open it.
	if ptype in READING and frappe.local.flags.get("caffyne_report") in (scope.get("reports") or []):
		return True
	held = set(kinds.get(doctype) or [])
	if not held and parent_doctype and frappe.get_meta(doctype).istable:
		held = set(kinds.get(parent_doctype) or [])
	if ptype in held or any(p in held for p in IMPLIED.get(ptype, ())):
		return True
	if ptype == "select":
		held_kinds = tuple(sorted(k for k, p in kinds.items() if p))
		cache = frappe.local.flags.setdefault("caffyne_linked", {})
		if held_kinds not in cache:
			cache[held_kinds] = _linked(held_kinds)
		return doctype in cache[held_kinds]
	return False


def _outside(what):
	frappe.local.flags.caffyne_out_of_scope = what
	frappe.throw(frappe._("Not permitted"), frappe.PermissionError)


def runs(report):
	"""Under a routine's grant, a report runs only when the grant names it."""
	scope = frappe.local.flags.get("caffyne_scope")
	if scope is not None and str(report or "") not in (scope.get("reports") or []):
		_outside(f"report {report}")


class reading_report:
	"""While a report the grant names runs: its own reads are the report's."""

	def __init__(self, report):
		self.report = str(report or "")

	def __enter__(self):
		self.was = frappe.local.flags.get("caffyne_report")
		frappe.local.flags.caffyne_report = self.report
		return self

	def __exit__(self, *exc):
		frappe.local.flags.caffyne_report = self.was
		return False


def calls(doctype):
	"""Under a routine's grant, a record's action runs only when the grant may change that kind."""
	scope = frappe.local.flags.get("caffyne_scope")
	if scope is not None and not allows(scope, doctype, "write"):
		_outside(f"write {doctype}")


def opens(file):
	"""Whether a file the person may open is one this call may open now."""
	scope = frappe.local.flags.get("caffyne_scope")
	if scope is None or not file.is_private or allows(scope, "File", "read"):
		return True
	kind = file.attached_to_doctype
	return bool(kind and file.attached_to_name and frappe.db.exists("DocType", kind) and allows(scope, kind, "read")
		and frappe.has_permission(kind, "read", doc=file.attached_to_name))  # fmt: skip


def outside(what):
	"""Refuses a call for asking outside its routine's scope."""
	_outside(what)


def install():
	"""Frappe's permission check answered within a routine's grant."""
	import sys

	import frappe.permissions as permissions

	original = permissions.has_permission
	if getattr(original, "_caffyne_scoped", False):
		return

	def has_permission(doctype, ptype="read", doc=None, user=None, *args, **kwargs):
		scope = frappe.local.flags.get("caffyne_scope")
		if scope is not None and (user is None or str(user).casefold() == str(frappe.session.user).casefold()) and doctype:
			parent = kwargs.get("parent_doctype")
			if not allows(scope, doctype, ptype, parent):
				frappe.local.flags.caffyne_out_of_scope = f"{ptype} {doctype}"
				return False
			# The flag is the latest check's: a refusal after this one is the site's own, not the grant's.
			frappe.local.flags.pop("caffyne_out_of_scope", None)
		return original(doctype, ptype, doc, user, *args, **kwargs)

	has_permission._caffyne_scoped = True
	has_permission._caffyne_access = getattr(original, "_caffyne_access", False)
	has_permission.__wrapped__ = original
	for module in list(sys.modules.values()):
		if getattr(module, "has_permission", None) is original:
			try:
				module.has_permission = has_permission
			except (AttributeError, TypeError):
				continue
