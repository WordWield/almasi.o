# Measure native exact-type enumeration and canonical identity.
import json
import statistics
import sys
import tempfile
import time
from types import SimpleNamespace

from almasi import o


# Measure the first enumeration after removing all candidate cache entries.
# ----------------------------------------------------------------------
def measure(node_type, created, repeats):
	expected = {node.id for node in created}

	for node in created:
		o.services.Cache.unregister(node)

	assert not any(node_id in o.services.Cache.entities for node_id in expected)

	started = time.perf_counter_ns()
	cold    = list(node_type.__instances__())
	elapsed = time.perf_counter_ns() - started

	assert len(cold) == len(expected)
	assert {node.id for node in cold} == expected

	canonical = {node.id: node for node in cold}
	assert all(o.services.Entity.get(node.id) is node for node in cold)

	timings = []
	matches = []

	for index in range(repeats):
		started = time.perf_counter_ns()
		warm    = list(node_type.__instances__())
		timings.append((time.perf_counter_ns() - started) / len(expected) / 1000)

		assert len(warm) == len(expected)
		assert {node.id for node in warm} == expected

		matches.append(sum(node is canonical[node.id] for node in warm))
		assert all(o.services.Entity.get(node.id) is canonical[node.id] for node in warm)

	result = {
		'cold_us_per_node' : elapsed / len(expected) / 1000,
		'warm_us_per_node' : statistics.median(timings),
		'cold_canonical'   : len(cold),
		'warm_identity'    : min(matches),
		'count'            : len(expected),
	}

	return result


if __name__ == '__main__':
	size    = int(sys.argv[1])
	repeats = int(sys.argv[2])

	with tempfile.TemporaryDirectory(prefix='o_instances_ab_') as directory:
		type(o).__app__ = SimpleNamespace(__lib_path__=directory)
		o.start()

		try:
			Model = o.T.extend('InstancesBenchmark', value=int)
			nodes = [Model(value=index) for index in range(size)]

			result = {'structured': measure(Model, nodes, repeats)}
			print(json.dumps(result), flush=True)
		finally:
			o.services.Memory.env.close()
