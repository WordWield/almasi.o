# ==============================================================================
# T
# ==============================================================================
# Define the persistent root class and instance lifecycle.
# ==============================================================================

import os
import json

from almasi import o
UNDEFINED = o.Undefined


class T(o.TReloadableModule, metaclass=o.TMeta):
	__is_atom__ = False
	description = o.F(
		str,
		'Semantic search description of the situation this node represents',
		default = '',
	)

	# String representation
	# ----------------------------------------------------------------------
	def __repr__(self):
		text = self.__class__.__name__

		if '__proto__' in self.__dict__:
			text = self.__proto__

		return f'<Module \'{text}\'>'

	# Create new instance
	# ----------------------------------------------------------------------
	def __new__(cls, __value__=UNDEFINED, **kwargs):
		o.Timer.start('o.T.__new__')
		
		sub_cls = cls
		self    = UNDEFINED

		if isinstance(__value__, o.T) and (cls is o.T or isinstance(__value__, cls)):
			self = __value__

		if self is UNDEFINED:
			if isinstance(__value__, o.T):
				__value__ = __value__.to_data()

			if __value__ is not UNDEFINED:
				# o.T
				# - - - - - - - - - - - - - - - - - -
				if cls is o.T:
					value_type = type(__value__)
					sub_cls    = o.services.Entity.get_by_annotation(value_type)

					if sub_cls is UNDEFINED:
						raise TypeError(f'Cannot cast `{value_type}` into `o.T`')

				if not hasattr(sub_cls, '__annotation__'):
					raise TypeError(f'`{sub_cls.__proto__}` does not accept positional value')

			version = sub_cls.__write__(kwargs)
			self    = sub_cls.__read__(f'_{version}')
			self.__publish__(kwargs)

		o.Timer.stop('o.T.__new__')
		return self
	
	# Set object attribute
	# ----------------------------------------------------------------------
	def __setattr__(self, name, value):
		o.Timer.start('o.T.__setattr__')

		if name.startswith('_'):
			raise AttributeError(f'Invalid name `{name}`: attribute can not start with "_"')
		
		if not self.__class__.__has_field__(name):
			raise AttributeError(f'Field `{name}` is not defined on `{self.__class__.__proto__}`')
		
		with o.services.Memory.write():
			field    = self.__class__._.__getattr__(name)
			is_null = value is None or isinstance(value, o.Null)

			if is_null and getattr(field, 'default', UNDEFINED) is None:
				child = o.T(value)
			else:
				child = o.services.Entity.cast(field.type, value)

			child_id = child.id
			value    = o.services.Entity.value(child_id)

			if o.TREE_MODE:
				old_id = o.services.Memory.get(f'{self.__proto__}.{name}', UNDEFINED)

				if old_id != child_id:
					self.__link__(child)

					if old_id is not UNDEFINED:
						self.__unlink__(o.services.Entity.get(old_id))

			self.__zone__.set(name, child_id)

		object.__setattr__(self, name, value)


		o.Timer.stop('o.T.__setattr__')

	# Get object attribute on cache miss
	# ----------------------------------------------------------------------
	def __getattr__(self, name):
		o.Timer.start('o.Object.__getattr__')

		if name.startswith('_'):
			raise AttributeError(name)
		
		with o.services.Memory.write() as memory:
			value    = UNDEFINED
			child_id = memory.get(f'{self.__proto__}.{name}', UNDEFINED)

			if child_id is not UNDEFINED:
				value = o.services.Entity.value(child_id)
				object.__setattr__(self, name, value)
		if child_id is UNDEFINED:
			if self.__class__.__has_field__(name):
				value = getattr(self.__class__, name, UNDEFINED)
			else:
				value = self.__get_builtin_attr__(name)

			if value is UNDEFINED:
				raise AttributeError(f'Field `{name}` is not defined on `{self.__class__.__proto__}`')
		
		o.Timer.stop('o.Object.__getattr__')
		return value
	
	# Get builtin-facing attribute
	# ----------------------------------------------------------------------
	def __get_builtin_attr__(self, name):
		try:
			builtin_value = self.__cast_out__()
		except (TypeError, NotImplementedError):
			builtin_value = UNDEFINED

		if builtin_value is not UNDEFINED and hasattr(builtin_value, name):
			attr = getattr(builtin_value, name)

			if callable(attr):
				method = attr
				def builtin_method(*args, **kwargs):
					result = method(*args, **kwargs)
					self.__cast_in__(builtin_value)

					return result

				attr = builtin_method
		else:
			attr = UNDEFINED

		return attr

	# Delete object attribute
	# ----------------------------------------------------------------------
	def __delattr__(self, name):
		if name.startswith('_'):
			raise AttributeError(name)

		if not self.__class__.__has_field__(name):
			raise AttributeError(f'Field `{name}` is not defined on `{self.__class__.__proto__}`')

		with o.services.Memory.write():
			child_id = o.services.Memory.get(f'{self.__proto__}.{name}', UNDEFINED)
			if child_id is UNDEFINED:
				raise AttributeError(name)
			if o.TREE_MODE:
				self.__unlink__(o.services.Entity.get(child_id))

			self.__zone__.unset(name)

		if name in self.__dict__:
			object.__delattr__(self, name)


	# Validate and register a holding edge before notifying garbage collection.
	# ----------------------------------------------------------------------
	def __link__(self, child, check_only=False, pending=None):
		if o.TREE_MODE:
			with o.services.Memory.write() as memory:
				if child.__class__.__proto__ == 'o.T.V':
					raise ValueError('Cannot attach the root value')

				key = f'tree/parents/{child.id}'

				if not memory.has(key) and (pending is None or child.id not in pending):
					node_id = self.id

					while node_id is not None:
						if node_id != child.id:
							node_id = memory.get(f'tree/parents/{node_id}', None)
						else:
							raise ValueError('Cycle is not allowed')

					if pending is not None:
						pending.add(child.id)

					if not check_only:
						memory.set(key, self.id, (child.id, self.id))
				else:
					raise ValueError('Child already has a parent')

	# Remove a holding edge and its parent relationship.
	# ----------------------------------------------------------------------
	def __unlink__(self, child):
		if o.TREE_MODE:
			with o.services.Memory.write() as memory:
				key = f'tree/parents/{child.id}'

				if memory.get(key, None) == self.id:
					memory.unset(key, (child.id, self.id))
				else:
					raise ValueError('Parent mismatch')

	# Read instance from memory based on class and version
	# ----------------------------------------------------------------------
	@classmethod
	def __read__(cls, version):
		self           = object.__new__(cls)
		proto          = f'{cls.__proto__}.{version}'
		id             = o.services.Id.hash(proto)
		version_number = int(version[1:])

		object.__setattr__(self, 'id',          id             )
		object.__setattr__(self, '__version__', version_number )
		object.__setattr__(self, '__proto__',   proto          )
		object.__setattr__(self, '__zone__',    o.services.Memory.zone(f'{proto}.'))
		object.__setattr__(self, '__refcount__', 0             )

		o.services.Cache.register(self)

		return self

	# Write born subclass instance
	# ----------------------------------------------------------------------
	@classmethod
	def __write__(cls, kwargs):
		o.Timer.start('o.T.__write__')

		with o.services.Memory.write() as memory:
			version = cls.__inc_version__()
			proto   = f'{cls.__proto__}._{version}'
			id      = o.services.Id.set(proto)

			memory.set(proto, True, cls.id)

		with o.services.Memory.read():
			for name, field in cls._.items():
				if name not in kwargs and not field.is_optional:
					raise TypeError(f'Missing required field `{name}` for `{cls.__proto__}`')

		o.Timer.stop('o.T.__write__')
		return version

	# Publish instance values
	# ----------------------------------------------------------------------
	def __publish__(self, kwargs):
		for name, value in kwargs.items():
			setattr(self, name, value)

	# Refresh cached data while preserving object identity.
	# ----------------------------------------------------------------------
	def __invalidate__(self):
		self.__zone__.cache.clear()

		for name in tuple(self.__dict__):
			if name != 'id' and not name.startswith('_'):
				object.__delattr__(self, name)

		if isinstance(self, (o.List, o.Dict)):
			self.__load_items__()
		elif self.__class__.__is_atom__:
			value = self.__zone__.get('__value__', UNDEFINED)
			object.__setattr__(self, '__value__', value)

	# Get retained dependants
	# ----------------------------------------------------------------------
	def __dependants__(self, path=None):
		path = self.__proto__ if path is None else path

		with o.services.Memory.write():
			fields = {
				name: child_id
				for name, child_id in self.__zone__.items()
				if '.' not in name and not name.startswith('_')
			}
			# Retain the actual IDs until this suspended generator finishes.
			# A set also preserves enumeration after an explicit drop.
			# --------------------------------------------------------------
			snapshot = o.services.Garbage.retain(set(fields.values()))

		for name, child_id in fields.items():
			yield name, f'{path}.{name}', o.services.Entity.get(child_id)

	# Cast Python-visible value into entity
	# ----------------------------------------------------------------------
	def __cast_in__(self, value):
		raise TypeError(f'`{self.__class__.__proto__}` must implement `__cast_in__()`')

	# Cast out into Python-visible value
	# ----------------------------------------------------------------------
	def __cast_out__(self):
		raise TypeError(f'`{self.__class__.__proto__}` must implement `__cast_out__()`')
	
	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Resolve the immediate persistent owner of an instance in tree mode.
	# ----------------------------------------------------------------------
	@property
	def parent(
		self
	) -> 'o.T | None':
		if o.TREE_MODE:
			with o.services.Memory.write() as memory:
				parent_id = memory.get(f'tree/parents/{self.id}', None)
				parent    = o.services.Entity.get(parent_id) if parent_id is not None else None
		else:
			raise ValueError('Parent is only defined in tree mode')

		return parent

	# Drop class (with subclasses and instances) or single instance
	# ----------------------------------------------------------------------
	@o.dual_method
	def drop(cls, self=None):
		entity = cls if self is None else self

		if self is None:
			for subclass in list(cls.__subclasses__()):
				subclass.drop()

			for instance in list(cls.__instances__()):
				instance.drop()

			route = cls.__zone__.get('__route__', UNDEFINED)
		else:
			route = UNDEFINED

		with o.services.Memory.write() as memory:
			if o.TREE_MODE and self is not None:
				if isinstance(entity, o.T.V) or memory.has(f'tree/parents/{entity.id}'):
					raise ValueError('Cannot drop a retained tree node')

				if isinstance(entity, o.Dict):
					for key_id in list(entity.__items__):
						entity.__unlink__(o.services.Entity.get(key_id))

				for _, _, child in list(entity.__dependants__()):
					entity.__unlink__(child)

			entity.__zone__.clear()
			parent   = entity.__parent__ if self is None else entity.__class__
			owner_id = parent.id if parent is not None else entity.id
			memory.unset(entity.__proto__, owner_id)
			o.services.Id.unset(entity.id)
			if route is not UNDEFINED:
				o.services.Route.unset(route)

			o.services.Cache.unregister(entity)

	# Serialize class or instance into spec
	# ----------------------------------------------------------------------
	def serialize(self):
		return o.Serializer.serialize(self)

	# Deserialize spec into class or instance
	# ----------------------------------------------------------------------
	@classmethod
	def deserialize(cls, spec):
		return o.Deserializer.deserialize(spec)

	# Get shallow Python representation without losing nested entity types.
	# ----------------------------------------------------------------------
	def to_data_shallow(self):
		if self.__class__.__is_atom__ or isinstance(self, (o.Dict, o.List)):
			result = self.__cast_out__()
		else:
			result = {
				name: child
				for name, _, child in self.__dependants__()
				if isinstance(name, str)
			}

		return result

	# Convert object tree into visible Python data
	# ----------------------------------------------------------------------
	def to_data(self):
		data = None

		if self.__class__.__is_atom__:
			data = self.__cast_out__()
		elif isinstance(self, o.List):
			data = []

			for item in self:
				value = item.to_data() if isinstance(item, o.T) else item
				data.append(value)
		elif isinstance(self, o.Dict):
			data = {}

			for key, value in self.items():
				item = value.to_data() if isinstance(value, o.T) else value
				data[key] = item
		else:
			data = {}

			for name, child_path, child in self.__dependants__():
				if isinstance(name, str):
					data[name] = child.to_data()

		return data

	# Convert object tree into readable JSON
	# ----------------------------------------------------------------------
	def to_json(self):
		data = self.to_data()
		return json.dumps(data, indent=4, ensure_ascii=False)

	# Convert object tree into renderable tree
	# ----------------------------------------------------------------------
	def to_tree(self, show_index=False, render_text=None, index=False, render_node=None):
		if render_text is None:
			render_text = render_node

		if index:
			show_index = index

		return o.Tree(self).render(show_index, render_text)


o.TOperators.bind(T)
