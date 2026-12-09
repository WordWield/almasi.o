# ==============================================================================
# TEST MONITOR
# ==============================================================================
# PURPOSE:
# Verify passive observations against native O and measure concurrent sampling.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Isolated measurement and correctness assertions.
# Delegates: Metrics acquisition to Monitor and persistence to O.
# ==============================================================================

import os
import subprocess
import sys
import tempfile
import unittest


class TestMonitor(unittest.TestCase):

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Measure existing statistics and compare alternating monitored workloads.
	# ----------------------------------------------------------------------
	def test_read_only_monitor(self):
		source = '''
import statistics
import sys
import time

from threading import Event, Thread
from types import SimpleNamespace

from almasi import o
from monitor import Monitor

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

o.V.monitor_items = o.List([0])
items = o.V.monitor_items

# Confirm that observing an idle ontology writes nothing and warms no wrappers.
# --------------------------------------------------------------
aliases = o.services.Cache.entities.copy()
before  = Monitor.sample()
after   = Monitor.sample()

assert before['transaction_id'] == after['transaction_id']
assert before['storage_entries'] == after['storage_entries']
assert before['cache_aliases'] == after['cache_aliases'] == len(aliases)
assert all(o.services.Cache.entities[key] is entity for key, entity in aliases.items())
assert before['process_rss_bytes'] > 0
assert before['process_peak_rss_bytes'] > 0
assert before['storage_file_bytes'] > 0
assert before['storage_map_limit_bytes'] >= before['storage_file_bytes']

# Logical reads do not advance the persistent transaction ID.
# --------------------------------------------------------------
for index in range(100):
	assert items[0] == 0

read = Monitor.sample()

assert read['transaction_id'] == before['transaction_id']

items[0] = 1
written  = Monitor.sample()

assert written['transaction_id'] > read['transaction_id']
assert written['storage_entries'] >= read['storage_entries']

# Keep the actual runtime and workload identical in each comparison.
# --------------------------------------------------------------
def measure():
	started = time.perf_counter()

	for index in range(2000):
		items[0] = index

	write_seconds = time.perf_counter() - started
	started       = time.perf_counter()

	for index in range(100000):
		value = items[0]

	read_seconds = time.perf_counter() - started

	assert value == 1999

	return read_seconds, write_seconds


measure()

baseline  = []
observed  = []
samples   = []
monitor   = Monitor()

for enabled in (False, True, True, False, False, True):
	stop   = Event()
	thread = None

	if enabled:
		thread = Thread(target=monitor.run, args=(stop, 0.05))
		thread.start()
		deadline = time.monotonic() + 10

		while monitor.latest is None and time.monotonic() < deadline:
			time.sleep(0.005)

		assert monitor.latest is not None

	try:
		timing = measure()

		if enabled:
			observed.append(timing)
		else:
			baseline.append(timing)
	finally:
		stop.set()

		if thread is not None:
			thread.join(10)
			assert not thread.is_alive()
			samples.append(monitor.latest)
			monitor.latest = None

assert all(sample['monitor_sample_seconds'] > 0 for sample in samples)
assert samples[-1]['transaction_id'] > samples[0]['transaction_id']
assert o.V.monitor_items is items

for index, name in enumerate(('read', 'write')):
	base  = statistics.median(row[index] for row in baseline)
	value = statistics.median(row[index] for row in observed)

	print(f'Monitor {name}: baseline={base:.6f}s enabled={value:.6f}s ratio={value / base:.4f}')

print(f'Monitor sample: {samples[-1]}')
'''

		with tempfile.TemporaryDirectory(prefix='o_monitor_') as directory:
			result = subprocess.run(
				[sys.executable, '-c', source, directory],
				cwd            = os.path.dirname(os.path.realpath(__file__)),
				capture_output = True,
				text           = True,
				timeout        = 90,
			)

			self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
			print(result.stdout)
