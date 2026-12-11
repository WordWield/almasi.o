import json
import subprocess
import sys
import tempfile

from functools  import partial
from statistics import median
from threading  import Barrier, Event, Thread
from time       import perf_counter_ns
from unittest.mock import patch

from almasi import o

from multiprocess_write_consistency import (
	TIMEOUT, mutate, receive, run_child, signal, snapshot, start, warm,
)

SIZES = (50, 1000)
REPEATS = 5
UNDEFINED = o.Undefined


# Read the native storage snapshot instead of a process-local Zone entry.
# ----------------------------------------------------------------------
def read_zone(zone, key, default=UNDEFINED):
	return zone.memory.get(f'{zone.prefix}{key}', default)


# Resolve existence directly from the same storage snapshot.
# ----------------------------------------------------------------------
def has_zone(zone, key):
	return zone.memory.has(f'{zone.prefix}{key}')


# Pause B after warming its native state until A has committed.
# ----------------------------------------------------------------------
def check_stale(directory, mode):
	start(directory, False)
	warm()
	assert sys.stdin.readline().strip() == 'GO'
	if mode == 'zone':
		zone_type = type(o.services.Garbage.refcounts)
		with patch.object(zone_type, 'get', read_zone), patch.object(zone_type, 'has', has_zone):
			mutate('b')
	else:
		mapping = o.V.mapping
		memory  = o.services.Memory
		with patch.object(memory, 'write', wraps=memory.write) as writes:
			failed = False
			try:
				del mapping['a']
			except KeyError:
				failed = True
			assert failed and writes.call_count == 0
			print('PREWRITE ' + json.dumps({'key_error': failed, 'write_calls': writes.call_count}), flush=True)


# Run one actual O child without sharing a Python cache.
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


# Compare stored collection and refcount outcomes with Zone bypass only.
# ----------------------------------------------------------------------
def check_mutations(directory, mode):
	meta    = json.loads(run_child(directory, 'prepare').split('META ')[-1])
	process = subprocess.Popen(
		[sys.executable, __file__, directory, mode],
		stdin  = subprocess.PIPE,
		stdout = subprocess.PIPE,
		text   = True,
	)
	try:
		initial = json.loads(receive(process, 'READY '))
		assert initial == {'dict': {}, 'list': [], 'first': 10, 'second': 20, 'count': 1}
		run_mode(directory, 'remote')
		middle = snapshot(directory, meta)
		assert set(middle['dict']) == {'a'} and middle['list'] == [11] and middle['target_count'] == 2
		meta['middle_id'] = middle['first_id']
		signal(process, 'GO')
		if mode == 'zone':
			receive(process, 'COMMITTED ')
			assert process.wait(timeout=TIMEOUT) == 0
			final = snapshot(directory, meta)
			assert set(final['dict']) == {'b'} and final['list'] == [22], final
			assert final['target_count'] == 3 and final['middle_id_count'] == 0, final
			print('ZONE_ONLY ' + json.dumps(final), flush=True)
		else:
			print('PREWRITE ' + receive(process, 'PREWRITE '), flush=True)
			assert process.wait(timeout=TIMEOUT) == 0
			assert set(snapshot(directory, meta)['dict']) == {'a'}
	finally:
		if process.poll() is None:
			process.kill()
		process.wait(timeout=TIMEOUT)


# Persist independent cold targets; the class is not a field type of V.
# ----------------------------------------------------------------------
def seed_identity(directory):
	start(directory, False)
	o.V.probe_list = o.List([11])
	cls = o.T.extend('ColdBoundaryClass', first=int)
	print('IDENTITIES ' + json.dumps({'list': o.V.probe_list.id, 'class': cls.id}), flush=True)


# Hold native List loading after base T.__read__ has already registered it.
# ----------------------------------------------------------------------
def wait_load(load, identifier, entered, release, entity):
	if entity.id == identifier:
		entered.set()
		assert release.wait(timeout=TIMEOUT)
	load(entity)


# Hold both native class creations just before Cache registration.
# ----------------------------------------------------------------------
def wait_register(register, identifier, barrier, entity):
	if entity.id == identifier:
		barrier.wait(timeout=TIMEOUT)
	register(entity)


# Resolve an actual O identity in an independent caller thread.
# ----------------------------------------------------------------------
def acquire(identifier, results, errors):
	try:
		results.append(o.services.Entity.get(identifier))
	except BaseException as error:
		errors.append(repr(error))


# Verify readiness independently of eventual canonical identity.
# ----------------------------------------------------------------------
def check_list(directory, identifier):
	start(directory, False)
	cache   = o.services.Cache
	entered = Event()
	release = Event()
	results = []
	errors  = []
	cls     = o.List
	proto   = o.services.Id.get(identifier)
	assert identifier not in cache.entities and proto not in cache.entities
	loader = Thread(target=acquire, args=(identifier, results, errors))
	reader = Thread(target=acquire, args=(identifier, results, errors))
	with patch.object(cls, '__load_items__', autospec=True, side_effect=partial(wait_load, cls.__load_items__, identifier, entered, release)):
		loader.start()
		try:
			assert entered.wait(timeout=TIMEOUT)
			reader.start()
			reader.join(timeout=TIMEOUT)
			assert not reader.is_alive() and not errors and len(results) == 1
			early = results[0]
			assert early is cache.entities[identifier]
			failed = False
			try:
				len(early)
			except AttributeError:
				failed = True
			assert failed, 'Published list was already usable'
		finally:
			release.set()
			loader.join(timeout=TIMEOUT)
			if reader.ident is not None:
				reader.join(timeout=TIMEOUT)
	assert not loader.is_alive() and not reader.is_alive() and not errors
	assert len(results) == 2 and results[0] is results[1] and list(early) == [11]
	print('EARLY_LIST ' + json.dumps({'same_identity': True, 'usable_before_load': not failed, 'after': list(early)}), flush=True)


# Reuse the original P6 scheduling boundary for a persisted cold class.
# ----------------------------------------------------------------------
def check_class(directory, identifier):
	start(directory, False)
	cache   = o.services.Cache
	proto   = o.services.Id.get(identifier)
	barrier = Barrier(2)
	results = []
	errors  = []
	assert identifier not in cache.entities and proto not in cache.entities
	workers = [Thread(target=acquire, args=(identifier, results, errors)) for _ in range(2)]
	with patch.object(cache, 'register', partial(wait_register, cache.register, identifier, barrier)):
		for worker in workers:
			worker.start()
		for worker in workers:
			worker.join(timeout=TIMEOUT)
	assert not any(worker.is_alive() for worker in workers) and not errors, errors
	assert len(results) == 2 and all(cls.id == identifier and cls._.first.type is o.Int for cls in results)
	assert results[0] is not results[1]
	assert cache.entities[identifier] is cache.entities[proto]
	assert any(cls is cache.entities[identifier] for cls in results)
	print('COLD_CLASS ' + json.dumps({'same_id': True, 'same_python_class': False, 'one_registered': True}), flush=True)


# Measure all-cache normalization without timing setup or creating new state.
# ----------------------------------------------------------------------
def measure_refresh(directory):
	start(directory, False)
	cache  = o.services.Cache
	memory = o.services.Memory
	objects = []
	for size in SIZES:
		objects.extend(o.T() for _ in range(size - len(objects)))
		times = []
		for _ in range(REPEATS):
			with memory.write():
				before = perf_counter_ns()
				cache.invalidate_all()
				times.append((perf_counter_ns() - before) / 1000)
		assert all(o.services.Entity.get(entity.id) is entity for entity in objects)
		print('REFRESH ' + json.dumps({'objects': size, 'cached_ids': sum(type(key) is int for key in cache.entities), 'median_us': median(times), 'samples_us': times}), flush=True)


# Keep each witness in an independently cleaned persistent store.
# ----------------------------------------------------------------------
def run_experiments():
	for mode in ('zone', 'delete'):
		with tempfile.TemporaryDirectory(prefix='o-boundaries-') as directory:
			check_mutations(directory, mode)
	for mode in ('list', 'class'):
		with tempfile.TemporaryDirectory(prefix='o-identity-boundaries-') as directory:
			identities = json.loads(run_mode(directory, 'seed').split('IDENTITIES ')[-1])
			print(run_mode(directory, mode, str(identities[mode])), end='', flush=True)
	with tempfile.TemporaryDirectory(prefix='o-refresh-boundaries-') as directory:
		print(run_mode(directory, 'refresh'), end='', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 1:
		run_experiments()
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'remote':
			start(directory, False)
			mutate('a')
		elif mode in ('zone', 'delete'):
			check_stale(directory, mode)
		elif mode == 'seed':
			seed_identity(directory)
		elif mode == 'list':
			check_list(directory, int(sys.argv[3]))
		elif mode == 'class':
			check_class(directory, int(sys.argv[3]))
		elif mode == 'refresh':
			measure_refresh(directory)
