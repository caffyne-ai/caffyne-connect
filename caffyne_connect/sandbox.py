"""The room one answer has, in characters."""

import json

SAID = 45_000


def within(items, room=SAID):
	"""The items, in order, while their JSON fits in room; and the room left."""
	out = []
	for x in items:
		size = len(json.dumps(x, default=str)) + 2
		if size > room:
			break
		out.append(x)
		room -= size
	return out, room
