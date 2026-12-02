# ==============================================================================
# STRICT PROBE
# ==============================================================================
# PURPOSE:
# Supply real checked declarations for native and O results.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Test declarations and the selected result.
# Delegates: Validation to O Strict.
# ==============================================================================

from almasi import o

Numbers = o.T.extend('StrictProbeNumbers', list[int])
Person  = o.T.extend('StrictProbePerson', name=str)


class StrictProbe(o.base.Strict):

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Return a selected integer result through an ordinary checked call.
	# ----------------------------------------------------------------------
	def number(
		self
	) -> o.Int:
		return self._result

	# Exercise async output validation with a concrete string declaration.
	# ----------------------------------------------------------------------
	async def text(
		self
	) -> o.Str:
		return self._result

	# Validate native lists using the concrete collection schema.
	# ----------------------------------------------------------------------
	def numbers(
		self
	) -> Numbers:
		return self._result

	# Validate a native mapping using a concrete object schema.
	# ----------------------------------------------------------------------
	def person(
		self
	) -> Person:
		return self._result

	# Preserve the no-result contract.
	# ----------------------------------------------------------------------
	def command(
		self
	) -> None:
		return self._result

	# Supply a declaration with several named inputs for external invocation.
	# ----------------------------------------------------------------------
	def identify(
		self,
		person: Person,  # Person whose name is returned.
		age   : o.Int    # Age included in the input contract.
	) -> Person:
		return person
