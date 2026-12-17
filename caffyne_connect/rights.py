"""Who may do what, read before and after a change, role by role, as the site resolves it."""

import json

import frappe

from caffyne_connect import ends
from caffyne_connect.refusing import refuse

SHIPPED, OWN = "DocPerm", "Custom DocPerm"
OPENED_BY, OWN_OPENED_BY = "Has Role", "Custom Role"
TABLES = frozenset(f"tab{t}" for t in (SHIPPED, OWN, OPENED_BY, OWN_OPENED_BY))


def begin():
	from caffyne_connect.transaction import _guard

	_guard()
	frappe.local.flags.caffyne_rights = None
	frappe.local.flags.caffyne_people = {}
	frappe.local.flags.caffyne_asking = None
	_asking()


def watch():
	"""Watches this request's or job's writes when nothing is watching them yet."""
	if not isinstance(frappe.local.flags.get("caffyne_people"), dict):
		begin()
	_asking()


def install():
	"""Once per process: the site's request handlers ask managing_kept as a watched request ends."""
	import frappe.api
	import frappe.handler

	for module in (frappe.api, frappe.handler):
		module.handle = _asked_after(module.handle)


def _asked_after(real):
	import functools

	if getattr(real, "_caffyne_kept", False):
		return real

	@functools.wraps(real)
	def handle(*args, **kwargs):
		out = real(*args, **kwargs)
		if isinstance(frappe.local.flags.get("caffyne_people"), dict):
			managing_kept()
		return out

	handle._caffyne_kept = True
	return handle


def _asking():
	"""Remembers who the work runs as, while the session still names them."""
	user = getattr(frappe.session, "user", None) if getattr(frappe.local, "session", None) else None
	if user and user != "Guest":
		frappe.local.flags.caffyne_asking = user


def before_a_write(table):
	"""Called before a row-changing statement runs; the first on a permission table takes the reading."""
	if table in PEOPLE or table in TABLES:
		frappe.local.flags.caffyne_rights_written = True
	if table in TABLES and frappe.local.flags.get("caffyne_rights") is None:
		frappe.local.flags.caffyne_rights = False  # no second reading while this one is taken
		try:
			frappe.local.flags.caffyne_rights = held()
		except Exception:  # noqa: BLE001 - the site's own write goes on
			frappe.local.flags.caffyne_rights = False
	reads = frappe.local.flags.get("caffyne_people")
	if isinstance(reads, dict):
		_asking()
	if table in PEOPLE and isinstance(reads, dict) and table not in reads:
		reads[table] = None
		try:
			reads[table] = PEOPLE[table]()
		except Exception:  # noqa: BLE001 - the site's own write goes on
			reads[table] = None


def standard_first(doc, method=None):
	"""Before Caffyne makes a kind's first rule of its own: its standard rules copied in as its own, as the site's
	permission manager does."""
	if not isinstance(frappe.local.flags.get("caffyne_people"), dict) or frappe.local.flags.get("caffyne_copying_rules") or not doc.get("parent"):
		return
	if frappe.db.exists(OWN, {"parent": doc.parent}) or (doc.name and frappe.db.exists(SHIPPED, doc.name)):
		return
	key = _rule_key(doc)
	made = []
	frappe.local.flags.caffyne_copying_rules = True
	try:
		for row in frappe.get_all(SHIPPED, fields="*", filters={"parent": doc.parent}):
			if _rule_key(row) == key:
				continue
			copy = frappe.new_doc(OWN)
			copy.update(row)
			copy.insert(ignore_permissions=True)
			made.append(copy.name)
	finally:
		frappe.local.flags.caffyne_copying_rules = None
	frappe.local.flags.caffyne_made_with = [*(frappe.local.flags.get("caffyne_made_with") or []), *((OWN, n) for n in made)]


def standard_roles_first(doc, method=None):
	"""Before Caffyne makes a report's or page's first list of roles: the roles it ships with put in first, as the
	site's own page does."""
	built = getattr(frappe.local, "caffyne_built", None)
	if built is None or built.doctype != doc.doctype:
		return
	given = {r.role for r in doc.get("roles") or []}
	for kind in _opened_kinds():
		name = doc.get(kind.lower())
		if not name or built.get(kind.lower()) != name or frappe.db.exists(OWN_OPENED_BY, {kind.lower(): name}):
			continue
		for role in frappe.get_all(OPENED_BY, filters={"parent": name, "parenttype": kind}, pluck="role", order_by="idx"):
			if role and role not in given:
				doc.append("roles", {"role": role})
				given.add(role)


def _opened_kinds():
	return [k for k in ("Page", "Report") if frappe.db.has_column(OWN_OPENED_BY, k.lower())]


def _rule_key(row):
	return (row.get("role"), frappe.utils.cint(row.get("permlevel")), frappe.utils.cint(row.get("if_owner")))


def is_a_rule(doctype):
	"""Whether a record of this DocType is a permission rule."""
	return doctype in (SHIPPED, OWN, OWN_OPENED_BY)


def notes_a_rule(doc):
	"""Whether a record the site is making notes a change to a permission rule."""
	try:
		return any(is_a_rule(doc.get(df.options)) for df in doc.meta.fields if df.fieldtype == "Dynamic Link" and df.options)
	except Exception:  # noqa: BLE001 - a record with no meta to read is not a note
		return False


def _the_rights():
	from frappe.permissions import rights

	return [r for r in rights if frappe.db.has_column(OWN, r) and frappe.db.has_column(SHIPPED, r)]


def held():
	"""The rights in force: {doctype: {(role, level): {right: "all" | "own"}}}."""
	cols = _the_rights()
	said = ", ".join(f"`{c}`" for c in cols)
	read = {}
	for table in (SHIPPED, OWN):
		by = read[table] = {}
		for row in frappe.db.sql(f"select parent, role, permlevel, if_owner, {said} from `tab{table}`", as_dict=True):
			if not row.parent or not row.role:
				continue
			has = by.setdefault(row.parent, {}).setdefault((row.role, int(row.permlevel or 0)), {})
			for c in cols:
				if row.get(c) and has.get(c) != "all":
					has[c] = "own" if row.if_owner else "all"
	return {**read[SHIPPED], **read[OWN], **_opened()}


def _opened():
	"""Who may open each page and report: {(kind, name): {(role, 0): {"open": "all"}}}."""
	kinds = _opened_kinds()
	roles = {}
	for row in frappe.db.sql(f"select parent, parenttype, role from `tab{OPENED_BY}` where parenttype in %s", ((*kinds, OWN_OPENED_BY),), as_dict=True):
		if row.role:
			roles.setdefault((row.parenttype, row.parent), {})[(row.role, 0)] = {"open": "all"}
	out = {key: has for key, has in roles.items() if key[0] != OWN_OPENED_BY}
	if kinds:
		for row in frappe.db.sql(f"select name, {', '.join(f'`{k.lower()}`' for k in kinds)} from `tab{OWN_OPENED_BY}`", as_dict=True):
			for k in kinds:
				if row.get(k.lower()):
					own = roles.get((OWN_OPENED_BY, row.name), {})
					out[(k, row[k.lower()])] = {**out.get((k, row[k.lower()]), {}), **own} if k == "Page" else own
	return out


def moved():
	"""What this request's writes changed of who may do what, role by role, each right by its name ("read", "open");
	None when no permission table was written."""
	was = frappe.local.flags.get("caffyne_rights")
	frappe.local.flags.caffyne_rights = None
	if not isinstance(was, dict):
		return None
	now, out = held(), []
	names = [*_the_rights(), "open"]
	for doctype in sorted(set(was) | set(now), key=str):
		b, a = was.get(doctype) or {}, now.get(doctype) or {}
		if a == b:
			continue
		for key in sorted(set(b) | set(a), key=lambda k: (k[1], k[0])):
			h, n = b.get(key) or {}, a.get(key) or {}
			if h == n:
				continue
			one = {
				"gains": [r for r in names if n.get(r) == "all" and h.get(r) != "all"],
				"gains_on_own": [r for r in names if n.get(r) == "own" and not h.get(r)],
				"loses": [r for r in names if h.get(r) and not n.get(r)],
				"narrowed_to_own": [r for r in names if h.get(r) == "all" and n.get(r) == "own"],
			}
			of = {"doctype": doctype[0], "name": doctype[1]} if isinstance(doctype, tuple) else {"doctype": doctype}
			out.append({**of, "role": key[0], "level": key[1], "had": bool(h), **{k: v for k, v in one.items() if v}})
	return out


# ---- what each person may do ----

MANAGES = "System Manager"


def _groups():
	held = {}
	for row in frappe.db.sql("select parent, role from `tabHas Role` where parenttype = 'User' and ifnull(role, '') != ''", as_dict=True):
		held.setdefault(row.parent, set()).add(row.role)
	return held


def _logins():
	return {row.name: int(row.enabled or 0) for row in frappe.db.sql("select name, enabled from `tabUser`", as_dict=True)}


def _held_to():
	held = {}
	for row in frappe.db.sql("select user, allow, for_value, ifnull(applicable_for, '') as only_in from `tabUser Permission`", as_dict=True):
		held.setdefault(row.user, set()).add((row.allow, row.for_value, row.only_in))
	return held


def _shared():
	held = {}
	cols = [c for c in ("read", "write", "submit", "share") if frappe.db.has_column("DocShare", c)]
	for row in frappe.db.sql(f"select user, everyone, share_doctype, share_name, {', '.join(f'`{c}`' for c in cols)} from `tabDocShare`", as_dict=True):
		may = tuple(c for c in cols if row.get(c))
		if may:
			held.setdefault("" if row.everyone else row.user, {})[(row.share_doctype, row.share_name)] = may
	return held


PEOPLE = {"tabHas Role": _groups, "tabUser": _logins, "tabUser Permission": _held_to, "tabDocShare": _shared}


def _record(doctype, name, only_in=""):
	return {"doctype": doctype, "name": str(name or ""), **({"in": only_in} if only_in else {})}


def _shared_with(user, key, rights):
	"""A record shared with a person and what they may do with it; `theirs` where it is their own login."""
	return {**_record(*key), "may": list(rights), **({"theirs": True} if key[0] == "User" and user and str(key[1]) == str(user) else {})}


def forget():
	"""After an undo of rights writes, clears the site's caches of them for everyone."""
	if not frappe.local.flags.get("caffyne_rights_written"):
		return
	frappe.local.flags.caffyne_rights_written = None
	from frappe.cache_manager import clear_defaults_cache, clear_doctype_cache, user_cache_keys

	frappe.cache.delete_key(user_cache_keys)
	frappe.cache.delete_keys("user:")
	clear_defaults_cache()
	clear_doctype_cache()


def people_moved(keep=False):
	"""What this request's writes changed of what each person may do, as facts (records by kind and name, rights by
	their name); None when no such table was written. keep: the readings stay."""
	reads = frappe.local.flags.get("caffyne_people")
	if not keep:
		frappe.local.flags.caffyne_people = {}
	if not isinstance(reads, dict) or not reads:
		return None
	out = {}

	def of(user):
		return out.setdefault(user, {"user": user})

	was = reads.get("tabHas Role")
	if isinstance(was, dict):
		now = _groups()
		for user in set(was) | set(now):
			joins, leaves = sorted(now.get(user, set()) - was.get(user, set())), sorted(was.get(user, set()) - now.get(user, set()))
			if joins:
				of(user)["joins"] = joins
			if leaves:
				of(user)["leaves"] = leaves
	was = reads.get("tabUser")
	if isinstance(was, dict):
		now = _logins()
		for user in set(was) | set(now):
			if user not in was:
				of(user)["made"] = True
			elif user not in now:
				of(user)["removed"] = True
			elif was[user] != now[user]:
				of(user)["turned_on" if now[user] else "turned_off"] = True
	was = reads.get("tabUser Permission")
	if isinstance(was, dict):
		now = _held_to()
		for user in set(was) | set(now):
			more, fewer = now.get(user, set()) - was.get(user, set()), was.get(user, set()) - now.get(user, set())
			if more:
				of(user)["held_to"] = [_record(*row) for row in sorted(more)]
			if fewer:
				of(user)["no_longer_held_to"] = [_record(*row) for row in sorted(fewer)]
	was = reads.get("tabDocShare")
	if isinstance(was, dict):
		now = _shared()
		for user in set(was) | set(now):
			b, a = was.get(user) or {}, now.get(user) or {}
			gains = [_shared_with(user, key, [r for r in a[key] if r not in (b.get(key) or ())]) for key in sorted(a) if set(a[key]) - set(b.get(key) or ())]
			loses = [_shared_with(user, key, [r for r in b[key] if r not in (a.get(key) or ())]) for key in sorted(b) if set(b[key]) - set(a.get(key) or ())]
			if gains:
				of(user)["shared"] = gains
			if loses:
				of(user)["unshared"] = loses
	found = []
	for user in sorted(out):
		one = out[user]
		if user:
			one["full_name"] = frappe.db.get_value("User", user, "full_name") or user
		found.append(one)
	return found


class KeepsManaging(frappe.ValidationError):
	"""Work that would leave its person, or everyone, unable to manage the site. facts: {who: "asker" | "everyone", site}."""


class PeopleNeedAYes(frappe.ValidationError):
	"""Work that changes what a person may do, not agreed on a card. facts: {people: what each gains or loses}."""


class RightsNeedAYes(frappe.ValidationError):
	"""Work that takes rights from a group, not agreed on a card. facts: {lost: [{role, doctype, name?}]}."""


def managing_kept(save_point=None):
	"""Refuses work that leaves the person without the site's managing group when they held it, or leaves nobody holding
	it."""
	reads = frappe.local.flags.get("caffyne_people")
	if not isinstance(reads, dict) or not (isinstance(reads.get("tabHas Role"), dict) or isinstance(reads.get("tabUser"), dict)):
		return
	me = frappe.local.flags.get("caffyne_asking") or frappe.session.user
	now = _groups()
	was = reads["tabHas Role"] if isinstance(reads.get("tabHas Role"), dict) else now
	on = _logins()
	was_on = reads["tabUser"] if isinstance(reads.get("tabUser"), dict) else on
	_managing_stays(_managers(was, was_on), _managers(now, on), me, lambda: ends.undo(save_point))


def _managers(groups, logins):
	return {u for u, has in groups.items() if MANAGES in has and logins.get(u) and u not in ("Administrator", "Guest")}


def _managing_stays(before, after, me, undo=None):
	who = "asker" if me in before and me not in after else "everyone" if before and not after else None
	if who is None:
		return
	site = frappe.db.get_default("company") or frappe.local.site
	if undo is not None:
		undo()
	refuse(KeepsManaging, who=who, site=site)


def login_kept(doc, method=None):
	"""Applies managing_kept before a user's login is turned off."""
	if not isinstance(frappe.local.flags.get("caffyne_people"), dict) or doc.is_new() or frappe.utils.cint(doc.enabled):
		return
	_asking()
	groups, logins = _groups(), _logins()
	if not logins.get(doc.name):
		return
	_managing_stays(_managers(groups, logins), _managers(groups, {**logins, doc.name: 0}), frappe.local.flags.get("caffyne_asking") or frappe.session.user)


def kept(found, carded, save_point, people=None):
	"""Undoes and refuses a kept batch that takes rights from a role or changes what a person may do, unless agreed on a
	card."""
	if people and not carded:
		ends.undo(save_point)
		refuse(PeopleNeedAYes, people=people)
	lost = [c for c in found or [] if c.get("loses") or c.get("narrowed_to_own")]
	if lost and not carded:
		ends.undo(save_point)
		facts = [{"role": c["role"], "doctype": c["doctype"], **({"name": c["name"]} if c.get("name") else {})} for c in lost]
		refuse(RightsNeedAYes, lost=list({json.dumps(f, sort_keys=True): f for f in facts}.values()))
	return found


def said(found, people=None):
	return {**({} if found is None else {"rights": found}), **({"people": people} if people else {})}


def rule_kinds():
	"""The DocTypes that hold permission rules."""
	return [SHIPPED, OWN, OWN_OPENED_BY]


# The DocTypes whose records decide who may do what: the permission rules, who may open a page or a report, a person's
# roles, a role itself, the profiles that give roles or modules, and the rules that hold a person to some records.
GOVERNING = (SHIPPED, OWN, OPENED_BY, OWN_OPENED_BY, "Role", "Role Profile", "Module Profile", "User Permission")


def governs(doctype):
	"""Whether a record of this DocType decides who may do what."""
	return doctype in GOVERNING


