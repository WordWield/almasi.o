# ==============================================================================
# TEST OBJECT READ TRACKING
# ==============================================================================
# PURPOSE:
# Verify the extracted O installer through the existing source tracking contract.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Assertions about reversible O read observation.
# Delegates: Scope collection to Tracker and interception to ObjectReadTracking.
# ==============================================================================

from types import DynamicClassAttribute

from almasi import a, o


class TestObjectReadTracking(o.Tester):

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Preserve cached, inherited and newly published field reads and restoration.
	# ----------------------------------------------------------------------
	@classmethod
	def test_read_installer(cls):
		tracker   = a.services.Tracker
		installer = o.installers.ObjectReadTracking
		original  = o.TMeta.__dict__['__publish_field__']
		Base      = o.T.extend('InstallerReadBase', value=int)
		Child     = Base.extend('Child', label=o.F(str, default='initial'))
		item      = Child(value=7)

		assert issubclass(installer, o.base.Installer)
		assert item.value == 7
		assert item.label == 'initial'
		assert item.description == ''

		with tracker.track_reads() as outer:
			assert isinstance(Base.__dict__['value'], DynamicClassAttribute)
			assert item.value == 7
			assert item.description == ''

			with tracker.track_reads() as inner:
				assert item.label == 'initial'
				Child.extra = o.F(int, default=9)
				assert item.extra == 9

			assert item.id in inner.observed_ids
			assert isinstance(Base.__dict__['value'], DynamicClassAttribute)

		assert item.id in outer.observed_ids
		assert 'value' not in Base.__dict__
		assert 'extra' not in Child.__dict__
		assert o.TMeta.__dict__['__publish_field__'] is original
		assert item.extra == 9

	# Preserve collection observations and restore descriptors after an exception.
	# ----------------------------------------------------------------------
	@classmethod
	def test_collection_restoration(cls):
		tracker = a.services.Tracker
		items   = o.List([1, 2])
		mapping = o.Dict({'one': 1})

		with tracker.track_reads() as resource:
			assert items[0] == 1
			assert mapping['one'] == 1
			assert 'one' in mapping

		assert {items.id, mapping.id} <= resource.observed_ids

		try:
			with tracker.track_reads(resource):
				assert isinstance(o.List.__dict__['__items__'], DynamicClassAttribute)
				assert items[1] == 2
				raise ValueError('Expected failure')
		except ValueError as error:
			assert str(error) == 'Expected failure'

		assert {items.id, mapping.id} <= resource.observed_ids
		assert '__items__' not in o.List.__dict__
		assert '__items__' not in o.Dict.__dict__
