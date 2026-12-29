# ==============================================================================
# TEST CONTROLLER
# ==============================================================================
# PURPOSE:
# Verify operation membership, lazy schemas and external invocation boundaries.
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

	# Supply a synchronous declaration that cannot be exposed.
	# ----------------------------------------------------------------------
	@staticmethod
	def _synchronous(self) -> o.Int:
		return 42

	# Supply a variadic declaration that cannot be exposed.
	# ----------------------------------------------------------------------
	@staticmethod
	async def _variadic(self, *values: o.Int) -> o.Int:
		return 42

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Discover native operations and invoke through one checked boundary.
	# ----------------------------------------------------------------------
	@classmethod
	def test_invoke(cls):
		probe       = o.tests.ControllerProbe
		person_type = probe.__get_method_signature__('identify')['inputs']['person']['type']
		person      = person_type(name='Ada')
		age         = o.Int(42)

		assert probe.__is_valid_method__('identify')
		assert not probe.__is_valid_method__('_hidden')
		assert not probe.__is_valid_method__('missing')
		assert not probe.__is_valid_method__('print')
		assert probe.__get_method__('identify', __name__='identify') is not None
		assert probe.__get_method__('identify', __name__='number') is None
		assert probe.__get_method__('print') is None

		assert {method.__name__ for method in probe.__list_methods__()} == {
			'identify', 'observed', 'number', 'command', 'defaulted', 'nested', 'invalid_output', 'binary'
		}

		with a.services.Tracker.track_writes() as changes:
			assert asyncio.run(probe.__invoke__('identify', person=person, age=age)) is person

		assert not changes.observed_ids
		assert asyncio.run(probe.__invoke__('identify', person={'name': 'Ada'}, age='42')).to_data() == {'name': 'Ada'}
		assert asyncio.run(probe.__invoke__('number')).to_data() == 42
		assert asyncio.run(probe.__invoke__('number', utm_source='chatgpt.com')).to_data() == 42
		assert asyncio.run(probe.__invoke__('defaulted', value='8', extra=object())).to_data() == 8
		assert asyncio.run(probe.__invoke__('defaulted', extra=1)).to_data() == 7
		assert asyncio.run(probe.__invoke__('command')) is None
		assert asyncio.run(probe.__invoke__('defaulted')).to_data() == 7
		assert asyncio.run(probe.__invoke__('defaulted', other=None)).to_data() == 7
		assert asyncio.run(probe.__invoke__('defaulted', other='8')).to_data() == 8
		assert asyncio.run(probe.__invoke__('binary', value=b'\x00\xff')).to_data() == b'\x00\xff'

		for name in ('_hidden', 'print', 'missing'):
			try:
				asyncio.run(probe.__invoke__(name))
			except AttributeError:
				assert True
			else:
				assert False, name

	# Exclude bound inputs while retaining dependencies on independent state.
	# ----------------------------------------------------------------------
	@classmethod
	def test_observed_invocation(cls):
		probe = o.tests.ControllerProbe
		o.V.controller_observed = 19

		value    = o.Int(23)
		resource = a.Resource()

		try:
			result = asyncio.run(probe.__invoke__('observed', resource, value=value))

			assert result.to_data() == 42
			assert value.id not in resource.observed_ids
			assert result.id not in resource.observed_ids
			assert o.V.id in resource.observed_ids
			assert resource.callback is None

			previous = resource.observed_ids.copy()
			result   = asyncio.run(probe.__invoke__('observed', resource, value='23', extra=o.Int(99)))

			assert result.to_data() == 42
			assert resource.observed_ids == previous
		finally:
			del o.V.controller_observed

	# Distinguish external arguments from the operation's internal execution.
	# ----------------------------------------------------------------------
	@classmethod
	def test_invocation_errors(cls):
		probe = o.tests.ControllerProbe

		for arguments in ({'value': 'invalid'}, {'value': None}):
			try:
				asyncio.run(probe.__invoke__('defaulted', extra=1, **arguments))
			except a.exceptions.StrictInputError:
				assert True
			else:
				assert False, arguments

		for arguments in ({}, {'extra': 1}, {'person': {'name': 'Ada'}, 'extra': 1}):
			try:
				asyncio.run(probe.__invoke__('identify', **arguments))
			except a.exceptions.StrictInputError:
				assert True
			else:
				assert False, arguments

		try:
			asyncio.run(probe.number())
		except RuntimeError:
			assert True
		else:
			assert False, 'Direct operation call accepted'

		try:
			asyncio.run(probe.__invoke__('nested'))
		except RuntimeError as error:
			assert isinstance(error.__cause__, a.exceptions.StrictInputError)
		else:
			assert False, 'Nested input error escaped the controller boundary'

		try:
			asyncio.run(probe.__invoke__('invalid_output'))
		except a.exceptions.StrictOutputError:
			assert True
		else:
			assert False, 'Invalid operation result accepted'

	# Project schemas only on request and reflect requiredness without writes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_method_schema(cls):
		probe = o.tests.ControllerProbe

		with a.services.Tracker.track_writes() as changes:
			schema    = probe.__get_method_schema__('identify')
			empty     = probe.__get_method_schema__('command')
			defaulted = probe.__get_method_schema__('defaulted')
			api       = probe.__get_api__()

		assert not changes.observed_ids
		assert set(schema) == {'description', 'inputs', 'output'}
		assert schema['inputs']['required'] == ['person', 'age']
		assert 'jsonschema' not in probe.__get_method_signature__('identify')['output']
		assert empty['output'] == {'type': 'null'}
		assert 'required' not in defaulted['inputs']

		o.JsonSchema.validate(defaulted['inputs'], {})
		o.JsonSchema.validate(defaulted['inputs'], {'other': None})
		o.JsonSchema.validate(schema['inputs'], {'person': {'name': 'Ada'}, 'age': 42})

		binary = {'type': 'string', 'format': 'binary'}

		assert set(api) == {method.__name__ for method in probe.__list_methods__()}
		assert api['binary']['inputs']['properties'] == {'value': binary}
		assert api['binary']['inputs']['required'] == ['value']
		assert api['binary']['output'] == binary
		assert asyncio.run(probe.__invoke__('binary', value=b'\x00\xff')).to_data() == b'\x00\xff'

	# Reject unsupported operation declarations before controller construction.
	# ----------------------------------------------------------------------
	@classmethod
	def test_invalid_operations(cls):
		for method in (cls._synchronous, cls._variadic):
			try:
				class Invalid(o.base.Controller):
					number = method
			except TypeError as error:
				assert 'Invalid controller declaration: number' in str(error)
			else:
				assert False
