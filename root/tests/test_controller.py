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
import os
import tempfile

from queue import Empty, Queue
from time  import sleep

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

	# Compare complete invocation tracking with the controller-owned read boundary.
	# ----------------------------------------------------------------------
	@classmethod
	async def _compare_observed_invocation(cls):
		probe       = o.tests.ControllerProbe
		person_type = probe.__get_method_signature__('identify')['inputs']['person']['type']
		person      = person_type(name='Ada')
		typed_name  = o.Str('main')
		tracker     = a.services.Tracker
		queue       = o.services.ObjectChangeQueue._queue

		queue.flush()

		for observed, name in ((False, 'main'), (True, 'main'), (True, typed_name)):
			resource = a.Resource()
			received = []

			resource.subscribe(received.append)

			try:
				with tracker.track_writes() as writes:
					if observed:
						result = await probe.__invoke__('describe', resource, name=name, person=person)
						data   = result.to_data()
					else:
						with tracker.track_reads(resource):
							result = await probe.__invoke__('describe', name=name, person=person)
							data   = result.to_data()

				queue.flush()
				overlap = resource.observed_ids & writes.observed_ids

				print('Controller observation audit:', 'body' if observed else 'wrapper',
					'typed' if name is typed_name else 'native',
					'overlap:', len(overlap), 'notifications:', len(received))

				assert data == {'name': 'main', 'person': 'Ada'}
				assert person.id in resource.observed_ids

				if observed:
					assert result.id not in resource.observed_ids
					assert not overlap
					assert not received

					for _ in range(3):
						assert (await probe.__invoke__('describe', resource, name=name, person=person)).to_data() == data
						queue.flush()
						assert not received

					print('Repeated controller reads produced no notifications')

					person.name = 'Grace'
					queue.flush()
					assert any(change.get(person.id) == a.DataManager.CHANGED for change in received)
					person.name = 'Ada'
					queue.flush()

					if name is typed_name:
						assert typed_name.id in resource.observed_ids
				else:
					assert result.id in overlap
					assert received
			finally:
				resource.unsubscribe()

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
			'identify', 'number', 'describe', 'describe_file', 'command', 'defaulted', 'nested', 'invalid_output', 'binary'
		}

		with a.services.Tracker.track_writes() as changes:
			assert asyncio.run(probe.__invoke__('identify', person=person, age=age)) is person

		assert not changes.observed_ids
		assert asyncio.run(probe.__invoke__('identify', person={'name': 'Ada'}, age='42')).to_data() == {'name': 'Ada'}
		assert asyncio.run(probe.__invoke__('number')).to_data() == 42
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

	# Run the old and new read boundaries in the same native async task.
	# ----------------------------------------------------------------------
	@classmethod
	def test_observed_invocation(cls):
		asyncio.run(cls._compare_observed_invocation())

	# Distinguish new argument instances from existing entities linked by casts.
	# ----------------------------------------------------------------------
	@classmethod
	def test_observed_argument_identity(cls):
		probe       = o.tests.ControllerProbe
		person_type = probe.__get_method_signature__('identify')['inputs']['person']['type']
		person      = person_type(name='Ada')
		resource    = a.Resource()

		with o.services.Id.track_creations() as created:
			container = o.Dict({'person': person})
			assert container['person'] is person

		assert container.id in created
		assert person.id not in created
		assert person_type.id not in created

		result = asyncio.run(probe.__invoke__('identify', resource, person={'name': 'Ada'}, age=42))

		assert result.to_data() == {'name': 'Ada'}
		assert result.id not in resource.observed_ids

	# Observe the original file descriptor scenario without input or output noise.
	# ----------------------------------------------------------------------
	@classmethod
	def test_observed_file(cls):
		probe    = o.tests.ControllerProbe
		resource = a.Resource()
		received = Queue()
		queue    = o.services.ObjectChangeQueue._queue

		with tempfile.TemporaryDirectory() as directory:
			path = os.path.join(directory, 'component.js')

			with open(path, 'w') as file:
				file.write('initial')

			result = asyncio.run(probe.__invoke__('describe_file', resource, path=path))
			queue.flush()

			assert result.to_data() == {'source': 'initial'}
			assert resource.observed_ids == {os.path.realpath(path)}

			resource.subscribe(received.put)

			try:
				assert received.get(timeout=5) == {os.path.realpath(path): a.DataManager.ADDED}

				for _ in range(3):
					result = asyncio.run(probe.__invoke__('describe_file', resource, path=path))
					queue.flush()

					assert result.to_data() == {'source': 'initial'}
					assert resource.observed_ids == {os.path.realpath(path)}

				try:
					received.get(timeout=0.5)
				except Empty:
					print('Controller file audit: no self-invalidation')
				else:
					assert False, 'Repeated reads generated a notification'

				sleep(0.5)

				with open(path, 'w') as file:
					file.write('changed')

				assert received.get(timeout=5) == {os.path.realpath(path): a.DataManager.CHANGED}
				assert asyncio.run(probe.__invoke__('describe_file', resource, path=path)).to_data() == {'source': 'changed'}
				print('Controller file audit: external change delivered')
			finally:
				resource.unsubscribe()

	# Retain the dependencies and identity of an existing returned O entity.
	# ----------------------------------------------------------------------
	@classmethod
	def test_observed_result(cls):
		probe       = o.tests.ControllerProbe
		person_type = probe.__get_method_signature__('identify')['inputs']['person']['type']
		person      = person_type(name='Ada')
		resource    = a.Resource()
		received    = []
		queue       = o.services.ObjectChangeQueue._queue

		queue.flush()

		result = asyncio.run(probe.__invoke__('identify', resource, person=person, age=42))
		assert result is person
		assert person.id in resource.observed_ids

		queue.flush()
		resource.subscribe(received.append)

		try:
			person.name = 'Grace'
			queue.flush()

			print('Controller result audit:', 'observed:', resource.observed_ids, 'notifications:', received)
			assert any(change.get(person.id) == a.DataManager.CHANGED for change in received), received
			assert all(set(change) <= resource.observed_ids for change in received)
			assert result.to_data() == {'name': 'Grace'}
		finally:
			resource.unsubscribe()

	# Distinguish external arguments from the operation's internal execution.
	# ----------------------------------------------------------------------
	@classmethod
	def test_invocation_errors(cls):
		probe = o.tests.ControllerProbe

		for arguments in ({}, {'value': 'invalid'}, {'value': None}, {'extra': 1}):
			try:
				asyncio.run(probe.__invoke__('identify' if not arguments else 'defaulted', **arguments))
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

		assert not changes.observed_ids
		assert set(schema) == {'description', 'inputs', 'output'}
		assert schema['inputs']['required'] == ['person', 'age']
		assert 'jsonschema' not in probe.__get_method_signature__('identify')['output']
		assert empty['output'] == {'type': 'null'}
		assert 'required' not in defaulted['inputs']

		o.JsonSchema.validate(defaulted['inputs'], {})
		o.JsonSchema.validate(defaulted['inputs'], {'other': None})
		o.JsonSchema.validate(schema['inputs'], {'person': {'name': 'Ada'}, 'age': 42})

		try:
			probe.__get_method_schema__('binary')
		except TypeError:
			assert True
		else:
			assert False, 'Non-JSON data unexpectedly has a generic JSON schema'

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
