import json
import os
import subprocess
import sys
import tempfile

from statistics    import median
from time          import perf_counter_ns
from types         import SimpleNamespace
from unittest.mock import patch

import lmdb

from almasi import o

from consistency_scoped_write import replace
from multiprocess_write_consistency import TIMEOUT, receive, signal, start

UNDEFINED = o.Undefined
KEY       = 'experiment/transaction-id'
GROUPS    = 5
COUNT     = 50


# Preserve native construction, grouping its existing writes into one commit.
# ----------------------------------------------------------------------
def apply_candidate(path):
	with open(path) as file:
		source = file.read()
	before = """		self = cls.__new__(cls, __value__, **kwargs)

		if self is not __value__:
			if __value__ is UNDEFINED:
				self.__init__(**kwargs)
			else:
				self.__init__(__value__)

		return self
"""
	after = """		if isinstance(__value__, o.T) and (cls is o.T or isinstance(__value__, cls)):
			return cls.__new__(cls, __value__, **kwargs)

		with o.services.Memory.write():
			self = cls.__new__(cls, __value__, **kwargs)

			if self is not __value__:
				if __value__ is UNDEFINED:
					self.__init__(**kwargs)
				else:
					self.__init__(__value__)

		return self
"""
	source = replace(source, before, after)
	compile(source, path, 'exec')
	with open(path, 'w') as file:
		file.write(source)
	print('PATCH t_meta.py +10/-7 lines (disposable)', flush=True)


# Read the committed version directly from LMDB.
# ----------------------------------------------------------------------
def committed(env):
	with env.begin() as tx:
		return tx.id()


# Exercise actual LMDB commit rules without assuming every writer advances ID.
# ----------------------------------------------------------------------
def check_transaction_ids(directory):
	with lmdb.open(directory, max_dbs=1) as env:
		with env.begin(write=True) as tx:
			tx.put(KEY.encode(), b'a')
		reports = []
		for name in ('empty', 'identical', 'change', 'missing-delete', 'existing-delete', 'put-delete', 'abort'):
			before = committed(env)
			tx = env.begin(write=True)
			identifier = tx.id()
			if name == 'identical':
				tx.put(KEY.encode(), b'a')
			elif name == 'change':
				tx.put(KEY.encode(), b'b')
			elif name == 'missing-delete':
				assert not tx.delete(b'missing')
			elif name == 'existing-delete':
				assert tx.delete(KEY.encode())
			elif name == 'put-delete':
				tx.put(b'temporary', b'1')
				tx.delete(b'temporary')
			elif name == 'abort':
				tx.put(KEY.encode(), b'c')
			if name == 'abort':
				tx.abort()
			else:
				tx.commit()
			after = committed(env)
			assert identifier == before + 1
			assert after in (before, identifier)
			assert env.info()['last_txnid'] == after
			reports.append({'operation': name, 'before': before, 'writer': identifier, 'after': after})
			if name in ('empty', 'abort'):
				peer = run_child(directory, 'peer-raw', name)
				print(peer, end='', flush=True)
				assert committed(env) == after + 1
		print('TX_IDS ' + json.dumps(reports), flush=True)

		with env.begin() as reader:
			old = reader.id()
			value = reader.get(KEY.encode())
			print(run_child(directory, 'peer-raw', 'reader'), end='', flush=True)
			with env.begin(write=True) as writer:
				assert writer.id() == old + 2
				assert reader.id() == old and reader.get(KEY.encode()) == value
				assert writer.get(KEY.encode()) == b'reader'
				print('PINNED ' + json.dumps({'reader': old, 'writer': writer.id()}), flush=True)


# Independently commit to an already opened environment.
# ----------------------------------------------------------------------
def peer_raw(directory, value):
	with lmdb.open(directory, max_dbs=1) as env:
		with env.begin(write=True) as tx:
			tx.put(KEY.encode(), value.encode() if value == 'reader' else b'a')
			tx.put(('peer/' + value).encode(), b'1')
			identifier = tx.id()
		print('PEER ' + json.dumps({'writer': identifier, 'committed': committed(env)}), flush=True)


# Persist two independent warmed collections.
# ----------------------------------------------------------------------
def seed_lists(directory):
	start(directory, False)
	o.V.first = o.List([1])
	o.V.second = o.List([2])
	print('META ' + json.dumps({'first': o.V.first.__proto__, 'second': o.V.second.__proto__}), flush=True)


# A peer modifies both views using actual native O.
# ----------------------------------------------------------------------
def peer_lists(directory):
	start(directory, False)
	with o.services.Memory.write() as batch:
		o.V.first.append(11)
		o.V.second.append(22)
		identifier = batch.tx.id()
	print('PEER_LISTS ' + str(identifier), flush=True)


# Show a local writer's contiguous transaction number proves no other view fresh.
# ----------------------------------------------------------------------
def check_provenance(directory):
	start(directory, False)
	first = o.V.first
	second = o.V.second
	assert list(first) == [1] and list(second) == [2]
	memory = o.services.Memory
	print('READY', flush=True)
	assert sys.stdin.readline().strip() == 'GO'
	with memory.write() as batch:
		identifier = batch.tx.id()
		first.__zone__.cache.clear()
		first.__load_items__()
		assert list(first) == [1, 11]
		batch.set('experiment/local', 1, first.id)
	with memory.write() as batch:
		assert batch.tx.id() == identifier + 1
		assert list(second) == [2]
		actual = batch.get(second.__proto__ + '.__items__')
		assert len(actual) == 16
		print('PROVENANCE ' + json.dumps({'validated_writer': identifier, 'next_writer': batch.tx.id(), 'stale_second': True}), flush=True)


# Hold a warmed process while an independent native peer mutates both lists.
# ----------------------------------------------------------------------
def run_provenance(directory):
	run_child(directory, 'seed-lists')
	process = subprocess.Popen([sys.executable, __file__, directory, 'provenance'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
	try:
		receive(process, 'READY')
		print(run_child(directory, 'peer-lists'), end='', flush=True)
		signal(process, 'GO')
		print('PROVENANCE ' + receive(process, 'PROVENANCE '), flush=True)
		assert process.wait(timeout=TIMEOUT) == 0
	finally:
		if process.poll() is None:
			process.kill()
		process.wait(timeout=TIMEOUT)


# Compare direct equality of existing encoded state to redundant decoding.
# ----------------------------------------------------------------------
def compare_reload(directory):
	start(directory, False)
	sequence = o.List(list(range(1000)))
	o.V.sequence = sequence
	memory = o.services.Memory
	zone = sequence.__zone__
	key = sequence.__proto__ + '.__items__'
	cached = zone.get('__items__')
	assert len(cached) == 8000
	for name in ('decode', 'compare'):
		samples = []
		with memory.write() as batch:
			for _ in range(GROUPS):
				before = perf_counter_ns()
				for _ in range(100):
					value = batch.get(key)
					if name == 'decode':
						zone.cache['__items__'] = value
						sequence.__load_items__()
					else:
						assert value == cached
				samples.append((perf_counter_ns() - before) / 100000)
		print('RELOAD ' + json.dumps({'mode': name, 'median_us': median(samples), 'samples_us': samples}), flush=True)


# Pause the native atomic initializer before storing its scalar.
# ----------------------------------------------------------------------
def pause_birth(cast, entity, value):
	memory = o.services.Memory
	print('BIRTH ' + json.dumps({'id': entity.id, 'proto': entity.__proto__, 'early_cache': o.services.Entity.get(entity.id) is entity, 'missing_value': '__value__' not in entity.__dict__}), flush=True)
	assert sys.stdin.readline().strip() == 'GO'
	cast(entity, value)


# Perform an actual birth with its initializer paused.
# ----------------------------------------------------------------------
def birth(directory):
	start(directory, False)
	cast = o.Int.__cast_in__
	with patch.object(o.Int, '__cast_in__', autospec=True, side_effect=lambda entity, value: pause_birth(cast, entity, value)):
		node = o.Int(91)
	print('DONE ' + str(node.id), flush=True)


# Inspect logical LMDB bytes from an independent process.
# ----------------------------------------------------------------------
def inspect(directory, meta):
	with lmdb.open(directory, readonly=True, lock=True, max_dbs=1) as env:
		with env.begin() as tx:
			proto = meta['proto']
			return {
				'room': tx.get(proto.encode()) is not None,
				'id': tx.get(f"ids/{meta['id']}".encode()) is not None,
				'value': tx.get((proto + '.__value__').encode()) is not None,
			}


# Verify the persistent boundary without relying on the child's cache.
# ----------------------------------------------------------------------
def check_birth(directory, candidate):
	process = subprocess.Popen([sys.executable, __file__, directory, 'birth'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
	try:
		meta = json.loads(receive(process, 'BIRTH '))
		before = inspect(directory, meta)
		assert before == {'room': not candidate, 'id': not candidate, 'value': False}, before
		assert meta['early_cache'] and meta['missing_value']
		signal(process, 'GO')
		assert int(receive(process, 'DONE ')) == meta['id']
		assert process.wait(timeout=TIMEOUT) == 0
		after = inspect(directory, meta)
		assert all(after.values())
		print('BIRTH_RESULT ' + json.dumps({'candidate': candidate, 'before': before, 'after': after, 'early_cache': meta['early_cache']}), flush=True)
	finally:
		if process.poll() is None:
			process.kill()
		process.wait(timeout=TIMEOUT)


# Raise from the existing native initializer and retain its attempted identity.
# ----------------------------------------------------------------------
def fail_birth(captured, entity, value):
	captured.append(entity)
	raise ValueError('injected initializer failure')


# Compare logical records and cache identity after a failed actual birth.
# ----------------------------------------------------------------------
def check_failure(directory, candidate):
	start(directory, False)
	memory = o.services.Memory
	o.Int
	before = dict(memory.items())
	captured = []
	with patch.object(o.Int, '__cast_in__', autospec=True, side_effect=lambda entity, value: fail_birth(captured, entity, value)):
		try:
			o.Int(92)
		except ValueError as error:
			assert str(error) == 'injected initializer failure'
		else:
			raise AssertionError('missing failure')
	entity = captured[0]
	after = dict(memory.items())
	assert (before == after) == candidate
	assert memory.has(entity.__proto__) != candidate
	assert (entity.id in o.services.Cache.entities) != candidate
	node = o.Int(93)
	assert node.__value__ == 93 and o.services.Entity.get(node.id) is node
	print('FAILED_BIRTH ' + json.dumps({'candidate': candidate, 'conserved_records': before == after, 'aborted_evicted': entity.id not in o.services.Cache.entities or node.id == entity.id}), flush=True)

	before = dict(memory.items())
	try:
		with memory.write():
			aborted = o.Int(94)
			raise ValueError('outer abort')
	except ValueError:
		pass
	assert before == dict(memory.items())
	assert aborted.id not in o.services.Cache.entities
	print('OUTER_ROLLBACK preserved', flush=True)


# Count committed native transactions and actual mutation group costs.
# ----------------------------------------------------------------------
def benchmark(directory, tree):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start(path=directory, tree_mode=tree)
	memory = o.services.Memory
	cls = o.T.extend('BirthBench', first=int)
	mapping = o.Dict({'key': 0})
	sequence = o.List([0])
	record = cls(first=0)
	o.V.mapping = mapping
	o.V.sequence = sequence
	o.V.record = record
	node = o.Int(7)
	with patch.object(memory, 'write', wraps=memory.write) as writes:
		assert o.Int(node) is node
		assert writes.call_count == 0
	for name, operation in (
		('birth', lambda i: o.Int(i)),
		('dict', lambda i: mapping.__setitem__('key', i)),
		('list', lambda i: sequence.__setitem__(0, i)),
		('field', lambda i: setattr(record, 'first', i)),
	):
		samples = []
		before_id = memory.env.info()['last_txnid']
		for group in range(GROUPS):
			before = perf_counter_ns()
			for i in range(COUNT):
				operation(group * COUNT + i)
			samples.append((perf_counter_ns() - before) / (1000 * COUNT))
		after_id = memory.env.info()['last_txnid']
		print('BENCH ' + json.dumps({'tree': tree, 'operation': name, 'median_us': median(samples), 'samples_us': samples, 'committed_transactions': after_id - before_id}), flush=True)


# Invoke each actual scenario in an independent runtime.
# ----------------------------------------------------------------------
def run_child(directory, mode, *args):
	result = subprocess.run([sys.executable, __file__, directory, mode, *args], capture_output=True, text=True, timeout=TIMEOUT * 2)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Run only the frozen independent experiments and compatible benchmarks.
# ----------------------------------------------------------------------
def run_experiments(candidate):
	if not candidate:
		for mode in ('transaction-ids', 'provenance-parent', 'reload'):
			with tempfile.TemporaryDirectory(prefix='o-native-freshness-') as directory:
				print(run_child(directory, mode), end='', flush=True)
	with tempfile.TemporaryDirectory(prefix='o-birth-') as directory:
		check_birth(directory, candidate)
	with tempfile.TemporaryDirectory(prefix='o-failed-birth-') as directory:
		print(run_child(directory, 'failure', str(int(candidate))), end='', flush=True)
	for tree in (False, True):
		with tempfile.TemporaryDirectory(prefix='o-birth-bench-') as directory:
			print(run_child(directory, 'bench', str(int(tree))), end='', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 3 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2])
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1] == 'candidate')
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'transaction-ids':
			check_transaction_ids(directory)
		elif mode == 'peer-raw':
			peer_raw(directory, sys.argv[3])
		elif mode == 'seed-lists':
			seed_lists(directory)
		elif mode == 'peer-lists':
			peer_lists(directory)
		elif mode == 'provenance':
			check_provenance(directory)
		elif mode == 'provenance-parent':
			run_provenance(directory)
		elif mode == 'reload':
			compare_reload(directory)
		elif mode == 'birth':
			birth(directory)
		elif mode == 'failure':
			check_failure(directory, bool(int(sys.argv[3])))
		elif mode == 'bench':
			benchmark(directory, bool(int(sys.argv[3])))
