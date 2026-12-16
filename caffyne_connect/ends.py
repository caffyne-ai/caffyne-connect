"""Ends database work: every rollback this app makes, and a connection a request left open."""

import sys
import threading

import frappe


def undo(save_point=None):
	"""Rolls back the transaction, or to `save_point`."""
	db = frappe.db
	try:
		if save_point:
			db.rollback(save_point=save_point)
		else:
			db.rollback()
		_forgotten()
		return
	except Exception as refused:
		first = refused.__context__
		fresh(db)
		_forgotten()
		if not save_point:
			return
		if isinstance(first, Exception) and not isinstance(first, frappe.ValidationError):
			raise first from None
		raise


def _forgotten():
	"""Forgets what the site cached of the undone work; never fails the undo."""
	try:
		from caffyne_connect import rights

		rights.forget()
	except Exception:  # noqa: BLE001
		pass


def fresh(db=None):
	"""Closes the connection, discarding its transaction; the next statement opens a new one."""
	db = db or frappe.db
	_closed(db)
	if getattr(db, "_disable_transaction_control", 0):
		return
	try:
		db.rollback()
	except Exception:  # noqa: BLE001 - the database still refuses: no connection is kept
		_closed(db)


def _closed(db):
	"""Closes `db`'s connection and keeps no reference to it."""
	conn = getattr(db, "_conn", None)
	try:
		db.close()
	except Exception:  # noqa: BLE001 - closed directly below
		pass
	if getattr(db, "_conn", None) is not None:
		try:
			conn.close()
		except Exception:  # noqa: BLE001 - dropped below
			pass
		db._conn = db._cursor = None


_LAST = threading.local()


def request_ended(response=None, request=None):
	"""After every request: rolls back and closes the connection when the request ends with an error."""
	if sys.exc_info()[1] is None:
		return
	db = getattr(frappe.local, "db", None)
	if db is None:
		return
	try:
		if getattr(db, "_disable_transaction_control", 0):
			db._disable_transaction_control = 0
		undo()
	finally:
		_closed(db)


def last_request_closed():
	"""Before every request: closes a connection the previous request left open."""
	db = getattr(frappe.local, "db", None)
	last, _LAST.db = getattr(_LAST, "db", None), db
	if last is None or last is db:
		return
	conn = getattr(last, "_conn", None)
	if conn is None or conn is getattr(db, "_conn", None):
		return
	_closed(last)
