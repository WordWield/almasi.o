import json
import os
import subprocess
import sys
import tempfile

from unittest.mock import patch

from almasi import o

from consistency_batch_publication import apply_candidate as apply_batch, hot, run_experiments as publication_tests
from consistency_native_transaction import benchmark
from consistency_scoped_write import replace
from multiprocess_write_consistency import TIMEOUT, start

UNDEFINED = o.Undefined


# Resolve an already owned identity before repeating persistent resolution.
# ----------------------------------------------------------------------
def apply_candidate(root, mode):
	apply_batch(root, True)

	if mode in ('direct', 'child'):
		path = os.path.join(root, 'services/entity.py')
		with open(path) as file:
			source = file.read()
		source = replace(
			source,
			'\t\tif entity is UNDEFINED:\n\t\t\twith o.services.Memory._publication_lock:',
			'\t\tif entity is UNDEFINED:\n'
			"\t\t\tbatch = o.services.Memory._transactions.__dict__.get('write')\n"
			'\t\t\tif batch is not None and batch._born:\n'
			'\t\t\t\tidentifier = o.services.Id.hash(id_or_proto) if isinstance(id_or_proto, str) else id_or_proto\n'
			'\t\t\t\tentity = batch._born.get(identifier, UNDEFINED)\n\n'
			'\t\tif entity is UNDEFINED:\n\t\t\twith o.services.Memory._publication_lock:',
		)
		compile(source, path, 'exec')
		with open(path, 'w') as file:
			file.write(source)
		print('DIRECT_PATCH entity.py +6/-0 (disposable)', flush=True)

	if mode == 'child':
		path = os.path.join(root, 't.py')
		with open(path) as file:
			source = file.read()
		source = replace(
			source,
			'\t\t\tvalue    = o.services.Entity.value(child_id)',
			'\t\t\tvalue    = child.__value__ if child.__class__.__is_atom__ else child',
		)
		compile(source, path, 'exec')
		with open(path, 'w') as file:
			file.write(source)
		print('CHILD_PATCH t.py +1/-1 (disposable)', flush=True)


# Persist an identity before the independent reader's transaction.
# ----------------------------------------------------------------------
def seed(directory):
	start(directory, False)
	node = o.Int(91)
	o.V.hold = node
	print('META ' + json.dumps({'id': node.id, 'proto': node.__proto__}), flush=True)


# Distinguish committed identity acquisition from actual persistent birth.
# ----------------------------------------------------------------------
def check_cold(directory, meta, staged):
	start(directory, False)
	memory = o.services.Memory
	cache  = o.services.Cache.entities
	o.Int
	assert meta['id'] not in cache and meta['proto'] not in cache
	before = dict(memory.items())

	try:
		with memory.write():
			node = o.services.Entity.get(meta['id'])
			assert node.__value__ == 91
			assert o.services.Entity.get(meta['proto']) is node
			raise ValueError('abort')
	except ValueError as error:
		assert str(error) == 'abort'

	assert before == dict(memory.items())
	retained = cache.get(meta['id']) is node
	again = o.services.Entity.get(meta['id'])
	assert again.__value__ == 91 and again.id == node.id
	assert (again is node) != staged and retained != staged
	print('COLD_ROLLBACK ' + json.dumps({'staged': staged, 'retained': retained, 'same': again is node, 'stored_identity_survived': True}), flush=True)


# Count only repeated resolution of the actual known born identity.
# ----------------------------------------------------------------------
def check_lookup(directory, direct):
	start(directory, False)
	memory = o.services.Memory
	ids    = o.services.Id
	meta   = o.TMeta
	with memory.write():
		node = o.Int(91)
		name = node.__proto__.rsplit('.', 1)[1]
		with patch.object(memory, 'get', wraps=memory.get) as reads:
			with patch.object(ids, 'get', wraps=ids.get) as id_reads:
				with patch.object(meta, '__getattr__', autospec=True, side_effect=meta.__getattr__) as getattr_calls:
					assert o.services.Entity.get(node.id) is node
					assert o.services.Entity.get(node.__proto__) is node
		raw = sum(call.args[0] == f'ids/{node.id}' for call in reads.call_args_list)
		mapping = sum(call.args[0] == node.id for call in id_reads.call_args_list)
		meta_calls = sum(call.args[-1] == name for call in getattr_calls.call_args_list)
		if direct:
			assert raw == mapping == meta_calls == 0
		else:
			assert raw > 0 and meta_calls > 0
		print('LOOKUP ' + json.dumps({'direct': direct, 'raw_id_reads': raw, 'id_service_reads': mapping, 'meta_calls': meta_calls}), flush=True)
	assert o.services.Entity.get(node.id) is node


# Preserve actual scalar and object field links and rollback.
# ----------------------------------------------------------------------
def check_fields(directory):
	start(directory, False)
	memory = o.services.Memory
	cls = o.T.extend('FieldReuse', scalar=int, peer=o.F(o.T, default=None))
	node = cls(scalar=1)
	o.V.hold = node
	atom = o.Int(12)
	peer = o.List([4])
	node.scalar = atom
	node.peer = peer
	assert node.scalar == 12 and node.peer is peer
	assert memory.get(node.__proto__ + '.scalar') == atom.id
	assert memory.get(node.__proto__ + '.peer') == peer.id
	assert memory.get(f'garbage/refcounts/{atom.id}') == 1
	assert memory.get(f'garbage/refcounts/{peer.id}') == 1

	before = dict(memory.items())
	try:
		with memory.write():
			node.scalar = 99
			node.peer = node
			assert node.scalar == 99 and node.peer is node
			raise ValueError('abort')
	except ValueError as error:
		assert str(error) == 'abort'
	assert before == dict(memory.items())
	assert node.scalar == 12 and node.peer is peer
	assert o.services.Entity.get(atom.id) is atom
	print('FIELDS scalar, object, self, existing atom and rollback preserved', flush=True)


# Run independent native processes with isolated ontology state.
# ----------------------------------------------------------------------
def run_child(directory, mode, *args):
	result = subprocess.run([sys.executable, __file__, directory, mode, *args], capture_output=True, text=True, timeout=TIMEOUT * 2)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Compare all variants using the same existing native benchmark functions.
# ----------------------------------------------------------------------
def run_experiments(mode):
	print('VARIANT ' + mode, flush=True)
	staged = mode in ('gated', 'direct', 'child')
	if mode in ('master1', 'gated'):
		with tempfile.TemporaryDirectory(prefix='o-cold-rollback-') as directory:
			meta = run_child(directory, 'seed').split('META ')[-1].strip()
			print(run_child(directory, 'cold', meta, str(int(staged))), end='', flush=True)

	if staged:
		with tempfile.TemporaryDirectory(prefix='o-direct-lookup-') as directory:
			print(run_child(directory, 'lookup', str(int(mode != 'gated'))), end='', flush=True)

	with tempfile.TemporaryDirectory(prefix='o-direct-field-') as directory:
		print(run_child(directory, 'field'), end='', flush=True)

	if mode == 'child':
		publication_tests('gated')
	else:
		with tempfile.TemporaryDirectory(prefix='o-direct-hot-') as directory:
			print(run_child(directory, 'hot'), end='', flush=True)
		for tree in (False, True):
			with tempfile.TemporaryDirectory(prefix='o-direct-bench-') as directory:
				print(run_child(directory, 'bench', str(int(tree))), end='', flush=True)


if __name__ == '__main__':
	if len(sys.argv) == 4 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2], sys.argv[3])
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1])
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'seed':
			seed(directory)
		elif mode == 'cold':
			check_cold(directory, json.loads(sys.argv[3]), bool(int(sys.argv[4])))
		elif mode == 'lookup':
			check_lookup(directory, bool(int(sys.argv[3])))
		elif mode == 'field':
			check_fields(directory)
		elif mode == 'hot':
			hot(directory)
		elif mode == 'bench':
			benchmark(directory, bool(int(sys.argv[3])))
