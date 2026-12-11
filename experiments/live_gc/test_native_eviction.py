# ==============================================================================
# TEST NATIVE EVICTION
# ==============================================================================
# PURPOSE:
# Verify that a single GIL-held operation can release O's cache-only wrappers
# without a reference-acquisition race or new work in ordinary O operations.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Isolated native compilation and correctness checks.
# Delegates: Cache ownership to O and atomic release to the experimental C API.
# ==============================================================================

import os
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest


class TestNativeEviction(unittest.TestCase):

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Compile the experimental primitive once for each isolated scenario.
	# ----------------------------------------------------------------------
	def _run(self, source):
		with tempfile.TemporaryDirectory(prefix='o_native_eviction_') as directory:
			compiler = shlex.split(sysconfig.get_config_var('LDSHARED'))
			include  = sysconfig.get_path('include')
			suffix   = sysconfig.get_config_var('EXT_SUFFIX')
			module   = os.path.join(directory, 'native_eviction' + suffix)
			code     = os.path.realpath(os.path.join(os.path.dirname(__file__), '../../root/services/native_eviction.c'))

			build = subprocess.run(
				compiler + ['-I' + include, code, '-o', module],
				capture_output = True,
				text           = True,
				timeout        = 60,
			)

			self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
			for name in ('cache_counts.py', 'birth_batch.py'):
				shutil.copyfile(os.path.join(os.path.dirname(os.path.realpath(__file__)), name), os.path.join(directory, name))

			result = subprocess.run(
				[sys.executable, '-c', source, directory],
				cwd            = directory,
				capture_output = True,
				text           = True,
				timeout        = 90,
			)

			self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
			print(result.stdout)

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Verify cache release, persistent survival and canonical identity in native O.
	# ----------------------------------------------------------------------
	def test_atomic_cache_eviction(self):
		source = '''
import gc
import sys
import weakref

from threading import Event, Thread
from types import SimpleNamespace

from almasi import a, o
from cache_counts import CacheCounts


# Acquire the existing canonical wrapper and hold it across eviction.
# ----------------------------------------------------------------------
def read_live():
	node = o.services.Entity.get(identifier)
	acquired.set()

	assert release.wait(10)

	observed.append(cache[identifier] is node and cache[proto] is node)


class Holder:

	def __init__(self, node):
		self.node  = node
		self.cycle = self

	def __del__(self):
		resurrected.append(self.node)
		resolved.append(o.services.Entity.get(self.node.id))


type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

cache = o.services.Cache.entities

def evict(cache, identifier, proto):
	with CacheCounts() as counts:
		return counts.release(identifier) == [identifier]

node = o.List([81])

identifier = node.id
proto      = node.__proto__

assert cache[identifier] is cache[proto] is node
assert not evict(cache, identifier, proto)

del node

assert evict(cache, identifier, proto)
assert identifier not in cache and proto not in cache
assert o.services.Memory.has(proto)
assert o.services.Id.has(identifier)

node = o.services.Entity.get(identifier)

assert node[0] == 81
assert cache[identifier] is cache[proto] is node

observer = weakref.ref(node)
del node

assert not evict(cache, identifier, proto)
assert observer() is cache[identifier]

del observer

assert evict(cache, identifier, proto)

# A live acquisition through ordinary O lookup must defeat eviction.
# --------------------------------------------------------------
for index in range(100):
	node       = o.List([index])
	identifier = node.id
	proto      = node.__proto__

	del node

	acquired = Event()
	release  = Event()
	observed = []
	thread   = Thread(target=read_live)

	thread.start()

	try:
		assert acquired.wait(10)
		assert not evict(cache, identifier, proto)
	finally:
		release.set()
		thread.join(10)

	assert not thread.is_alive()
	assert observed == [True]
	assert evict(cache, identifier, proto)
	assert o.services.Memory.has(proto)

# Native cycle finalizers must resolve the still-live O wrapper by identity.
# --------------------------------------------------------------
gc.disable()

try:
	resurrected = []
	resolved    = []
	holder      = Holder(o.Dict({'value': 17}))
	identifier  = holder.node.id
	proto       = holder.node.__proto__

	del holder

	assert not evict(cache, identifier, proto)

	gc.collect()

	assert len(resurrected) == len(resolved) == 1
	assert resurrected[0] is resolved[0] is cache[identifier] is cache[proto]
	assert resurrected[0]['value'] == 17

	resurrected.clear()
	resolved.clear()
finally:
	gc.enable()

assert evict(cache, identifier, proto)
assert o.services.Memory.has(proto)

print('Native O eviction: persistent survival, 100 live acquisitions, finalizer identity')

# Produce an outstanding holding snapshot and an independently owned record.
# ----------------------------------------------------------------------
def make_snapshot():
	owned   = o.Dict({'title': 'independent'})
	pending = o.Dict({'title': 'snapshot'})
	items   = o.List([o.Dict({'title': 'first'}), pending])

	o.V.gc_owned    = o.List([owned])
	o.V.gc_snapshot = items

	snapshot = iter(items)
	assert next(snapshot)['title'] == 'first'

	del items[1]

	return snapshot, pending.id, pending.__proto__, owned.id, owned.__proto__


# Observe the completion of an explicitly known set of managed executions.
# ----------------------------------------------------------------------
async def finish_operations(*operations):
	done, pending = await a.await_all(*operations)

	assert not pending

	return done


# Sweep only at a caller-owned checkpoint with explicitly complete roots.
# ----------------------------------------------------------------------
def collect_at_checkpoint(protected):
	with o.services.Memory.write():
		roots = {
			key for key, entity in cache.items()
			if type(key) is int and not isinstance(entity, type)
		}
		roots.update(protected)
		removed = o.services.Garbage.collect(roots)

	return removed


worker = a.Thread(daemon=True)
worker.start()

try:
	operation  = worker.run(make_snapshot)
	completion = worker.run(finish_operations, operation)

	assert completion.get_result(timeout=10) == {operation}
	assert operation.is_done()

	snapshot, identifier, proto, owned_id, owned_proto = operation.get_result(timeout=10)

	# Completion of all admitted operations is not a complete root oracle:
	# the result retains a snapshot with an ID and no corresponding wrapper.
	# --------------------------------------------------------------
	assert evict(cache, identifier, proto)
	assert evict(cache, owned_id, owned_proto)
	assert identifier not in cache and owned_id not in cache

	# This isolated caller knows the outstanding snapshot and supplies its
	# identity. No application work is admitted during the synchronous sweep.
	# --------------------------------------------------------------
	removed = worker.run(collect_at_checkpoint, {identifier}).get_result(timeout=15)

	assert identifier not in removed and owned_id not in removed
	assert o.services.Memory.has(proto)
	assert o.services.Memory.has(owned_proto)
	assert identifier not in cache and owned_id not in cache

	node = next(snapshot)

	assert node.id == identifier
	assert node['title'] == 'snapshot'
	assert o.V.gc_owned[0].id == owned_id
	assert o.V.gc_owned[0]['title'] == 'independent'

	snapshot.close()
	del node

	assert evict(cache, identifier, proto)

	removed = worker.run(collect_at_checkpoint, set()).get_result(timeout=15)

	assert identifier in removed
	assert not o.services.Memory.has(proto)
	assert not o.services.Id.has(identifier)
	assert owned_id not in removed
	assert o.services.Memory.has(owned_proto)
	assert o.V.gc_owned[0].id == owned_id

	print('Core checkpoint: completed Future retains a snapshot; protected sweep and later reclamation verified')
finally:
	worker.stop()
'''

		self._run(source)

	# Verify counts across independent O runtimes without Bus or Transport.
	# ----------------------------------------------------------------------
	def test_cache_counts(self):
		self._run('''
import os
import subprocess
import sys

from types import SimpleNamespace

from almasi import o
from cache_counts import CacheCounts

directory = sys.argv[1]
type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'))

with CacheCounts() as counts:
	if len(sys.argv) == 4:
		identifier = int(sys.argv[2])
		mode       = sys.argv[3]
		node       = o.services.Entity.get(identifier)

		assert counts.get_count(identifier) == 2
		assert o.services.Entity.get(identifier) is node
		assert node[0] == 81

		if mode == 'release':
			del node
			assert counts.release(identifier)
			assert counts.get_count(identifier) == 1
		else:
			os._exit(0)
	else:
		with o.services.Memory.write():
			node = o.List([81])

		identifier = node.id
		proto      = node.__proto__

		assert counts.get_count(identifier) == 1

		# Repeated acquisition and cache hits do not write count metadata.
		# --------------------------------------------------------------
		before = o.services.Memory.env.info()['last_txnid']

		for index in range(100):
			assert o.services.Entity.get(identifier) is node
			assert node[0] == 81
			o.services.Cache.register(node)

		assert o.services.Memory.env.info()['last_txnid'] == before
		assert counts.get_count(identifier) == 1
		assert not counts.release(identifier)
		assert o.services.Memory.env.info()['last_txnid'] == before

		for mode in ('release', 'crash'):
			result = subprocess.run(
				[sys.executable, '-c', sys.orig_argv[2], directory, str(identifier), mode],
				capture_output=True, text=True, timeout=25,
			)
			assert result.returncode == 0, result.stdout + result.stderr

			if mode == 'release':
				assert counts.get_count(identifier) == 1
			else:
				assert counts.get_count(identifier) == 2

		del node

		assert counts.release(identifier)
		assert counts.get_count(identifier) == 1
		assert not counts.release(identifier)
		assert identifier not in o.services.Garbage.collect(set())
		assert o.services.Memory.has(proto)

		# A dead peer leaves a conservative positive count, not an unsafe zero.
		# --------------------------------------------------------------
		node = o.services.Entity.get(identifier)
		assert counts.get_count(identifier) == 2
		assert node[0] == 81
		del node
		assert counts.release(identifier)
		assert counts.get_count(identifier) == 1

		other = o.List([])
		other_id = other.id
		del other
		assert counts.release(other_id)
		assert counts.get_count(other_id) == 0
		assert not counts.release(other_id)

		print('Cache counts: first/last transitions, cached reads, two processes, crash retention')
''')


	# Verify grouping and demonstrate the remaining identity-only obligations.
	# ----------------------------------------------------------------------
	def test_grouped_cache_counts(self):
		self._run('''
import os
import sys

from types import SimpleNamespace

from almasi import o
from birth_batch import BirthBatch
from cache_counts import CacheCounts

directory = sys.argv[1]
type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'))

with CacheCounts() as counts:
	# Count registration and construction share one actual LMDB commit.
	# --------------------------------------------------------------
	before = o.services.Memory.env.info()['last_txnid']
	node   = o.List([81])
	id     = node.id
	proto  = node.__proto__

	assert o.services.Memory.env.info()['last_txnid'] == before + 1
	assert counts.get_count(id) == 1
	assert node[0] == 81
	assert o.services.Entity.get(id) is node

	before = o.services.Memory.env.info()['last_txnid']
	assert o.T(node) is node
	assert o.services.Memory.env.info()['last_txnid'] == before

	# Existing rollback removes new instance identities and their counts.
	# --------------------------------------------------------------
	try:
		with o.services.Memory.write():
			born    = o.List([])
			born_id = born.id
			assert counts.get_count(born_id) == 1
			raise RuntimeError('abort birth')
	except RuntimeError as error:
		assert str(error) == 'abort birth'

	assert counts.get_count(born_id) is None
	assert born_id not in o.services.Cache.entities

	# An existing record materialized during an aborted transaction retains
	# its canonical membership and count; the application write rolls back.
	# --------------------------------------------------------------
	del node
	assert counts.release(id)
	assert counts.get_count(id) == 0

	try:
		with o.services.Memory.write():
			node = o.services.Entity.get(id)
			assert counts.get_count(id) == 1
			raise RuntimeError('abort acquisition')
	except RuntimeError as error:
		assert str(error) == 'abort acquisition'

	assert counts.get_count(id) == 1
	assert o.services.Cache.entities[id] is node
	assert o.services.Memory.has(proto)
	assert node[0] == 81

	# A pending native List iterator can hold an ID without a wrapper.
	# --------------------------------------------------------------
	pending = o.List([17])
	pending_id = pending.id
	items = o.List([o.List([]), pending])
	snapshot = iter(items)
	assert len(next(snapshot)) == 0

	del items[1]
	del pending

	assert counts.release(pending_id)
	assert counts.get_count(pending_id) == 0
	assert next(snapshot).id == pending_id
	assert counts.get_count(pending_id) == 1

	print('Grouped birth: one commit; rollback acquisition and iterator obligations witnessed')
''')


	# Verify actual commit savings and measure both cold acquisition and release.
	# ----------------------------------------------------------------------
	def test_batched_cache_counts(self):
		self._run('''
import os
import statistics
import sys
import time

from types import SimpleNamespace

from almasi import o
from birth_batch import BirthBatch
from cache_counts import CacheCounts

SIZE   = 128
ROUNDS = 5

directory = sys.argv[1]
type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'))
o.Timer.enabled = False

samples = {mode: {'cold': [], 'release': []} for mode in ('individual', 'batch')}

with CacheCounts() as counts:
	for round_index in range(ROUNDS):
		modes = tuple(samples)
		order = modes if round_index % 2 == 0 else tuple(reversed(modes))

		for mode in order:
			with o.services.Memory.write():
				identifiers = [o.List([]).id for _ in range(SIZE)]

			assert all(counts.get_count(identifier) == 1 for identifier in identifiers)
			assert counts.release(*identifiers) == identifiers
			assert all(counts.get_count(identifier) == 0 for identifier in identifiers)

			before  = o.services.Memory.env.info()['last_txnid']
			started = time.perf_counter_ns()

			if mode == 'batch':
				with o.services.Memory.write():
					nodes = [o.services.Entity.get(identifier) for identifier in identifiers]
			else:
				nodes = [o.services.Entity.get(identifier) for identifier in identifiers]

			samples[mode]['cold'].append((time.perf_counter_ns() - started) / SIZE / 1000)
			expected = 1 if mode == 'batch' else SIZE

			assert o.services.Memory.env.info()['last_txnid'] == before + expected
			assert all(node.id == identifier for node, identifier in zip(nodes, identifiers))
			assert all(counts.get_count(identifier) == 1 for identifier in identifiers)

			# All live candidates must be rejected without any new commit.
			# --------------------------------------------------------------
			before = o.services.Memory.env.info()['last_txnid']

			assert not counts.release(*identifiers)
			assert o.services.Memory.env.info()['last_txnid'] == before

			del nodes
			started = time.perf_counter_ns()

			if mode == 'batch':
				assert counts.release(*identifiers) == identifiers
			else:
				for identifier in identifiers:
					assert counts.release(identifier) == [identifier]

			samples[mode]['release'].append((time.perf_counter_ns() - started) / SIZE / 1000)

			assert o.services.Memory.env.info()['last_txnid'] == before + expected
			assert all(counts.get_count(identifier) == 0 for identifier in identifiers)
			assert not counts.release(*identifiers)
			assert o.services.Memory.env.info()['last_txnid'] == before + expected

	for operation in ('cold', 'release'):
		individual = statistics.median(samples['individual'][operation])
		batch      = statistics.median(samples['batch'][operation])
		print(f'Cache batch {operation}: {SIZE} -> 1 commits, {individual:.3f} -> {batch:.3f} us/entity; {(batch / individual - 1) * 100:+.1f}%')
''')


	# Preserve lazy dictionary values while grouping its necessary cold key loads.
	# ----------------------------------------------------------------------
	def test_dictionary_materialization_batch(self):
		self._run('''
import os
import statistics
import sys
import time

from types import SimpleNamespace
from unittest.mock import patch

from almasi import o
from cache_counts import CacheCounts

SIZE   = 64
ROUNDS = 5

directory = sys.argv[1]
type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'))
o.Timer.enabled = False

original = o.Dict.__read__.__func__
samples  = {'individual': [], 'batch': []}

# Model a single natural cold-read boundary without touching runtime source.
# ----------------------------------------------------------------------
def read_grouped(cls, version):
	with o.services.Memory.write():
		result = original(cls, version)

	return result

with CacheCounts() as counts:
	for round_index in range(ROUNDS):
		modes = tuple(samples)
		order = modes if round_index % 2 == 0 else tuple(reversed(modes))

		for mode in order:
			with o.services.Memory.write():
				node = o.Dict({f'key_{index}': index for index in range(SIZE)})

			identifier = node.id
			encoded    = o.services.Memory.get(f'{node.__proto__}.__items__')
			keys       = [int.from_bytes(encoded[index:index + 8], 'little') for index in range(0, len(encoded), 16)]
			values     = [int.from_bytes(encoded[index + 8:index + 16], 'little') for index in range(0, len(encoded), 16)]
			identities = [identifier, *keys, *values]

			del node

			assert len(set(identities)) == 2 * SIZE + 1
			assert counts.release(*identities) == identities

			before = o.services.Memory.env.info()['last_txnid']

			if mode == 'batch':
				with patch.object(o.Dict, '__read__', classmethod(read_grouped)):
					started = time.perf_counter_ns()
					node    = o.services.Entity.get(identifier)
					elapsed = time.perf_counter_ns() - started
			else:
				started = time.perf_counter_ns()
				node    = o.services.Entity.get(identifier)
				elapsed = time.perf_counter_ns() - started

			expected = 1

			assert o.services.Memory.env.info()['last_txnid'] == before + expected
			assert counts.get_count(identifier) == 1
			assert all(counts.get_count(key) == 1 for key in keys)
			assert all(counts.get_count(value) == 0 for value in values)
			assert all(value not in o.services.Cache.entities for value in values)
			assert o.services.Entity.get(identifier) is node
			assert len(node) == SIZE
			assert list(node.keys()) == [f'key_{index}' for index in range(SIZE)]
			assert o.services.Memory.env.info()['last_txnid'] == before + expected

			samples[mode].append(elapsed / 1000)

			# First value acquisition stays lazy and is counted only once.
			# --------------------------------------------------------------
			assert node['key_0'] == 0
			assert counts.get_count(values[0]) == 1
			assert o.services.Memory.env.info()['last_txnid'] == before + expected + 1
			assert node['key_0'] == 0
			assert o.services.Memory.env.info()['last_txnid'] == before + expected + 1

	individual = statistics.median(samples['individual'])
	batch      = statistics.median(samples['batch'])
	print(f'Cold Dict boundary: native and explicitly grouped paths both one commit, {individual:.3f} vs {batch:.3f} us/dict')
''')


	# Isolate the cost of existence validation without adding count writes.
	# ----------------------------------------------------------------------
	def test_cache_registration_cost(self):
		self._run('''
import cProfile
import os
import pstats
import statistics
import sys
import time

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from almasi import o
from birth_batch import BirthBatch
from cache_counts import CacheCounts

SIZE   = 512
ROUNDS = 5

directory = sys.argv[1]
type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'))
o.Timer.enabled = False

# Reproduce the former existence test for a controlled comparison.
# ----------------------------------------------------------------------
def has_cursor(memory, key):
	with memory.tx.cursor() as cursor:
		result = cursor.set_key(str(key).encode('utf-8'))

	return result

samples = {'cursor': [], 'get': []}
births  = {'uncounted': [], 'delegated': [], 'counted': []}

with CacheCounts() as counts:
	with o.services.Memory.write() as memory:
		nodes = [o.List([]) for _ in range(SIZE)]
		memory.set('experiment/null', None, ())

		keys = [node.__proto__ for node in nodes]
		keys.extend(('experiment/null', 'experiment/missing'))

		assert all(memory.has(key) == has_cursor(memory, key) for key in keys)
		assert memory.has('experiment/null')
		assert not memory.has('experiment/missing')

		for round_index in range(ROUNDS):
			modes = tuple(samples)
			order = modes if round_index % 2 == 0 else tuple(reversed(modes))

			for mode in order:
				operation = has_cursor.__get__(memory) if mode == 'cursor' else memory.has
				started   = time.perf_counter_ns()

				for key in keys:
					operation(key)

				samples[mode].append((time.perf_counter_ns() - started) / len(keys) / 1000)

	assert all(counts.get_count(node.id) == 1 for node in nodes)
	del nodes

# Reproduce the previous delegated registration for an equal-boundary comparison.
# ----------------------------------------------------------------------
original_register = o.services.Cache.register

def register_uncounted(entity):
	if isinstance(entity, type):
		original_register(entity)
	elif entity.id not in o.services.Cache.entities:
		o.services.Cache.entities[entity.id] = entity
		o.services.Cache.entities[entity.__proto__] = entity

def register_delegated(entity):
	if isinstance(entity, type) or entity.id in o.services.Cache.entities:
		original_register(entity)
	else:
		with o.services.Memory.write() as memory:
			if entity.id not in o.services.Cache.entities:
				if memory.has(entity.__proto__):
					key = f'garbage/counts/{entity.id}'
					memory.set(key, memory.get(key, 0) + 1, ())
					register_uncounted(entity)
				else:
					raise LookupError(f'Instance missing during registration: {entity.id}')

# Measure native first registrations under identical outer write boundaries.
# ----------------------------------------------------------------------
with BirthBatch():
	for round_index in range(ROUNDS):
		modes = tuple(births)
		order = modes[round_index % len(modes):] + modes[:round_index % len(modes)]

		for mode in order:
			if mode == 'counted':
				scope = nullcontext()
			elif mode == 'delegated':
				scope = patch.object(type(o.services.Cache), 'register', staticmethod(register_delegated))
			else:
				scope = patch.object(type(o.services.Cache), 'register', staticmethod(register_uncounted))

			with scope:
				before  = o.services.Memory.env.info()['last_txnid']
				started = time.perf_counter_ns()

				with o.services.Memory.write():
					nodes = [o.List([]) for _ in range(SIZE)]

				births[mode].append((time.perf_counter_ns() - started) / SIZE / 1000)
				assert o.services.Memory.env.info()['last_txnid'] == before + 1

				expected = None if mode == 'uncounted' else 1

				assert all(o.services.Memory.get(f'garbage/counts/{node.id}', None) == expected for node in nodes)
				assert all(o.services.Cache.entities[node.id] is o.services.Cache.entities[node.__proto__] is node for node in nodes)

				before = o.services.Memory.env.info()['last_txnid']

				for node in nodes:
					o.services.Cache.register(node)

				assert o.services.Memory.env.info()['last_txnid'] == before
				assert all(o.services.Memory.get(f'garbage/counts/{node.id}', None) == expected for node in nodes)

				del node
				del nodes

	with CacheCounts():
		profile = cProfile.Profile()

		with o.services.Memory.write():
			profile.enable()
			nodes = [o.List([]) for _ in range(SIZE)]
			profile.disable()

		# Instrumented self times diagnose costs, not unprofiled latency.
		# --------------------------------------------------------------
		stats = pstats.Stats(profile)

		for (filename, line, name), (primitive, calls, self_time, total, callers) in stats.stats.items():
			if (filename.endswith('cache.py') and name == 'register') or (
				filename.endswith('memory.py') and name in ('has', 'get', 'set', '__enter__', '__exit__', '_notify')
			) or 'lmdb.Transaction' in name:
				print(f'Registration profile: {name}: {calls} calls, self {self_time * 1e6 / SIZE:.3f}, inclusive {total * 1e6 / SIZE:.3f} us/birth')

cursor = statistics.median(samples['cursor'])
direct = statistics.median(samples['get'])
before = statistics.median(births['uncounted'])
delegated = statistics.median(births['delegated'])
after  = statistics.median(births['counted'])

print(f'Existence validation: cursor {cursor:.3f} -> get {direct:.3f} us/check; {(direct / cursor - 1) * 100:+.1f}%')
print(f'First registration within one writer: {before:.3f} -> {after:.3f} us/birth; {(after / before - 1) * 100:+.1f}%')
print(f'Fused registration: {delegated:.3f} -> {after:.3f} us/birth; {(after / delegated - 1) * 100:+.1f}%')
o.services.Memory.env.close()
''')


	# Integrate the proven native writer boundary with actual O rollback.
	# ----------------------------------------------------------------------
	def test_ownership_survives_actual_rollback(self):
		self._run('''
import os
import sys

from types import SimpleNamespace

from almasi import o
from cache_counts import CacheCounts

directory = sys.argv[1]
type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'))

with CacheCounts() as counts:
	with o.services.Memory.write():
		node = o.List([81])

	identifier = node.id
	proto      = node.__proto__
	assert counts.get_count(identifier) == 1

	del node
	assert counts.release(identifier)
	assert counts.get_count(identifier) == 0

	before = o.services.Memory.env.info()['last_txnid']

	try:
		with o.services.Memory.write():
			node = o.services.Entity.get(identifier)
			assert counts.get_count(identifier) == 1

			node.append(17)
			born    = o.List([])
			born_id = born.id
			born_proto = born.__proto__

			assert counts.get_count(born_id) == 1
			raise RuntimeError('abort actual O write')
	except RuntimeError as error:
		assert str(error) == 'abort actual O write'

	assert o.services.Memory.env.info()['last_txnid'] == before + 1
	assert counts.get_count(identifier) == 1
	assert o.services.Entity.get(identifier) is node
	assert list(node) == [81]
	assert counts.get_count(born_id) is None
	assert not o.services.Memory.has(born_proto)
	assert born_id not in o.services.Cache.entities

	# Existing birth, release and re-acquisition remain single commits.
	# --------------------------------------------------------------
	del node

	before = o.services.Memory.env.info()['last_txnid']
	assert counts.release(identifier)
	assert counts.get_count(identifier) == 0
	assert o.services.Memory.env.info()['last_txnid'] == before + 1

	before = o.services.Memory.env.info()['last_txnid']
	node = o.services.Entity.get(identifier)
	assert counts.get_count(identifier) == 1
	assert o.services.Entity.get(identifier) is node
	assert o.services.Memory.env.info()['last_txnid'] == before + 1

	try:
		with o.services.Memory.write():
			node.drop()
			assert counts.get_count(identifier) == 0
			raise RuntimeError('abort drop')
	except RuntimeError as error:
		assert str(error) == 'abort drop'

	assert o.services.Entity.get(identifier) is node
	assert counts.get_count(identifier) == 1

	# A zero net change in the aborted child still acquired a live wrapper.
	# --------------------------------------------------------------
	del node
	assert counts.release(identifier)
	try:
		with o.services.Memory.write():
			node = o.services.Entity.get(identifier)
			assert counts.get_count(identifier) == 1
			node.drop()
			assert counts.get_count(identifier) == 0
			raise RuntimeError('abort acquire and drop')
	except RuntimeError as error:
		assert str(error) == 'abort acquire and drop'

	assert o.services.Entity.get(identifier) is node
	assert counts.get_count(identifier) == 1
	assert list(node) == [81]

	node.drop()
	assert counts.get_count(identifier) == 0
	assert identifier not in o.services.Cache.entities
	assert not o.services.Memory.has(proto)

	print('Actual O ownership: rollback restores List values and canonical wrapper, conserves old count, discards aborted birth; one commit; explicit drop and rollback')

o.services.Memory.env.close()
''')


	# Preserve lazy ID snapshots without turning them into cached objects.
	# ----------------------------------------------------------------------
	def test_retained_snapshot_lifetime(self):
		self._run('''
import os
import subprocess
import sys

from types import SimpleNamespace

from almasi import o
from birth_batch import BirthBatch
from cache_counts import CacheCounts

PREFIX = 'garbage/retained/'
PEER = """
import sys
import lmdb
import msgpack

directory, identifier, expected = sys.argv[1:]
identifier = int(identifier)

with lmdb.open(directory, sync=False) as env:
	with env.begin(write=True) as writer:
		count = writer.get(f'garbage/counts/{identifier}'.encode())
		if expected == 'retained':
			assert count is not None and msgpack.unpackb(count) == 0
		else:
			assert count is None or msgpack.unpackb(count) == 0
		roots = set()

		with writer.cursor() as cursor:
			if cursor.set_range(b'garbage/retained/'):
				for key, value in cursor:
					if not key.startswith(b'garbage/retained/'):
						break

					roots.update(msgpack.unpackb(value))

		assert (identifier in roots) == (expected == 'retained')
"""

directory = sys.argv[1]
store     = os.path.join(directory, 'ontology')
type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=store)

# Use real GC maintenance with a complete local wrapper root set.
# ----------------------------------------------------------------------
def retire():
	roots = {
		identifier for identifier, entity in o.services.Cache.entities.items()
		if type(identifier) is int and not isinstance(entity, type)
	}
	o.services.Garbage.collect(roots)

# Read protection from an independent LMDB writer, not Python local state.
# ----------------------------------------------------------------------
def verify_peer(identifier, retained):
	result = subprocess.run(
		[sys.executable, '-c', PEER, store, str(identifier), 'retained' if retained else 'released'],
		capture_output = True,
		text           = True,
		timeout        = 15,
	)

	assert result.returncode == 0, result.stdout + result.stderr

with CacheCounts() as counts:
	pending = o.List([17])
	identifier = pending.id
	items = o.List([o.List([]), pending])
	dictionary = o.Dict({'first': o.List([]), 'pending': pending})
	o.V.gc_retained_list = items
	o.V.gc_retained_dict = dictionary

	list_iterator = iter(items)
	dict_iterator = dictionary.items()
	assert len(next(list_iterator)) == 0
	key, first = next(dict_iterator)
	assert key == 'first' and len(first) == 0
	del key, first

	# A stale cache can retain the snapshot even before an iterator starts.
	# --------------------------------------------------------------
	stale = dictionary.__items__
	selection = o.Selection(identifier)

	# Replace the current containers and detach the record in storage.
	# --------------------------------------------------------------
	with o.services.Memory.write():
		del items[1]
		del dictionary['pending']

	del pending
	assert counts.release(identifier)
	assert counts.get_count(identifier) == 0
	assert identifier not in o.services.Cache.entities

	retire()
	verify_peer(identifier, True)
	assert identifier not in o.services.Cache.entities

	# Closing one of several owners cannot release their shared identity.
	# --------------------------------------------------------------
	list_iterator.close()
	retire()
	verify_peer(identifier, True)

	dict_iterator.close()
	retire()
	verify_peer(identifier, True)

	del stale
	retire()
	verify_peer(identifier, True)

	# Native set iteration keeps the membership even after Selection dies.
	# --------------------------------------------------------------
	selection_iterator = selection.ids
	del selection
	retire()
	verify_peer(identifier, True)
	assert next(selection_iterator) == identifier
	del selection_iterator

	retire()
	verify_peer(identifier, False)

	# The records can be removed only after the last outstanding ID owner.
	# --------------------------------------------------------------
	assert counts.get_count(identifier) is None
	assert identifier not in o.services.Cache.entities
	assert not o.services.Id.has(identifier)
	print('Retained snapshot ownership: list, dict, stale snapshot and selection; zero cache count; independent writer observes protection until last release; no eager materialization')

	# An iterator created inside an aborted transaction may escape that scope.
	# The detached pre-existing ID survives; aborted births must not be retained.
	# --------------------------------------------------------------
	old = o.List([])
	old_id = old.id
	owner = o.List([])
	o.V.gc_rollback_owner = owner

	try:
		with o.services.Memory.write():
			owner.append(old)
			born = o.List([])
			born_id = born.id
			owner.append(born)
			escaped = owner.__items__
			raise RuntimeError('abort snapshot')
	except RuntimeError as error:
		assert str(error) == 'abort snapshot'

	assert len(owner) == 0
	assert not o.services.Memory.has(f'garbage/counts/{born_id}')
	assert not o.services.Id.has(born_id)
	assert any(old_id in ids for _, ids in o.services.Memory.items(PREFIX))
	assert not any(born_id in ids for _, ids in o.services.Memory.items(PREFIX))
	del old
	assert counts.release(old_id)
	retire()
	verify_peer(old_id, True)
	assert old_id not in o.services.Cache.entities
	del escaped
	retire()
	verify_peer(old_id, False)
	assert not o.services.Id.has(old_id)
	print('Actual rollback snapshot: escaped old ID survives; aborted birth absent; final release reclaims old record')

	# Regular-object dependant iteration has the same native ID obligation.
	# --------------------------------------------------------------
	Node = o.T.extend('GcFieldSnapshot', first=o.T, second=o.T)
	child = o.List([])
	child_id = child.id
	holder = Node(first=o.List([]), second=child)

	with o.services.Memory.write():
		assert not hasattr(holder, 'missing_field')
		o.V.gc_field_holder = holder

	o.services.Cache.invalidate([holder.id])
	dependants = holder.__dependants__()
	name, _, first = next(dependants)
	assert name == 'first'
	del holder.second
	del child

	assert counts.release(child_id)
	retire()
	verify_peer(child_id, True)
	assert child_id not in o.services.Cache.entities

	dependants.close()
	retire()
	verify_peer(child_id, False)
	assert not o.services.Id.has(child_id)
	print('Actual regular-object dependant snapshot: zero-count detached ID retained until generator close')

o.services.Memory.env.close()
''')

	# Verify actual runtime collection, not the experimental compactor.
	# ----------------------------------------------------------------------
	def test_production_collection(self):
		self._run('''
import os
import sys
import weakref

from types import SimpleNamespace

from almasi import o

directory = sys.argv[1]
type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'))

memory = o.services.Memory
cache  = o.services.Cache.entities
live   = o.List([81])
lost   = o.List([])
lost_id = lost.id
lost_proto = lost.__proto__
watched = o.List([17])
watched_id = watched.id
observer = weakref.ref(watched)

left  = o.List([])
right = o.List([left])
left.append(right)
cycle = {left.id, right.id}

del lost, watched, left, right

removed = o.services.Garbage.collect(set())
assert lost_id in removed and cycle <= removed
assert not memory.has(lost_proto)
assert not memory.has(f'garbage/counts/{lost_id}')
assert o.services.Entity.get(live.id) is live
assert cache[watched_id] is observer()

del observer
assert watched_id in o.services.Garbage.collect(set())

# A finalizer can reenter O only after the native release has been accounted.
# --------------------------------------------------------------
resolved = []

class Outgoing:
	def __init__(self, identifier):
		self.identifier = identifier

	def __del__(self):
		resolved.append(o.services.Entity.get(self.identifier))

node = o.List([23])
identifier = node.id
object.__setattr__(node, '_outgoing', Outgoing(identifier))
del node

removed = o.services.Garbage.collect(set())
assert identifier not in removed
assert len(resolved) == 1
assert resolved[0][0] == 23
assert o.services.Entity.get(identifier) is resolved[0]
assert memory.get(f'garbage/counts/{identifier}') == 1

resolved.clear()
assert identifier in o.services.Garbage.collect(set())
assert not memory.has(f'garbage/counts/{identifier}')

print('Production GC: native cache release, detached cycle reclamation, weak observation, finalizer reentry and exact count')
''')

	# A failed native parent commit must not return an uncounted live runtime.
	# ----------------------------------------------------------------------
	def test_fatal_parent_commit(self):
		self._run('''
import os
import subprocess
import sys

from types import SimpleNamespace

from almasi import o

directory = sys.argv[1]
type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'))
memory = o.services.Memory

if len(sys.argv) == 3:
	identifier = int(sys.argv[2])

	class FailingParent:
		def __init__(self, transaction):
			self.transaction = transaction

		def __getattr__(self, name):
			return getattr(self.transaction, name)

		def commit(self):
			self.transaction.abort()
			raise RuntimeError('injected native parent commit failure')

	class FailingEnvironment:
		def __init__(self, environment):
			self.environment = environment

		def __getattr__(self, name):
			return getattr(self.environment, name)

		def begin(self, write=False, parent=None):
			if parent is not None:
				return self.environment.begin(write=True, parent=parent.transaction)
			transaction = self.environment.begin(write=write)
			return FailingParent(transaction) if write else transaction

	memory.env = FailingEnvironment(memory.env)
	with memory.write():
		node = o.services.Entity.get(identifier)
		node.append(99)
		print('pending', flush=True)

	print('continued', flush=True)
else:
	node = o.List([81])
	identifier = node.id
	result = subprocess.run(
		[sys.executable, '-c', sys.orig_argv[2], directory, str(identifier)],
		capture_output=True, text=True, timeout=30,
	)

	assert result.returncode == 1, result
	assert 'pending' in result.stdout
	assert 'continued' not in result.stdout
	assert 'Critical O lifetime transaction failure' in result.stderr
	assert 'injected native parent commit failure' in result.stderr
	assert memory.get(f'garbage/counts/{identifier}') == 1
	o.services.Cache.invalidate([identifier])
	assert list(node) == [81]
	print('Fatal parent commit: fail-stop and durable parent rollback verified')
''')
