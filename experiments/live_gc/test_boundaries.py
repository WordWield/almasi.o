# ==============================================================================
# TEST BOUNDARIES
# ==============================================================================
# PURPOSE:
# Expose native behaviors that a production live GC barrier must preserve.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Independent native counterexamples and tree reachability acceptance.
# Delegates: Compaction and persistent collection to the experimental collector.
# ==============================================================================

import os
import subprocess
import sys
import tempfile
import unittest


class TestBoundaries(unittest.TestCase):

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Run each scenario in a fresh native O runtime.
	# ----------------------------------------------------------------------
	def _run(self, source):
		with tempfile.TemporaryDirectory(prefix='o_gc_boundary_') as directory:
			result = subprocess.run(
				[sys.executable, '-c', source, directory],
				cwd            = os.path.dirname(os.path.realpath(__file__)),
				capture_output = True,
				text           = True,
				timeout        = 30,
			)
			self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Reproduce a missing cached ID held by a suspended native list iterator.
	# This is a negative witness, not acceptance of automatic collection.
	# ----------------------------------------------------------------------
	def test_suspended_iterator_witness(self):
		self._run('''
import sys

from types import SimpleNamespace

from almasi import o
from collector import Collector

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

items = o.List([o.Dict({'first': 1}), o.Dict({'second': 2})])
o.V.items = items

iterator = iter(items)
first    = next(iterator)
stale_id = items[1].id

del items[1]

roots   = Collector.compact()
removed = Collector.collect(roots)

assert stale_id in removed
o.services.Cache.invalidate_all()
assert list(items) == [first]

# The suspended iterator still owns the previous native list of integer IDs.
# It is not a materialized O wrapper, and refreshing Cache cannot update it.
assert next(iterator) is o.Undefined
''')

	# Reproduce identity duplication when a native finalizer reenters O.
	# This is a negative witness against unguarded cache evacuation.
	# ----------------------------------------------------------------------
	def test_finalizer_reentry_witness(self):
		self._run('''
import gc
import sys

from types import SimpleNamespace

from almasi import o
from collector import Collector

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()
gc.disable()

resurrected = []
resolved    = []

class Holder:
	def __init__(self, node):
		self.node  = node
		self.cycle = self

	def __del__(self):
		resurrected.append(self.node)
		resolved.append(o.services.Entity.get(self.node.id))

holder     = Holder(o.Dict({'value': 17}))
identifier = holder.node.id

del holder

roots = Collector.compact()

assert len(resurrected) == len(resolved) == 1
assert resurrected[0].id == resolved[0].id == identifier
assert resurrected[0] is not resolved[0]
assert identifier in roots
''')

	# Preserve the existing parent API when only a detached child remains live.
	# ----------------------------------------------------------------------
	def test_tree_live_parent(self):
		self._run('''
import sys

from types import SimpleNamespace

from almasi import o
from collector import Collector

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start(tree_mode=True)

child     = o.Dict({'value': 7})
parent    = o.List([child])
parent_id = parent.id

del parent

roots   = Collector.compact()
removed = Collector.collect(roots)

assert parent_id not in removed
assert child.parent.id == parent_id
assert child.parent[0] is child
assert child['value'] == 7
''')
