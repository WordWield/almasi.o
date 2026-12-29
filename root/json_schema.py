# ==============================================================================
# JSON SCHEMA
# ==============================================================================
# PURPOSE:
# Export O type declarations as JSON Schema for data validation.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Schema projection and validation of data against O schemas.
# Delegates: Type and field metadata to O.
# ==============================================================================

import json

from almasi import o
UNDEFINED = o.Undefined


class JsonSchema(o.Module):

	ATOMIC_TYPES = {
		str        : 'string',
		bytes      : 'string',
		int        : 'integer',
		float      : 'number',
		bool       : 'boolean',
		type(None) : 'null',
	}

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Build schema on call
	# ----------------------------------------------------------------------
	def __new__(cls, t_cls):
		return cls.build(t_cls)

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Build root schema
	# ----------------------------------------------------------------------
	@classmethod
	def _get_root_schema(cls, t_cls, defs, stack):
		annotation = getattr(t_cls, '__annotation__', UNDEFINED)
		schema     = None

		if annotation is UNDEFINED:
			schema = cls._get_object_schema(t_cls, defs, stack)
		else:
			schema = cls._get_annotation_schema(annotation, defs, stack)

		return schema

	# Build nested class schema
	# ----------------------------------------------------------------------
	@classmethod
	def _get_class_schema(cls, t_cls, defs, stack):
		annotation = getattr(t_cls, '__annotation__', UNDEFINED)

		if annotation is UNDEFINED:
			name = cls._get_def_name(t_cls)

			if name not in stack and name not in defs:
				defs[name] = cls._get_object_schema(t_cls, defs, stack + (name,))

			schema = { '$ref' : f'#/$defs/{name}' }
		else:
			schema = cls._get_annotation_schema(annotation, defs, stack)

		return schema

	# Build schema from annotation
	# ----------------------------------------------------------------------
	@classmethod
	def _get_annotation_schema(cls, annotation, defs, stack):
		if not isinstance(annotation, o.Annotation):
			annotation = o.Annotation(annotation)

		if annotation.is_union:
			schema = {
				'anyOf' : [
					cls._get_annotation_schema(option, defs, stack)
					for option in sorted(annotation.options, key=str)
				]
			}
		elif annotation.is_none:
			schema = { 'type' : 'null' }
		elif isinstance(annotation.annotation, type) and issubclass(annotation.annotation, o.T):
			schema = cls._get_class_schema(annotation.annotation, defs, stack)
		elif annotation.is_list:
			items = {}

			if annotation.value is not None:
				items = cls._get_annotation_schema(annotation.value, defs, stack)

			schema = {
				'type'  : 'array',
				'items' : items,
			}
		elif annotation.is_dict:
			key = annotation.key.annotation if annotation.key is not None else str

			if key is str:
				value = {}

				if annotation.value is not None:
					value = cls._get_annotation_schema(annotation.value, defs, stack)

				schema = {
					'type'                 : 'object',
					'additionalProperties' : value,
				}
			else:
				raise TypeError(f'JSON schema requires string dict keys, got `{annotation}`')
		else:
			json_type = cls.ATOMIC_TYPES.get(annotation.origin, UNDEFINED)

			if json_type is not UNDEFINED:
				schema = { 'type' : json_type }

				if annotation.origin is bytes:
					schema['format'] = 'binary'
			else:
				raise TypeError(f'Unsupported JSON schema annotation: `{annotation}`')

		return schema

	# Build object schema
	# ----------------------------------------------------------------------
	@classmethod
	def _get_object_schema(cls, t_cls, defs, stack):
		properties = {}
		required   = []

		with o.services.Memory.read():
			for name, field in cls._get_fields(t_cls).items():
				field_schema, is_required = cls._get_field_schema(field, defs, stack)
				properties[name]          = field_schema

				if is_required:
					required.append(name)

		return cls._build_object(properties, required)

	# Assemble a closed object schema from its properties and required names.
	# ----------------------------------------------------------------------
	@staticmethod
	def _build_object(properties, required):
		schema = {
			'type'                 : 'object',
			'properties'           : properties,
			'additionalProperties' : False
		}

		if required:
			schema['required'] = required

		return schema

	# Build field schema and requiredness together
	# ----------------------------------------------------------------------
	@classmethod
	def _get_field_schema(cls, field, defs, stack):
		field_cls  = field.type
		field_type = getattr(field_cls, '__annotation__', UNDEFINED)

		if field_type is UNDEFINED:
			schema   = cls._get_class_schema(field_cls, defs, stack)
			nullable = False
		else:
			if isinstance(field_type, o.Annotation):
				annotation = field_type
			else:
				annotation = o.Annotation(field_type)

			schema   = cls._get_annotation_schema(annotation, defs, stack)
			nullable = annotation.is_optional

		default  = getattr(field, 'default', UNDEFINED)
		nullable = nullable or default is None

		if nullable:
			schema = cls._make_nullable(schema)

		required = default is UNDEFINED and not nullable

		return schema, required

	# Merge inherited field view
	# ----------------------------------------------------------------------
	@classmethod
	def _get_fields(cls, t_cls):
		fields = {}

		for base in reversed(t_cls.__mro__):
			namespace = base.__dict__.get('_')

			if namespace is not None:
				fields.update(namespace.items())

		return fields

	# Get stable definition name
	# ----------------------------------------------------------------------
	@classmethod
	def _get_def_name(cls, t_cls):
		return t_cls.__proto__

	# Add null branch
	# ----------------------------------------------------------------------
	@classmethod
	def _make_nullable(cls, schema):
		schema      = dict(schema)
		schema_type = schema.get('type', UNDEFINED)

		if schema_type is not UNDEFINED:
			if isinstance(schema_type, str):
				if schema_type != 'null':
					schema['type'] = [schema_type, 'null']
			else:
				if 'null' not in schema_type:
					schema['type'] = [*schema_type, 'null']
		else:
			# A reference is a constraint, not an alternative to its siblings.
			# --------------------------------------------------------------
			any_of   = list(schema['anyOf']) if set(schema) == {'anyOf'} else [schema]
			has_null = any(item.get('type') == 'null' for item in any_of)

			if not has_null:
				any_of.append({'type': 'null'})

			schema = {'anyOf': any_of}

		return schema

	# Match data against the schema vocabulary used by O.
	# ----------------------------------------------------------------------
	@classmethod
	def _matches(cls, schema, value, defs):
		if isinstance(schema, bool):
			result = schema
		else:
			kind = schema.get('type')

			result = (
				('$ref' not in schema or cls._matches(
					defs[schema['$ref'].removeprefix('#/$defs/')],
					value,
					defs
				))
				and ('anyOf' not in schema or any(
					cls._matches(option, value, defs)
					for option in schema['anyOf']
				))
				and ('not' not in schema or not cls._matches(schema['not'], value, defs))
				and (kind is None or cls._matches_type(kind, value))
			)

			if result and isinstance(value, dict):
				properties = schema.get('properties', {})
				additional = schema.get('additionalProperties', True)

				result = (
					all(name in value for name in schema.get('required', []))
					and all(
						isinstance(name, str)
						and cls._matches(properties.get(name, additional), item, defs)
						for name, item in value.items()
					)
				)
			elif result and isinstance(value, list):
				result = all(cls._matches(schema.get('items', True), item, defs) for item in value)
			elif result and isinstance(value, str):
				result = len(value) >= schema.get('minLength', 0)

		return result

	# Distinguish JSON data kinds without coercing Python values.
	# ----------------------------------------------------------------------
	@classmethod
	def _matches_type(cls, kind, value):
		if isinstance(kind, list):
			result = any(cls._matches_type(option, value) for option in kind)
		elif kind == 'object':
			result = isinstance(value, dict)
		elif kind == 'array':
			result = isinstance(value, list)
		elif kind == 'integer':
			result = type(value) is int or (type(value) is float and value.is_integer())
		elif kind == 'number':
			result = type(value) in (int, float)
		elif kind == 'string':
			result = isinstance(value, str)
		elif kind == 'boolean':
			result = type(value) is bool
		elif kind == 'null':
			result = value is None
		else:
			raise TypeError(f'Unsupported JSON type: {kind}')

		return result

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Build class schema
	# ----------------------------------------------------------------------
	@classmethod
	def build(cls, t_cls):
		if t_cls is not o.T:
			defs   = {}
			schema = cls._get_root_schema(t_cls, defs, ())

			if defs:
				schema = {**schema, '$defs' : defs}
		else:
			raise TypeError('`o.T` has no single JSON schema')

		return schema

	# Describe a fixed set of named O types without creating an ontology class.
	# ----------------------------------------------------------------------
	@classmethod
	def from_fields(
		cls,
		fields: dict  # Required field names and their concrete O types.
	) -> dict:
		defs       = {}
		properties = {
			name: cls._get_annotation_schema(data_type, defs, ())
			for name, data_type in fields.items()
		}

		schema = cls._build_object(properties, list(fields))

		if defs:
			schema['$defs'] = defs

		return schema

	# Validate native data without conversion or ontology writes.
	# ----------------------------------------------------------------------
	@classmethod
	def validate(
		cls,
		schema: dict,  # O schema describing accepted data.
		value          # Native data to validate.
	):
		json.dumps(value, allow_nan=False)

		if cls._matches(schema, value, schema.get('$defs', {})):
			result = value
		else:
			raise TypeError('Value does not match schema')

		return result
