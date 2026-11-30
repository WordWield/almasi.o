# ==============================================================================
# LIST READ MEASUREMENT
# ==============================================================================
# PURPOSE:
# Distinguish cold benchmark effects from steady-state persistent list reads.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Diagnostic workloads and timings only.
# Delegates: List access, entity resolution and delivery to the real runtime.
# ==============================================================================

import json
import tempfile
import time

from types import SimpleNamespace

from almasi import o


COLD_COUNT = 1000
WARM_COUNT = 20000
READ_COUNT = 200000


# Measure the unchanged list indexing operation.
# ------------------------------------------------------------------------------
def read_list(values, count):
	wall = time.perf_counter_ns()
	cpu  = time.thread_time_ns()

	for index in range(count):
		values[index % 5]

	return {
		'cpu_ns'  : (time.thread_time_ns() - cpu) / count,
		'wall_ns' : (time.perf_counter_ns() - wall) / count
	}


# Isolate entity resolution without performing list lookup or Timer calls.
# ------------------------------------------------------------------------------
def read_entities(values, count):
	resolve = o.services.Entity.value
	ids     = values.__items__
	wall    = time.perf_counter_ns()
	cpu     = time.thread_time_ns()

	for index in range(count):
		resolve(ids[index % 5])

	return {
		'cpu_ns'  : (time.thread_time_ns() - cpu) / count,
		'wall_ns' : (time.perf_counter_ns() - wall) / count
	}


# Measure inactive Timer calls without any entity lookup.
# ------------------------------------------------------------------------------
def read_timer(count):
	wall = time.perf_counter_ns()
	cpu  = time.thread_time_ns()

	for _ in range(count):
		o.Timer.start('o.List.__getitem__')
		o.Timer.stop('o.List.__getitem__')

	return {
		'cpu_ns'  : (time.thread_time_ns() - cpu) / count,
		'wall_ns' : (time.perf_counter_ns() - wall) / count
	}


# Measure native list indexing as a control for interpreter and runner noise.
# ------------------------------------------------------------------------------
def measure():
	with tempfile.TemporaryDirectory(prefix='o-list-read-') as directory:
		type(o).__app__ = SimpleNamespace(__lib_path__=directory)
		o.start(tree_mode=False, multiprocess=False)
		o.Timer.enabled = False
		o.Timer.reset()

		queue  = o.services.ObjectChangeQueue._queue
		values = o.List([1, 2, 3, 4, 5])

		try:
			result = {'cold': read_list(values, COLD_COUNT)}
			queue.flush()
			read_list(values, WARM_COUNT)
			result['warm'] = read_list(values, READ_COUNT)
			read_entities(values, WARM_COUNT)
			result['entity'] = read_entities(values, READ_COUNT)
			read_timer(WARM_COUNT)
			result['timer'] = read_timer(READ_COUNT)
			result['native'] = read_list([1, 2, 3, 4, 5], READ_COUNT)
			assert list(values) == [1, 2, 3, 4, 5]

			# Reintroduce pending writes, with the existing warm interpreter.
			# --------------------------------------------------------------
			for index in range(10000):
				o.services.Memory.set('list-read/diagnostic', index, 1 << 60)

			result['pending'] = read_list(values, READ_COUNT)
			queue.flush()
		finally:
			queue.flush()
			o.services.Memory.env.close()

	return result


if __name__ == '__main__':
	print(json.dumps(measure()), flush=True)
