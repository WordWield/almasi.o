import json
import sys
import subprocess
import tempfile

from functools     import partial
from statistics    import median
from time          import perf_counter_ns
from unittest.mock import patch

from almasi import o

from multiprocess_write_consistency import TIMEOUT, start

UNDEFINED = o.Undefined
GROUP_SIZE = 20
GROUP_COUNT = 5


# Replace index construction only in an isolated runtime copy.
# ----------------------------------------------------------------------
def apply_candidate(path):
	with open(path) as file:
		source = file.read()

	before = """		for key_id in items:
			key_ids[self._key_id(o.services.Entity.get(key_id))] = key_id
"""
	after = """		with o.services.Memory.read() as memory:
			for key_id in items:
				proto = o.services.Memory.get(f'ids/{key_id}', UNDEFINED)
				if proto is UNDEFINED or not o.services.Memory.has(proto):
					raise LookupError(key_id)
				key = o.services.Memory.get(f'{proto}.__value__', UNDEFINED)
				key_ids[key_id if key is UNDEFINED else key] = key_id
"""
	assert source.count(before) == 1
	source = source.replace(before, after)
	compile(source, path, 'exec')
	with open(path, 'w') as file:
		file.write(source)
	print('KEY_CANDIDATE +7/-2 lines, one disposable source file', flush=True)


# Seed real scalar and graph keys, including recursive key references.
# ----------------------------------------------------------------------
def seed(directory):
	start(directory, False)
	node_type = o.T.extend('ProjectionNode', first=int)
	mapping   = o.Dict({})
	peer      = o.Dict({})
	atom      = o.Int(37)
	typed     = o.T.extend('ProjectionInt', int)(83)
	keys      = [None, False, 2, 2.5, 'a', b'bytes', atom, typed, node_type(first=1), o.List([4]), mapping, peer]
	for index, key in enumerate(keys):
		mapping[key] = index + 100
	peer[mapping] = 77
	o.V.projection = mapping

	memory = o.services.Memory
	with memory.read():
		for key_id in mapping.__items__:
			key   = o.services.Entity.get(key_id)
			value = memory.get(key.__proto__ + '.__value__', UNDEFINED)
			assert (value is not UNDEFINED) == key.__class__.__is_atom__

	meta = {
		'root': mapping.id, 'peer': peer.id, 'atom': atom.id,
		'keys': list(mapping.__items__),
		'classes': list({type(o.services.Entity.get(key_id)).id for key_id in mapping.__items__}),
		'index': list(mapping.__key_ids__.items()),
	}
	# Native bytes cannot be expressed directly in JSON; use repr only for reporting.
	meta['index'] = [[repr(key), identifier] for key, identifier in meta['index']]
	print('META ' + json.dumps(meta), flush=True)


# Verify each key without requiring early publication of the target Dict.
# ----------------------------------------------------------------------
def defer_register(register, identifier, attempts, entity):
	if entity.id == identifier:
		attempts.append(entity)
		if len(attempts) > 1:
			raise RuntimeError('recursive acquisition')
	else:
		register(entity)


# Inspect one native snapshot, including all index dependencies.
# ----------------------------------------------------------------------
def read_records():
	with o.services.Memory.read():
		return dict(o.services.Memory.items())


# Test index equality, cold dependency counts and native key access.
# ----------------------------------------------------------------------
def check(directory, meta, candidate, defer=False):
	start(directory, False)
	cache  = o.services.Cache
	memory = o.services.Memory
	for identifier in meta['classes']:
		o.services.Entity.get(identifier)

	assert all(identifier not in cache.entities for identifier in meta['keys'])
	before = read_records()
	attempts = []
	with patch.object(o.services.Entity, 'get', wraps=o.services.Entity.get) as gets:
		if defer:
			with patch.object(cache, 'register', partial(defer_register, cache.register, meta['root'], attempts)):
				try:
					mapping = o.services.Entity.get(meta['root'])
				except RuntimeError as error:
					assert not candidate and str(error) == 'recursive acquisition'
					print('DEFERRED ' + json.dumps({'candidate': candidate, 'recursive': True}), flush=True)
					return

			assert candidate and len(attempts) == 1
			cache.register(mapping)
		else:
			with memory.read():
				mapping = o.services.Entity.get(meta['root'])

		calls = gets.call_count - 1

	realized = sum(identifier in cache.entities for identifier in meta['keys']) - 1
	assert read_records() == before
	assert [[repr(key), identifier] for key, identifier in mapping.__key_ids__.items()] == meta['index']
	assert list(mapping.__items__) == meta['keys']
	assert mapping[mapping] == 110
	peer = o.services.Entity.get(meta['peer'])
	assert mapping[peer] == 111 and peer[mapping] == 77
	assert [mapping[key] for key in mapping.keys()] == list(range(100, 112))
	assert [value for _, value in mapping.items()] == list(range(100, 112))
	if candidate:
		assert calls == 0 and realized == 0
	print('PROJECTION ' + json.dumps({'candidate': candidate, 'deferred': defer, 'entity_gets': calls, 'realized_keys': realized, 'index_equal': True, 'recursive': False}), flush=True)


# Check current mutable atom behavior, and separate missing identity from value absence.
# ----------------------------------------------------------------------
def check_mutation(directory, meta, candidate):
	start(directory, False)
	mapping = o.services.Entity.get(meta['root'])
	atom = o.services.Entity.get(meta['atom'])
	assert mapping[37] == 106
	atom.__cast_in__(38)
	o.services.Cache.invalidate({mapping.id})
	assert mapping[38] == 106 and 37 not in mapping

	with o.services.Memory.write() as memory:
		memory.unset(atom.__proto__ + '.__value__', atom.id)
	o.services.Cache.unregister(mapping)
	o.services.Cache.unregister(atom)
	failed = False
	try:
		o.services.Entity.get(meta['root'])
	except (AttributeError, LookupError, TypeError):
		failed = True

	print('MISSING_ATOM_VALUE ' + json.dumps({'candidate': candidate, 'rejected': failed, 'mutable_key_refresh': True}), flush=True)
	if candidate:
		assert not failed, 'Re-evaluate missing-value counterexample'
	else:
		assert failed


# Reject a missing stored key identity rather than interpreting it as a valid key.
# ----------------------------------------------------------------------
def check_missing_id(directory, meta, candidate):
	start(directory, False)
	memory = o.services.Memory
	memory.unset(f"ids/{meta['atom']}", meta['atom'])
	failed = False
	try:
		o.services.Entity.get(meta['root'])
	except (AttributeError, LookupError, TypeError):
		failed = True
	if candidate:
		assert failed
	print('MISSING_ID ' + json.dumps({'candidate': candidate, 'rejected': failed}), flush=True)


# Seed disjoint cold dictionaries for both key workloads.
# ----------------------------------------------------------------------
def seed_benchmark(directory, kind):
	start(directory, False)
	ids = []
	node_type = o.T.extend('ProjectionBenchmarkNode', first=int)
	for index in range(GROUP_COUNT * GROUP_SIZE):
		if kind == 'scalar':
			keys = [f'key{index}-{offset}' for offset in range(8)]
		else:
			keys = [node_type(first=offset) for offset in range(8)]
		mapping = o.Dict({key: offset for offset, key in enumerate(keys)})
		o.V.__setattr__(f'projection_{index}', mapping)
		ids.append(mapping.id)
	print('IDS ' + json.dumps({'ids': ids, 'node_type': node_type.id}), flush=True)


# Time actual cold materialization with warmed class dependencies.
# ----------------------------------------------------------------------
def measure_benchmark(directory, meta, kind):
	start(directory, False)
	cache = o.services.Cache
	o.Dict
	o.Str
	o.services.Entity.get(meta['node_type'])
	ids = meta['ids']
	assert all(identifier not in cache.entities for identifier in ids)
	samples = []
	realized = 0
	for offset in range(0, len(ids), GROUP_SIZE):
		group = ids[offset:offset + GROUP_SIZE]
		before = perf_counter_ns()
		mappings = [o.services.Entity.get(identifier) for identifier in group]
		elapsed = (perf_counter_ns() - before) / (1000 * len(group))
		assert all(len(mapping) == 8 for mapping in mappings)
		realized += sum(key in cache.entities for mapping in mappings for key in mapping.__items__)
		samples.append(elapsed)
	print('KEY_READ ' + json.dumps({'kind': kind, 'median_us': median(samples), 'samples_us': samples, 'realized_keys': realized}), flush=True)


# Launch an independent runtime with this experiment's native entry point.
# ----------------------------------------------------------------------
def run_child(directory, mode, *args):
	result = subprocess.run(
		[sys.executable, __file__, directory, mode, *args],
		capture_output = True,
		text           = True,
		timeout        = TIMEOUT,
	)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Keep the same seed and actual lookup paths in both variants.
# ----------------------------------------------------------------------
def run_experiments(candidate):
	flag = str(int(candidate))
	for mode in ('check', 'defer', 'mutation', 'missing-id'):
		with tempfile.TemporaryDirectory(prefix='o-key-projection-') as directory:
			meta = run_child(directory, 'seed').split('META ')[-1].strip()
			print(run_child(directory, mode, meta, flag), end='', flush=True)

	for kind in ('scalar', 'object'):
		with tempfile.TemporaryDirectory(prefix='o-key-benchmark-') as directory:
			meta = run_child(directory, 'seed-benchmark', kind).split('IDS ')[-1].strip()
			print(run_child(directory, 'measure-benchmark', meta, kind), end='', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 3 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2])
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1] == 'candidate')
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'seed':
			seed(directory)
		elif mode in ('check', 'defer'):
			check(directory, json.loads(sys.argv[3]), bool(int(sys.argv[4])), mode == 'defer')
		elif mode == 'mutation':
			check_mutation(directory, json.loads(sys.argv[3]), bool(int(sys.argv[4])))
		elif mode == 'missing-id':
			check_missing_id(directory, json.loads(sys.argv[3]), bool(int(sys.argv[4])))
		elif mode == 'seed-benchmark':
			seed_benchmark(directory, sys.argv[3])
		elif mode == 'measure-benchmark':
			measure_benchmark(directory, json.loads(sys.argv[3]), sys.argv[4])
