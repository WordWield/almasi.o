# ==============================================================================
# MONITOR EXPERIMENT
# ==============================================================================
# PURPOSE:
# Observe ontology storage and process pressure without instrumenting O calls.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Read-only sampling and the latest observation.
# Delegates: Storage statistics to LMDB and process statistics to the OS.
# ==============================================================================

import os
import resource
import subprocess
import sys
import time

from threading import Event

from almasi import o


class Monitor:

	latest = None  # Latest completed observation; no retained sample history.

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Observe existing counters and sizes without materializing O instances.
	# ----------------------------------------------------------------------
	@staticmethod
	def sample() -> dict:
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

	# Sample on an independent thread until the caller ends the observation.
	# ----------------------------------------------------------------------
	def run(
		self,
		stop     : Event,  # Caller-owned lifetime of the observation.
		interval : float   # Seconds to wait between completed samples.
	) -> None:
		while not stop.is_set():
			self.latest = self.sample()
			stop.wait(interval)
