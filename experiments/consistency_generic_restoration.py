import json
import os
import subprocess
import sys
import tempfile

from difflib import unified_diff

from almasi import o

import consistency_automatic_source as automatic

from consistency_cold_type_rollback import FIXTURE_DIRECTORY, get_facts, get_identity, get_module
from consistency_source_reembodiment import get_delta, open_runtime
from consistency_scoped_write import replace
from multiprocess_write_consistency import TIMEOUT

UNDEFINED = o.Undefined
MODES = ('clean', 'child-first', 'generic-first')


# Extend the existing invalidation path, not a second metadata cache.
# ----------------------------------------------------------------------
def patch_meta(source):
	begin = source.index('\t\twith o.services.Memory.read() as memory:', source.index('\tdef __invalidate__(cls):'))
	end   = source.index('\n\t# Resolve field owner', begin)
	source = source[:begin] + '''		with o.services.Memory.read() as memory:
			fields = type(cls).__read__(cls) if memory.has(cls.__proto__) else {}

			for name in set(cls.__annotations__) | fields.keys():
				default_name = '_' + name

				if default_name in cls.__dict__:
					type.__delattr__(cls, default_name)

			cls.__version__    = zone.get('__version__', 0)
			cls.__shape_hash__ = zone.get('__shape_hash__', None)
			type(cls).__publish__(cls, fields)

''' + source[end:]
	before = '''				if parent is not None and '__aborted_fields__' in parent.__dict__:
					mcls._restore_source(parent)
				written = mcls.__write__(cls, fields)
'''
	after = '''				if parent is not None:
					if '__aborted_fields__' in parent.__dict__:
						mcls._restore_source(parent)
					elif not parent.__has_own_module__ and '__annotation__' in parent.__dict__:
						base = mcls.__embody__(parent.__annotation__.annotation)
						if base is not parent:
							type.__setattr__(cls, '__bases__', tuple(base if item is parent else item for item in cls.__bases__))
				annotation = cls.__dict__.get('__annotation__')
				cls.__shape_hash__ = mcls.__get_shape_hash__(fields, annotation)
				written = mcls.__write__(cls, fields)
'''
	return replace(source, before, after)


# Restore absent published metadata only after actual rollback.
# ----------------------------------------------------------------------
def patch_memory(source):
	return replace(
		source,
		'\t\t\t\t\t\t\tcls.__aborted_fields__ = fields',
		'\t\t\t\t\t\t\ttype(cls).__invalidate__(cls)\n'
		'\t\t\t\t\t\t\tcls.__aborted_fields__ = fields',
	)


# Apply the candidate solely to the job-owned disposable source.
# ----------------------------------------------------------------------
def apply_candidate(root):
	before = {}
	for relative in ('services/memory.py', 't_meta.py'):
		with open(os.path.join(root, relative)) as file:
			before[relative] = file.read()
	automatic.apply_candidate(root)
	for relative, transform in (
		('services/memory.py', patch_memory),
		('t_meta.py', patch_meta),
	):
		path = os.path.join(root, relative)
		with open(path) as file:
			after = transform(file.read())
		compile(after, path, 'exec')
		with open(path, 'w') as file:
			file.write(after)
		lines = list(unified_diff(before[relative].splitlines(), after.splitlines()))
		print('TOTAL_PATCH ' + json.dumps({'file': relative, 'added': sum(x.startswith('+') and not x.startswith('+++') for x in lines), 'removed': sum(x.startswith('-') and not x.startswith('---') for x in lines)}), flush=True)


# Construct a source class through its native generic ancestry.
# ----------------------------------------------------------------------
def construct(directory, generic_first):
	cls = directory.ColdRollbackSequence
	node_type = directory.ColdRollbackNode
	if generic_first:
		o.TMeta.__embody__(list[node_type])
	node = node_type(value=91)
	sequence = cls([node])
	base = cls.__parent__
	assert o.services.Entity.get_by_annotation(list[node_type]) is base
	assert o.services.Entity.exists(base.id)
	assert o.services.Entity.get(base.id) is base
	assert o.services.Entity.get(base.__proto__) is base
	assert issubclass(cls, base) and base in cls.__bases__
	assert type(sequence) is cls and sequence[0] is node
	return [cls, node_type, base], [node, sequence]


# Compare native retry with its clean control, including generic-first order.
# ----------------------------------------------------------------------
def check(path, mode):
	directory, other = open_runtime(path)
	memory = o.services.Memory
	before = get_facts()
	old = []
	if mode != 'clean':
		for _ in range(2):
			try:
				with memory.write():
					classes, objects = construct(directory, mode == 'generic-first')
					consumer = directory.ColdRollbackConsumer
					old.append((classes, objects, consumer, [get_module(cls) for cls in classes[:2]]))
					raise ValueError('abort')
			except ValueError as error:
				assert str(error) == 'abort'
			automatic.check_absent(before, classes, objects)
			assert classes[1].__annotations__ == {}
			assert getattr(classes[1], '_tag', UNDEFINED) is UNDEFINED
			assert getattr(classes[1], 'tag', UNDEFINED) is UNDEFINED
			assert classes[1].__shape_hash__ is None
			assert get_facts() == before
	with memory.write():
		classes, objects = construct(directory, mode == 'generic-first')
		consumer = directory.ColdRollbackConsumer
		assert consumer.node_type is classes[1]
		assert other.ColdRollbackSequence is classes[0]
		assert other.ColdRollbackNode is classes[1]
		for previous, aborted, old_consumer, modules in old:
			assert classes[0] is previous[0] and classes[1] is previous[1]
			assert classes[2] is not previous[2]
			assert consumer is old_consumer
			assert [get_module(cls) for cls in classes[:2]] == modules
			assert all(obj is not item for obj in objects for item in aborted)
		assert all('__aborted_fields__' not in cls.__dict__ for cls in classes)
	print('GENERIC_RETRY ' + json.dumps({'mode': mode, 'canonical': True, 'parent_exists': True, 'source_identity': True, 'rollbacks': len(old)}), flush=True)
	print('DELTA ' + json.dumps(get_delta(before, get_facts()), sort_keys=True), flush=True)


# Observe a retained generic handle without silently accepting an orphan.
# ----------------------------------------------------------------------
def check_old(path):
	directory, other = open_runtime(path)
	memory = o.services.Memory
	before = get_facts()
	try:
		with memory.write():
			classes, objects = construct(directory, False)
			old = classes[2]
			raise ValueError('abort')
	except ValueError as error:
		assert str(error) == 'abort'
	automatic.check_absent(before, classes, objects)
	try:
		with memory.write():
			node = classes[1](value=91)
			sequence = old([node])
			print('OLD_GENERIC ' + json.dumps({'constructed': True, 'base_exists': o.services.Entity.exists(old.id), 'canonical': o.services.Entity.get_by_annotation(list[classes[1]]) is old, 'instance_exists': o.services.Entity.exists(sequence.id)}), flush=True)
			raise ValueError('diagnostic abort')
	except ValueError as error:
		assert str(error) == 'diagnostic abort'
	except (TypeError, LookupError, AttributeError) as error:
		print('OLD_GENERIC ' + json.dumps({'constructed': False, 'error': repr(error)}), flush=True)
	assert get_facts() == before


# Run all prior automatic witnesses and enforce their previously failed checks.
# ----------------------------------------------------------------------
def run_prior():
	result = subprocess.run([sys.executable, automatic.__file__, 'candidate'], capture_output=True, text=True, timeout=TIMEOUT*12)
	print(result.stdout, end='', flush=True)
	assert result.returncode == 0, result.stderr
	reports = [json.loads(line.split(' ',1)[1]) for line in result.stdout.splitlines() if line.startswith('ABORTED_METADATA ')]
	assert len(reports) == 2
	assert all(report == {'tag': None, '_tag': None, 'annotations': []} for report in reports)
	bases = [json.loads(line.split(' ',1)[1]) for line in result.stdout.splitlines() if line.startswith('GENERIC_BASE ')]
	assert len(bases) == 1 and bases[0]['canonical'] and bases[0]['exists']


# Execute every independent witness in a fresh store.
# ----------------------------------------------------------------------
def run_child(mode):
	with tempfile.TemporaryDirectory(prefix='o-generic-retry-') as path:
		result = subprocess.run([sys.executable, __file__, path, mode], capture_output=True, text=True, timeout=TIMEOUT*3)
		assert result.returncode == 0, (mode, result.stdout, result.stderr)
	return result.stdout


# Keep the fixture source unchanged during each comparison.
# ----------------------------------------------------------------------
def run():
	run_prior()
	root = os.path.join(o.__path__, FIXTURE_DIRECTORY)
	try:
		for name, source in automatic.FIXTURES.items():
			path = os.path.join(root, name)
			assert not os.path.exists(path)
			with open(path, 'w') as file:
				file.write(source)
		reports = {}
		for mode in MODES:
			for line in run_child(mode).splitlines():
				if line.startswith('DELTA '):
					reports[mode] = json.loads(line[6:])
				else:
					print(line, flush=True)
		assert reports['clean'] == reports['child-first'] == reports['generic-first']
		print('GENERIC_EXACT ' + json.dumps({'facts': len(reports['clean']), 'equal': True}), flush=True)
		print(run_child('old'), end='', flush=True)
	finally:
		for name in automatic.FIXTURES:
			path = os.path.join(root, name)
			if os.path.exists(path):
				os.remove(path)


if __name__ == '__main__':
	if len(sys.argv) == 3 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2])
	elif len(sys.argv) == 1:
		run()
	elif sys.argv[2] == 'old':
		check_old(sys.argv[1])
	else:
		check(sys.argv[1], sys.argv[2])
