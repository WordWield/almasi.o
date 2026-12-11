import json
import os
import select
import subprocess
import sys
import tempfile

from types         import SimpleNamespace
from unittest.mock import patch

import lmdb
import msgpack

from almasi import o

TIMEOUT = 45
COUNTER = 'experiment/counter'


# Read the actual LMDB records independently of O caches and startup GC.
# ----------------------------------------------------------------------
def snapshot(directory, meta):
	with lmdb.open(directory, readonly=True, lock=True, max_dbs=1) as env:
		with env.begin() as tx:
			result = {
				'dict': read_collection(tx, meta['dict'], 16),
				'list': read_collection(tx, meta['list'], 8),
				'first': read_atom(tx, read_key(tx, meta['record'] + '.first')),
				'second': read_atom(tx, read_key(tx, meta['record'] + '.second')),
				'first_id': read_key(tx, meta['record'] + '.first'),
				'target_count': read_key(tx, f"garbage/refcounts/{meta['target_id']}") or 0,
				'target_garbage': read_key(tx, f"garbage/items/{meta['target_id']}") is not None,
				'target_exists': read_key(tx, meta['target']) is not None,
				'left': read_collection(tx, meta['left'], 16),
				'right': read_collection(tx, meta['right'], 16),
				'counter': read_key(tx, COUNTER),
			}
			for name in ('old_id', 'middle_id', 'final_id'):
				if name in meta:
					result[name + '_count'] = read_key(tx, f"garbage/refcounts/{meta[name]}") or 0
	return result


# Decode one stored record.
# ----------------------------------------------------------------------
def read_key(tx, key):
	data = tx.get(key.encode())
	return msgpack.unpackb(data, raw=False, strict_map_key=False) if data is not None else None


# Resolve an atom through the stored ID registry.
# ----------------------------------------------------------------------
def read_atom(tx, identifier):
	proto = read_key(tx, f'ids/{identifier}')
	return read_key(tx, proto + '.__value__') if proto is not None else None


# Decode the native collection representation without O.
# ----------------------------------------------------------------------
def read_collection(tx, proto, width):
	data = read_key(tx, proto + '.__items__') or b''
	ids  = [int.from_bytes(data[i:i + 8], 'little') for i in range(0, len(data), 8)]
	if width == 16:
		result = {read_atom(tx, ids[i]): ids[i + 1] for i in range(0, len(ids), 2)}
	else:
		result = [read_atom(tx, identifier) for identifier in ids]
	return result


# Start the real ontology in an isolated application context.
# ----------------------------------------------------------------------
def start(directory, transport):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start(path=directory, multiprocess=transport)


# Seed rooted owners before the independent writers start.
# ----------------------------------------------------------------------
def prepare(directory):
	start(directory, False)
	probe = o.T.extend('ConsistencyProbe', first=int, second=int)
	o.V.mapping = o.Dict({})
	o.V.sequence = o.List([])
	o.V.record = probe(first=10, second=20)
	o.V.target = o.List([99])
	o.V.left = o.Dict({})
	o.V.right = o.Dict({})
	memory = o.services.Memory
	memory.set(COUNTER, 0, o.V.record.id)
	meta = {
		'dict': o.V.mapping.__proto__,
		'list': o.V.sequence.__proto__,
		'record': o.V.record.__proto__,
		'target': o.V.target.__proto__,
		'target_id': o.V.target.id,
		'left': o.V.left.__proto__,
		'right': o.V.right.__proto__,
		'old_id': memory.get(o.V.record.__proto__ + '.first'),
	}
	print('META ' + json.dumps(meta), flush=True)


# Perform native mutations with an explicitly ordered outer write.
# ----------------------------------------------------------------------
def mutate(role):
	memory = o.services.Memory
	target = o.V.target
	with memory.write():
		if role == 'a':
			o.V.mapping['a'] = 11
			o.V.sequence.append(11)
			o.V.record.first = 11
			o.V.record.second = 21
			o.V.left['target'] = target
		else:
			o.V.mapping['b'] = 22
			o.V.sequence.append(22)
			o.V.record.first = 12
			o.V.right['target'] = target
		memory.set(COUNTER, memory.get(COUNTER) + 1, o.V.record.id)
		created = o.T.ConsistencyProbe(first=31, second=32)
	print('COMMITTED ' + json.dumps({'id': created.id}), flush=True)


# Warm the same O views and the actual GC zone before the mutation.
# ----------------------------------------------------------------------
def warm():
	state = {
		'dict': dict(o.V.mapping.items()),
		'list': list(o.V.sequence),
		'first': o.V.record.first,
		'second': o.V.record.second,
		'count': o.services.Garbage.refcounts.get(o.V.target.id, 0),
	}
	print('READY ' + json.dumps(state), flush=True)


# Control the sender's actual notification path without modifying runtime code.
# ----------------------------------------------------------------------
def writer(directory, role, transport):
	start(directory, transport)
	if transport:
		o.services.ObjectChangeQueue.__flush__()
	if role == 'a' and transport:
		send = o.services.Transport.send
		with patch.object(o.services.Transport, 'send') as delayed:
			warm()
			assert sys.stdin.readline().strip() == 'GO'
			mutate(role)
			o.services.ObjectChangeQueue.__flush__()
			assert sys.stdin.readline().strip() == 'RELEASE'
			for call in delayed.call_args_list:
				send(*call.args, **call.kwargs)
			print('RELEASED', flush=True)
	else:
		warm()
		assert sys.stdin.readline().strip() == 'GO'
		mutate(role)
		assert sys.stdin.readline().strip() == 'RELEASE'
		print('RELEASED', flush=True)


# Remove two holding edges from a fresh process, leaving the root hand.
# ----------------------------------------------------------------------
def remove(directory):
	start(directory, False)
	with o.services.Memory.write():
		del o.V.left['target']
		del o.V.right['target']


# Read a protocol marker with an explicit timeout.
# ----------------------------------------------------------------------
def receive(process, prefix):
	ready, _, _ = select.select([process.stdout], [], [], TIMEOUT)
	assert ready, f'Missing {prefix}: {process.poll()}'
	line = process.stdout.readline().strip()
	assert line.startswith(prefix), (prefix, line)
	return line[len(prefix):]


# Send one deterministic scheduling signal.
# ----------------------------------------------------------------------
def signal(process, command):
	process.stdin.write(command + '\n')
	process.stdin.flush()


# Invoke a child and preserve its diagnostic output on failure.
# ----------------------------------------------------------------------
def run_child(directory, role):
	result = subprocess.run([sys.executable, __file__, directory, role], capture_output=True, text=True, timeout=TIMEOUT)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Run the two writers in a fixed order with independent caches.
# ----------------------------------------------------------------------
def experiment(directory, schedule):
	meta = json.loads(run_child(directory, 'prepare').split('META ')[-1])
	transport = schedule == 'delayed'
	processes = []
	try:
		a = subprocess.Popen([sys.executable, __file__, directory, 'a', str(int(transport))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
		processes.append(a)
		initial = json.loads(receive(a, 'READY '))
		assert initial == {'dict': {}, 'list': [], 'first': 10, 'second': 20, 'count': 1}, initial
		if schedule != 'fresh':
			b = subprocess.Popen([sys.executable, __file__, directory, 'b', str(int(transport))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
			processes.append(b)
			assert json.loads(receive(b, 'READY ')) == initial
		signal(a, 'GO')
		a_id = json.loads(receive(a, 'COMMITTED '))['id']
		middle = snapshot(directory, meta)
		meta['middle_id'] = middle['first_id']
		assert set(middle['dict']) == {'a'} and middle['list'] == [11], middle
		assert middle['first'] == 11 and middle['second'] == 21 and middle['target_count'] == 2, middle
		if schedule == 'fresh':
			b = subprocess.Popen([sys.executable, __file__, directory, 'b', '0'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
			processes.append(b)
			view = json.loads(receive(b, 'READY '))
			assert view['dict'] == {'a': 11} and view['list'] == [11] and view['count'] == 2, view
		signal(b, 'GO')
		b_id = json.loads(receive(b, 'COMMITTED '))['id']
		final = snapshot(directory, meta)
		meta['final_id'] = final['first_id']
		final = snapshot(directory, meta)
		print('RESULT ' + json.dumps({'schedule': schedule, 'middle': middle, 'final': final, 'ids_distinct': a_id != b_id}), flush=True)
		assert a_id != b_id and final['counter'] == 2, final
		assert final['first'] == 12 and final['second'] == 21, final
		assert set(final['left']) == {'target'} and set(final['right']) == {'target'}, final
		signal(a, 'RELEASE')
		receive(a, 'RELEASED')
		signal(b, 'RELEASE')
		receive(b, 'RELEASED')
		for process in processes:
			assert process.wait(timeout=TIMEOUT) == 0
		assert snapshot(directory, meta) == final
		run_child(directory, 'remove')
		removed = snapshot(directory, meta)
		run_child(directory, 'collect')
		collected = snapshot(directory, meta)
		print('LIVENESS ' + json.dumps({'schedule': schedule, 'removed': removed, 'collected': collected}), flush=True)
		if schedule == 'fresh':
			assert set(final['dict']) == {'a', 'b'} and final['list'] == [11, 22], final
			assert final['target_count'] == 3 and final['middle_id_count'] == 0, final
			assert removed['target_count'] == 1 and not removed['target_garbage'] and collected['target_exists'], collected
	finally:
		for process in processes:
			if process.poll() is None:
				process.kill()
			process.wait(timeout=TIMEOUT)


if __name__ == '__main__':
	if len(sys.argv) > 2:
		directory, role = sys.argv[1:3]
		if role == 'prepare':
			prepare(directory)
		elif role == 'remove':
			remove(directory)
		elif role == 'collect':
			start(directory, False)
		else:
			writer(directory, role, bool(int(sys.argv[3])))
	else:
		for schedule in ('stale', 'fresh', 'delayed'):
			with tempfile.TemporaryDirectory(prefix='o-write-consistency-') as directory:
				experiment(directory, schedule)
