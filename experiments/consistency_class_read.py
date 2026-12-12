import json
import os
import subprocess
import sys
import tempfile

from functools     import partial
from statistics    import median
from time          import perf_counter_ns
from unittest.mock import patch

import lmdb

from almasi import o

from multiprocess_write_consistency import (
	TIMEOUT, read_atom, read_key, receive, signal, start,
)

RUNTIME_NAME = 'ColdRuntimeVersionClass'
SOURCE_NAME  = 'ColdSourceVersionClass'
GROUP_SIZE   = 20
GROUP_COUNT  = 5


# Apply only the two class-materialization edits to the disposable runtime.
# ----------------------------------------------------------------------
def apply_candidate(path):
	with open(path) as file:
		source = file.read()

	edits = (
		(
			'\t\twritten_fields = mcls.__write__(cls, fields)\n',
			'\t\tif fields or has_own_module or stored_hash is UNDEFINED:\n'
			'\t\t\twritten_fields = mcls.__write__(cls, fields)\n',
		),
		(
			"\t\t\tcls.__zone__.set('__version__', cls.__version__)\n",
			"\t\t\tversion = memory.get(f'{proto}.__version__', UNDEFINED)\n"
			"\t\t\tif version is UNDEFINED:\n"
			"\t\t\t\tcls.__zone__.set('__version__', 0)\n"
			"\t\t\telse:\n"
			"\t\t\t\tcls.__version__ = version\n",
		),
	)

	for before, after in edits:
		assert source.count(before) == 1
		source = source.replace(before, after)

	compile(source, path, 'exec')
	with open(path, 'w') as file:
		file.write(source)

	print('CANDIDATE: one file, +7/-2 lines, no new API', flush=True)


# Install an ordinary source-backed class in the job-owned copy.
# ----------------------------------------------------------------------
def install_source():
	root = os.path.join(os.environ['ALMASI_PATH'], 'almasi.o', 'tests_runtime')
	os.makedirs(root, exist_ok=True)
	path = os.path.join(root, 'cold_source_version_class.py')
	assert not os.path.exists(path)

	with open(path, 'w') as file:
		file.write(
			'from almasi import o\n\n'
			'class ColdSourceVersionClass(o.T):\n'
			"\tfirst = o.F(int, default=7, description='Persistent field')\n"
			"\n\tdef ping(self):\n\t\treturn 'source'\n"
		)

	return path


# Resolve the named class by its actual source route or native runtime path.
# ----------------------------------------------------------------------
def get_class(kind):
	if kind == 'source':
		cls = getattr(o.tests_runtime, SOURCE_NAME)
	else:
		cls = getattr(o.T, RUNTIME_NAME)

	return cls


# Persist a real class without allocating an instance.
# ----------------------------------------------------------------------
def seed(directory, kind):
	start(directory, False)
	if kind == 'source':
		cls = get_class(kind)
	else:
		cls = o.T.extend(
			RUNTIME_NAME,
			first=o.F(int, default=7, description='Persistent field'),
		)

	print('CLASS ' + json.dumps({'id': cls.id, 'proto': cls.__proto__}), flush=True)


# Pause after the version read, regardless of whether a write follows.
# ----------------------------------------------------------------------
def pause_bind(bind, identifier, cls):
	if cls.id == identifier:
		print('CAPTURED ' + str(cls.__version__), flush=True)
		assert sys.stdin.readline().strip() == 'GO'
	bind(cls)


# Resolve the cold class while the peer creates a rooted record.
# ----------------------------------------------------------------------
def load(directory, identifier, kind):
	start(directory, False)
	cache  = o.services.Cache
	memory = o.services.Memory
	proto  = o.services.Id.get(identifier)
	o.Int

	assert identifier not in cache.entities and proto not in cache.entities
	with patch.object(o.TMeta, '__bind_annotation__', side_effect=partial(pause_bind, o.TMeta.__bind_annotation__, identifier)):
		with patch.object(memory, 'write', wraps=memory.write) as writes:
			cls = o.services.Entity.get(identifier)

	assert cache.entities[identifier] is cache.entities[proto] is cls
	assert cls._.first.type is o.Int
	assert cls.first == 7 and cls._.first.description == 'Persistent field'
	if kind == 'source':
		assert o.services.Route.proto_to_route(proto) is not o.Undefined
		assert callable(cls.ping)

	print('LOADED ' + json.dumps({'version': cls.__version__, 'writes': writes.call_count}), flush=True)
	assert sys.stdin.readline().strip() == 'ALLOCATE'
	node = cls(first=92)
	if kind == 'source':
		assert node.ping() == 'source'
	print('ALLOCATED ' + json.dumps({'id': node.id, 'proto': node.__proto__}), flush=True)


# Create and retain the first instance through native O.
# ----------------------------------------------------------------------
def allocate(directory, kind):
	start(directory, False)
	cls = get_class(kind)
	node = cls(first=91)
	o.V.anchor = node
	print('ALLOCATED ' + json.dumps({'id': node.id, 'proto': node.__proto__, 'root': o.V.__proto__}), flush=True)


# Observe committed records without consulting any Python cache.
# ----------------------------------------------------------------------
def inspect(directory, proto, first, second=None):
	with lmdb.open(directory, readonly=True, lock=True, max_dbs=1) as env:
		with env.begin() as tx:
			result = {
				'version': read_key(tx, proto + '.__version__'),
				'first': read_atom(tx, read_key(tx, first['proto'] + '.first')),
				'root': read_key(tx, first['root'] + '.anchor'),
			}
			if second is not None:
				result['second'] = read_atom(tx, read_key(tx, second['proto'] + '.first'))
			records = dict(tx.cursor())

	return result, records


# Run one independent interpreter against the selected isolated runtime.
# ----------------------------------------------------------------------
def run_mode(directory, mode, *args):
	result = subprocess.run(
		[sys.executable, __file__, directory, mode, *args],
		capture_output = True,
		text           = True,
		timeout        = TIMEOUT,
	)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Compare the same deterministic schedule in master and the candidate.
# ----------------------------------------------------------------------
def check_version(directory, kind, candidate):
	meta = json.loads(run_mode(directory, 'seed', kind).split('CLASS ')[-1])
	process = subprocess.Popen(
		[sys.executable, __file__, directory, 'load', str(meta['id']), kind],
		stdin  = subprocess.PIPE,
		stdout = subprocess.PIPE,
		text   = True,
	)

	try:
		assert int(receive(process, 'CAPTURED ')) == 0
		first = json.loads(run_mode(directory, 'allocate', kind).split('ALLOCATED ')[-1])
		before, records_before = inspect(directory, meta['proto'], first)
		assert before == {'version': 1, 'first': 91, 'root': first['id']}, before

		signal(process, 'GO')
		loaded = json.loads(receive(process, 'LOADED '))
		after_load, records_after = inspect(directory, meta['proto'], first)
		assert after_load['version'] == (1 if candidate else 0), after_load
		assert after_load['first'] == 91 and after_load['root'] == first['id']
		if candidate and kind == 'runtime':
			assert loaded['writes'] == 0, loaded
			assert records_before == records_after

		signal(process, 'ALLOCATE')
		second = json.loads(receive(process, 'ALLOCATED '))
		assert process.wait(timeout=TIMEOUT) == 0
		after, _ = inspect(directory, meta['proto'], first, second)
		assert after['root'] == first['id'] and after['second'] == 92
		assert (first['id'] != second['id']) == candidate
		assert after['version'] == (2 if candidate else 1)
		assert after['first'] == (91 if candidate else 92)
		print('VERSION ' + json.dumps({
			'kind': kind, 'candidate': candidate, 'before': before,
			'loaded': loaded, 'after_load': after_load, 'after': after,
			'distinct_ids': first['id'] != second['id'],
			'load_preserved_all_bytes': records_before == records_after,
		}), flush=True)
	finally:
		if process.poll() is None:
			process.kill()
		process.wait(timeout=TIMEOUT)


# Persist independently named classes for timed cold acquisition.
# ----------------------------------------------------------------------
def seed_benchmark(directory):
	start(directory, False)
	ids = [
		o.T.extend(f'ColdRead{index:03d}', first=int).id
		for index in range(GROUP_SIZE * GROUP_COUNT)
	]
	print('IDS ' + json.dumps(ids), flush=True)


# Time only the native acquisition, not setup or verification.
# ----------------------------------------------------------------------
def measure_benchmark(directory, ids):
	start(directory, False)
	cache = o.services.Cache
	o.Int
	assert all(identifier not in cache.entities for identifier in ids)
	protos = [o.services.Id.get(identifier) for identifier in ids]
	assert all(proto not in cache.entities for proto in protos)
	samples = []

	for offset in range(0, len(ids), GROUP_SIZE):
		group = ids[offset:offset + GROUP_SIZE]
		before = perf_counter_ns()
		classes = [o.services.Entity.get(identifier) for identifier in group]
		elapsed = (perf_counter_ns() - before) / (1000 * len(group))
		assert all(cls.id == identifier and cls._.first.type is o.Int for cls, identifier in zip(classes, group))
		samples.append(elapsed)

	print('COLD_READ ' + json.dumps({'median_us': median(samples), 'samples_us': samples}), flush=True)


# Keep the baseline and candidate tests separate, including source files.
# ----------------------------------------------------------------------
def run_experiments(candidate):
	path = install_source()

	try:
		for kind in ('runtime', 'source'):
			with tempfile.TemporaryDirectory(prefix='o-class-read-') as directory:
				check_version(directory, kind, candidate)

		with tempfile.TemporaryDirectory(prefix='o-class-read-benchmark-') as directory:
			ids = run_mode(directory, 'seed-benchmark').split('IDS ')[-1].strip()
			print(run_mode(directory, 'measure-benchmark', ids), end='', flush=True)
	finally:
		os.remove(path)


if __name__ == '__main__':
	if len(sys.argv) == 3 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2])
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1] == 'candidate')
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'seed':
			seed(directory, sys.argv[3])
		elif mode == 'load':
			load(directory, int(sys.argv[3]), sys.argv[4])
		elif mode == 'allocate':
			allocate(directory, sys.argv[3])
		elif mode == 'seed-benchmark':
			seed_benchmark(directory)
		elif mode == 'measure-benchmark':
			measure_benchmark(directory, json.loads(sys.argv[3]))
