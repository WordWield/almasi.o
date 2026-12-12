# ==============================================================================
# TEST GARBAGE
# ==============================================================================
# PURPOSE:
# Verify rooted persistence across exclusive ontology reloads.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Native graph and tree restart acceptance and root field regression.
# Delegates: Persistent collection to the normal ontology startup path.
# ==============================================================================

import subprocess
import sys
import tempfile

from almasi import o


class TestGarbage(o.Tester):

	RUNTIME_PREFIX = 'o_garbage_'  # Isolate the inherited root field regression.

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Compare persisted identities across two independent native O runtimes.
	# ----------------------------------------------------------------------
	@classmethod
	def _check_restart(cls, tree_mode):
		source = '''
import json
import os
import sys

from types import SimpleNamespace

from almasi import o

directory, mode, topology = sys.argv[1:]
type(o).__app__ = SimpleNamespace(__lib_path__=directory)
o.start(path=os.path.join(directory, 'ontology'), tree_mode=topology == 'tree')

if mode == 'create':
	kept  = o.Dict({'value': 7})
	items = o.List([kept])

	if not o.TREE_MODE:
		items.append(kept)

	o.V.gc_items = items
	o.V.gc_dict  = o.Dict({'key': 11})

	dict_bytes = o.services.Memory.get(f'{o.V.gc_dict.__proto__}.__items__')
	key_id     = int.from_bytes(dict_bytes[:8], 'little')

	detached = o.Dict({'lost': 3})
	o.V.gc_detached = detached
	del o.V.gc_detached

	rogue = o.List([o.Dict({'unpublished': 5})])
	lost  = [detached.id, rogue.id, rogue[0].id]

	if not o.TREE_MODE:
		first  = o.List([])
		second = o.List([first])
		first.append(second)
		lost.extend((first.id, second.id))

	# Legacy GC metadata is not part of the persistent graph.
	# --------------------------------------------------------------
	o.services.Memory.set('garbage/legacy', 1, ())
	o.services.Memory.set('garbage/counts/123', 2, ())
	o.services.Memory.set('garbage/retained/old-session/1', [123], ())

	with open(os.path.join(directory, 'ids.json'), 'w', encoding='utf-8') as stream:
		json.dump({'kept': kept.id, 'key': key_id, 'lost': lost}, stream)
else:
	with open(os.path.join(directory, 'ids.json'), encoding='utf-8') as stream:
		ids = json.load(stream)

	assert not o.services.Memory.has('garbage/legacy')
	assert not o.services.Memory.has('garbage/counts/123')
	assert not o.services.Memory.has('garbage/retained/old-session/1')
	assert not any(o.services.Memory.has(f'garbage/counts/{identifier}') for identifier in ids['lost'])
	assert any(ids == [o.V.id] for _, ids in o.services.Memory.items('garbage/retained/'))
	assert o.V.gc_items[0].id == ids['kept']
	assert o.V.gc_items[0]['value'] == 7
	assert o.V.gc_dict['key'] == 11
	assert o.services.Id.has(ids['key'])
	assert not any(o.services.Id.has(identifier) for identifier in ids['lost'])

	if o.TREE_MODE:
		assert o.V.gc_items[0].parent is o.V.gc_items
		assert not any(o.services.Memory.has(f'tree/parents/{identifier}') for identifier in ids['lost'])
	else:
		assert o.V.gc_items[0] is o.V.gc_items[1]

	assert o.Dict is type(o.V.gc_dict)
'''

		with tempfile.TemporaryDirectory(prefix='o_gc_restart_') as directory:
			for mode in ('create', 'verify'):
				result = subprocess.run(
					[sys.executable, '-c', source, directory, mode, 'tree' if tree_mode else 'graph'],
					capture_output = True,
					text           = True,
					timeout        = 30,
				)
				assert result.returncode == 0, result.stdout + result.stderr

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Retain only the graph reachable from the persistent root after a reload.
	# ----------------------------------------------------------------------
	@classmethod
	def test_graph_restart(cls):
		cls._check_restart(False)

	# Preserve tree ownership and dictionary keys while reclaiming detached trees.
	# ----------------------------------------------------------------------
	@classmethod
	def test_tree_restart(cls):
		cls._check_restart(True)

	# ----------------------------------------------------------------------
	@classmethod
	def test_root_value_allows_ad_hoc_regular_attrs(cls):
		state = cls._patch_runtime()

		try:
			value = o.services.Entity.ensure_value()
			value.foo = 1

			assert value.foo == 1
			assert value.__class__._.foo.type is o.Int
			assert o.services.Memory.has(f'{value.__proto__}.foo') == True

			del value.foo

			assert o.services.Memory.has(f'{value.__proto__}.foo') == False
			assert value.__class__.__has_field__('foo') == False
		finally:
			cls._restore_runtime(state)

if __name__ == '__main__':
	TestGarbage.run()
