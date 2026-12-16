"""The site's own record of each call Caffyne made to it with its key (the Caffyne Call list, for System Managers)."""

import frappe

DOCTYPE = "Caffyne Call"
TABLE = "tabCaffyne Call"
KEEP_DAYS = 90
REFUSED_EVERY = 60
BEHALF = {"": "Nobody", "person": "Person", "routine": "Routine"}


def _method():
	"""The method called, as Caffyne names it ("kernel.run")."""
	return str(frappe.local.flags.get("caffyne_method") or "")[:140]


def _address():
	return str(getattr(frappe.local, "request_ip", "") or "")[:140]


def _actor(behalf, routine):
	"""Who acted; for a call for nobody, Caffyne."""
	said = frappe.local.flags.get("caffyne_actor")
	if said:
		return str(said)[:200]
	return f"routine:{routine}" if behalf == "routine" and routine else "caffyne" if not behalf else ""


def allowed(acted_as, behalf="", routine="", generation=None):
	_write("Allowed", "", acted_as, behalf, routine, generation)


def refused(reason, acted_as="", behalf="", routine="", generation=None):
	"""A refused attempt, kept once per REFUSED_EVERY for its address and reason."""
	cache = frappe.cache()
	if not cache.set(cache.make_key(f"caffyne-call-refused:{_address()}:{reason}"), 1, nx=True, ex=REFUSED_EVERY):
		return
	_write("Refused", reason, acted_as, behalf, routine, generation)


def refused_later(reason, acted_as="", behalf="", routine=""):
	"""A refusal found while the call ran, kept once the call's work is committed or rolled back."""
	generation = frappe.local.flags.get("caffyne_generation")
	done = []

	def keep():
		if not done:
			done.append(True)
			refused(reason, acted_as, behalf, routine, generation)

	frappe.db.after_commit.add(keep)
	frappe.db.after_rollback.add(keep)


CHANGED_CHARS = 140
DID = {"made": "made", "changed": "changed", "deleted": "deleted", 1: "submitted", 2: "cancelled"}


def changed_line(noted):
	"""What a call's work did, in one line ("Sales Invoice ACC-SINV-0001 submitted; ..."); "" when it wrote nothing."""
	did = {}
	for what, doctype, name in list(noted or []):
		if doctype and name and (doctype, name) not in did:
			did[(doctype, name)] = DID.get(what, what)
	for (doctype, name), (_was, now) in getattr(noted, "moved", {}).items():
		if doctype and name:
			did[(doctype, name)] = "deleted" if (doctype, name) in getattr(noted, "deleted", {}) else DID.get(now, did.get((doctype, name), "changed"))
	items = []
	for (doctype, name), word in did.items():
		try:
			if frappe.get_meta(doctype).istable:
				continue
		except Exception:  # noqa: BLE001 - a kind gone since: said as it was named
			pass
		items.append(f"{doctype} {name} {word}")
	line = ""
	for i, item in enumerate(items):
		after = len(items) - i - 1
		nxt = f"{line}; {item}" if line else item
		if len(nxt) + len(f", and {after} more" if after else "") > CHANGED_CHARS:
			return f"{line}, and {len(items) - i} more" if line else item[:CHANGED_CHARS]
		line = nxt
	return line


def done(noted):
	"""Adds a "Done" row for a call whose work is committed."""
	line = changed_line(noted)
	if not line:
		return
	user = frappe.session.user
	routine = str(frappe.local.flags.get("caffyne_routine") or "")
	behalf = "routine" if routine else "person" if user and user != "Guest" else ""
	generation = frappe.local.flags.get("caffyne_generation")
	method = _method()

	def keep():
		frappe.local.flags.caffyne_method = method
		_write("Done", line, user, behalf, routine, generation)

	frappe.db.after_commit.add(keep)


def _write(outcome, reason, acted_as, behalf, routine, generation):
	try:
		if not frappe.db.table_exists(DOCTYPE):
			return
		now = frappe.utils.now()
		frappe.db.sql(
			f"""insert into `{TABLE}` (name, creation, modified, owner, modified_by, docstatus, idx, method, outcome, reason,
				acted_as, on_behalf, actor, routine, generation, address) values (%s, %s, %s, 'Guest', 'Guest', 0, 0, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
			(frappe.generate_hash(length=10), now, now, _method(), outcome, str(reason or "")[:140], str(acted_as or "")[:140], BEHALF.get(behalf, behalf),
			 _actor(behalf, routine), str(routine or "")[:140], int(generation or 0), _address()),
		)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		_seal_after()
	except Exception:
		frappe.logger("caffyne_connect").warning("A call from Caffyne could not be recorded", exc_info=True)


def _seal_after():
	"""Seals the chain once the request has responded, once per request; outside a request, now."""
	from caffyne_connect import chain

	later = getattr(getattr(frappe.local, "request", None), "after_response", None)
	if later is None:
		chain.seal()
		return
	if frappe.local.flags.get("caffyne_seal_after"):
		return
	frappe.local.flags.caffyne_seal_after = True
	later.add(chain.seal)


def prune():
	"""Daily: removes rows older than KEEP_DAYS, keeping the chain's anchor."""
	if not frappe.db.table_exists(DOCTYPE):
		return
	from caffyne_connect import chain

	chain.cut(frappe.utils.add_days(frappe.utils.now_datetime(), -KEEP_DAYS))
	frappe.db.commit()  # nosemgrep: frappe-manual-commit
