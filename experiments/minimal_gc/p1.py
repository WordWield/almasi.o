# ==============================================================================
# MINIMAL GC: P1
# ==============================================================================
# Measure removing recursive reference accounting without touching primitives.
# Compare exclusive-startup reachability and expose remaining live obligations.
# ==============================================================================

import gc
import json
import os
import re
import runpy
import statistics
import subprocess
import sys
import tempfile

from functools      import partial
from types          import SimpleNamespace
from unittest.mock  import patch
from weakref        import WeakValueDictionary

from almasi import o


SIZE = 1000
ROUNDS = 3
ROOT = 'o.T.V._0'
BENCHMARK = os.path.realpath(os.path.join(os.path.dirname(__file__), '../../root/tests/_test_performance.py'))


# Remove per-edge accounting, preserving the existing call boundary.
# ----------------------------------------------------------------------
def ignore_edge(self, instance):
	return None


# Enumerate exactly the instance records, not class definitions.
# ----------------------------------------------------------------------
def get_records(memory):
	return {
		int(key[4:]): proto
		for key, proto in memory.items('ids/')
		if re.fullmatch(r'_[0-9]+', proto.rsplit('.', 1)[-1])
	}


# Read both native collection encodings as holding-edge sequences.
# ----------------------------------------------------------------------
def get_edges(memory, identifier, proto):
	prefix = f'{proto}.'

	for key, value in memory.items(prefix):
		name = key[len(prefix):]

		if name == '__items__':
			if isinstance(value, bytes):
				assert len(value) % 8 == 0

				for offset in range(0, len(value), 8):
					yield int.from_bytes(value[offset:offset + 8], 'little')
			elif isinstance(value, dict):
				yield from value
				yield from value.values()
			elif isinstance(value, list):
				yield from value
			else:
				raise TypeError(f'Unknown collection encoding: {proto}')
		elif not name.startswith('_') and '.' not in name:
			assert type(value) is int, key
			yield value


# Compute one persistent closure; only live runtime roots need ancestry.
# ----------------------------------------------------------------------
def find_unreachable(memory, records, roots, observed=None):
	pending = list(roots)
	marked  = set()

	for identifier in roots:
		parent = memory.get(f'tree/parents/{identifier}', None)

		while parent is not None:
			pending.append(parent)
			parent = memory.get(f'tree/parents/{parent}', None)

	if memory.has(ROOT):
		pending.append(o.services.Id.hash(ROOT))

	while pending:
		identifier = pending.pop()

		if identifier not in marked:
			assert identifier in records and memory.has(records[identifier]), identifier
			marked.add(identifier)
			pending.extend(get_edges(memory, identifier, records[identifier]))

			if observed is not None:
				pending.extend(observed.get(identifier, ()))

	return records.keys() - marked


# Remove instance facts, existing aliases and associated nonholding metadata.
# The surrounding Memory transaction owns rollback for both disk and Cache.
# ----------------------------------------------------------------------
def delete_records(memory, records, identifiers):
	cache = o.services.Cache

	for identifier in identifiers:
		proto  = records[identifier]
		entity = cache.entities.get(identifier)

		if entity is not None:
			cache.unregister(entity)

		memory.unset(proto, (identifier, o.services.Id.hash(proto.rsplit('.', 1)[0])))
		memory.unset_all(f'{proto}.', identifier)
		o.services.Id.unset(identifier)
		memory.unset(f'tree/parents/{identifier}', identifier)
		memory.unset(f'{ROOT}.__auth__/{identifier}', identifier)


# Startup has no live runtime roots after exclusive lifetime admission.
# ----------------------------------------------------------------------
def collect(self):
	with o.services.Memory.write() as memory:
		records = get_records(memory)
		assert memory.has(ROOT) or not records
		delete_records(memory, records, find_unreachable(memory, records, set()))
		memory.unset_all('garbage/', ())


# Let native Python lifetime own the same canonical aliases in this experiment.
# ----------------------------------------------------------------------
def initialize_weak_cache(initialize):
	initialize()
	o.services.Cache.entities = WeakValueDictionary()


# Verify which obligations disappear with the strong cache, and which remain.
# ----------------------------------------------------------------------
def verify_weak_cache(directory):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	cache = o.services.Cache

	with patch.object(cache, 'initialize', partial(initialize_weak_cache, cache.initialize)), patch.object(type(o.services.Garbage), 'on_instance_link', ignore_edge), patch.object(type(o.services.Garbage), 'on_instance_unlink', ignore_edge):
		o.start(path=os.path.join(directory, 'ontology'))

		try:
			Node = o.T.extend('P12Node', child=o.F(o.T, default=None))
			held = Node()
			left = Node()
			right = Node()
			left.child = right
			right.child = left
			cycle = {left.id, right.id}
			del left, right

			pending = Node()
			pending_id = pending.id
			proto = pending.__proto__
			holder = o.List([Node(), pending])
			iterator = iter(holder)
			next(iterator)
			del holder[1]
			del pending
			gc.collect()

			assert cycle.isdisjoint(cache.entities)
			assert cache.entities[held.id] is held
			assert cache.entities[held.__proto__] is held
			assert o.services.Entity.get(held.id) is held

			# An ID-only iterator still promises an entity after its wrapper
			# has been reclaimed by Python. Weak-cache membership alone
			# cannot authorize persistent deletion.
			# --------------------------------------------------------------
			assert pending_id not in cache.entities
			assert proto not in cache.entities
			assert o.services.Memory.has(proto)

			with o.services.Memory.read() as memory:
				records = get_records(memory)
				assert pending_id in find_unreachable(memory, records, {held.id, holder.id})

			assert next(iterator).id == pending_id
			iterator.close()
			print('P12: native weak aliases released cache-only cycles and preserved held identity, but a suspended iterator promised an ID absent from the weak registry')
		finally:
			o.services.Memory.env.close()


# Measure actual native operations with only the existing GC hooks replaced.
# ----------------------------------------------------------------------
def measure(directory, topology, mode):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	cache = o.services.Cache

	if mode == 'weak_cache':
		with patch.object(cache, 'initialize', partial(initialize_weak_cache, cache.initialize)):
			o.start(path=os.path.join(directory, 'ontology'), tree_mode=topology == 'tree')
	else:
		o.start(path=os.path.join(directory, 'ontology'), tree_mode=topology == 'tree')

	o.Timer.enabled = False
	performance = runpy.run_path(BENCHMARK)['TestPerformance']

	try:
		if mode == 'baseline':
			result = performance.test_performance(SIZE, 'expanded', quiet=True)
		else:
			with patch.object(type(o.services.Garbage), 'on_instance_link', ignore_edge), patch.object(type(o.services.Garbage), 'on_instance_unlink', ignore_edge):
				metadata = dict(o.services.Memory.items('garbage/'))
				result = performance.test_performance(SIZE, 'expanded', quiet=True)
				assert dict(o.services.Memory.items('garbage/')) == metadata

		print(json.dumps(result))
	finally:
		o.services.Memory.env.close()


# Create and independently reopen a real graph/tree under the service-only candidate.
# ----------------------------------------------------------------------
def verify(directory, topology, stage):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)

	with patch.object(type(o.services.Garbage), 'collect', collect), patch.object(type(o.services.Garbage), 'on_instance_link', ignore_edge), patch.object(type(o.services.Garbage), 'on_instance_unlink', ignore_edge):
		o.start(path=os.path.join(directory, 'ontology'), tree_mode=topology == 'tree')
		memory = o.services.Memory
		manifest = os.path.join(directory, 'manifest.json')

		try:
			if stage == 'create':
				Node = o.T.extend('P1Node', value=int)
				kept = Node(value=81)
				items = o.List([kept])
				dictionary = o.Dict({'key': Node(value=17)})
				o.V.items = items
				o.V.dictionary = dictionary

				if topology == 'graph':
					items.append(kept)

				lost = o.List([Node(value=23)])
				lost_ids = {lost.id, lost[0].id}
				o.V.lost = lost
				del o.V.lost

				if topology == 'graph':
					left = o.List([])
					right = o.List([left])
					left.append(right)
					lost_ids.update((left.id, right.id))

				# The old native list iterator holds a detached ID without a wrapper reference.
				pending = Node(value=39)
				pending_id = pending.id
				holder = o.List([Node(value=1), pending])
				o.V.holder = holder
				iterator = iter(holder)
				assert next(iterator).value == 1
				del holder[1]
				del pending

				with memory.read() as read:
					before = dict(read.items())

				aliases = set(o.services.Cache.entities)
				count = sys.getrefcount(o.services.Cache.entities[pending_id])
				assert pending_id not in set(get_edges(memory, holder.id, holder.__proto__))
				assert next(iterator).id == pending_id
				iterator.close()

				with memory.read() as read:
					assert dict(read.items()) == before

				assert set(o.services.Cache.entities) == aliases
				assert sys.getrefcount(o.services.Cache.entities[pending_id]) == count
				lost_ids.add(pending_id)

				# Independent expected roots are built from the actual retained graph.
				with memory.read() as read:
					records = get_records(read)
					expected = set(records) - lost_ids

				with open(manifest, 'w', encoding='utf-8') as stream:
					json.dump({'kept': kept.id, 'lost': sorted(lost_ids), 'before': sorted(records), 'expected_upper': sorted(expected)}, stream)

				assert not list(memory.keys('garbage/'))
				print(f'{topology}: unchanged native iterator witness; persisted graph and cache membership/refcount unchanged after last promise releases')
			else:
				with open(manifest, encoding='utf-8') as stream:
					ids = json.load(stream)

				with memory.read() as read:
					records = get_records(read)

				assert set(ids['lost']).isdisjoint(records)
				assert set(records) <= set(ids['expected_upper'])
				assert o.V.items[0].id == ids['kept']
				assert o.V.items[0].value == 81
				assert o.V.dictionary['key'].value == 17
				assert o.V.holder[0].value == 1
				assert not list(memory.keys('garbage/'))

				if topology == 'tree':
					assert o.V.items[0].parent is o.V.items
					assert all(not memory.has(f'tree/parents/{identifier}') for identifier in ids['lost'])
				else:
					assert o.V.items[0] is o.V.items[1]

				print(f'{topology}: exclusive startup removed {len(ids["before"])-len(records)} records; retained graph, keys, identities and parent relation verified')
		finally:
			memory.env.close()


# Run isolated native processes; no ontology directory survives a scenario.
# ----------------------------------------------------------------------
def run_child(*args):
	result = subprocess.run(
		[sys.executable, __file__, *args],
		capture_output = True,
		text           = True,
		check          = True,
		timeout        = 120,
	)

	return result.stdout


if __name__ == '__main__':
	if len(sys.argv) == 5:
		action, directory, topology, mode = sys.argv[1:]

		if action == 'measure':
			measure(directory, topology, mode)
		elif action == 'weak':
			verify_weak_cache(directory)
		else:
			verify(directory, topology, mode)
	else:
		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p12_weak_') as directory:
			print(run_child('weak', directory, 'graph', 'verify'), flush=True)

		for topology in ('graph', 'tree'):
			with tempfile.TemporaryDirectory(prefix='o_minimal_gc_correctness_') as directory:
				print(run_child('verify', directory, topology, 'create'), flush=True)
				print(run_child('verify', directory, topology, 'verify'), flush=True)

			samples = {'baseline': [], 'no_accounting': [], 'weak_cache': []}

			for round_index in range(ROUNDS):
				order = tuple(samples) if round_index % 2 == 0 else tuple(reversed(samples))

				for mode in order:
					with tempfile.TemporaryDirectory(prefix='o_minimal_gc_performance_') as directory:
						result = json.loads(run_child('measure', directory, topology, mode).strip().splitlines()[-1])
						samples[mode].append(result)
						print(topology, round_index, mode, result, flush=True)

			print(f'{topology}: median us/op; {ROUNDS} alternating rounds, {SIZE} iterations; Timer disabled')

			for operation in samples['baseline'][0]:
				before = statistics.median(run[operation] for run in samples['baseline'])
				after  = statistics.median(run[operation] for run in samples['no_accounting'])
				print(f'| {topology} | {operation} | {before:.3f} | {after:.3f} | {(after / before - 1) * 100:+.1f}% |')
				weak = statistics.median(run[operation] for run in samples['weak_cache'])
				print(f'P12 | {topology} | {operation} | strong {after:.3f} | weak {weak:.3f} | {(weak / after - 1) * 100:+.1f}% |')
