import json
import os
import subprocess
import sys
import tempfile

from threading     import Event, Thread, current_thread
from unittest.mock import patch

import lmdb

from almasi import o

from consistency_batch_publication import ObservedLock
from consistency_class_read import apply_candidate as class_read
from consistency_direct_identity import apply_candidate as direct_identity
from consistency_exact_source import apply_candidate as exact_source
from multiprocess_write_consistency import TIMEOUT, read_atom, read_key, receive, signal, start

OLD = {'field': 10, 'list': [20], 'dict': {'key': 30}, 'atom': 40, 'root': 50, 'default': 60}
NEW = {'field': 11, 'list': [20, 21], 'dict': {'key': 31}, 'atom': 41, 'root': 51, 'default': 61}


# Reuse the previously verified isolated candidates without production edits.
# ----------------------------------------------------------------------
def apply_candidate(root):
	direct_identity(root, 'child')
	exact_source(root)
	class_read(os.path.join(root, 't_meta.py'))


# Seed independent persisted observations, with no source-file dependency.
# ----------------------------------------------------------------------
def seed(directory):
	start(directory, False)
	cls = o.T.extend('DiskMemoryProbe', first=int, defaulted=o.F(int, default=60))
	record = cls(first=10)
	sequence = o.List([20])
	mapping = o.Dict({'key': 30})
	atom = o.Int(40)
	o.V.record = record
	o.V.sequence = sequence
	o.V.mapping = mapping
	o.V.atom_id = atom.id
	o.V.signal = 50
	# Keep the atom reachable without unwrapping it through a scalar field.
	o.V.atoms = o.List([atom])
	print('META ' + json.dumps({
		'record': record.__proto__, 'list': sequence.__proto__,
		'dict': mapping.__proto__, 'atom': atom.__proto__, 'atom_id': atom.id,
		'root': o.V.__proto__, 'class': cls.__proto__,
		'ids': [record.id, sequence.id, mapping.id, atom.id, o.V.id, cls.id],
	}), flush=True)


# Observe real committed LMDB independently of native caches.
# ----------------------------------------------------------------------
def raw(directory, meta):
	with lmdb.open(directory, readonly=True, lock=True, max_dbs=1) as env:
		with env.begin() as tx:
			def ids(proto, width):
				data = read_key(tx, proto + '.__items__') or b''
				return [int.from_bytes(data[i:i+8], 'little') for i in range(0, len(data), 8)]
			keys = ids(meta['dict'], 16)
			result = {
				'field': read_atom(tx, read_key(tx, meta['record'] + '.first')),
				'list': [read_atom(tx, identifier) for identifier in ids(meta['list'], 8)],
				'dict': {read_atom(tx, keys[i]): read_atom(tx, keys[i+1]) for i in range(0, len(keys), 2)},
				'atom': read_key(tx, meta['atom'] + '.__value__'),
				'root': read_atom(tx, read_key(tx, meta['root'] + '.signal')),
				'default': read_key(tx, meta['class'] + '._.defaulted.default'),
			}
	print('RAW ' + json.dumps(result), flush=True)


# Hold the exact same native wrappers across commits and notifications.
# ----------------------------------------------------------------------
def hold(meta):
	return o.V.record, o.V.sequence, o.V.mapping, o.services.Entity.get(meta['atom_id'])


# Use public field, collection and value access with no forced refresh.
# ----------------------------------------------------------------------
def observe(held):
	record, sequence, mapping, atom = held
	return {
		'field': record.first,
		'list': list(sequence),
		'dict': dict(mapping.items()),
		'atom': o.services.Entity.value(atom.id),
		'root': o.V.signal,
		'default': type(record).defaulted,
	}


# Change all values through their existing native operations.
# ----------------------------------------------------------------------
def mutate(held):
	record, sequence, mapping, atom = held
	record.first = 11
	sequence.append(21)
	mapping['key'] = 31
	atom.__cast_in__(41)
	o.V.signal = 51
	type(record).defaulted = 61


# Verify the held identities independently of observed value freshness.
# ----------------------------------------------------------------------
def same(held):
	return all(o.services.Entity.get(node.id) is node for node in held)


# Report exact disagreements rather than treating a green diagnostic as acceptance.
# ----------------------------------------------------------------------
def report(label, actual, expected, **extra):
	mismatch = [key for key in expected if actual[key] != expected[key]]
	print(label + ' ' + json.dumps({'actual': actual, 'expected': expected, 'mismatch': mismatch, **extra}, default=repr), flush=True)


# Hold actual IPC delivery until the independent reader has observed the commit.
# ----------------------------------------------------------------------
def writer(directory, meta, transport):
	start(directory, transport)
	held = hold(meta)
	if transport:
		o.services.ObjectChangeQueue.__flush__()
		send = o.services.Transport.send
		with patch.object(o.services.Transport, 'send') as delayed:
			with o.services.Memory.write():
				mutate(held)
			o.services.ObjectChangeQueue.__flush__()
			print('COMMITTED', flush=True)
			assert sys.stdin.readline().strip() == 'RELEASE'
			for call in delayed.call_args_list:
				send(*call.args, **call.kwargs)
	else:
		with o.services.Memory.write():
			mutate(held)
		print('COMMITTED', flush=True)
		assert sys.stdin.readline().strip() == 'RELEASE'


# Signal only after real Cache invalidation completed for every relevant owner.
# ----------------------------------------------------------------------
def reader(directory, meta, transport):
	start(directory, transport)
	held = hold(meta)
	assert observe(held) == OLD
	if transport:
		o.services.ObjectChangeQueue.__flush__()
	changed = set()
	done = Event()
	invalidate = o.services.Cache.invalidate

	def on_invalidate(ids):
		invalidate(ids)
		if ids is None:
			done.set()
		else:
			changed.update(ids)
			if set(meta['ids']) <= changed:
				done.set()

	with patch.object(o.services.Cache, 'invalidate', side_effect=on_invalidate):
		print('READY', flush=True)
		assert sys.stdin.readline().strip() == 'READ'
		report('REMOTE', observe(held), NEW, transport=transport, same_identity=same(held))
		if transport:
			assert sys.stdin.readline().strip() == 'DELIVERY'
			assert done.wait(timeout=TIMEOUT), sorted(changed)
			report('DELIVERED', observe(held), NEW, same_identity=same(held))
		else:
			assert sys.stdin.readline().strip() == 'DONE'


# Launch a native child with a bounded lifetime.
# ----------------------------------------------------------------------
def run_child(directory, mode, *args):
	result = subprocess.run([sys.executable, __file__, directory, mode, *args], capture_output=True, text=True, timeout=TIMEOUT * 3)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Compare raw data and warmed native access while the sender is withheld.
# ----------------------------------------------------------------------
def remote(directory, transport):
	meta = run_child(directory, 'seed').split('META ')[-1].strip()
	children = []
	try:
		b = subprocess.Popen([sys.executable, __file__, directory, 'reader', meta, str(int(transport))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
		children.append(b)
		receive(b, 'READY')
		a = subprocess.Popen([sys.executable, __file__, directory, 'writer', meta, str(int(transport))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
		children.append(a)
		receive(a, 'COMMITTED')
		actual = json.loads(run_child(directory, 'raw', meta).split('RAW ')[-1])
		assert actual == NEW, actual
		signal(b, 'READ')
		print('REMOTE ' + receive(b, 'REMOTE '), flush=True)
		signal(a, 'RELEASE')
		if transport:
			signal(b, 'DELIVERY')
			print('DELIVERED ' + receive(b, 'DELIVERED '), flush=True)
		else:
			signal(b, 'DONE')
		assert all(child.wait(timeout=TIMEOUT) == 0 for child in children)
	finally:
		for child in children:
			if child.poll() is None:
				child.kill()
			child.wait(timeout=TIMEOUT)


# Pause a real writer after its own staged observations.
# ----------------------------------------------------------------------
def hold_write(held, entered, release, failures, abort):
	try:
		with o.services.Memory.write():
			mutate(held)
			report('OWNER', observe(held), NEW, abort=abort)
			entered.set()
			assert release.wait(timeout=TIMEOUT)
			if abort:
				raise ValueError('abort')
	except ValueError as error:
		if not abort or str(error) != 'abort':
			failures.append(repr(error))
	except BaseException as error:
		failures.append(repr(error))


# Observe one native read at a time; record actual contention separately.
# ----------------------------------------------------------------------
def read_other(held, key, operation, finished, values, failures):
	try:
		values[key] = operation()
	except BaseException as error:
		failures[key] = repr(error)
	finally:
		finished.set()


# Observe the lock acquisition of each reader, without delaying its owner.
# ----------------------------------------------------------------------
class ReaderLock(ObservedLock):
	def __init__(self, lock, events):
		super().__init__(lock, Event())
		self.events = events

	def acquire(self):
		if not self.lock.acquire(blocking=False):
			name = current_thread().name
			if name in self.events:
				self.events[name].set()
			self.lock.acquire()


# Compare a held reader's view to the independent committed snapshot.
# ----------------------------------------------------------------------
def local(directory, meta, abort):
	start(directory, False)
	held = hold(meta)
	assert observe(held) == OLD
	record, sequence, mapping, atom = held
	memory = o.services.Memory
	entered = Event()
	release = Event()
	failures = []
	workers = []
	values = {}
	read_errors = {}
	events = {key: Event() for key in OLD}
	if '_publication_lock' in memory.__dict__:
		memory._publication_lock = ReaderLock(memory._publication_lock, events)

	worker = Thread(target=hold_write, args=(held, entered, release, failures, abort))
	worker.start()
	try:
		assert entered.wait(timeout=TIMEOUT), failures
		actual = json.loads(run_child(directory, 'raw', json.dumps(meta)).split('RAW ')[-1])
		assert actual == OLD, actual
		for key, operation in (
			('field', lambda: record.first),
			('list', lambda: list(sequence)),
			('dict', lambda: dict(mapping.items())),
			('atom', lambda: o.services.Entity.value(atom.id)),
			('root', lambda: o.V.signal),
			('default', lambda: type(record).defaulted),
		):
			reader = Thread(name=key, target=read_other, args=(held, key, operation, events[key], values, read_errors))
			workers.append(reader)
			reader.start()
			assert events[key].wait(timeout=TIMEOUT), key

		blocked = [key for key in OLD if key not in values and key not in read_errors]
		immediate = {key: values[key] for key in OLD if key in values}
		report('OTHER_THREAD', immediate, {key: actual[key] for key in immediate}, abort=abort, blocked=blocked, errors=read_errors, same_identity=same(held))
	finally:
		release.set()
		worker.join(timeout=TIMEOUT)
		for reader in workers:
			reader.join(timeout=TIMEOUT)

	assert not worker.is_alive() and not failures, failures
	assert all(not reader.is_alive() for reader in workers)
	expected = OLD if abort else NEW
	actual = json.loads(run_child(directory, 'raw', json.dumps(meta)).split('RAW ')[-1])
	assert actual == expected, actual
	if blocked:
		report('UNBLOCKED', {key: values[key] for key in blocked if key in values}, {key: expected[key] for key in blocked if key in values}, abort=abort, errors=read_errors)
	report('RESOLVED', observe(held), expected, abort=abort, same_identity=same(held))


# Keep each schedule independent and report all counterexamples.
# ----------------------------------------------------------------------
def run_experiments(mode):
	print('VARIANT ' + mode, flush=True)
	for transport in (False, True):
		with tempfile.TemporaryDirectory(prefix='o-disk-memory-') as directory:
			remote(directory, transport)
	for abort in (False, True):
		with tempfile.TemporaryDirectory(prefix='o-disk-memory-') as directory:
			meta = run_child(directory, 'seed').split('META ')[-1].strip()
			print(run_child(directory, 'local', meta, str(int(abort))), end='', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 3 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2])
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1])
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'seed':
			seed(directory)
		elif mode == 'raw':
			raw(directory, json.loads(sys.argv[3]))
		elif mode == 'writer':
			writer(directory, json.loads(sys.argv[3]), bool(int(sys.argv[4])))
		elif mode == 'reader':
			reader(directory, json.loads(sys.argv[3]), bool(int(sys.argv[4])))
		elif mode == 'local':
			local(directory, json.loads(sys.argv[3]), bool(int(sys.argv[4])))
