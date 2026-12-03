```python
# ======================================================================
#   o.F — field declaration
#
#	Defaults can be:
#	------------------------------------------
#	- Undefined = required / NOT NULL
#	- None      = optional / NULL
#	- Value     = optional / NOT NULL
#	------------------------------------------
#  if default -> optional
#
#
#  default       optional   nullable     required
#  -----------------------------------------------
#  undefined     ❌          ❌           ✅
#  None          ✅          ✅           ❌
#  Value ≠ None  ✅          ❌           ❌
#
#
#  required  = (default is undefined)
#  optional  = (default is not undefined)
#  nullable  = (default is None)
#
# ======================================================================
```
