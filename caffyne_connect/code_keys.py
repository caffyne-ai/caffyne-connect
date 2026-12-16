"""The keys this site trusts on Caffyne's code."""

import frappe

# The key in use, then the spare.
RELEASE = ("0LEG6f3LkOl3HrdR3heFO_DY5Elf-IVGYoC6GS3I774", "LI7onw3TI_lKsLzgkLHrvXFSPzHTSNInBBcG7N5eDpg")


def trusted():
	"""Our keys, and any the site adds."""
	added = frappe.conf.get("caffyne_code_keys") or []
	if isinstance(added, str):
		added = added.split(",")
	return [*RELEASE, *(str(k).strip() for k in added if str(k).strip() and str(k).strip() not in RELEASE)]


def given():
	"""What a page needs to check the code."""
	from caffyne_connect.assets import versioned

	return {"keys": trusted(), "check": versioned("js/code-check.js")}
