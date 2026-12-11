# ==============================================================================
# MINIMAL GC P3
# ==============================================================================
# Test lifetime membership using the existing LMDB data file, without changing
# the ontology service or introducing another lock file or per-operation work.
# ==============================================================================

import fcntl
import json
import os
import subprocess
import sys
import tempfile

from functools import partial
from types     import SimpleNamespace
from unittest.mock import patch

from almasi import o

from p1 import collect, get_records, ignore_edge


MEMBERSHIP = None
COLLECTED  = False
TIMEOUT    = 60
ROOT       = 'o.T.V._0'


# Admit a runtime at startup, keeping the existing file locked for its lifetime.
# This experimental replacement is the only proposed new service behavior.
# ----------------------------------------------------------------------
def initialize(self):
	global MEMBERSHIP, COLLECTED

	MEMBERSHIP = os.open(os.path.join(o.services.Memory.path, 'data.mdb'), os.O_RDONLY)

	try:
		fcntl.flock(MEMBERSHIP, fcntl.LOCK_EX | fcntl.LOCK_NB)
	except BlockingIOError:
		fcntl.flock(MEMBERSHIP, fcntl.LOCK_SH)
	else:
		self.collect()
		COLLECTED = True
		fcntl.flock(MEMBERSHIP, fcntl.LOCK_SH)


# Enumerate native storage independently of the collector and cache.
# ----------------------------------------------------------------------
def get_state():
	with o.services.Memory.read() as memory:
		records = get_records(memory)

	return records


# Keep a detached wrapper and a detached iterator promise alive across joins.
# ----------------------------------------------------------------------
def create():
	Node = o.T.extend('P3Node', value=int)
	wrapper = Node(value=81)
	pending = Node(value=39)
	holder = o.List([Node(value=17), pending])
	o.V.p3_holder = holder
	iterator = iter(holder)
	assert next(iterator).value == 17
	del holder[1]
	pending_id = pending.id
	del pending

	assert COLLECTED
	assert wrapper.id in get_state()
	assert pending_id in get_state()
	print(json.dumps({'wrapper': wrapper.id, 'pending': pending_id, 'holder': holder.id, 'collected': COLLECTED}), flush=True)
	assert sys.stdin.readline().strip() == 'verify'
	assert o.services.Entity.get(wrapper.id) is wrapper
	assert next(iterator).id == pending_id
	assert len(o.V.p3_holder) == 1
	print('verified', flush=True)
	assert sys.stdin.readline().strip() == 'exit'


# Join a live ontology, or reclaim its unreachable records after final exit.
# ----------------------------------------------------------------------
def inspect(mode, wrapper_id, pending_id, holder_id):
	records = get_state()
	targets = {wrapper_id, pending_id}

	if mode == 'join':
		assert not COLLECTED
		assert targets <= records.keys()
		wrapper = o.services.Entity.get(wrapper_id)
		assert wrapper.value == 81
		print(json.dumps({'collected': COLLECTED, 'records': sorted(records)}), flush=True)
		assert sys.stdin.readline().strip() == 'verify'
		assert o.services.Entity.get(wrapper_id) is wrapper
		assert wrapper.value == 81
		assert targets <= get_state().keys()
		print('verified', flush=True)
		assert sys.stdin.readline().strip() == 'exit'
	else:
		assert targets.isdisjoint(records)
		assert o.V.p3_holder.id == holder_id
		assert len(o.V.p3_holder) == 1
		assert o.V.p3_holder[0].value == 17
		assert not list(o.services.Memory.keys('garbage/'))
		print(json.dumps({'collected': COLLECTED, 'records': sorted(records)}), flush=True)


# Start an otherwise unchanged O process using the experimental GC entry point.
# ----------------------------------------------------------------------
def run(directory, mode, arguments):
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)

	garbage = o.services.Garbage

	# Singleton binds initialize on the instance at construction time.
	# Replace only this test entry point, not Singleton's implementation.
	# --------------------------------------------------------------
	with patch.object(garbage, 'initialize', partial(initialize, garbage)), patch.object(type(o.services.Garbage), 'collect', collect), patch.object(type(o.services.Garbage), 'on_instance_link', ignore_edge), patch.object(type(o.services.Garbage), 'on_instance_unlink', ignore_edge):
		o.start(path=os.path.join(directory, 'ontology'))

		try:
			if mode == 'create':
				create()
			else:
				inspect(mode, *map(int, arguments))
		finally:
			o.services.Memory.env.close()
			os.close(MEMBERSHIP)


# Launch an independent runtime in the same isolated ontology.
# ----------------------------------------------------------------------
def start(directory, mode, *arguments):
	return subprocess.Popen(
		[sys.executable, __file__, directory, mode, *map(str, arguments)],
		stdin  = subprocess.PIPE,
		stdout = subprocess.PIPE,
		stderr = subprocess.PIPE,
		text   = True,
	)


# Send a controlled checkpoint command to a live test process.
# ----------------------------------------------------------------------
def send(process, command):
	process.stdin.write(command + '\n')
	process.stdin.flush()


# Finish a process and verify its actual exit status.
# ----------------------------------------------------------------------
def finish(process):
	stdout, stderr = process.communicate(timeout=TIMEOUT)
	assert process.returncode == 0, (stdout, stderr)


# Read a process report without concealing a failed child.
# ----------------------------------------------------------------------
def read(process):
	line = process.stdout.readline()

	if not line:
		raise RuntimeError(process.stderr.read())

	return json.loads(line)


# Prove startup membership survives process loss and has no new storage files.
# ----------------------------------------------------------------------
def verify(directory):
	processes = []

	try:
		primary = start(directory, 'create')
		processes.append(primary)
		manifest = read(primary)
		arguments = (manifest['wrapper'], manifest['pending'], manifest['holder'])
		targets = set(arguments[:2])
		storage = os.path.join(directory, 'ontology')
		files = set(os.listdir(storage))
		assert files == {'data.mdb', 'lock.mdb'}, files

		peer = start(directory, 'join', *arguments)
		processes.append(peer)
		report = read(peer)
		assert not report['collected']
		assert targets <= set(report['records'])
		assert set(os.listdir(storage)) == files

		send(primary, 'verify')
		assert primary.stdout.readline().strip() == 'verified'
		primary.kill()
		primary.communicate(timeout=TIMEOUT)
		assert primary.returncode != 0

		# The crashed first member must not permit collection while another
		# still holds an identity, even when that member is idle.
		# --------------------------------------------------------------
		third = start(directory, 'join', *arguments)
		processes.append(third)
		report = read(third)
		assert not report['collected']
		assert targets <= set(report['records'])
		send(peer, 'verify')
		assert peer.stdout.readline().strip() == 'verified'
		send(third, 'verify')
		assert third.stdout.readline().strip() == 'verified'
		send(peer, 'exit')
		finish(peer)
		send(third, 'exit')
		finish(third)

		# Two simultaneous admissions after the last peer exits. At least
		# one obtains exclusive startup and both see the conserved root.
		# --------------------------------------------------------------
		reopened = [start(directory, 'restart', *arguments) for _ in range(2)]
		processes.extend(reopened)
		reports = [read(process) for process in reopened]

		for process in reopened:
			finish(process)

		assert any(report['collected'] for report in reports)
		assert all(targets.isdisjoint(report['records']) for report in reports)
		assert all(arguments[2] in report['records'] for report in reports)
		assert set(os.listdir(storage)) == files
		print('P3: live joins defer; killed first member does not release surviving membership; simultaneous final restart reclaims; only data.mdb and lock.mdb', flush=True)
	finally:
		for process in processes:
			if process.poll() is None:
				process.kill()
				process.communicate(timeout=TIMEOUT)


if __name__ == '__main__':
	if len(sys.argv) >= 3:
		run(sys.argv[1], sys.argv[2], sys.argv[3:])
	elif len(sys.argv) == 2:
		verify(sys.argv[1])
	else:
		with tempfile.TemporaryDirectory(prefix='o_minimal_gc_p3_') as directory:
			subprocess.run([sys.executable, __file__, directory], check=True, timeout=120)
