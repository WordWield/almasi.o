# ==============================================================================
# TEST TRANSACTION OWNERSHIP
# ==============================================================================
# PURPOSE:
# Establish whether a native LMDB writer survives application-data rollback
# and can commit the still-required cache membership without a second writer.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Isolated native transaction evidence and paired cost measurements.
# Delegates: Storage, writer exclusion and rollback to the installed LMDB.
# ==============================================================================

import select
import statistics
import subprocess
import sys
import tempfile
import time
import unittest

import lmdb


class TestTransactionOwnership(unittest.TestCase):

	_RECORD       = b'record/existing'          # Committed record retained on abort.
	_COUNT        = b'garbage/counts/existing'    # Membership of the existing record.
	_BORN         = b'record/born'              # Record which must vanish on abort.
	_BORN_COUNT   = b'garbage/counts/born'        # Membership which vanishes with birth.
	_ORIGINAL     = b'original'                 # Committed application value.
	_CHANGED      = b'changed'                  # Uncommitted application value.
	_ZERO         = b'0'                        # No registered membership.
	_ONE          = b'1'                        # One retained membership.
	_TIMEOUT      = 15                          # Bound independent process lifetime.
	_BLOCK_WINDOW = 0.1                         # Probe blocked writer while parent lives.
	_ROUNDS       = 5                           # Alternate measurement order.
	_BATCHES      = 128                         # Actual commits per timing sample.
	_WIDTHS       = (1, 16)                     # Single-row and multi-row writer work.
	_PEER         = '''
import sys

import lmdb

with lmdb.open(sys.argv[1], sync=False) as env:
	print('ready', flush=True)

	with env.begin(write=True) as writer:
		assert writer.get(b'record/existing') == b'original'
		assert writer.get(b'garbage/counts/existing') == b'1'
		assert writer.get(b'record/born') is None
		assert writer.get(b'garbage/counts/born') is None
		print('protected', flush=True)
'''  # Independent writer simulates the deletion decision after rollback.

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Abort application changes without exposing an unprotected old record.
	# ----------------------------------------------------------------------
	def test_parent_retains_writer(self):
		with tempfile.TemporaryDirectory(prefix='o_lmdb_ownership_') as directory:
			with lmdb.open(directory, sync=False) as env:
				with env.begin(write=True) as writer:
					writer.put(self._RECORD, self._ORIGINAL)
					writer.put(self._COUNT,  self._ZERO)

				before = env.info()['last_txnid']
				peer   = None

				try:
					with env.begin(write=True) as parent:
						child = env.begin(write=True, parent=parent)

						try:
							child.put(self._RECORD,     self._CHANGED)
							child.put(self._COUNT,      self._ONE)
							child.put(self._BORN,       self._CHANGED)
							child.put(self._BORN_COUNT, self._ONE)

							peer = subprocess.Popen(
								[sys.executable, '-u', '-c', self._PEER, directory],
								stdout = subprocess.PIPE,
								stderr = subprocess.PIPE,
								text   = True,
							)
							self.assertTrue(select.select([peer.stdout], [], [], self._TIMEOUT)[0])
							self.assertEqual(peer.stdout.readline().strip(), 'ready')
						finally:
							child.abort()

						self.assertEqual(parent.get(self._RECORD), self._ORIGINAL)
						self.assertEqual(parent.get(self._COUNT),  self._ZERO)
						self.assertIsNone(parent.get(self._BORN))
						self.assertIsNone(parent.get(self._BORN_COUNT))

						# The parent still owns the writer after child abort.
						# --------------------------------------------------------------
						self.assertFalse(select.select([peer.stdout], [], [], self._BLOCK_WINDOW)[0])
						self.assertEqual(env.info()['last_txnid'], before)
						parent.put(self._COUNT, self._ONE)

					out, err = peer.communicate(timeout=self._TIMEOUT)

					self.assertEqual(peer.returncode, 0, err)
					self.assertEqual(out.strip(), 'protected')
					self.assertEqual(env.info()['last_txnid'], before + 1)
				finally:
					if peer is not None:
						if peer.poll() is None:
							peer.kill()

						peer.communicate(timeout=self._TIMEOUT)

				# Successful child and parent commit are also one durable commit.
				# --------------------------------------------------------------
				before = env.info()['last_txnid']

				with env.begin(write=True) as parent:
					with env.begin(write=True, parent=parent) as child:
						child.put(self._RECORD,     self._CHANGED)
						child.put(self._BORN,       self._ORIGINAL)
						child.put(self._BORN_COUNT, self._ONE)

					self.assertEqual(parent.get(self._BORN_COUNT), self._ONE)
					self.assertEqual(env.info()['last_txnid'], before)

				self.assertEqual(env.info()['last_txnid'], before + 1)

				with env.begin() as reader:
					self.assertEqual(reader.get(self._RECORD), self._CHANGED)
					self.assertEqual(reader.get(self._COUNT),  self._ONE)
					self.assertEqual(reader.get(self._BORN_COUNT), self._ONE)

				print('Native ownership: child abort retains writer; count repaired before peer; one commit on either outcome')

	# Measure the unavoidable native child transaction overhead independently.
	# ----------------------------------------------------------------------
	def test_parent_transaction_cost(self):
		with tempfile.TemporaryDirectory(prefix='o_lmdb_transaction_cost_') as directory:
			with lmdb.open(directory, sync=False) as env:
				for width in self._WIDTHS:
					keys    = [str(index).encode('ascii') for index in range(width)]
					samples = {'flat': [], 'nested': []}

					for round_index in range(self._ROUNDS):
						modes = tuple(samples)
						order = modes if round_index % 2 == 0 else tuple(reversed(modes))

						for mode in order:
							before  = env.info()['last_txnid']
							started = time.perf_counter_ns()

							for index in range(self._BATCHES):
								value = str((round_index, mode, index)).encode('ascii')

								with env.begin(write=True) as writer:
									if mode == 'nested':
										with env.begin(write=True, parent=writer) as child:
											for key in keys:
												child.put(key, value)
									else:
										for key in keys:
											writer.put(key, value)

							samples[mode].append((time.perf_counter_ns() - started) / self._BATCHES / 1000)
							self.assertEqual(env.info()['last_txnid'], before + self._BATCHES)

					flat   = statistics.median(samples['flat'])
					nested = statistics.median(samples['nested'])
					print(f'Native parent cost ({width} rows): {flat:.3f} -> {nested:.3f} us/commit; delta {nested - flat:+.3f} us; {(nested / flat - 1) * 100:+.1f}%')
