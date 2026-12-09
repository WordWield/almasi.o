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

	# Preserve canonical wrappers when native cycle finalizers resurrect them
	# or resolve their numeric identity while Cache still owns both aliases.
	# ----------------------------------------------------------------------
	def test_conservative_finalizer_reentry(self):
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
created     = []

class Holder:
	def __init__(self, node):
		self.node  = node
		self.cycle = self

	def __del__(self):
		resurrected.append(self.node)
		resolved.append(o.services.Entity.get(self.node.id))
		created.append(o.Dict({'from_finalizer': 23}))

class ById:
	def __init__(self, identifier):
		self.identifier = identifier
		self.cycle      = self

	def __del__(self):
		resolved.append(o.services.Entity.get(self.identifier))

holder       = Holder(o.Dict({'value': 17}))
identifier   = holder.node.id
native_id    = id(holder.node)

other        = o.Dict({'value': 19})
other_id     = other.id
other_native = id(other)
by_id        = ById(other_id)

del holder, other, by_id

roots = Collector.compact_conservatively()

assert len(resurrected) == 1
assert len(resolved) == 2
assert len(created) == 1
assert not gc.isenabled()

original = resurrected[0]
assert id(original) == native_id
assert any(node is original for node in resolved)
assert o.services.Entity.get(identifier) is original
assert o.services.Entity.get(original.__proto__) is original
assert id(o.services.Entity.get(other_id)) == other_native
assert identifier in roots and other_id in roots
assert created[0].id in roots

removed = Collector.collect(roots)

assert identifier not in removed and other_id not in removed
assert original['value'] == 17
assert created[0]['from_finalizer'] == 23
''')

	# Reclaim cache-exclusive wrappers and persistent cycles; retain ambiguous
	# Python cycles, weakly observed instances and objects with finalizers.
	# ----------------------------------------------------------------------
	def test_conservative_reclamation(self):
		self._run('''
import gc
import sys
import weakref

from types import SimpleNamespace

from almasi import o
from collector import Collector

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

cache = o.services.Cache.entities

live   = o.Dict({'live': 7})
unused = o.Dict({'unused': 5})

unused_id    = unused.id
unused_proto = unused.__proto__

watched        = o.Dict({'observed': 9})
watched_id     = watched.id
watched_native = id(watched)
observer       = weakref.ref(watched)

first  = o.List([])
second = o.List([first])
first.append(second)

persistent_cycle = {first.id, second.id}

Node  = o.T.extend('GcConservativeNode', child=o.F(o.T, default=None))
left  = Node()
right = Node()

left.child  = right
right.child = left

python_cycle = {left.id, right.id}

finalized = []

def finalize(self):
	finalized.append(self.id)

Finalizable = o.T.extend('GcFinalizable')
Finalizable.__del__ = finalize

finalizable    = Finalizable()
finalizable_id = finalizable.id

del unused, watched, first, second, left, right, finalizable

roots = Collector.compact_conservatively()

assert gc.isenabled()
assert o.services.Cache.entities is cache
assert o.services.Entity.get(live.id) is live
assert cache[live.__proto__] is live
assert unused_id not in roots
assert unused_id not in cache and unused_proto not in cache
assert persistent_cycle.isdisjoint(roots)
assert python_cycle <= roots
assert watched_id in roots
assert observer() is o.services.Entity.get(watched_id)
assert id(observer()) == watched_native
assert finalizable_id in roots and not finalized

removed = Collector.collect(roots)

assert unused_id in removed
assert persistent_cycle <= removed
assert python_cycle.isdisjoint(removed)
assert watched_id not in removed and finalizable_id not in removed
assert live['live'] == 7

# Existing invalidation can remove cached Python field edges without
# releasing the canonical aliases. It is not part of the compactor.
o.services.Cache.invalidate_all()

roots   = Collector.compact_conservatively()
removed = Collector.collect(roots)

assert python_cycle <= removed
assert watched_id not in removed and finalizable_id not in removed
assert not finalized
assert o.services.Entity.get(live.id) is live
''')

	# Exercise nested deallocation callbacks without resurrecting an old
	# wrapper: an outgoing object has no strong route back to its owner.
	# ----------------------------------------------------------------------
	def test_conservative_deallocation_reentry(self):
		self._run('''
import sys

from types import SimpleNamespace

from almasi import o
from collector import Collector

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

resolved = []

class Outgoing:
	def __init__(self, identifier):
		self.identifier = identifier

	def __del__(self):
		resolved.append(o.services.Entity.get(self.identifier))

node       = o.Dict({'value': 31})
identifier = node.id
proto      = node.__proto__

object.__setattr__(node, '_experiment_outgoing', Outgoing(identifier))

del node

roots = Collector.compact_conservatively()

assert len(resolved) == 1
assert resolved[0].id == identifier
assert o.services.Entity.get(identifier) is resolved[0]
assert o.services.Cache.entities[proto] is resolved[0]
assert identifier in roots

removed = Collector.collect(roots)

assert identifier not in removed
assert resolved[0]['value'] == 31
''')
