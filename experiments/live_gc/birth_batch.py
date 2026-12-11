# ==============================================================================
# BIRTH BATCH EXPERIMENT
# ==============================================================================
# PURPOSE:
# Compare first cache registration within the existing birth write boundary.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Experimental transaction grouping at the native constructor boundary.
# Delegates: Construction to TMeta and nested transactions to Memory.
# ==============================================================================

from unittest.mock import patch

from almasi import o


class BirthBatch:

	_original = None  # Original metaclass constructor for the isolated run.
	_patch    = None  # Scoped constructor instrumentation.

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Group construction and first registration without changing cached casts.
	# ----------------------------------------------------------------------
	def __enter__(self):
		meta                 = type(o.T)
		BirthBatch._original = meta.__call__
		self._patch          = patch.object(meta, '__call__', self._call)
		self._patch.__enter__()

		return self

	# Restore the native constructor after the isolated experiment.
	# ----------------------------------------------------------------------
	def __exit__(self, exc_type, exc, tb):
		return self._patch.__exit__(exc_type, exc, tb)

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Preserve identity reuse without a new transaction; group actual births.
	# ----------------------------------------------------------------------
	@staticmethod
	def _call(cls, __value__=o.Undefined, **kwargs):
		if isinstance(__value__, o.T) and (cls is o.T or isinstance(__value__, cls)):
			result = BirthBatch._original(cls, __value__, **kwargs)
		else:
			with o.services.Memory.write():
				result = BirthBatch._original(cls, __value__, **kwargs)

		return result
