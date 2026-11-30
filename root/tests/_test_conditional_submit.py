# ==============================================================================
# CONDITIONAL SUBMISSION MEASUREMENT
# ==============================================================================
# PURPOSE:
# Measure the cost of suppressing unneeded local delivery on the actual runtime.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Diagnostic substitution, workload and timing only.
# Delegates: Storage, accumulation, observation and IPC to unchanged A and O.
# ==============================================================================

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

from types import MethodType, SimpleNamespace

from almasi import a, o


OWNER_ID    = 1 << 60
WRITE_COUNT = 10000
CALL_COUNT  = 100000
MODES       = (
	'master-idle', 'conditional-idle', 'stub-idle',
	'master-local', 'conditional-local',
	'master-ipc', 'conditional-ipc',
)


# Suppress only local publication when both actual consumer states are empty.
# This diagnostic uses cached references to existing private state, not an API.
# ------------------------------------------------------------------------------
def conditional_submit(self, changes, is_local):
	if not is_local or self._experiment_resources or self._experiment_ontology._multiprocess_enabled:
		self._queue.submit(
			changes,
			group      = is_local,
			accumulate = is_local
		)


# Establish the producer-side lower bound without any delivery.
# ------------------------------------------------------------------------------
def stub_submit(self, changes, is_local):
	return None


class DeliveryMeasurement:

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Count worker deliveries without replacing the native processing path.
	# ----------------------------------------------------------------------
	def __init__(
		self,
		queue  # Actual Core ChangeQueue owned by ObjectChangeQueue.
	):
		self._on_change = queue._on_change
		self._batches   = 0
		self._callbacks = 0
		queue._on_change = self._receive_batch

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Count each actual coalesced worker delivery, then delegate it.
	# ----------------------------------------------------------------------
	def _receive_batch(self, changes, group):
		self._on_change(changes, group)
		self._batches += 1

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Confirm that local subscriptions receive real notifications.
	# ----------------------------------------------------------------------
	def receive(
		self,
		changes  # Native Resource change mapping.
	):
		assert changes == {OWNER_ID: a.DataManager.CHANGED}
		self._callbacks += 1

	# Record producer timings and the total CPU needed to drain each workload.
	# ----------------------------------------------------------------------
	def measure(
		self,
		memory,  # Real Memory service.
		queue,   # Core ChangeQueue for the drain barrier.
		phase    # Writes or isolated calls to the bound publication method.
	):
		before_batches   = self._batches
		before_callbacks = self._callbacks
		publish          = memory.submit_changes
		ids              = [OWNER_ID]
		count            = WRITE_COUNT if phase == 'write' else CALL_COUNT

		started     = time.perf_counter_ns()
		process_cpu = time.process_time_ns()
		thread_cpu  = time.thread_time_ns()

		if phase == 'write':
			for index in range(count):
				memory.set('delivery/conditional', index, OWNER_ID)
		else:
			for _ in range(count):
				publish(ids, is_local=True)

		producer_cpu = time.thread_time_ns() - thread_cpu
		producer_end = time.perf_counter_ns()

		queue.flush()

		total_cpu = time.process_time_ns() - process_cpu
		finished  = time.perf_counter_ns()

		return {
			'count'            : count,
			'producer_cpu_us'  : producer_cpu / (1000 * count),
			'producer_wall_us' : (producer_end - started) / (1000 * count),
			'total_cpu_us'     : total_cpu / (1000 * count),
			'complete_wall_ms' : (finished - started) / 1e6,
			'batches'          : self._batches - before_batches,
			'callbacks'        : self._callbacks - before_callbacks,
		}


# Exercise the same real ontology under a single diagnostic substitution.
# ------------------------------------------------------------------------------
def measure(mode):
	with tempfile.TemporaryDirectory(prefix='o-cond-', dir='/tmp') as directory:
		os.environ['O_TRANSPORT_DIR'] = os.path.join(directory, 'ipc')
		type(o).__app__ = SimpleNamespace(__lib_path__=directory)
		implementation, scenario = mode.split('-')
		o.start(multiprocess=scenario == 'ipc')

		service = o.services.ObjectChangeQueue
		queue   = service._queue
		memory  = o.services.Memory
		queue.flush()

		# Report and release startup observers only in the isolated diagnostic.
		# --------------------------------------------------------------
		startup_resources = tuple(a.DataManager._resources)
		startup_observed  = [sorted(map(str, item.observed_ids)) for item in startup_resources]
		print('STARTUP_RESOURCES', json.dumps(startup_observed), flush=True)

		for item in startup_resources:
			item.unsubscribe()

		queue.flush()
		probe    = DeliveryMeasurement(queue)
		resource = a.Resource({OWNER_ID})
		if scenario == 'local':
			resource.subscribe(probe.receive)

		assert bool(a.DataManager._resources) == (scenario == 'local'), repr(a.DataManager._resources)
		assert o.services.Ontology._multiprocess_enabled == (scenario == 'ipc')

		if implementation == 'conditional':
			service._experiment_resources = a.DataManager._resources
			service._experiment_ontology  = o.services.Ontology
			memory.submit_changes = MethodType(conditional_submit, service)
		elif implementation == 'stub':
			memory.submit_changes = MethodType(stub_submit, service)

		try:
			result = {
				'mode'    : mode,
				'startup_resources' : startup_observed,
				'write'   : probe.measure(memory, queue, 'write'),
				'publish' : probe.measure(memory, queue, 'publish'),
			}
			assert memory.get('delivery/conditional') == WRITE_COUNT - 1

			for phase in ('write', 'publish'):
				row = result[phase]

				if implementation != 'master' and scenario == 'idle':
					assert row['batches'] == 0 and row['callbacks'] == 0
				else:
					assert row['batches'] > 0

				if scenario == 'local':
					assert row['callbacks'] > 0

			# Check remote submission without a consumer, outside the timed workload.
			# ----------------------------------------------------------------------
			if mode == 'conditional-idle':
				before = probe._batches
				memory.submit_changes([OWNER_ID], is_local=False)
				queue.flush()
				assert probe._batches == before + 1
		finally:
			resource.unsubscribe()
			queue.flush()
			memory.env.close()

	return result


# Rotate sample order and isolate each runtime in a fresh process.
# ------------------------------------------------------------------------------
def run(rounds):
	for index in range(rounds):
		offset = index % len(MODES)
		order  = MODES[offset:] + MODES[:offset]

		if index % 2:
			order = tuple(reversed(order))

		for mode in order:
			completed = subprocess.run(
				[sys.executable, os.path.abspath(__file__), '--mode', mode],
				env            = {**os.environ, 'PYTHONHASHSEED': str(index)},
				capture_output = True,
				text           = True,
				timeout        = 90
			)

			if completed.returncode == 0:
				print('CONDITIONAL_SAMPLE', index, completed.stdout.strip().splitlines()[-1], flush=True)
			else:
				raise RuntimeError(mode + ': ' + completed.stdout + completed.stderr)


if __name__ == '__main__':
	parser = argparse.ArgumentParser()
	parser.add_argument('--mode', choices=MODES)
	parser.add_argument('--rounds', type=int, default=7)
	args = parser.parse_args()

	if args.mode:
		print(json.dumps(measure(args.mode)), flush=True)
	else:
		run(args.rounds)
