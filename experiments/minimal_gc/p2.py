# ==============================================================================
# MINIMAL GC P2
# ==============================================================================
# Discover native ID obligations at a controlled maintenance checkpoint.
# Distinguish local observation from completeness across independent processes.
# ==============================================================================

import gc
import json
import os
import subprocess
import sys
import tempfile
import time
import weakref

from types import GeneratorType, SimpleNamespace
from unittest.mock import patch

from almasi import o

from p1 import collect, find_unreachable, get_records, ignore_edge


ROOT = 'o.T.V._0'
ITERATORS = tuple({
	type(iter([])), type(reversed([])), type(iter({})), type(iter({}.items())),
	type(iter({}.values())), type(iter(set())), type(reversed({})),
	type(reversed({}.items())), type(reversed({}.values())),
})
EXPERIMENT_TIMEOUT = 60


# Extract matching persistent IDs from native iteration containers.
# ----------------------------------------------------------------------
def get_snapshot_roots(identities):
	roots = None

	if not gc.get_freeze_count():
		roots = set()
		class_code = o.TMeta.__instances__.__code__
		dependants_code = o.T.__dependants__.__code__

		for carrier in gc.get_objects():
			if type(carrier) in ITERATORS:
				for container in gc.get_referents(carrier):
					if type(container) in (list, dict, set):
						roots.update(value for value in container if type(value) is int and value in identities)

						if type(container) is dict:
							roots.update(value for value in container.values() if type(value) is int and value in identities)

			elif isinstance(carrier, o.Selection):
				roots.update(identifier for identifier in carrier.ids if identifier in identities)
			elif type(carrier) is GeneratorType:
				if carrier.gi_code is class_code and carrier.gi_suspended:
					state = carrier.gi_frame.f_locals
					roots.update(o.services.Id.hash(f'{state["cls"].__proto__}.{name}') for name in state['names'])
				elif carrier.gi_code is dependants_code and carrier.gi_suspended:
					# A live LMDB cursor may expose a historical field ID not visible in
					# current storage or any ordinary native iteration container.
					# --------------------------------------------------------------
					roots = None
					break
				elif carrier.gi_running and carrier.gi_code in (class_code, dependants_code):
					roots = None
					break

		if roots is not None:
			roots.intersection_update(identities)

	return roots


# Read the existing strong registry at a quiescent point, without changing it.
# ----------------------------------------------------------------------
def get_cache_roots(identities, incoming=None):
	entities = o.services.Cache.entities
	roots = set()

	for identifier in identities:
		entity = entities.get(identifier)

		if entity is not None:
			internal = 0 if incoming is None else incoming.get(identifier, 0)

			if sys.getrefcount(entity) > 4 + internal or weakref.getweakrefcount(entity):
				roots.add(identifier)

		del entity

	return roots


# Observe the already materialized graph, excluding its own public-slot
# references from external ownership. No wrapper is retained by the result.
# ----------------------------------------------------------------------
def get_cache_edges(identities):
	entities = o.services.Cache.entities
	edges    = {}
	incoming = {}

	for identifier in identities:
		entity = entities.get(identifier)

		if entity is not None:
			fields   = vars(entity)
			children = set()

			for name, value in fields.items():
				if not name.startswith('_') and isinstance(value, o.T):
					child = value.id

					if child in identities and entities.get(child) is value:
						incoming[child] = incoming.get(child, 0) + 1
						children.add(child)

			for name, value in fields['__zone__'].cache.items():
				if type(name) is str and not name.startswith('_') and '.' not in name and type(value) is int:
					children.add(value)

			items = fields.get('__items__', ())
			children.update(items)

			if type(items) is dict:
				children.update(items.values())

			edges[identifier] = children & identities

	return edges, incoming


# Combine persistent roots, outstanding snapshots and observed native views.
# This is an experimental graph-mode census, not a universal root contract.
# ----------------------------------------------------------------------
def get_observed_roots(records):
	identities       = set(records)
	edges, incoming = get_cache_edges(identities)
	snapshots       = get_snapshot_roots(identities)
	roots           = None if snapshots is None else snapshots | get_cache_roots(identities, incoming)

	return roots, edges


# Compute the same persistent closure as P1 without deleting anything.
# ----------------------------------------------------------------------
def get_unreachable(records, roots):
	with o.services.Memory.read() as memory:
		result = find_unreachable(memory, records, roots)

	return result


# Observe current records and existing local Python obligations separately.
# ----------------------------------------------------------------------
def get_roots():
	with o.services.Memory.read() as memory:
		identities = set(get_records(memory))

	snapshots = get_snapshot_roots(identities)
	roots = None if snapshots is None else snapshots | get_cache_roots(identities)

	return roots


# Confirm one native carrier observation works for several ID representations.
# ----------------------------------------------------------------------
def verify_snapshots():
	Model = o.T.extend('P2Snapshot', value=int)
	first = Model(value=1)
	lost = Model(value=2)
	identifier = lost.id
	holder = o.List([first, lost])
	iterator = iter(holder)
	assert next(iterator) is first
	del holder[1]
	del lost

	assert identifier in get_roots()
	assert identifier not in get_cache_roots({identifier})
	assert next(iterator).id == identifier
	iterator.close()
	del iterator
	assert identifier not in get_roots()

	key = Model(value=3)
	value = Model(value=4)
	dictionary = o.Dict({key: value})
	# Generator suspension occurs after the first pair; use a second pair.
	other = Model(value=5)
	dictionary[other] = other
	iterator = dictionary.items()
	assert next(iterator)[0] is key
	del dictionary[key]
	del dictionary[other]
	other_id = other.id
	del key, value, other
	assert other_id in get_snapshot_roots({other_id})
	assert next(iterator)[0].id == other_id
	iterator.close()
	del iterator
	assert other_id not in get_snapshot_roots({other_id})

	selection = o.Selection([Model(value=6), Model(value=7)])
	identities = set(selection.ids)
	iterator = selection.ids
	del selection
	assert identities <= get_snapshot_roots(identities)
	assert set(iterator) == identities
	del iterator
	assert not get_snapshot_roots(identities)

	# The ranked Q representation is a native ID -> float map. This tests
	# the carrier symmetry, not Q integration or a modified Q class.
	# --------------------------------------------------------------
	ranked = {identifier: 0.9 for identifier in identities}
	iterator = iter(ranked.items())
	del ranked
	assert identities <= get_snapshot_roots(identities)
	assert {identifier for identifier, score in iterator} == identities
	del iterator
	assert not get_snapshot_roots(identities)

	Enumerated = o.T.extend('P2Enumeration', value=int)
	left = Enumerated(value=8)
	right = Enumerated(value=9)
	identities = {left.id, right.id}
	del left, right
	iterator = iter(Enumerated)
	observed = next(iterator).id
	assert identities <= get_snapshot_roots(identities)
	assert next(iterator).id in identities - {observed}
	iterator.close()
	del iterator
	assert not get_snapshot_roots(identities)

	owner = Model(value=10)
	dependants = owner.__dependants__()
	next(dependants)
	assert get_snapshot_roots({owner.id}) is None
	dependants.close()
	assert get_snapshot_roots({owner.id}) is not None

	gc.freeze()

	try:
		assert get_snapshot_roots({owner.id}) is None
	finally:
		gc.unfreeze()

	print('P2 native carriers: List, Dict, Selection iterator, ranked map, class enumeration; LMDB cursor/frozen heap defer', flush=True)


# A joining peer must not perform the exclusive-startup sweep.
# ----------------------------------------------------------------------
def ignore_collection(self):
	return None


# Independently hold a wrapper and a detached native List snapshot.
# ----------------------------------------------------------------------
def run_peer(directory, wrapper_id, holder_id, snapshot_id):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)

	with patch.object(type(o.services.Garbage), 'collect', ignore_collection), patch.object(type(o.services.Garbage), 'on_instance_link', ignore_edge), patch.object(type(o.services.Garbage), 'on_instance_unlink', ignore_edge):
		o.start(path=os.path.join(directory, 'ontology'))
		memory = o.services.Memory

		try:
			wrapper = o.services.Entity.get(wrapper_id)
			holder = o.services.Entity.get(holder_id)
			iterator = iter(holder)
			next(iterator)
			del holder[1]

			print(json.dumps(sorted(get_roots())), flush=True)
			assert sys.stdin.readline().strip() == 'release'
			assert wrapper.id == wrapper_id
			assert next(iterator).id == snapshot_id
			iterator.close()
			del wrapper, iterator
			print(json.dumps(sorted(get_roots())), flush=True)
			assert sys.stdin.readline().strip() == 'exit'
		finally:
			memory.env.close()


# Prove local disk and Cache cannot distinguish an unreported peer obligation.
# ----------------------------------------------------------------------
def verify_peer(directory):
	Model = o.T.extend('P2Peer', value=int)
	wrapper = Model(value=11)
	snapshot = Model(value=12)
	holder = o.List([Model(value=13), snapshot])
	o.V.p2_holder = holder
	wrapper_id, snapshot_id = wrapper.id, snapshot.id
	del wrapper, snapshot
	targets = {wrapper_id, snapshot_id}
	peer = subprocess.Popen(
		[sys.executable, __file__, directory, str(wrapper_id), str(holder.id), str(snapshot_id)],
		stdin  = subprocess.PIPE,
		stdout = subprocess.PIPE,
		stderr = subprocess.PIPE,
		text   = True,
	)

	try:
		held = set(json.loads(peer.stdout.readline()))
		assert targets <= held

		with o.services.Memory.read() as memory:
			before = dict(memory.items())
			records = get_records(memory)

		local = get_roots()
		assert targets.isdisjoint(local)
		assert targets <= get_unreachable(records, local)
		assert targets.isdisjoint(get_unreachable(records, local | held))
		peer.stdin.write('release\n')
		peer.stdin.flush()
		released = set(json.loads(peer.stdout.readline()))

		with o.services.Memory.read() as memory:
			assert dict(memory.items()) == before

		assert get_roots() == local
		assert targets.isdisjoint(released)
		assert targets <= get_unreachable(records, local | released)
		peer.stdin.write('exit\n')
		peer.stdin.flush()
		_, errors = peer.communicate(timeout=EXPERIMENT_TIMEOUT)
		assert peer.returncode == 0, errors
	finally:
		if peer.poll() is None:
			peer.kill()
			peer.communicate(timeout=EXPERIMENT_TIMEOUT)

	print('P2 peer: same disk/local roots, different remote promises; complete cooperative root union distinguishes both states', flush=True)


# Run each topology-independent checkpoint in a fresh process and directory.
# ----------------------------------------------------------------------
def verify(directory):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)

	with patch.object(type(o.services.Garbage), 'collect', collect), patch.object(type(o.services.Garbage), 'on_instance_link', ignore_edge), patch.object(type(o.services.Garbage), 'on_instance_unlink', ignore_edge):
		o.start(path=os.path.join(directory, 'ontology'))

		try:
			verify_snapshots()
			verify_peer(directory)
			started = time.perf_counter_ns()
			roots = get_roots()
			elapsed = (time.perf_counter_ns() - started) / 1e6
			assert roots is not None
			print(f'P2 checkpoint census: {elapsed:.3f} ms; {len(roots)} conservative local roots; zero mutation hooks added', flush=True)
		finally:
			o.services.Memory.env.close()


if __name__ == '__main__':
	if len(sys.argv) == 5:
		run_peer(sys.argv[1], *map(int, sys.argv[2:]))
	elif len(sys.argv) == 2:
		verify(sys.argv[1])
	else:
		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p2_') as directory:
			subprocess.run([sys.executable, __file__, directory], check=True, timeout=120)
