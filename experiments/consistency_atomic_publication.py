import json
import os
import subprocess
import sys
import tempfile

from difflib       import unified_diff
from functools     import partial
from threading     import Barrier, Event, Thread
from unittest.mock import patch

from almasi import o

from consistency_class_read import apply_candidate as patch_class_read
from consistency_scoped_write import replace
from multiprocess_write_consistency import TIMEOUT, start

UNDEFINED = o.Undefined


# Retain the existing registry and choose the first completed object.
# ----------------------------------------------------------------------
def patch_cache(source):
	return replace(
		source,
		'\t\t\tself.entities[entity.id]        = entity\n\t\t\tself.entities[entity.__proto__] = entity\n',
		'\t\tentity = self.entities.setdefault(entity.id, entity)\n'
		'\t\tself.entities[entity.__proto__] = entity\n'
		'\t\treturn entity\n',
	)


# Move cold registration to the caller; leave birth behavior unchanged.
# ----------------------------------------------------------------------
def patch_root(source):
	source = replace(source, '\t\to.services.Cache.register(self)\n\n', '')
	return replace(
		source,
		"\t\t\tself    = sub_cls.__read__(f'_{version}')\n",
		"\t\t\tself    = sub_cls.__read__(f'_{version}')\n"
		'\t\t\to.services.Cache.register(self)\n',
	)


# Return the canonical choice through the common cold resolution path.
# ----------------------------------------------------------------------
def patch_meta(source):
	source = replace(
		source,
		'\t\t\t\tinstance = cls.__read__(name)',
		'\t\t\t\tinstance = getattr(cls, name)',
	)
	source = replace(
		source,
		'\t\t\t\tentity = cls.__read__(name)',
		'\t\t\t\tentity = o.services.Cache.register(cls.__read__(name))',
	)
	return replace(
		source,
		'\t\t\t\tentity = cls.__class__.__load__(cls, name)',
		'\t\t\t\tentity = cls.__class__.__load__(cls, name)\n'
		'\t\t\t\tentity = o.services.Cache.entities.get(entity_id, entity)',
	)


# Edit only the disposable native runtime and report its source deltas.
# ----------------------------------------------------------------------
def apply_candidate(root):
	for relative, transform in (
		('services/cache.py', patch_cache),
		('t.py', patch_root),
		('t_meta.py', patch_meta),
	):
		path = os.path.join(root, relative)
		with open(path) as file:
			before = file.read()
		if relative == 't_meta.py':
			patch_class_read(path)
		with open(path) as file:
			after = transform(file.read())
		compile(after, path, 'exec')
		with open(path, 'w') as file:
			file.write(after)
		lines = list(unified_diff(before.splitlines(), after.splitlines()))
		print('PATCH ' + json.dumps({'file': relative, 'added': sum(x.startswith('+') and not x.startswith('+++') for x in lines), 'removed': sum(x.startswith('-') and not x.startswith('---') for x in lines)}), flush=True)


# Persist actual independent targets while keeping their wrappers rooted.
# ----------------------------------------------------------------------
def seed(directory):
	start(directory, False)
	ordinary_type = o.T.extend('PublicationNode', first=int)
	ordinary = ordinary_type(first=91)
	sequence = o.List([91])
	atom = o.Int(91)
	o.V.hold = o.List([ordinary, sequence, atom])
	cycle = o.Dict({})
	cycle[cycle] = 91
	o.V.cycle = cycle
	cold_type = o.T.extend('PublicationClass', first=int)
	meta = {
		name: {'id': entity.id, 'proto': entity.__proto__, 'class': type(entity).id}
		for name, entity in (('ordinary', ordinary), ('list', sequence), ('atom', atom), ('cycle', cycle))
	}
	meta['class'] = {'id': cold_type.id, 'proto': cold_type.__proto__}
	print('META ' + json.dumps(meta), flush=True)


# Warm only the actual target's class; verify both aliases are cold.
# ----------------------------------------------------------------------
def warm(meta):
	if 'class' in meta:
		o.services.Entity.get(meta['class'])
	cache = o.services.Cache.entities
	assert meta['id'] not in cache and meta['proto'] not in cache


# Resolve through native acquisition paths rather than calling a mock loader.
# ----------------------------------------------------------------------
def acquire(meta, route):
	if route == 'id':
		return o.services.Entity.get(meta['id'])
	if route == 'proto':
		return o.services.Entity.get(meta['proto'])
	cls = o.services.Entity.get(meta['class'])
	if route == 'direct':
		return getattr(cls, meta['proto'].rsplit('.', 1)[1])
	return next(entity for entity in cls.__instances__() if entity.id == meta['id'])


# Inspect the required fully initialized surface of the actual wrapper.
# ----------------------------------------------------------------------
def verify(entity, kind):
	if kind == 'ordinary':
		assert entity.first == 91
	elif kind == 'list':
		assert list(entity) == [91]
	elif kind == 'atom':
		assert entity.__value__ == 91
	elif kind == 'class':
		assert entity._.first.type is o.Int


# Preserve exceptions from worker threads.
# ----------------------------------------------------------------------
def collect_result(operation, results, errors):
	try:
		results.append(operation())
	except BaseException as error:
		errors.append(repr(error))


# Preserve the actual P6 pre-registration barrier, returning the choice.
# ----------------------------------------------------------------------
def wait_register(register, identifier, barrier, entity):
	if entity.id == identifier:
		barrier.wait(timeout=TIMEOUT)
	return register(entity)


# Both native acquisition paths arrive at the actual registration boundary.
# ----------------------------------------------------------------------
def check_race(directory, meta, kind, routes, candidate):
	start(directory, False)
	warm(meta)
	cache = o.services.Cache
	barrier = Barrier(2)
	results = []
	errors = []
	workers = [
		Thread(target=collect_result, args=(partial(acquire, meta, route), results, errors))
		for route in routes
	]
	with patch.object(cache, 'register', partial(wait_register, cache.register, meta['id'], barrier)):
		for worker in workers:
			worker.start()
		for worker in workers:
			worker.join(timeout=TIMEOUT)
	assert not any(worker.is_alive() for worker in workers) and not errors, errors
	assert len(results) == 2 and all(entity.id == meta['id'] for entity in results)
	for entity in results:
		verify(entity, kind)
	same = results[0] is results[1]
	assert same == candidate
	assert cache.entities[meta['id']] is cache.entities[meta['proto']]
	assert any(entity is cache.entities[meta['id']] for entity in results)
	print('RACE ' + json.dumps({'kind': kind, 'routes': routes, 'candidate': candidate, 'canonical': same}), flush=True)


# Pause only the first native List loader; allow the second to complete.
# ----------------------------------------------------------------------
def wait_load(load, identifier, entered, release, entity):
	if entity.id == identifier and not entered.is_set():
		entered.set()
		assert release.wait(timeout=TIMEOUT)
	load(entity)


# Prove that no incomplete wrapper is returned by cold lookup.
# ----------------------------------------------------------------------
def check_ready(directory, meta, candidate):
	start(directory, False)
	warm(meta)
	entered = Event()
	release = Event()
	results = []
	errors = []
	first = Thread(target=collect_result, args=(partial(acquire, meta, 'id'), results, errors))
	second = Thread(target=collect_result, args=(partial(acquire, meta, 'proto'), results, errors))
	with patch.object(o.List, '__load_items__', autospec=True, side_effect=partial(wait_load, o.List.__load_items__, meta['id'], entered, release)):
		first.start()
		try:
			assert entered.wait(timeout=TIMEOUT)
			second.start()
			second.join(timeout=TIMEOUT)
			assert not second.is_alive() and not errors and len(results) == 1
			ready = '__items__' in results[0].__dict__
			assert ready == candidate
			if ready:
				verify(results[0], 'list')
		finally:
			release.set()
			first.join(timeout=TIMEOUT)
			if second.ident is not None:
				second.join(timeout=TIMEOUT)
	assert not first.is_alive() and not second.is_alive() and not errors
	assert len(results) == 2 and results[0] is results[1]
	verify(results[0], 'list')
	print('READINESS ' + json.dumps({'candidate': candidate, 'second_ready': ready, 'eventual_identity': True}), flush=True)


# Detect a second recursive hydration instead of permitting stack overflow.
# ----------------------------------------------------------------------
def count_cycle(load, identifier, attempts, entity):
	if entity.id == identifier:
		attempts.append(entity)
		if len(attempts) > 1:
			raise RuntimeError('recursive hydration')
	load(entity)


# Preserve the known counterexample to unconditional late publication.
# ----------------------------------------------------------------------
def check_cycle(directory, meta, candidate):
	start(directory, False)
	warm(meta)
	attempts = []
	failed = False
	with patch.object(o.Dict, '__load_items__', autospec=True, side_effect=partial(count_cycle, o.Dict.__load_items__, meta['id'], attempts)):
		try:
			entity = acquire(meta, 'id')
		except RuntimeError as error:
			assert str(error) == 'recursive hydration'
			failed = True
	assert failed == candidate
	if not failed:
		assert entity[entity] == 91
	print('CYCLE ' + json.dumps({'candidate': candidate, 'recursive': failed, 'attempts': len(attempts)}), flush=True)


# Pause a newborn atomic value before its native initializer persists it.
# ----------------------------------------------------------------------
def pause_birth(cast, entered, release, captured, entity, value):
	captured.append(entity)
	entered.set()
	assert release.wait(timeout=TIMEOUT)
	cast(entity, value)


# Show that the unchanged birth path exposes incomplete committed identity.
# ----------------------------------------------------------------------
def check_birth(directory, candidate):
	start(directory, False)
	cls = o.Int
	entered = Event()
	release = Event()
	captured = []
	results = []
	errors = []
	worker = Thread(target=collect_result, args=(partial(cls, 92), results, errors))
	with patch.object(cls, '__cast_in__', autospec=True, side_effect=partial(pause_birth, cls.__cast_in__, entered, release, captured)):
		worker.start()
		try:
			assert entered.wait(timeout=TIMEOUT)
			entity = captured[0]
			memory = o.services.Memory
			with memory.read():
				room = memory.has(entity.__proto__)
				value_missing = memory.get(entity.__proto__ + '.__value__', UNDEFINED) is UNDEFINED
			other = o.services.Entity.get(entity.id)
			incomplete = '__value__' not in other.__dict__
			assert room and value_missing and other is entity and incomplete
		finally:
			release.set()
			worker.join(timeout=TIMEOUT)
	assert not worker.is_alive() and not errors and results == [entity]
	assert entity.__value__ == 92
	print('BIRTH ' + json.dumps({'candidate': candidate, 'committed_room': room, 'missing_value': value_missing, 'incomplete_wrapper': incomplete}), flush=True)


# Expose the exact boundary between single-id selection and alias publication.
# ----------------------------------------------------------------------
class PausedRegistry(dict):

	# Preserve the real dict operation and pause only the target election.
	# ----------------------------------------------------------------------
	def setdefault(self, key, default=None):
		winner = super().setdefault(key, default)
		if key == self.identifier:
			self.entered.set()
			assert self.release.wait(timeout=TIMEOUT)
		return winner


# Check actual native drop while one alias is still unpublished.
# ----------------------------------------------------------------------
def check_removal(directory, meta):
	start(directory, False)
	warm(meta)
	cache = o.services.Cache
	registry = PausedRegistry(cache.entities)
	registry.identifier = meta['id']
	registry.entered = Event()
	registry.release = Event()
	cache.entities = registry
	results = []
	errors = []
	worker = Thread(target=collect_result, args=(partial(acquire, meta, 'id'), results, errors))
	worker.start()
	try:
		assert registry.entered.wait(timeout=TIMEOUT)
		entity = acquire(meta, 'id')
		assert meta['proto'] not in registry and entity.id == meta['id']
		failed = False
		try:
			entity.drop()
		except KeyError:
			failed = True
		assert not o.services.Memory.has(meta['proto'])
	finally:
		registry.release.set()
		worker.join(timeout=TIMEOUT)
	assert not worker.is_alive() and not errors
	ghost = registry.get(meta['proto']) is entity and meta['id'] not in registry
	assert failed and ghost
	print('REMOVAL ' + json.dumps({'key_error': failed, 'ghost_alias': ghost, 'room_exists': False}), flush=True)


# Launch one clean process for each independent cold scenario.
# ----------------------------------------------------------------------
def run_child(directory, mode, *args):
	result = subprocess.run(
		[sys.executable, __file__, directory, mode, *args],
		capture_output = True,
		text           = True,
		timeout        = TIMEOUT * 2,
	)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Run the frozen positive and negative controls without changing production.
# ----------------------------------------------------------------------
def run_experiments(candidate):
	flag = str(int(candidate))
	with tempfile.TemporaryDirectory(prefix='o-atomic-publication-') as directory:
		meta = json.loads(run_child(directory, 'seed').split('META ')[-1])
		for kind, routes in (
			('ordinary', ('id', 'id')),
			('ordinary', ('id', 'proto')),
			('list', ('direct', 'id')),
			('atom', ('direct', 'enumeration')),
			('class', ('id', 'proto')),
		):
			print(run_child(directory, 'race', json.dumps(meta[kind]), kind, json.dumps(routes), flag), end='', flush=True)
		print(run_child(directory, 'ready', json.dumps(meta['list']), flag), end='', flush=True)
		print(run_child(directory, 'cycle', json.dumps(meta['cycle']), flag), end='', flush=True)
		print(run_child(directory, 'birth', flag), end='', flush=True)
		if candidate:
			print(run_child(directory, 'removal', json.dumps(meta['ordinary'])), end='', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 3 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2])
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1] == 'candidate')
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'seed':
			seed(directory)
		elif mode == 'race':
			check_race(directory, json.loads(sys.argv[3]), sys.argv[4], json.loads(sys.argv[5]), bool(int(sys.argv[6])))
		elif mode == 'ready':
			check_ready(directory, json.loads(sys.argv[3]), bool(int(sys.argv[4])))
		elif mode == 'cycle':
			check_cycle(directory, json.loads(sys.argv[3]), bool(int(sys.argv[4])))
		elif mode == 'birth':
			check_birth(directory, bool(int(sys.argv[3])))
		elif mode == 'removal':
			check_removal(directory, json.loads(sys.argv[3]))
