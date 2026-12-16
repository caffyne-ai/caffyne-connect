"""Information added to the desk's boot info for Caffyne's workspace code to read."""


def add(bootinfo):
	"""Adds Caffyne's skills, tools and panel settings to the desk's boot info."""
	try:
		from caffyne_connect.source import skills

		bootinfo["caffyne_skills"] = skills()
	except Exception:  # noqa: BLE001 - must not prevent the desk from loading
		bootinfo["caffyne_skills"] = []
	try:
		from caffyne_connect import access, tools

		bootinfo["caffyne_tools"] = tools.offered()
		bootinfo["caffyne_access"] = access.mine()
	except Exception:  # noqa: BLE001 - must not prevent the desk from loading
		bootinfo["caffyne_tools"], bootinfo["caffyne_access"] = [], {}
	try:
		from caffyne_connect.rights import rule_kinds

		bootinfo["caffyne_rule_kinds"] = rule_kinds()
	except Exception:  # noqa: BLE001 - must not prevent the desk from loading
		bootinfo["caffyne_rule_kinds"] = []
	try:
		from caffyne_connect.desk import boot

		boot(bootinfo)
	except Exception:  # noqa: BLE001 - must not prevent the desk from loading
		import frappe

		frappe.log_error(title="Caffyne: the desk panel could not be prepared")
