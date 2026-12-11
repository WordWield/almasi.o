# ==============================================================================
# MINIMAL GC P4
# ==============================================================================
# Reuse existing Cache rollback and native file admission at a closed checkpoint.
# Preserve a negative control of destructive startup in the unmodified master.
# ==============================================================================

import fcntl
import gc
import json
import os
import subprocess
import sys
import tempfile
import time

from functools import partial
from types import SimpleNamespace
from unittest.mock import patch

from almasi import o

from p1 import collect, get_records, ignore_edge
from p2 import get_roots, get_unreachable
from p3 import finish, read, send


MEMBERSHIP = None
TIMEOUT    = 60


# Use the existing ontology directory as the admission gate, not a new file.
# ----------------------------------------------------------------------
def initialize(self):
	global MEMBERSHIP

	path = o.services.Memory.path
	gate = os.open(path, os.O_RDONLY)
	MEMBERSHIP = os.open(os.path.join(path, 'data.mdb'), os.O_RDONLY)

	try:
		fcntl.flock(gate, fcntl.LOCK_EX)

		try:
			fcntl.flock(MEMBERSHIP, fcntl.LOCK_EX | fcntl.LOCK_NB)
		except BlockingIOError:
			fcntl.flock(MEMBERSHIP, fcntl.LOCK_SH)
		else:
			collect(self)
			fcntl.flock(MEMBERSHIP, fcntl.LOCK_SH)
	finally:
		os.close(gate)


# Collect only at a test-owned closed local checkpoint, with no foreign peers.
# Cache.unregister already retains removed aliases through Memory rollback.
# ----------------------------------------------------------------------
def sweep(abort=False):
	memory = o.services.Memory
	cache  = o.services.Cache
	gate   = os.open(memory.path, os.O_RDONLY)
	result = None

	try:
		fcntl.flock(gate, fcntl.LOCK_EX)

		try:
			fcntl.flock(MEMBERSHIP, fcntl.LOCK_EX | fcntl.LOCK_NB)
		except BlockingIOError:
			# Conversion failure can release the old shared lock. Restore it
			# while the admission gate is still closed.
			# --------------------------------------------------------------
			fcntl.flock(MEMBERSHIP, fcntl.LOCK_SH)
		else:
			try:
				o.services.ObjectChangeQueue.__flush__()
				roots = get_roots()

				if roots is not None:
					with memory.write() as batch:
						records = get_records(batch)
						result  = get_unreachable(records, roots)

						for identifier in result:
							proto  = records[identifier]
							entity = cache.entities.get(identifier)

							if entity is not None:
								cache.unregister(entity)

							batch.unset(proto, (identifier, o.services.Id.hash(proto.rsplit('.', 1)[0])))
							batch.unset_all(f'{proto}.', identifier)
							batch.unset(f'tree/parents/{identifier}', identifier)
							o.services.Id.unset(identifier)

						if abort:
							raise RuntimeError('P4 injected rollback')
			finally:
				fcntl.flock(MEMBERSHIP, fcntl.LOCK_SH)
	finally:
		os.close(gate)

	return result


# Read actual committed storage rather than trusting a cached entity lookup.
# ----------------------------------------------------------------------
def get_state():
	with o.services.Memory.read() as memory:
		result = dict(memory.items())

	return result


# A live peer retains an ordinary detached wrapper under the unchanged master.
# ----------------------------------------------------------------------
def verify_master_owner():
	Node = o.T.extend('P4Master', value=int)
	node = Node(value=83)
	o.V.p4_node = node
	del o.V.p4_node
	assert o.services.Garbage.garbage.has(node.id)
	assert o.services.Memory.has(node.__proto__)
	print(json.dumps({'id': node.id, 'proto': node.__proto__}), flush=True)
	assert sys.stdin.readline().strip() == 'verify'
	assert o.services.Cache.entities[node.id] is node
	assert not o.services.Memory.has(node.__proto__)
	assert not o.services.Entity.exists(node.id)
	print('master live wrapper lost committed record', flush=True)


# Exercise closed-checkpoint reuse, exact alias rollback and eventual removal.
# ----------------------------------------------------------------------
def verify_local(directory):
	Node = o.T.extend('P4Local', value=int)
	held = Node(value=21)
	lost = Node(value=22)
	pending = Node(value=23)
	holder = o.List([Node(value=17), pending])
	o.V.p4_holder = holder
	iterator = iter(holder)
	next(iterator)
	del holder[1]

	lost_id, pending_id = lost.id, pending.id
	address = id(lost)
	proto   = lost.__proto__
	del lost, pending
	# No reference to the wrapper is kept by the test oracle.
	before = get_state()

	try:
		sweep(abort=True)
	except RuntimeError as error:
		assert str(error) == 'P4 injected rollback'
	else:
		raise AssertionError('Expected actual Memory rollback')

	assert get_state() == before
	assert id(o.services.Cache.entities[lost_id]) == address
	assert o.services.Cache.entities[proto] is o.services.Cache.entities[lost_id]
	assert o.services.Id.get(lost_id) == proto

	# Peer contention must not delete data or drop the caller's membership.
	peer = start(directory, 'candidate-peer')

	try:
		assert read(peer)['ready']
		assert sweep() is None
		assert get_state() == before
		send(peer, 'exit')
		finish(peer)
	finally:
		if peer.poll() is None:
			peer.kill()
			peer.communicate(timeout=TIMEOUT)

	result = sweep()
	assert lost_id in result
	assert pending_id not in result
	assert held.id not in result
	assert lost_id not in o.services.Cache.entities
	assert proto not in o.services.Cache.entities
	assert o.services.Entity.get(lost_id) is o.Undefined
	assert o.services.Entity.get(held.id) is held
	assert next(iterator).id == pending_id
	iterator.close()
	del iterator
	assert pending_id in sweep()
	assert o.V.p4_holder[0].value == 17
	assert set(os.listdir(o.services.Memory.path)) == {'data.mdb', 'lock.mdb'}
	print('P4: existing Cache.unregister rollback restored exact aliases; closed local sweep reclaimed records; peer contention deferred; old iterator survived until release', flush=True)


# Refresh only persistent instance views through the existing Cache contract.
# The detached native iterator still owns its old container.
# ----------------------------------------------------------------------
def verify_normalization(directory):
	Node = o.T.extend('P5Node', child=o.F(o.T, default=None))
	left = Node()
	right = Node()
	left.child = right
	right.child = left
	assert left.child is right
	assert right.child is left
	cycle = {left.id, right.id}
	del left, right

	held = Node()
	child = Node()
	held.child = child
	assert held.child is child
	child_id = child.id
	del child

	stale = o.List([Node(), Node()])
	snapshot = o.List([Node(), Node()])
	stale_id = stale[1].id
	pending_id = snapshot[1].id
	o.V.p5_stale = stale
	o.V.p5_snapshot = snapshot
	iterator = iter(snapshot)
	next(iterator)

	peer = start(directory, 'candidate-mutate')

	try:
		assert read(peer)['mutated']
		finish(peer)
	finally:
		if peer.poll() is None:
			peer.kill()
			peer.communicate(timeout=TIMEOUT)

	# Both local views still have their old items, whereas the committed
	# lists no longer hold those IDs. P2's native census retains the
	# snapshot but not the ordinary stale container's pending ID.
	# --------------------------------------------------------------
	assert len(stale) == len(snapshot) == 2
	assert stale[1].id == stale_id
	roots = get_roots()
	assert cycle <= roots
	assert pending_id in roots

	with o.services.Memory.read() as memory:
		records = get_records(memory)
		assert cycle.isdisjoint(get_unreachable(records, roots))
		assert stale_id in get_unreachable(records, roots)

	before = get_state()
	started = time.perf_counter_ns()
	o.services.Cache.invalidate(records.keys())
	elapsed = (time.perf_counter_ns() - started) / 1e6

	assert get_state() == before
	assert len(stale) == len(snapshot) == 1
	roots = get_roots()
	assert cycle.isdisjoint(roots)
	assert held.id in roots
	assert pending_id in roots
	assert stale_id not in roots
	result = sweep()
	assert cycle <= result
	assert stale_id in result
	assert child_id not in result
	assert pending_id not in result
	assert held.child.id == child_id
	assert next(iterator).id == pending_id
	iterator.close()
	del iterator
	assert pending_id in sweep()
	print(f'P5: Cache.invalidate removed cache-only cycles and refreshed stale peer edges without storage writes; held child and old iterator conserved; {len(records)} records, {elapsed:.3f} ms', flush=True)


# Use the genuine startup path for the negative control; replace only Garbage
# in the isolated candidate, leaving every production source unchanged.
# ----------------------------------------------------------------------
def run(directory, mode, arguments):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	path = os.path.join(directory, 'ontology')

	if mode.startswith('master'):
		o.start(path=path)

		try:
			if mode == 'master-owner':
				verify_master_owner()
			else:
				assert not o.services.Memory.has(arguments[0])
				print(json.dumps({'deleted': True}), flush=True)
		finally:
			o.services.Memory.env.close()
	else:
		garbage = o.services.Garbage

		with patch.object(garbage, 'initialize', partial(initialize, garbage)), patch.object(type(garbage), 'on_instance_link', ignore_edge), patch.object(type(garbage), 'on_instance_unlink', ignore_edge):
			o.start(path=path)

			try:
				if mode == 'candidate-peer':
					print(json.dumps({'ready': True}), flush=True)
					assert sys.stdin.readline().strip() == 'exit'
				elif mode == 'candidate-mutate':
					del o.V.p5_stale[1]
					del o.V.p5_snapshot[1]
					print(json.dumps({'mutated': True}), flush=True)
				else:
					# No unrelated execution or user finalizers in this fixture.
					enabled = gc.isenabled()
					gc.disable()

					try:
						verify_local(directory)
						verify_normalization(directory)
					finally:
						if enabled:
							gc.enable()
			finally:
				o.services.Memory.env.close()
				os.close(MEMBERSHIP)


# Spawn isolated real O processes with bounded teardown.
# ----------------------------------------------------------------------
def start(directory, mode, *arguments):
	return subprocess.Popen(
		[sys.executable, __file__, directory, mode, *map(str, arguments)],
		stdin  = subprocess.PIPE,
		stdout = subprocess.PIPE,
		stderr = subprocess.PIPE,
		text   = True,
	)


# Verify a native destructive-startup counterexample independently of the
# proposed collection algorithm.
# ----------------------------------------------------------------------
def verify_master(directory):
	owner = start(directory, 'master-owner')
	peer = None

	try:
		report = read(owner)
		peer = start(directory, 'master-join', report['proto'])
		assert read(peer)['deleted']
		finish(peer)
		send(owner, 'verify')
		assert owner.stdout.readline().strip() == 'master live wrapper lost committed record'
		finish(owner)
		print('P4 NEGATIVE master: joining O deleted a committed record of a still-canonical live wrapper in another process', flush=True)
	finally:
		for process in (owner, peer):
			if process is not None and process.poll() is None:
				process.kill()
				process.communicate(timeout=TIMEOUT)


if __name__ == '__main__':
	if len(sys.argv) >= 3:
		run(sys.argv[1], sys.argv[2], sys.argv[3:])
	else:
		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p4_master_') as directory:
			verify_master(directory)

		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p4_local_') as directory:
			subprocess.run([sys.executable, __file__, directory, 'candidate-local'], check=True, timeout=120)
