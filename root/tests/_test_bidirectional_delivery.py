# ==============================================================================
# BIDIRECTIONAL DELIVERY MEASUREMENT
# ==============================================================================
# PURPOSE:
# Measure simultaneous writers and receivers across a shared ontology.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Isolated workload and measurement.
# Delegates: Persistence, batching and delivery to the actual runtime.
# ==============================================================================

import json
import os
import select
import statistics
import subprocess
import sys
import tempfile
import threading
import time

from types import SimpleNamespace

from almasi import a, o


COUNT   = 10000
STEP    = 100
BASE    = 1 << 60
TIMEOUT = 30


class DeliveryMeasurement:

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Observe independently identifiable commits from both writers.
	# ----------------------------------------------------------------------
	def __init__(
		self,
		side  # Index of this independent runtime, zero or one.
	):
		self._side    = side
		self._own     = BASE + side * COUNT
		self._other   = BASE + (1 - side) * COUNT
		self._watched = set(range(self._own, self._own + COUNT)) | set(range(self._other, self._other + COUNT))
		self._resource = a.Resource(self._watched)
		self._seen     = set()
		self._arrivals = {}
		self._commits  = {}
		self._callbacks = 0
		self._done      = threading.Event()
		self._submit    = o.services.Memory.submit_changes

		self._resource.subscribe(self._receive)

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Record latency at the committed publication boundary, before queueing.
	# ----------------------------------------------------------------------
	def _record_commit(self, changes, **origin):
		for identifier in changes:
			if (identifier - self._own + 1) % STEP == 0:
				self._commits[identifier] = time.perf_counter_ns()

		self._submit(changes, **origin)

	# Verify every identity reaches its observer and sample callback arrival.
	# ----------------------------------------------------------------------
	def _receive(self, changes):
		arrived = time.perf_counter_ns()
		self._callbacks += 1
		self._seen.update(changes)

		for identifier in changes:
			if (identifier - BASE + 1) % STEP == 0:
				self._arrivals.setdefault(identifier, arrived)

		if self._watched == self._seen:
			self._done.set()

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Sustain overlapping real commits and await both directions of delivery.
	# ----------------------------------------------------------------------
	def run(self):
		memory = o.services.Memory
		memory.submit_changes = self._record_commit

		started     = time.perf_counter_ns()
		cpu         = time.thread_time_ns()
		process_cpu = time.process_time_ns()

		for index in range(COUNT):
			memory.set(f'dual/{self._side}/{index % STEP}', index, self._own + index)

			if index % 500 == 499:
				time.sleep(0.01)

		write_end    = time.perf_counter_ns()
		producer_cpu = time.thread_time_ns() - cpu

		assert self._done.wait(TIMEOUT), 'Missing bidirectional callbacks'
		finished = time.perf_counter_ns()

		assert memory.get(f'dual/{1 - self._side}/{STEP - 1}') == COUNT - 1
		assert len(self._commits) == COUNT // STEP
		self._resource.unsubscribe()

		return {
			'producer_cpu_ms'  : producer_cpu / 1e6,
			'producer_wall_ms' : (write_end - started) / 1e6,
			'complete_wall_ms' : (finished - started) / 1e6,
			'process_cpu_ms'   : (time.process_time_ns() - process_cpu) / 1e6,
			'callbacks'        : self._callbacks,
			'commits'          : self._commits,
			'arrivals'         : self._arrivals,
		}


# Start the runtime before the synchronized workload.
# ------------------------------------------------------------------------------
def start(directory, side):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start(multiprocess=True)
	o.services.ObjectChangeQueue._queue.flush()
	return DeliveryMeasurement(side)


# Compare both actual producers after both directions finish.
# ------------------------------------------------------------------------------
def measure():
	with tempfile.TemporaryDirectory(prefix='o-dual-', dir='/tmp') as directory:
		os.environ['O_TRANSPORT_DIR'] = os.path.join(directory, 'ipc')
		probe = start(directory, 0)
		peer  = subprocess.Popen(
			[sys.executable, os.path.abspath(__file__), directory],
			stdin  = subprocess.PIPE,
			stdout = subprocess.PIPE,
			stderr = subprocess.PIPE,
			text   = True
		)

		try:
			ready, _, _ = select.select([peer.stdout], [], [], TIMEOUT)
			assert ready and peer.stdout.readline().strip() == 'READY'
			peer.stdin.write('GO\n')
			peer.stdin.flush()
			first = probe.run()
			stdout, stderr = peer.communicate(timeout=TIMEOUT)
			assert peer.returncode == 0, stderr
			second = json.loads(stdout.strip().splitlines()[-1])
			second['arrivals'] = {int(key): value for key, value in second['arrivals'].items()}
			second['commits']  = {int(key): value for key, value in second['commits'].items()}

			latencies = sorted(
				(receiver['arrivals'][identifier] - stamp) / 1e6
				for sender, receiver in ((first, second), (second, first))
				for identifier, stamp in sender['commits'].items()
			)

			assert len(latencies) == 2 * COUNT // STEP and min(latencies) >= 0
			result = {
				'producer_cpu_ms'  : first['producer_cpu_ms'] + second['producer_cpu_ms'],
				'producer_wall_ms' : max(first['producer_wall_ms'], second['producer_wall_ms']),
				'complete_wall_ms' : max(first['complete_wall_ms'], second['complete_wall_ms']),
				'process_cpu_ms'   : first['process_cpu_ms'] + second['process_cpu_ms'],
				'callbacks'        : first['callbacks'] + second['callbacks'],
				'remote_p50_ms'    : statistics.median(latencies),
				'remote_p99_ms'    : latencies[(99 * len(latencies) + 99) // 100 - 1],
			}
		finally:
			if peer.poll() is None:
				peer.kill()
				peer.communicate()

	return result


if __name__ == '__main__':
	if len(sys.argv) > 1:
		probe = start(sys.argv[1], 1)
		print('READY', flush=True)
		assert sys.stdin.readline().strip() == 'GO'
		print(json.dumps(probe.run()), flush=True)
	else:
		print(json.dumps(measure()), flush=True)
