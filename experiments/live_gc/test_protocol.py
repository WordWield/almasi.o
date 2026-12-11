# ==============================================================================
# TEST LIVE GC PROTOCOL
# ==============================================================================
# PURPOSE:
# Exercise the proposed maintenance boundaries with native O, independent
# processes, OS locks and LMDB without enabling experimental GC in the runtime.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Deterministic experiment orchestration and acceptance assertions.
# Delegates: Graph collection to Collector and process lifetime to the OS.
# ==============================================================================

import fcntl
import multiprocessing
import os
import tempfile
import unittest
import weakref

from types import SimpleNamespace

from almasi import o

from collector import Collector


class TestProtocol(unittest.TestCase):

	_TIMEOUT = 30  # Maximum wait for one independent process checkpoint.

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Start an independent interpreter and retain an unrooted native O object.
	# ----------------------------------------------------------------------
	@staticmethod
	def _serve(directory, connection):
		type(o).__app__ = SimpleNamespace(__lib_path__=directory)
		o.start(path=os.path.join(directory, 'ontology'))

		with open(os.path.join(directory, 'peer.lock'), 'a+b') as lifetime:
			fcntl.flock(lifetime, fcntl.LOCK_EX)

			with open(os.path.join(directory, 'gate.lock'), 'a+b') as gate:
				fcntl.flock(gate, fcntl.LOCK_SH)

				items = o.V.gc_list
				live  = o.Dict({'value': 7})

				assert len(items) == 1
				stale_snapshot = items.__items__
				connection.send(live.id)

				# Cache the old identity without materializing its wrapper.
				# ----------------------------------------------------------
				stale_id = connection.recv()
				assert o.services.Id.has(stale_id)
				connection.send('cached')

				assert connection.recv() == 'pause'
				fcntl.flock(gate, fcntl.LOCK_UN)
				connection.send('paused')

				assert connection.recv() == 'roots'
				connection.send(Collector.compact())

				assert connection.recv() == 'refresh'
				o.services.Id.zone.cache.clear()
				o.services.Cache.invalidate_all()

				assert o.services.Id.has(stale_id)
				assert stale_id in stale_snapshot
				assert len(items) == 0
				assert live['value'] == 7
				assert o.services.Entity.get(live.id) is live
				connection.send('refreshed')

				assert connection.recv() == 'resume'
				fcntl.flock(gate, fcntl.LOCK_SH)
				items.append(9)
				connection.send('active')

				# The parent kills this live participant while it owns locks.
				# ----------------------------------------------------------
				connection.recv()

	# Publish and detach an object, then retain it until this process is killed.
	# ----------------------------------------------------------------------
	@staticmethod
	def _hold_detached(directory, connection):
		type(o).__app__ = SimpleNamespace(__lib_path__=directory)
		o.start(path=os.path.join(directory, 'ontology'))

		node = o.Dict({})
		o.V.gc_detached = node
		del o.V.gc_detached

		connection.send(node.__proto__)
		connection.recv()

	# Check the first opener after every previous member has terminated.
	# ----------------------------------------------------------------------
	@staticmethod
	def _check_reopen(directory, connection, proto):
		type(o).__app__ = SimpleNamespace(__lib_path__=directory)
		o.start(path=os.path.join(directory, 'ontology'))

		connection.send(o.services.Memory.has(proto))

	# Begin an uncommitted native O transaction and wait for process death.
	# ----------------------------------------------------------------------
	@staticmethod
	def _interrupt_sweep(directory, connection):
		type(o).__app__ = SimpleNamespace(__lib_path__=directory)
		o.start(path=os.path.join(directory, 'ontology'))

		with o.services.Memory.write() as memory:
			memory.unset('experiment/rollback', 0)
			connection.send('uncommitted')
			connection.recv()

	# Receive one checkpoint without allowing a failed child to hang CI.
	# ----------------------------------------------------------------------
	def _receive(self, connection):
		self.assertTrue(connection.poll(self._TIMEOUT), 'Missing process checkpoint')
		return connection.recv()

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Verify cache compaction, live roots, stale IDs, cycles and process death.
	# ----------------------------------------------------------------------
	def test_native_live_collection(self):
		with tempfile.TemporaryDirectory(prefix='o_live_gc_') as directory:
			type(o).__app__ = SimpleNamespace(__lib_path__=directory)
			o.start(path=os.path.join(directory, 'ontology'))

			o.V.gc_list = o.List([o.Dict({'stale': 1})])
			o.V.gc_dict = o.Dict({'key': 11})

			stale_id = o.V.gc_list[0].id
			contents = o.services.Memory.get(f'{o.V.gc_dict.__proto__}.__items__')
			key_id   = int.from_bytes(contents[:8], 'little')

			first  = o.List([])
			second = o.List([first])
			first.append(second)

			cycle_ids = {first.id, second.id}
			selection = o.Selection(first)
			cache     = o.services.Cache.entities
			live      = o.Dict({'local': 3})
			reference = weakref.ref(live)

			del first, second

			Node  = o.T.extend('GcCycleNode', child=o.F(o.T, default=None))
			left  = Node()
			right = Node()

			left.child  = right
			right.child = left

			python_cycle_ids = {left.id, right.id}
			python_cycle     = (weakref.ref(left), weakref.ref(right))

			del left, right

			detached = o.Dict({'held': 5})
			o.V.gc_detached = detached
			del o.V.gc_detached

			context           = multiprocessing.get_context('spawn')
			connection, child = context.Pipe()
			process           = context.Process(target=self._serve, args=(directory, child))

			process.start()
			child.close()

			try:
				remote_id = self._receive(connection)

				# Opening another O process must not collect a live detached instance.
				# --------------------------------------------------------------
				self.assertTrue(o.services.Memory.has(detached.__proto__))
				self.assertEqual(detached['held'], 5)

				connection.send(stale_id)
				self.assertEqual(self._receive(connection), 'cached')

				del o.V.gc_list[0]

				with open(os.path.join(directory, 'gate.lock'), 'a+b') as gate:
					with self.assertRaises(BlockingIOError):
						fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)

					connection.send('pause')
					self.assertEqual(self._receive(connection), 'paused')
					fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)

					with open(os.path.join(directory, 'peer.lock'), 'a+b') as lifetime:
						with self.assertRaises(BlockingIOError):
							fcntl.flock(lifetime, fcntl.LOCK_EX | fcntl.LOCK_NB)

					connection.send('roots')
					roots   = self._receive(connection) | Collector.compact()
					removed = Collector.collect(roots)

					self.assertIs(o.services.Cache.entities, cache)
					self.assertIs(reference(), live)
					self.assertIs(o.services.Entity.get(live.id), live)
					self.assertIs(cache[live.__proto__], live)
					self.assertTrue(python_cycle_ids <= removed)
					self.assertTrue(all(reference() is None for reference in python_cycle))
					self.assertNotIn(detached.id, removed)
					self.assertIn(remote_id, roots)
					self.assertNotIn(remote_id, removed)
					self.assertNotIn(live.id, removed)
					self.assertNotIn(key_id, removed)
					self.assertTrue(o.services.Id.has(key_id))
					self.assertTrue(cycle_ids.isdisjoint(removed))
					self.assertNotIn(stale_id, removed)
					self.assertTrue(o.services.Id.has(stale_id))
					self.assertIn(next(iter(selection)).id, cycle_ids)
					del selection

					connection.send('refresh')
					self.assertEqual(self._receive(connection), 'refreshed')

					fcntl.flock(gate, fcntl.LOCK_UN)
					connection.send('resume')
					self.assertEqual(self._receive(connection), 'active')

					with self.assertRaises(BlockingIOError):
						fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)

					process.kill()
					process.join(self._TIMEOUT)
					self.assertFalse(process.is_alive())

					fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)

					with open(os.path.join(directory, 'peer.lock'), 'a+b') as lifetime:
						fcntl.flock(lifetime, fcntl.LOCK_EX | fcntl.LOCK_NB)

					o.services.Id.zone.cache.clear()
					o.services.Cache.invalidate_all()

					removed = Collector.collect(Collector.compact())

					# A killed process leaves conservative positive membership until exclusive startup.
					self.assertNotIn(remote_id, removed)
					self.assertTrue(o.services.Memory.get(f'garbage/counts/{remote_id}') > 0)
					self.assertTrue(o.services.Id.has(remote_id))
					self.assertTrue(cycle_ids <= removed)
					# The crashed peer's outstanding snapshot stays protected until exclusive startup.
					self.assertTrue(o.services.Id.has(stale_id))
					self.assertTrue(any(
						stale_id in ids for _, ids in o.services.Memory.items('garbage/retained/')
					))
					self.assertEqual(list(o.V.gc_list), [9])
					self.assertEqual(live['local'], 3)
					self.assertEqual(o.V.gc_dict['key'], 11)

				# Confirm atomic recovery if the collector itself dies mid-write.
				# --------------------------------------------------------------
				o.services.Memory.set('experiment/rollback', 'survives', 0)
				rollback, child = context.Pipe()
				interrupted     = context.Process(target=self._interrupt_sweep, args=(directory, child))

				interrupted.start()
				child.close()

				try:
					self.assertEqual(self._receive(rollback), 'uncommitted')
					interrupted.kill()
					interrupted.join(self._TIMEOUT)
					self.assertFalse(interrupted.is_alive())
					self.assertEqual(o.services.Memory.get('experiment/rollback'), 'survives')
				finally:
					if interrupted.is_alive():
						interrupted.kill()
						interrupted.join()

					rollback.close()
			finally:
				if process.is_alive():
					process.kill()
					process.join()

				connection.close()

	# Verify that a dead final member cannot suppress the next startup sweep.
	# ----------------------------------------------------------------------
	def test_startup_after_last_member_dies(self):
		with tempfile.TemporaryDirectory(prefix='o_gc_membership_') as directory:
			context           = multiprocessing.get_context('spawn')
			connection, child = context.Pipe()
			owner             = context.Process(target=self._hold_detached, args=(directory, child))

			owner.start()
			child.close()

			try:
				proto = self._receive(connection)
				owner.kill()
				owner.join(self._TIMEOUT)
				self.assertFalse(owner.is_alive())
			finally:
				if owner.is_alive():
					owner.kill()
					owner.join()

				connection.close()

			connection, child = context.Pipe()
			reopened          = context.Process(target=self._check_reopen, args=(directory, child, proto))

			reopened.start()
			child.close()

			try:
				self.assertFalse(self._receive(connection))
				reopened.join(self._TIMEOUT)
				self.assertEqual(reopened.exitcode, 0)
			finally:
				if reopened.is_alive():
					reopened.kill()
					reopened.join()

				connection.close()
