# ==============================================================================
# TEST STRICT RESULTS
# ==============================================================================
# PURPOSE:
# Verify symmetric typed invocation and identity preservation without JSON.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Strict conversion and failure assertions.
# Delegates: Casting and persistence to the actual ontology runtime.
# ==============================================================================

import asyncio

from almasi import a, o


class TestStrictResults(o.Tester):

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Convert native results to their declared O representations.
	# ----------------------------------------------------------------------
	@classmethod
	def test_native_results(cls):
		probe = o.tests.StrictProbe()

		for name, value, expected in (
			('number', '42', 42),
			('numbers', [1, '2'], [1, 2]),
			('person', {'name': 'Ada'}, {'name': 'Ada'}),
			('number', o.Float(42.0), 42)
		):
			probe._result = value
			method        = getattr(probe, name)
			data_type     = probe.__get_method_signature__(name)['output']['type']
			result        = method()

			assert isinstance(result, data_type)
			assert result.to_data() == expected

		probe._result = None
		assert probe.command() is None

		probe._result = 'stdout'
		assert asyncio.run(probe.text()).to_data() == 'stdout'

	# Preserve the identity of compatible O inputs and outputs without writes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_ontology_values(cls):
		probe       = o.tests.StrictProbe()
		person_type = probe.__get_method_signature__('identify')['inputs']['person']['type']
		person      = person_type(name='Ada')
		age         = o.Int(42)
		binary      = o.Bytes(b'\x00\xff')

		probe._result = age

		with a.services.Tracker.track_writes() as changes:
			assert probe.number() is age
			assert probe.identify(person, age) is person
			assert probe.binary(binary) is binary

		assert not changes.observed_ids
		assert probe.identify({'name': 'Ada'}, '42').to_data() == {'name': 'Ada'}
		assert probe.binary(b'\x00\xff').to_data() == b'\x00\xff'

	# Preserve the default contract and reject incompatible input and output.
	# ----------------------------------------------------------------------
	@classmethod
	def test_errors_and_defaults(cls):
		probe = o.tests.StrictProbe()

		assert probe.defaulted().to_data() == 7
		assert probe.defaulted('8').to_data() == 8
		assert probe.nullable().to_data() == 0
		assert probe.nullable(None).to_data() == 0
		assert probe.nullable('9').to_data() == 9

		for method, arguments in (
			(probe.defaulted, ('invalid',)),
			(probe.defaulted, (None,)),
			(probe.identify, ()),
			(probe.nested, ()),
		):
			try:
				method(*arguments)
			except a.exceptions.StrictInputError:
				assert True
			else:
				assert False, method.__name__

		for name, value in (('number', 'invalid'), ('number', None), ('command', 1)):
			probe._result = value

			try:
				getattr(probe, name)()
			except a.exceptions.StrictOutputError:
				assert True
			else:
				assert False, name
