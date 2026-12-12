import json
import os
import subprocess
import sys
import tempfile

from difflib       import unified_diff
from functools     import partial
from statistics    import median
from threading     import Event, RLock, Thread, current_thread
from time          import perf_counter_ns
from unittest.mock import patch

from almasi import o

from consistency_native_transaction import apply_candidate as group_birth, benchmark, check_failure
from consistency_scoped_write import replace
from consistency_transaction_identity import install_fixture, read_raw
from multiprocess_write_consistency import TIMEOUT, start

UNDEFINED = o.Undefined
GROUPS    = 5
COUNT     = 20000


# Wrap a method body only in the disposable source under test.
# ----------------------------------------------------------------------
def wrap_body(source, signature, stop, before, after):
	begin = source.index(signature) + len(signature)
	end   = source.index(stop, begin)
	body  = source[begin:end].rstrip('\n')
	return source[:begin] + before + '\n'.join('\t' + line if line else line for line in body.split('\n')) + '\n' + after + '\n\n' + source[end:]


# Retain new identities only until the existing outer batch resolves.
# ----------------------------------------------------------------------
def patch_memory(source, gated):
	source = replace(source, '\n\t\tself.removed = None\n', '\n\t\tself.removed = None\n\t\tself._born   = None\n')
	source = replace(source, '\t\t\t\tremoved = self.removed\n', '\t\t\t\tremoved = self.removed\n\t\t\t\tborn    = self._born\n')
	source = replace(source, '\t\t\t\tself.removed = None\n', '\t\t\t\tself.removed = None\n\t\t\t\tself._born   = None\n')
	source = replace(
		source,
		'\t\t\t\tif not committed and self.write:',
		'\t\t\t\tif committed and self.write and born:\n'
		'\t\t\t\t\tfor entity in born.values():\n'
		'\t\t\t\t\t\to.services.Cache.register(entity)\n\n'
		'\t\t\t\tif not committed and self.write:',
	)
	if gated:
		source = replace(source, 'from threading import local', 'from threading import local, RLock')
		source = replace(source, '\t\tself._transactions  = local()', '\t\tself._publication_lock = RLock()\n\t\tself._transactions  = local()')
		source = replace(
			source,
			'\t\t\tself.ctx    = self.memory.env.begin(write=self.write)\n\t\t\tself.tx     = self.ctx.__enter__()',
			'\t\t\tif self.write:\n\t\t\t\tself.memory._publication_lock.acquire()\n'
			'\t\t\ttry:\n\t\t\t\tself.ctx = self.memory.env.begin(write=self.write)\n'
			'\t\t\t\tself.tx  = self.ctx.__enter__()\n'
			'\t\t\texcept BaseException:\n\t\t\t\tif self.write:\n'
			'\t\t\t\t\tself.memory._publication_lock.release()\n\t\t\t\traise',
		)
		source = wrap_body(
			source,
			'\tdef __exit__(self, exc_type, exc, tb):\n',
			'\t# Track a zone',
			'\t\touter = self.write and self.depth == 1\n\t\ttry:\n',
			'\t\tfinally:\n\t\t\tif outer:\n\t\t\t\tself.memory._publication_lock.release()',
		)
	return source


# Keep committed registry and batch-owned identity distinct.
# ----------------------------------------------------------------------
def patch_cache(source):
	source = replace(
		source,
		'\tdef register(self, entity):\n',
		'\tdef register(self, entity):\n'
		"\t\tbatch = o.services.Memory._transactions.__dict__.get('write')\n"
		'\t\tif not isinstance(entity, type) and entity.id not in self.entities and batch is not None and batch.tx is not None:\n'
		'\t\t\tif batch._born is None:\n\t\t\t\tbatch._born = {}\n'
		'\t\t\tbatch._born.setdefault(entity.id, entity)\n\t\t\treturn\n\n',
	)
	return replace(
		source,
		'\tdef unregister(self, entity):\n',
		'\tdef unregister(self, entity):\n'
		"\t\tbatch = o.services.Memory._transactions.__dict__.get('write')\n"
		'\t\tif batch is not None and batch._born and batch._born.get(entity.id) is entity:\n'
		'\t\t\tdel batch._born[entity.id]\n\t\t\treturn\n\n',
	)


# Preserve the original fast lookup, resolving storage only on a miss.
# ----------------------------------------------------------------------
def patch_entity(source, gated):
	before = """		if entity is UNDEFINED:
			if   isinstance(id_or_proto, int) : proto = o.services.Id.get(id_or_proto, UNDEFINED)
			elif isinstance(id_or_proto, str) : proto = id_or_proto

		if proto is not UNDEFINED:
			entity = eval(proto)
"""
	after = """		if entity is UNDEFINED:
			if   isinstance(id_or_proto, int) : proto = o.services.Memory.get(f'ids/{id_or_proto}', UNDEFINED)
			elif isinstance(id_or_proto, str) : proto = id_or_proto

			if proto is not UNDEFINED:
				entity = eval(proto)
"""
	if gated:
		body = after.split('\n')[1:]
		after = '		if entity is UNDEFINED:\n			with o.services.Memory._publication_lock:\n'
		after += '				entity = o.services.Cache.entities.get(id_or_proto, UNDEFINED)\n'
		after += '				if entity is UNDEFINED:\n'
		after += '\n'.join('\t\t' + line if line else line for line in body)
	return replace(source, before, after)


# Resolve a batch-owned identity on the same native class/instance paths.
# ----------------------------------------------------------------------
def patch_meta(source, gated):
	source = replace(
		source,
		'\t\tentity      = o.services.Cache.entities.get(entity_id, None)\n',
		'\t\tentity      = o.services.Cache.entities.get(entity_id, None)\n'
		'\t\tif entity is None:\n'
		"\t\t\tbatch = o.services.Memory._transactions.__dict__.get('write')\n"
		'\t\t\tif batch is not None and batch._born:\n'
		'\t\t\t\tentity = batch._born.get(entity_id)\n',
	)
	source = replace(source, '\t\t\t\tinstance = cls.__read__(name)', '\t\t\t\tinstance = getattr(cls, name)')
	if gated:
		for kind, load in (('class_name', 'cls.__class__.__load__(cls, name)'), ('instance_version', 'cls.__read__(name)')):
			before = (
				f'\t\tif o.TMeta.is_{kind}(name):\n'
				'\t\t\tif entity is None and o.services.Memory.has(proto):\n'
				f'\t\t\t\tentity = {load}\n'
			)
			after = (
				f'\t\tif o.TMeta.is_{kind}(name):\n'
				'\t\t\tif entity is None:\n'
				'\t\t\t\twith o.services.Memory._publication_lock:\n'
				'\t\t\t\t\tentity = o.services.Cache.entities.get(entity_id)\n'
				'\t\t\t\t\tif entity is None and o.services.Memory.has(proto):\n'
				f'\t\t\t\t\t\tentity = {load}\n'
			)
			source = replace(source, before, after)
	return source


# Apply temporary source changes and report actual line deltas.
# ----------------------------------------------------------------------
def apply_candidate(root, gated):
	for relative, transform in (
		('services/memory.py', partial(patch_memory, gated=gated)),
		('services/cache.py', patch_cache),
		('services/entity.py', partial(patch_entity, gated=gated)),
		('t_meta.py', partial(patch_meta, gated=gated)),
	):
		path = os.path.join(root, relative)
		with open(path) as file:
			before = file.read()
		if relative == 't_meta.py':
			group_birth(path)
		with open(path) as file:
			after = transform(file.read())
		compile(after, path, 'exec')
		with open(path, 'w') as file:
			file.write(after)
		lines = list(unified_diff(before.splitlines(), after.splitlines()))
		print('PATCH ' + json.dumps({'file': relative, 'added': sum(x.startswith('+') and not x.startswith('+++') for x in lines), 'removed': sum(x.startswith('-') and not x.startswith('---') for x in lines)}), flush=True)


# Preserve real constructor recursion without sharing an uncommitted wrapper.
# ----------------------------------------------------------------------
def check_self(directory):
	start(directory, False)
	cls = o.tests_runtime.SelfPublication
	cache = o.services.Cache.entities
	with o.services.Memory.write():
		node = cls()
		assert node._lookups[0] is node._lookups[1] is node
		assert node.peer is node
		assert node.id not in cache and node.__proto__ not in cache
		assert o.services.Entity.get(node.id) is node
	assert cache[node.id] is cache[node.__proto__] is node
	assert o.services.Memory.get(node.__proto__ + '.peer') == node.id
	print('SELF canonical, batch-local', flush=True)


# Use a real outer transaction and report its owned identity to the schedule.
# ----------------------------------------------------------------------
def hold_outer(entered, release, captured, errors, abort):
	try:
		with o.services.Memory.write():
			node = o.Int(91)
			captured.append(node)
			assert o.services.Entity.get(node.id) is node
			entered.set()
			assert release.wait(timeout=TIMEOUT)
			if abort:
				raise ValueError('outer abort')
	except ValueError as error:
		if not abort or str(error) != 'outer abort':
			errors.append(repr(error))
	except BaseException as error:
		errors.append(repr(error))


# Instrument actual contention without sleeps or changing lock semantics.
# ----------------------------------------------------------------------
class ObservedLock:
	def __init__(self, lock, blocked):
		self.lock    = lock
		self.blocked = blocked

	def acquire(self):
		if not self.lock.acquire(blocking=False):
			self.blocked.set()
			self.lock.acquire()

	def release(self):
		self.lock.release()

	def __enter__(self):
		self.acquire()
		return self

	def __exit__(self, *args):
		self.release()


# Observe native ID/proto lookup without reading another thread's staged object.
# ----------------------------------------------------------------------
def acquire(node, route, results, errors):
	try:
		if route == 'id':
			result = o.services.Entity.get(node.id)
		else:
			result = getattr(type(node), node.__proto__.rsplit('.', 1)[1])
		results.append(result)
	except AttributeError:
		results.append(UNDEFINED)
	except BaseException as error:
		errors.append(repr(error))


# Pause the actual registration after commit, not the earlier local registration.
# ----------------------------------------------------------------------
def pause_publication(register, captured, entered, release, entity):
	batch = o.services.Memory._transactions.__dict__.get('write')
	if captured and entity is captured[0] and batch is None:
		entered.set()
		assert release.wait(timeout=TIMEOUT)
	register(entity)


# Verify isolation, rollback and the commit-to-publication interval.
# ----------------------------------------------------------------------
def check_outer(directory, gated, abort, gap, route):
	start(directory, False)
	o.Int
	memory = o.services.Memory
	cache  = o.services.Cache
	entered = Event()
	release = Event()
	published = Event()
	finish = Event()
	blocked = Event()
	captured = []
	errors = []
	results = []
	if gated:
		memory._publication_lock = ObservedLock(memory._publication_lock, blocked)
	writer = Thread(target=hold_outer, args=(entered, release, captured, errors, abort))
	reader = None
	with patch.object(cache, 'register', partial(pause_publication, cache.register, captured, published, finish)):
		writer.start()
		try:
			assert entered.wait(timeout=TIMEOUT)
			node = captured[0]
			assert node.id not in cache.entities and node.__proto__ not in cache.entities
			assert not any(read_raw(directory, node.id, node.__proto__).values())
			if gap:
				release.set()
				assert published.wait(timeout=TIMEOUT)
				assert all(read_raw(directory, node.id, node.__proto__).values())
			reader = Thread(target=acquire, args=(node, route, results, errors))
			reader.start()
			if gated:
				assert blocked.wait(timeout=TIMEOUT)
				assert not results
			else:
				reader.join(timeout=TIMEOUT)
				assert not reader.is_alive() and not errors and len(results) == 1
				if gap:
					assert results[0] is not node and results[0].id == node.id
				else:
					assert results[0] is UNDEFINED
		finally:
			release.set()
			finish.set()
			writer.join(timeout=TIMEOUT)
			if reader is not None:
				reader.join(timeout=TIMEOUT)
	assert not writer.is_alive() and reader is not None and not reader.is_alive() and not errors
	assert len(results) == 1
	assert all(read_raw(directory, node.id, node.__proto__).values()) != abort
	if abort:
		assert results[0] is UNDEFINED and node.id not in cache.entities and node.__proto__ not in cache.entities
	elif gated:
		assert results[0] is node and cache.entities[node.id] is cache.entities[node.__proto__] is node
	elif gap:
		assert cache.entities[node.id] is results[0] and results[0] is not node
	else:
		assert cache.entities[node.id] is node
	print('OUTER ' + json.dumps({'gated': gated, 'abort': abort, 'gap': gap, 'route': route, 'same': results[0] is node, 'absent': results[0] is UNDEFINED, 'blocked': blocked.is_set()}), flush=True)


# Birth/drop cancellation and ordinary existing rollback are inverse cases.
# ----------------------------------------------------------------------
def check_drop(directory):
	start(directory, False)
	memory = o.services.Memory
	cache = o.services.Cache.entities
	with memory.write():
		node = o.Int(91)
		node.drop()
	assert node.id not in cache and node.__proto__ not in cache
	assert not any(read_raw(directory, node.id, node.__proto__).values())

	node = o.Int(92)
	try:
		with memory.write():
			node.drop()
			raise ValueError('rollback')
	except ValueError:
		pass
	assert cache[node.id] is cache[node.__proto__] is node
	assert o.services.Entity.get(node.id) is node and node.__value__ == 92
	assert all(read_raw(directory, node.id, node.__proto__).values())
	print('DROP cancellation and rollback preserved', flush=True)


# Compare only native warmed numeric and List acquisition.
# ----------------------------------------------------------------------
def hot(directory):
	start(directory, False)
	node = o.Int(91)
	sequence = o.List([node])
	get = o.services.Entity.get
	for name, operation in (('entity', partial(get, node.id)), ('list', partial(sequence.__getitem__, 0))):
		samples = []
		for _ in range(GROUPS):
			before = perf_counter_ns()
			for _ in range(COUNT):
				operation()
			samples.append((perf_counter_ns() - before) / COUNT)
		print('HOT ' + json.dumps({'name': name, 'median_ns': median(samples), 'samples_ns': samples}), flush=True)


# Run each actual native witness in an isolated process.
# ----------------------------------------------------------------------
def run_child(directory, mode, *args):
	result = subprocess.run([sys.executable, __file__, directory, mode, *args], capture_output=True, text=True, timeout=TIMEOUT * 3)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Keep variants independent and reuse existing benchmark contracts.
# ----------------------------------------------------------------------
def run_experiments(mode):
	gated = mode == 'gated'
	if mode != 'master':
		path = install_fixture()
		try:
			for action in ('self', 'drop', 'failure'):
				with tempfile.TemporaryDirectory(prefix='o-batch-owned-') as directory:
					print(run_child(directory, action), end='', flush=True)
			for abort, gap, route in ((False, False, 'id'), (True, False, 'id'), (False, True, 'id'), (False, True, 'proto')):
				with tempfile.TemporaryDirectory(prefix='o-batch-owned-') as directory:
					print(run_child(directory, 'outer', str(int(gated)), str(int(abort)), str(int(gap)), route), end='', flush=True)
		finally:
			os.remove(path)
	if mode in ('master', 'gated'):
		with tempfile.TemporaryDirectory(prefix='o-batch-hot-') as directory:
			print(run_child(directory, 'hot'), end='', flush=True)
		for tree in (False, True):
			with tempfile.TemporaryDirectory(prefix='o-batch-bench-') as directory:
				print(run_child(directory, 'bench', str(int(tree))), end='', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 4 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2], sys.argv[3] == 'gated')
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1])
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'self':
			check_self(directory)
		elif mode == 'drop':
			check_drop(directory)
		elif mode == 'failure':
			check_failure(directory, True)
		elif mode == 'outer':
			check_outer(directory, bool(int(sys.argv[3])), bool(int(sys.argv[4])), bool(int(sys.argv[5])), sys.argv[6])
		elif mode == 'hot':
			hot(directory)
		elif mode == 'bench':
			benchmark(directory, bool(int(sys.argv[3])))
