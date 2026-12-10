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
			code     = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'native_eviction.c')

			build = subprocess.run(
				compiler + ['-I' + include, code, '-o', module],
				capture_output = True,
				text           = True,
				timeout        = 60,
			)

			self.assertEqual(build.returncode, 0, build.stdout + build.stderr)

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
from native_eviction import evict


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
node  = o.List([81])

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

	# Disprove GIL-only admission with an actual committed but unpublished birth.
	# Compare coordinator death before and after LMDB commits.
	# ----------------------------------------------------------------------
	def test_gil_rendezvous_birth(self):
		self._run('''
import fcntl
import json
import os
import sys
import time

from types         import SimpleNamespace
from unittest.mock import patch

from almasi import a, o
from native_eviction import park

TIMEOUT = 12


# Exchange only test checkpoints, never infer admission from these files.
# ----------------------------------------------------------------------
def wait_for_file(path):
	deadline = time.monotonic() + TIMEOUT

	while time.monotonic() < deadline and not (os.path.isfile(path) and os.path.getsize(path)):
		time.sleep(0.01)

	assert os.path.isfile(path) and os.path.getsize(path)


# Capture the exact native O constructor after record commit and before read.
# ----------------------------------------------------------------------
def trace_birth(frame, event, arg):
	if event == 'line' and frame.f_code is o.T.__new__.__code__:
		state = frame.f_locals

		if 'version' in state and state['self'] is o.Undefined:
			sys.settrace(None)

			proto      = f"{state['sub_cls'].__proto__}._{state['version']}"
			identifier = o.services.Id.hash(proto)

			assert o.services.Memory.has(proto)
			assert identifier not in o.services.Cache.entities
			assert o.services.Id.get(identifier) == proto

			roots = [
				key for key, entity in o.services.Cache.entities.items()
				if type(key) is int and not isinstance(entity, type)
			]

			with open(manifest + '.tmp', 'w', encoding='utf-8') as stream:
				json.dump({'id': identifier, 'proto': proto, 'roots': roots}, stream)

			os.replace(manifest + '.tmp', manifest)
			wait_for_file(locked)

			with open(gate, 'a+b') as admission, open(parked, 'wb') as ready:
				park(admission.fileno(), ready.fileno())

			# The OS lock has been released by coordinator death in both
			# histories. It is not a commit acknowledgement or cache repair.
			# ------------------------------------------------------
			assert o.services.Id.get(identifier) == proto
			assert o.services.Memory.has(proto) == (mode == 'abort')

	return trace_birth


# Use a native Core execution for the real constructor.
# ----------------------------------------------------------------------
def create_birth():
	sys.settrace(trace_birth)

	try:
		node = o.List([])
	finally:
		sys.settrace(None)

	return node


# Run collection with the deliberately incomplete cache-only root snapshot.
# ----------------------------------------------------------------------
def collect_birth():
	with open(manifest, encoding='utf-8') as stream:
		report = json.load(stream)

	identifier = report['id']
	proto      = report['proto']
	roots      = set(report['roots'])

	roots.update(
		key for key, entity in o.services.Cache.entities.items()
		if type(key) is int and not isinstance(entity, type)
	)

	assert identifier not in roots

	with open(gate, 'a+b') as admission:
		fcntl.flock(admission, fcntl.LOCK_EX)

		with open(locked, 'wb') as ready:
			ready.write(b'1')

		wait_for_file(parked)

		# No writer is held by the peer. Its Python execution is parked
		# with the GIL held, but its record has not reached Cache.
		# ------------------------------------------------------
		with o.services.Memory.write() as memory:
			assert memory.has(proto)
			removed = o.services.Garbage.collect(roots)
			assert identifier in removed

			if mode == 'abort':
				os._exit(0)

		assert not o.services.Memory.has(proto)
		os._exit(0)


directory = sys.argv[1]

if len(sys.argv) == 4:
	mode     = sys.argv[2]
	role     = sys.argv[3]
	folder   = os.path.join(directory, mode)
	store    = os.path.join(folder, 'ontology')
	manifest = os.path.join(folder, 'birth.json')
	locked   = os.path.join(folder, 'locked')
	parked   = os.path.join(folder, 'parked')
	gate     = os.path.join(store, 'admission.lock')

	type(o).__app__ = SimpleNamespace(__lib_path__=folder)
	o.start(path=store)

	worker = a.Thread(daemon=True)
	worker.start()

	try:
		if role == 'peer':
			node = worker.run(create_birth).get_result(timeout=25)

			with open(manifest, encoding='utf-8') as stream:
				report = json.load(stream)

			assert node.id == report['id']
			assert o.services.Entity.get(node.id) is node
			assert o.services.Memory.has(node.__proto__) == (mode == 'abort')

			# A fresh committed lookup is independent of the stale Id zone.
			# ------------------------------------------------------
			with o.services.Memory.read() as memory:
				assert memory.has(f'ids/{node.id}') == (mode == 'abort')

			with open(os.path.join(folder, 'verified'), 'wb') as result:
				result.write(b'1')
		else:
			worker.run(collect_birth).get_result(timeout=25)
	finally:
		worker.stop()
else:
	with patch.object(a.A, '__app__', a.Directory(a, directory, 'gil_rendezvous')):
		for mode in ('abort', 'commit'):
			folder = os.path.join(directory, mode)
			os.mkdir(folder)

			peer = a.Process(mode + '_peer', [sys.executable, '-c', sys.orig_argv[2], directory, mode, 'peer'])
			gc   = a.Process(mode + '_collector', [sys.executable, '-c', sys.orig_argv[2], directory, mode, 'collector'])

			peer.start()

			try:
				wait_for_file(os.path.join(folder, 'birth.json'))
				gc.start()

				try:
					assert gc.wait(timeout=25) == 0, list(gc.stderr.read())
					assert peer.wait(timeout=25) == 0, list(peer.stderr.read())
					assert os.path.isfile(os.path.join(folder, 'verified'))
				finally:
					if gc.state.load()['status'] == 'running':
						gc.stop()
						gc.wait(timeout=10)
			finally:
				if peer.state.load()['status'] == 'running':
					peer.stop()
					peer.wait(timeout=10)

			print('GIL birth rendezvous: ' + mode + ' witness verified')
''')
