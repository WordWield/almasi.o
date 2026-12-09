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

from queue import Queue
from types import SimpleNamespace

from almasi import o

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()
monitor = o.services.Monitor


def sample():
	updates  = Queue()
	callback = updates.put
	monitor.subscribe(callback)

	try:
		result = updates.get(timeout=10)
	finally:
		monitor.unsubscribe(callback)

	return result

o.V.monitor_items = o.List([0])
items = o.V.monitor_items

# Confirm that observing an idle ontology writes nothing and warms no wrappers.
# --------------------------------------------------------------
aliases = o.services.Cache.entities.copy()
before  = sample()
after   = sample()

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

read = sample()

assert read['transaction_id'] == before['transaction_id']

items[0] = 1
written  = sample()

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

for enabled in (False, True, True, False, False, True):
	updates  = Queue()
	callback = updates.put

	if enabled:
		monitor.subscribe(callback, frequency=50)
		updates.get(timeout=10)

	try:
		timing = measure()

		if enabled:
			observed.append(timing)
		else:
			baseline.append(timing)
	finally:
		if enabled:
			monitor.unsubscribe(callback)
			samples.append(updates.get(timeout=10) if not updates.empty() else sample())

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

	# Share a worker between subscribers and stop delivery on cancellation.
	# ----------------------------------------------------------------------
	def test_subscriptions(self):
		source = '''
import sys
import time

from queue import Queue
from threading import Event, current_thread
from types import SimpleNamespace

from almasi import o

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

monitor = o.services.Monitor
fast    = Queue()
slow    = Queue()
once    = Event()
errors  = Event()

def receive_fast(sample):
	fast.put((current_thread().ident, sample))

def receive_slow(sample):
	slow.put((current_thread().ident, sample))

def receive_once(sample):
	monitor.unsubscribe(receive_once)
	once.set()

def fail(sample):
	monitor.unsubscribe(fail)
	errors.set()
	raise RuntimeError('expected subscriber failure')

monitor.subscribe(receive_fast, frequency=30)
monitor.subscribe(receive_slow, frequency=150)
monitor.subscribe(receive_once)
monitor.subscribe(fail)

try:
	assert once.wait(10) and errors.wait(10)

	fast_thread, first = fast.get(timeout=10)
	slow_thread, other = slow.get(timeout=10)

	assert fast_thread == slow_thread
	assert fast_thread != current_thread().ident

	for _ in range(4):
		_, last = fast.get(timeout=10)

	assert last['time_seconds'] > first['time_seconds']
	assert last['committed_write_transactions_per_second'] is not None

	monitor.unsubscribe(receive_slow)
	time.sleep(0.3)

	while not slow.empty():
		slow.get_nowait()

	time.sleep(0.3)
	assert slow.empty()

	monitor.subscribe(receive_fast, frequency=100)
	assert fast.get(timeout=10)[0] == fast_thread
finally:
	monitor.unsubscribe(receive_fast)
	monitor.unsubscribe(receive_slow)

# A new subscription after the last cancellation must restart delivery.
# --------------------------------------------------------------
monitor.subscribe(receive_slow, frequency=100)

try:
	assert slow.get(timeout=10)[1]['process_rss_bytes'] > 0
finally:
	monitor.unsubscribe(receive_slow)
'''

		with tempfile.TemporaryDirectory(prefix='o_monitor_subscriptions_') as directory:
			result = subprocess.run(
				[sys.executable, '-c', source, directory],
				capture_output = True,
				text           = True,
				timeout        = 45,
			)

			self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

	# Verify cancellation during delivery, independent observations and actual
	# worker termination without inspecting the Monitor's private state.
	# ----------------------------------------------------------------------
	def test_subscription_boundaries(self):
		source = '''
import sys

from queue import Queue
from threading import Event, current_thread
from types import SimpleNamespace

from almasi import o

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

monitor   = o.services.Monitor
entered   = Queue()
released  = Event()
cancelled = Event()
observed  = Queue()

def block(sample):
	sample['transaction_id'] = -1
	entered.put(current_thread())
	assert released.wait(10)
	monitor.unsubscribe(block)

def reject(sample):
	cancelled.set()

def receive(sample):
	observed.put((current_thread(), sample))
	monitor.unsubscribe(receive)

monitor.subscribe(block, frequency=1000)

try:
	worker = entered.get(timeout=10)

	monitor.subscribe(reject, frequency=1000)
	monitor.unsubscribe(reject)
	monitor.unsubscribe(reject)

	monitor.subscribe(receive, frequency=1000)

	released.set()

	thread, sample = observed.get(timeout=10)

	assert thread is worker
	assert sample['transaction_id'] >= 0

	worker.join(10)

	assert not worker.is_alive()
	assert not cancelled.is_set()
finally:
	released.set()
	monitor.unsubscribe(block)
	monitor.unsubscribe(reject)
	monitor.unsubscribe(receive)

monitor.subscribe(receive, frequency=1000)

try:
	thread, sample = observed.get(timeout=10)

	assert thread is not worker
	assert sample['committed_write_transactions_per_second'] is None

	thread.join(10)
	assert not thread.is_alive()
finally:
	monitor.unsubscribe(receive)
'''

		with tempfile.TemporaryDirectory(prefix='o_monitor_boundary_') as directory:
			result = subprocess.run(
				[sys.executable, '-c', source, directory],
				cwd            = os.path.dirname(os.path.realpath(__file__)),
				capture_output = True,
				text           = True,
				timeout        = 45,
			)

			self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
