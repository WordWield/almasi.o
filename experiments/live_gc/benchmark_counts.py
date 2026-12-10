# ==============================================================================
# CACHE COUNT PERFORMANCE EXPERIMENT
# ==============================================================================
# Compare the same real O workload with and without count accounting.
# No automatic persistent sweep is enabled in either measured mode.
# ==============================================================================

import json
import os
import runpy
import shlex
import shutil
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import time

from contextlib import nullcontext
from types import SimpleNamespace

from almasi import o

SIZE   = 1000
ROUNDS = 5


if __name__ == '__main__':
	if len(sys.argv) == 4:
		directory, mode, benchmark = sys.argv[1:]
		sys.path.insert(0, directory)
		scope = runpy.run_path(os.path.join(directory, 'cache_counts.py'))['CacheCounts'] if mode == 'counted' else nullcontext
		performance = runpy.run_path(benchmark)['TestPerformance']

		with tempfile.TemporaryDirectory(prefix='o_count_perf_') as store:
			type(o).__app__ = SimpleNamespace(__lib_path__=store)
			o.start()

			with scope():
				results = performance.test_performance(SIZE, 'expanded', quiet=True)

			o.services.Memory.env.close()

		print(json.dumps(results))
	else:
		source    = os.path.dirname(os.path.realpath(__file__))
		benchmark = os.path.realpath(os.path.join(source, '../../root/tests/_test_performance.py'))
		samples   = {'baseline': [], 'counted': []}

		with tempfile.TemporaryDirectory(prefix='o_count_benchmark_') as directory:
			module   = os.path.join(directory, 'native_eviction' + sysconfig.get_config_var('EXT_SUFFIX'))
			compiler = shlex.split(sysconfig.get_config_var('LDSHARED'))
			include  = sysconfig.get_path('include')

			subprocess.run(compiler + ['-I' + include, os.path.join(source, 'native_eviction.c'), '-o', module], check=True)
			shutil.copyfile(os.path.join(source, 'cache_counts.py'), os.path.join(directory, 'cache_counts.py'))

			for round_index in range(ROUNDS):
				order = tuple(samples) if round_index % 2 == 0 else tuple(reversed(samples))

				for mode in order:
					run = subprocess.run(
						[sys.executable, __file__, directory, mode, benchmark],
						capture_output=True, text=True, check=True, timeout=120,
					)
					result = json.loads(run.stdout.strip().splitlines()[-1])
					samples[mode].append(result)
					print(round_index, mode, result, flush=True)

		print('| Cache count workload | Baseline (us/op) | Counted (us/op) | Delta |')
		print('|---|---:|---:|---:|')

		for operation in samples['baseline'][0]:
			before = statistics.median(run[operation] for run in samples['baseline'])
			after  = statistics.median(run[operation] for run in samples['counted'])
			print(f'| {operation} | {before:.3f} | {after:.3f} | {(after / before - 1) * 100:+.1f}% |')
