"""Caffyne Activity: every call Caffyne made to this site, newest first, with whether the record is whole (chain.check).
For System Managers."""

import frappe
from frappe import _

from caffyne_connect import chain

DOCTYPE = "Caffyne Call"
MOST = 1000


def _columns():
	from frappe.model import no_value_fields

	meta = frappe.get_meta(DOCTYPE)
	shown = [f for f in meta.fields if f.fieldtype not in no_value_fields and f.fieldname not in chain.OWN]
	return [{"fieldname": "creation", "label": _("When"), "fieldtype": "Datetime", "width": 170}] + [
		{"fieldname": f.fieldname, "label": _(f.label), "fieldtype": "Data" if f.fieldtype == "Select" else f.fieldtype, "width": 220 if f.fieldname in ("method", "reason") else 140}
		for f in shown
	] + [{"fieldname": "seq", "label": _("Number"), "fieldtype": "Int", "width": 90}]


def _filters(given):
	out = []
	if given.get("from_date"):
		out.append(["creation", ">=", given["from_date"]])
	if given.get("to_date"):
		out.append(["creation", "<", frappe.utils.add_days(given["to_date"], 1)])
	for field in ("outcome", "acted_as", "on_behalf"):
		if given.get(field):
			out.append([field, "=", given[field]])
	return out


def _said(state):
	"""The record's state, in plain words."""
	if state["whole"]:
		if not state["rows"]:
			return _("No call has been sealed yet.")
		return _("The record is whole: {0} calls, numbers {1} to {2}, each as it was written.").format(
			frappe.format(state["rows"], "Int"), state["first"], state["last"]["seq"])
	parts = []
	for b in state["broken"]:
		if b["why"] == "removed":
			parts.append(_("calls {0} to {1} were removed").format(b["seq"], b["to"]) if b["to"] > b["seq"] else _("call {0} was removed").format(b["seq"]))
		elif b["why"] == "changed":
			parts.append(_("call {0} ({1}) was changed after it was written").format(b["seq"], b["name"]))
		else:
			parts.append(_("call {0} ({1}) does not follow the call before it").format(b["seq"], b["name"]))
	if state["broken_count"] > len(state["broken"]):
		parts.append(_("and {0} more").format(state["broken_count"] - len(state["broken"])))
	if state["unsealed"]:
		parts.append(_("{0} calls were never sealed").format(state["unsealed"]))
	return _("The record is not as it was written: {0}.").format("; ".join(parts))


def execute(filters=None):
	frappe.only_for("System Manager")
	filters = frappe._dict(filters or {})
	columns = _columns()
	fields = [c["fieldname"] for c in columns]
	data = frappe.get_all(DOCTYPE, fields=fields, filters=_filters(filters), order_by="creation desc, seq desc", limit=MOST)
	state = chain.check()
	message = f'<p style="margin:0">{frappe.utils.escape_html(_said(state))}</p>'
	return columns, data, message
