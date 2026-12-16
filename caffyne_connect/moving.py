"""The site closed to changes for the last minutes of its move to a permanent home: Frappe's own read-only mode, with
its own banner, until Caffyne opens it again or the time runs out. Everything can still be read."""

import time

import frappe

from caffyne_connect import api, timed

KEY = "caffyne_closed_until"
MOST_MINUTES = 60


def close(minutes):
	"""Closed to changes for at most `minutes` (60 at most), asked by Caffyne's server."""
	api.from_platform()
	seconds = 60 * max(1, min(int(minutes or MOST_MINUTES), MOST_MINUTES))
	until = time.time() + seconds
	timed.keep(KEY, until, seconds)
	return {"closed_until": int(until)}


def reopen():
	"""Open to changes again, asked by Caffyne's server."""
	api.from_platform()
	frappe.cache().delete_value(KEY)
	return {"closed_until": None}


def held():
	"""Before every request: while closed, the request reads only, as in Frappe's maintenance mode."""
	until = frappe.cache().get_value(KEY)
	if until and float(until) > time.time():
		frappe.flags.read_only = True
		frappe.db.begin(read_only=True)
