# ==============================================================================
# STRICT
# ==============================================================================
# PURPOSE:
# Execute typed methods using the existing ontology conversion contract.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: O type declarations and conversion at both checked boundaries.
# Delegates: Binding and execution to Core; value casting to Entity.
# ==============================================================================

from almasi import a, o


class Strict(a.base.Strict):

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Convert both arguments and results using the same ontology cast.
	# ----------------------------------------------------------------------
	@classmethod
	def __cast_in__(cls, annotation, value):
		if annotation is type(None):
			result = super().__cast_in__(annotation, value)
		elif value is not o.Undefined and (value is not None or issubclass(annotation, o.Null)):
			try:
				result = o.services.Entity.cast(annotation, value)
			except AttributeError as error:
				raise TypeError(str(error)) from error
		else:
			raise TypeError(f'Expected {annotation!r}, got {value!r}')

		return result

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Restrict declarations to concrete ontology types without requiring JSON.
	# ----------------------------------------------------------------------
	@classmethod
	def _prepare_signature(cls, signature):
		signature = super()._prepare_signature(signature)

		for field in signature['inputs'].values():
			cls._require_type(field['type'])

		output = signature['output']['type']

		if output is not type(None):
			cls._require_type(output)

		return signature

	# Reject ambiguous or non-ontology declarations before method publication.
	# ----------------------------------------------------------------------
	@staticmethod
	def _require_type(annotation):
		if not (isinstance(annotation, type) and issubclass(annotation, o.T) and annotation is not o.T):
			raise TypeError(f'Expected a concrete O type, got {annotation!r}')
