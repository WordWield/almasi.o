# ==============================================================================
# TEST STRICT RESULTS
# ==============================================================================
# PURPOSE:
# Verify native results without losing O identity or schema enforcement.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Checked call, serialization and no-write assertions.
# Delegates: Validation and persistence to the actual runtime.
# ==============================================================================

import asyncio

from jsonschema import Draft202012Validator, ValidationError

from almasi import a, o


class TestStrictResults(o.Tester):

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Return native values unchanged without constructing persistent entities.
	# ----------------------------------------------------------------------
	@classmethod
	def test_native_results(
		cls
	):
		probe = o.tests.StrictProbe()

		for name, value in (
			('number', 42),
			('numbers', [1, 2]),
			('person', {'name': 'Ada'}),
			('command', None)
		):
			probe._result = value
			method        = getattr(probe, name)
			field         = probe.__get_method_signature__(name)['output']

			with a.services.Tracker.track_writes() as changes:
				assert method() is value
				assert probe.__from_o__(field, value) is value

			assert not changes.observed_ids

		probe._result = 'stdout'
		assert asyncio.run(probe.text()) == 'stdout'

	# Reject malformed raw results at both checked and serialization boundaries.
	# ----------------------------------------------------------------------
	@classmethod
	def test_invalid_results(
		cls
	):
		probe = o.tests.StrictProbe()

		for name, value, error in (
			('number', '42', ValidationError),
			('number', True, ValidationError),
			('number', float('nan'), ValueError),
			('number', object(), TypeError),
			('numbers', [1, '2'], ValidationError),
			('person', {}, ValidationError),
			('person', {'name': 'Ada', 'extra': 1}, ValidationError),
			('command', 1, ValidationError)
		):
			probe._result = value
			field         = probe.__get_method_signature__(name)['output']

			for method, args in ((getattr(probe, name), ()), (probe.__from_o__, (field, value))):
				try:
					method(*args)
				except error:
					assert True
				else:
					assert False, (name, value)

		probe._result = 1

		try:
			asyncio.run(probe.text())
		except ValidationError:
			assert True
		else:
			assert False

	# Keep real O objects and reject a different O type even if JSON is compatible.
	# ----------------------------------------------------------------------
	@classmethod
	def test_ontology_results(
		cls
	):
		probe = o.tests.StrictProbe()
		field = probe.__get_method_signature__('number')['output']
		value = o.Int(42)

		probe._result = value
		assert probe.number() is value
		assert probe.__from_o__(field, value) == 42

		value         = o.Float(42.0)
		probe._result = value

		for method, args in ((probe.number, ()), (probe.__from_o__, (field, value))):
			try:
				method(*args)
			except TypeError:
				assert True
			else:
				assert False

	# Preserve compatible O inputs and validate data before any necessary cast.
	# ----------------------------------------------------------------------
	@classmethod
	def test_ontology_inputs(cls):
		probe = o.tests.StrictProbe()

		for name, value in (
			('number', o.Int(42)),
			('numbers', o.tests.StrictProbe.__get_method_signature__('numbers')['output']['type']([1, 2])),
			('person', o.tests.StrictProbe.__get_method_signature__('person')['output']['type'](name='Ada'))
		):
			field = probe.__get_method_signature__(name)['output']

			with a.services.Tracker.track_writes() as changes:
				assert probe.__to_o__(field, value) is value

			assert not changes.observed_ids

		field = probe.__get_method_signature__('person')['output']
		value = o.Dict({'name': 'Ada'})

		for data in (value, {'name': 'Ada'}):
			converted = probe.__to_o__(field, data)
			assert isinstance(converted, field['type'])
			assert converted.to_data() == {'name': 'Ada'}

		for invalid in (o.Dict({}), o.Dict({'name': 42}), o.Dict({'name': 'Ada', 'extra': 1})):
			with a.services.Tracker.track_writes() as changes:
				try:
					probe.__to_o__(field, invalid)
				except ValidationError:
					assert True
				else:
					assert False

			assert not changes.observed_ids

		field = probe.__get_method_signature__('number')['output']
		assert probe.__to_o__(field, 42).to_data() == 42

		for invalid in ('42', o.Str('42')):
			try:
				probe.__to_o__(field, invalid)
			except ValidationError:
				assert True
			else:
				assert False

	# Convert complete named argument sets without reconstructing matching entities.
	# ----------------------------------------------------------------------
	@classmethod
	def test_arguments_to_o(
		cls
	):
		probe       = o.tests.StrictProbe()
		person_type = probe.__get_method_signature__('identify')['inputs']['person']['type']
		person      = person_type(name='Ada')
		age         = o.Int(42)

		with a.services.Tracker.track_writes() as changes:
			arguments = probe.__arguments_to_o__('identify', {'person': person, 'age': age})
			assert type(arguments) is dict
			assert arguments['person'] is person
			assert arguments['age'] is age
			assert probe.identify(**arguments) is person

		assert not changes.observed_ids

		arguments = probe.__arguments_to_o__('identify', {'age': 42, 'person': {'name': 'Ada'}})
		assert isinstance(arguments['person'], person_type)
		assert isinstance(arguments['age'], o.Int)
		assert arguments['age'].to_data() == 42
		assert probe.identify(**arguments).to_data() == {'name': 'Ada'}
		assert probe.__arguments_to_o__('number', {}) == {}

		for invalid in (
			{},
			{'person': person},
			{'person': person, 'age': age, 'extra': 1},
			{'person': person, 'age': '42'},
			{'person': {}, 'age': age}
		):
			try:
				probe.__arguments_to_o__('identify', invalid)
			except ValidationError:
				assert True
			else:
				assert False, invalid

	# Publish the same fixed argument contract without allocating O entities.
	# ----------------------------------------------------------------------
	@classmethod
	def test_method_schema(
		cls
	):
		probe = o.tests.StrictProbe()

		with a.services.Tracker.track_writes() as changes:
			schema = probe.__get_method_schema__('identify')
			empty  = probe.__get_method_schema__('command')

		assert not changes.observed_ids
		assert set(schema) == {'description', 'inputs', 'output'}
		assert schema['inputs']['required'] == ['person', 'age']
		assert schema['output'] == probe.__get_method_signature__('identify')['output']['jsonschema']

		validator = Draft202012Validator(schema['inputs'])
		Draft202012Validator.check_schema(schema['inputs'])
		assert validator.is_valid({'person': {'name': 'Ada'}, 'age': 42})
		assert not validator.is_valid({'person': {'name': 'Ada'}})
		assert not validator.is_valid({'person': {'name': 'Ada'}, 'age': 42, 'extra': True})
		assert not validator.is_valid({'person': {}, 'age': 42})
		assert Draft202012Validator(empty['inputs']).is_valid({})
		assert not Draft202012Validator(empty['inputs']).is_valid({'extra': True})
		assert empty['output'] == {'type': 'null'}
