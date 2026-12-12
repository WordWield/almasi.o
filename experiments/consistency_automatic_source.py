import json
import os
import subprocess
import sys
import tempfile

from difflib    import unified_diff
from functools  import partial
from statistics import median
from time       import perf_counter_ns

from almasi import a, o

from consistency_source_reembodiment import SOURCE_FIXTURES, verify, get_delta, open_runtime
from consistency_cold_type_rollback import FIXTURE_DIRECTORY, get_facts, get_identity, get_module
from consistency_native_transaction import benchmark
from consistency_scoped_write import replace
from multiprocess_write_consistency import TIMEOUT

UNDEFINED = o.Undefined
FIXTURES = {
	**SOURCE_FIXTURES,
	'cold_rollback_child.py': '''from almasi import o

class ColdRollbackChild(o.tests_runtime.ColdRollbackNode):
	label = o.F(str, default='child')
''',
	'cold_rollback_sequence.py': '''from almasi import o

class ColdRollbackSequence(o.T, list[o.tests_runtime.ColdRollbackNode]):
	pass
''',
}
GROUPS = 5
COUNT = 200


# Retain only first source declarations owned by the current transaction.
# ----------------------------------------------------------------------
def patch_memory(source):
	source = replace(source, '\t\tself.removed = None\n\n', '\t\tself.removed = None\n\t\tself.source_types = None\n\n')
	source = replace(source, '\t\t\t\tremoved = self.removed\n', '\t\t\t\tremoved = self.removed\n\t\t\t\tsource_types = self.source_types\n')
	source = replace(source, '\t\t\t\tself.removed = None\n', '\t\t\t\tself.removed = None\n\t\t\t\tself.source_types = None\n')
	source = replace(
		source,
		'\t\t\t\t\t\to.services.Cache.restore(ids, removed)\n',
		'\t\t\t\t\t\to.services.Cache.restore(ids, removed)\n\n'
		'\t\t\t\t\tif source_types is not None:\n'
		'\t\t\t\t\t\tfor cls, fields in source_types.items():\n'
		'\t\t\t\t\t\t\tcls.__aborted_fields__ = fields\n',
	)
	return source


# Restore a source definition only when its first embodiment was aborted.
# ----------------------------------------------------------------------
def patch_meta(source):
	source = replace(
		source,
		'\tdef __call__(cls, __value__=UNDEFINED, **kwargs):\n',
		'\tdef __call__(cls, __value__=UNDEFINED, **kwargs):\n'
		'\t\tif \'__aborted_fields__\' in cls.__dict__:\n'
		'\t\t\ttype(cls)._restore_source(cls)\n\n',
	)
	source = replace(
		source,
		"\t\tif isinstance(annotation, type) and '__proto__' in annotation.__dict__:\n\t\t\tcls = annotation\n",
		"\t\tif isinstance(annotation, type) and '__proto__' in annotation.__dict__:\n"
		'\t\t\tcls = annotation\n'
		"\t\t\tif '__aborted_fields__' in cls.__dict__:\n"
		'\t\t\t\tmcls._restore_source(cls)\n',
	)
	source = replace(
		source,
		'\t\t\tparent = cls.__parent__\n\t\t\tmemory.set(proto, True, parent.id if parent is not None else cls_id)',
		'\t\t\tparent = cls.__parent__\n'
		'\t\t\tif cls.__has_own_module__ and not memory.has(proto):\n'
		'\t\t\t\tif memory.source_types is None:\n'
		'\t\t\t\t\tmemory.source_types = {}\n'
		'\t\t\t\tmemory.source_types.setdefault(cls, fields)\n'
		'\t\t\t\tif \'__aborted_fields__\' in cls.__dict__:\n'
		'\t\t\t\t\tdel cls.__aborted_fields__\n'
		'\t\t\t\tcls.__version__ = 0\n'
		'\t\t\tmemory.set(proto, True, parent.id if parent is not None else cls_id)',
	)
	anchor = '\t# Write class field facts onto disk\n'
	restore = '''	# Reuse the source definition and existing native embodiment operations.
	# ----------------------------------------------------------------------
	@classmethod
	def _restore_source(mcls, cls):
		with o.services.Memory.write():
			fields = cls.__dict__.get('__aborted_fields__', UNDEFINED)
			if fields is not UNDEFINED:
				parent = cls.__parent__
				if parent is not None and '__aborted_fields__' in parent.__dict__:
					mcls._restore_source(parent)
				written = mcls.__write__(cls, fields)
				mcls.__publish__(cls, written)
				o.services.Cache.register(cls)

'''
	return replace(source, anchor, restore + anchor)


# Edit only the disposable runtime and report actual source line differences.
# ----------------------------------------------------------------------
def apply_candidate(root):
	for relative, transform in (
		('services/memory.py', patch_memory),
		('t_meta.py', patch_meta),
	):
		path = os.path.join(root, relative)
		with open(path) as file:
			before = file.read()
		after = transform(before)
		compile(after, path, 'exec')
		with open(path, 'w') as file:
			file.write(after)
		lines = list(unified_diff(before.splitlines(), after.splitlines()))
		print('PATCH ' + json.dumps({'file': relative, 'added': sum(x.startswith('+') and not x.startswith('+++') for x in lines), 'removed': sum(x.startswith('-') and not x.startswith('---') for x in lines)}), flush=True)


# Use ordinary source constructors, with the graph first on every attempt.
# ----------------------------------------------------------------------
def construct(directory):
	graph_type = directory.ColdRollbackGraph
	node_type  = directory.ColdRollbackNode
	graph      = graph_type(nodes=[])
	node       = node_type(value=91)
	graph.nodes.append(node)
	return graph, [graph_type, node_type, type(graph.nodes)], [graph, node, graph.nodes]


# Verify both persistent absence and native publication after a real abort.
# ----------------------------------------------------------------------
def check_absent(before, classes, objects):
	assert get_facts() == before
	for entity in classes + objects:
		assert not o.services.Entity.exists(entity.id)
		assert get_identity(entity.id) is UNDEFINED
		assert get_identity(entity.__proto__) is UNDEFINED
		assert entity.id not in o.services.Cache.entities
		assert entity.__proto__ not in o.services.Cache.entities
	print('ABSENCE exact', flush=True)


# Probe the existing metadata surface without allowing a read to restore facts.
# ----------------------------------------------------------------------
def observe_metadata(cls):
	before = get_facts()
	values = {}
	for name in ('tag', '_tag'):
		try:
			values[name] = getattr(cls, name)
		except AttributeError:
			values[name] = None
	values['annotations'] = list(cls.__annotations__)
	assert get_facts() == before
	print('ABORTED_METADATA ' + json.dumps(values, default=repr), flush=True)


# Compare automatic retry and clean construction with no intervention.
# ----------------------------------------------------------------------
def check(path, mode):
	directory, other = open_runtime(path)
	memory = o.services.Memory
	before = get_facts()
	aborted = []
	for attempt in range(2 if mode == 'retry' else 0):
		try:
			with memory.write():
				graph, classes, objects = construct(directory)
				consumer = directory.ColdRollbackConsumer
				modules = [get_module(cls) for cls in classes[:2]]
				verify(directory, other, graph, classes, objects, modules, consumer)
				aborted.append((classes, objects, modules, consumer))
				raise ValueError('abort')
		except ValueError as error:
			assert str(error) == 'abort'
		check_absent(before, classes, objects)
		observe_metadata(classes[1])
		assert '__aborted_fields__' in classes[0].__dict__
		assert '__aborted_fields__' in classes[1].__dict__

	with memory.write():
		graph, classes, objects = construct(directory)
		consumer = directory.ColdRollbackConsumer
		modules = [get_module(cls) for cls in classes[:2]]
		verify(directory, other, graph, classes, objects, modules, consumer)
	for old_types, old_objects, old_modules, old_consumer in aborted:
		assert classes[0] is old_types[0] and classes[1] is old_types[1]
		assert classes[2] is not old_types[2]
		assert modules == old_modules and consumer is old_consumer
		assert all(obj is not old for obj in objects for old in old_objects)
	assert all('__aborted_fields__' not in cls.__dict__ for cls in classes)
	print('AUTOMATIC ' + json.dumps({'mode': mode, 'same_source_identity': True, 'abort_count': len(aborted), 'no_retained_declaration': True}), flush=True)
	print('DELTA ' + json.dumps(get_delta(before, get_facts()), sort_keys=True), flush=True)


# Exercise source inheritance, ordinary warm rollback and nested failure.
# ----------------------------------------------------------------------
def check_inheritance(path):
	directory, other = open_runtime(path)
	memory = o.services.Memory
	before = get_facts()
	try:
		with memory.write():
			cls = directory.ColdRollbackChild
			node = cls(value=91)
			parent = cls.__parent__
			raise ValueError('abort')
	except ValueError:
		pass
	check_absent(before, [cls, parent], [node])
	with memory.write():
		new = cls(value=92)
		assert type(new) is cls and cls.__parent__ is parent
		assert new.value == 92 and new.label == 'child' and new.tag == 'draft'
		assert o.services.Entity.get(parent.id) is parent
		assert o.services.Entity.get(cls.id) is cls
	o.V.hold = new
	before = get_facts()
	try:
		with memory.write():
			try:
				with memory.write():
					new.value = 99
					raise ValueError('nested abort')
			except ValueError:
				pass
	except RuntimeError as error:
		assert 'Transaction aborted' in str(error)
	assert get_facts() == before
	assert new.value == 92 and o.V.hold is new
	assert o.services.Entity.get(cls.id) is cls
	assert o.services.Entity.get(parent.id) is parent
	assert '__aborted_fields__' not in cls.__dict__
	print('INHERITANCE and warm nested rollback preserved', flush=True)


# A committed source drop must not become an aborted first embodiment.
# ----------------------------------------------------------------------
def check_drop(path):
	directory, other = open_runtime(path)
	memory = o.services.Memory
	cls = directory.ColdRollbackNode
	assert '__aborted_fields__' not in cls.__dict__
	cls.drop()
	assert not o.services.Entity.exists(cls.id)
	assert '__aborted_fields__' not in cls.__dict__
	before = get_facts()
	try:
		with memory.write():
			cls(value=91)
	except AttributeError:
		pass
	assert get_facts() == before
	assert not o.services.Entity.exists(cls.id)
	print('DROP not resurrected', flush=True)


# A first embodiment and deletion in a single successful batch stays absent.
# ----------------------------------------------------------------------
def check_cancel(path):
	directory, other = open_runtime(path)
	with o.services.Memory.write():
		cls = directory.ColdRollbackNode
		cls.drop()
	assert not o.services.Entity.exists(cls.id)
	assert '__aborted_fields__' not in cls.__dict__
	print('CANCEL no rollback provenance', flush=True)


# Observe whether a source class retains an aborted generic base.
# ----------------------------------------------------------------------
def check_generic(path):
	directory, other = open_runtime(path)
	memory = o.services.Memory
	before = get_facts()
	try:
		with memory.write():
			cls = directory.ColdRollbackSequence
			node_type = directory.ColdRollbackNode
			node = node_type(value=91)
			sequence = cls([node])
			base = cls.__parent__
			raise ValueError('abort')
	except ValueError:
		pass
	check_absent(before, [cls, node_type, base], [node, sequence])
	try:
		with memory.write():
			node = node_type(value=91)
			new = cls([node])
			canonical = o.services.Entity.get_by_annotation(list[node_type])
			base_canonical = canonical is cls.__parent__
			base_exists = o.services.Entity.exists(cls.__parent__.id)
			print('GENERIC_BASE ' + json.dumps({'canonical': base_canonical, 'exists': base_exists, 'same_old_base': cls.__parent__ is base}), flush=True)
			raise ValueError('diagnostic abort')
	except ValueError as error:
		assert str(error) == 'diagnostic abort'
	except (AttributeError, TypeError, LookupError) as error:
		print('GENERIC_BASE ' + json.dumps({'error': repr(error)}), flush=True)
	assert get_facts() == before


# Measure actual hot native reads and warmed source/runtime construction.
# ----------------------------------------------------------------------
def performance(path):
	directory, other = open_runtime(path)
	source = directory.ColdRollbackNode
	runtime = o.T.extend('ColdRollbackBench', value=int)
	node = source(value=91)
	sequence = o.List([node])
	o.V.hold = sequence
	for name, operation, count in (
		('field', lambda: node.value, 20000),
		('identity', partial(o.services.Entity.get, node.id), 20000),
		('list', partial(sequence.__getitem__, 0), 20000),
		('source_birth', partial(source, value=91), COUNT),
		('runtime_birth', partial(runtime, value=91), COUNT),
	):
		samples = []
		for _ in range(GROUPS):
			before = perf_counter_ns()
			for _ in range(count):
				operation()
			samples.append((perf_counter_ns() - before) / (count * 1000))
		print('PERF ' + json.dumps({'operation': name, 'median_us': median(samples), 'samples_us': samples}), flush=True)


# Start a bounded clean process for each independent scenario.
# ----------------------------------------------------------------------
def run_child(mode, *args):
	with tempfile.TemporaryDirectory(prefix='o-auto-reembody-') as directory:
		result = subprocess.run(
			[sys.executable, __file__, directory, mode, *args],
			capture_output = True,
			text           = True,
			timeout        = TIMEOUT * 3,
		)
		assert result.returncode == 0, (mode, result.stdout, result.stderr)
	return result.stdout


# Preserve a clean control and run all candidate-specific assertions.
# ----------------------------------------------------------------------
def run(mode):
	print('VARIANT ' + mode, flush=True)
	root = os.path.join(o.__path__, FIXTURE_DIRECTORY)
	os.makedirs(root, exist_ok=True)
	try:
		for name, source in FIXTURES.items():
			path = os.path.join(root, name)
			assert not os.path.exists(path)
			with open(path, 'w') as file:
				file.write(source)
		if mode == 'candidate':
			results = {}
			for action in ('reference', 'retry'):
				for line in run_child(action).splitlines():
					if line.startswith('DELTA '):
						results[action] = json.loads(line[6:])
					else:
						print(line, flush=True)
			assert results['reference'] == results['retry']
			print('EXACT_DELTA ' + json.dumps({'equal': True, 'facts': len(results['reference'])}), flush=True)
			for action in ('inheritance', 'drop', 'cancel', 'generic'):
				print(run_child(action), end='', flush=True)
		print(run_child('perf'), end='', flush=True)
		for tree in (False, True):
			print(run_child('bench', str(int(tree))), end='', flush=True)
	finally:
		for name in FIXTURES:
			path = os.path.join(root, name)
			if os.path.exists(path):
				os.remove(path)


if __name__ == '__main__':
	if len(sys.argv) == 3 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2])
	elif len(sys.argv) == 2:
		run(sys.argv[1])
	else:
		path, mode = sys.argv[1:3]
		if mode in ('reference', 'retry'):
			check(path, mode)
		elif mode == 'inheritance':
			check_inheritance(path)
		elif mode == 'drop':
			check_drop(path)
		elif mode == 'cancel':
			check_cancel(path)
		elif mode == 'generic':
			check_generic(path)
		elif mode == 'perf':
			performance(path)
		elif mode == 'bench':
			benchmark(path, bool(int(sys.argv[3])))
