"""What a preview fills again after the user's edits."""

from collections import defaultdict


class Edits:
	"""The fields a preview's `changed` names: the document's own, and a row's as `table.row.field`."""

	def __init__(self, changed=None):
		self.fields = set()
		self.rows = defaultdict(set)
		for entry in changed or ():
			table, _, rest = entry.partition(".")
			name, _, field = rest.rpartition(".")
			if name:
				self.rows[table, name].add(field)
			else:
				self.fields.add(entry)

	def of(self, row):
		"""The edited fields of a row."""
		return self.rows.get((row.parentfield, row.name), set())


def followers(edited, follows):
	"""The fields that follow the edited ones by `follows`, except those the user also edited."""
	return {follower for field in edited for follower in follows.get(field, ())} - edited


def clear_followers(doc, edited, follows):
	"""Clear the fields of `doc` that follow the edited ones, so that the server fills them again."""
	for fieldname in followers(edited, follows):
		doc.set(fieldname, None)


def clear_row_followers(doc, edits, table, follows):
	"""Clear what follows each row's edits in the table."""
	for row in doc.get(table):
		clear_followers(row, edits.of(row), follows)
