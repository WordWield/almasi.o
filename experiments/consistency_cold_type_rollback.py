import json
import os
import subprocess
import sys
import tempfile

from almasi import a, o

from multiprocess_write_consistency import TIMEOUT, start

UNDEFINED = o.Undefined
FIXTURE_DIRECTORY = 'tests_runtime'
FIXTURES = {
	'cold_rollback_node.py': '''from almasi import o

class ColdRollbackNode(o.T):
	value = o.F(int)
''',
	'cold_rollback_graph.py': '''from almasi import o

class ColdRollbackGraph(o.T):
	nodes = o.F(list[o.tests_runtime.ColdRollbackNode])
''',
	'cold_rollback_consumer.py': '''from almasi import o

class ColdRollbackConsumer(o.Module):
	node_type = o.tests_runtime.ColdRollbackNode
''',
}
MODES = ('source', 'directory', 'module', 'both', 'consumer', 'warm', 'runtime', 'generic')


# Observe actual committed bytes without consulting Zone or Cache.
# ----------------------------------------------------------------------
def get_facts():
	with o.services.Memory.env.begin() as tx:
		result = dict(tx.cursor())
	return result


# Locate source module through its existing Core file identity.
# ----------------------------------------------------------------------
def get_module(cls):
	key = a.Imports.module_key(o, os.path.join(o.__path__, FIXTURE_DIRECTORY, o.String.camel_to_snake(cls.__name__) + '.py'))
	return sys.modules.get(key)


# Distinguish native lookup absence from a lookup exception.
# ----------------------------------------------------------------------
def get_identity(identifier):
	try:
		result = o.services.Entity.get(identifier)
	except AttributeError:
		result = UNDEFINED
	return result


# Retain the actual types of the graph, node and typed list.
# ----------------------------------------------------------------------
def construct(directory, mode):
	if mode == 'runtime':
		cls = o.T.extend('ColdRollbackRuntime', nodes=list[int])
		node = cls(nodes=[91])
		result = (node, [cls, type(node.nodes)], [node, node.nodes])
	elif mode == 'generic':
		cls = o.TMeta.__embody__(list[list[bytes]])
		node = cls([[b'x']])
		result = (node, [cls, type(node[0])], [node, node[0]])
	else:
		cls = directory.ColdRollbackGraph
		node_type = directory.ColdRollbackNode
		node = node_type(value=91)
		graph = cls(nodes=[node])
		assert graph.nodes[0] is node
		result = (graph, [cls, node_type, type(graph.nodes)], [graph, node, graph.nodes])
	return result


# Report persistent and Python publication independently for each type.
# ----------------------------------------------------------------------
def describe_type(cls, directory, other, before, after):
	proto = cls.__proto__
	identifier = cls.id
	cache = o.services.Cache
	annotation = cls.__dict__.get('__annotation__', UNDEFINED)
	route = cls.__dict__.get('__route__', UNDEFINED)
	info = {
		'proto' : proto,
		'id'    : identifier,
		'cold'  : proto.encode() not in before,
		'room'  : proto.encode() in after,
		'id_record' : f'ids/{identifier}'.encode() in after,
		'fields' : sum(key.startswith((proto + '._.').encode()) for key in after),
		'cache_id' : cache.entities.get(identifier) is cls,
		'cache_proto' : cache.entities.get(proto) is cls,
		'entity_absent' : get_identity(identifier) is UNDEFINED,
		'proto_absent' : get_identity(proto) is UNDEFINED,
		'exists' : o.services.Entity.exists(identifier),
		'cast_alias' : annotation is not UNDEFINED and cache.cast_map.get(annotation.annotation) == proto,
	}
	if route is not UNDEFINED:
		module = get_module(cls)
		info.update({
			'route' : route,
			'route_record' : ('routes/' + route).encode() in after,
			'route_service_has' : o.services.Route.has(route),
			'directory' : getattr(directory, cls.__name__) is cls,
			'second_face' : getattr(other, cls.__name__) is cls,
			'file_load' : directory[o.String.camel_to_snake(cls.__name__) + '.py'].load() is cls,
			'module' : module is not None and getattr(module, cls.__name__) is cls,
		})
	return info


# Test the separate cache layers, without modifying the source files.
# ----------------------------------------------------------------------
def intervene(directory, classes, mode):
	for cls in classes:
		if cls.__dict__.get('__route__', UNDEFINED) is not UNDEFINED:
			name = o.String.camel_to_snake(cls.__name__) + '.py'
			if mode in ('directory', 'both', 'consumer'):
				directory.invalidate(name)
			if mode in ('module', 'both', 'consumer'):
				sys.modules.pop(a.Imports.module_key(o, directory.join(name)), None)


# Run a native construction failure followed by same-process retry.
# ----------------------------------------------------------------------
def check(directory_path, mode):
	start(directory_path, False)
	o.Int
	o.List
	o.Bytes
	o.Dict
	o.Null
	directory = o.tests_runtime
	other = a.Directory(o, os.path.join(o.__path__, FIXTURE_DIRECTORY), 'o.tests_runtime')
	memory = o.services.Memory
	if mode == 'warm':
		warm, warm_types, warm_objects = construct(directory, mode)
		o.V.warm_rollback = warm
	before = get_facts()
	consumer = None
	try:
		with memory.write():
			graph, classes, objects = construct(directory, mode)
			if mode not in ('runtime', 'generic'):
				assert other.ColdRollbackGraph is classes[0]
				assert other.ColdRollbackNode is classes[1]
			if mode == 'consumer':
				consumer = directory.ColdRollbackConsumer
				assert consumer.node_type is classes[1]
			raise ValueError('injected abort')
	except ValueError as error:
		assert str(error) == 'injected abort'
	after = get_facts()
	assert after == before, 'LMDB rollback lost facts'
	assert all(not o.services.Entity.exists(item.id) and get_identity(item.id) is UNDEFINED for item in objects)
	reports = [describe_type(cls, directory, other, before, after) for cls in classes]
	for info in reports:
		if info['cold']:
			assert not info['room'] and not info['id_record']
			assert not info['cache_id'] and not info['cache_proto']
			assert not info['exists'] and info['entity_absent']
			assert not info['cast_alias']
		else:
			assert info['room'] and info['id_record']
			assert info['cache_id'] and info['cache_proto']
			assert info['exists'] and not info['entity_absent']
	print('ROLLBACK ' + json.dumps({'mode': mode, 'facts_equal': True, 'types': reports}), flush=True)

	if mode in ('directory', 'module', 'both', 'consumer'):
		intervene(directory, classes, mode)

	error = None
	try:
		with memory.write():
			new, new_types, new_objects = construct(directory, mode)
	except (AttributeError, TypeError) as exc:
		error = str(exc)
	if error is None:
		assert all(o.services.Entity.get(cls.id) is cls and o.services.Entity.get(cls.__proto__) is cls for cls in new_types)
		assert all(o.services.Entity.get(item.id) is item for item in new_objects)
		assert all(new_item is not old for new_item in new_objects for old in objects)
		for old, fresh, info in zip(classes, new_types, reports):
			assert old.id == fresh.id
			if not info['cold']:
				assert fresh is old
		if mode in ('runtime', 'generic'):
			assert new.to_data() == ({'nodes': [91]} if mode == 'runtime' else [[b'x']]) or mode == 'runtime' and list(new.nodes) == [91]
		else:
			assert new.nodes[0].value == 91
			assert new_types[0]._.nodes.type is type(new.nodes)
			assert directory.ColdRollbackGraph is new_types[0]
			assert other.ColdRollbackGraph is new_types[0]
		if mode == 'warm':
			assert o.V.warm_rollback is warm
			assert warm.nodes[0] is warm_objects[1]
		result = {'mode': mode, 'success': True, 'same_types': [old is fresh for old, fresh in zip(classes, new_types)]}
		if consumer is not None:
			result['consumer_retains_aborted_type'] = consumer.node_type is classes[1] and consumer.node_type is not new_types[1]
	else:
		assert get_facts() == before, 'Failed retry did not roll back'
		result = {'mode': mode, 'success': False, 'error': error, 'facts_equal': True}
	print('RETRY ' + json.dumps(result), flush=True)
	if mode in ('source', 'directory', 'module'):
		assert error is not None
	elif mode in ('warm', 'runtime', 'generic', 'both', 'consumer'):
		assert error is None
	if mode == 'consumer':
		assert result['consumer_retains_aborted_type']


# Prepare only job-owned source fixtures and isolate each runtime.
# ----------------------------------------------------------------------
def run():
	root = os.path.join(o.__path__, FIXTURE_DIRECTORY)
	os.makedirs(root, exist_ok=True)
	try:
		for name, source in FIXTURES.items():
			path = os.path.join(root, name)
			assert not os.path.exists(path)
			with open(path, 'w') as stream:
				stream.write(source)
		for mode in MODES:
			with tempfile.TemporaryDirectory(prefix='o-cold-type-rollback-') as directory:
				child = subprocess.run(
					[sys.executable, __file__, directory, mode],
					capture_output = True,
					text           = True,
					timeout        = TIMEOUT * 2,
				)
				print(child.stdout, end='', flush=True)
				assert child.returncode == 0, (mode, child.stderr)
	finally:
		for name in FIXTURES:
			path = os.path.join(root, name)
			if os.path.exists(path):
				os.remove(path)


if __name__ == '__main__':
	if len(sys.argv) == 1:
		run()
	else:
		check(sys.argv[1], sys.argv[2])
