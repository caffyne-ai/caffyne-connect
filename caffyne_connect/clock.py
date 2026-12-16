"""One "today" for each routine run: the site's date utilities, bound to the run's scheduled moment."""

import types
from contextlib import contextmanager

import frappe
from caffyne_connect.refusing import Misshapen, refuse


_READS_THE_MOMENT = """
def now_datetime():
	moment = _caffyne_moment()
	return moment if moment is not None else _caffyne_site_now()
"""


def _moment_of_this_request():
	try:
		return frappe.local.flags.get("caffyne_moment")
	except (AttributeError, RuntimeError):
		return None


def _clock_reads_the_moment():
	"""Makes the site's clock read the current request's moment when one is set."""
	from frappe.utils import data

	site = data.now_datetime
	if getattr(site, "_caffyne", False):
		return
	data.__dict__["_caffyne_site_now"] = types.FunctionType(site.__code__, site.__globals__, site.__name__, site.__defaults__, site.__closure__)
	data.__dict__["_caffyne_moment"] = _moment_of_this_request
	made = {}
	exec(compile(_READS_THE_MOMENT, data.__file__, "exec"), data.__dict__, made)  # noqa: S102
	site.__code__ = made["now_datetime"].__code__
	site._caffyne = True


@contextmanager
def moment(now):
	"""Within this block, the current request treats `now` as the current moment. Restored on exit."""
	if not now:
		yield
		return
	from frappe.utils import data

	at = data.get_datetime(str(now))
	if at is None:
		refuse(Misshapen, what="moment", given=str(now))
	_clock_reads_the_moment()
	had = frappe.local.flags.get("caffyne_moment")
	frappe.local.flags.caffyne_moment = at.replace(tzinfo=None)
	try:
		yield
	finally:
		if had is None:
			frappe.local.flags.pop("caffyne_moment", None)
		else:
			frappe.local.flags.caffyne_moment = had
