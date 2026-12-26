# ==============================================================================
# CONTROLLER
# ==============================================================================
# PURPOSE:
# Publish typed operations and own the boundary of external invocation.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: External operation membership, invocation and failure classification.
# Delegates: Discovery to Reflection, casting to Strict and schemas to JsonSchema.
# ==============================================================================

from contextlib import nullcontext
from functools  import wraps
from inspect    import getdoc, signature as inspect_signature

from almasi import a, o


class Controller(a.ReloadableSingleton, o.base.Strict):

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Reject invalid operation declarations before preparing their checked contracts.
	# ----------------------------------------------------------------------
	def __init_subclass__(
		cls,
		**kwargs  # Class creation options.
	):
		invalid = [
			name
			for name in vars(cls)
			if cls.__is_public_method__(name)
			and not cls.__is_valid_method__(name)
		]

		if not invalid:
			super().__init_subclass__(**kwargs)
		else:
			raise TypeError('Invalid controller declaration: ' + ', '.join(invalid))

	# Restrict native reflection to externally declared controller operations.
	# ----------------------------------------------------------------------
	def __get_method__(
		self,
		name,          # Name of the operation to resolve.
		**attributes   # Required declaration metadata.
	):
		method = super().__get_method__(name, **attributes)

		if method is not None and not self.__is_valid_method__(name):
			method = None

		return method

	# Describe the exposed API without transport-specific envelopes.
	# ----------------------------------------------------------------------
	def __get_api__(self):
		return {
			method.__name__: {'name': method.__name__, **self.__get_method_schema__(method.__name__)}
			for method in self.__list_methods__()
		}

	# Invoke an exposed operation through its existing checked execution.
	# ----------------------------------------------------------------------
	async def __invoke__(
		self,
		method_name : str,                      # Name of the exposed operation.
		resource    : a.Resource | None = None,  # Optional observation of operation reads.
		/,
		**arguments                              # External values by declared parameter name.
	):
		method = self.__get_method__(method_name)

		if method is not None:
			operation = method.__wrapped__
			signature = self.__get_method_signature__(method_name)
			arguments = {name: value for name, value in arguments.items() if name in signature['inputs']}
			bound     = self._cast_arguments(inspect_signature(operation).bind, signature, (self,), arguments)

			argument_ids = {
				value.id for value in bound.arguments.values()
				if isinstance(value, o.T)
			} if resource is not None else None

			try:
				with a.services.Tracker.track_reads() if resource is not None else nullcontext() as dependencies:
					output = await operation(*bound.args, **bound.kwargs)

				if resource is not None:
					resource.update_ids(dependencies.observed_ids - argument_ids)
			except a.exceptions.StrictInputError as error:
				raise RuntimeError(str(error)) from error

			result = self._cast_output(signature, output)
		else:
			controller_name = a.String.camel_to_snake(type(self).__name__)
			raise AttributeError(f'Unknown controller method: {controller_name}.{method_name}')

		return result

	# Describe a method only when its external representation is requested.
	# ----------------------------------------------------------------------
	def __get_method_schema__(
		self,
		method_name: str  # Name of the declared checked method.
	) -> dict:
		method = self.__get_method__(method_name)

		if method is not None:
			signature = self.__get_method_signature__(method_name)
			inputs    = self._get_input_schema(signature['inputs'])
			data_type = signature['output']['type']
			output    = {'type': 'null'} if data_type is type(None) else o.JsonSchema(data_type)

			result = {
				'description' : getdoc(method) or '',
				'inputs'      : inputs,
				'output'      : output,
			}
		else:
			raise AttributeError(f'Unknown controller method: {method_name}')

		return result

	# Determine whether a named method satisfies the external operation contract.
	# ----------------------------------------------------------------------
	@classmethod
	def __is_valid_method__(
		cls,
		name: str  # Name of the candidate operation.
	) -> bool:
		result = False

		if cls.__is_public_method__(name):
			owner = next(base for base in cls.__mro__ if name in vars(base))

			if owner is not Controller and issubclass(owner, Controller):
				signature = cls.__get_method_signature__(name)

				has_named_inputs = all(
					field.get('kind') in (None, 'keyword_only')
					for field in signature['inputs'].values()
				)
				is_instance_method = signature['declaration'] == 'instancemethod'

				result = signature['is_async'] and is_instance_method and has_named_inputs

		return result

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Prevent direct operation calls while retaining their reflection metadata.
	# ----------------------------------------------------------------------
	@classmethod
	def _decorate_method(cls, method, signature):
		@wraps(method)
		async def exposed(*args, **kwargs):
			raise RuntimeError('Controller operations must be invoked through __invoke__')

		exposed.__signature__ = signature

		return exposed

	# Project named inputs and their existing default semantics without O writes.
	# ----------------------------------------------------------------------
	@staticmethod
	def _get_input_schema(fields):
		types = {
			name: field['type'] | None if field.get('default', o.Undefined) is None else field['type']
			for name, field in fields.items()
		}
		schema   = o.JsonSchema.from_fields(types)
		required = [name for name, field in fields.items() if field.get('default', o.Undefined) is o.Undefined]

		if required:
			schema['required'] = required
		else:
			schema.pop('required', None)

		return schema
