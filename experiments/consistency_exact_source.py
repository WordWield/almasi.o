import json
import os
import subprocess
import sys
import tempfile

from contextlib    import redirect_stdout
from difflib       import unified_diff
from functools     import partial
from io            import StringIO
from statistics    import median
from time          import perf_counter_ns
from unittest.mock import patch

from almasi import o

from consistency_key_projection import defer_register, read_records, seed
from consistency_scoped_write import (
	apply_candidate as apply_scoped, benchmark, check_original, check_stale,
	inspect_atom, remote, replace, seed_atom,
)
from multiprocess_write_consistency import TIMEOUT, receive, signal, start

UNDEFINED = o.Undefined
GROUPS    = 5
COUNT     = 100


# Preserve the exact source used to construct the decoded membership.
# ----------------------------------------------------------------------
def patch_save(source):
	return replace(
		source,
		"\t\tself.__zone__.set('__items__', bytes(buffer))",
		"\t\tvalue = bytes(buffer)\n"
		"\t\tself.__zone__.set('__items__', value)\n"
		"\t\tobject.__setattr__(self, '__items_source__', value)",
	)


# Reuse membership only when its actual encoded source is identical.
# ----------------------------------------------------------------------
def patch_list(source):
	before = """		value = self.__zone__.get('__items__', b'')
		items = []

		if isinstance(value, list):
			items = value
		else:
			for i in range(0, len(value), 8):
				items.append(int.from_bytes(value[i:i + 8], ENDIAN))

		object.__setattr__(self, '__items__', items)
"""
	after = """		value = self.__zone__.get('__items__', b'')

		if value != self.__dict__.get('__items_source__', UNDEFINED):
			items = []
			if isinstance(value, list):
				items = value
			else:
				for i in range(0, len(value), 8):
					items.append(int.from_bytes(value[i:i + 8], ENDIAN))

			object.__setattr__(self, '__items__', items)
			object.__setattr__(self, '__items_source__', value)
"""
	return patch_save(replace(source, before, after))


# Project current key meaning without materializing key instances.
# ----------------------------------------------------------------------
def patch_dict(source):
	before = """		value   = self.__zone__.get('__items__', b'')
		items   = {}
		key_ids = {}

		if isinstance(value, dict):
			items = value
		else:
			for i in range(0, len(value), 16):
				key_id   = int.from_bytes(value[i:i + 8], ENDIAN)
				value_id = int.from_bytes(value[i + 8:i + 16], ENDIAN)
				items[key_id] = value_id

		for key_id in items:
			key_ids[self._key_id(o.services.Entity.get(key_id))] = key_id

		object.__setattr__(self, '__items__', items)
		object.__setattr__(self, '__key_ids__', key_ids)
"""
	after = """		with o.services.Memory.read():
			value = self.__zone__.get('__items__', b'')
			if value != self.__dict__.get('__items_source__', UNDEFINED):
				items = {}
				if isinstance(value, dict):
					items = value
				else:
					for i in range(0, len(value), 16):
						key_id   = int.from_bytes(value[i:i + 8], ENDIAN)
						value_id = int.from_bytes(value[i + 8:i + 16], ENDIAN)
						items[key_id] = value_id

				object.__setattr__(self, '__items__', items)
				object.__setattr__(self, '__items_source__', value)

			key_ids = {}
			memory  = o.services.Memory
			for key_id in self.__items__:
				proto = o.services.Id.get(key_id)
				if proto is UNDEFINED or not memory.has(proto):
					raise LookupError(key_id)
				cls = o.services.Entity.get(proto.rsplit('.', 1)[0])
				if cls is UNDEFINED:
					raise LookupError(proto)
				key = key_id
				if cls.__is_atom__:
					key = memory.get(f'{proto}.__value__', UNDEFINED)
					if key is UNDEFINED:
						raise AttributeError(f'Missing atomic value: {proto}')
				key_ids[key] = key_id

			object.__setattr__(self, '__key_ids__', key_ids)
"""
	source = replace(source, before, after)
	source = replace(
		source,
		"\t\t\t\tkey_id = key.__value__",
		"\t\t\t\tbatch = o.services.Memory._transactions.__dict__.get('write')\n"
		"\t\t\t\tif batch is not None and batch.tx is not None:\n"
		"\t\t\t\t\tkey_id = key.__zone__.get('__value__')\n"
		"\t\t\t\telse:\n"
		"\t\t\t\t\tkey_id = key.__value__",
	)
	source = replace(
		source,
		"\t\t\tself.__save_items__(new_items)\n\n\t\tobject.__setattr__(self, '__key_ids__', key_ids)",
		"\t\t\tself.__save_items__(new_items)\n\t\t\tobject.__setattr__(self, '__key_ids__', key_ids)",
	)
	return patch_save(source)


# Apply the proven transaction boundary, then the experimental comparison.
# ----------------------------------------------------------------------
def apply_candidate(root):
	before = {}
	for relative in ('services/memory.py', 'list.py', 'dict.py'):
		with open(os.path.join(root, relative)) as file:
			before[relative] = file.read()

	apply_scoped(root)
	for relative, transform in (('list.py', patch_list), ('dict.py', patch_dict)):
		path = os.path.join(root, relative)
		with open(path) as file:
			after = transform(file.read())
		compile(after, path, 'exec')
		with open(path, 'w') as file:
			file.write(after)

	for relative, source in before.items():
		with open(os.path.join(root, relative)) as file:
			after = file.read()
		lines = list(unified_diff(source.splitlines(), after.splitlines()))
		print('TOTAL_PATCH ' + json.dumps({'file': relative, 'added': sum(line.startswith('+') and not line.startswith('+++') for line in lines), 'removed': sum(line.startswith('-') and not line.startswith('---') for line in lines)}), flush=True)


# Seed distinct rooted owners with large and small membership.
# ----------------------------------------------------------------------
def seed_views(directory):
	start(directory, False)
	o.V.sequence = o.List(list(range(1000)))
	o.V.mapping = o.Dict({f'key{i}': i for i in range(8)})
	print('SEEDED', flush=True)


# Mutate the actual stored membership from an independent runtime.
# ----------------------------------------------------------------------
def mutate_views(directory):
	start(directory, False)
	with o.services.Memory.write():
		o.V.sequence.append(1000)
		o.V.mapping['remote'] = 8


# Compare redundant native reload with exact-source validation.
# ----------------------------------------------------------------------
def check_views(directory, candidate):
	start(directory, False)
	sequence = o.V.sequence
	mapping  = o.V.mapping
	memory   = o.services.Memory
	original = (sequence.__items__, mapping.__items__)
	samples  = []

	with memory.write():
		for group in range(GROUPS):
			before = perf_counter_ns()
			for _ in range(COUNT):
				sequence.__load_items__()
			samples.append((perf_counter_ns() - before) / (1000 * COUNT))
		mapping.__load_items__()

	same = sequence.__items__ is original[0] and mapping.__items__ is original[1]
	assert same == candidate
	print('FRESHNESS ' + json.dumps({'candidate': candidate, 'same_membership': same, 'median_us': median(samples), 'samples_us': samples}), flush=True)
	print('READY', flush=True)
	assert sys.stdin.readline().strip() == 'GO'

	# A raw cached value is not evidence of its decoded view's provenance.
	with memory.write() as batch:
		for entity, length in ((sequence, 1000), (mapping, 8)):
			old_items = entity.__items__
			raw = batch.get(entity.__proto__ + '.__items__')
			entity.__zone__.cache.clear()
			entity.__zone__.cache['__items__'] = raw
			assert len(entity) == length and entity.__items__ is old_items
			assert entity.__zone__.cache['__items__'] == raw
			entity.__load_items__()
			assert len(entity) == length + 1 and entity.__items__ is not old_items
			assert o.services.Entity.get(entity.id) is entity

	assert list(sequence)[-1] == 1000 and mapping['remote'] == 8
	o.services.Cache.invalidate({sequence.id, mapping.id})
	assert o.services.Entity.get(sequence.id) is sequence
	assert o.services.Entity.get(mapping.id) is mapping
	assert len(sequence) == 1001 and len(mapping) == 9
	print('PROVENANCE exact', flush=True)


# Hold warmed views across a real peer commit.
# ----------------------------------------------------------------------
def run_views(directory, candidate):
	run_child(directory, 'seed-views')
	process = subprocess.Popen([sys.executable, __file__, directory, 'views', str(int(candidate))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
	try:
		print('FRESHNESS ' + receive(process, 'FRESHNESS '), flush=True)
		receive(process, 'READY')
		run_child(directory, 'mutate-views')
		signal(process, 'GO')
		receive(process, 'PROVENANCE exact')
		assert process.wait(timeout=TIMEOUT) == 0
		print('PROVENANCE exact', flush=True)
	finally:
		if process.poll() is None:
			process.kill()
		process.wait(timeout=TIMEOUT)


# Update by the actual stale atomic wrapper rather than a fresh Python scalar.
# ----------------------------------------------------------------------
def held_key(directory, identifier):
	start(directory, False)
	mapping = o.V.mapping
	key = o.services.Entity.get(identifier)
	assert key.__value__ == 37 and mapping[key] == 91
	print('READY', flush=True)
	assert sys.stdin.readline().strip() == 'GO'
	mapping[key] = 92
	print('DONE', flush=True)


# Verify that both scalar and wrapper keys refer to the original identity.
# ----------------------------------------------------------------------
def check_held_key(directory):
	meta = json.loads(run_child(directory, 'seed-atom').split('META ')[-1])
	process = subprocess.Popen([sys.executable, __file__, directory, 'held-key', str(meta['key'])], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
	try:
		receive(process, 'READY')
		run_child(directory, 'remote-atom', str(meta['key']))
		signal(process, 'GO')
		receive(process, 'DONE')
		assert process.wait(timeout=TIMEOUT) == 0
		pairs = inspect_atom(directory, meta)
		assert pairs == [[meta['key'], 38, 92]], pairs
		print('HELD_KEY preserved', flush=True)
	finally:
		if process.poll() is None:
			process.kill()
		process.wait(timeout=TIMEOUT)


# Preserve native index semantics with no recursive key-wrapper hydration.
# ----------------------------------------------------------------------
def check_projection(directory, meta):
	start(directory, False)
	cache = o.services.Cache
	for identifier in meta['classes']:
		o.services.Entity.get(identifier)
	assert all(identifier not in cache.entities for identifier in meta['keys'])
	before = read_records()
	attempts = []
	with patch.object(o.services.Entity, 'get', wraps=o.services.Entity.get) as gets:
		with patch.object(cache, 'register', partial(defer_register, cache.register, meta['root'], attempts)):
			mapping = o.services.Entity.get(meta['root'])
		calls = [call.args[0] for call in gets.call_args_list]

	assert len(attempts) == 1
	cache.register(mapping)
	assert len([value for value in calls if value in meta['keys']]) == 1
	assert not any(identifier in cache.entities for identifier in meta['keys'] if identifier != meta['root'])
	assert read_records() == before
	assert [[repr(key), identifier] for key, identifier in mapping.__key_ids__.items()] == meta['index']
	assert list(mapping.__items__) == meta['keys']
	assert mapping[mapping] == 110
	peer = o.services.Entity.get(meta['peer'])
	assert mapping[peer] == 111 and peer[mapping] == 77
	assert [value for _, value in mapping.items()] == list(range(100, 112))
	print('PROJECTION ' + json.dumps({'instance_key_loads': 0, 'class_lookups': len(calls)-1, 'deferred_ready': True}), flush=True)


# Preserve missing identity and missing atomic value as distinct failures.
# ----------------------------------------------------------------------
def check_corrupt(directory, meta, mode):
	start(directory, False)
	if mode == 'missing-id':
		o.services.Id.unset(meta['atom'])
	else:
		proto = o.services.Id.get(meta['atom'])
		o.services.Memory.unset(proto + '.__value__', meta['atom'])
	try:
		o.services.Entity.get(meta['root'])
	except (AttributeError, LookupError, TypeError) as error:
		print('REJECTED ' + json.dumps({'mode': mode, 'type': type(error).__name__}), flush=True)
	else:
		raise AssertionError(mode)


# Launch actual native processes in isolated stores.
# ----------------------------------------------------------------------
def run_child(directory, mode, *args):
	result = subprocess.run([sys.executable, __file__, directory, mode, *args], capture_output=True, text=True, timeout=TIMEOUT * 2)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Run the frozen checks and compatible mutation samples.
# ----------------------------------------------------------------------
def run_experiments(candidate):
	with tempfile.TemporaryDirectory(prefix='o-exact-source-') as directory:
		run_views(directory, candidate)

	if candidate:
		check_original()
		for mode in ('delete', 'atom'):
			with tempfile.TemporaryDirectory(prefix='o-exact-source-') as directory:
				output = StringIO()
				with redirect_stdout(output):
					check_stale(directory, mode)
				report = output.getvalue()
				print(report, end='', flush=True)
				if mode == 'atom':
					assert json.loads(report.split('MUTABLE_KEY ')[-1])['correct']

		with tempfile.TemporaryDirectory(prefix='o-exact-source-') as directory:
			check_held_key(directory)

		for mode in ('projection', 'missing-id', 'missing-value'):
			with tempfile.TemporaryDirectory(prefix='o-exact-source-') as directory:
				meta = run_child(directory, 'seed-projection').split('META ')[-1].strip()
				print(run_child(directory, mode, meta), end='', flush=True)

	for tree in (False, True):
		with tempfile.TemporaryDirectory(prefix='o-exact-source-bench-') as directory:
			print(run_child(directory, 'bench', str(int(tree))), end='', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 3 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2])
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1] == 'candidate')
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'seed-views':
			seed_views(directory)
		elif mode == 'mutate-views':
			mutate_views(directory)
		elif mode == 'views':
			check_views(directory, bool(int(sys.argv[3])))
		elif mode == 'seed-atom':
			seed_atom(directory)
		elif mode == 'remote-atom':
			remote(directory, 'atom', int(sys.argv[3]))
		elif mode == 'held-key':
			held_key(directory, int(sys.argv[3]))
		elif mode == 'seed-projection':
			seed(directory)
		elif mode == 'projection':
			check_projection(directory, json.loads(sys.argv[3]))
		elif mode in ('missing-id', 'missing-value'):
			check_corrupt(directory, json.loads(sys.argv[3]), mode)
		elif mode == 'bench':
			benchmark(directory, bool(int(sys.argv[3])))
