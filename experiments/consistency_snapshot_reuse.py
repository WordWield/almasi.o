import json
import os
import re
import subprocess
import sys
import tempfile

from functools     import partial
from statistics    import median
from threading     import Thread
from time          import perf_counter_ns
from unittest.mock import patch

from almasi import o

import consistency_authoritative_snapshot as reference

from consistency_scoped_write import replace
from multiprocess_write_consistency import TIMEOUT, start, receive, signal

UNDEFINED = o.Undefined
KEY = 'experiment/snapshot/value'
GROUPS = 5
COUNT = 20000


# Share only the immutable decoded facts of the exact native committed snapshot.
# ----------------------------------------------------------------------
def apply_candidate(path, stamp):
	with open(path) as file:
		before = file.read()
	source = before
	source, count = re.subn(
		r'(?m)^(\t+)self\.tx +\= None$',
		r'\1self.tx = None\n\1self._values = None',
		source,
	)
	assert count == 2, count
	source = replace(
		source,
		'\t\tself.depth += 1\n',
		'''		if not self.write and self.depth == 0:
			env = self.memory.env
			identifier = self.tx.id()
			snapshot = self.memory._snapshot

			if snapshot is None or snapshot[0] is not env or snapshot[1] != identifier:
				snapshot = (env, identifier, {})
				self.memory._snapshot = snapshot

			self._values = snapshot[2]

		self.depth += 1
''',
	)
	begin = source.index('\tdef get(self, key, default=UNDEFINED):', source.index('class MemoryBatch:'))
	end   = source.index('\t# Check whether key exists', begin)
	source = source[:begin] + '''	def get(self, key, default=UNDEFINED):
		memory = self.memory
		name   = str(key)
		values = self._values

		if values is not None and name in values:
			value = values[name]
		else:
			data = self.tx.get(name.encode('utf-8'))
			value = UNDEFINED if data is None else memory.from_bytes(data)
			if values is not None and (value is UNDEFINED or type(value) in (int, str, bytes, bool, float, type(None))):
				values[name] = value

		return default if value is UNDEFINED else value

''' + source[end:]
	source, count = re.subn(r'(?m)^(\t\tself\._transactions +\= local\(\))$', r'\1\n\t\tself._snapshot = None', source)
	assert count == 1, count

	if stamp:
		before_get = '''		if batch is not None and batch.tx is not None:
			value = batch.get(key, default)
		else:
			with self.read() as batch:
				value = batch.get(key, default)

		return value
'''
		after_get = '''		if batch is not None and batch.tx is not None:
			return batch.get(key, default)

		batch = self._transactions.__dict__.get('read')
		if batch is not None and batch.tx is not None:
			return batch.get(key, default)

		snapshot = self._snapshot
		if snapshot is not None and snapshot[0] is self.env:
			name = str(key)
			values = snapshot[2]
			if name in values and snapshot[1] == self.env.info()['last_txnid']:
				value = values[name]
				return default if value is UNDEFINED else value

		with self.read() as batch:
			return batch.get(key, default)
'''
		source = replace(source, before_get, after_get)

	compile(source, path, 'exec')
	with open(path, 'w') as file:
		file.write(source)
	from difflib import unified_diff
	lines = list(unified_diff(before.splitlines(), source.splitlines()))
	# Report delta from the actual input again below if this is the reference.
	print('MEMO_PATCH ' + json.dumps({'stamp': stamp, 'added': sum(x.startswith('+') and not x.startswith('+++') for x in lines), 'removed': sum(x.startswith('-') and not x.startswith('---') for x in lines)}), flush=True)


# Independent committed writes, without notification-dependent correctness.
# ----------------------------------------------------------------------
def peer(directory, value):
	start(directory, False)
	memory = o.services.Memory
	memory.set(KEY, value, ())
	print('PEER ' + json.dumps({'value': value, 'id': memory.env.info()['last_txnid']}), flush=True)


# Verify same owner and competing reader values without consulting memo internals.
# ----------------------------------------------------------------------
def check(directory):
	start(directory, False)
	memory = o.services.Memory
	memory.set(KEY, 1, ())
	assert memory.get(KEY) == 1
	assert memory.get('experiment/missing', 3) == 3
	assert memory.get('experiment/missing', 4) == 4
	assert not memory.has('experiment/missing')
	memory.set('experiment/none', None, ())
	assert memory.get('experiment/none', 4) is None
	assert memory.has('experiment/none')
	memory.set(123, 91, ())
	assert memory.get('123') == memory.get(123) == 91
	memory.set('experiment/mutable', [1], ())
	mutable = memory.get('experiment/mutable')
	mutable.append(2)
	assert memory.get('experiment/mutable') == [1]
	memory.set('experiment/prefix/a', 4, ())
	assert memory.get('experiment/prefix/a') == 4
	memory.unset_all('experiment/prefix/', ())
	assert memory.get('experiment/prefix/a', 5) == 5
	assert not memory.has('experiment/prefix/a')

	# A local writer must never mutate the committed reader's observation.
	# --------------------------------------------------------------
	with memory.write() as batch:
		batch.set(KEY, 2, ())
		batch.set(KEY, 3, ())
		assert memory.get(KEY) == 3
		result = []
		reader = Thread(target=lambda: result.append(memory.get(KEY)))
		reader.start()
		reader.join(TIMEOUT)
		assert not reader.is_alive() and result == [1], result
	assert memory.get(KEY) == 3

	try:
		with memory.write() as batch:
			aborted = batch.tx.id()
			batch.set(KEY, 4, ())
			assert memory.get(KEY) == 4
			raise ValueError('abort')
	except ValueError:
		pass
	assert memory.get(KEY) == 3
	with memory.write() as batch:
		assert batch.tx.id() == aborted
		batch.set(KEY, 5, ())
	assert memory.get(KEY) == 5

	# A retained reader must not reuse a newer reader's memo.
	# --------------------------------------------------------------
	with memory.read() as batch:
		assert memory.get(KEY) == 5
		old_id = batch.tx.id()
		for value in (6, 7):
			result = subprocess.run(
				[sys.executable, __file__, directory, 'peer', str(value)],
				capture_output=True, text=True, timeout=TIMEOUT,
			)
			assert result.returncode == 0, result.stderr
			report = json.loads(result.stdout.split('PEER ')[-1])
			assert report['id'] > old_id
			result = []
			reader = Thread(target=lambda: result.append(memory.get(KEY)))
			reader.start()
			reader.join(TIMEOUT)
			assert not reader.is_alive() and result == [value], result
			assert memory.get(KEY) == 5
			assert batch.get(KEY) == 5

	assert memory.get(KEY) == 7
	with memory.env.begin() as tx:
		assert memory.from_bytes(tx.get(KEY.encode())) == 7
	print('SNAPSHOT exact mutable/default/delete, local isolation, abort-ID reuse, pinned old/new and peer commit', flush=True)


# Compare actual native hit costs and observe read transaction/decode counts.
# ----------------------------------------------------------------------
def benchmark(directory):
	start(directory, False)
	memory = o.services.Memory
	memory.set(KEY, 91, ())
	memory.set('experiment/large', b'x'*8000, ())
	memory.set('experiment/mutable', [1, 2], ())
	memory.get(KEY)

	for name, operation in (
		('scalar', partial(memory.get, KEY)),
		('large', partial(memory.get, 'experiment/large')),
		('missing', partial(memory.get, 'experiment/missing')),
		('mutable', partial(memory.get, 'experiment/mutable')),
		('stamp', memory.env.info),
	):
		for scoped in (False, True):
			samples = []
			for _ in range(GROUPS):
				before = perf_counter_ns()
				if scoped:
					with memory.read():
						for _ in range(COUNT):
							operation()
				else:
					for _ in range(COUNT):
						operation()
				samples.append((perf_counter_ns() - before) / COUNT)
			print('MEMO_BENCH ' + json.dumps({'operation': name, 'scoped': scoped, 'median_ns': median(samples), 'samples_ns': samples}), flush=True)

	with memory.env.begin() as tx:
		key = KEY.encode()
		before = perf_counter_ns()
		for _ in range(COUNT):
			tx.get(key)
		print('RAW_GET_NS ' + str((perf_counter_ns() - before) / COUNT), flush=True)

	before = perf_counter_ns()
	for _ in range(COUNT):
		with memory.env.begin() as tx:
			pass
	print('RAW_OPEN_NS ' + str((perf_counter_ns() - before) / COUNT), flush=True)

	# Count actual native opens and decode calls without timing mocks.
	# --------------------------------------------------------------
	batch_type = type(memory.read())
	enter = batch_type.__enter__
	opens = []
	def on_enter(batch):
		if batch.tx is None:
			opens.append(True)
		return enter(batch)

	for scoped in (False, True):
		opens.clear()
		with patch.object(batch_type, '__enter__', on_enter):
			with patch.object(memory, 'from_bytes', wraps=memory.from_bytes) as decode:
				if scoped:
					with memory.read():
						for _ in range(100):
							assert memory.get(KEY) == 91
				else:
					for _ in range(100):
						assert memory.get(KEY) == 91
				print('MEMO_COUNTS ' + json.dumps({'scoped': scoped, 'opens': len(opens), 'decodes': decode.call_count}), flush=True)

	snapshot = memory.__dict__.get('_snapshot')
	print('MEMO_SIZE ' + str(len(snapshot[2]) if snapshot else 0), flush=True)


# Execute separate real native stores for each focused diagnostic.
# ----------------------------------------------------------------------
def run(mode):
	print('VARIANT ' + mode, flush=True)
	for action in ('check', 'bench'):
		with tempfile.TemporaryDirectory(prefix='o_snapshot_reuse_') as directory:
			result = subprocess.run(
				[sys.executable, __file__, directory, action],
				capture_output=True, text=True, timeout=TIMEOUT*3,
			)
			print(result.stdout, end='', flush=True)
			assert result.returncode == 0, result.stderr


if __name__ == '__main__':
	if len(sys.argv) == 4 and sys.argv[1] == 'patch':
		root, mode = sys.argv[2:]
		if mode == 'integrated':
			reference.apply_candidate(root, True)
		apply_candidate(os.path.join(root, 'services/memory.py'), mode != 'memo')
	elif len(sys.argv) == 2:
		run(sys.argv[1])
	elif sys.argv[2] == 'check':
		check(sys.argv[1])
	elif sys.argv[2] == 'bench':
		benchmark(sys.argv[1])
	elif sys.argv[2] == 'peer':
		peer(sys.argv[1], int(sys.argv[3]))
