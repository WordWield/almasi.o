# ==============================================================================
# CONTROLLER
# ==============================================================================
# PURPOSE:
# Expose and execute typed operations independently of their transport.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Operation selection, external signatures and invocation.
# Delegates: Type validation and individual value conversion to Strict.
# ==============================================================================

from inspect import getdoc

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

	# Discover the public application operations available to external callers.
	# ----------------------------------------------------------------------
	def __list_operations__(self):
		operations = {}

		for method in self.__list_methods__():
			method_name = method.__name__
			owner       = next(base for base in type(self).__mro__ if method_name in vars(base))

			if issubclass(owner, Controller) and owner is not Controller:
				operations[method_name] = method

		return operations

	# Describe the exposed API without transport-specific envelopes.
	# ----------------------------------------------------------------------
	def __get_api__(self):
		return {
			name: {'name': name, **self.__get_method_schema__(name)}
			for name in self.__list_operations__()
		}

	# Invoke an exposed operation with validated external arguments.
	# ----------------------------------------------------------------------
	async def __invoke__(
		self,
		method_name: str,  # Name of the exposed operation.
		arguments  : dict  # External values by declared parameter name.
	):
		operations = self.__list_operations__()

		if method_name in operations:
			result = await operations[method_name](**self.__arguments_to_o__(method_name, arguments))
		else:
			controller_name = a.String.camel_to_snake(type(self).__name__)
			raise AttributeError(f'Unknown controller method: {controller_name}.{method_name}')

		return result

	# Describe a method's named inputs and direct result independently of transport.
	# ----------------------------------------------------------------------
	def __get_method_schema__(
		self,
		method_name: str  # Name of the declared checked method.
	) -> dict:
		signature = self.__get_method_signature__(method_name)

		return {
			'description' : getdoc(getattr(self, method_name)) or '',
			'inputs'      : o.JsonSchema.from_fields({
				name: field['type']
				for name, field in signature['inputs'].items()
			}),
			'output'      : signature['output']['jsonschema']
		}

	# Convert external arguments to the declared O types of a method.
	# ----------------------------------------------------------------------
	def __arguments_to_o__(
		self,
		method_name: str,  # Name of the declared method.
		arguments  : dict  # Argument values by parameter name.
	) -> dict:
		inputs = self.__get_method_signature__(method_name)['inputs']

		if inputs.keys() == arguments.keys():
			result = {
				name: self.__to_o__(field, arguments[name])
				for name, field in inputs.items()
			}
		else:
			raise TypeError('Unexpected or missing arguments')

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
			signature = cls.__get_method_signature__(name)

			has_required_named_inputs = all(
				'default' not in field and field.get('kind') in (None, 'keyword_only')
				for field in signature['inputs'].values()
			)
			is_instance_method = not isinstance(signature['declaration'], (classmethod, staticmethod))

			result = signature['is_async'] and is_instance_method and has_required_named_inputs

		return result
