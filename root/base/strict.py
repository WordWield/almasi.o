# ==============================================================================
# STRICT
# ==============================================================================
# PURPOSE:
# Extend checked Python methods with a fixed JSON contract for O values.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Checked method contracts and external value preparation.
# Delegates: Method checks to Core, data validation and conversion to O.
# ==============================================================================

from jsonschema import Draft202012Validator

from almasi import a, o


class Strict(a.base.Strict):

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Delegate native data validation to the declared O type.
	# ----------------------------------------------------------------------
	@staticmethod
	def __validate__(field, value):
		data_type = o.Null if field['type'] is type(None) else field['type']

		return data_type.validate(value)

	# Validate input data without reconstructing an already compatible O entity.
	# ----------------------------------------------------------------------
	def __to_o__(self, field, value):
		data_type = field['type']
		self.__validate__(field, value.to_data() if isinstance(value, o.T) else value)
		result = o.services.Entity.cast(data_type, value)

		return self._check_type(result, data_type)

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
