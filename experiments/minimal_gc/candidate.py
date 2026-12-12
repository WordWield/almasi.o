# ==============================================================================
# MINIMAL GC MASTER CANDIDATE
# ==============================================================================
# PURPOSE:
# Verify the isolated master-derived identity-union candidate against master.
# RESPONSIBILITY BOUNDARIES:
# Owns: Exact patch application, P14 conservation and paired measurement.
# Delegates: Native eviction, persistent graph and rollback to the pinned O.
# ==============================================================================

import json
import os
import runpy
import shutil
import statistics
import subprocess
import sys
import tempfile
import weakref

from functools import partial
from unittest.mock import patch
from threading import Event, Thread
from types     import SimpleNamespace

PREFIX  = 'garbage/retained/'
COUNTS  = 'garbage/counts/'
SIZE    = 1000
ROUNDS  = 3
TIMEOUT = 60


# Return committed obligations, not the local Zone cache.
# ----------------------------------------------------------------------
def get_rows(o):
	with o.services.Memory.read() as memory:
		rows = dict(memory.items(PREFIX))
		assert not list(memory.items(COUNTS))

	return rows


# Read a canonical hot hit while the collector owns the writer.
# ----------------------------------------------------------------------
def acquire(o, identifier, ready, release, observed):
	node = o.services.Entity.get(identifier)
	observed.append(node)
	ready.set()
	assert release.wait(TIMEOUT)


# Acquire an evicted identity through the ordinary cold resolution path.
# ----------------------------------------------------------------------
def acquire_cold(o, identifier, started, finished, observed):
	started.set()

	try:
		observed.append(o.services.Entity.get(identifier))
	except (AttributeError, LookupError) as error:
		observed.append(error)
	finally:
		finished.set()


# Freeze a collector interleaving after atomic alias removal and before commit.
# The actual cold lookup must wait behind the existing LMDB writer.
# ----------------------------------------------------------------------
def verify_cold(o, Node):
	memory     = o.services.Memory
	garbage    = o.services.Garbage
	node       = Node(value=41)
	identifier = node.id
	proto      = node.__proto__
	del node

	started  = Event()
	finished = Event()
	observed = []
	worker   = Thread(target=acquire_cold, args=(o, identifier, started, finished, observed))
	evict    = garbage._get_eviction()

	with memory.write():
		released = evict(o.services.Cache.entities, identifier, proto)
		assert released
		del released
		worker.start()

		assert started.wait(TIMEOUT)
		assert not finished.wait(0.05)
		assert identifier in garbage.collect()
		assert not memory.has(proto)

	worker.join(TIMEOUT)
	assert not worker.is_alive()
	assert len(observed) == 1
	assert observed[0] is o.Undefined or isinstance(observed[0], (AttributeError, LookupError))
	assert identifier not in o.services.Cache.entities
	assert not memory.has(proto)


# Count actual retained-row writes rather than infer them from row equality.
# ----------------------------------------------------------------------
def observe_publication(original, writes, batch, key, value, owner_id):
	if isinstance(key, str) and key.startswith(PREFIX):
		writes.append(key)

	original(batch, key, value, owner_id)


# Already protected identities require no extra persistent snapshot publication.
# ----------------------------------------------------------------------
def verify_publication(o, node, holder):
	memory = o.services.Memory
	writes = []
	before = get_rows(o)

	with memory.write() as batch:
		batch_type = type(batch)

	with patch.object(batch_type, 'set', autospec=True, side_effect=partial(observe_publication, batch_type.set, writes)):
		selection = o.Selection(node, holder)
		assert set(selection.ids) == {node.id, holder.id}

	assert not writes, writes
	assert get_rows(o) == before
	print('Candidate: overlapping native snapshots create zero additional durable retention writes', flush=True)


# Exercise actual snapshot publication, ordinary cache hits and rollback.
# ----------------------------------------------------------------------
def verify(o):
	memory  = o.services.Memory
	garbage = o.services.Garbage
	Node    = o.T.extend('P14Node', value=int)
	node    = Node(value=17)
	id      = node.id
	proto   = node.__proto__
	holder  = o.List([Node(value=11), node])

	o.V.holder = holder
	iterator = iter(holder)
	assert next(iterator).value == 11
	del holder[1]

	rows = get_rows(o)
	assert sum(id in ids for ids in rows.values()) == 1
	verify_publication(o, node, holder)

	txid = memory.env.info()['last_txnid']

	for _ in range(1000):
		assert o.services.Entity.get(id) is node

	assert memory.env.info()['last_txnid'] == txid

	ready    = Event()
	release  = Event()
	observed = []
	worker   = Thread(target=acquire, args=(o, id, ready, release, observed))

	with memory.write():
		worker.start()

		try:
			assert ready.wait(TIMEOUT)
			assert observed[0] is node
			del node
			assert id not in garbage.collect()
		finally:
			release.set()
			worker.join(TIMEOUT)

	assert not worker.is_alive()
	observed.clear()

	# After native cache eviction the old iterator still owns the ID.
	# --------------------------------------------------------------
	assert id not in garbage.collect()
	assert id not in o.services.Cache.entities
	assert memory.has(proto)
	assert next(iterator).id == id
	iterator.close()
	del iterator

	assert id in garbage.collect()
	assert not memory.has(proto)
	assert not any(id in ids for ids in get_rows(o).values())

	# A cold materialization surviving rollback must retain its old record.
	# No application birth may survive the same rollback.
	# --------------------------------------------------------------
	node = Node(value=29)
	id, proto = node.id, node.__proto__
	evict = garbage._get_eviction()
	del node

	with memory.write():
		released = evict(o.services.Cache.entities, id, proto)
		assert released
		del released

		# Retire the old obligation while retaining the committed entity.
		for key, ids in list(memory.items(PREFIX)):
			if key.endswith(f'/{id}'):
				memory.unset(key, ())

	assert id not in o.services.Cache.entities
	assert not any(key.endswith(f'/{id}') for key in get_rows(o))

	try:
		with memory.write():
			node = o.services.Entity.get(id)
			node.value = 91
			born = Node(value=83)
			born_id, born_proto = born.id, born.__proto__
			selection = o.Selection(node, born)
			raise RuntimeError('P14 rollback')
	except RuntimeError as error:
		assert str(error) == 'P14 rollback'

	assert node.value == 29
	assert o.services.Entity.get(id) is node
	assert not memory.has(born_proto)
	assert born_id not in o.services.Cache.entities
	assert any(key.endswith(f'/{id}') and ids == [id] for key, ids in get_rows(o).items())
	assert not any(born_id in ids for ids in get_rows(o).values())
	assert id in set(selection.ids)
	assert id not in garbage.collect()
	del node, selection, born

	assert id in garbage.collect()
	verify_cold(o, Node)
	assert not list(memory.items(COUNTS))
	print('Candidate: canonical hot hits without commits, native snapshot survives cache eviction, release reclaims, escaped cold ownership survives rollback, aborted birth removed, cold acquisition excluded through deletion commit', flush=True)


# Observe a successful acquisition triggered by an outgoing native finalizer.
# ----------------------------------------------------------------------
def capture(o, identifier, observed):
	observed.append(o.services.Entity.get(identifier))


# Reenter the real deletion operation once, before its original LMDB call.
# ----------------------------------------------------------------------
def acquire_during_unset(original, o, identifier, target, observed, batch, key, owner_id):
	if key == target and not observed:
		capture(o, identifier, observed)

	original(batch, key, owner_id)


# Verify outgoing and late reentry without a global execution gate.
# ----------------------------------------------------------------------
def verify_reentry(o):
	garbage = o.services.Garbage
	memory  = o.services.Memory
	Node    = o.T.extend('P14Reentry', value=int)
	node    = Node(value=23)
	id      = node.id
	proto   = node.__proto__
	observed = []
	holder   = set()

	weakref.finalize(holder, capture, o, id, observed)
	object.__setattr__(node, '_outgoing', holder)
	del holder, node

	assert id not in garbage.collect()
	assert len(observed) == 1
	assert observed[0].id == id and observed[0].value == 23
	assert o.services.Entity.get(id) is observed[0]
	observed.clear()
	assert id in garbage.collect()
	assert not memory.has(proto)

	for phase in ('row', 'record'):
		node = Node(value=31)
		id, proto = node.id, node.__proto__
		target = next(key for key, ids in get_rows(o).items() if ids == [id]) if phase == 'row' else proto
		del node

		with memory.write() as batch:
			batch_type = type(batch)

		original = batch_type.unset
		aborted  = False

		with patch.object(batch_type, 'unset', autospec=True, side_effect=partial(acquire_during_unset, original, o, id, target, observed)):
			try:
				garbage.collect()
			except RuntimeError as error:
				aborted = str(error) == 'Transaction aborted after an earlier failure'

		assert aborted, phase
		assert len(observed) == 1 and observed[0].id == id
		assert observed[0].value == 31
		assert memory.has(proto)
		assert o.services.Entity.get(id) is observed[0]
		assert o.services.Cache.entities[proto] is observed[0]
		assert any(ids == [id] for ids in get_rows(o).values())
		assert id not in garbage.collect()

		observed.clear()
		assert id in garbage.collect()
		assert not memory.has(proto)

	print('Candidate: outgoing finalizer rematerialization and late same-writer acquisition during row retirement and marker deletion conserved through rollback; eventual reclamation', flush=True)


# Release cached field cycles without replacing externally reachable wrappers.
# ----------------------------------------------------------------------
def verify_cycles(o):
	if not o.TREE_MODE:
		Node  = o.T.extend('P14Cycle', child=o.F(o.T, default=None))
		left  = Node()
		right = Node()
		left.child  = right
		right.child = left
		dead = {left.id, right.id}
		assert left.child is right and right.child is left
		del left, right

		held  = Node()
		other = Node()
		held.child  = other
		other.child = held
		live = {held.id, other.id}
		assert held.child is other and other.child is held

		removed = o.services.Garbage.collect()
		assert dead <= removed
		assert live.isdisjoint(removed)
		assert held.child is other and other.child is held
		assert o.services.Entity.get(held.id) is held

		del held, other
		assert live <= o.services.Garbage.collect()
		assert all(not o.services.Memory.has(f'ids/{identifier}') for identifier in dead | live)
		print('Candidate: native cached field cycles reclaimed through existing Cache.invalidate, live cycle canonical, eventual reclamation', flush=True)


# Hold a remote identity and native snapshot while a peer collects.
# ----------------------------------------------------------------------
def hold_peer(o):
	Node = o.T.extend('P14Peer', value=int)
	node = Node(value=61)
	pending = Node(value=62)
	holder  = o.List([Node(value=63), pending])
	o.V.peer_holder = holder
	iterator = iter(holder)
	assert next(iterator).value == 63
	del holder[1]
	identifier = pending.id
	del pending
	print(json.dumps([node.id, identifier]), flush=True)
	assert sys.stdin.readline().strip() == 'verify'
	assert node.value == 61
	assert next(iterator).id == identifier
	iterator.close()
	del iterator, node
	o.services.Garbage.collect()
	o.services.Garbage.collect()
	print('released', flush=True)
	assert sys.stdin.readline().strip() == 'exit'


# Check another process's published obligations through independent storage.
# ----------------------------------------------------------------------
def verify_peer(o, identifiers, phase):
	memory = o.services.Memory
	ids    = set(identifiers)
	rows   = get_rows(o)

	if phase == 'held':
		assert ids <= {identifier for values in rows.values() for identifier in values}
		assert ids.isdisjoint(o.services.Garbage.collect())
		assert all(memory.has(f'ids/{identifier}') for identifier in ids)
	else:
		o.services.Garbage.collect()
		assert all(not memory.has(f'ids/{identifier}') for identifier in ids)

	print(phase, flush=True)


# Run a single actual O runtime on its selected isolated library.
# ----------------------------------------------------------------------
def run(mode, directory, topology, library, arguments):
	o = __import__('almasi', fromlist=['o']).o

	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start(path=os.path.join(directory, 'ontology'), tree_mode=topology == 'tree')
	o.Timer.enabled = False
	memory = o.services.Memory

	try:
		if mode == 'verify':
			verify(o)
			verify_reentry(o)
			verify_cycles(o)
		elif mode == 'peer':
			hold_peer(o)
		elif mode == 'inspect':
			verify_peer(o, json.loads(arguments[0]), arguments[1])
		else:
			performance = runpy.run_path(os.path.join(library, 'almasi.o/root/tests/_test_performance.py'))['TestPerformance']
			result = performance.test_performance(SIZE, 'expanded', quiet=True)
			with memory.read() as batch:
				result['retained_rows'] = sum(1 for _ in batch.keys(PREFIX))
				result['count_rows']    = sum(1 for _ in batch.keys(COUNTS))
				result['legacy_rows']   = sum(1 for _ in batch.keys('garbage/refcounts/'))
			print(json.dumps(result))
	finally:
		o.services.ObjectChangeQueue.__flush__()
		memory.env.close()


# Launch a child with the actual frozen or projected library and same Core.
# ----------------------------------------------------------------------
def execute(library, mode, directory, topology, *arguments):
	env = dict(os.environ, ALMASI_PATH=library)
	result = subprocess.run(
		[sys.executable, __file__, mode, directory, topology, library, *arguments],
		env            = env,
		capture_output = True,
		text           = True,
		timeout        = 120,
	)

	if result.returncode:
		print(result.stdout + result.stderr, flush=True)
		result.check_returncode()

	return result.stdout


# Verify independent process retention and eventual reclamation.
# ----------------------------------------------------------------------
def verify_processes(library, directory):
	env  = dict(os.environ, ALMASI_PATH=library)
	peer = subprocess.Popen(
		[sys.executable, __file__, 'peer', directory, 'graph', library],
		env    = env,
		stdin  = subprocess.PIPE,
		stdout = subprocess.PIPE,
		text   = True,
	)

	try:
		line = peer.stdout.readline()
		ids  = json.loads(line)
		print(execute(library, 'inspect', directory, 'graph', json.dumps(ids), 'held'), flush=True)
		peer.stdin.write('verify\n')
		peer.stdin.flush()
		assert peer.stdout.readline().strip() == 'released'
		print(execute(library, 'inspect', directory, 'graph', json.dumps(ids), 'released'), flush=True)
		peer.stdin.write('exit\n')
		peer.stdin.flush()
		assert peer.wait(TIMEOUT) == 0
	finally:
		if peer.poll() is None:
			peer.kill()
			peer.communicate(timeout=TIMEOUT)


# Verify the exact master-derived source projection and compare with master.
# ----------------------------------------------------------------------
def compare(master, core):
	with tempfile.TemporaryDirectory(prefix='o_gc_candidate_') as directory:
		libraries = {'master': os.path.join(directory, 'master'), 'candidate': os.path.join(directory, 'candidate')}

		for library in libraries.values():
			os.makedirs(library)
			shutil.copytree(master, os.path.join(library, 'almasi.o'))
			os.symlink(core, os.path.join(library, 'almasi.a'))

		candidate = libraries['candidate']
		patches   = os.path.dirname(__file__)
		project   = os.path.join(candidate, 'almasi.o')

		for name in ('candidate.core.patch', 'candidate.carriers.patch'):
			path = os.path.join(patches, name)
			subprocess.run(['git', 'apply', '--check', path], cwd=project, check=True)
			subprocess.run(['git', 'apply', '--numstat', path], cwd=project, check=True)
			subprocess.run(['git', 'apply', path], cwd=project, check=True)

		native = subprocess.run(
			[sys.executable, '-u', os.path.join(project, 'root/test.py')],
			env     = dict(os.environ, ALMASI_PATH=candidate),
			timeout = 180,
		)
		native.check_returncode()

		for topology in ('graph', 'tree'):
			with tempfile.TemporaryDirectory(prefix='o_gc_verify_') as store:
				print(execute(candidate, 'verify', store, topology), flush=True)

		with tempfile.TemporaryDirectory(prefix='o_gc_peer_') as store:
			verify_processes(candidate, store)

		for topology in ('graph', 'tree'):
			samples = {name: [] for name in libraries}

			for index in range(ROUNDS):
				order = tuple(libraries) if index % 2 == 0 else tuple(reversed(libraries))

				for name in order:
					with tempfile.TemporaryDirectory(prefix='o_gc_perf_') as store:
						result = json.loads(execute(libraries[name], 'measure', store, topology).strip().splitlines()[-1])
						samples[name].append(result)
						print('Candidate sample', topology, index, name, result, flush=True)

			for operation in samples['master'][0]:
				before = statistics.median(row[operation] for row in samples['master'])
				after  = statistics.median(row[operation] for row in samples['candidate'])
				delta  = (after / before - 1) * 100 if before else None
				print(f'Candidate | {topology} | {operation} | {before:.6f} | {after:.6f} | {delta}', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 3:
		compare(*sys.argv[1:])
	else:
		run(*sys.argv[1:5], sys.argv[5:])
