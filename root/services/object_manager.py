# ==============================================================================
# OBJECT MANAGER
# ==============================================================================
# PURPOSE:
# Observe persistent O identities and interpret their change notifications.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Exact ID matching, O event interpretation and scoped access instrumentation.
# Delegates: Resource delivery to DataManager, change processing to ObjectChangeQueue,
# and scoped ID collection to the supplied recording callable.
# ==============================================================================

import threading

from types import DynamicClassAttribute

from almasi import o

UNDEFINED = o.Undefined


class ObjectManager(o.DataManager):

	_lock                 = threading.RLock()
	_active_count         = 0
	_saved_reads          = {}
	_record_reads         = None
	_write_tracking_count = 0
	_record_writes        = None

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# O already receives changes independently of resource subscriptions.
	# ----------------------------------------------------------------------
	def _subscribe(self, ids):
		return None

	# O change reception does not depend on the remaining observed IDs.
	# ----------------------------------------------------------------------
	def _unsubscribe(self, ids):
		return None

	# Match native invalidation batches without acquiring new dependencies.
	# ----------------------------------------------------------------------
	def _match(self, ids, changes):
		matched = ids if changes is None else ids.intersection(changes)

		return {
			identifier: self.CHANGED
			for identifier in matched if type(identifier) is int
		}

	# Install one temporary interception, retaining its original for restoration.
	# ----------------------------------------------------------------------
	def _install_interceptor(self, cls, name, replacement):
		self._saved_reads[(cls, name)] = cls.__dict__.get(name, UNDEFINED)
		type.__setattr__(cls, name, replacement)

	# Read a cached field or resolve it through the original cache-miss path.
	# ----------------------------------------------------------------------
	def _read_field(self, instance, name):
		self._record_reads(instance.id)

		if name in instance.__dict__:
			value = instance.__dict__[name]
		else:
			value = instance.__getattr__(name)

		return value

	# Read a collection index without changing its storage semantics.
	# ----------------------------------------------------------------------
	def _read_slot(self, instance, name):
		if name not in instance.__dict__:
			raise AttributeError(name)

		self._record_reads(instance.id)
		value = instance.__dict__[name]

		return value

	# Keep a data descriptor transparent to ordinary field assignments.
	# ----------------------------------------------------------------------
	def _write_slot(self, instance, name, value):
		instance.__dict__[name] = value

	# Install a read descriptor, preserving the original class attribute.
	# ----------------------------------------------------------------------
	def _install_property(self, cls, name, is_field):
		key = (cls, name)

		if key not in self._saved_reads:
			if is_field:
				def get(instance):
					return self._read_field(instance, name)
			else:
				def get(instance):
					return self._read_slot(instance, name)

			def set(instance, value):
				self._write_slot(instance, name, value)

			def delete(instance):
				instance.__dict__.pop(name, None)

			self._install_interceptor(cls, name, DynamicClassAttribute(get, set, delete))

	# Instrument the persisted fields declared by one ontology class.
	# ----------------------------------------------------------------------
	def _install_fields(self, cls):
		for name, _ in cls._.items():
			self._install_property(cls, name, True)

	# Include fields published after read tracking has already begun.
	# ----------------------------------------------------------------------
	def _install_field_publication(self):
		meta     = o.TMeta
		name     = '__publish_field__'
		original = meta.__dict__[name]

		def publish(cls, field_name, field):
			original(cls, field_name, field)
			with self._lock:
				if self._active_count > 0:
					self._install_property(cls, field_name, True)

		self._install_interceptor(meta, name, publish)

	# Capture dictionary membership without observing the key index twice.
	# ----------------------------------------------------------------------
	def _install_dict_membership(self):
		cls      = o.Dict
		name     = '__contains__'
		original = cls.__dict__[name]

		def contains(instance, key):
			result = original(instance, key)
			self._record_reads(instance.id)

			return result

		self._install_interceptor(cls, name, contains)

	# Observe public data conversion rather than internal garbage traversals.
	# ----------------------------------------------------------------------
	def _install_public_data_read(self, name):
		cls      = o.T
		original = cls.__dict__[name]

		def convert(instance, *args, **kwargs):
			self._record_reads(instance.id)
			return original(instance, *args, **kwargs)

		self._install_interceptor(cls, name, convert)

	# Observe each entity serialized, including nested and empty objects.
	# ----------------------------------------------------------------------
	def _install_serialization_read(self):
		cls      = o.Serializer
		name     = '_serialize_instance'
		original = cls.__dict__[name]

		def serialize(serializer_cls, instance, context):
			self._record_reads(instance.id)
			return original.__func__(serializer_cls, instance, context)

		self._install_interceptor(cls, name, classmethod(serialize))

	# Observe each persistent node rendered by the public tree operation.
	# ----------------------------------------------------------------------
	def _install_tree_read(self):
		cls      = o.Tree
		name     = '_render_node'
		original = cls.__dict__[name]

		def render(tree, node, *args, **kwargs):
			if isinstance(node, o.T):
				self._record_reads(node.id)
			return original(tree, node, *args, **kwargs)

		self._install_interceptor(cls, name, render)

	# Observe class membership, including enumerations that yield no results.
	# ----------------------------------------------------------------------
	def _install_class_enumeration_read(self):
		cls                 = o.TMeta
		original_instances  = cls.__dict__['__instances__']
		original_subclasses = cls.__dict__['__subclasses__']

		def instances(owner):
			self._record_reads(owner.id)
			yield from original_instances(owner)

		def subclasses(owner):
			result = original_subclasses(owner)
			self._record_reads(owner.id)
			return result

		self._install_interceptor(cls, '__instances__', instances)
		self._install_interceptor(cls, '__subclasses__', subclasses)

	# Observe existence checks without altering their results.
	# An absent entity has no live object, so track its prospective identity.
	# ----------------------------------------------------------------------
	def _install_existence_read(self):
		cls      = type(o.services.Entity)
		name     = 'exists'
		original = cls.__dict__[name]

		def exists(service, identity):
			result = original(service, identity)

			if type(identity) is int:
				entity_id = identity
			elif isinstance(identity, str) and (identity == 'o.T' or identity.startswith('o.T.')):
				entity_id = o.services.Id.hash(identity)
			else:
				entity_id = o.T.id

			self._record_reads(entity_id)
			return result

		self._install_interceptor(cls, name, exists)

	# Add read-side descriptors only while at least one scope needs reads.
	# ----------------------------------------------------------------------
	def _install_reads(self):
		self._install_field_publication()

		for entity_id, entity in tuple(o.services.Cache.entities.items()):
			if isinstance(entity_id, int) and isinstance(entity, type):
				if issubclass(entity, o.T):
					self._install_fields(entity)

		for cls in (o.List, o.Dict):
			self._install_property(cls, '__items__', False)

		self._install_dict_membership()
		self._install_public_data_read('to_data')
		self._install_public_data_read('to_data_shallow')
		self._install_serialization_read()
		self._install_tree_read()
		self._install_class_enumeration_read()
		self._install_existence_read()

	# Restore original descriptors after the last read scope closes.
	# ----------------------------------------------------------------------
	def _uninstall(self):
		for (cls, name), original in reversed(tuple(self._saved_reads.items())):
			if original is UNDEFINED:
				type.__delattr__(cls, name)
			else:
				type.__setattr__(cls, name, original)

		self._saved_reads.clear()

	# Install read interceptors once for overlapping scopes.
	# ----------------------------------------------------------------------
	def _start_read_tracking(self, record):
		with self._lock:
			if self._active_count == 0:
				self._record_reads = record

				try:
					self._install_reads()
				except BaseException:
					self._uninstall()
					raise

			self._active_count += 1

	# Restore original class behavior after the last observer exits.
	# Retain the callable for reads already executing an old descriptor.
	# ----------------------------------------------------------------------
	def _end_read_tracking(self):
		with self._lock:
			self._active_count -= 1

			if self._active_count == 0:
				self._uninstall()

	# Record committed local IDs before forwarding them to normal delivery.
	# ----------------------------------------------------------------------
	def _submit_tracked(self, changes, local):
		try:
			if local is True:
				self._record_writes(changes)
		finally:
			o.services.ObjectChangeQueue.submit(changes, local=local)

	# Observe successful commits while at least one write scope is active.
	# ----------------------------------------------------------------------
	def _start_write_tracking(self, record):
		with self._lock:
			if self._write_tracking_count == 0:
				self._record_writes = record
				o.services.Memory.submit_changes = self._submit_tracked

			self._write_tracking_count += 1

	# Restore direct delivery after the last write scope exits.
	# ----------------------------------------------------------------------
	def _end_write_tracking(self):
		with self._lock:
			self._write_tracking_count -= 1

			if self._write_tracking_count == 0:
				o.services.Memory.submit_changes = o.services.ObjectChangeQueue.submit
