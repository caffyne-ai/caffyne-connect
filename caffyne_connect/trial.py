"""A routine's Try: run a step as the person, read back the result, then roll everything back."""

from contextlib import contextmanager

import frappe

from caffyne_connect.transaction import (
	_Held,
	_Queue,
	_apps_on,
	_at_commit,
	_describe_all,
	_forgotten,
	_guard,
	_note,
	_outward,
	_webhooks_at_commit,
	saves_at_once,
	together,
	undid_itself,
)


@contextmanager
def undone():
	"""Rolls back everything done inside; nothing it triggers leaves the site. Yields what was held back."""
	db = frappe.db
	if getattr(db, "_disable_transaction_control", 0):
		from caffyne_connect.refusing import TryBound, refuse

		refuse(TryBound, what="busy")
	_guard()
	_describe_all()
	held, mine, fires = _Held(), {}, {"events": [], "said": []}
	held.told = []
	frappe.local.flags.caffyne_try = held
	frappe.local.flags.caffyne_undo = mine
	frappe.local.flags.caffyne_undid = None
	frappe.local.flags.caffyne_fires = fires
	from caffyne_connect import rights

	rights.begin()
	held.rights = None
	held.people = None
	wrote = frappe.local.flags.get("caffyne_wrote")
	frappe.local.flags.caffyne_wrote = []
	control = hasattr(db, "_disable_transaction_control")
	if control:
		db._disable_transaction_control = 1
	try:
		with together(in_a_try=True):
			yield held
	finally:
		from caffyne_connect import ends

		try:
			frappe.local.flags.caffyne_wrote = wrote
			# Runs after-commit jobs bound to this trial now.
			_queued_for_the_commit(db)
		finally:
			# Undoes the trial's work whatever was raised.
			try:
				# Transaction control first.
				if control:
					db._disable_transaction_control = 0
				frappe.local.flags.caffyne_try = None
				frappe.local.flags.caffyne_undo = None
				frappe.local.flags.pop("caffyne_memo", None)
				frappe.local.flags.pop("caffyne_fires", None)
				try:
					held.people = rights.people_moved()
					held.rights = rights.moved()
				except Exception:  # noqa: BLE001 - a transaction the trial left unreadable: the rollback still runs
					held.rights = None
			finally:
				try:
					ends.undo()
				finally:
					_forgotten(mine)
		hooks = _webhooks_at_commit()
		if getattr(frappe.local, "_webhook_queue", None):
			held.extend(_at_commit())
			del frappe.local._webhook_queue
		held.fires = fires["said"] + hooks + _apps_on(fires["events"])


def _queued_for_the_commit(db):
	"""Runs each after-commit job bound to this trial's stand-in queue."""
	waiting = getattr(getattr(db, "after_commit", None), "_functions", None)
	if not waiting:
		return
	for fn in list(waiting):
		cells = getattr(fn, "__closure__", None) or ()
		if any(isinstance(getattr(c, "cell_contents", None), _Queue) for c in cells):
			try:
				waiting.remove(fn)
				fn()
			except Exception:  # noqa: BLE001 - could not be run: still reported as a job
				_note({"kind": "job"}, False)


def tried(go):
	"""Runs a step, reads back its result, then rolls it back. A refusal is raised as the site raised it."""
	failed = None
	with undone() as held:
		frappe.local.message_log = []
		try:
			said = go()
			undid = undid_itself()
			if undid is not None:
				raise undid
		except Exception as err:  # noqa: BLE001 - refused: nothing is kept
			said, failed = None, err
	out = _outward(held)
	fires = {"fires": list(held.fires)} if held.fires else {}
	fires.update(saves_at_once(held))
	if failed is not None:
		if any(h.get("refused") for h in held):
			return {"preview": True, "untried": True, "held": out, **fires}
		raise failed
	from caffyne_connect.act import with_moves

	jobs = [m for h in held if h.get("kind") == "job" for m in h.get("moves") or []]
	return with_moves({**(said or {}), "preview": True, **({"held": out} if out else {}), **fires}, jobs)
