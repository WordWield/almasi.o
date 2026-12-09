# ==============================================================================
# TEST MEMORY
# ==============================================================================
# Verify LMDB storage, transactions, zones, and explicit write ownership.
# ==============================================================================

import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor

from almasi import o
UNDEFINED = o.Undefined


class TestMemory(o.Tester):

	# ----------------------------------------------------------------------
	@classmethod
	def _patch_memory(cls):
		temp_root = os.path.join(o.__path__, '__tmp__')
		root      = None
		state     = {
			'root'         : UNDEFINED,
			'old_data_dir' : o.DATA_DIR,
			'old_size_key' : o.MEMORY_SIZE,
		}

		os.makedirs(temp_root, exist_ok=True)
		root = tempfile.mkdtemp(prefix='o_memory_', dir=temp_root)

		state['root'] = root

		o.DATA_DIR    = os.path.join('__tmp__', os.path.basename(root))
		o.MEMORY_SIZE = 10485760
		cls._switch_store(o.DATA_DIR)
		state['memory'] = o.services.Memory

		return state

	# ----------------------------------------------------------------------
	@classmethod
	def _restore_memory(cls, state):
		o.DATA_DIR    = state['old_data_dir']
		o.MEMORY_SIZE = state['old_size_key']
		cls._switch_store(o.DATA_DIR)

		if os.path.isdir(state['root']):
			shutil.rmtree(state['root'])

	# ----------------------------------------------------------------------
	@classmethod
	def test_initialize_sets_path_and_size(cls):
		state = cls._patch_memory()

		try:
			expected_path = os.path.realpath(os.path.join(o.__path__, o.DATA_DIR))

			assert state['memory'].path == expected_path
			assert state['memory'].size == 10485760
			assert os.path.isdir(state['memory'].path)
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_to_bytes_and_from_bytes_support_all_atomic_types(cls):
		values = (
			None,
			True,
			False,
			0,
			17,
			-4,
			0.0,
			3.25,
			'Alexander',
			b'abc',
		)

		for value in values:
			data = o.services.Memory.to_bytes(value)
			assert o.services.Memory.from_bytes(data) == value

	# ----------------------------------------------------------------------
	@classmethod
	def test_set_get_and_has(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']

			memory.set('o.T.User', 'Ada', None)

			assert memory.has('o.T.User') == True
			assert memory.get('o.T.User') == 'Ada'
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_get_returns_default_for_missing(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']

			assert memory.get('missing') is UNDEFINED
			assert memory.get('missing', 'fallback') == 'fallback'
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_unset_removes_value(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']

			memory.set('o.T.User', 7, None)
			memory.unset('o.T.User', None)

			assert memory.has('o.T.User') == False
			assert memory.get('o.T.User') is UNDEFINED
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_items_iterates_by_prefix(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']

			memory.set('o.T.User._.age.type', 7, None)
			memory.set('o.T.User._.name.default', 'Ada', None)
			memory.set('o.T.Other._.age.type', 9, None)

			items = list(memory.items('o.T.User._'))

			assert items == [
				('o.T.User._.age.type', 7),
				('o.T.User._.name.default', 'Ada'),
			]
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_keys_iterates_by_prefix(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']

			memory.set('o.T.User._.age.type', 7, None)
			memory.set('o.T.User._.name.default', 'Ada', None)
			memory.set('o.T.Other._.age.type', 9, None)

			keys = list(memory.keys('o.T.User._'))

			assert keys == [
				'o.T.User._.age.type',
				'o.T.User._.name.default',
			]
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_unset_all_removes_prefix(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']

			memory.set('o.T.User._.age.type', 7, None)
			memory.set('o.T.User._.name.default', 'Ada', None)
			memory.set('o.T.Other._.age.type', 9, None)

			memory.unset_all('o.T.User._', None)

			assert memory.has('o.T.User._.age.type') == False
			assert memory.has('o.T.User._.name.default') == False
			assert memory.has('o.T.Other._.age.type') == True
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_write_batch_groups_operations(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']

			with memory.write() as batch:
				batch.set('o.T.User.name', 'Ada', None)
				batch.set('o.T.User.age', 37, None)

			assert memory.get('o.T.User.name') == 'Ada'
			assert memory.get('o.T.User.age') == 37
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_nested_write_batch_reuses_transaction(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']

			with memory.write() as outer:
				with memory.write() as inner:
					assert outer is inner
					inner.set('o.T.User.name', 'Ada', None)

			assert memory.get('o.T.User.name') == 'Ada'
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_zone_set_get_has_and_remove(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']
			zone   = memory.zone('o.T.User._.')

			zone.set('age.type', 7)

			assert zone.has('age.type') == True
			assert zone.get('age.type') == 7
			assert memory.get('o.T.User._.age.type') == 7

			zone.unset('age.type')

			assert zone.has('age.type') == False
			assert zone.get('age.type') is UNDEFINED
			assert memory.has('o.T.User._.age.type') == False
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_zone_get_returns_default_for_missing(cls):
		state = cls._patch_memory()

		try:
			zone = state['memory'].zone('o.T.User._.')

			assert zone.get('missing') is UNDEFINED
			assert zone.get('missing', 'fallback') == 'fallback'
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_zone_items_and_keys_strip_prefix(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']
			zone   = memory.zone('o.T.User._.')

			memory.set('o.T.User._.age.type', 7, None)
			memory.set('o.T.User._.name.default', 'Ada', None)
			memory.set('o.T.Other._.age.type', 9, None)

			items = list(zone.items())
			keys  = list(zone.keys())

			assert items == [
				('age.type', 7),
				('name.default', 'Ada'),
			]
			assert keys == [
				'age.type',
				'name.default',
			]
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_zone_clear_removes_only_zone_prefix(cls):
		state = cls._patch_memory()

		try:
			memory = state['memory']
			zone   = memory.zone('o.T.User._.')

			zone.set('age.type', 7)
			zone.set('name.default', 'Ada')
			memory.set('o.T.Other._.age.type', 9, None)

			zone.clear()

			assert memory.has('o.T.User._.age.type') == False
			assert memory.has('o.T.User._.name.default') == False
			assert memory.has('o.T.Other._.age.type') == True
			assert zone.has('age.type') == False
		finally:
			cls._restore_memory(state)

	# ----------------------------------------------------------------------
	@classmethod
	def test_zone_prefix_is_isolated(cls):
		state = cls._patch_memory()

		try:
			memory    = state['memory']
			user_zone = memory.zone('o.T.User._.')
			post_zone = memory.zone('o.T.Post._.')

			user_zone.set('title.default', 'User')
			post_zone.set('title.default', 'Post')

			assert user_zone.get('title.default') == 'User'
			assert post_zone.get('title.default') == 'Post'
			assert memory.get('o.T.User._.title.default') == 'User'
			assert memory.get('o.T.Post._.title.default') == 'Post'
		finally:
			cls._restore_memory(state)

	# Read only committed data when a different thread owns pending writes.
	# ----------------------------------------------------------------------
	@staticmethod
	def _read_snapshot(memory, key):
		return (
			memory.get(key),
			memory.has(key + '.pending'),
			list(memory.items(key)),
			list(memory.keys(key))
		)

	# Preserve read-your-writes without exposing pending writes to another thread.
	# ----------------------------------------------------------------------
	@classmethod
	def test_thread_write_isolation(
		cls
	):
		state = cls._patch_memory()

		try:
			memory = state['memory']
			key    = 'thread-isolation'
			memory.set(key, 1, [])

			with ThreadPoolExecutor(max_workers=1) as pool:
				with memory.write() as outer:
					outer.set(key, 2, [])
					outer.set(key + '.pending', 3, [])
					assert cls._read_snapshot(memory, key) == (2, True, [(key, 2), (key + '.pending', 3)], [key, key + '.pending'])

					snapshot = pool.submit(cls._read_snapshot, memory, key).result(timeout=5)
					assert snapshot == (1, False, [(key, 1)], [key])

					with memory.write() as inner:
						assert inner is outer

				snapshot = pool.submit(cls._read_snapshot, memory, key).result(timeout=5)
				assert snapshot == (2, True, [(key, 2), (key + '.pending', 3)], [key, key + '.pending'])
		finally:
			cls._restore_memory(state)

	# Give readers independent snapshots even while another read scope remains open.
	# ----------------------------------------------------------------------
	@classmethod
	def test_thread_read_isolation(
		cls
	):
		state = cls._patch_memory()

		try:
			memory = state['memory']
			key    = 'thread-read'
			memory.set(key, 1, [])

			with ThreadPoolExecutor(max_workers=1) as pool:
				with memory.read() as outer:
					assert outer.get(key) == 1

					with memory.read() as inner:
						assert inner is outer

					pool.submit(memory.set, key, 2, []).result(timeout=5)
					assert pool.submit(memory.get, key).result(timeout=5) == 2
					assert memory.get(key) == 1

				assert memory.get(key) == 2
		finally:
			cls._restore_memory(state)

	# Restore native values, membership and canonical identities after abort.
	# ----------------------------------------------------------------------
	@classmethod
	def test_object_rollback_coherence(cls):
		state = cls._patch_runtime()

		try:
			Model    = o.T.extend('MemoryRollbackProbe', value=int)
			first    = Model(value=1)
			second   = Model(value=2)
			sequence = o.List([first, second])
			mapping  = o.Dict({first: 10, second: 20})
			victim   = Model(value=3)
			memory   = o.services.Memory
			members  = set(o.Selection(Model).ids)
			aborted  = False

			try:
				with memory.write():
					first.value = 11
					sequence[0] = second
					sequence.append(first)
					del sequence[1]
					mapping[first] = 30
					del mapping[second]
					created = Model(value=4)
					mapping[created] = 40
					victim.drop()

					assert first.value == 11
					assert sequence[0] is second and sequence[1] is first
					assert mapping[first] == 30
					assert mapping[created] == 40
					assert victim.id not in o.Selection(Model).ids
					raise ValueError('rollback')
			except ValueError as error:
				aborted = str(error) == 'rollback'

			assert aborted
			assert first.value == 1
			assert sequence[0] is first and sequence[1] is second
			assert len(sequence) == 2
			assert mapping[first] == 10 and mapping[second] == 20
			assert created not in mapping and len(mapping) == 2
			assert set(o.Selection(Model).ids) == members
			assert o.services.Entity.get(victim.id) is victim
			assert o.services.Entity.get(first.id) is first
			assert o.services.Entity.get(created.id) is UNDEFINED

			replacement = Model(value=5)
			assert replacement.id == created.id
			assert o.services.Entity.get(replacement.id) is replacement
			assert replacement is not created

			with memory.write():
				first.value = 12
				sequence.append(replacement)
				mapping[replacement] = 50
				victim.drop()

			assert first.value == 12
			assert sequence[2] is replacement
			assert mapping[replacement] == 50
			assert o.services.Entity.get(victim.id) is UNDEFINED
		finally:
			cls._restore_runtime(state)


	# Restore class defaults, field publication and version after abort.
	# ----------------------------------------------------------------------
	@classmethod
	def test_class_rollback_coherence(cls):
		state = cls._patch_runtime()

		try:
			Model   = o.T.extend('MemoryClassRollbackProbe', value=o.F(int, default=1), optional=o.F(str, default='old'))
			node    = Model()
			version = Model.__version__
			memory  = o.services.Memory
			aborted = False

			try:
				with memory.write():
					Model.value = 2
					del Model.optional
					Model.extra = o.F(int, default=3)
					created = Model()

					assert node.value == 2
					assert Model.extra == 3
					assert Model.__version__ == version + 1
					raise ValueError('rollback class')
			except ValueError as error:
				aborted = str(error) == 'rollback class'

			assert aborted
			assert Model.value == node.value == 1
			assert Model.optional == node.optional == 'old'
			assert Model.__annotations__.keys() == {'value', 'optional'}
			assert not hasattr(Model, 'extra') and '_extra' not in Model.__dict__
			assert Model.__version__ == version
			assert o.services.Entity.get(Model.id) is Model
			assert o.services.Entity.get(created.id) is UNDEFINED

			with memory.write():
				Model.value = 4

			assert Model.value == node.value == 4
		finally:
			cls._restore_runtime(state)

	# Restore inherited defaults without duplicating their field type.
	# ----------------------------------------------------------------------
	@classmethod
	def test_inherited_default_rollback(cls):
		state = cls._patch_runtime()

		try:
			Base   = o.T.extend('MemoryBaseRollbackProbe', value=o.F(int, default=1))
			Child  = Base.extend('Child')
			node   = Child()
			memory = o.services.Memory

			for original in (1, 2):
				aborted = False

				try:
					with memory.write():
						Child.value = 3
						assert Child.value == node.value == 3
						raise ValueError('rollback inherited default')
				except ValueError as error:
					aborted = str(error) == 'rollback inherited default'

				assert aborted
				assert Base.value == 1
				assert Child.value == node.value == original
				assert not Child.__zone__.has('_.value.type')
				assert o.services.Entity.get(Child.id) is Child

				if original == 1:
					assert '_value' not in Child.__dict__
					Child.value = 2
				else:
					assert Child.__dict__['_value'] == 2

			o.services.Cache.invalidate([Child.id])
			assert Child.value == node.value == 2
		finally:
			cls._restore_runtime(state)

	# A key index must use restored atomic values regardless of owner order.
	# ----------------------------------------------------------------------
	@classmethod
	def test_atomic_key_invalidation_order(cls):
		state = cls._patch_runtime()

		try:
			key     = o.Str('old')
			mapping = o.Dict({key: 7})
			memory  = o.services.Memory
			cache   = o.services.Cache

			key.__cast_in__('staged')
			memory.set(f'{key.__proto__}.__value__', 'old', [])
			assert key.__value__ == 'staged'
			cache.invalidate([mapping.id, key.id])

			assert key.__value__ == 'old'
			assert mapping['old'] == 7 and 'staged' not in mapping

			aborted = False

			try:
				with memory.write():
					key.__cast_in__('staged')
					mapping['new'] = 8
					raise ValueError('rollback key')
			except ValueError as error:
				aborted = str(error) == 'rollback key'

			assert aborted
			assert key.__value__ == 'old'
			assert mapping['old'] == 7 and 'new' not in mapping
		finally:
			cls._restore_runtime(state)


if __name__ == '__main__':
	TestMemory.run()
