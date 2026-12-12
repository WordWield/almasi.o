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
from threading import Barrier, Event, Thread
from types import SimpleNamespace
from unittest.mock import patch

from almasi import o

from p1 import ROOT, delete_records, find_unreachable, get_records, get_edges, ignore_edge
from p2 import get_cache_roots, get_observed_roots, get_roots, get_snapshot_roots, get_unreachable
from p3 import finish, read, send


MEMBERSHIP = None
TIMEOUT    = 60


# Keep lifetime ownership in the existing data file and use one sweep.
# ----------------------------------------------------------------------
def initialize(self):
	global MEMBERSHIP

	MEMBERSHIP = os.open(os.path.join(o.services.Memory.path, 'data.mdb'), os.O_RDONLY)
	sweep(startup=True)


# Startup and closed local maintenance differ only in their runtime roots.
# ----------------------------------------------------------------------
def sweep(
	abort   = False,
	startup = False,
	observe = None
):
	memory = o.services.Memory
	gate   = os.open(memory.path, os.O_RDONLY)
	result = None

	try:
		fcntl.flock(gate, fcntl.LOCK_EX)

		try:
			fcntl.flock(MEMBERSHIP, fcntl.LOCK_EX | fcntl.LOCK_NB)
		except BlockingIOError:
			fcntl.flock(MEMBERSHIP, fcntl.LOCK_SH)
		else:
			try:
				if not startup:
					o.services.ObjectChangeQueue.__flush__()

				with memory.write() as batch:
					records = get_records(batch)
					roots   = set()
					edges   = None

					if not startup:
						if observe is None:
							o.services.Cache.invalidate(records.keys())
							identities = set(records)
							snapshots  = get_snapshot_roots(identities)
							roots      = None if snapshots is None else snapshots | get_cache_roots(identities)
						else:
							roots, edges = observe(records)

					if roots is not None:
						assert batch.has(ROOT) or not records
						result = find_unreachable(batch, records, roots, edges)
						delete_records(batch, records, result)

						if startup:
							batch.unset_all('garbage/', ())

						if abort:
							raise RuntimeError('P4 injected rollback')
			finally:
				fcntl.flock(MEMBERSHIP, fcntl.LOCK_SH)
	finally:
		os.close(gate)

	return result


# Reuse native transaction state at a caller-owned closed checkpoint.
# Test only: MemoryBatch depth is not an approved public maintenance contract.
# ----------------------------------------------------------------------
def collect_at_boundary():
	memory = o.services.Memory
	result = None

	if not memory.read().depth and not memory.write().depth:
		result = sweep()

	return result


# Establish the distinction between the native batch and actual commit.
# ----------------------------------------------------------------------
def verify_boundary():
	memory = o.services.Memory
	Node   = o.T.extend('P9Node', value=int)

	other = Node(value=93)
	other_id = other.id
	del other
	assert other_id in collect_at_boundary()
	assert not o.services.Id.has(other_id)
	print('P9: closed outermost checkpoint reclaimed independent record with existing MemoryBatch state; no mutation instrumentation', flush=True)

	node   = Node(value=91)
	identifier, proto, address = node.id, node.__proto__, id(node)
	del node
	before = get_state()

	try:
		with memory.write() as outer:
			assert collect_at_boundary() is None
			assert get_state() == before

			# The unguarded P8 sweep joins the caller's transaction. Its
			# return is not a durable deletion and its admission has ended.
			# --------------------------------------------------------------
			assert identifier in sweep()
			assert not outer.has(proto)
			assert identifier not in o.services.Cache.entities

			with memory.read() as snapshot:
				assert snapshot.has(proto)

			raise RuntimeError('P9 outer rollback')
	except RuntimeError as error:
		assert str(error) == 'P9 outer rollback'
	else:
		raise AssertionError('Expected outer transaction rollback')

	assert get_state() == before
	assert id(o.services.Cache.entities[identifier]) == address
	assert o.services.Cache.entities[proto] is o.services.Cache.entities[identifier]

	# Retain the field's atom independently. The first P9 fixture reclaimed
	# both the target and its atom, so the old wrapper could not resolve
	# the atom's now-absent Id mapping. Isolate target identity from that
	# additional loss without relaxing the expected value.
	# --------------------------------------------------------------
	value_id = memory.get(f'{proto}.value')
	atom = o.services.Entity.get(value_id)
	assert o.services.Entity.value(value_id) == 91

	with memory.read() as snapshot:
		assert collect_at_boundary() is None
		assert snapshot.has(proto)
		removed = sweep()
		assert identifier in removed
		assert value_id not in removed
		assert snapshot.has(proto)
		assert snapshot.get(f'{proto}.value') == value_id
		assert identifier not in o.services.Cache.entities

		# A still-open historical reader can rematerialize an identity
		# that the now-committed deletion removed. No competing thread.
		# --------------------------------------------------------------
		ghost = o.services.Entity.get(proto)
		assert ghost.id == identifier
		assert ghost.value == 91
		assert o.services.Cache.entities[identifier] is ghost

	assert not memory.has(proto)
	assert not o.services.Id.has(identifier)
	assert o.services.Cache.entities[identifier] is ghost
	assert o.services.Entity.get(value_id) is atom
	assert ghost.value == 91
	print('P9 NEGATIVE: nested write returned before commit; historical read rematerialized a deleted record; both guarded calls deferred', flush=True)



# Observe existing native reader slots without adding transaction bookkeeping.
# ----------------------------------------------------------------------
def get_active_readers():
	rows = (line.split() for line in o.services.Memory.env.readers().splitlines())
	return {(int(row[0]), int(row[-1])) for row in rows if len(row) == 3 and row[0].isdigit() and row[-1].isdigit()}


# Admit a genuine read after a writer has already taken its census.
# ----------------------------------------------------------------------
def hold_reader(entered, release, observed, errors):
	try:
		with o.services.Memory.read() as snapshot:
			assert snapshot.has(ROOT)
			observed.append(snapshot.tx.id())
			entered.set()
			assert release.wait(TIMEOUT)
			assert snapshot.has(ROOT)
	except BaseException as error:
		errors.append(error)
		entered.set()


# Distinguish a global reader observation from an admission guarantee.
# ----------------------------------------------------------------------
def verify_reader_boundary():
	memory   = o.services.Memory
	entered  = Event()
	release  = Event()
	observed = []
	errors   = []
	worker   = Thread(target=hold_reader, args=(entered, release, observed, errors))
	o.services.ObjectChangeQueue.__flush__()

	with memory.write():
		before = get_active_readers()
		assert not memory.read().depth
		assert not before
		worker.start()

		try:
			assert entered.wait(TIMEOUT)
			assert not errors, errors
			assert len(observed) == 1
			assert not memory.read().depth
			assert (os.getpid(), observed[0]) in get_active_readers()
		finally:
			release.set()
			worker.join(timeout=TIMEOUT)

		assert not worker.is_alive()
		assert not errors, errors
		assert not get_active_readers()

	print('P10: native LMDB reader table observes another thread without O hot-path instrumentation; exclusive writer and empty initial census do not exclude a later native reader', flush=True)


# Acquire the already canonical wrapper without any storage transaction.
# ----------------------------------------------------------------------
def hold_cached(identifier, admit, acquired, release, held, errors):
	try:
		assert admit.wait(TIMEOUT)
		memory = o.services.Memory
		assert not memory.read().depth and not memory.write().depth
		entity = o.services.Entity.get(identifier)
		assert entity is o.services.Cache.entities[identifier]
		assert not memory.read().depth and not memory.write().depth
		held.append(entity)
		acquired.set()
		assert release.wait(TIMEOUT)
	except BaseException as error:
		errors.append(error)
		acquired.set()


# Schedule an ordinary cache hit after the selected P5 census is complete.
# This callback is an experimental interleaving, not a production API.
# ----------------------------------------------------------------------
def observe_before_hit(identifier, admit, acquired, held, errors, records):
	o.services.Cache.invalidate(records.keys())
	identities = set(records)
	snapshots  = get_snapshot_roots(identities)
	assert snapshots is not None
	roots = snapshots | get_cache_roots(identities)
	assert identifier not in roots
	assert not get_active_readers()
	admit.set()
	assert acquired.wait(TIMEOUT)
	assert not errors, errors
	assert len(held) == 1
	assert identifier in get_cache_roots(identities)
	assert not get_active_readers()

	return roots, None


# Distinguish live ownership from storage activity, using one canonical instance.
# ----------------------------------------------------------------------
def verify_cached_boundary():
	memory = o.services.Memory
	node   = o.T()
	identifier, proto, address = node.id, node.__proto__, id(node)

	# Positive: the same existing P5 algorithm preserves a reference
	# acquired before census and collects it after ordinary release.
	# --------------------------------------------------------------
	assert identifier not in sweep()
	assert o.services.Cache.entities[identifier] is node
	del node
	assert identifier in collect_at_boundary()
	assert not memory.has(proto)

	node = o.T()
	identifier, proto, address = node.id, node.__proto__, id(node)
	del node

	admit    = Event()
	acquired = Event()
	release  = Event()
	held     = []
	errors   = []
	worker   = Thread(target=hold_cached, args=(identifier, admit, acquired, release, held, errors))
	worker.start()

	try:
		result = sweep(observe=partial(observe_before_hit, identifier, admit, acquired, held, errors))
		assert identifier in result
		assert len(held) == 1 and id(held[0]) == address
		assert held[0].id == identifier
		assert held[0].__proto__ == proto
		assert not memory.has(proto)
		assert not o.services.Id.has(identifier)
		assert identifier not in o.services.Cache.entities
		assert proto not in o.services.Cache.entities
		assert not get_active_readers()
	finally:
		release.set()
		worker.join(timeout=TIMEOUT)

	assert not worker.is_alive()
	assert not errors, errors
	print('P13 NEGATIVE: one already-canonical Cache hit after the P5 root census produced a live wrapper with a deleted record; no reader or writer was required for acquisition; closed checkpoint positive control passed', flush=True)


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


# Freeze both cold acquisitions immediately before the original registration.
# The registration and all native entity resolution remain unchanged.
# ----------------------------------------------------------------------
def wait_register(register, identifier, barrier, entity):
	if entity.id == identifier:
		barrier.wait(timeout=TIMEOUT)

	register(entity)


# Resolve the same cold identity through the actual public lookup.
# ----------------------------------------------------------------------
def acquire(identifier, results, errors):
	try:
		results.append(o.services.Entity.get(identifier))
	except BaseException as error:
		errors.append(error)


# Prove whether the canonical cache covers all live native wrappers.
# No collection or candidate GC hooks are involved in this experiment.
# ----------------------------------------------------------------------
def verify_identity(identifier):
	getattr(o.T, 'P6Identity')
	cache = o.services.Cache
	proto = o.services.Id.get(identifier)
	assert identifier not in cache.entities
	assert proto not in cache.entities
	assert o.services.Memory.has(proto)
	barrier = Barrier(2)
	results = []
	errors = []
	workers = [Thread(target=acquire, args=(identifier, results, errors)) for _ in range(2)]

	with patch.object(cache, 'register', partial(wait_register, cache.register, identifier, barrier)):
		for worker in workers:
			worker.start()

		for worker in workers:
			worker.join(timeout=TIMEOUT)

	assert not any(worker.is_alive() for worker in workers)
	assert not errors, errors
	assert len(results) == 2
	assert all(entity.id == identifier and entity.value == 91 for entity in results)
	assert results[0] is not results[1], 'Cold resolution now canonicalizes both acquisitions'
	assert cache.entities[proto] is cache.entities[identifier]
	assert any(entity is cache.entities[identifier] for entity in results)
	loser = next(entity for entity in results if entity is not cache.entities[identifier])
	results.clear()

	del o.V.p6_node
	o.services.ObjectChangeQueue.__flush__()
	o.services.Cache.invalidate({identifier})
	assert loser.value == 91
	assert o.services.Memory.has(proto)
	assert loser is not o.services.Entity.get(identifier)
	assert not get_cache_roots({identifier})
	roots = get_roots()
	assert roots is not None and identifier not in roots

	with o.services.Memory.read() as memory:
		assert identifier in get_unreachable(get_records(memory), roots)

	print('P6 NEGATIVE master: two concurrent cold acquisitions returned different wrappers; after releasing canonical wrapper, live noncanonical wrapper is invisible to cache census; no collection invoked', flush=True)


# Persist an ordinary rooted instance, then reopen with a genuinely cold cache.
# ----------------------------------------------------------------------
def verify_cold_identity(directory):
	producer = start(directory, 'master-identity-create')

	try:
		report = read(producer)
		finish(producer)
		subprocess.run([sys.executable, __file__, directory, 'master-identity-check', str(report['id'])], check=True, timeout=120)
	finally:
		if producer.poll() is None:
			producer.kill()
			producer.communicate(timeout=TIMEOUT)


# Verify tree navigation retention and nonholding authorization cleanup.
# ----------------------------------------------------------------------
def verify_tree():
	held = o.T()
	sibling = o.T()
	parent = o.List([held, sibling])
	parent_id, sibling_id = parent.id, sibling.id
	held_id = held.id
	auth = o.services.Auth
	auth.set(parent, 7, 'rw')
	del parent, sibling

	kept = o.List([o.T()])
	o.V.p7_kept = kept
	auth.set(kept, 8, 'r')
	kept_id = kept.id

	dead = o.List([o.T()])
	dead_id = dead.id
	dead_child = dead[0].id
	auth.set(dead, 7, 'w')
	del dead

	with o.services.Memory.read() as memory:
		records = get_records(memory)
		assert not list(get_edges(memory, held_id, records[held_id]))
		assert memory.get(f'tree/parents/{held_id}') == parent_id
		assert {dead_id, dead_child} <= find_unreachable(memory, records, {held_id, kept_id})

	result = sweep()
	assert {dead_id, dead_child} <= result
	assert {held_id, parent_id, sibling_id, kept_id}.isdisjoint(result)
	assert held.parent.id == parent_id
	assert held.parent[1].id == sibling_id
	assert auth.can(7, held, 'w')
	assert auth.can(8, kept[0], 'r')
	assert dead_id not in o.V.__auth__
	assert not o.services.Memory.has(f'tree/parents/{dead_child}')

	del held
	result = sweep()
	assert {held_id, parent_id, sibling_id} <= result
	assert kept_id not in result
	assert parent_id not in o.V.__auth__
	assert not o.services.Memory.has(f'tree/parents/{held_id}')
	assert not o.services.Memory.has(f'tree/parents/{sibling_id}')
	assert not o.services.Id.has(parent_id)
	assert auth.can(8, kept[0], 'r')
	assert o.V.p7_kept is kept
	print('P7: one native mark/sweep; tree parent navigation and inherited Auth preserved until final release; dead mappings, reverse edges and policies removed', flush=True)


# Build a legacy ontology entirely through unchanged O and Auth APIs.
# ----------------------------------------------------------------------
def create_legacy():
	kept = o.List([o.T()])
	o.V.p8_kept = kept
	o.services.Auth.set(kept, 8, 'r')

	old = o.T()
	o.V.p8_old = old
	o.services.Auth.set(old, 7, 'rw')
	del o.V.p8_old

	never = o.T()
	o.services.Auth.set(never, 7, 'w')

	print(json.dumps({
		'kept'  : kept.id,
		'child' : kept[0].id,
		'old'   : old.id,
		'proto' : old.__proto__,
		'never' : never.id,
	}), flush=True)


# Preserve the exact old startup behavior as an independent migration oracle.
# ----------------------------------------------------------------------
def inspect_legacy(manifest):
	memory = o.services.Memory
	old = manifest['old']
	assert not memory.has(manifest['proto'])
	assert o.services.Id.has(old)
	assert old in o.V.__auth__
	assert o.services.Entity.exists(manifest['never'])
	assert o.V.p8_kept.id == manifest['kept']
	assert o.services.Auth.can(8, o.V.p8_kept[0], 'r')
	print(json.dumps({'legacy': True}), flush=True)


# A unified collector removes stale metadata and never-rooted survivors.
# ----------------------------------------------------------------------
def verify_migration(manifest):
	kept = o.V.p8_kept

	assert kept.id == manifest['kept']
	assert kept[0].id == manifest['child']
	assert kept[0].parent is kept
	assert o.services.Auth.can(8, kept[0], 'r')

	for identifier in (manifest['old'], manifest['never']):
		assert not o.services.Id.has(identifier)
		assert identifier not in o.V.__auth__
		assert not o.services.Memory.has(f'tree/parents/{identifier}')

	assert not o.services.Memory.has(manifest['proto'])
	assert not list(o.services.Memory.keys('garbage/'))
	assert sweep() == set()
	print(json.dumps({'migrated': True}), flush=True)


# Reopen the native legacy store twice through the same candidate.
# ----------------------------------------------------------------------
def verify_legacy(directory):
	producer = start(directory, 'master-legacy-create')

	try:
		manifest = read(producer)
		finish(producer)
	finally:
		if producer.poll() is None:
			producer.kill()
			producer.communicate(timeout=TIMEOUT)

	encoded = json.dumps(manifest)

	for mode in ('master-legacy-check', 'candidate-legacy', 'candidate-legacy'):
		peer = start(directory, mode, encoded)

		try:
			report = read(peer)
			finish(peer)
			assert report == ({'legacy': True} if mode.startswith('master') else {'migrated': True})
		finally:
			if peer.poll() is None:
				peer.kill()
				peer.communicate(timeout=TIMEOUT)

	print('P8: unified startup/live sweep migrated actual legacy stale IDs and Auth policies, reclaimed never-rooted instance and repeated restart was idempotent', flush=True)


# Preserve stale native views without invoking cache invalidation in GC.
# ----------------------------------------------------------------------
def verify_readonly(directory):
	Node = o.T.extend('P11Node', child=o.F(o.T, default=None))
	left = Node()
	right = Node()
	left.child = right
	right.child = left
	cycle = {left.id, right.id}
	del left, right

	held = Node(child=Node())
	stale = o.List([Node(), Node()])
	dictionary = o.Dict({'a': Node(), 'b': Node()})
	field_id, list_id, dict_id = held.child.id, stale[1].id, dictionary['b'].id

	o.V.p11_held = held
	o.V.p11_list = stale
	o.V.p11_dict = dictionary
	iterator = iter(stale)
	next(iterator)

	peer = start(directory, 'candidate-readonly-mutate')

	try:
		assert read(peer)['mutated']
		finish(peer)
	finally:
		if peer.poll() is None:
			peer.kill()
			peer.communicate(timeout=TIMEOUT)

	assert held.child.id == field_id
	assert stale[1].id == list_id
	assert dictionary['b'].id == dict_id
	cache = o.services.Cache
	before = get_state()
	aliases = set(cache.entities)

	with o.services.Memory.read() as memory:
		records = get_records(memory)
		started = time.perf_counter_ns()
		roots, edges = get_observed_roots(records)
		unreachable = find_unreachable(memory, records, roots, edges)
		elapsed = (time.perf_counter_ns() - started) / 1e6

	assert get_state() == before
	assert set(cache.entities) == aliases
	assert cycle <= unreachable
	assert {field_id, list_id, dict_id}.isdisjoint(unreachable)

	with patch.object(cache, 'invalidate', side_effect=AssertionError('GC must not normalize views')):
		result = sweep(observe=get_observed_roots)

	assert cycle <= result
	assert {field_id, list_id, dict_id}.isdisjoint(result)
	assert held.child.id == field_id
	assert stale[1].id == list_id
	assert dictionary['b'].id == dict_id

	# Normal invalidation remains owned by Cache and the change queue.
	# An old iterator still keeps the independently detached ID alive.
	# --------------------------------------------------------------
	cache.invalidate({held.id, stale.id, dictionary.id})
	assert held.child is None
	assert len(stale) == len(dictionary) == 1

	with patch.object(cache, 'invalidate', side_effect=AssertionError('GC must not normalize views')):
		result = sweep(observe=get_observed_roots)
		assert {field_id, dict_id} <= result
		assert list_id not in result
		assert next(iterator).id == list_id
		iterator.close()
		del iterator
		assert list_id in sweep(observe=get_observed_roots)

	assert o.V.p11_held is held
	assert o.V.p11_list is stale
	assert o.V.p11_dict is dictionary
	print(f'P11: nonmutating runtime graph reclaimed cache-only cycle, conserved stale field/List/Dict and suspended iterator, then reclaimed released IDs; {len(records)} records, {elapsed:.3f} ms observation and mark', flush=True)


# Use the genuine startup path for the negative control; replace only Garbage
# in the isolated candidate, leaving every production source unchanged.
# ----------------------------------------------------------------------
def run(directory, mode, arguments):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	path = os.path.join(directory, 'ontology')

	if mode.startswith('master'):
		o.start(path=path, tree_mode=True if mode == 'master-legacy-create' else None)

		try:
			if mode == 'master-legacy-create':
				create_legacy()
			elif mode == 'master-legacy-check':
				inspect_legacy(json.loads(arguments[0]))
			elif mode == 'master-owner':
				verify_master_owner()
			elif mode == 'master-identity-create':
				Node = o.T.extend('P6Identity', value=int)
				o.V.p6_node = Node(value=91)
				print(json.dumps({'id': o.V.p6_node.id}), flush=True)
			elif mode == 'master-identity-check':
				verify_identity(int(arguments[0]))
			else:
				assert not o.services.Memory.has(arguments[0])
				print(json.dumps({'deleted': True}), flush=True)
		finally:
			o.services.Memory.env.close()
	else:
		garbage = o.services.Garbage

		with patch.object(garbage, 'initialize', partial(initialize, garbage)), patch.object(type(garbage), 'on_instance_link', ignore_edge), patch.object(type(garbage), 'on_instance_unlink', ignore_edge):
			o.start(path=path, tree_mode=True if mode == 'candidate-tree' else None)

			try:
				if mode == 'candidate-cached-boundary':
					verify_cached_boundary()
				elif mode == 'candidate-boundary':
					verify_reader_boundary()
					verify_boundary()
				elif mode == 'candidate-legacy':
					verify_migration(json.loads(arguments[0]))
				elif mode == 'candidate-tree':
					verify_tree()
				elif mode == 'candidate-peer':
					print(json.dumps({'ready': True}), flush=True)
					assert sys.stdin.readline().strip() == 'exit'
				elif mode == 'candidate-readonly':
					verify_readonly(directory)
				elif mode == 'candidate-readonly-mutate':
					o.V.p11_held.child = None
					del o.V.p11_list[1]
					del o.V.p11_dict['b']
					print(json.dumps({'mutated': True}), flush=True)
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

		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p6_identity_') as directory:
			verify_cold_identity(directory)

		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p7_tree_') as directory:
			subprocess.run([sys.executable, __file__, directory, 'candidate-tree'], check=True, timeout=120)

		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p8_legacy_') as directory:
			verify_legacy(directory)

		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p9_boundary_') as directory:
			subprocess.run([sys.executable, __file__, directory, 'candidate-boundary'], check=True, timeout=120)

		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p11_readonly_') as directory:
			subprocess.run([sys.executable, __file__, directory, 'candidate-readonly'], check=True, timeout=120)

		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p13_cached_') as directory:
			subprocess.run([sys.executable, __file__, directory, 'candidate-cached-boundary'], check=True, timeout=120)
