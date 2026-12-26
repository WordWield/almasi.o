# ==============================================================================
# TEST PERFORMANCE DELIVERY
# ==============================================================================
# Compare committed writes and notification latency with no delivery,
# in-process Resource, and host-local IPC.
# ==============================================================================

import argparse
import asyncio
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time

from contextlib import aclosing
from types import SimpleNamespace

from almasi import a, o
class TestPerformanceDelivery(o.Tester):

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Ignore notifications only for diagnostic baselines.
	# ----------------------------------------------------------------------
	@staticmethod
	def _ignore(changes):
		return None

	@staticmethod
	def _ignore_submission(changes, is_local):
		return None

	# Connect a second peer so IPC measures delivery through the relay.
	# ----------------------------------------------------------------------
	@classmethod
	def _peer(cls, transport, path):
		peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
		peer.settimeout(5)
		peer.connect(transport.socket_path)
		peer.sendall(json.dumps(path).encode('utf-8') + b'\n')
		reader = peer.makefile('rb')
		assert json.loads(reader.readline()) is True

		return peer, reader

	# Measure each mode in an independent process and LMDB environment.
	# ----------------------------------------------------------------------
	@classmethod
	async def _measure(cls, mode, size, latency_samples):
		with tempfile.TemporaryDirectory(prefix='o_perf_delivery_') as directory:
			type(o).__app__ = SimpleNamespace(__lib_path__=directory)
			o.start(multiprocess=mode == 'ipc')

			memory = o.services.Memory
			queue  = o.services.ObjectChangeQueue
			result = {}

			if mode == 'stub':
				memory.submit_changes = cls._ignore_submission

			# Wait for each notification, not merely its queue insertion.
			# --------------------------------------------------------------
			if mode != 'stub':
				latencies = []
				if mode == 'ipc':
					peer, reader = cls._peer(o.services.Transport, memory.path)
				else:
					watched = set(range(1 << 60, (1 << 60) + latency_samples))
					resource = a.Resource(watched)
					stream = a.stream(resource, values=False)
					iterator = aiter(stream)

				try:
					for index in range(latency_samples):
						owner_id = (1 << 60) + index
						started  = time.perf_counter_ns()
						queue.submit([owner_id], is_local=True)

						if mode == 'ipc':
							while True:
								frame = reader.readline()
								assert frame, 'IPC peer disconnected before delivery'
								if json.loads(frame) == [owner_id]:
									break
						else:
							assert await asyncio.wait_for(anext(iterator), 5) == {owner_id: a.DataManager.CHANGED}

						latencies.append((time.perf_counter_ns() - started) / 1000)
				finally:
					if mode == 'ipc':
						reader.close()
						peer.close()
					else:
						await iterator.aclose()
						del stream

				result['delivery_latency'] = statistics.median(latencies)
			else:
				result['delivery_latency'] = None

			# Observe the actual write owner during in-process throughput.
			# --------------------------------------------------------------
			observer = a.Resource({12345}) if mode == 'resource' else None

			if observer is not None:
				stream = a.stream(observer, values=False)

			# A separate LMDB commit and owner notification per mutation.
			# --------------------------------------------------------------
			started = time.perf_counter_ns()

			for index in range(size):
				memory.set('delivery/perf/single', index, 12345)

			result['write_single'] = (time.perf_counter_ns() - started) / (1000 * size)

			# One commit and one notification for the entire write batch.
			# --------------------------------------------------------------
			started = time.perf_counter_ns()

			with memory.write():
				for index in range(size):
					memory.set('delivery/perf/batch', index, 12345)

			result['write_batch'] = (time.perf_counter_ns() - started) / (1000 * size)

			if observer is not None:
				queue._queue.flush()
				await asyncio.sleep(0)
				del stream

			memory.env.close()

		return result

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Measure the current implementation without historical Changes internals.
	# ----------------------------------------------------------------------
	@classmethod
	def measure(cls, mode, size, latency_samples):
		return asyncio.run(cls._measure(mode, size, latency_samples))


# Run paired modes in separate processes, alternating their order by round.
# ------------------------------------------------------------------------------
if __name__ == '__main__':
	parser = argparse.ArgumentParser()
	parser.add_argument('--size', type=int, default=10000)
	parser.add_argument('--rounds', type=int, default=5)
	parser.add_argument('--latency-samples', type=int, default=100)
	parser.add_argument('--mode', choices=('all', 'stub', 'resource', 'ipc'), default='all')
	parser.add_argument('--_json', action='store_true', help=argparse.SUPPRESS)
	args = parser.parse_args()

	if args.size <= 0 or args.rounds <= 0 or args.latency_samples <= 0:
		parser.error('size, rounds and latency-samples must be positive')

	if args._json:
		print(json.dumps(TestPerformanceDelivery.measure(args.mode, args.size, args.latency_samples)))
	else:
		modes   = ('stub', 'resource', 'ipc') if args.mode == 'all' else (args.mode,)
		runner  = os.path.abspath(__file__)
		samples = {mode: {} for mode in modes}

		print(f'{args.rounds} rounds x {args.size} writes; {args.latency_samples} latency samples per round.', flush=True)

		for round_index in range(args.rounds):
			order = modes if round_index % 2 == 0 else tuple(reversed(modes))

			for mode in order:
				print(f'Round {round_index + 1}/{args.rounds}: {mode}', flush=True)
				completed = subprocess.run(
					[
						sys.executable, runner, '--_json',
						'--mode', mode,
						'--size', str(args.size),
						'--latency-samples', str(args.latency_samples),
					],
					capture_output = True,
					text           = True,
				)

				if completed.returncode:
					raise RuntimeError(f'{mode}: ' + completed.stdout + completed.stderr)

				for name, value in json.loads(completed.stdout.strip().splitlines()[-1]).items():
					if value is not None:
						samples[mode].setdefault(name, []).append(value)

		print()
		print('Microseconds per operation: median [min..max]. Lower is faster.')
		print('Mode       Separate commit       Batched write        Delivery latency')
		print('--------------------------------------------------------------------------')

		for mode in modes:
				values = samples[mode]
				columns = []

				for name in ('write_single', 'write_batch', 'delivery_latency'):
					if name in values:
						times = values[name]
						columns.append(f'{statistics.median(times):7.3f} [{min(times):7.3f}..{max(times):7.3f}]')
					else:
						columns.append('n/a')

				print(f'{mode:8}   {columns[0]:22} {columns[1]:22} {columns[2]}')

		print()
		print('stub = LMDB + owner tracking, no queue submission')
		print('sync = in-process Changes with observer; ipc = Changes plus relay and a second socket peer')
		print('Delivery latency: Stream receipt (resource) or peer frame receipt (ipc).')
