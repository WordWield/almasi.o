# ==============================================================================
# STRICT
# ==============================================================================
# PURPOSE:
# Extend checked Python methods with a fixed JSON contract for O values.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Schema preparation and validation of external values.
# Delegates: Method contracts to Core, schemas and conversion to O.
# ==============================================================================

import json
from inspect import getdoc

from jsonschema  import Draft202012Validator, ValidationError
from referencing import Registry

from almasi import a, o


class Strict(a.base.Strict):

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Validate JSON against the schema prepared for the declared value.
	# ----------------------------------------------------------------------
	@staticmethod
	def __validate__(field, value):
		json.dumps(value, allow_nan=False)
		Draft202012Validator(field['jsonschema'], registry=Registry()).validate(value)

		return value

	# Validate input data without reconstructing an already compatible O entity.
	# ----------------------------------------------------------------------
	def __to_o__(self, field, value):
		data_type = field['type']
		self.__validate__(field, value.to_data() if isinstance(value, o.T) else value)
		result = o.services.Entity.cast(data_type, value)

		return self._check_type(result, data_type)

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
			raise ValidationError('Unexpected or missing arguments')

		return result

	# Check ordinary calls without constructing temporary O results.
	# ----------------------------------------------------------------------
	@classmethod
	def __validate_output__(cls, signature, output):
		field = signature['output']

		if isinstance(output, o.T):
			cls._check_type(output, field['type'])
		else:
			cls.__validate__(field, output)

	# Serialize O values or validate native data directly against the schema.
	# ----------------------------------------------------------------------
	def __from_o__(self, field, value):
		if isinstance(value, o.T):
			value = self._check_type(value, field['type'])
			data  = value.to_data()
		else:
			data = value

		return self.__validate__(field, data)

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Prepare the JSON contract before publishing the checked method.
	# ----------------------------------------------------------------------
	@classmethod
	def _decorate_method(cls, method, signature):
		for field in signature['inputs'].values():
			cls._prepare_schema(field)

		output = signature['output']

		if output['type'] is type(None):
			output['jsonschema'] = {'type': 'null'}
		else:
			cls._prepare_schema(output)

		return super()._decorate_method(method, signature)

	# Derive and check the schema of a concrete O type once.
	# ----------------------------------------------------------------------
	@staticmethod
	def _prepare_schema(field):
		data_type    = field['type']
		is_data_type = isinstance(data_type, type) and issubclass(data_type, o.T) and data_type is not o.T

		if is_data_type:
			schema = data_type.to_json_schema()
			Draft202012Validator.check_schema(schema)
			field['jsonschema'] = schema
		else:
			raise TypeError(f'Expected a concrete O type, got {data_type!r}')
