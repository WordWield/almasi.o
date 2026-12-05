# ==============================================================================
# BYTES
# ==============================================================================
# PURPOSE:
# Store arbitrary binary data as a native persistent atomic O value.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: The bytes annotation and representation of its atomic value.
# Delegates: Construction, identity and reload to Atom and T.
# ==============================================================================

from almasi import o


class Bytes(o.Atom):

	__annotation__ = bytes  # Native binary data, without a fixed size or encoding.

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Store the binary value in the same atomic slot as other atoms.
	# ----------------------------------------------------------------------
	def __cast_in__(self, value):
		object.__setattr__(self, '__value__', value)
		self.__zone__.set('__value__', value)

	# Return the original binary data without text conversion.
	# ----------------------------------------------------------------------
	def __cast_out__(self):
		return self.__value__
