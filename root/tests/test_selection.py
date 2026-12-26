# ==============================================================================
# TEST SELECTION
# ==============================================================================
# PURPOSE:
# Verify deterministic composition over original persistent O identities.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Selection regression checks.
# Delegates: Isolated storage setup to O's existing test infrastructure.
# ==============================================================================

from unittest      import TestCase
from unittest.mock import Mock

from almasi import a, o


class TestSelection(o.Tester):

	RUNTIME_PREFIX = 'o_selection_'  # Isolate persistent selection fixtures.

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Combine types, nodes, IDs, iterables and selections into one identity set.
	# ----------------------------------------------------------------------
	@classmethod
	def test_membership(cls):
		state = cls._patch_runtime()

		try:
			Base  = o.T.extend('SelectionBase', value=int)
			Child = Base.extend('SelectionChild')
			Other = o.T.extend('SelectionOther', value=int)

			first  = Base(value=1)
			second = Child(value=2)
			third  = Other(value=3)
			atom   = o.Str('selection atom')

			selection = o.Selection(Base, third, first.id, (node for node in [atom, Base]), o.Selection(second))
			expected  = {first.id, second.id, third.id, atom.id, Base.id}

			assert set(selection.ids) == expected
			assert len(selection) == len(expected)
			assert set(selection.ids) == set(selection.ids)
			assert selection.ids is not selection.ids
			assert selection.nodes is not selection.nodes
			assert list(selection.nodes) == list(selection)
			with TestCase().assertRaises(AttributeError):
				selection.ids = expected

			assert {node.id for node in selection} == expected
			assert all(o.services.Entity.get(node.id) is node for node in selection)
			assert set(o.Selection().ids) == frozenset()
			assert set(o.Selection([Base]).ids) == {Base.id}
			assert {node.id for node in Base} == {first.id, second.id}
			assert next(Base.__instances__()) is first
			assert next(Child.__instances__()) is second
			assert all(o.services.Entity.get(node.id) is node for node in Base)
			assert set(o.Selection(selection).ids) == set(selection.ids)
		finally:
			cls._restore_runtime(state)

	# Preserve input membership and the extension type through successive filters.
	# ----------------------------------------------------------------------
	@classmethod
	def test_filter(cls):
		state = cls._patch_runtime()

		try:
			Model = o.T.extend('SelectionFilter', value=int)
			first = Model(value=1)
			second = Model(value=2)
			third = Model(value=3)

			Extended  = type('ExtendedSelection', (o.Selection,), {})
			selection = Extended(Model)
			filtered  = selection.filter(lambda node: node.value > 1).filter(lambda node: node.value < 3)

			assert type(filtered) is Extended
			assert set(filtered.ids) == {second.id}
			assert list(filtered)[0] is second
			assert set(selection.ids) == {first.id, second.id, third.id}
			assert set(selection.filter(lambda node: False).ids) == frozenset()

			with TestCase().assertRaises(ZeroDivisionError):
				selection.filter(lambda node: 1 / 0)
		finally:
			cls._restore_runtime(state)

	# Track membership and predicate reads through existing observation boundaries.
	# ----------------------------------------------------------------------
	@classmethod
	def test_observation(cls):
		state = cls._patch_runtime()

		try:
			Model = o.T.extend('SelectionObserved', value=int)
			item  = Model(value=1)

			with a.services.Tracker.track_reads() as reads:
				assert not o.Selection(Model).filter(lambda node: node.value > 2)

			assert {Model.id, item.id} <= reads.observed_ids

			with a.services.Tracker.track_writes() as writes:
				item.value = 3

			assert reads.observed_ids & writes.observed_ids
			assert set(o.Selection(Model).filter(lambda node: node.value > 2).ids) == {item.id}
		finally:
			cls._restore_runtime(state)

	# Observe exactly the captured IDs without subscribing or changing membership.
	# ----------------------------------------------------------------------
	@classmethod
	def test_to_resource(cls):
		service = o.services.ObjectChangeQueue
		service._queue.flush()
		cls._flush_observations()
		state    = cls._patch_runtime()
		resource = a.Resource()
		received = Mock()

		try:
			Model = o.T.extend('SelectionResource', value=int)
			first = Model(value=1)

			selection = o.Selection(Model)
			resource  = selection.to_resource()
			other     = selection.to_resource()
			second    = Model(value=2)
			service._queue.flush()
			cls._flush_observations()

			assert isinstance(resource, a.Resource)
			assert resource is not other
			assert resource.observed_ids == other.observed_ids == {first.id}
			assert resource.callback is None
			assert other.callback is None
			assert o.Selection().to_resource().observed_ids == set()

			cls._observe(resource, received)
			second.value = 3
			service._queue.flush()
			cls._flush_observations()
			received.assert_not_called()

			first.value = 4
			service._queue.flush()
			cls._flush_observations()
			received.assert_called_once_with({first.id: a.DataManager.CHANGED})
			assert set(selection.ids) == {first.id}
			assert other.callback is None

			cls._release(resource)
			first.value = 5
			service._queue.flush()
			cls._flush_observations()
			received.assert_called_once_with({first.id: a.DataManager.CHANGED})
		finally:
			cls._release(resource)
			service._queue.flush()
			cls._flush_observations()
			cls._restore_runtime(state)

	# Keep captured membership fixed and reject identities that no longer exist.
	# ----------------------------------------------------------------------
	@classmethod
	def test_snapshot(cls):
		state = cls._patch_runtime()

		try:
			Model = o.T.extend('SelectionSnapshot')
			first = Model()

			selection = o.Selection(Model)
			second    = Model()

			assert set(selection.ids) == {first.id}
			assert set(o.Selection(Model).ids) == {first.id, second.id}

			first.drop()

			assert set(o.Selection(selection).ids) == {first.id}

			with TestCase().assertRaises(LookupError):
				list(selection)

			with TestCase().assertRaises(TypeError):
				o.Selection('not a node')

			with TestCase().assertRaises(TypeError):
				o.Selection([True])
		finally:
			cls._restore_runtime(state)

	# Discover newly created descendants without retaining dropped type identities.
	# ----------------------------------------------------------------------
	@classmethod
	def test_type_iteration(cls):
		state = cls._patch_runtime()

		try:
			Base = o.T.extend('SelectionHierarchy')

			with a.services.Tracker.track_reads() as reads:
				assert list(Base) == []

			assert Base.id in reads.observed_ids

			Child = Base.extend('SelectionHierarchyChild')
			Leaf  = Child.extend('SelectionHierarchyLeaf')
			leaf  = Leaf()

			assert list(Base)[0] is leaf
			assert list(Child)[0] is leaf
			assert set(o.Selection(Base, Child, Leaf).ids) == {leaf.id}

			Child.drop()

			assert list(Base) == []

			with TestCase().assertRaises(LookupError):
				list(Child)
		finally:
			cls._restore_runtime(state)

	# Resolve uncached instances once and retain their canonical identity.
	# ----------------------------------------------------------------------
	@classmethod
	def test_cold_iteration(cls):
		state = cls._patch_runtime()

		try:
			Model = o.T.extend('SelectionCold', value=int)
			first = Model(value=1)

			o.services.Cache.unregister(first)

			loaded = next(Model.__instances__())

			assert loaded is not first
			assert loaded.id == first.id
			assert loaded.value == 1
			assert o.services.Entity.get(loaded.id) is loaded
			assert next(Model.__instances__()) is loaded
			assert next(iter(Model)) is loaded
		finally:
			cls._restore_runtime(state)


if __name__ == '__main__':
	TestSelection.run()
