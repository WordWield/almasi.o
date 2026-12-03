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

	# Exercise the same cast for native binary input and output.
	# ----------------------------------------------------------------------
	def binary(self, value: o.Bytes) -> o.Bytes:
		return value

	# Preserve defaults without making a second validation contract.
	# ----------------------------------------------------------------------
	def defaulted(
		self,
		value: o.Int = 7  # Optional but non-nullable value.
	) -> o.Int:
		return value

	# Allow None only through the declared nullable default.
	# ----------------------------------------------------------------------
	def nullable(
		self,
		value: o.Int = None  # Optional nullable value.
	) -> o.Int:
		return 0 if value is None else value

	# Let an ordinary Strict caller observe a nested input failure.
	# ----------------------------------------------------------------------
	def nested(self) -> o.Int:
		return self.defaulted('invalid')
