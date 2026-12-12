# ==============================================================================
# TYPE METACLASS
# ==============================================================================
# Define persistent ontology classes and resolve their runtime members.
# ==============================================================================

import hashlib
import re

import almasi

from almasi import o
UNDEFINED  = o.Undefined
ROOT_PROTO = 'o.T'


class TMeta(type(o.TReloadableModule)):

	# ======================================================================
	# METACLASS METHODS
	# ======================================================================

	# String representation
	# ----------------------------------------------------------------------
	def __repr__(cls):
		text = cls.__name__

		if '__proto__' in cls.__dict__:
			text = cls.__proto__

		return f'<class \'{text}\'>'

	# Create new type
	# ----------------------------------------------------------------------
	def __new__(mcls, name, bases, namespace, **kwargs):
		o.Timer.start('o.TMeta.__new__')

		is_runtime_defined   = namespace.get('__is_runtime_defined__', False)
		has_own_module       = False if is_runtime_defined else mcls.has_own_module(namespace)
		is_root_t            = name == 'T' and len(bases) == 1 and issubclass(bases[0], o.Module)
		is_runtime_class_def = not is_runtime_defined and not has_own_module

		# Prevent class definitions in runtime
		# - - - - - - - - - - - - - - - - - - - - - - - - -
		if is_runtime_class_def:
			raise TypeError(
				'Class definitions can only be loaded from o.Module. Use o.T.extend() instead.'
			)

		# Class naming convention
		# - - - - - - - - - - - - - - - - - - - - - - - - -
		if not name[0].isupper():
			raise NameError(f'Class name must start with uppercase letter: `{name}`')

		# Support annotation definition only for o.T base
		# - - - - - - - - - - - - - - - - - - - - - - - - -
		if len(bases) > 1:
			if bases[0] is o.T:
				orig_bases = namespace.get('__orig_bases__', bases)
				annotation = orig_bases[1]
				bases      = (mcls.__embody__(annotation),)
			else:
				raise TypeError('Only o.T can accept annotation as second base class')

		# Process fields
		# - - - - - - - - - - - - - - - - - - - - - - - - -
		fields, namespace = mcls.__define__(namespace)
		cls = super().__new__(mcls, name, bases, namespace)

		# Resolve proto
		# - - - - - - - - - - - - - - - - - - - - - - - - -
		proto = ROOT_PROTO if is_root_t else f'{cls.__parent__.__proto__}.{name}'
		zone  = o.services.Memory.zone(f'{proto}.')

		with o.services.Memory.read():
			version     = zone.get('__version__', 0)
			stored_hash = zone.get('__shape_hash__', UNDEFINED)

		cls.__module__         = 'o'
		cls.__has_own_module__ = has_own_module
		cls.__proto__          = proto
		cls.__version__        = version
		cls.id                 = o.services.Id.hash(proto)
		cls.__zone__           = zone
		cls._                  = o.Accessor(cls, ['_'])

		if has_own_module:
			cls.__route__ = cls.__dict__.get('__route__', UNDEFINED)
			cls.__mtime__ = cls.__dict__.get('__mtime__', UNDEFINED)
		else:
			cls.__route__ = UNDEFINED
			cls.__mtime__ = UNDEFINED

		# Write class facts
		# - - - - - - - - - - - - - - - - - - - - - - - - -

		mcls.__bind_annotation__(cls)

		if fields or stored_hash is UNDEFINED:
			annotation_for_hash = cls.__dict__.get('__annotation__', UNDEFINED)
			if annotation_for_hash is UNDEFINED:
				annotation_for_hash = None
			cls.__shape_hash__ = mcls.__get_shape_hash__(fields, annotation_for_hash)
		else:
			cls.__shape_hash__ = stored_hash

		written_fields = mcls.__write__(cls, fields)

		if fields:
			cls.__class__.__publish__(cls, written_fields)
		else:
			fields = mcls.__read__(cls)
			cls.__class__.__publish__(cls, fields)


		o.services.Cache.register(cls)

		o.Timer.stop('o.TMeta.__new__')
		return cls

	# Call type
	# ----------------------------------------------------------------------
	def __call__(cls, __value__=UNDEFINED, **kwargs):
		if isinstance(__value__, o.T) and (cls is o.T or isinstance(__value__, cls)):
			self = cls.__new__(cls, __value__, **kwargs)
		else:
			with o.services.Memory.write():
				self = cls.__new__(cls, __value__, **kwargs)

				if self is not __value__:
					if __value__ is UNDEFINED:
						self.__init__(**kwargs)
					else:
						self.__init__(__value__)

		return self

	# Iterate the canonical persisted instances of this type and its descendants.
	# ----------------------------------------------------------------------
	def __iter__(cls):
		entity = o.services.Entity

		if entity.exists(cls.id):
			pending = [entity.get(cls.id)]
			visited = {cls.id}

			while pending:
				node_type = pending.pop()
				yield from node_type.__instances__()

				for subclass in node_type.__subclasses__():
					if subclass.id not in visited and entity.exists(subclass.id):
						visited.add(subclass.id)
						pending.append(entity.get(subclass.id))
		else:
			raise LookupError(f'Selected type is missing: {cls.id}')

	# Load and return subclasses
	# ----------------------------------------------------------------------
	def __subclasses__(cls):
		result = type.__subclasses__(cls)

		if hasattr(cls, '__proto__'):
			names = set()

			for key in cls.__zone__.keys():
				name = key.split('.')[0]

				if o.TMeta.is_class_name(name):
					names.add(name)

			for name in names:
				getattr(cls, name)

			result = type.__subclasses__(cls)

		return result

	# Iterate persisted instances of this exact class
	# ----------------------------------------------------------------------
	def __instances__(cls):
		with o.services.Memory.write():
			ids = set()

			for key in cls.__zone__.keys():
				name = key.split('.')[0]

				if o.TMeta.is_instance_version(name):
					ids.add(o.services.Id.hash(f'{cls.__proto__}.{name}'))

			snapshot = o.services.Garbage.retain(ids)

		for identifier in snapshot:
			yield o.services.Entity.get(identifier)

	# Resolve nearest public parent
	# ----------------------------------------------------------------------
	@property
	def __parent__(cls):
		parent = None

		for base_cls in cls.__mro__[1:]:
			if '__proto__' in base_cls.__dict__:
				parent = base_cls
				break

		return parent

	# Compute stable shape hash from raw field declarations
	# ----------------------------------------------------------------------
	@classmethod
	def __get_shape_hash__(mcls, fields, annotation=None):
		parts = []

		if annotation is not None:
			parts.append(f'@={o.Annotation(annotation)}')

		for name in sorted(fields):
			field = fields[name]

			if not isinstance(field, o.F):
				field = o.F(field)

			type_key    = str(o.Annotation(field.type))
			default_key = '<undefined>' if field.default is UNDEFINED else repr(field.default)
			props_key   = ';'.join(
				f'{k}={v!r}' for k, v in sorted(field.props.items()) if v is not None
			)

			parts.append(f'{name}|{type_key}|{default_key}|{props_key}')

		canonical = '\n'.join(parts)

		return hashlib.sha256(canonical.encode()).hexdigest()

	# Set Python class definition from field declarations
	# ----------------------------------------------------------------------
	@classmethod
	def __define__(mcls, namespace):
		annotations = namespace.get('__annotations__', {})
		fields      = {}

		# Collect fields from annotation
		# - - - - - - - - - - - - - - - - - - - -
		if annotations:
			del namespace['__annotations__']
			for name, annotation in annotations.items():
				default      = namespace.get(name, UNDEFINED)
				fields[name] = o.F(annotation, default=default)

				if name in namespace:
					del namespace[name]

		# Collect fields from namespace
		# - - - - - - - - - - - - - - - - - - - -
		for name, field in list(namespace.items()):
			if not name.startswith('_'):

				# Add fields declared as o.F
				# - - - - - - - - - - - - - - - - - - - -
				if isinstance(field, o.F):
					fields[name] = field
					del namespace[name]

				# Add fields declared as 'key = int' in extend
				# - - - - - - - - - - - - - - - - - - - -
				elif o.Annotation.is_annotation(field):
					fields[name] = o.F(field)
					del namespace[name]

		return fields, namespace

	# ======================================================================
	# CLASS METHODS
	# ======================================================================

	# Create classes for nested annotation
	# ----------------------------------------------------------------------
	@classmethod
	def __embody__(mcls, annotation):
		if isinstance(annotation, type) and '__proto__' in annotation.__dict__:
			cls = annotation
		else:
			annotation = o.Annotation(annotation)
			cls        = o.services.Entity.get_by_annotation(annotation.annotation)

			if cls is UNDEFINED:
				base_cls     = o.services.Entity.get_by_annotation(annotation.origin)
				visible_args = []

				if not annotation.args:
					cls = base_cls
				else:
					for arg in annotation.args:
						arg_cls        = mcls.__embody__(arg)
						own_annotation = arg_cls.__dict__.get('__annotation__', UNDEFINED)
						visible_arg    = arg_cls

						if own_annotation is not UNDEFINED:
							visible_arg = own_annotation.annotation

						visible_args.append(visible_arg)

					namespace = {
						'__annotation__': annotation.origin[*visible_args],
						'__is_runtime_defined__': True,
					}

					cls = mcls.__new__(mcls, f'Generic_{hash(annotation)}', (base_cls,), namespace)

		return cls
	
	# Read fields from disk
	# ----------------------------------------------------------------------
	@classmethod
	def __read__(mcls, cls):
		fields = {}

		with o.services.Memory.read():
			for key, value in cls.__zone__.items('_.'):
				parts = key.split('.')

				if len(parts) >= 3:
					name      = parts[1]
					prop_name = '.'.join(parts[2:])

					if name not in fields:
						fields[name] = {}

					fields[name][prop_name] = value

		return fields

	# Load class from disk by name
	# ----------------------------------------------------------------------
	@classmethod
	def __load__(mcls, cls, name):
		entity = None
		proto  = f'{cls.__proto__}.{name}'
		route  = o.services.Route.proto_to_route(proto)

		if route is not UNDEFINED:
			entity = eval(route)
		else:
			entity = mcls.__new__(
				mcls,
				name,
				(cls,),
				{'__is_runtime_defined__': True},
			)

		return entity

	# Write class field facts onto disk
	# ----------------------------------------------------------------------
	@classmethod
	def __write__(mcls, cls, fields):
		o.Timer.start('o.TMeta.__write__')

		proto          = cls.__proto__
		annotation     = cls.__dict__.get('__annotation__', UNDEFINED)
		cls_id         = cls.id
		written_fields = {}

		with o.services.Memory.write() as memory:
			parent = cls.__parent__
			memory.set(proto, True, parent.id if parent is not None else cls_id)
			o.services.Id.set(proto)
			cls.__zone__.set('__version__', cls.__version__)

			if cls.__shape_hash__ is not None:
				cls.__zone__.set('__shape_hash__', cls.__shape_hash__)

			if annotation is not UNDEFINED:
				cls.__zone__.set('__annotation__', annotation.to_source())

			if cls.__has_own_module__ and proto != ROOT_PROTO:
				route = cls.__route__
				o.services.Route.set(route, {
					'id'    : cls_id,
					'proto' : proto,
					'mtime' : cls.__mtime__,
				})
				cls.__zone__.set('__route__', route)

			for name, field in fields.items():
				written_fields[name] = cls.__write_field__(name, field)

		o.Timer.stop('o.TMeta.__write__')
		return written_fields

	# Write class field onto disk
	# ----------------------------------------------------------------------
	def __write_field__(cls, name, field):
		field_key = f'_.{name}.'
		props     = {}

		if not isinstance(field, o.F):
			raise TypeError(f'Expected o.F for `{cls.__proto__}._.{name}`')

		props['type']    = cls.__class__.__resolve_type_id__(cls, name, field.type)
		props['default'] = field.default

		props.update(field.props)

		for prop_name, prop_value in props.items():
			if prop_name == 'default' and prop_value is UNDEFINED:
				cls.__zone__.unset(field_key + prop_name)
			else:
				cls.__zone__.set(field_key + prop_name, prop_value)

		return props

	# Replace persisted field definitions without touching instances
	# ----------------------------------------------------------------------
	def __replace_fields__(cls, fields, annotation=None):
		for name in cls.__class__.__read__(cls):
			delattr(cls, name)

		for name, field in fields.items():
			if not isinstance(field, o.F):
				field = o.F(field)

			cls.__write_field__(name, field)

		cls.__zone__.set(
			'__shape_hash__',
			cls.__class__.__get_shape_hash__(fields, annotation)
		)

	# Publish field view on Python class
	# ----------------------------------------------------------------------
	def __publish__(cls, fields):
		o.Timer.start('o.TMeta.__publish__')
		cls.__annotations__ = {}

		for name, field in fields.items():
			cls.__publish_field__(name, field)

		o.Timer.stop('o.TMeta.__publish__')

	# Publish field view on Python class
	# ----------------------------------------------------------------------
	def __publish_field__(cls, name, field):
		default = field.get('default', UNDEFINED)

		if cls.__proto__ != ROOT_PROTO:
			type_cls = o.services.Entity.get(field['type']) if 'type' in field else getattr(cls._, name).type
			cls.__annotations__[name] = getattr(type_cls, '__annotation__', type_cls)

		if default is not UNDEFINED:
			type.__setattr__(cls, '_' + name, default)

	# Restore the persisted class view without replacing its Python identity.
	# ----------------------------------------------------------------------
	def __invalidate__(cls):
		zone = cls.__zone__
		zone.cache.clear()

		with o.services.Memory.read() as memory:
			if memory.has(cls.__proto__):
				fields = type(cls).__read__(cls)

				for name in set(cls.__annotations__) | fields.keys():
					default_name = '_' + name

					if default_name in cls.__dict__:
						type.__delattr__(cls, default_name)

				cls.__version__    = zone.get('__version__', 0)
				cls.__shape_hash__ = zone.get('__shape_hash__', None)
				type(cls).__publish__(cls, fields)

	# Resolve field owner through MRO
	# ----------------------------------------------------------------------
	def __field_owner__(cls, name):
		owner = UNDEFINED

		if name.startswith('_'):
			name = name[1:]

		for base_cls in cls.__mro__:
			if '__zone__' in base_cls.__dict__:
				if base_cls.__zone__.has(f'_.{name}.type'):
					owner = base_cls
					break

		return owner

	# Does class have field defined?
	# ----------------------------------------------------------------------
	def __has_field__(cls, name):
		return cls.__class__.__field_owner__(cls, name) is not UNDEFINED
	
	# Set field
	# ----------------------------------------------------------------------
	def __set_field__(cls, name, field):
		if not isinstance(field, o.F):
			raise AttributeError(
				f'Expected o.F(...) when setting field `{cls.__proto__}.{name}`'
			)

		field = cls.__class__.__write_field__(cls, name, field)
		cls.__class__.__publish_field__(cls, name, field)

	# Resolve type id with bootstrapping
	# ----------------------------------------------------------------------
	@classmethod
	def __resolve_type_id__(mcls, cls, name, type_cls):
		root_t                = o.__dict__.get('T', UNDEFINED)
		is_root_bootstrapping = root_t is UNDEFINED
		is_root_class         = cls.__proto__ == ROOT_PROTO

		if is_root_bootstrapping and is_root_class:
			annotation = o.Annotation(type_cls).annotation
			proto      = o.services.Cache.cast_map.get(annotation, UNDEFINED)

			if proto is UNDEFINED:
				raise TypeError(f'`o.T.{name}` can not use bootstrap annotation `{annotation}`')

			return o.services.Id.set(proto)

		return mcls.__embody__(type_cls).id
	
	# Bind class annotation
	# ----------------------------------------------------------------------
	@classmethod
	def __bind_annotation__(mcls, cls):
		annotation = cls.__dict__.get('__annotation__', UNDEFINED)

		if annotation is UNDEFINED:
			annotation = cls.__zone__.get('__annotation__', UNDEFINED)

		if annotation is not UNDEFINED:
			annotation = o.Annotation(annotation)
			cls.__annotation__ = annotation

	# Load subclasses or _<num> instances
	# ----------------------------------------------------------------------
	def __getattr__(cls, name):
		entity      = None
		base_proto  = getattr(cls, '__proto__', ROOT_PROTO)
		proto       = f'{base_proto}.{name}'
		entity_id   = o.services.Id.hash(proto)
		entity      = o.services.Cache.entities.get(entity_id, None)

		if cls.__has_field__(name):
			return getattr(cls, f'_{name}')

		if name.startswith('_') and cls.__has_field__(name):
			field_name = name[1:]
			field      = getattr(cls._, field_name)
			default    = getattr(field, 'default', UNDEFINED)

			if default is UNDEFINED:
				raise AttributeError(name)

			return default

		if o.TMeta.is_class_name(name):
			if entity is None and o.services.Memory.has(proto):
				entity = cls.__class__.__load__(cls, name)
			if entity is None:
				raise AttributeError(f'Subclass `{name}` is not found on `{cls.__proto__}`')
			return entity

		if o.TMeta.is_instance_version(name):
			if entity is None:
				with o.services.Memory.write() as memory:
					entity = o.services.Cache.entities.get(entity_id)

					if entity is None and memory.has(proto):
						entity = cls.__read__(name)

			if entity is None:
				raise AttributeError(f'Instance `{name}` is not found on `{cls.__proto__}`')
			return entity

		if entity is None:
			raise AttributeError(f'Field `{name}` is not found on `{cls.__proto__}`')

		return entity
	
	# Add new field
	# ----------------------------------------------------------------------
	def __setattr__(cls, name, value):
		if name.startswith('_') or name == 'id':
			type.__setattr__(cls, name, value)
		else:
			if cls.__has_field__(name):
				field = getattr(cls._, name)
				field.default = value
				cls.__class__.__publish_field__(cls, name, {
					'type'    : field.type.id,
					'default' : value,
				})
			else:
				cls.__set_field__(name, value)

	# Delete field
	# ----------------------------------------------------------------------
	def __delattr__(cls, name):
		if name.startswith('_') or name == 'id':
			type.__delattr__(cls, name)
		elif cls.__zone__.has(f'_.{name}.type'):
			prefix = f'_.{name}.'

			for key in list(cls.__zone__.keys(prefix)):
				cls.__zone__.unset(key)

			if name in cls.__annotations__:
				del cls.__annotations__[name]

			default_name = '_' + name

			if default_name in cls.__dict__:
				type.__delattr__(cls, default_name)
		else:
			raise AttributeError(f'Field `{name}` is not defined on `{cls.__proto__}`')
			
	# Allocate the next instance version inside the caller's LMDB write.
	# Do not trust the process-local class version across independent writers.
	# ----------------------------------------------------------------------
	def __inc_version__(cls):
		memory  = o.services.Memory
		key     = cls.__zone__._key('__version__')
		version = memory.get(key, 0)
		cls.__zone__.set('__version__', version + 1)
		cls.__version__ = version + 1
		return version

	# ======================================================================
	# PUBLIC CLASS METHODS
	# ======================================================================

	# Recognize an ontology instance version token.
	# ----------------------------------------------------------------------
	@staticmethod
	def is_instance_version(s):
		return re.fullmatch(r'_[0-9]+', s) is not None

	# Recognize a class name token in an ontology prototype.
	# ----------------------------------------------------------------------
	@staticmethod
	def is_class_name(s):
		return re.fullmatch(r'[A-Z][A-Za-z0-9_]*', s) is not None

	# Check persistent instances reachable from o.V
	# ----------------------------------------------------------------------
	def has_persistent_instances(cls):
		target = cls.__proto__
		visited = set()
		stack = [o.services.Entity.ensure_value()]

		while stack:
			instance = stack.pop()

			if instance.id in visited:
				continue

			visited.add(instance.id)
			proto = type(instance).__proto__

			if proto == target or proto.startswith(target + '.'):
				return True

			stack.extend(child for _, _, child in instance.__dependants__())

			if isinstance(instance, o.Dict):
				stack.extend(o.services.Entity.get(key_id) for key_id in instance.__items__)

		return False

	# Check external data against this type without constructing an O entity.
	# ----------------------------------------------------------------------
	def validate(
		cls,
		value  # Native data to validate against the declared type.
	):
		return o.JsonSchema.validate(cls.to_json_schema(), value)

	# Export strict JSON schema
	# ----------------------------------------------------------------------
	def to_json_schema(cls):
		return o.JsonSchema(cls)

	# Export schema for LLM generation, excluding non-prompt fields.
	# ----------------------------------------------------------------------
	def to_prompt_schema(cls):
		return o.PromptSchema(cls)

	# Export JSON prompt example
	# ----------------------------------------------------------------------
	def to_prompt(cls):
		return o.JsonPrompt(cls)

	# Extend
	# ----------------------------------------------------------------------
	def extend(cls, __name__, __annotation__=None, **fields):
		base_cls = (
			cls.__class__.__embody__(__annotation__)
			if __annotation__ is not None else cls
		)
		new_cls       = getattr(base_cls, __name__, None)
		new_hash      = cls.__class__.__get_shape_hash__(fields, __annotation__)
		shape_changed = new_cls is not None and new_cls.__shape_hash__ != new_hash

		if shape_changed:
			changes = o.services.Migration.prepare(new_cls, fields, __annotation__)

		try:
			if shape_changed:
				with o.services.Memory.write():
					o.services.Migration.apply(changes)
					new_cls.__replace_fields__(fields, __annotation__)

				for entity in tuple(o.services.Cache.entities.values()):
					if isinstance(entity, new_cls):
						o.services.Cache.unregister(entity)

				o.services.Cache.unregister(new_cls)

			if new_cls is None or shape_changed:
				has_annotation = __annotation__ is not None
				bases          = (cls, __annotation__) if has_annotation else (cls,)
				namespace      = (
					{'__is_runtime_defined__': True}
					if shape_changed else {**fields, '__is_runtime_defined__': True}
				)

				new_cls = cls.__class__.__new__(cls.__class__, __name__, bases, namespace)

				if new_cls.__shape_hash__ != new_hash:
					new_cls.__shape_hash__ = new_hash
					new_cls.__zone__.set('__shape_hash__', new_hash)

		except BaseException as error:
			if shape_changed:
				raise SystemExit(f'Migration failed; restart required: {error}') from error
			else:
				raise

		return new_cls
