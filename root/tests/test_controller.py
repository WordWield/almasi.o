# ==============================================================================
# TEST CONTROLLER
# ==============================================================================
# PURPOSE:
# Verify external operation discovery, schemas and typed invocation.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Controller contract assertions.
# Delegates: Execution and conversion to the actual runtime.
# ==============================================================================

import asyncio

from almasi import a, o


class TestController(o.Tester):

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Determine whether the native validator accepts a test value.
	# ----------------------------------------------------------------------
	@staticmethod
	def _is_valid(schema, value):
		try:
			o.JsonSchema.validate(schema, value)
			result = True
		except TypeError:
			result = False

		return result

	# Supply a synchronous declaration that cannot be exposed by a controller.
	# ----------------------------------------------------------------------
	@staticmethod
	def _synchronous(self) -> o.Int:
		return 42

	# Supply an optional argument that cannot be exposed by a controller.
	# ----------------------------------------------------------------------
	@staticmethod
	async def _defaulted(self, value: o.Int = None) -> o.Int:
		return value

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Convert complete named argument sets without reconstructing matching entities.
	# ----------------------------------------------------------------------
	@classmethod
	def test_arguments_to_o(
		cls
	):
		probe       = o.tests.ControllerProbe
		person_type = probe.__get_method_signature__('identify')['inputs']['person']['type']
		person      = person_type(name='Ada')
		age         = o.Int(42)

		with a.services.Tracker.track_writes() as changes:
			arguments = probe.__arguments_to_o__('identify', {'person': person, 'age': age})
			assert type(arguments) is dict
			assert arguments['person'] is person
			assert arguments['age'] is age
			assert asyncio.run(probe.identify(**arguments)) is person

		assert not changes.observed_ids

		arguments = probe.__arguments_to_o__('identify', {'age': 42, 'person': {'name': 'Ada'}})
		assert isinstance(arguments['person'], person_type)
		assert isinstance(arguments['age'], o.Int)
		assert arguments['age'].to_data() == 42
		assert asyncio.run(probe.identify(**arguments)).to_data() == {'name': 'Ada'}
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
			except TypeError:
				assert True
			else:
				assert False, invalid

	# Publish the same fixed argument contract without allocating O entities.
	# ----------------------------------------------------------------------
	@classmethod
	def test_method_schema(
		cls
	):
		probe = o.tests.ControllerProbe

		with a.services.Tracker.track_writes() as changes:
			schema = probe.__get_method_schema__('identify')
			empty  = probe.__get_method_schema__('command')

		assert not changes.observed_ids
		assert set(schema) == {'description', 'inputs', 'output'}
		assert schema['inputs']['required'] == ['person', 'age']
		assert schema['output'] == probe.__get_method_signature__('identify')['output']['jsonschema']

		assert cls._is_valid(schema['inputs'], {'person': {'name': 'Ada'}, 'age': 42})
		assert not cls._is_valid(schema['inputs'], {'person': {'name': 'Ada'}})
		assert not cls._is_valid(schema['inputs'], {'person': {'name': 'Ada'}, 'age': 42, 'extra': True})
		assert not cls._is_valid(schema['inputs'], {'person': {}, 'age': 42})
		assert cls._is_valid(empty['inputs'], {})
		assert not cls._is_valid(empty['inputs'], {'extra': True})
		assert empty['output'] == {'type': 'null'}

	# Invoke only selected operations and preserve typed result identity.
	# ----------------------------------------------------------------------
	@classmethod
	def test_invoke(cls):
		probe       = o.tests.ControllerProbe
		person_type = probe.__get_method_signature__('identify')['inputs']['person']['type']
		person      = person_type(name='Ada')

		assert probe.__is_valid_method__('identify')
		assert not probe.__is_valid_method__('_hidden')
		assert not probe.__is_valid_method__('missing')
		assert not probe.__is_valid_method__('print')
		assert set(probe.__list_operations__()) == {'identify', 'number', 'command'}
		assert set(probe.__get_api__()) == {'identify', 'number', 'command'}
		assert asyncio.run(probe.__invoke__('identify', {'person': person, 'age': 42})) is person
		assert asyncio.run(probe.__invoke__('number', {})) == 42
		assert asyncio.run(probe.__invoke__('command', {})) is None

		for name in ('_hidden', 'print', 'missing'):
			try:
				asyncio.run(probe.__invoke__(name, {}))
			except AttributeError:
				assert True
			else:
				assert False, name

	# Reject invalid operation declarations before constructing a controller.
	# ----------------------------------------------------------------------
	@classmethod
	def test_invalid_operations(cls):
		for method in (cls._synchronous, cls._defaulted):
			try:
				class Invalid(o.base.Controller):
					number = method
			except TypeError as error:
				assert 'Invalid controller declaration: number' in str(error)
			else:
				assert False
