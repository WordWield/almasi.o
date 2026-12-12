import hashlib
import json
import os
import subprocess
import sys
import tempfile

from functools     import partial
from unittest.mock import patch

from almasi import a, o

from consistency_cold_type_rollback import (
	FIXTURES, FIXTURE_DIRECTORY, construct, get_facts, get_identity, get_module,
)
from multiprocess_write_consistency import TIMEOUT, start

UNDEFINED = o.Undefined
SOURCE_NAMES = ('ColdRollbackNode', 'ColdRollbackGraph')
SOURCE_FIXTURES = {
	**FIXTURES,
	'cold_rollback_node.py': '''from almasi import o

class ColdRollbackNode(o.T):
	value = o.F(int, 'Source value.')
	tag = o.F(str, 'Source metadata.', default='draft', category='source')

	def read(self):
		return self.value
''',
	'cold_rollback_graph.py': '''from almasi import o

class ColdRollbackGraph(o.T):
	nodes = o.F(list[o.tests_runtime.ColdRollbackNode], 'Graph members.')
''',
}


# Retain the exact native declaration input, solely as experimental evidence.
# ----------------------------------------------------------------------
def capture_fields(write, captured, mcls, cls, fields):
	if cls.__name__ in SOURCE_NAMES:
		captured.append((cls, fields.copy()))
	return write(cls, fields)


# Reuse native field persistence and publication on the same source definition.
# ----------------------------------------------------------------------
def realize(captured):
	memory = o.services.Memory
	for cls, fields in captured:
		assert not memory.has(cls.__proto__)
		assert get_identity(cls.id) is UNDEFINED
		cls.__version__ = memory.get(cls.__proto__ + '.__version__', 0)
		written = type(cls).__write__(cls, fields)
		type(cls).__publish__(cls, written)
		o.services.Cache.register(cls)


# Confirm that the source handles and all persistent types agree.
# ----------------------------------------------------------------------
def verify(directory, other, graph, classes, objects, modules, consumer):
	node_type = classes[1]
	graph_type = classes[0]
	assert type(graph) is graph_type and type(graph.nodes[0]) is node_type
	assert graph.nodes[0].value == graph.nodes[0].read() == 91
	assert graph.nodes[0].tag == 'draft'
	assert node_type._.tag.description == 'Source metadata.'
	assert node_type._.tag.category == 'source'
	assert node_type._.tag.default == 'draft'
	assert graph_type._.nodes.description == 'Graph members.'
	assert graph_type._.nodes.type is type(graph.nodes)
	assert type(graph.nodes).__annotation__.annotation == list[node_type]
	assert o.services.Entity.get_by_annotation(list[node_type]) is type(graph.nodes)
	for cls in classes:
		assert o.services.Entity.get(cls.id) is cls
		assert o.services.Entity.get(cls.__proto__) is cls
	for obj in objects:
		assert o.services.Entity.get(obj.id) is obj
	for cls, module in zip((graph_type, node_type), modules):
		assert getattr(directory, cls.__name__) is cls
		assert getattr(other, cls.__name__) is cls
		assert directory[o.String.camel_to_snake(cls.__name__) + '.py'].load() is cls
		assert get_module(cls) is module
		assert getattr(module, cls.__name__) is cls
		assert o.services.Route.has(cls.__route__)
	assert consumer.node_type is node_type


# Compare raw fact differences, not a reconstruction from Python caches.
# ----------------------------------------------------------------------
def get_delta(before, after):
	return {
		key.hex(): after[key].hex() if key in after else None
		for key in sorted(before.keys() | after.keys())
		if before.get(key) != after.get(key)
	}


# Establish identical startup conditions for each independent control.
# ----------------------------------------------------------------------
def open_runtime(path):
	start(path, False)
	o.Int
	o.List
	o.Bytes
	o.Dict
	o.Null
	directory = o.tests_runtime
	other     = a.Directory(o, os.path.join(o.__path__, FIXTURE_DIRECTORY), 'o.tests_runtime')
	return directory, other


# Preserve all facts and source handles through two failures, then commit.
# ----------------------------------------------------------------------
def check(path, mode):
	directory, other = open_runtime(path)
	memory = o.services.Memory
	before = get_facts()
	captured = []
	if mode == 'reembody':
		write = o.TMeta.__write__
		try:
			with patch.object(o.TMeta, '__write__', classmethod(partial(capture_fields, write, captured))):
				with memory.write():
					graph, old_types, old_objects = construct(directory, 'source')
					consumer = directory.ColdRollbackConsumer
					assert consumer.node_type is old_types[1]
					modules = [get_module(cls) for cls in old_types[:2]]
					shapes = [cls.__shape_hash__ for cls in old_types]
					verify(directory, other, graph, old_types, old_objects, modules, consumer)
					raise ValueError('first abort')
		except ValueError as error:
			assert str(error) == 'first abort'
		assert len(captured) == 2 and captured[0][0] is old_types[1] and captured[1][0] is old_types[0]
		assert get_facts() == before
		assert all(get_identity(cls.id) is UNDEFINED for cls in old_types)
		assert all(get_identity(obj.id) is UNDEFINED for obj in old_objects)

		try:
			with memory.write():
				realize(captured)
				graph, aborted_types, aborted_objects = construct(directory, 'source')
				verify(directory, other, graph, aborted_types, aborted_objects, modules, consumer)
				assert aborted_types[0] is old_types[0] and aborted_types[1] is old_types[1]
				raise ValueError('second abort')
		except ValueError as error:
			assert str(error) == 'second abort'
		assert get_facts() == before
		assert all(get_identity(cls.id) is UNDEFINED for cls in aborted_types)
		assert all(get_identity(obj.id) is UNDEFINED for obj in aborted_objects)

		with memory.write():
			realize(captured)
			graph, classes, objects = construct(directory, 'source')
			verify(directory, other, graph, classes, objects, modules, consumer)
		assert classes[0] is old_types[0] and classes[1] is old_types[1]
		assert classes[2] is not old_types[2] and classes[2] is not aborted_types[2]
		assert [cls.id for cls in classes] == [cls.id for cls in old_types]
		assert [cls.__shape_hash__ for cls in classes] == shapes
		assert all(obj is not old for obj in objects for old in old_objects + aborted_objects)
		print('REEMBODY ' + json.dumps({'two_rollbacks': True, 'source_identity': True, 'generic_recreated': True, 'module_identity': True, 'metadata': True, 'new_instances': True}), flush=True)
	else:
		with memory.write():
			graph, classes, objects = construct(directory, 'source')
			consumer = directory.ColdRollbackConsumer
			modules = [get_module(cls) for cls in classes[:2]]
			verify(directory, other, graph, classes, objects, modules, consumer)

	verify(directory, other, graph, classes, objects, modules, consumer)
	delta = get_delta(before, get_facts())
	print('DELTA ' + json.dumps(delta, sort_keys=True), flush=True)


# Distinguish explicit committed removal from an aborted first embodiment.
# ----------------------------------------------------------------------
def check_drop(path):
	directory, other = open_runtime(path)
	cls = directory.ColdRollbackNode
	module = get_module(cls)
	cls.drop()
	assert not o.services.Memory.has(cls.__proto__)
	assert get_identity(cls.id) is UNDEFINED
	assert get_module(cls) is module
	assert directory.ColdRollbackNode is cls
	assert other.ColdRollbackNode is cls
	print('DROP ' + json.dumps({'persistent_absence': True, 'source_definition_retained': True}), flush=True)


# Execute each native case in an independent runtime.
# ----------------------------------------------------------------------
def run_child(mode):
	with tempfile.TemporaryDirectory(prefix='o-source-reembody-') as directory:
		result = subprocess.run(
			[sys.executable, __file__, directory, mode],
			capture_output = True,
			text           = True,
			timeout        = TIMEOUT * 2,
		)
		assert result.returncode == 0, (mode, result.stdout, result.stderr)
	return result.stdout


# Compare all actual committed bytes and keep fixture changes disposable.
# ----------------------------------------------------------------------
def run():
	root = os.path.join(o.__path__, FIXTURE_DIRECTORY)
	os.makedirs(root, exist_ok=True)
	try:
		for name, source in SOURCE_FIXTURES.items():
			path = os.path.join(root, name)
			assert not os.path.exists(path)
			with open(path, 'w') as stream:
				stream.write(source)
		results = {}
		for mode in ('reference', 'reembody', 'drop'):
			output = run_child(mode)
			for line in output.splitlines():
				if line.startswith('DELTA '):
					results[mode] = json.loads(line[6:])
				else:
					print(line, flush=True)
		assert results['reference'] == results['reembody'], sorted(set(results['reference']) ^ set(results['reembody']))
		digest = hashlib.sha256(json.dumps(results['reference'], sort_keys=True).encode()).hexdigest()
		print('EXACT_DELTA ' + json.dumps({'facts': len(results['reference']), 'sha256': digest, 'equal': True, 'python': sys.version}), flush=True)
	finally:
		for name in SOURCE_FIXTURES:
			path = os.path.join(root, name)
			if os.path.exists(path):
				os.remove(path)


if __name__ == '__main__':
	if len(sys.argv) == 1:
		run()
	elif sys.argv[2] == 'drop':
		check_drop(sys.argv[1])
	else:
		check(sys.argv[1], sys.argv[2])
