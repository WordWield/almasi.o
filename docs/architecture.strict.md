# O Strict

`o.base.Strict` extends Core's checked execution for concrete O types. It does
not own a schema, wire format or alternative value conversion contract.

```python
from almasi import o

class Report(o.base.Strict):

	def count(self, value: o.Int = 1) -> o.Int:
		return value

report = Report()
assert report.count('42').to_data() == 42
value = o.Int(42)
assert report.count(value) is value
```

Start the ontology before constructing or casting O values. Every public method
must declare all inputs and its result. Inputs and non-None results use
concrete O classes; native Python declarations, ambiguous unions and the
generic root o.T are not accepted. Use None as the return declaration of a
no-result operation.

Core binds arguments, applies defaults and invokes the same class hook
`__cast_in__(cls, annotation, value)` for each input and the result. O delegates
conversion to `o.services.Entity.cast(annotation, value)`. Compatible O values
retain identity, other values follow the same casting rules as fields and
collections. Native results become O entities; None results remain None.

Input defaults follow the field law: missing/Undefined is required, a None
default permits an omitted or explicit None, and another default permits
omission but not explicit None (a declared o.Null represents null itself).
No schema validation is performed. Invalid native data can fail during O
construction, and allocations follow the existing persistence lifecycle,
not a new temporary-object or transaction model.

Binding and casting failures are classified by Core as
`a.exceptions.StrictInputError` or `a.exceptions.StrictOutputError`.
An unknown field raised by the O constructor is a conversion failure.
Errors from the method body, including nested Strict errors, propagate on
ordinary calls.

`o.Bytes` is a normal atomic type for arbitrary native bytes:
```python
value = o.Bytes(b'hello')
assert value.to_data() == b'hello'
```
It is supported by O fields, collections, native embodiment and Strict.
It has no fixed size or implicit encoding, and does not require a JSON schema.

The external invocation boundary is owned by Controller. See
[architecture.public_api.md](architecture.public_api.md).
