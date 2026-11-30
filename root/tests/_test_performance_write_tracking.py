# ==============================================================================
# TRANSACTIONAL WRITE TRACKING PERFORMANCE
# ==============================================================================
# Measure writes with the native queue, producer stub and committed write tracking.
# Each timing run starts with fresh storage; use median microseconds per operation.
# ==============================================================================

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time

from contextlib import nullcontext
from types      import SimpleNamespace

from almasi import a, o
class TestPerformanceWriteTracking(o.Tester):

	# Ignore submissions only in the producer-stub measurement.
	# ----------------------------------------------------------------------
	@staticmethod
	def _ignore(changes, is_local):
		return None

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Time individual commits, one grouped commit, raw writes, and zone removal.
	# ----------------------------------------------------------------------
	@classmethod
	def measure(cls, size):
		memory = o.services.Memory
		zone   = memory.zone('o.T.WriteBench._1.')
		result = {}

		# One new commit per write; captures the per-commit notification cost.
		# ----------------------------------------------------------------------
		started = time.perf_counter_ns()

		for index in range(size):
			zone.set('single', index)

		result['zone_set_single'] = (time.perf_counter_ns() - started) / (1000 * size)

		# Many updates report one committed owner batch.
		# ----------------------------------------------------------------------
		started = time.perf_counter_ns()

		with memory.write():
			for index in range(size):
				zone.set('batch', index)

		result['zone_set_batch'] = (time.perf_counter_ns() - started) / (1000 * size)

		# Measure direct writes with the explicit owner on PR and master API.
		# ----------------------------------------------------------------------
		started  = time.perf_counter_ns()
		owner_id = o.services.Id.hash('o.T.WriteBench._2')

		for index in range(size):
			memory.set('o.T.WriteBench._2.value', index, owner_id)

		result['memory_set_single'] = (time.perf_counter_ns() - started) / (1000 * size)

		# A cached zone read must not pay any notification cost.
		# ----------------------------------------------------------------------
		started = time.perf_counter_ns()

		for index in range(size):
			zone.get('batch')

		result['zone_cached_get'] = (time.perf_counter_ns() - started) / (1000 * size)

		# Clearing many keys from one instance zone is one transaction.
		# ----------------------------------------------------------------------
		with memory.write():
			for index in range(size):
				zone.set(f'field_{index}', index)

		started = time.perf_counter_ns()
		zone.clear()
		result['zone_clear'] = (time.perf_counter_ns() - started) / (1000 * size)

		return result


# Repeated measurements use independent stores and alternating run order.
# ------------------------------------------------------------------------------
if __name__ == '__main__':
	parser = argparse.ArgumentParser()
	parser.add_argument('--size', type=int, default=2000)
	parser.add_argument('--rounds', type=int, default=5)
	parser.add_argument('--mode', choices=['native', 'stub', 'tracked'], default='native')
	parser.add_argument('--_json', action='store_true', help=argparse.SUPPRESS)
	args = parser.parse_args()

	if args.size <= 0 or args.rounds <= 0:
		parser.error('--size and --rounds must be positive')

	if args._json:
		with tempfile.TemporaryDirectory(prefix='o_write_perf_') as directory:
			type(o).__app__ = SimpleNamespace(__lib_path__=directory)
			o.start()

			if args.mode == 'stub':
				o.services.Memory.submit_changes = TestPerformanceWriteTracking._ignore

			try:
				with a.services.Tracker.track_writes() if args.mode == 'tracked' else nullcontext() as resource:
					results = TestPerformanceWriteTracking.measure(args.size)

				if args.mode == 'tracked':
					assert o.services.Id.hash('o.T.WriteBench._2') in resource.observed_ids
				print(json.dumps(results))
			finally:
				o.services.Memory.env.close()
	else:
		measurements = {}
		runner       = os.path.abspath(__file__)

		print(f'{args.rounds} rounds × {args.size} operations; Mode: {args.mode}.', flush=True)

		for index in range(args.rounds):
			completed = subprocess.run(
				[sys.executable, runner, '--size', str(args.size), '--mode', args.mode, '--_json'],
				capture_output = True,
				text           = True,
			)

			if completed.returncode:
				raise RuntimeError(completed.stdout + completed.stderr)

			for operation, microseconds in json.loads(completed.stdout.strip().splitlines()[-1]).items():
				measurements.setdefault(operation, []).append(microseconds)

		print('Microseconds per operation: median [min..max]. Lower is faster.')
		print(f'{"Operation":24}  {"Median":>9}  {"Min":>9}  {"Max":>9}')

		for operation, samples in measurements.items():
			print(
				f'{operation:24}  {statistics.median(samples):9.3f}  '
				f'{min(samples):9.3f}  {max(samples):9.3f}'
			)
