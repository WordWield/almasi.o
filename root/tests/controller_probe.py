# ==============================================================================
# CONTROLLER PROBE
# ==============================================================================
# PURPOSE:
# Supply typed external operations for native controller tests.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Test operation declarations.
# Delegates: Invocation and validation to Controller.
# ==============================================================================

from almasi import o

Person = o.T.extend('ControllerProbePerson', name=str)


class ControllerProbe(o.base.Controller):

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Provide a non-exposed operation for access boundary tests.
	# ----------------------------------------------------------------------
	async def _hidden(self):
		return 1

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Return a compatible entity without reconstructing it.
	# ----------------------------------------------------------------------
	async def identify(
		self,
		person: Person,  # Person to return.
		age   : o.Int    # Required age in the external contract.
	) -> Person:
		return person

	# Return a native result without allocating an O entity.
	# ----------------------------------------------------------------------
	async def number(self) -> o.Int:
		return 42

	# Supply a no-result operation.
	# ----------------------------------------------------------------------
	async def command(self) -> None:
		return None
