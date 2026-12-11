# ==============================================================================
# DICT
# ==============================================================================
# Implement persistent dictionary behavior for ontology entities.
# ==============================================================================

from collections import Counter

from almasi import o
UNDEFINED = o.Undefined
ENDIAN    = 'little'


class Dict(o.T):
	__annotation__ = dict

	# Get key id
	# ----------------------------------------------------------------------
	def _key_id(self, key):
		key_id = key

		if isinstance(key, o.T):
			if key.__class__.__is_atom__:
				key_id = key.__value__
			else:
				key_id = key.id

		return key_id

	# Resolve item key id
	# ----------------------------------------------------------------------
	def _item_key_id(self, key):
		o.Timer.start('o.Dict._key_id')
		key_id = self.__key_ids__.get(self._key_id(key), UNDEFINED)

		o.Timer.stop('o.Dict._key_id')
		return key_id

	# Initialize dict
	# ----------------------------------------------------------------------
	def __init__(self, value=UNDEFINED):
		if value is UNDEFINED:
			value = {}

		self.__cast_in__(value)

	# Read dict instance
	# ----------------------------------------------------------------------
	@classmethod
	def __read__(cls, version):
		with o.services.Memory.write():
			self = super().__read__(version)
			self.__load_items__()

		return self

	# Save dict ids
	# ----------------------------------------------------------------------
	def __save_items__(self, items):
		buffer = bytearray()

		for key_id, value_id in items.items():
			buffer.extend(key_id.to_bytes(8, ENDIAN))
			buffer.extend(value_id.to_bytes(8, ENDIAN))

		self.__zone__.set('__items__', bytes(buffer))
		object.__setattr__(self, '__items__', o.services.Garbage.retain(items))

	# Load dict ids
	# ----------------------------------------------------------------------
	def __load_items__(self):
		with o.services.Memory.write() as memory:
			value   = memory.get(f'{self.__proto__}.__items__', b'')
			items   = {}
			key_ids = {}

			if isinstance(value, dict):
				items = value
			else:
				for i in range(0, len(value), 16):
					key_id   = int.from_bytes(value[i:i + 8], ENDIAN)
					value_id = int.from_bytes(value[i + 8:i + 16], ENDIAN)
					items[key_id] = value_id

			for key_id in items:
				key_ids[self._key_id(o.services.Entity.get(key_id))] = key_id

			object.__setattr__(self, '__items__', o.services.Garbage.retain(items))
			object.__setattr__(self, '__key_ids__', key_ids)

	# Get dict item
	# ----------------------------------------------------------------------
	def __getitem__(self, key):
		o.Timer.start('o.Dict.__getitem__')

		value    = UNDEFINED
		items    = self.__items__
		key_id   = self._item_key_id(key)
		value_id = items.get(key_id, UNDEFINED)

		if value_id is not UNDEFINED:
			value = o.services.Entity.value(value_id)

		if value is UNDEFINED:
			raise KeyError(key)

		o.Timer.stop('o.Dict.__getitem__')
		return value

	# Set dict item
	# ----------------------------------------------------------------------
	def __setitem__(self, key, value):
		o.Timer.start('o.Dict.__setitem__')

		key_type   = o.T if self.__class__.__annotation__.key is None else o.TMeta.__embody__(self.__class__.__annotation__.key.annotation)
		value_type = o.T if self.__class__.__annotation__.value is None else o.TMeta.__embody__(self.__class__.__annotation__.value.annotation)

		with o.services.Memory.write():
			key_id    = self._item_key_id(key)
			key_child = UNDEFINED

			if key_id is UNDEFINED:
				key_child = o.services.Entity.cast(key_type, key)
				key_id    = self._item_key_id(key_child)

			value_child  = o.services.Entity.cast(value_type, value)
			old_value_id = UNDEFINED
			items        = dict(self.__items__)

			if key_id is not UNDEFINED:
				old_value_id = items[key_id]

			# Only a new key adds two edges that require prevalidation together.
			if o.TREE_MODE and key_id is UNDEFINED:
				pending = set()
				self.__link__(key_child, check_only=True, pending=pending)
				self.__link__(value_child, check_only=True, pending=pending)

			if key_id is UNDEFINED:
				if o.TREE_MODE:
					self.__link__(key_child)

				key_id = key_child.id

			if o.TREE_MODE and old_value_id != value_child.id:
				self.__link__(value_child)

				if old_value_id is not UNDEFINED:
					self.__unlink__(o.services.Entity.get(old_value_id))

			items[key_id] = value_child.id
			self.__save_items__(items)

			if old_value_id is UNDEFINED:
				self.__key_ids__[self._key_id(key_child)] = key_id

		o.Timer.stop('o.Dict.__setitem__')

	# Delete dict item
	# ----------------------------------------------------------------------
	def __delitem__(self, key):
		with o.services.Memory.write():
			key_id = self._item_key_id(key)

			if key_id in self.__items__:
				if o.TREE_MODE:
					self.__unlink__(o.services.Entity.get(key_id))
					self.__unlink__(o.services.Entity.get(self.__items__[key_id]))

				items = dict(self.__items__)
				del items[key_id]
				self.__save_items__(items)
				del self.__key_ids__[self._key_id(key)]
			else:
				raise KeyError(key)

	# Check dict key
	# ----------------------------------------------------------------------
	def __contains__(self, key):
		return self._item_key_id(key) is not UNDEFINED

	# Get dict length
	# ----------------------------------------------------------------------
	def __len__(self):
		return len(self.__items__)
	
	# Get retained dependants
	# ----------------------------------------------------------------------
	def __dependants__(self, path=None):
		path = self.__proto__ if path is None else path

		for key, child_path, child in super().__dependants__(path):
			yield key, child_path, child

		for key_id, value_id in self.__items__.items():
			key        = o.services.Entity.value(key_id)
			child_path = f'{path}[{repr(key)}]'
			yield key, child_path, o.services.Entity.get(value_id)

	# Cast to dict
	# ----------------------------------------------------------------------
	def __cast_out__(self):
		return dict(self.items())

	# Cast visible dict into entity
	# ----------------------------------------------------------------------
	def __cast_in__(self, value):
		new_items   = {}
		key_ids     = {}
		children    = []
		key_type    = o.T if self.__class__.__annotation__.key is None else o.TMeta.__embody__(self.__class__.__annotation__.key.annotation)
		value_type  = o.T if self.__class__.__annotation__.value is None else o.TMeta.__embody__(self.__class__.__annotation__.value.annotation)

		with o.services.Memory.write():
			for key, item in value.items():
				key_child   = o.services.Entity.cast(key_type, key)
				value_child = o.services.Entity.cast(value_type, item)

				if o.TREE_MODE:
					children.extend((key_child, value_child))

				new_items[key_child.id] = value_child.id
				key_ids[self._key_id(key_child)] = key_child.id

			if o.TREE_MODE:
				old_items = self.__dict__.get('__items__', {})
				remaining = Counter(list(old_items.keys()) + list(old_items.values()))
				additions = []
				pending   = set()

				for child in children:
					if remaining[child.id] > 0:
						remaining[child.id] -= 1
					else:
						additions.append(child)

				for child in additions:
					self.__link__(child, check_only=True, pending=pending)

				for child in additions:
					self.__link__(child)

				for old_id, count in remaining.items():
					for _ in range(count):
						self.__unlink__(o.services.Entity.get(old_id))

			self.__save_items__(new_items)
			object.__setattr__(self, '__key_ids__', key_ids)

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Iterate keys without realizing the corresponding values.
	# ----------------------------------------------------------------------
	def keys(self):
		for key_id in self.__items__:
			yield o.services.Entity.value(key_id)

	# Iterate dict items
	# ----------------------------------------------------------------------
	def items(self):
		for key_id, value_id in self.__items__.items():
			key   = o.services.Entity.value(key_id)
			value = o.services.Entity.value(value_id)

			yield key, value

	# Update dict items
	# ----------------------------------------------------------------------
	def update(self, items):
		for key, value in items.items():
			self[key] = value
