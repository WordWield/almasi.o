import json
import os
import subprocess
import sys
import tempfile

from difflib    import unified_diff
from functools  import partial
from statistics import median
from time       import perf_counter_ns

from almasi import o

import consistency_disk_memory as disk

from consistency_batch_publication import hot, run_experiments as birth_tests
from consistency_class_read import apply_candidate as class_read
from consistency_direct_identity import apply_candidate as identity_patch, check_cold, seed as seed_cold
from consistency_exact_source import check_held_key, check_projection, check_corrupt, seed as seed_projection
from consistency_scoped_write import benchmark, check_original, check_stale, replace
from multiprocess_write_consistency import TIMEOUT, receive, signal, start

UNDEFINED = o.Undefined


# Apply changes only to the job-owned runtime copy, never tracked production.
# ----------------------------------------------------------------------
def edit(root, relative, transform):
	path = os.path.join(root, relative)
	with open(path) as file:
		before = file.read()
	after = transform(before)
	compile(after, path, 'exec')
	with open(path, 'w') as file:
		file.write(after)


# Make Zone a view of its owner's actual transaction, without cached values.
# ----------------------------------------------------------------------
def patch_memory(source):
	begin = source.index('\tdef get(self, key, default=UNDEFINED):', source.index('class Zone:'))
	end   = source.index('\t# Store a zone value', begin)
	source = source[:begin] + '''		def get(self, key, default=UNDEFINED):
		return self.memory.get(self._key(key), default)

	# Check the selected snapshot.
	# ----------------------------------------------------------------------
	def has(self, key):
		return self.get(key, UNDEFINED) is not UNDEFINED


'''.replace('\t\tdef get', '\tdef get', 1) + source[end:]
	for line in (
		'\t\t\t\tself.cache[key] = value\n',
		'\t\t\t\tself.cache[key] = UNDEFINED\n',
		'\t\t\tself.cache[key] = value\n',
	):
		source = replace(source, line, '')
	return source


# Register only genuine births in the existing writer-local map.
# ----------------------------------------------------------------------
def patch_cache(source):
	begin = source.index("\t\tbatch = o.services.Memory._transactions", source.index('\tdef register('))
	end   = source.index('\t\tif entity.id not in self.entities:', begin)
	return source[:begin] + source[end:]


# Preserve identity but never publish mutable field data into the wrapper.
# ----------------------------------------------------------------------
def patch_root(source):
	source = replace(source, '\t\to.services.Cache.register(self)\n\n', '')
	source = replace(
		source,
		"\t\t\tself    = sub_cls.__read__(f'_{version}')\n",
		"\t\t\tself    = sub_cls.__read__(f'_{version}')\n"
		"\t\t\tbatch   = o.services.Memory._transactions.__dict__['write']\n"
		'\t\t\tif batch._born is None:\n\t\t\t\tbatch._born = {}\n'
		'\t\t\tbatch._born[self.id] = self\n',
	)
	source = replace(source, '\t\t\tvalue    = child.__value__ if child.__class__.__is_atom__ else child\n', '')
	source = replace(source, '\n\t\tobject.__setattr__(self, name, value)\n', '\n')
	source = replace(
		source,
		'''			if self.__zone__.has(name):
				value = o.services.Entity.value(self.__zone__.get(name))
				object.__setattr__(self, name, value)
''',
		'''			child_id = self.__zone__.get(name, UNDEFINED)
			if child_id is not UNDEFINED:
				value = o.services.Entity.value(child_id)
''',
	)
	begin = source.index('\t\tif isinstance(self, (o.List, o.Dict)):', source.index('\tdef __invalidate__'))
	end = source.index('\t# Get retained dependants', begin)
	source = source[:begin] + source[end:]
	source = replace(source, '\n\t\to.services.Cache.unregister(entity)\n', '\n\t\t\to.services.Cache.unregister(entity)\n')
	return source


# Resolve native class defaults and cold instances from their owning state.
# ----------------------------------------------------------------------
def patch_meta(source):
	source = replace(source, "\t\tif default is not UNDEFINED:\n\t\t\ttype.__setattr__(cls, '_' + name, default)\n", '')
	source = replace(
		source,
		'''		if cls.__has_field__(name):
			return getattr(cls, f'_{name}')

		if name.startswith('_') and cls.__has_field__(name):
			field_name = name[1:]
			field      = getattr(cls._, field_name)
			default    = getattr(field, 'default', UNDEFINED)

			if default is UNDEFINED:
				raise AttributeError(name)

			return default
''',
		'''		owner = cls.__class__.__field_owner__(cls, name)
		if owner is not UNDEFINED:
			field_name = name[1:] if name.startswith('_') else name
			default = owner.__zone__.get(f'_.{field_name}.default', UNDEFINED)
			if default is UNDEFINED:
				raise AttributeError(name)
			return default
''',
	)
	source = replace(
		source,
		'\t\t\t\t\t\tentity = cls.__read__(name)',
		'\t\t\t\t\t\tentity = cls.__read__(name)\n\t\t\t\t\t\to.services.Cache.register(entity)',
	)
	source = replace(
		source,
		"\t\t\telse:\n\t\t\t\traise AttributeError(f'Field `{name}` is not defined on `{cls.__proto__}`')\n\t\t\t\n\t# Allocate",
		'\n\t# Allocate',
	)
	return source


# Read the atomic value from the selected transaction, not a copied slot.
# ----------------------------------------------------------------------
def patch_atom(source):
	begin = source.index('\t# Read atomic instance')
	end = source.index('\t# # Cast atomic value out', begin)
	return source[:begin] + '''	# Resolve the value without publishing a mutable instance attribute.
	# ----------------------------------------------------------------------
	@property
	def __value__(self):
		value = self.__zone__.get('__value__', UNDEFINED)
		if value is UNDEFINED:
			raise AttributeError('__value__')
		return value

''' + source[end:]


# Derive membership from one captured source; an optional memo is not authority.
# ----------------------------------------------------------------------
def membership(source, kind, optimized):
	begin = source.index('\tdef __load_items__(self):')
	end = source.index('\n\t# ', begin)
	if kind == 'list':
		decode = '''		items = value if isinstance(value, list) else [int.from_bytes(value[i:i+8], ENDIAN) for i in range(0, len(value), 8)]
'''
	else:
		decode = '''		items = value if isinstance(value, dict) else {
			int.from_bytes(value[i:i+8], ENDIAN): int.from_bytes(value[i+8:i+16], ENDIAN)
			for i in range(0, len(value), 16)
		}
'''
	body = '''	@property
	def __items__(self):
		value = self.__zone__.get('__items__', b'')
'''
	if optimized:
		body += '''		memo = self.__dict__.get('_membership')
		if memo is not None and memo[0] == value:
			items = memo[1]
		else:
'''
		body += '\n'.join('\t'+line if line else line for line in decode.split('\n'))
		body += "\t\t\tobject.__setattr__(self, '_membership', (value, items))\n"
	else:
		body += decode
	body += '\t\treturn items\n'
	if kind == 'dict':
		body += '''
	# Derive key meaning from its current class and atomic slot.
	# ----------------------------------------------------------------------
	@property
	def __key_ids__(self):
		with o.services.Memory.read():
			key_ids = {}
			memory  = o.services.Memory
			for key_id in self.__items__:
				proto = o.services.Id.get(key_id)
				if proto is UNDEFINED or not memory.has(proto):
					raise LookupError(key_id)
				cls = o.services.Entity.get(proto.rsplit('.', 1)[0])
				key = key_id
				if cls.__is_atom__:
					key = memory.get(proto + '.__value__', UNDEFINED)
					if key is UNDEFINED:
						raise AttributeError(proto)
				key_ids[key] = key_id
		return key_ids
'''
	return source[:begin] + body + source[end:]


# Use a single existing transaction for composite public observations.
# ----------------------------------------------------------------------
def scope(source, name):
	begin = source.index('\n', source.index('\tdef ' + name + '(')) + 1
	end = source.index('\n\t# ', begin)
	body = source[begin:end].rstrip('\n')
	return source[:begin] + '\t\twith o.services.Memory.read():\n' + '\n'.join('\t' + line if line else line for line in body.split('\n')) + '\n' + source[end:]


# Use snapshot-derived collection state for both reads and mutations.
# ----------------------------------------------------------------------
def patch_collection(source, kind, optimized):
	begin = source.index('\t# Read ' + kind + ' instance')
	end = source.index('\n\t# ', source.index('\t\treturn self', begin))
	source = source[:begin] + source[end:]
	source = replace(source, "\t\tobject.__setattr__(self, '__items__', " + ('list(items)' if kind == 'list' else 'dict(items)') + ')\n', '')
	source = membership(source, kind, optimized)
	if kind == 'list':
		source = replace(source, "\t\tremaining    = Counter(self.__dict__.get('__items__', []))\n", '')
		source = replace(source, '\t\twith o.services.Memory.write():\n\t\t\tfor item in value:', '\t\twith o.services.Memory.write():\n\t\t\tremaining = Counter(self.__items__)\n\t\t\tfor item in value:')
		if optimized:
			source = replace(source, '\t\tvalue = o.services.Entity.value(self.__items__[index])', '''		data = self.__zone__.get('__items__', b'')
		if isinstance(data, list):
			identifier = data[index]
		else:
			length = len(data) // 8
			if index < 0:
				index += length
			if 0 <= index < length:
				identifier = int.from_bytes(data[index*8:index*8+8], ENDIAN)
			else:
				raise IndexError(index)
		value = o.services.Entity.value(identifier)''')
		for name in ('__getitem__', '__iter__'):
			source = scope(source, name)
	else:
		source = replace(source, "\t\told_items   = self.__dict__.get('__items__', {})\n\t\tremaining   = Counter(list(old_items.keys()) + list(old_items.values()))\n", '')
		source = replace(source, '\t\twith o.services.Memory.write():\n\t\t\tfor key, item in value.items():', '\t\twith o.services.Memory.write():\n\t\t\told_items = self.__items__\n\t\t\tremaining = Counter(list(old_items.keys()) + list(old_items.values()))\n\t\t\tfor key, item in value.items():')
		source = replace(source, '\n\t\t\tif old_value_id is UNDEFINED:\n\t\t\t\tself.__key_ids__[self._key_id(key_child)] = key_id\n', '')
		source = replace(source, '\t\tkey_ids     = {}\n', '')
		source = replace(source, '\t\t\t\tkey_ids[self._key_id(key_child)] = key_child.id\n', '')
		source = replace(source, "\n\t\tobject.__setattr__(self, '__key_ids__', key_ids)\n", '')
		begin = source.index('\tdef __delitem__(self, key):')
		end = source.index('\n\t# Check dict key', begin)
		source = source[:begin] + '''	def __delitem__(self, key):
		with o.services.Memory.write():
			key_id = self._item_key_id(key)
			items = dict(self.__items__)
			if key_id in items:
				self.__unlink__(o.services.Entity.get(key_id))
				self.__unlink__(o.services.Entity.get(items[key_id]))
				del items[key_id]
				self.__save_items__(items)
			else:
				raise KeyError(key)

''' + source[end:]
		for name in ('__getitem__', '__contains__', 'keys', 'items'):
			source = scope(source, name)
	return source


# Combine established identity and allocator witnesses with direct state access.
# ----------------------------------------------------------------------
def apply_candidate(root, optimized):
	identity_patch(root, 'child')
	class_read(os.path.join(root, 't_meta.py'))
	for relative, transform in (
		('services/memory.py', patch_memory),
		('services/cache.py', patch_cache),
		('t.py', patch_root),
		('t_meta.py', patch_meta),
		('atom.py', patch_atom),
		('list.py', partial(patch_collection, kind='list', optimized=optimized)),
		('dict.py', partial(patch_collection, kind='dict', optimized=optimized)),
	):
		edit(root, relative, transform)
	for name in ('int', 'float', 'bool', 'str', 'bytes', 'null'):
		edit(root, name + '.py', lambda source: replace(source, "\t\tobject.__setattr__(self, '__value__', value)\n", ''))


# Run an old pinned reader across a real peer commit without notifications.
# ----------------------------------------------------------------------
def pinned_reader(directory, meta):
	start(directory, False)
	held = disk.hold(meta)
	with o.services.Memory.read():
		assert disk.observe(held) == disk.OLD
		print('READY', flush=True)
		assert sys.stdin.readline().strip() == 'READ'
		disk.report('PINNED', disk.observe(held), disk.OLD, same_identity=disk.same(held))
	assert sys.stdin.readline().strip() == 'FRESH'
	disk.report('FRESH', disk.observe(held), disk.NEW, same_identity=disk.same(held))


# Preserve snapshot boundaries in an independent two-process schedule.
# ----------------------------------------------------------------------
def check_pinned(directory):
	meta = disk.run_child(directory, 'seed').split('META ')[-1].strip()
	processes = []
	try:
		reader = subprocess.Popen([sys.executable, __file__, directory, 'pinned', meta], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
		processes.append(reader)
		receive(reader, 'READY')
		writer = subprocess.Popen([sys.executable, disk.__file__, directory, 'writer', meta, '0'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
		processes.append(writer)
		receive(writer, 'COMMITTED')
		assert json.loads(disk.run_child(directory, 'raw', meta).split('RAW ')[-1]) == disk.NEW
		signal(reader, 'READ')
		print('PINNED ' + receive(reader, 'PINNED '), flush=True)
		signal(reader, 'FRESH')
		print('FRESH ' + receive(reader, 'FRESH '), flush=True)
		signal(writer, 'RELEASE')
		assert all(process.wait(timeout=TIMEOUT) == 0 for process in processes)
	finally:
		for process in processes:
			if process.poll() is None:
				process.kill()
			process.wait(timeout=TIMEOUT)


# Measure actual native operations with and without an existing read scope.
# ----------------------------------------------------------------------
def read_benchmark(directory):
	start(directory, False)
	cls = o.T.extend('SnapshotBench', first=int)
	node = cls(first=10)
	atom = o.Int(91)
	sequence = o.List(list(range(1000)))
	mapping = o.Dict({'key': 30})
	o.V.hold = o.List([node, atom, sequence, mapping])
	for name, operation, count in (
		('identity', partial(o.services.Entity.get, node.id), 20000),
		('field', lambda: node.first, 2000),
		('atom', partial(o.services.Entity.value, atom.id), 2000),
		('dict', lambda: mapping['key'], 1000),
		('list', lambda: sequence[500], 1000),
		('iteration', lambda: list(sequence), 10),
	):
		for scoped in (False, True):
			samples = []
			for _ in range(5):
				before = perf_counter_ns()
				if scoped:
					with o.services.Memory.read():
						for _ in range(count):
							operation()
				else:
					for _ in range(count):
						operation()
				samples.append((perf_counter_ns() - before) / (count * 1000))
			print('READ_BENCH ' + json.dumps({'operation': name, 'scoped': scoped, 'median_us': median(samples), 'samples_us': samples}), flush=True)


# Run isolated native observations and retain the exact mismatch reports.
# ----------------------------------------------------------------------
def run_child(directory, mode, *args):
	result = subprocess.run([sys.executable, __file__, directory, mode, *args], capture_output=True, text=True, timeout=TIMEOUT * 3)
	assert result.returncode == 0, (result.stdout, result.stderr)
	return result.stdout


# Collect every diagnostic, without treating a mismatch as accepted.
# ----------------------------------------------------------------------
def run_experiments(mode):
	print('VARIANT ' + mode, flush=True)
	if mode != 'master2':
		disk.run_experiments(mode)
		with tempfile.TemporaryDirectory(prefix='o-pinned-snapshot-') as directory:
			check_pinned(directory)
	with tempfile.TemporaryDirectory(prefix='o-authoritative-read-') as directory:
		print(run_child(directory, 'bench'), end='', flush=True)
	for tree in (False, True):
		with tempfile.TemporaryDirectory(prefix='o-authoritative-write-') as directory:
			print(run_child(directory, 'write-bench', str(int(tree))), end='', flush=True)
	if mode in ('direct', 'optimized'):
		with tempfile.TemporaryDirectory(prefix='o-authoritative-cold-') as directory:
			meta = run_child(directory, 'seed-cold').split('META ')[-1].strip()
			print(run_child(directory, 'cold', meta), end='', flush=True)
		check_original()
		for name in ('delete', 'atom'):
			with tempfile.TemporaryDirectory(prefix='o-authoritative-key-') as directory:
				check_stale(directory, name)


if __name__ == '__main__':
	if len(sys.argv) == 4 and sys.argv[1] == 'patch':
		apply_candidate(sys.argv[2], sys.argv[3] == 'optimized')
	elif len(sys.argv) == 2:
		run_experiments(sys.argv[1])
	else:
		directory, mode = sys.argv[1:3]
		if mode == 'pinned':
			pinned_reader(directory, json.loads(sys.argv[3]))
		elif mode == 'bench':
			read_benchmark(directory)
		elif mode == 'write-bench':
			benchmark(directory, bool(int(sys.argv[3])))
		elif mode == 'seed-cold':
			seed_cold(directory)
		elif mode == 'cold':
			check_cold(directory, json.loads(sys.argv[3]), False)
