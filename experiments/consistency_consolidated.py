# Run the established witnesses independently on the exact P14 projection.
import json
import os
import re
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile

from importlib  import import_module
from statistics import median

TIMEOUT = 180
WITNESSES = (
	('native-suite', 'native'),
	('p14-graph', 'p14', 'graph'),
	('p14-tree', 'p14', 'tree'),
	('p14-peer', 'peer'),
	('p60-graph-tree', 'consistency_p60_lifetime.py', 'candidate'),
	('disk-no-ipc', 'disk', 'remote', '0'),
	('disk-delayed-ipc', 'disk', 'remote', '1'),
	('disk-local-commit', 'disk', 'local', '0'),
	('disk-local-abort', 'disk', 'local', '1'),
	('pinned-read', 'consistency_authoritative_snapshot', 'check_pinned'),
	('write-stale', 'multiprocess_write_consistency', 'experiment', 'stale'),
	('write-fresh', 'multiprocess_write_consistency', 'experiment', 'fresh'),
	('write-delayed', 'multiprocess_write_consistency', 'experiment', 'delayed'),
	('stale-delete', 'consistency_scoped_write', 'check_stale', 'delete'),
	('mutable-key', 'consistency_scoped_write', 'check_stale', 'atom'),
	('held-key', 'consistency_exact_source', 'check_held_key'),
	('projection', 'projection', 'projection'),
	('missing-id', 'projection', 'missing-id'),
	('missing-value', 'projection', 'missing-value'),
	('atomic-birth', 'birth'),
	('failed-birth', 'consistency_native_transaction.py', 'STORE', 'failure', '1'),
	('self-and-outer', 'consistency_transaction_identity.py', 'early'),
	('cold-source', 'consistency_cold_type_rollback.py'),
	('automatic-source', 'consistency_automatic_source.py', 'candidate'),
	('generic-rollback', 'generic'),
	('old-generic-handle', 'generic', 'old'),
	('drop-publication', 'drop'),
	('direct-readiness', 'race', 'ready'),
	('self-key-cycle', 'race', 'cycle'),
	('canonical-id-id', 'race', 'ordinary', 'id', 'id'),
	('canonical-id-proto', 'race', 'ordinary', 'id', 'proto'),
	('canonical-direct-id', 'race', 'list', 'direct', 'id'),
	('canonical-direct-enumeration', 'race', 'atom', 'direct', 'enumeration'),
	('canonical-class', 'race', 'class', 'id', 'proto'),
	('allocator-runtime-direct', 'allocator', 'runtime'),
	('allocator-source-direct', 'allocator', 'source'),
	('raw-snapshot', 'consistency_snapshot_reuse.py', 'STORE', 'check'),
)
FIXTURE_MODES = ('inheritance', 'drop', 'cancel', 'generic')
ROUNDS = 5
SIZE   = 10000


# Convert the retired count observer into a raw graph observation, not a shim.
# ----------------------------------------------------------------------
def prepare_witnesses(source, destination):
	shutil.copytree(source, destination)
	path = os.path.join(destination, 'multiprocess_write_consistency.py')

	with open(path) as file:
		code = file.read()

	code = code.replace('import os\n', 'import os\nimport re\n', 1)
	anchor = 'def read_key(tx, key):\n'
	assert code.count(anchor) == 1
	code = code.replace(anchor, anchor + '''	if key.startswith('garbage/refcounts/'):
		return count_edges(tx, int(key.rsplit('/', 1)[1]))
''')
	anchor = '# Decode one stored record.'
	observer = '''# Count native instance holding edges from the authoritative raw records.
# ----------------------------------------------------------------------
def count_edges(tx, identifier):
	count = 0
	for key, raw in tx.cursor():
		name = key.decode()
		if re.fullmatch(r'.+\\._[0-9]+\\.(?:__items__|[^_.][^.]*)', name):
			value = msgpack.unpackb(raw, raw=False, strict_map_key=False)
			if name.endswith('.__items__'):
				if isinstance(value, bytes):
					ids = [int.from_bytes(value[i:i+8], 'little') for i in range(0, len(value), 8)]
				elif isinstance(value, dict):
					ids = list(value.keys()) + list(value.values())
				else:
					ids = value
				count += ids.count(identifier)
			elif type(value) is int and value == identifier:
				count += 1
	return count


'''
	code = code.replace(anchor, observer + anchor, 1)
	code = code.replace("'count': o.services.Garbage.refcounts.get(o.V.target.id, 0),", "'count': incoming_count(o.V.target.id),")
	anchor = '# Warm the same O views and the actual GC zone before the mutation.'
	code = code.replace(anchor, '''# Observe the existing root's raw incoming edges.
# ----------------------------------------------------------------------
def incoming_count(identifier):
	with o.services.Memory.env.begin() as tx:
		return count_edges(tx, identifier)


''' + anchor)
	compile(code, path, 'exec')
	with open(path, 'w') as file:
		file.write(code)

	path = os.path.join(destination, 'consistency_class_read.py')
	with open(path) as file:
		code = file.read()
	anchor = '\t\t\tcls = o.services.Entity.get(identifier)\n'
	assert code.count(anchor) == 1
	code = code.replace(anchor, '\t\t\tcls = get_class(kind)\n')
	compile(code, path, 'exec')
	with open(path, 'w') as file:
		file.write(code)


# Invoke a previous witness with its own isolated ontology and process lifetime.
# ----------------------------------------------------------------------
def execute_case(directory, mode, *args):
	if mode == 'native':
		os.execv(sys.executable, [sys.executable, os.path.join(os.environ['ALMASI_PATH'], 'almasi.o/root/test.py')])
	elif mode in ('p14', 'peer'):
		p14 = runpy.run_path(os.environ['P14_SOURCE'])
		library = os.environ['ALMASI_PATH']
		if mode == 'p14':
			p14['run']('verify', directory, args[0], library, [])
		else:
			p14['verify_processes'](library, directory)
	elif mode == 'disk':
		disk = import_module('consistency_disk_memory')
		if args[0] == 'remote':
			disk.remote(directory, bool(int(args[1])))
		else:
			meta = disk.run_child(directory, 'seed').split('META ')[-1].strip()
			print(disk.run_child(directory, 'local', meta, args[1]), end='', flush=True)
	elif mode == 'drop':
		publication = import_module('consistency_transaction_identity')
		meta = json.loads(publication.run_child(directory, 'seed-drop').split('DROP_META ')[-1])
		publication.TIMEOUT = 8
		publication.check_drop(directory, meta)
	elif mode == 'birth':
		native = import_module('consistency_native_transaction')
		native.check_birth(directory, True)
	elif mode == 'projection':
		exact = import_module('consistency_exact_source')
		meta = exact.run_child(directory, 'seed-projection').split('META ')[-1].strip()
		print(exact.run_child(directory, args[0], meta), end='', flush=True)
	elif mode == 'race':
		atomic = import_module('consistency_atomic_publication')
		meta = json.loads(atomic.run_child(directory, 'seed').split('META ')[-1])
		atomic.TIMEOUT = 8
		if args[0] == 'ready':
			atomic.check_ready(directory, meta['list'], True)
		elif args[0] == 'cycle':
			atomic.check_cycle(directory, meta['cycle'], False)
		else:
			atomic.check_race(directory, meta[args[0]], args[0], args[1:], True)
	elif mode == 'allocator':
		classes = import_module('consistency_class_read')
		path = classes.install_source()
		try:
			classes.check_version(directory, args[0], True)
		finally:
			os.remove(path)
	elif mode == 'generic':
		automatic = import_module('consistency_automatic_source')
		o         = import_module('almasi').o
		root = os.path.join(o.__path__, automatic.FIXTURE_DIRECTORY)
		os.makedirs(root, exist_ok=True)
		try:
			for name, source in automatic.FIXTURES.items():
				with open(os.path.join(root, name), 'x') as file:
					file.write(source)
			if args:
				generic = import_module('consistency_generic_restoration')
				print(generic.run_child(args[0]), end='', flush=True)
			else:
				for action in FIXTURE_MODES:
					try:
						print(automatic.run_child(action), end='', flush=True)
					except AssertionError as error:
						print('GENERIC_CASE_FAILURE', action, error, flush=True)
		finally:
			for name in automatic.FIXTURES:
				path = os.path.join(root, name)
				if os.path.exists(path):
					os.remove(path)
	elif mode.endswith('.py'):
		arguments = [directory if arg == 'STORE' else arg for arg in args]
		os.execv(sys.executable, [sys.executable, os.path.join(os.environ['WITNESS_PATH'], mode), *arguments])
	else:
		module = import_module(mode)
		getattr(module, args[0])(directory, *args[1:])


# Preserve every independent result even when an earlier witness fails.
# ----------------------------------------------------------------------
def run_command(command, env, timeout):
	process = subprocess.Popen(
		command,
		env               = env,
		stdout            = subprocess.PIPE,
		stderr            = subprocess.STDOUT,
		text              = True,
		start_new_session = True,
	)

	try:
		output, _ = process.communicate(timeout=timeout)
		status = process.returncode
	except subprocess.TimeoutExpired:
		os.killpg(process.pid, signal.SIGKILL)
		output, _ = process.communicate()
		status = 124

	return status, output


# Run all established families without modifying the runtime or native tests.
# ----------------------------------------------------------------------
def run_suite(source, work):
	destination = os.path.join(work, 'witnesses')
	prepare_witnesses(source, destination)
	env = dict(os.environ, WITNESS_PATH=destination, PYTHONPATH=destination)
	failures = []

	for name, *args in WITNESSES:
		print('CASE_BEGIN ' + name, flush=True)
		with tempfile.TemporaryDirectory(prefix='o-consolidated-') as directory:
			status, output = run_command([sys.executable, os.path.join(destination, os.path.basename(__file__)), 'case', directory, *args], env, TIMEOUT)
		print(output, end='', flush=True)
		print('CASE_EXIT ' + json.dumps({'name': name, 'status': status}), flush=True)
		if status:
			failures.append(name)

	print('SUITE_RESULT ' + json.dumps({'failed_processes': failures, 'total': len(WITNESSES)}), flush=True)
	return int(bool(failures))


# Run the unmodified standard workload on identical pinned dependencies.
# ----------------------------------------------------------------------
def run_benchmark(work, benchmark):
	library = os.environ['ALMASI_PATH']
	link = os.path.join(library, 'almasi.o')
	samples = {(mode, variant): [] for mode in ('graph', 'tree') for variant in ('master', 'candidate')}
	failures = []

	for round_index in range(ROUNDS):
		for mode in ('graph', 'tree'):
			order = ('master', 'candidate') if round_index % 2 == 0 else ('candidate', 'master')
			for variant in order:
				if os.path.islink(link):
					os.unlink(link)
				os.symlink(os.path.join(work, variant), link)
				command = [sys.executable, benchmark, '--size', str(SIZE), '--workload', 'expanded', '--_mode', mode, '--_json']
				status, output = run_command(command, os.environ, TIMEOUT)
				if status == 0:
					row = json.loads([line for line in output.splitlines() if line.startswith('{')][-1])
					samples[(mode, variant)].append(row)
					print('STANDARD_SAMPLE ' + json.dumps({'round': round_index, 'mode': mode, 'variant': variant, 'values': row}), flush=True)
				else:
					print(output, flush=True)
					failures.append((mode, variant, round_index, status))

	for mode in ('graph', 'tree'):
		before = samples[(mode, 'master')]
		after  = samples[(mode, 'candidate')]
		if len(before) == len(after) == ROUNDS:
			for name in before[0]:
				a = median(row[name] for row in before)
				b = median(row[name] for row in after)
				print('STANDARD_RESULT ' + json.dumps({'mode': mode, 'operation': name, 'master_us': a, 'candidate_us': b, 'delta_pct': (b/a-1)*100}), flush=True)

	print('STANDARD_FAILURES ' + json.dumps(failures), flush=True)
	return int(bool(failures))


if __name__ == '__main__':
	if sys.argv[1] == 'case':
		execute_case(*sys.argv[2:])
	elif sys.argv[1] == 'suite':
		sys.exit(run_suite(*sys.argv[2:]))
	else:
		sys.exit(run_benchmark(*sys.argv[2:]))
