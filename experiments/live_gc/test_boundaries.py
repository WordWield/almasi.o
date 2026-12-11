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

	# Preserve the previously failing suspended iterator without explicit roots.
	# The separate pre-integration revision records the original negative witness.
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

assert stale_id not in removed
assert stale_id not in o.services.Cache.entities
o.services.Cache.invalidate_all()
assert list(items) == [first]

# The suspended iterator still owns the previous native list of integer IDs.
# The retained row, not a materialized wrapper, protects the old identity.
assert next(iterator).id == stale_id
iterator.close()
roots = Collector.compact()
assert stale_id in Collector.collect(roots)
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

	# Force an acquisition after refcount admission but before alias removal.
	# A green result reproduces the race, not an atomicity guarantee.
	# ----------------------------------------------------------------------
	def test_native_eviction_atomicity_witness(self):
		self._run('''
import inspect
import sys
import threading

from types import SimpleNamespace

from almasi import o
from collector import Collector

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

node       = o.Dict({'value': 37})
identifier = node.id

del node

acquire  = threading.Event()
acquired = threading.Event()
retained = []

def read():
	assert acquire.wait(10)
	retained.append(o.services.Entity.get(identifier))
	acquired.set()

worker = threading.Thread(target=read)
worker.start()

method       = Collector.compact_conservatively
source, line = inspect.getsourcelines(method)
eviction     = line + next(
	index for index, text in enumerate(source)
	if text.strip() == 'del entities[identifier]'
)

def trace(frame, event, arg):
	if frame.f_code is method.__code__ and event == 'line' and frame.f_lineno == eviction:
		if frame.f_locals['identifier'] == identifier:
			acquire.set()
			assert acquired.wait(10)

	return trace

interval = sys.getswitchinterval()
sys.setswitchinterval(1000)
sys.settrace(trace)

try:
	roots = method()
finally:
	sys.settrace(None)
	sys.setswitchinterval(interval)
	acquire.set()
	worker.join(10)

assert not worker.is_alive()
assert len(retained) == 1
assert retained[0].id == identifier
assert identifier not in roots
assert identifier not in o.services.Cache.entities

replacement = o.services.Entity.get(identifier)
assert replacement.id == retained[0].id
assert replacement is not retained[0]
assert replacement['value'] == retained[0]['value'] == 37
''')

	# Preserve original native iterator snapshots without adding a pin to reads.
	# Cover both Dict iteration forms and class instance enumeration.
	# ----------------------------------------------------------------------
	def test_native_iterator_roots(self):
		self._run('''
import gc
import sys

from types import SimpleNamespace

from almasi import o
from collector import Collector

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

items = o.List([o.Dict({'first': 1}), o.Dict({'second': 2})])
table = o.Dict({'first': 11, 'second': 22})

o.V.items = items
o.V.table = table

iterator = iter(items)
first    = next(iterator)
list_id  = items[1].id

keys  = table.keys()
pairs = table.items()

assert next(keys) == 'first'
assert next(pairs) == ('first', 11)

data = o.services.Memory.get(f'{table.__proto__}.__items__')
dict_ids = {
	int.from_bytes(data[offset:offset + 8], 'little')
	for offset in (16, 24)
}

Node = o.T.extend('GcIteratorNode', value=int)
a    = Node(value=51)
b    = Node(value=52)
ids  = {a.id, b.id}

instances = iter(Node)
first_node = next(instances)
other_id   = next(iter(ids - {first_node.id}))

del a, b
del items[1]
del table['second']

unrelated    = o.List([])
unrelated_id = unrelated.id
incidental   = iter([unrelated_id])

del unrelated

roots = Collector.compact_conservatively()
pins  = Collector.get_snapshot_roots()

assert pins is not None
assert unrelated_id not in pins
assert unrelated_id not in roots

assert pins is not None
assert {list_id, other_id} | dict_ids <= pins
assert list_id not in roots
assert other_id not in roots
assert dict_ids.isdisjoint(roots)

removed = Collector.collect(roots | pins)

assert ({list_id, other_id} | dict_ids).isdisjoint(removed)
assert unrelated_id in removed
assert next(incidental) == unrelated_id
assert next(iterator)['second'] == 2
assert next(keys) == 'second'
assert next(pairs) == ('second', 22)
assert next(instances).id == other_id

iterator.close()
keys.close()
pairs.close()
instances.close()

o.services.Cache.invalidate_all()

roots = Collector.compact_conservatively()
pins  = Collector.get_snapshot_roots()

assert pins is not None
assert ({list_id, other_id} | dict_ids).isdisjoint(pins)

removed = Collector.collect(roots | pins)

assert {list_id, other_id} | dict_ids <= removed
assert list(items) == [first]
assert list(table.items()) == [('first', 11)]
assert first_node.value in (51, 52)
''')

	# Refuse to infer complete iterator roots from a frozen GC generation.
	# ----------------------------------------------------------------------
	def test_frozen_iterator_roots(self):
		self._run('''
import gc
import sys

from types import SimpleNamespace

from almasi import o
from collector import Collector

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

items    = o.List([1, 2])
iterator = iter(items)

assert next(iterator) == 1

gc.freeze()

try:
	assert gc.get_freeze_count() > 0
	assert Collector.get_snapshot_roots() is None
	assert next(iterator) == 2
finally:
	gc.unfreeze()

assert Collector.get_snapshot_roots() is not None
''')

	# Independently inspect committed LMDB keys while the original O is alive.
	# No O startup or cache lookup may participate in the verification.
	# ----------------------------------------------------------------------
	def test_independent_storage_reclamation(self):
		self._run('''
import json
import subprocess
import sys

from types import SimpleNamespace

from almasi import o
from collector import Collector

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

rooted = o.Dict({'rooted': 61})
live   = o.Dict({'live': 62})
unused = o.Dict({'unused': 63})
a      = o.List([])
b      = o.List([a])

a.append(b)
o.V.rooted = rooted

data = o.services.Memory.get(f'{unused.__proto__}.__items__')
lost = {
	unused.id,
	a.id,
	b.id,
	int.from_bytes(data[:8], 'little'),
	int.from_bytes(data[8:], 'little'),
}

retained = {rooted.id, live.id, o.V.id}
records  = {
	str(identifier): o.services.Id.get(identifier)
	for identifier in lost | retained
}

reader = (
	'import json, lmdb, sys\\n'
	'env = lmdb.open(sys.argv[1], readonly=True, create=False, lock=True)\\n'
	'records = json.loads(sys.argv[2])\\n'
	'result = {}\\n'
	'with env.begin() as tx:\\n'
	'    for identifier, proto in records.items():\\n'
	'        prefix = (proto + ".").encode()\\n'
	'        cursor = tx.cursor()\\n'
	'        zone = {}\\n'
	'        if cursor.set_range(prefix):\\n'
	'            for key, value in cursor:\\n'
	'                if not key.startswith(prefix):\\n'
	'                    break\\n'
	'                zone[key.decode()] = value.hex()\\n'
	'        identity = tx.get(("ids/" + identifier).encode())\\n'
	'        record = tx.get(proto.encode())\\n'
	'        result[identifier] = [identity.hex() if identity else None, record.hex() if record else None, zone]\\n'
	'env.close()\\n'
	'print(json.dumps(result))\\n'
)

def read_storage():
	result = subprocess.run(
		[sys.executable, '-c', reader, o.services.Memory.path, json.dumps(records)],
		capture_output=True, text=True, timeout=15,
	)
	assert result.returncode == 0, result.stdout + result.stderr
	return json.loads(result.stdout)

before = read_storage()

assert all(before[str(identifier)][0] is not None for identifier in lost | retained)
assert all(before[str(identifier)][1] is not None for identifier in lost | retained)
assert all(before[str(identifier)][2] for identifier in lost | retained)

del unused, a, b

roots = Collector.compact_conservatively()
pins  = Collector.get_snapshot_roots()

assert pins is not None

removed = Collector.collect(roots | pins)
after   = read_storage()

assert lost <= removed
assert retained.isdisjoint(removed)
assert all(after[str(identifier)] == [None, None, {}] for identifier in lost)
assert all(after[str(identifier)] == before[str(identifier)] for identifier in retained)
assert o.V.rooted is rooted
assert rooted['rooted'] == 61
assert live['live'] == 62
''')

	# Measure reclaimable records while preserving every live process cache.
	# The independent worker pauses voluntarily; no automatic barrier is implied.
	# ----------------------------------------------------------------------
	def test_strong_cache_reclamation(self):
		self._run('''
import json
import os
import subprocess
import sys
import time

from queue import Queue
from types import SimpleNamespace

from almasi import o
from collector import Collector


def get_roots():
	return {
		key for key, entity in o.services.Cache.entities.items()
		if type(key) is int and not isinstance(entity, type)
	}


def create_detached():
	before = get_roots()

	for index in range(32):
		o.Dict({'value': index})

	first  = o.List([])
	second = o.List([first])

	first.append(second)

	return get_roots() - before


def get_records(identifiers):
	with o.services.Memory.read() as memory:
		result = {
			identifier: memory.get(f'ids/{identifier}')
			for identifier in identifiers
		}

	return result


# The application waits at an explicit maintenance checkpoint while the
# worker invokes the existing rooted collector. This is not automatic GC.
# --------------------------------------------------------------
def collect_at_checkpoint(sample):
	o.services.Monitor.unsubscribe(collect_at_checkpoint)
	removed = Collector.collect(get_roots())
	results.put(removed)


directory = sys.argv[1]
results   = Queue()
manifest  = os.path.join(directory, 'worker.json')

type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'))

if len(sys.argv) == 3:
	o.V.worker_kept = o.List([71])
	kept = o.V.worker_kept.id
	lost = create_detached()
	held = o.List([])
	cross = held.id

	lost.add(cross)

	snapshot = o.services.Cache.entities.copy()

	with open(manifest + '.tmp', 'w', encoding='utf-8') as stream:
		json.dump({
			'roots': list(get_roots()),
			'lost': list(lost),
			'kept': kept,
			'cross': cross,
		}, stream)

	os.replace(manifest + '.tmp', manifest)

	assert sys.stdin.readline().strip() == 'verify'
	assert all(o.services.Cache.entities[key] is entity for key, entity in snapshot.items())
	assert o.services.Entity.get(cross) is held
	assert list(o.V.worker_kept) == [71]

	with o.services.Memory.read() as memory:
		assert all(memory.has(f'ids/{identifier}') for identifier in lost)
else:
	o.V.local_kept = o.List([61])
	local = create_detached()
	cache = o.services.Cache.entities

	assert len(local) >= 32

	worker = subprocess.Popen(
		[sys.executable, '-c', sys.orig_argv[2], directory, 'worker'],
		stdin  = subprocess.PIPE,
		stdout = subprocess.PIPE,
		stderr = subprocess.PIPE,
		text   = True,
	)

	try:
		deadline = time.monotonic() + 15

		while not os.path.isfile(manifest) and worker.poll() is None and time.monotonic() < deadline:
			time.sleep(0.01)

		assert os.path.isfile(manifest)

		with open(manifest, encoding='utf-8') as stream:
			report = json.load(stream)

		remote = set(report['lost'])
		cross  = o.services.Entity.get(report['cross'])
		kept   = report['kept']

		assert len(remote) > len(local)
		assert local.isdisjoint(remote)

		snapshot = cache.copy()
		local_roots = get_roots()

		# Both application threads are at explicit cooperative checkpoints.
		# No eviction, refcount inspection, or Python GC call is involved.
		# --------------------------------------------------------------
		removed = Collector.collect(local_roots | set(report['roots']))

		assert local.isdisjoint(removed)
		assert remote.isdisjoint(removed)
		assert kept not in removed
		assert all(cache[key] is entity for key, entity in snapshot.items())

		stdout, stderr = worker.communicate('verify\\n', timeout=15)

		assert worker.returncode == 0, stdout + stderr

		# The worker has exited, but this runtime and all its aliases survive.
		# --------------------------------------------------------------
		records = get_records(local | remote | {kept})
		o.services.Monitor.subscribe(collect_at_checkpoint, frequency=1000)
		try:
			removed = results.get(timeout=15)
		finally:
			o.services.Monitor.unsubscribe(collect_at_checkpoint)

		with o.services.Memory.read() as memory:
			retained_ids = {
				identifier
				for _, ids in memory.items('garbage/retained/')
				for identifier in ids
			}

		expected = remote - {cross.id} - retained_ids

		assert expected
		assert expected <= removed
		assert (remote & retained_ids).isdisjoint(removed)
		assert local.isdisjoint(removed)
		assert cross.id not in removed and kept not in removed

		with o.services.Memory.read() as memory:
			for identifier, proto in records.items():
				if identifier in expected:
					assert not memory.has(f'ids/{identifier}')
					assert not memory.has(proto)
					assert not list(memory.keys(proto + '.'))
				else:
					assert memory.has(f'ids/{identifier}')
					assert memory.has(proto)

		assert o.services.Cache.entities is cache
		assert all(cache[key] is entity for key, entity in snapshot.items())
		assert o.services.Entity.get(cross.id) is cross
		assert list(o.V.local_kept) == [61]

		print(f'Strong Cache: local={len(local)}, local reclaimed=0, remote={len(remote)}, remote reclaimed={len(expected)}')
	finally:
		if worker.poll() is None:
			worker.kill()
			worker.communicate(timeout=15)
''')

	# Show why a committed-write lock and unchanged Strong Cache cannot
	# authorize collection after another thread materializes a cold root.
	# ----------------------------------------------------------------------
	def test_monitor_cold_materialization_witness(self):
		self._run('''
import os
import subprocess
import sys

from queue import Queue
from threading import Event
from types import SimpleNamespace

from almasi import o
from collector import Collector


directory = sys.argv[1]
manifest  = os.path.join(directory, 'cold-root.txt')

type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'))

if len(sys.argv) == 3:
	Node = o.T.extend('GcColdRoot', value=int)
	node = Node(value=81)

	with open(manifest, 'w', encoding='utf-8') as stream:
		stream.write(str(node.id))
else:
	child = subprocess.run(
		[sys.executable, '-c', sys.orig_argv[2], directory, 'worker'],
		capture_output=True, text=True, timeout=15,
	)

	assert child.returncode == 0, child.stdout + child.stderr

	with open(manifest, encoding='utf-8') as stream:
		identifier = int(stream.read())

	proto = o.services.Id.get(identifier)
	cache = o.services.Cache.entities

	# Cold instance acquisition is the subject, not loading its runtime type.
	# --------------------------------------------------------------
	Node = o.services.Entity.get(proto.rsplit('.', 1)[0])

	assert isinstance(Node, o.TMeta)
	assert identifier not in cache
	assert o.services.Memory.has(proto)

	captured = Event()
	acquired = Event()
	results  = Queue()

	def collect_after_snapshot(sample):
		o.services.Monitor.unsubscribe(collect_after_snapshot)

		with o.services.Memory.write():
			roots = {
				key for key, entity in cache.items()
				if type(key) is int and not isinstance(entity, type)
			}

			assert identifier not in roots
			captured.set()
			assert acquired.wait(10)
			assert identifier in cache

			removed = Collector.collect(roots)

		results.put(removed)

	o.services.Monitor.subscribe(collect_after_snapshot)

	try:
		assert captured.wait(10)

		# An LMDB writer is already open on the Monitor thread.
		# A cold reader still materializes the existing native object.
		# --------------------------------------------------------------
		node = o.services.Entity.get(identifier)

		assert type(node) is Node
		assert cache[identifier] is node

		acquired.set()
		removed = results.get(timeout=15)
	finally:
		acquired.set()
		o.services.Monitor.unsubscribe(collect_after_snapshot)

	# This is a negative witness. The registry still contains a real
	# live wrapper although its committed instance record is gone.
	# --------------------------------------------------------------
	assert identifier in removed
	assert cache[identifier] is node
	assert not o.services.Memory.has(proto)
	assert not o.services.Memory.has(f'ids/{identifier}')
''')

	# Prove that draining a managed process set does not exclude another
	# native O participant, even when it has no Transport connection.
	# ----------------------------------------------------------------------
	def test_core_process_membership(self):
		self._run('''
import fcntl
import json
import os
import sys
import time

from types         import SimpleNamespace
from unittest.mock import patch

from almasi import a, o


# Publish a child's completed startup without using the O notification stream.
# ----------------------------------------------------------------------
def read_manifest(name):
	path     = os.path.join(directory, name + '.json')
	deadline = time.monotonic() + 10

	while not os.path.isfile(path) and time.monotonic() < deadline:
		time.sleep(0.01)

	with open(path, encoding='utf-8') as stream:
		result = json.load(stream)

	return result


# Probe the same exclusive membership condition used by first-opener GC.
# ----------------------------------------------------------------------
def has_exclusive_membership():
	with open(os.path.join(store, 'admission.lock'), 'a+b') as admission:
		fcntl.flock(admission, fcntl.LOCK_EX)

		with open(os.path.join(store, 'lifetime.lock'), 'a+b') as lifetime:
			try:
				fcntl.flock(lifetime, fcntl.LOCK_EX | fcntl.LOCK_NB)
			except BlockingIOError:
				result = False
			else:
				result = True

	return result


directory = sys.argv[1]
store     = os.path.join(directory, 'ontology')

if len(sys.argv) == 3:
	name = sys.argv[2]

	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start(path=store)

	node = o.List([name])

	if name == 'managed':
		o.V.gc_owner = o.List(['persistent'])

	path = os.path.join(directory, name + '.json')

	with open(path + '.tmp', 'w', encoding='utf-8') as stream:
		json.dump({'id': node.id, 'proto': node.__proto__}, stream)

	os.replace(path + '.tmp', path)

	# An independent process can retain a live wrapper without participating
	# in another application's Thread, Future or Transport lifecycle.
	# --------------------------------------------------------------
	sys.stdin.buffer.read()

	assert node[0] == name
	assert o.services.Entity.get(node.id) is node
	assert o.services.Memory.has(node.__proto__)
else:
	with patch.object(a.A, '__app__', a.Directory(a, directory, 'gc_lifecycle')):
		managed = a.Process('managed', [sys.executable, '-c', sys.orig_argv[2], directory, 'managed'])
		other   = a.Process('independent', [sys.executable, '-c', sys.orig_argv[2], directory, 'independent'])
		worker  = a.Thread(daemon=True)

		worker.start()
		managed.start()

		try:
			first = read_manifest('managed')

			other.start()

			try:
				second = read_manifest('independent')

				assert not has_exclusive_membership()

				managed.stdin.close()
				completed = worker.run(managed.wait, timeout=10)

				assert completed.get_result(timeout=12) == 0
				assert completed.is_done()
				assert managed.state.load()['status'] == 'exited'

				# The entire known execution and process set has finished.
				# The other O process is still a lifetime member, despite
				# not opening a Transport connection.
				# ------------------------------------------------------
				assert other.state.load()['status'] == 'running'
				assert not has_exclusive_membership()

				other.stdin.close()
				assert worker.run(other.wait, timeout=10).get_result(timeout=12) == 0
				assert has_exclusive_membership()
			finally:
				if other.state.load()['status'] == 'running':
					other.stop()
					other.wait(timeout=10)
		finally:
			if managed.state.load()['status'] == 'running':
				managed.stop()
				managed.wait(timeout=10)

			worker.stop()

	# Reuse the actual first-opener sweep only after all lifetime members
	# have exited. Neither management status nor a Future is its oracle.
	# --------------------------------------------------------------
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start(path=store)

	assert list(o.V.gc_owner) == ['persistent']

	with o.services.Memory.read() as memory:
		for report in (first, second):
			assert not memory.has(report['proto'])
			assert not memory.has(f"ids/{report['id']}")

	print('Core process membership: unknown peer excludes collection; first-opener sweep preserves persistent root')
''')
