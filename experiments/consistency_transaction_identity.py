import json
import os
import subprocess
import sys
import tempfile

from functools     import partial
from threading     import Event, Thread
from unittest.mock import patch

import lmdb

from almasi import o

from consistency_native_transaction import apply_candidate as group_birth
from consistency_scoped_write       import replace
from multiprocess_write_consistency import TIMEOUT, start

UNDEFINED = o.Undefined


# Move birth registration to the initializer boundary in a disposable copy.
# ----------------------------------------------------------------------
def apply_candidate(root, late):
	group_birth(os.path.join(root, 't_meta.py'))

	if late:
		for relative, changes in (
			('t.py', (
				('\t\to.services.Cache.register(self)\n\n', ''),
			)),
			('t_meta.py', (
				(
					'\t\t\t\t\tself.__init__(__value__)\n\n\t\treturn self',
					'\t\t\t\t\tself.__init__(__value__)\n\n\t\t\to.services.Cache.register(self)\n\n\t\treturn self',
				),
				(
					'\t\t\t\tentity = cls.__read__(name)',
					'\t\t\t\tentity = cls.__read__(name)\n\t\t\t\to.services.Cache.register(entity)',
				),
				(
					'\t\t\t\tinstance = cls.__read__(name)',
					'\t\t\t\tinstance = getattr(cls, name)',
				),
			)),
			('services/cache.py', (
				(
					'\t\t\tself.entities[entity.id]        = entity\n\t\t\tself.entities[entity.__proto__] = entity',
					'\t\t\tself.entities.update({entity.id: entity, entity.__proto__: entity})',
				),
			)),
		):
			path = os.path.join(root, relative)
			with open(path) as file:
				text = file.read()
			for before, after in changes:
				text = replace(text, before, after)
			compile(text, path, 'exec')
			with open(path, 'w') as file:
				file.write(text)


# Use the native source-backed constructor contract, not a mock constructor.
# ----------------------------------------------------------------------
def install_fixture():
	root = os.path.join(o.__path__, 'tests_runtime')
	os.makedirs(root, exist_ok=True)
	path = os.path.join(root, 'self_publication.py')
	assert not os.path.exists(path)

	with open(path, 'w') as file:
		file.write(
			'from almasi import o\n\n'
			'class SelfPublication(o.T):\n'
			'\tpeer = o.F(o.T, default=None)\n\n'
			'\tdef __init__(self):\n'
			"\t\tobject.__setattr__(self, '_lookups', (o.services.Entity.get(self.id), o.services.Entity.get(self.__proto__)))\n"
			'\t\tself.peer = self\n'
		)
	return path


# Observe a native self-reference and both identity routes in the initializer.
# ----------------------------------------------------------------------
def check_self(directory, late):
	start(directory, False)
	cls  = o.tests_runtime.SelfPublication
	node = cls()
	memory = o.services.Memory
	first, second = node._lookups
	canonical = first is second is node
	assert first.id == second.id == node.id
	assert canonical != late
	assert memory.get(node.__proto__ + '.peer') == node.id
	assert o.services.Cache.entities[node.id] is o.services.Cache.entities[node.__proto__]
	assert (o.services.Entity.get(node.id) is node) != late
	print('SELF ' + json.dumps({'late': late, 'same_python_object': canonical, 'field_identity': node.peer is node, 'persistent_edge': True, 'aliases_agree': True}), flush=True)


# Observe only committed records through a distinct raw LMDB process.
# ----------------------------------------------------------------------
def inspect(directory, identifier, proto):
	with lmdb.open(directory, readonly=True, lock=True, max_dbs=1) as env:
		with env.begin() as tx:
			result = {
				'id'    : tx.get(f'ids/{identifier}'.encode()) is not None,
				'room'  : tx.get(proto.encode()) is not None,
				'value' : tx.get((proto + '.__value__').encode()) is not None,
			}
	print('RAW ' + json.dumps(result), flush=True)


# Hold the outer native transaction after an inner constructor returns.
# ----------------------------------------------------------------------
def hold_outer(entered, release, captured, errors, abort):
	try:
		with o.services.Memory.write():
			node = o.Int(91)
			captured.append(node)
			entered.set()
			assert release.wait(timeout=TIMEOUT)
			if abort:
				raise ValueError('outer abort')
	except ValueError as error:
		if str(error) != 'outer abort' or not abort:
			errors.append(repr(error))
	except BaseException as error:
		errors.append(repr(error))


# Distinguish a completely initialized wrapper from a committed entity.
# ----------------------------------------------------------------------
def check_outer(directory, abort):
	start(directory, False)
	entered  = Event()
	release  = Event()
	captured = []
	errors   = []
	worker   = Thread(target=hold_outer, args=(entered, release, captured, errors, abort))
	worker.start()
	try:
		assert entered.wait(timeout=TIMEOUT)
		node = captured[0]
		before = read_raw(directory, node.id, node.__proto__)
		assert not any(before.values())
		other = o.services.Entity.get(node.id)
		assert other is node and other.__value__ == 91
	finally:
		release.set()
		worker.join(timeout=TIMEOUT)
	assert not worker.is_alive() and not errors, errors
	after = read_raw(directory, node.id, node.__proto__)
	assert all(after.values()) != abort
	assert (node.id in o.services.Cache.entities) != abort
	assert other is node and other.__value__ == 91
	print('OUTER ' + json.dumps({'abort': abort, 'before': before, 'after': after, 'other_thread_obtained_ready_uncommitted': True, 'caller_still_holds_wrapper': True}), flush=True)


# Persist an ordinary class instance for the independent cold-load/drop race.
# ----------------------------------------------------------------------
def seed_drop(directory):
	start(directory, False)
	cls = o.T.extend('PublicationDrop', first=int)
	node = cls(first=91)
	o.V.hold = node
	print('DROP_META ' + json.dumps({'id': node.id, 'proto': node.__proto__, 'class': cls.id}), flush=True)


# Suspend just the first fully hydrated candidate before native registration.
# ----------------------------------------------------------------------
def pause_register(register, identifier, entered, release, entity):
	if entity.id == identifier and not entered.is_set():
		entered.set()
		assert release.wait(timeout=TIMEOUT)
	register(entity)


# Retain actual thread results and unexpected exceptions.
# ----------------------------------------------------------------------
def acquire(identifier, results, errors):
	try:
		results.append(o.services.Entity.get(identifier))
	except BaseException as error:
		errors.append(repr(error))


# Prove that atomic installation of both aliases does not prevent resurrection.
# ----------------------------------------------------------------------
def check_drop(directory, meta):
	start(directory, False)
	o.services.Entity.get(meta['class'])
	cache = o.services.Cache
	identifier = meta['id']
	proto = meta['proto']
	assert identifier not in cache.entities and proto not in cache.entities
	entered = Event()
	release = Event()
	results = []
	errors = []
	worker = Thread(target=acquire, args=(identifier, results, errors))
	with patch.object(cache, 'register', partial(pause_register, cache.register, identifier, entered, release)):
		worker.start()
		try:
			assert entered.wait(timeout=TIMEOUT)
			other = o.services.Entity.get(identifier)
			assert other.first == 91
			assert cache.entities[identifier] is cache.entities[proto] is other
			other.drop()
			assert identifier not in cache.entities and proto not in cache.entities
			assert not any(read_raw(directory, identifier, proto).values())
		finally:
			release.set()
			worker.join(timeout=TIMEOUT)
	assert not worker.is_alive() and not errors and len(results) == 1, errors
	ghost = results[0]
	assert ghost is not other
	assert cache.entities[identifier] is cache.entities[proto] is ghost
	assert not any(read_raw(directory, identifier, proto).values())
	print('RESURRECTION ' + json.dumps({'aliases_agree': True, 'ghost_published': True, 'room_exists': False}), flush=True)


# Start every independent native witness with a bounded process lifetime.
# ----------------------------------------------------------------------
def run_child(directory, mode, *args):
	result = subprocess.run(
		[sys.executable, __file__, directory, mode, *args],
		capture_output = True,
		text = True,
		timeout = TIMEOUT * 2,
	)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Decode the raw observer result without consulting any O cache.
# ----------------------------------------------------------------------
def read_raw(directory, identifier, proto):
	return json.loads(run_child(directory, 'raw', str(identifier), proto).split('RAW ')[-1])


# Separate initializer, outer commit and lifetime witnesses.
# ----------------------------------------------------------------------
def run_experiments(late):
	path = install_fixture()
	try:
		with tempfile.TemporaryDirectory(prefix='o-publication-self-') as directory:
			print(run_child(directory, 'self', str(int(late))), end='', flush=True)
		if late:
			with tempfile.TemporaryDirectory(prefix='o-publication-drop-') as directory:
				meta = run_child(directory, 'seed-drop').split('DROP_META ')[-1].strip()
				print(run_child(directory, 'drop', meta), end='', flush=True)
		else:
			for abort in (False, True):
				with tempfile.TemporaryDirectory(prefix='o-publication-outer-') as directory:
					print(run_child(directory, 'outer', str(int(abort))), end='', flush=True)
	finally:
		os.remove(path)


if __name__ == '__main__':
	if len(sys.argv) == 4 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2], sys.argv[3] == 'late')
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1] == 'late')
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'self':
			check_self(directory, bool(int(sys.argv[3])))
		elif mode == 'outer':
			check_outer(directory, bool(int(sys.argv[3])))
		elif mode == 'seed-drop':
			seed_drop(directory)
		elif mode == 'drop':
			check_drop(directory, json.loads(sys.argv[3]))
		elif mode == 'raw':
			inspect(directory, int(sys.argv[3]), sys.argv[4])
