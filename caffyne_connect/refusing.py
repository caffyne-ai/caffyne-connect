"""The connector's own refusals: a kind and its facts, worded by Caffyne. Each kind keeps the class Frappe would
raise for it (a missing value is a validation error, a right not held a permission error), so a refusal's cause
stays what it was."""

import frappe
from frappe.model.workflow import WorkflowPermissionError


class Unsaid(frappe.ValidationError):
	"""A command lacks what it needs. facts: {needs, do?, one_of?, most?}."""


class Misshapen(frappe.ValidationError):
	"""A value given in a shape it cannot take. facts: {what, ...what it was and what it takes}."""


class Unknown(frappe.ValidationError):
	"""Something named that is not there to act on. facts: {what, name, on?, among?, ...}."""


class Gone(frappe.DoesNotExistError):
	"""Something asked for by its name that this person has none of. facts: {what, name}."""


class NotAllowed(frappe.PermissionError):
	"""A right the person does not hold. facts: {right, doctype, name?}."""


class RecordStands(frappe.ValidationError):
	"""A record whose state allows no such change. facts: {doctype, name, state, ...}."""


class ChangedSince(frappe.TimestampMismatchError):
	"""A record changed by someone else since it was shown. facts: {doctype, name, fields}."""


class RoutineBound(frappe.PermissionError):
	"""What a routine, or a call from Caffyne's server, may not do here. facts: {what}."""


class TryBound(frappe.ValidationError):
	"""What a routine's Try may not do, or not now. facts: {what}."""


class MadeFrom(frappe.ValidationError):
	"""A record asked to be made from others in a way its form does not. facts: {what, ...}."""


class PartEdit(frappe.ValidationError):
	"""A change to part of a structured value that does not find its part. facts: {what, label, ...}."""


class Unsettled(frappe.ValidationError):
	"""Work the site did not finish as asked. facts: {what, ...}."""


class AtOnce(frappe.ValidationError):
	"""Work the site saves at once, on its own, asked together with other changes. facts: {what}."""


class Busy(frappe.TooManyRequestsError):
	"""The same write, under way on the site right now. facts: {}."""


class NoMailAccount(frappe.OutgoingEmailError):
	"""No email account on the site sends this mail. facts: {}."""


class WorkflowStep(WorkflowPermissionError):
	"""A change of a record under a workflow that only the workflow's own step makes. facts: {what, doctype, name?,
	workflow, steps, others?, ...}."""


class SignInRefused(frappe.AuthenticationError):
	"""Caffyne's sign-in for a person that the site no longer takes. facts: {what, why?}."""


class KeptOut(frappe.ValidationError):
	"""A place, folder or file of the site's code that is not read here. facts: {what, outside?}."""


def refuse(kind, **facts):
	"""Refuses with a refusal of this kind; its facts go with the answer (`refusal`) for Caffyne to word. Its one
	argument is the kind's name, as Frappe's own handlers read an error's first argument."""
	err = kind(kind.__name__)
	err.facts = facts
	frappe.response["refusal"] = {"kind": kind.__name__, "facts": facts}
	raise err
