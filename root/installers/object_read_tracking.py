# ==============================================================================
# OBJECT READ TRACKING
# ==============================================================================
# PURPOSE:
# Observe persistent O identities only while read tracking scopes are active.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Temporary read interceptors, their originals and active read scopes.
# Delegates: ID collection to the supplied recording callable.
# ==============================================================================

import threading
from types import DynamicClassAttribute

from almasi import o

UNDEFINED = o.Undefined


class ObjectReadTracking(o.base.Installer):

	_lock         = threading.RLock()
	_active_count = 0
	_saved_reads  = {}
	_record_reads = None

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Install one temporary interception, retaining its original for restoration.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_interceptor(installer, cls, name, replacement):
		installer._saved_reads[(cls, name)] = cls.__dict__.get(name, UNDEFINED)
		type.__setattr__(cls, name, replacement)

	# Read a cached field or resolve it through the original cache-miss path.
	# ----------------------------------------------------------------------
	@classmethod
	def _read_field(installer, instance, name):
		installer._record_reads(instance.id)

		if name in instance.__dict__:
			value = instance.__dict__[name]
		else:
			value = instance.__getattr__(name)

		return value

	# Read a collection index without changing its storage semantics.
	# ----------------------------------------------------------------------
	@classmethod
	def _read_slot(installer, instance, name):
		if name not in instance.__dict__:
			raise AttributeError(name)

		installer._record_reads(instance.id)
		value = instance.__dict__[name]

		return value

	# Keep a data descriptor transparent to ordinary field assignments.
	# ----------------------------------------------------------------------
	@classmethod
	def _write_slot(installer, instance, name, value):
		instance.__dict__[name] = value

	# Install a read descriptor, preserving the original class attribute.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_property(installer, cls, name, is_field):
		key = (cls, name)

		if key not in installer._saved_reads:
			if is_field:
				def get(instance):
					return installer._read_field(instance, name)
			else:
				def get(instance):
					return installer._read_slot(instance, name)

			def set(instance, value):
				installer._write_slot(instance, name, value)

			def delete(instance):
				instance.__dict__.pop(name, None)

			installer._install_interceptor(cls, name, DynamicClassAttribute(get, set, delete))

	# Instrument the persisted fields declared by one ontology class.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_fields(installer, cls):
		for name, _ in cls._.items():
			installer._install_property(cls, name, True)

	# Include fields published after read tracking has already begun.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_field_publication(installer):
		meta     = o.TMeta
		name     = '__publish_field__'
		original = meta.__dict__[name]

		def publish(cls, field_name, field):
			original(cls, field_name, field)
			with installer._lock:
				if installer._active_count > 0:
					installer._install_property(cls, field_name, True)

		installer._install_interceptor(meta, name, publish)

	# Capture dictionary membership without observing the key index twice.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_dict_membership(installer):
		cls      = o.Dict
		name     = '__contains__'
		original = cls.__dict__[name]

		def contains(instance, key):
			result = original(instance, key)
			installer._record_reads(instance.id)

			return result

		installer._install_interceptor(cls, name, contains)

	# Observe public data conversion rather than internal garbage traversals.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_public_data_read(installer, name):
		cls      = o.T
		original = cls.__dict__[name]

		def convert(instance, *args, **kwargs):
			installer._record_reads(instance.id)
			return original(instance, *args, **kwargs)

		installer._install_interceptor(cls, name, convert)

	# Observe each entity serialized, including nested and empty objects.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_serialization_read(installer):
		cls      = o.Serializer
		name     = '_serialize_instance'
		original = cls.__dict__[name]

		def serialize(serializer_cls, instance, context):
			installer._record_reads(instance.id)
			return original.__func__(serializer_cls, instance, context)

		installer._install_interceptor(cls, name, classmethod(serialize))

	# Observe each persistent node rendered by the public tree operation.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_tree_read(installer):
		cls      = o.Tree
		name     = '_render_node'
		original = cls.__dict__[name]

		def render(tree, node, *args, **kwargs):
			if isinstance(node, o.T):
				installer._record_reads(node.id)
			return original(tree, node, *args, **kwargs)

		installer._install_interceptor(cls, name, render)

	# Observe class membership, including enumerations that yield no results.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_class_enumeration_read(installer):
		cls                 = o.TMeta
		original_instances  = cls.__dict__['__instances__']
		original_subclasses = cls.__dict__['__subclasses__']

		def instances(owner):
			installer._record_reads(owner.id)
			yield from original_instances(owner)

		def subclasses(owner):
			result = original_subclasses(owner)
			installer._record_reads(owner.id)
			return result

		installer._install_interceptor(cls, '__instances__', instances)
		installer._install_interceptor(cls, '__subclasses__', subclasses)

	# Observe existence checks without altering their results.
	# An absent entity has no live object, so track its prospective identity.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_existence_read(installer):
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

			installer._record_reads(entity_id)
			return result

		installer._install_interceptor(cls, name, exists)

	# Add read-side descriptors only while at least one scope needs reads.
	# ----------------------------------------------------------------------
	@classmethod
	def _install_reads(installer):
		installer._install_field_publication()

		for entity_id, entity in tuple(o.services.Cache.entities.items()):
			if isinstance(entity_id, int) and isinstance(entity, type):
				if issubclass(entity, o.T):
					installer._install_fields(entity)

		for cls in (o.List, o.Dict):
			installer._install_property(cls, '__items__', False)

		installer._install_dict_membership()
		installer._install_public_data_read('to_data')
		installer._install_public_data_read('to_data_shallow')
		installer._install_serialization_read()
		installer._install_tree_read()
		installer._install_class_enumeration_read()
		installer._install_existence_read()

	# Restore original descriptors after the last read scope closes.
	# ----------------------------------------------------------------------
	@classmethod
	def _uninstall(installer):
		for (cls, name), original in reversed(tuple(installer._saved_reads.items())):
			if original is UNDEFINED:
				type.__delattr__(cls, name)
			else:
				type.__setattr__(cls, name, original)

		installer._saved_reads.clear()

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Install read interceptors once for overlapping scopes.
	# ----------------------------------------------------------------------
	@classmethod
	def install(installer, record):
		with installer._lock:
			if installer._active_count == 0:
				installer._record_reads = record

				try:
					installer._install_reads()
				except BaseException:
					installer._uninstall()
					raise

			installer._active_count += 1

	# Restore original class behavior after the last observer exits.
	# Retain the callable for reads already executing an old descriptor.
	# ----------------------------------------------------------------------
	@classmethod
	def uninstall(installer):
		with installer._lock:
			installer._active_count -= 1

			if installer._active_count == 0:
				installer._uninstall()
