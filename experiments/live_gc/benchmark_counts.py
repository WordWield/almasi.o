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

from contextlib import ExitStack
from types import SimpleNamespace

from almasi import o

SIZE   = 1000
ROUNDS = 5


if __name__ == '__main__':
	if len(sys.argv) == 4:
		directory, mode, benchmark = sys.argv[1:]
		sys.path.insert(0, directory)
		performance = runpy.run_path(benchmark)['TestPerformance']

		with tempfile.TemporaryDirectory(prefix='o_count_perf_') as store:
			type(o).__app__ = SimpleNamespace(__lib_path__=store)
			o.start()

			o.Timer.enabled = False

			with ExitStack() as scopes:
				if mode in ('grouped', 'grouped_counted'):
					scopes.enter_context(runpy.run_path(os.path.join(directory, 'birth_batch.py'))['BirthBatch']())

				if mode in ('counted', 'grouped_counted'):
					scopes.enter_context(runpy.run_path(os.path.join(directory, 'cache_counts.py'))['CacheCounts']())

				results = performance.test_performance(SIZE, 'expanded', quiet=True)

			o.services.Memory.env.close()

		print(json.dumps(results))
	else:
		source    = os.path.dirname(os.path.realpath(__file__))
		benchmark = os.path.realpath(os.path.join(source, '../../root/tests/_test_performance.py'))
		samples   = {'baseline': [], 'counted': [], 'grouped': [], 'grouped_counted': []}

		with tempfile.TemporaryDirectory(prefix='o_count_benchmark_') as directory:
			module   = os.path.join(directory, 'native_eviction' + sysconfig.get_config_var('EXT_SUFFIX'))
			compiler = shlex.split(sysconfig.get_config_var('LDSHARED'))
			include  = sysconfig.get_path('include')

			subprocess.run(compiler + ['-I' + include, os.path.realpath(os.path.join(source, '../../root/services/native_eviction.c')), '-o', module], check=True)
			for name in ('cache_counts.py', 'birth_batch.py'):
				shutil.copyfile(os.path.join(source, name), os.path.join(directory, name))

			for round_index in range(ROUNDS):
				order = tuple(samples)
				order = order[round_index % len(order):] + order[:round_index % len(order)]

				for mode in order:
					run = subprocess.run(
						[sys.executable, __file__, directory, mode, benchmark],
						capture_output=True, text=True, check=True, timeout=120,
					)
					result = json.loads(run.stdout.strip().splitlines()[-1])
					samples[mode].append(result)
					print(round_index, mode, result, flush=True)

		print('| Cache count workload | Baseline | Counted | Grouped | Grouped counted | Grouped count overhead | Net delta |')
		print('|---|---:|---:|---:|---:|---:|---:|')

		for operation in samples['baseline'][0]:
			values = {mode: statistics.median(run[operation] for run in runs) for mode, runs in samples.items()}
			net    = (values['grouped_counted'] / values['baseline'] - 1) * 100
			cost   = (values['grouped_counted'] / values['grouped'] - 1) * 100
			cells  = ' | '.join(f'{value:.3f}' for value in values.values())
			print(f'| {operation} | {cells} | {cost:+.1f}% | {net:+.1f}% |')
