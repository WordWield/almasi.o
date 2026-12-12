import json
import os
import subprocess
import sys
import tempfile

from time  import perf_counter_ns
from types import SimpleNamespace

import msgpack

COUNT = 845


# Inspect committed rooms and field values without materializing any O entity.
# ----------------------------------------------------------------------
def inspect(o, identities):
	result = {}

	with o.services.Memory.env.begin() as tx:
		for identifier, proto in identities:
			if tx.get(proto.encode()) is not None:
				raw = tx.get((proto + '.value').encode())
				assert raw is not None, proto
				child = msgpack.unpackb(raw, raw=False)
				raw = tx.get(f'ids/{child}'.encode())
				assert raw is not None, child
				child_proto = msgpack.unpackb(raw, raw=False)
				raw = tx.get((child_proto + '.__value__').encode())
				assert raw is not None, child_proto
				result[identifier] = msgpack.unpackb(raw, raw=False)

	return result


# Exercise only the actual native collection boundary.
# ----------------------------------------------------------------------
def collect(o, mode):
	before = perf_counter_ns()

	if mode == 'master':
		o.services.Garbage.collect()
	else:
		o.services.Garbage.collect(set())

	return (perf_counter_ns() - before) / 1_000_000


# Verify native lifetime from local creation through publication and release.
# ----------------------------------------------------------------------
def check(directory, topology, mode):
	from almasi import o

	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start(path=os.path.join(directory, 'ontology'), tree_mode=topology == 'tree')
	o.Timer.enabled = False
	Node = o.T.extend('P60LifetimeNode', value=int)

	try:
		nodes = [Node(value=index) for index in range(COUNT)]
		identities = [(node.id, node.__proto__) for node in nodes]
		expected = {identifier: index for index, (identifier, _) in enumerate(identities)}
		assert inspect(o, identities) == expected

		if mode == 'master':
			garbage = o.services.Garbage
			assert all(garbage.refcounts.get(identifier, 0) == 0 for identifier in expected)
			assert all(not garbage.garbage.has(identifier) for identifier in expected)

		elapsed = collect(o, mode)
		assert inspect(o, identities) == expected
		assert all(o.services.Entity.get(node.id) is node for node in nodes)
		print('LOCAL ' + json.dumps({'mode': mode, 'topology': topology, 'retained': COUNT, 'ms': elapsed}), flush=True)

		# Publish the empty owner first: master counts a newly rooted populated
		# owner recursively, so that path is not an isolated last-edge control.
		o.V.p60_members = o.List([])
		holder = o.V.p60_members
		with o.services.Memory.write():
			for node in nodes:
				holder.append(node)
		del node, holder

		if mode == 'master':
			counts = [garbage.refcounts.get(identifier, 0) for identifier in expected]
			print('HOLD_COUNTS ' + json.dumps({'topology': topology, 'min': min(counts), 'max': max(counts)}), flush=True)
			assert all(count == 1 for count in counts)

		elapsed = collect(o, mode)
		assert inspect(o, identities) == expected
		assert all(o.V.p60_members[index] is node for index, node in enumerate(nodes))
		print('PUBLISHED ' + json.dumps({'mode': mode, 'topology': topology, 'retained': COUNT, 'ms': elapsed}), flush=True)

		# Remove each actual holding edge, not merely the root's reference to its owner.
		holder = o.V.p60_members
		with o.services.Memory.write():
			while len(holder):
				del holder[-1]
			del o.V.p60_members
		del holder

		if mode == 'master':
			assert all(o.services.Garbage.garbage.has(identifier) for identifier in expected)

		elapsed = collect(o, mode)
		actual = inspect(o, identities)
		assert actual == ({} if mode == 'master' else expected)

		if mode != 'master':
			assert all(o.services.Entity.get(node.id) is node and node.value == index for index, node in enumerate(nodes))

		print('UNPUBLISHED ' + json.dumps({'mode': mode, 'topology': topology, 'retained': len(actual), 'ms': elapsed}), flush=True)
		del nodes
		elapsed = collect(o, mode)
		elapsed += collect(o, mode)
		assert not inspect(o, identities)

		if mode != 'master':
			assert all(identifier not in o.services.Cache.entities and proto not in o.services.Cache.entities for identifier, proto in identities)
			assert all(not o.services.Memory.has(f'ids/{identifier}') for identifier in expected)

		print('RELEASED ' + json.dumps({'mode': mode, 'topology': topology, 'remaining': 0, 'ms': elapsed}), flush=True)
	finally:
		o.services.ObjectChangeQueue.__flush__()
		o.services.Memory.env.close()


# Reuse the same native witness in independent graph and tree ontologies.
# ----------------------------------------------------------------------
def run(mode):
	for topology in ('graph', 'tree'):
		with tempfile.TemporaryDirectory(prefix='o_p60_lifetime_') as directory:
			result = subprocess.run(
				[sys.executable, __file__, directory, topology, mode],
				capture_output = True,
				text           = True,
				timeout        = 120,
			)
			print(result.stdout, end='', flush=True)
			assert result.returncode == 0, result.stderr


if __name__ == '__main__':
	if len(sys.argv) == 2:
		run(sys.argv[1])
	else:
		check(*sys.argv[1:])
