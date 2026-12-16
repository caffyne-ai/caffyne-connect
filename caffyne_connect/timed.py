"""What the connector keeps in the site's cache for a time."""

import frappe

# What is read off the site's code and definitions is kept under READ, apart from what must last (a sign-in under way, a
# job's state, a move's close: keys beginning "caffyne", hooks.persistent_cache_keys), so a full clear of the site's
# cache drops it with the site's own: a migrate, an app installed or removed, Clear Cache.
READ = "connector-read|"


def keep(key, value, seconds, user=None):
	"""Keeps value under key for seconds; a read later in the same request answers it."""
	cache = frappe.cache()
	cache.set_value(key, value, user=user, expires_in_sec=seconds)
	frappe.local.cache[cache.make_key(key, user)] = value
