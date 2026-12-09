# ==============================================================================
# MONITOR SERVICE
# ==============================================================================
# PURPOSE:
# Observe ontology storage and process pressure without instrumenting O calls.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Shared read-only sampling and subscriber scheduling.
# Delegates: Storage statistics to LMDB and process statistics to the OS.
# ==============================================================================

import logging
import os
import resource
import subprocess
import sys
import time

from threading import Condition, Thread

from almasi import o


class Monitor(o.Singleton):

	_condition     = Condition()  # Protect subscriber scheduling, never O operations.
	_subscriptions = None         # Per-service callback deadlines and periods.
	_thread        = None         # Worker exists only while subscriptions remain.

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Observe existing counters and sizes without materializing O instances.
	# ----------------------------------------------------------------------
	@staticmethod
	def _sample() -> dict:
		started = time.monotonic()
		cpu     = time.thread_time()
		memory  = o.services.Memory

		with memory.env.begin() as transaction:
			stats = transaction.stat()
			txid  = transaction.id()

		info  = memory.env.info()
		store = os.stat(os.path.join(memory.path, 'data.mdb'))
		usage = resource.getrusage(resource.RUSAGE_SELF)

		rss = subprocess.check_output(
			['ps', '-o', 'rss=', '-p', str(os.getpid())],
			text=True,
			timeout=5
		)

		peak = usage.ru_maxrss if sys.platform == 'darwin' else usage.ru_maxrss * 1024

		return {
			'time_seconds'              : started,
			'transaction_id'            : txid,
			'storage_entries'           : stats['entries'],
			'storage_page_bytes'        : stats['psize'],
			'storage_btree_bytes'       : stats['psize'] * (
				stats['branch_pages'] + stats['leaf_pages'] + stats['overflow_pages']
			),
			'storage_file_bytes'        : store.st_size,
			'storage_allocated_bytes'   : store.st_blocks * 512,
			'storage_map_limit_bytes'   : info['map_size'],
			'storage_last_page'         : info['last_pgno'],
			'reader_slots_highwater'    : info['num_readers'],
			'cache_aliases'             : len(o.services.Cache.entities),
			'process_rss_bytes'         : int(rss.strip()) * 1024,
			'process_peak_rss_bytes'    : peak,
			'process_cpu_seconds'       : usage.ru_utime + usage.ru_stime,
			'process_input_blocks'      : usage.ru_inblock,
			'process_output_blocks'     : usage.ru_oublock,
			'process_minor_faults'      : usage.ru_minflt,
			'process_major_faults'      : usage.ru_majflt,
			'monitor_thread_cpu_seconds': time.thread_time() - cpu,
			'monitor_sample_seconds'    : time.monotonic() - started,
		}

	# Deliver one shared observation to all subscribers whose deadlines are due.
	# ----------------------------------------------------------------------
	def _run(self):
		previous = None
		active   = True

		while active:
			with self._condition:
				while self._subscriptions:
					now      = time.monotonic()
					deadline = min(entry[1] for entry in self._subscriptions.values())

					if deadline <= now:
						break

					self._condition.wait(deadline - now)

				active = bool(self._subscriptions)

				if active:
					due = [
						(callback, entry)
						for callback, entry in self._subscriptions.items()
						if entry[1] <= now
					]

					for callback, entry in due:
						self._subscriptions[callback] = (entry[0], now + entry[0])

					due = [(callback, self._subscriptions[callback]) for callback, _ in due]
				else:
					self._thread = None

			if active:
				try:
					sample = self._sample()
				except Exception:
					logging.exception('Ontology monitor sampling failed')
				else:
					rate = None

					if previous is not None:
						elapsed = sample['time_seconds'] - previous['time_seconds']

						if elapsed > 0:
							rate = (sample['transaction_id'] - previous['transaction_id']) / elapsed

					sample['committed_write_transactions_per_second'] = rate
					previous = sample

					for callback, entry in due:
						with self._condition:
							admitted = self._subscriptions.get(callback) is entry

						if admitted:
							try:
								callback(sample.copy())
							except Exception:
								logging.exception('Ontology monitor subscriber failed')

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Schedule periodic observations after ontology startup.
	# The same callback replaces its previous schedule.
	# ----------------------------------------------------------------------
	def subscribe(
		self,
		callback,                 # Synchronous callable receiving a fresh metrics dict.
		frequency: int = 1000     # Positive period in milliseconds.
	) -> None:
		if callable(callback):
			if type(frequency) is int and frequency > 0:
				with self._condition:
					if self._subscriptions is None:
						self._subscriptions = {}

					self._subscriptions[callback] = (frequency / 1000, time.monotonic())

					if self._thread is None:
						self._thread = Thread(target=self._run, daemon=True, name='O Monitor')
						self._thread.start()

					self._condition.notify()
			else:
				raise ValueError('Monitor frequency must be a positive integer in milliseconds')
		else:
			raise TypeError('Monitor callback must be callable')

	# Cancel future deliveries; a callback already admitted may finish.
	# ----------------------------------------------------------------------
	def unsubscribe(
		self,
		callback  # Previously subscribed callable.
	) -> None:
		with self._condition:
			if self._subscriptions is not None:
				self._subscriptions.pop(callback, None)
				self._condition.notify()
