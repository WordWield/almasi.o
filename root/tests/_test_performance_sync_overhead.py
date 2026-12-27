# ==============================================================================
# CHANGE PRODUCER OVERHEAD DIAGNOSTIC
# ==============================================================================
# PURPOSE:
# Measure committed writes, publication, matching and dependency refresh.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Timings of identical isolated workloads across revisions.
# Delegates: Persistence, indexing and delivery to the actual O runtime.
# ==============================================================================

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time

from functools import partial
from types     import SimpleNamespace
from unittest.mock import patch

from almasi import a, o

OWNER_ID = 1 << 60
BLOCK_ID = OWNER_ID + 1


class TestPerformanceDeliveryOverhead(o.Tester):

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Hold the delivery worker while measuring producer-only overhead.
	# ----------------------------------------------------------------------
	@staticmethod
	def _block(entered, release, changes):
		if changes == frozenset({BLOCK_ID}):
			entered.set()
			assert release.wait(20), 'Paused worker timeout'

	# Bypass queue submission only in the stub measurement.
	# ----------------------------------------------------------------------
	@staticmethod
	def _ignore_submission(changes, is_local):
		return None

	# Each sample runs in a fresh process with an independent LMDB store.
	# ----------------------------------------------------------------------
	@classmethod
	async def _measure(cls, mode, size):
		with tempfile.TemporaryDirectory(prefix='o_delivery_overhead_') as directory:
			type(o).__app__ = SimpleNamespace(__lib_path__=directory)
			o.start(multiprocess=False)

			memory   = o.services.Memory
			queue    = o.services.ObjectChangeQueue
			release  = threading.Event()
			entered  = threading.Event()
			stream   = None
			result   = {}

			try:
				queue._queue.flush()

				if mode == 'stub':
					memory.submit_changes = cls._ignore_submission

				elif mode == 'paused':
					# Suspend the source boundary, not the asynchronous consumer.
					# ----------------------------------------------------------
					transport = patch.object(o.services.Transport, 'send', side_effect=partial(cls._block, entered, release))
					transport.start()
					queue.submit([BLOCK_ID], is_local=True)
					assert entered.wait(5), 'Worker did not pause'

				elif mode == 'subscriber':
					stream = a.stream(a.Resource({OWNER_ID}), values=False)

				# Separate LMDB commit for each mutation.
				# --------------------------------------------------------------
				started = time.perf_counter_ns()

				for index in range(size):
					memory.set('delivery/perf/overhead', index, OWNER_ID)

				result['write_single'] = (time.perf_counter_ns() - started) / (1000 * size)

				if mode not in ('stub', 'paused'):
					queue._queue.flush()

				# Isolate queue submission from any LMDB activity.
				# --------------------------------------------------------------
				publish = memory.submit_changes
				ids     = [OWNER_ID]
				started = time.perf_counter_ns()

				for index in range(size):
					publish(ids, is_local=True)

				result['publish_only'] = (time.perf_counter_ns() - started) / (1000 * size)

			finally:
				if mode == 'paused':
					release.set()

				if mode != 'stub':
					queue._queue.flush()

				if mode == 'paused':
					transport.stop()

				if stream is not None:
					await asyncio.sleep(0)
					del stream

				memory.env.close()

		return result

	# Supply the same minimal callback to every measured observer.
	# ----------------------------------------------------------------------
	@staticmethod
	def _ignore(ids):
		return None

	# Time direct delivery without worker scheduling or storage operations.
	# ----------------------------------------------------------------------
	@classmethod
	async def _measure_dispatch(
		cls,
		manager,
		count,
		iterations,
		dense=False
	):
		resources = [a.Resource({OWNER_ID if dense else OWNER_ID + index}) for index in range(count)]

		streams = [a.stream(resource, values=False) for resource in resources]
		changed = frozenset({OWNER_ID})

		try:
			for index in range(100):
				manager.receive_updates(changed)

			started = time.perf_counter_ns()

			for index in range(iterations):
				manager.receive_updates(changed)

			result = (time.perf_counter_ns() - started) / (1000 * iterations)
		finally:
			await asyncio.sleep(0)
			streams.clear()

		return result

	# Measure independent observers and unchanged dependency refresh.
	# ----------------------------------------------------------------------
	@classmethod
	async def _measure_resources(cls, manager, size):
		item = o.List([1])

		with a.services.Tracker.track_reads() as resource:
			item[0]

		resources = [resource] + [a.Resource(resource.observed_ids) for _ in range(31)]

		streams = [a.stream(observed, values=False) for observed in resources]

		try:
			o.services.ObjectChangeQueue._queue.flush()
			changed = frozenset({item.id})
			started = time.perf_counter_ns()

			for _ in range(size):
				manager.receive_updates(changed)

			delivery = (time.perf_counter_ns() - started) / (1000 * size)
			started  = time.perf_counter_ns()

			for _ in range(size):
				with a.services.Tracker.track_reads(resource):
					item[0]

			refresh = (time.perf_counter_ns() - started) / (1000 * size)
		finally:
			await asyncio.sleep(0)
			streams.clear()

		return delivery, refresh

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Compare actual source dispatch and repeated tracked computation.
	# ----------------------------------------------------------------------
	@classmethod
	def measure_dispatch(cls, size):
		with tempfile.TemporaryDirectory(prefix='o_delivery_dispatch_') as directory:
			type(o).__app__ = SimpleNamespace(__lib_path__=directory)
			o.start(multiprocess=False)

			manager = o.services.ObjectManager
			result = {}

			try:
				result['small_sparse'] = asyncio.run(cls._measure_dispatch(manager, 8, size))
				result['large_sparse'] = cls._measure_dispatch(manager, 1000, size))
				result['large_dense']  = cls._measure_dispatch(manager, 1000, min(size, 300), dense=True))

				result['independent_delivery_32'], result['unchanged_resource_refresh'] = asyncio.run(cls._measure_resources(manager, size))
			finally:
				o.services.Memory.env.close()

		return result

	# Run one producer diagnostic with an isolated store.
	# ----------------------------------------------------------------------
	@classmethod
	def measure(cls, mode, size):
		return asyncio.run(cls._measure(mode, size))


# Alternate subprocess modes to limit thermal and ordering bias.
# ------------------------------------------------------------------------------
if __name__ == '__main__':
	parser = argparse.ArgumentParser()
	parser.add_argument('--size', type=int, default=10000)
	parser.add_argument('--rounds', type=int, default=5)
	parser.add_argument('--mode', choices=('all', 'stub', 'paused', 'worker', 'subscriber'), default='all')
	parser.add_argument('--_json', action='store_true', help=argparse.SUPPRESS)
	parser.add_argument('--dispatch', action='store_true')
	args = parser.parse_args()

	if args.size <= 0 or args.rounds <= 0:
		parser.error('size and rounds must be positive')

	if args.dispatch:
		print(json.dumps(TestPerformanceDeliveryOverhead.measure_dispatch(args.size)))
	elif args._json:
		print(json.dumps(TestPerformanceDeliveryOverhead.measure(args.mode, args.size)))
	else:
		modes   = ('stub', 'paused', 'worker', 'subscriber') if args.mode == 'all' else (args.mode,)
		runner  = os.path.abspath(__file__)
		samples = {mode: {} for mode in modes}

		print(f'{args.rounds} rounds x {args.size} iterations; multiprocess=False.', flush=True)

		for round_index in range(args.rounds):
			order = modes if round_index % 2 == 0 else tuple(reversed(modes))

			for mode in order:
				print(f'Round {round_index + 1}/{args.rounds}: {mode}', flush=True)
				completed = subprocess.run(
					[sys.executable, runner, '--_json', '--mode', mode, '--size', str(args.size)],
					capture_output = True,
					text           = True,
				)

				if completed.returncode:
					raise RuntimeError(f'{mode}: ' + completed.stdout + completed.stderr)

				for name, microseconds in json.loads(completed.stdout.strip().splitlines()[-1]).items():
					samples[mode].setdefault(name, []).append(microseconds)

		print()
		print('Microseconds per operation: median [min..max]. Lower is faster.')
		print(f'{"Mode":12} {"Write + commit":>27} {"Publish only":>27}')
		print('-' * 69)

		for mode in modes:
			columns = []

			for name in ('write_single', 'publish_only'):
				values = samples[mode][name]
				columns.append(
					f'{statistics.median(values):8.3f} [{min(values):8.3f}..{max(values):8.3f}]'
				)

			print(f'{mode:12} {columns[0]:>27} {columns[1]:>27}')

		print()
		print('stub: no queue submission')
		print('paused: real queue, worker blocked during timing')
		print('worker: active queue, no observers')
		print('subscriber: real queue, one change Stream (admission scheduling)')
		print('Differences include thread scheduling/GIL, not just method execution.')
