import json
import os
import subprocess
import sys
import tempfile
from difflib    import unified_diff

from statistics import median
from time       import perf_counter_ns
from types      import SimpleNamespace

import lmdb

from almasi import o

from multiprocess_write_consistency import (
	TIMEOUT, mutate, prepare, read_atom, read_key, receive, signal, snapshot, start,
)

GROUPS = 5
COUNT  = 50


# Apply an exact edit to a job-owned disposable source file.
# ----------------------------------------------------------------------
def replace(source, before, after, count=1):
	assert source.count(before) == count, before
	return source.replace(before, after)


# Read the active write snapshot; keep the original read cache unchanged.
# ----------------------------------------------------------------------
def patch_memory(source):
	for signature, read in (
		('def get(self, key, default=UNDEFINED):', 'return batch.get(self._key(key), default)'),
		('def has(self, key):', 'return batch.has(self._key(key))'),
	):
		before = f'\t{signature}\n\t\tif key not in self.cache:'
		after  = (
			f'\t{signature}\n'
			'\t\tbatch = self.memory._transactions.__dict__.get(\'write\')\n'
			'\t\tif batch is not None and batch.tx is not None:\n'
			f'\t\t\t{read}\n\n'
			'\t\tif key not in self.cache:'
		)
		source = replace(source, before, after)
	return source


# Refresh collection traversal only when it determines a pending write.
# ----------------------------------------------------------------------
def patch_dependants(source):
	before = '\t\tfor key, child_path, child in super().__dependants__(path):'
	after  = (
		"\t\tbatch = o.services.Memory._transactions.__dict__.get('write')\n"
		'\t\tif batch is not None and batch.tx is not None:\n'
		'\t\t\tself.__load_items__()\n\n' + before
	)
	return replace(source, before, after)


# Move all old List state decisions into the existing native transaction.
# ----------------------------------------------------------------------
def patch_list(source):
	source = replace(source, "\t\tremaining    = Counter(self.__dict__.get('__items__', []))\n", '')
	source = replace(
		source,
		'\t\twith o.services.Memory.write():\n\t\t\tfor item in value:',
		'\t\twith o.services.Memory.write():\n\t\t\tself.__load_items__()\n'
		'\t\t\tremaining = Counter(self.__items__)\n\t\t\tfor item in value:',
	)
	for first in ('old_id = self.__items__[index]', 'self.__unlink__(o.services.Entity.get(self.__items__[index]))', 'child = o.services.Entity.cast(item_type, value)'):
		before = '\t\twith o.services.Memory.write():\n\t\t\t' + first
		source = replace(source, before, '\t\twith o.services.Memory.write():\n\t\t\tself.__load_items__()\n\t\t\t' + first)
	return patch_dependants(source)


# Move Dict deletion and replacement into the same native write snapshot.
# ----------------------------------------------------------------------
def patch_dict(source):
	source = replace(
		source,
		'\t\twith o.services.Memory.write():\n\t\t\tkey_id    = self._item_key_id(key)',
		'\t\twith o.services.Memory.write():\n\t\t\tself.__load_items__()\n\t\t\tkey_id    = self._item_key_id(key)',
	)
	before = """		key_id = self._item_key_id(key)

		if key_id in self.__items__:
			with o.services.Memory.write():
				self.__unlink__(o.services.Entity.get(key_id))
				self.__unlink__(o.services.Entity.get(self.__items__[key_id]))
				items = dict(self.__items__)
				del items[key_id]
				self.__save_items__(items)
				del self.__key_ids__[self._key_id(key)]
		else:
			raise KeyError(key)
"""
	after = """		with o.services.Memory.write():
			self.__load_items__()
			key_id = self._item_key_id(key)

			if key_id in self.__items__:
				self.__unlink__(o.services.Entity.get(key_id))
				self.__unlink__(o.services.Entity.get(self.__items__[key_id]))
				items = dict(self.__items__)
				del items[key_id]
				self.__save_items__(items)
				del self.__key_ids__[self._key_id(key)]
			else:
				raise KeyError(key)
"""
	source = replace(source, before, after)
	source = replace(
		source,
		"\t\told_items   = self.__dict__.get('__items__', {})\n\t\tremaining   = Counter(list(old_items.keys()) + list(old_items.values()))\n",
		'',
	)
	source = replace(
		source,
		'\t\twith o.services.Memory.write():\n\t\t\tfor key, item in value.items():',
		'\t\twith o.services.Memory.write():\n\t\t\tself.__load_items__()\n'
		'\t\t\told_items = self.__items__\n\t\t\tremaining = Counter(list(old_items.keys()) + list(old_items.values()))\n'
		'\t\t\tfor key, item in value.items():',
	)
	return patch_dependants(source)


# Modify only the disposable candidate; count actual added and deleted lines.
# ----------------------------------------------------------------------
def apply_candidate(root):
	for relative, transform in (
		('services/memory.py', patch_memory),
		('list.py', patch_list),
		('dict.py', patch_dict),
	):
		path = os.path.join(root, relative)
		with open(path) as file:
			before = file.read()
		after = transform(before)
		compile(after, path, 'exec')
		with open(path, 'w') as file:
			file.write(after)
		lines = list(unified_diff(before.splitlines(), after.splitlines()))
		print('PATCH ' + json.dumps({'file': relative, 'added': sum(x.startswith('+') and not x.startswith('+++') for x in lines), 'removed': sum(x.startswith('-') and not x.startswith('---') for x in lines)}), flush=True)


# Preserve every earlier witness and strengthen the assertions for all schedules.
# ----------------------------------------------------------------------
def check_original():
	path = os.path.join(os.path.dirname(__file__), 'multiprocess_write_consistency.py')
	result = subprocess.run([sys.executable, path], capture_output=True, text=True, timeout=180)
	print(result.stdout, end='', flush=True)
	assert result.returncode == 0, result.stderr
	results  = [json.loads(line[7:]) for line in result.stdout.splitlines() if line.startswith('RESULT ')]
	liveness = [json.loads(line[9:]) for line in result.stdout.splitlines() if line.startswith('LIVENESS ')]
	assert len(results) == len(liveness) == 3

	for report in results:
		final = report['final']
		assert set(final['dict']) == {'a', 'b'} and final['list'] == [11, 22], report
		assert final['target_count'] == 3 and final['middle_id_count'] == 0, report
		assert report['ids_distinct'] and final['counter'] == 2, report

	for report in liveness:
		assert report['removed']['target_count'] == 1 and not report['removed']['target_garbage']
		assert report['collected']['target_exists']


# Resolve one stale collection after the parent releases the schedule.
# ----------------------------------------------------------------------
def stale_writer(directory, mode):
	start(directory, False)
	mapping = o.V.mapping
	print('READY ' + json.dumps(list(mapping.items())), flush=True)
	assert sys.stdin.readline().strip() == 'GO'
	if mode == 'delete':
		del mapping['a']
	else:
		mapping[38] = 92
	print('DONE', flush=True)


# Create a rooted mutable atomic key through ordinary O.
# ----------------------------------------------------------------------
def seed_atom(directory):
	start(directory, False)
	atom = o.Int(37)
	o.V.mapping = o.Dict({atom: 91})
	print('META ' + json.dumps({'dict': o.V.mapping.__proto__, 'key': atom.id}), flush=True)


# Commit the remote mutation without informing the warmed process.
# ----------------------------------------------------------------------
def remote(directory, mode, identifier=None):
	start(directory, False)
	if mode == 'delete':
		mutate('a')
	else:
		o.services.Entity.get(identifier).__cast_in__(38)


# Read the actual key/value pairs including duplicate scalar keys.
# ----------------------------------------------------------------------
def inspect_atom(directory, meta):
	with lmdb.open(directory, readonly=True, lock=True, max_dbs=1) as env:
		with env.begin() as tx:
			data = read_key(tx, meta['dict'] + '.__items__')
			ids  = [int.from_bytes(data[i:i+8], 'little') for i in range(0, len(data), 8)]
			return [[ids[i], read_atom(tx, ids[i]), read_atom(tx, ids[i+1])] for i in range(0, len(ids), 2)]


# Run the prewrite deletion and unchanged-membership key mutation schedules.
# ----------------------------------------------------------------------
def check_stale(directory, mode):
	meta = json.loads(run_child(directory, 'prepare' if mode == 'delete' else 'seed-atom').split('META ')[-1])
	child = subprocess.Popen([sys.executable, __file__, directory, 'stale', mode], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
	try:
		ready = json.loads(receive(child, 'READY '))
		assert ready == ([] if mode == 'delete' else [[37, 91]])
		args = [str(meta['key'])] if mode == 'atom' else []
		run_child(directory, 'remote', mode, *args)
		if mode == 'atom':
			assert inspect_atom(directory, meta) == [[meta['key'], 38, 91]]
		signal(child, 'GO')
		receive(child, 'DONE')
		assert child.wait(timeout=TIMEOUT) == 0
		if mode == 'delete':
			assert snapshot(directory, meta)['dict'] == {}
			print('DELETE preserved', flush=True)
		else:
			pairs = inspect_atom(directory, meta)
			correct = pairs == [[meta['key'], 38, 92]]
			print('MUTABLE_KEY ' + json.dumps({'correct': correct, 'pairs': pairs}), flush=True)
	finally:
		if child.poll() is None:
			child.kill()
		child.wait(timeout=TIMEOUT)


# Measure actual public mutation costs in both persistent topologies.
# ----------------------------------------------------------------------
def benchmark(directory, tree):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start(path=directory, tree_mode=tree)
	cls = o.T.extend('WriteBoundaryBench', first=int)
	mapping = o.Dict({'key': 0})
	sequence = o.List([0])
	record = cls(first=0)
	o.V.mapping = mapping
	o.V.sequence = sequence
	o.V.record = record

	for name, operation in (
		('dict', lambda i: mapping.__setitem__('key', i)),
		('list', lambda i: sequence.__setitem__(0, i)),
		('field', lambda i: setattr(record, 'first', i)),
	):
		samples = []
		for group in range(GROUPS):
			before = perf_counter_ns()
			for i in range(COUNT):
				operation(group * COUNT + i)
			samples.append((perf_counter_ns() - before) / (1000 * COUNT))
		print('WRITE_BENCH ' + json.dumps({'tree': tree, 'operation': name, 'samples_us': samples, 'median_us': median(samples)}), flush=True)


# Run one independent native process and retain diagnostic errors.
# ----------------------------------------------------------------------
def run_child(directory, mode, *args):
	result = subprocess.run([sys.executable, __file__, directory, mode, *args], capture_output=True, text=True, timeout=TIMEOUT)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Run baseline performance and candidate correctness without shared caches.
# ----------------------------------------------------------------------
def run_experiments(candidate):
	if candidate:
		check_original()
		for mode in ('delete', 'atom'):
			with tempfile.TemporaryDirectory(prefix='o-scoped-write-') as directory:
				check_stale(directory, mode)

	for tree in (False, True):
		with tempfile.TemporaryDirectory(prefix='o-scoped-bench-') as directory:
			print(run_child(directory, 'bench', str(int(tree))), end='', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 3 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2])
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1] == 'candidate')
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'prepare':
			prepare(directory)
		elif mode == 'seed-atom':
			seed_atom(directory)
		elif mode == 'stale':
			stale_writer(directory, sys.argv[3])
		elif mode == 'remote':
			remote(directory, sys.argv[3], int(sys.argv[4]) if len(sys.argv) > 4 else None)
		elif mode == 'bench':
			benchmark(directory, bool(int(sys.argv[3])))
