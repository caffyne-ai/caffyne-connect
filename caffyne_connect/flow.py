"""While Caffyne acts, a document under an active workflow changes state only by a workflow transition, as on its form."""

import frappe

from caffyne_connect.refusing import WorkflowStep, refuse

BUTTON = {"submit": "Submit", "cancel": "Cancel", "discard": "Discard"}


def _workflow(doctype):
	from frappe.model.workflow import get_workflow_name

	try:
		return get_workflow_name(doctype) or ""
	except Exception:  # noqa: BLE001 - a DocType the site cannot resolve has no workflow
		return ""


def offered(doc, action):
	"""Whether the form offers this action (submit, cancel, discard) as far as its workflow decides."""
	if action not in BUTTON or not _workflow(doc.doctype):
		return True
	if action == "cancel":
		from frappe.model.workflow import can_cancel_document

		return bool(can_cancel_document(doc.doctype))
	return False


def _open(doc):
	"""The steps the document's state opens to the person, and those only others take, each with the role it needs."""
	from frappe.model.workflow import get_transitions

	from caffyne_connect.routine import in_its_workflow

	try:
		stored = doc if doc.is_new() or not doc.name else frappe.get_doc(doc.doctype, doc.name)
		steps = list(dict.fromkeys(t.get("action") for t in get_transitions(stored) if t.get("action")))
	except Exception:  # noqa: BLE001 - treated as none open
		stored, steps = doc, []
	try:
		held = (in_its_workflow(stored) or {}) if not steps else {}
	except Exception:  # noqa: BLE001 - nothing more is said
		held = {}
	others = [{"step": s["step"], "role": s["by_someone_with_role"]} for s in held.get("steps_only_others_take") or []]
	return {"steps": steps, **({"others": others} if others else {})}


def refuse_a_step_not_theirs(doc, step):
	"""Refuses a workflow step the document's state does not open to the user, naming the steps that are."""
	from frappe.model.workflow import get_transitions

	try:
		open_to_them = {t.get("action") for t in get_transitions(doc)}
	except Exception:  # noqa: BLE001 - none open
		open_to_them = set()
	if step not in open_to_them:
		state = doc.get(frappe.get_cached_value("Workflow", _workflow(doc.doctype), "workflow_state_field") or "workflow_state") or ""
		refuse(WorkflowStep, what="not_open", doctype=doc.doctype, name=str(doc.name), workflow=_workflow(doc.doctype), state=state, step=step, **_open(doc))


def _label(doc, flow):
	field = frappe.get_cached_value("Workflow", flow, "workflow_state_field") or "workflow_state"
	return getattr(doc.meta.get_field(field), "label", None) or "Workflow State"


def _first(flow):
	states = frappe.get_cached_doc("Workflow", flow).states
	return states[0].state if states else ""


def refuse_unless_offered(doc, action):
	if not offered(doc, action):
		refuse(WorkflowStep, what="button", doctype=doc.doctype, name=str(doc.name), workflow=_workflow(doc.doctype), button=BUTTON[action], **_open(doc))


def acting():
	"""Whether the current request comes from Caffyne."""
	return bool(getattr(frappe.local, "flags", None) and frappe.local.flags.caffyne_acting)


def _judged(doc, action):
	"""Checks one save made while Caffyne acts."""
	flow = _workflow(doc.doctype)
	if not flow:
		return
	field = frappe.get_cached_value("Workflow", flow, "workflow_state_field") or "workflow_state"
	now = doc.get(field)
	before = doc._doc_before_save.get(field) if getattr(doc, "_doc_before_save", None) else None
	if (doc.doctype, str(doc.name), before, now) in (frappe.local.flags.caffyne_steps or set()):
		return
	if action in BUTTON:
		refuse_unless_offered(doc, action)
	elif before is None and doc.flags.in_insert and now and now != _first(flow):
		first = _first(flow)
		roles = set(frappe.get_roles())
		steps = list(dict.fromkeys(t.action for t in frappe.get_cached_doc("Workflow", flow).transitions if t.state == first and t.allowed in roles and t.action))
		refuse(WorkflowStep, what="made", doctype=doc.doctype, workflow=flow, first=first, label=_label(doc, flow), asked=now, steps=steps)
	elif action in ("save", "update_after_submit") and before is not None and now != before:
		refuse(WorkflowStep, what="state", doctype=doc.doctype, name=str(doc.name), workflow=flow, label=_label(doc, flow), **_open(doc))


def install():
	"""Once per process: installs the checks on saves, discards and transitions."""
	from frappe.model import workflow
	from frappe.model.document import Document

	if getattr(Document.run_before_save_methods, "_caffyne_flow", False):
		return

	def counted(original):
		def run(self, *a, **k):
			flags = frappe.local.flags
			saving = flags.caffyne_saving_docs or set()
			if id(self) in saving:
				return original(self, *a, **k)
			flags.caffyne_saving_docs = saving | {id(self)}
			flags.caffyne_saving = (flags.caffyne_saving or 0) + 1
			try:
				return original(self, *a, **k)
			finally:
				flags.caffyne_saving -= 1
				flags.caffyne_saving_docs = (flags.caffyne_saving_docs or set()) - {id(self)}

		return run

	before_save, latest, approval = Document.run_before_save_methods, Document.check_if_latest, workflow.has_approval_access

	def run_before_save_methods(self, *a, **k):
		if acting() and (frappe.local.flags.caffyne_saving or 0) == 1:
			_judged(self, getattr(self, "_action", "") or "")
		return before_save(self, *a, **k)

	def check_if_latest(self, *a, **k):
		if getattr(self, "_action", None) == "discard" and acting() and not (frappe.local.flags.caffyne_saving or 0):
			_judged(self, "discard")
		return latest(self, *a, **k)

	def has_approval_access(user, doc, transition, *a, **k):
		ok = approval(user, doc, transition, *a, **k)
		if ok:
			steps = frappe.local.flags.caffyne_steps or set()
			steps.add((doc.doctype, str(doc.name), transition.get("state"), transition.get("next_state")))
			frappe.local.flags.caffyne_steps = steps
		return ok

	run_before_save_methods._caffyne_flow = True
	Document.insert, Document._save = counted(Document.insert), counted(Document._save)
	Document.run_before_save_methods, Document.check_if_latest = run_before_save_methods, check_if_latest
	workflow.has_approval_access = has_approval_access
