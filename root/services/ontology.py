# ==============================================================================
# ONTOLOGY SERVICE
# ==============================================================================
# PURPOSE:
# Start persistent O databases at application-owned or explicit shared paths.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Ontology path selection, process membership and service startup.
# Delegates: Storage to Memory and multiprocess notifications to Transport.
# ==============================================================================

import atexit
import fcntl
import os

from threading import Lock

from almasi import o


class Ontology(o.Singleton):

	_start_lock = Lock()  # Serialize startup claims within this ontology.
	_started    = False   # A claimed startup cannot be repeated, even after failure.
	_lifetime   = None    # Open membership lock retained until process termination.

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Require a single safe directory name for each ontology.
	# ----------------------------------------------------------------------
	def _is_valid_fork_name(self, name):
		return (
			isinstance(name, str)
			and name not in ('', '.', '..')
			and os.path.basename(name) == name
			and '\\' not in name
		)

	# Initialize storage while excluding other startup claims for this path.
	# ----------------------------------------------------------------------
	def _join_storage(self, tree_mode):
		path = o.services.Memory.path

		with open(os.path.join(path, 'admission.lock'), 'a+b') as admission:
			fcntl.flock(admission, fcntl.LOCK_EX)

			self._lifetime = open(os.path.join(path, 'lifetime.lock'), 'a+b')

			try:
				fcntl.flock(self._lifetime, fcntl.LOCK_EX | fcntl.LOCK_NB)
			except BlockingIOError:
				fcntl.flock(self._lifetime, fcntl.LOCK_SH)
				first = False
			else:
				first = True

			try:
				self._initialize_storage(tree_mode)

				if first:
					with o.services.Memory.write() as memory:
						memory.unset_all('garbage/', ())
						memory.unset_all('cache/counts/', ())
						o.services.Garbage.collect(set())
			finally:
				# Admission excludes peers during the exclusive-to-shared transition.
				# --------------------------------------------------------------
				if first:
					fcntl.flock(self._lifetime, fcntl.LOCK_SH)

	# Restore the ontology topology and storage services before loading classes.
	# ----------------------------------------------------------------------
	def _initialize_storage(self, tree_mode):
		with o.services.Memory.read() as memory:
			has_mode   = memory.has('system/tree_mode')
			saved_mode = memory.get('system/tree_mode') if has_mode else None
			has_data   = next(memory.keys(), None) is not None

		if not has_mode:
			saved_mode = False if has_data or tree_mode is None else tree_mode

		if type(saved_mode) is not bool:
			raise ValueError('Invalid stored tree mode')

		if tree_mode is None or tree_mode == saved_mode:
			if not has_mode:
				o.services.Memory.set('system/tree_mode', saved_mode, None)
		else:
			raise ValueError('Tree mode does not match the existing ontology')

		o.TREE_MODE = saved_mode

		o.services.Id.initialize()
		o.services.Route.initialize()

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Allocate an isolated runtime namespace without opening its LMDB.
	# ----------------------------------------------------------------------
	def fork(self, name):
		if not self._is_valid_fork_name(name):
			raise ValueError(f'Invalid ontology name: {name}')

		library = o.__dict__.get('__fork_source__', o)

		try:
			result = library[name]
		except KeyError:
			result       = type(library).fork(library, name)
			result.start = result.services.Ontology.start
			result.fork  = result.services.Ontology.fork

		return result

	# Open one explicit ontology path or the application's default directory.
	# sync=False favors throughput; multiprocess=True enables IPC.
	# An absolute path lets independent applications share one O database.
	# ----------------------------------------------------------------------
	def start(
		self,
		sync         : bool        = False,  # Flush LMDB commits for crash durability.
		tree_mode    : bool | None = None,   # Select or restore the stored topology.
		multiprocess : bool        = False,  # Enable host-local change delivery.
		path         : str | None  = None    # Absolute store path or application default.
	):
		with self._start_lock:
			if not self._started:
				self._started = True
			else:
				raise RuntimeError('Ontology startup can only be attempted once')

		app = o.__app__
		if app is None:
			raise RuntimeError('O requires an active Almasi application before start()')

		if path is None:
			name       = o.__dict__.get('__fork_name__', 'default')
			o.DATA_DIR = os.path.join(app.__lib_path__, 'ontology', name)
		elif isinstance(path, str) and path and os.path.isabs(os.path.expanduser(path)):
			o.DATA_DIR = os.path.realpath(os.path.expanduser(path))
		else:
			raise ValueError('Ontology path must be an absolute directory path')

		if tree_mode is not None and type(tree_mode) is not bool:
			raise TypeError('tree_mode must be bool or None')

		if type(multiprocess) is not bool:
			raise TypeError('multiprocess must be bool')

		o.services.Cache.initialize()
		o.services.ObjectChangeQueue.initialize()
		o.services.Memory.initialize(sync=sync)

		self._join_storage(tree_mode)

		# Test carriers change the shared Tester class and stay outside fork startup.
		# ----------------------------------------------------------------------
		for item in o:
			if not item.is_directory() and item.get_name() not in ('test.py', 'tester.py'):
				item.load()

		o.services.Entity.ensure_value()
		o.__cached_names__.add('V')

		if multiprocess:
			o.services.Transport.initialize(path=o.services.Memory.path)
			atexit.register(o.services.ObjectChangeQueue.__flush__)
