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

from almasi import a, o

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

	# Convert a native result into its declared O type.
	# ----------------------------------------------------------------------
	async def number(self) -> o.Int:
		return 42

	# Return a native description from a request argument and existing state.
	# ----------------------------------------------------------------------
	async def describe(
		self,
		name   : o.Str,  # Requested name.
		person : Person  # Existing observed person.
	) -> o.Dict:
		return {'name': name.to_data(), 'person': person.name}

	# Return a native file description while observing its physical source.
	# ----------------------------------------------------------------------
	async def describe_file(
		self,
		path: o.Str  # Physical source path.
	) -> o.Dict:
		path = path.to_data()
		file = a.File(o, path, 'tests.controller_source')

		return {'source': file.read()}

	# Supply a no-result operation.
	# ----------------------------------------------------------------------
	async def command(self) -> None:
		return None

	# Accept optional named inputs with the same semantics as Strict.
	# ----------------------------------------------------------------------
	async def defaulted(
		self,
		value : o.Int = 7,    # Optional non-nullable value.
		other : o.Int = None  # Optional nullable value.
	) -> o.Int:
		return value if other is None else other

	# Classify an internal Strict input failure as an execution failure.
	# ----------------------------------------------------------------------
	async def nested(self) -> o.Int:
		return o.tests.StrictProbe().defaulted('invalid')

	# Classify an invalid result separately from invalid external input.
	# ----------------------------------------------------------------------
	async def invalid_output(self) -> o.Int:
		return 'invalid'

	# Use a non-JSON type without requiring schema export on declaration.
	# ----------------------------------------------------------------------
	async def binary(
		self,
		value: o.Bytes  # Native or already embodied bytes.
	) -> o.Bytes:
		return value
