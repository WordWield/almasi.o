import json
import subprocess
import sys
import tempfile

from functools     import partial
from unittest.mock import patch

import lmdb

from almasi import o

from multiprocess_write_consistency import (
	TIMEOUT, read_atom, read_key, receive, signal, start,
)

CLASS_NAME = 'ColdVersionClass'


# Wait at the actual class publication after the version has been captured.
# ----------------------------------------------------------------------
def pause_write(write, identifier, cls, fields):
	if cls.id == identifier:
		print('CAPTURED ' + str(cls.__version__), flush=True)
		assert sys.stdin.readline().strip() == 'GO'
	return write(cls, fields)


# Persist a named class but leave its instances unborn.
# ----------------------------------------------------------------------
def seed_class(directory):
	start(directory, False)
	cls = o.T.extend(CLASS_NAME, first=int)
	print('CLASS ' + json.dumps({'id': cls.id, 'proto': cls.__proto__}), flush=True)


# Materialize a cold class while a remote process advances its version.
# ----------------------------------------------------------------------
def load_class(directory, identifier):
	start(directory, False)
	cache = o.services.Cache
	proto = o.services.Id.get(identifier)
	assert identifier not in cache.entities and proto not in cache.entities
	with patch.object(o.TMeta, '__write__', side_effect=partial(pause_write, o.TMeta.__write__, identifier)):
		cls = o.services.Entity.get(identifier)
	print('LOADED ' + str(cls.__version__), flush=True)
	assert sys.stdin.readline().strip() == 'ALLOCATE'
	node = cls(first=92)
	print('ALLOCATED ' + json.dumps({'id': node.id, 'proto': node.__proto__}), flush=True)


# Advance the native allocator and retain its first object in the persistent graph.
# ----------------------------------------------------------------------
def allocate(directory):
	start(directory, False)
	cls = getattr(o.T, CLASS_NAME)
	node = cls(first=91)
	o.V.anchor = node
	print('ALLOCATED ' + json.dumps({'id': node.id, 'proto': node.__proto__, 'root': o.V.__proto__}), flush=True)


# Independently inspect class version and original rooted object's value.
# ----------------------------------------------------------------------
def inspect(directory, class_proto, node):
	with lmdb.open(directory, readonly=True, lock=True, max_dbs=1) as env:
		with env.begin() as tx:
			result = {
				'version': read_key(tx, class_proto + '.__version__'),
				'value': read_atom(tx, read_key(tx, node['proto'] + '.first')),
				'root_id': read_key(tx, node['root'] + '.anchor'),
			}
	return result


# Run one independent interpreter in the same isolated ontology.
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


# Observe the remote commit before resuming the stale class publication.
# ----------------------------------------------------------------------
def check_version(directory):
	meta = json.loads(run_mode(directory, 'seed').split('CLASS ')[-1])
	process = subprocess.Popen(
		[sys.executable, __file__, directory, 'load', str(meta['id'])],
		stdin  = subprocess.PIPE,
		stdout = subprocess.PIPE,
		text   = True,
	)
	try:
		captured = int(receive(process, 'CAPTURED '))
		assert captured == 0
		first = json.loads(run_mode(directory, 'allocate').split('ALLOCATED ')[-1])
		before = inspect(directory, meta['proto'], first)
		assert before == {'version': 1, 'value': 91, 'root_id': first['id']}, before
		signal(process, 'GO')
		loaded = int(receive(process, 'LOADED '))
		reset = inspect(directory, meta['proto'], first)
		assert loaded == 0 and reset['version'] == 0 and reset['value'] == 91, reset
		signal(process, 'ALLOCATE')
		second = json.loads(receive(process, 'ALLOCATED '))
		assert process.wait(timeout=TIMEOUT) == 0
		after = inspect(directory, meta['proto'], first)
		assert first['id'] == second['id'] and first['proto'] == second['proto']
		assert after['root_id'] == first['id'] and after['value'] == 92, after
		print('VERSION_REWIND ' + json.dumps({'before': before, 'reset': reset, 'after': after, 'same_id': True}), flush=True)
	finally:
		if process.poll() is None:
			process.kill()
		process.wait(timeout=TIMEOUT)


# Persist a graph whose key resolution recursively needs its own identity.
# ----------------------------------------------------------------------
def seed_cycle(directory):
	start(directory, False)
	mapping = o.Dict({})
	mapping[mapping] = 11
	o.V.cycle = mapping
	print('CYCLE ' + str(mapping.id), flush=True)


# Verify actual native cold resolution of a non-atomic self-key.
# ----------------------------------------------------------------------
def check_cycle(directory, identifier):
	start(directory, False)
	assert identifier not in o.services.Cache.entities
	mapping = o.services.Entity.get(identifier)
	assert mapping[mapping] == 11
	print('CYCLE_NATIVE ' + json.dumps({'self_key': True}), flush=True)


# Suppress only the target registration and detect its recursive acquisition.
# ----------------------------------------------------------------------
def defer_registration(register, identifier, attempts, entity):
	if entity.id == identifier:
		attempts.append(entity)
		if len(attempts) > 1:
			raise RuntimeError('recursive cold identity')
	else:
		register(entity)


# Establish whether post-hydration registration alone can preserve graph cycles.
# ----------------------------------------------------------------------
def check_deferred(directory, identifier):
	start(directory, False)
	cache = o.services.Cache
	assert identifier not in cache.entities
	attempts = []
	failed = False
	with patch.object(cache, 'register', partial(defer_registration, cache.register, identifier, attempts)):
		try:
			o.services.Entity.get(identifier)
		except RuntimeError as error:
			assert str(error) == 'recursive cold identity', error
			failed = True
	assert failed and len(attempts) == 2 and attempts[0] is not attempts[1]
	assert identifier not in cache.entities
	print('CYCLE_DEFERRED ' + json.dumps({'recursive_acquisitions': len(attempts), 'failed': failed}), flush=True)


# Execute the two follow-up witnesses without rerunning accepted diagnostics.
# ----------------------------------------------------------------------
def run_experiments():
	with tempfile.TemporaryDirectory(prefix='o-class-version-') as directory:
		check_version(directory)
	with tempfile.TemporaryDirectory(prefix='o-recursive-identity-') as directory:
		identifier = run_mode(directory, 'seed-cycle').split('CYCLE ')[-1].strip()
		print(run_mode(directory, 'cycle', identifier), end='', flush=True)
		print(run_mode(directory, 'deferred', identifier), end='', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 1:
		run_experiments()
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'seed':
			seed_class(directory)
		elif mode == 'load':
			load_class(directory, int(sys.argv[3]))
		elif mode == 'allocate':
			allocate(directory)
		elif mode == 'seed-cycle':
			seed_cycle(directory)
		elif mode == 'cycle':
			check_cycle(directory, int(sys.argv[3]))
		elif mode == 'deferred':
			check_deferred(directory, int(sys.argv[3]))
