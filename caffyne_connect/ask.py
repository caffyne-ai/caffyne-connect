"""One list query as the site's list view runs it, on the primary database and within a time limit."""

import json

import frappe


MOST_ROWS = 20001
SECONDS = 10


def listed(step):
	"""One list query as the person's list view runs it: {keys, values, cut?}; cut when the page was full."""
	form = {
		"doctype": step["doctype"],
		"fields": json.dumps(step.get("fields") or ["name"]),
		"filters": json.dumps(step.get("filters") or []),
		"start": max(0, int(step.get("start") or 0)),
		"page_length": max(1, min(int(step.get("limit") or 500), MOST_ROWS)),
	}
	if step.get("or_filters"):
		form["or_filters"] = json.dumps(step["or_filters"])
	for key in ("group_by", "order_by", "parent_doctype"):
		if step.get(key):
			form[key] = str(step[key])
	if step.get("distinct"):
		form["distinct"] = 1
	kept_form = frappe.local.form_dict
	frappe.local.form_dict = frappe._dict(form)
	try:
		from frappe.desk import reportview

		got = reportview.get()
	finally:
		frappe.local.form_dict = kept_form
	keys, values = (got.get("keys") or [], got.get("values") or []) if isinstance(got, dict) else ([], [])
	# A full page may mean rows were left out.
	return {"keys": keys, "values": values, **({"cut": True} if len(values) >= form["page_length"] else {})}


class primary:
	"""Sends reads to the primary database."""

	def __enter__(self):
		conf = frappe.local.conf
		self.had = conf.get("read_from_replica") if conf is not None else None
		if self.had:
			conf.read_from_replica = False

	def __exit__(self, *exc):
		if self.had:
			frappe.local.conf.read_from_replica = self.had
		return False


class _time_limit:
	"""Stops a query that runs too long; a tighter limit already set is kept."""

	def __enter__(self):
		# One statement keeps the limit it found and sets the tighter one.
		self.set = False
		if frappe.db.db_type != "mariadb":
			return
		try:
			frappe.db.sql(
				"SET @caffyne_statement_time = @@session.max_statement_time, SESSION max_statement_time = "
				"IF(@@session.max_statement_time > 0, LEAST(@@session.max_statement_time, %(s)s), %(s)s)",
				{"s": SECONDS},
			)
			self.set = True
		except Exception:
			pass

	def __exit__(self, *exc):
		if self.set:
			try:
				frappe.db.sql("SET SESSION max_statement_time = @caffyne_statement_time")
			except Exception:
				pass
		return False
