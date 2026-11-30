# ==============================================================================
# DELIVERY COST EXPERIMENT
# ==============================================================================
# PURPOSE:
# Measure real committed changes through the natural delivery window.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Measurement probes and isolated producer/peer lifetimes.
# Delegates: Persistence, coalescing, IPC and observation to the real runtime.
# ==============================================================================

import argparse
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


SIZE        = 10000
HOT_COUNT   = 32
SAMPLE_STEP = 100
OWNER_BASE  = 1 << 60
HOT_IDS     = set(range(OWNER_BASE, OWNER_BASE + HOT_COUNT))
PROBE_IDS   = set(range(OWNER_BASE + HOT_COUNT, OWNER_BASE + HOT_COUNT + SIZE // SAMPLE_STEP))
WATCHED     = HOT_IDS | PROBE_IDS
FINAL_ID    = max(PROBE_IDS)
TIMEOUT     = 30
MODES       = ('idle', 'local', 'ipc', 'local32')


class DeliveryProbe:

	# Capture complete worker deliveries without changing their behavior.
	# ----------------------------------------------------------------------
	def __init__(
		self,
		queue  # Real Core queue, drained before attaching measurement probes.
	):
		self._dispatch       = queue._dispatch
		self._on_change      = queue._on_change
		self.done            = threading.Event()
		self.worker_cpu_ns   = 0
		self.batch_count     = 0
		self.delivered_ids   = 0
		self.unique_ids      = set()
		self.finished_ns     = 0
		self.final_seen      = False
		self.unexpected      = False

		queue._dispatch  = self.measure_dispatch
		queue._on_change = self.measure_delivery

	# Time worker CPU across merging, notification, transport and callbacks.
	# ----------------------------------------------------------------------
	def measure_dispatch(
		self,
		first,  # First queued event.
		count   # Number of additional events in this dispatch.
	):
		started = time.thread_time_ns()

		self._dispatch(first, count)
		self.worker_cpu_ns += time.thread_time_ns() - started

		if self.final_seen:
			self.finished_ns = time.perf_counter_ns()
			self.done.set()

	# Count actual coalesced batches, including those with no subscribers.
	# ----------------------------------------------------------------------
	def measure_delivery(
		self,
		changes,  # IDs delivered by Core.
		group     # Local or remote origin.
	):
		self._on_change(changes, group)

		if changes is not None and changes <= WATCHED:
			self.batch_count   += 1
			self.delivered_ids += len(changes)
			self.unique_ids.update(changes)

			if FINAL_ID in changes:
				self.final_seen = True
		else:
			self.unexpected = True

	# Return only complete, verified observations of the measured workload.
	# ----------------------------------------------------------------------
	def result(self):
		assert self.done.wait(TIMEOUT), 'Final committed marker was not delivered'
		assert not self.unexpected, 'Unrelated or full invalidation in measured window'
		assert self.unique_ids == WATCHED, 'Missing changed IDs'

		return {
			'worker_cpu_ms' : self.worker_cpu_ns / 1e6,
			'batches'       : self.batch_count,
			'delivered_ids' : self.delivered_ids,
			'unique_ids'    : len(self.unique_ids),
			'finished_ns'   : self.finished_ns,
		}


class ObservationProbe:

	# Observe one independent Resource and sample first callback per probe ID.
	# ----------------------------------------------------------------------
	def __init__(self):
		self.arrivals  = {}
		self.calls     = 0
		self.id_count  = 0
		self.resource  = a.Resource(WATCHED)

		self.resource.subscribe(self.receive)

	# Record timestamps before any diagnostic accounting in the callback.
	# ----------------------------------------------------------------------
	def receive(
		self,
		changes  # Real Resource change mapping.
	):
		arrived = time.perf_counter_ns()

		self.calls    += 1
		self.id_count += len(changes)

		for identifier in changes.keys() & PROBE_IDS:
			self.arrivals.setdefault(identifier, arrived)

	# Check each subscriber independently rather than inferring delivery.
	# ----------------------------------------------------------------------
	def result(self):
		assert self.arrivals.keys() == PROBE_IDS, 'Missing probe callbacks'

		return {
			'calls'     : self.calls,
			'id_count'  : self.id_count,
			'arrivals'  : self.arrivals,
		}


class CommitProbe:

	# Timestamp unique sampled IDs at the existing post-commit submission boundary.
	# ----------------------------------------------------------------------
	def __init__(
		self,
		memory  # Actual Memory service.
	):
		self._submit = memory.submit_changes
		self.times   = {}
		self.count   = 0

		memory.submit_changes = self.submit

	# Delegate every real committed batch, preserving the runtime contract.
	# ----------------------------------------------------------------------
	def submit(
		self,
		changes,  # Committed ID batch.
		**origin  # Origin keyword supplied by either measured revision.
	):
		self.count += 1

		if self.count % SAMPLE_STEP == 0:
			self.times[changes[-1]] = time.perf_counter_ns()

		self._submit(changes, **origin)


# Open the same isolated store in producer and peer.
# ------------------------------------------------------------------------------
def start_runtime(directory, multiprocess):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start(multiprocess=multiprocess)
	o.services.ObjectChangeQueue._queue.flush()


# Preserve the normal receiver cache invalidation and Resource callback path.
# ------------------------------------------------------------------------------
def run_peer(directory):
	start_runtime(directory, True)

	observation = ObservationProbe()
	queue       = o.services.ObjectChangeQueue._queue
	probe       = DeliveryProbe(queue)
	started     = time.process_time_ns()

	print('READY', flush=True)

	result = probe.result()
	result['process_cpu_ms'] = (time.process_time_ns() - started) / 1e6
	result['observations']   = [observation.result()]

	# Verify the last stored value is visible in the independent O process.
	assert o.services.Memory.get(f'delivery/perf/{(SIZE - 1) % HOT_COUNT}') == SIZE - 1

	observation.resource.unsubscribe()
	print(json.dumps(result), flush=True)


# Wait for the real second process to register its Resource before writing.
# ------------------------------------------------------------------------------
def start_peer(directory):
	peer = subprocess.Popen(
		[sys.executable, os.path.abspath(__file__), '--peer', directory],
		stdout = subprocess.PIPE,
		stderr = subprocess.PIPE,
		text   = True,
	)

	try:
		ready, _, _ = select.select([peer.stdout], [], [], TIMEOUT)

		if ready and peer.stdout.readline().strip() == 'READY':
			result = peer
		else:
			raise RuntimeError('Peer did not become ready')
	except BaseException:
		peer.kill()
		_, errors = peer.communicate()
		raise RuntimeError(errors)

	return result


# Report percentiles for unique sampled commits, never fabricated per-write latency.
# ------------------------------------------------------------------------------
def summarize_latency(times, observations):
	latencies = sorted(
		(arrived - times[int(identifier)]) / 1e6
		for observation in observations
		for identifier, arrived in observation['arrivals'].items()
	)

	assert latencies and min(latencies) >= 0, 'Invalid cross-process timestamps'

	return {
		'p50' : statistics.median(latencies),
		'p95' : latencies[(95 * len(latencies) + 99) // 100 - 1],
		'p99' : latencies[(99 * len(latencies) + 99) // 100 - 1],
		'max' : max(latencies),
	}


# Measure the same real storage workload under each observation configuration.
# ------------------------------------------------------------------------------
def measure(mode):
	with tempfile.TemporaryDirectory(prefix='o-cost-', dir='/tmp') as directory:
		os.environ['O_TRANSPORT_DIR'] = os.path.join(directory, 'ipc')
		start_runtime(directory, mode == 'ipc')

		memory       = o.services.Memory
		queue        = o.services.ObjectChangeQueue._queue
		peer         = None
		observations = []

		try:
			if mode == 'ipc':
				peer = start_peer(directory)
				queue.flush()
			elif mode in ('local', 'local32'):
				observations = [ObservationProbe() for _ in range(32 if mode == 'local32' else 1)]

			work = []

			for index in range(SIZE):
				hot = index % HOT_COUNT
				ids = OWNER_BASE + hot

				if (index + 1) % SAMPLE_STEP == 0:
					ids = [ids, OWNER_BASE + HOT_COUNT + index // SAMPLE_STEP]

				work.append((f'delivery/perf/{hot}', index, ids))

			commit = CommitProbe(memory)
			probe  = DeliveryProbe(queue)

			started    = time.perf_counter_ns()
			proc_start = time.process_time_ns()
			cpu_start  = time.thread_time_ns()

			for key, value, ids in work:
				memory.set(key, value, ids)

			producer_cpu = time.thread_time_ns() - cpu_start
			write_end    = time.perf_counter_ns()
			local        = probe.result()
			process_cpu  = time.process_time_ns() - proc_start

			assert commit.count == SIZE and commit.times.keys() == PROBE_IDS

			if peer is not None:
				stdout, stderr = peer.communicate(timeout=TIMEOUT)

				if peer.returncode == 0:
					remote = json.loads(stdout.strip().splitlines()[-1])
					delivered = remote.pop('observations')
				else:
					raise RuntimeError(stderr)
			else:
				remote    = None
				delivered = [observation.result() for observation in observations]

			finished = max(local['finished_ns'], remote['finished_ns']) if remote else local['finished_ns']

			result = {
				'mode'             : mode,
				'commits'          : commit.count,
				'input_ids'        : SIZE + len(PROBE_IDS),
				'producer_wall_ms' : (write_end - started) / 1e6,
				'producer_cpu_ms'  : producer_cpu / 1e6,
				'process_cpu_ms'   : process_cpu / 1e6,
				'complete_wall_ms' : (finished - started) / 1e6,
				'drain_ms'         : (finished - write_end) / 1e6,
				'local'            : local,
				'remote'           : remote,
				'callbacks'        : sum(observation['calls'] for observation in delivered),
				'callback_ids'     : sum(observation['id_count'] for observation in delivered),
				'latency_ms'       : summarize_latency(commit.times, delivered) if delivered else None,
			}
		finally:
			if peer is not None and peer.poll() is None:
				peer.kill()
				peer.communicate()

			for observation in observations:
				observation.resource.unsubscribe()

			memory.env.close()

	return result


# Run each sample in a fresh process to isolate workers and registry lifetime.
# ------------------------------------------------------------------------------
def run_rounds(rounds):
	for index in range(rounds):
		order = MODES if index % 2 == 0 else tuple(reversed(MODES))

		for mode in order:
			completed = subprocess.run(
				[sys.executable, os.path.abspath(__file__), '--mode', mode],
				capture_output = True,
				text           = True,
				timeout        = 90,
			)

			if completed.returncode == 0:
				print('DELIVERY_SAMPLE', index, completed.stdout.strip().splitlines()[-1], flush=True)
			else:
				raise RuntimeError(completed.stdout + completed.stderr)


if __name__ == '__main__':
	parser = argparse.ArgumentParser()
	parser.add_argument('--rounds', type=int, default=5)
	parser.add_argument('--mode', choices=MODES)
	parser.add_argument('--peer')
	args = parser.parse_args()

	if args.peer:
		run_peer(args.peer)
	elif args.mode:
		print(json.dumps(measure(args.mode)), flush=True)
	else:
		run_rounds(args.rounds)
