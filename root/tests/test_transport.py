# ==============================================================================
# TEST TRANSPORT
# ==============================================================================
# Verify the host-local relay, scoped invalidations and ObjectChangeQueue integration.
# ==============================================================================

import json
import os
import queue
import runpy
import select
import socket
import subprocess
import sys
import tempfile

from functools      import partial
from types          import SimpleNamespace
from unittest.mock  import Mock

from almasi import a, o


class TestTransport(o.Tester):

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Read one complete socket message, including a fragmented response.
	# ----------------------------------------------------------------------
	@classmethod
	def _frame(cls, connection):
		data = bytearray()

		while b'\n' not in data:
			part = connection.recv(65536)
			assert part
			data.extend(part)

		return json.loads(data.partition(b'\n')[0])

	# Open an independent socket peer and complete the ontology handshake.
	# ----------------------------------------------------------------------
	@classmethod
	def _peer(cls, path):
		connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
		connection.settimeout(2.0)
		connection.connect(o.services.Transport.socket_path)
		connection.sendall(json.dumps(path).encode('utf-8') + b'\n')

		assert cls._frame(connection) is True
		return connection

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Run IPC tests in their own process so other tests cannot switch its store.
	# ----------------------------------------------------------------------
	@classmethod
	def run(cls):
		if __name__ == '__main__':
			result = super().run()
		else:
			completed = subprocess.run(
				[sys.executable, os.path.realpath(__file__)],
				capture_output = True,
				text           = True,
				timeout        = 90,
			)
			assert completed.returncode == 0, completed.stdout + completed.stderr
			print(completed.stdout, end='')
			result = sum(
				name.startswith('test') and isinstance(member, classmethod)
				for name, member in cls.__dict__.items()
			)

		return result

	# A normal O.start() never creates a transport client.
	# ----------------------------------------------------------------------
	@classmethod
	def test_opt_in_default(cls):
		script = '''
import tempfile
import threading

from types import SimpleNamespace

from almasi import a, o
with tempfile.TemporaryDirectory(prefix='o_test_') as directory:
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start()

	assert o.services.Transport._connection is None
	o.services.Transport.send([1])
	o.services.Transport.send(None)
	assert not any(thread.name == 'o-transport' for thread in threading.enumerate())
'''
		result = subprocess.run(
			[sys.executable, '-c', script],
			cwd            = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))),
			capture_output = True,
			text           = True,
			timeout        = 15,
		)
		assert result.returncode == 0, result.stderr


	# ObjectChangeQueue publishes locally committed owner IDs to another process.
	# ----------------------------------------------------------------------
	@classmethod
	def test_local_delivery(cls):
		o.services.ObjectChangeQueue._queue.flush()
		path = o.services.Transport.path
		peer = cls._peer(path)

		try:
			o.services.ObjectChangeQueue.submit([780001, 780002], is_local=True)

			assert set(cls._frame(peer)) == {780001, 780002}
		finally:
			peer.close()

	# Remote notifications invalidate cached O entities before callbacks.
	# ----------------------------------------------------------------------
	@classmethod
	def test_remote_cache_and_subscription(cls):
		path     = o.services.Transport.path
		peer     = cls._peer(path)
		received = queue.Queue()
		changed  = []
		owner_id = 780003
		entity   = SimpleNamespace(__invalidate__=Mock(side_effect=partial(changed.append, owner_id)))
		cache    = o.services.Cache.entities
		original = cache.get(owner_id)
		resource = a.Resource({owner_id})
		cls._observe(resource, received.put)

		try:
			cache[owner_id] = entity
			peer.sendall(json.dumps([owner_id]).encode('utf-8') + b'\n')

			assert received.get(timeout=2) == {owner_id: a.DataManager.CHANGED}
			assert changed == [owner_id]

			# Incoming messages must never be sent back to the relay.
			# ----------------------------------------------------------
			peer.settimeout(0.1)

			try:
				echo = peer.recv(65536)
			except socket.timeout:
				echo = None

			assert echo is None
		finally:
			cls._release(resource)

			if original is None:
				cache.pop(owner_id, None)
			else:
				cache[owner_id] = original

			peer.close()

	# None invalidates every subscription and every local O cache.
	# ----------------------------------------------------------------------
	@classmethod
	def test_full_invalidation(cls):
		path     = o.services.Transport.path
		peer     = cls._peer(path)
		received = queue.Queue()
		changed  = []
		owner_id = 780006
		cache    = o.services.Cache.entities
		original = cache.get(owner_id)
		cache[owner_id] = SimpleNamespace(__invalidate__=Mock(side_effect=partial(changed.append, owner_id)))
		resource = a.Resource({owner_id})
		cls._observe(resource, received.put)

		try:
			peer.sendall(b'null\n')
			assert received.get(timeout=2) == {owner_id: a.DataManager.CHANGED}
			assert changed == [owner_id]
		finally:
			cls._release(resource)

			if original is None:
				cache.pop(owner_id, None)
			else:
				cache[owner_id] = original

			peer.close()

	# An unrelated ontology must never receive another ontology's changes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_path_isolation(cls):
		path     = o.services.Transport.path
		other    = os.path.realpath(path + '-other')
		peer     = cls._peer(other)
		received = queue.Queue()
		resource = a.Resource({780004})
		cls._observe(resource, received.put)

		try:
			peer.sendall(json.dumps([780004]).encode('utf-8') + b'\n')

			try:
				notification = received.get(timeout=0.15)
			except queue.Empty:
				notification = None

			assert notification is None
		finally:
			cls._release(resource)
			peer.close()


	# Reconnection invalidates local observers and informs peers of missed changes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_reconnect_invalidation(cls):
		service   = o.services.ObjectChangeQueue
		transport = o.services.Transport
		service._queue.flush()
		peer     = cls._peer(transport.path)
		resource = a.Resource({780007})
		received = queue.Queue()
		cls._observe(resource, received.put)

		try:
			transport._connection.shutdown(socket.SHUT_RDWR)

			assert received.get(timeout=12) == {780007: a.DataManager.CHANGED}
			peer.settimeout(12)
			assert cls._frame(peer) is None

			transport.send([780007])
			assert cls._frame(peer) == [780007]
		finally:
			cls._release(resource)
			peer.close()

	# A second O process re-reads committed LMDB state after an IPC update.
	# ----------------------------------------------------------------------
	@classmethod
	def test_two_ontology_processes(cls):
		memory   = o.services.Memory
		owner_id = 780005
		key      = f'transport/integration/{os.getpid()}'
		script   = '''
import asyncio
import sys

from contextlib import aclosing
from types import SimpleNamespace

from almasi import a, o
type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[3])
o.start(multiprocess=True)

async def observe():
	key      = sys.argv[1]
	owner_id = int(sys.argv[2])

	assert o.services.Memory.get(key) == 1
	stream = a.stream(a.Resource({owner_id}), values=False)
	async with aclosing(aiter(stream)) as iterator:
		print('READY', flush=True)
		assert await asyncio.wait_for(anext(iterator), 12) == {owner_id: a.DataManager.CHANGED}
		assert o.services.Memory.get(key) == 2
		print('UPDATED', flush=True)

asyncio.run(observe())
'''
		directory = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
		memory.set(key, 1, owner_id)
		o.services.ObjectChangeQueue._queue.flush()
		process = subprocess.Popen(
			[sys.executable, '-c', script, key, str(owner_id), o.__app__.__lib_path__],
			cwd    = directory,
			stdout = subprocess.PIPE,
			stderr = subprocess.PIPE,
			text   = True,
		)

		try:
			ready, _, _ = select.select([process.stdout], [], [], 15)
			assert ready and process.stdout.readline().strip() == 'READY'

			memory.set(key, 2, owner_id)
			stdout, stderr = process.communicate(timeout=15)

			assert process.returncode == 0, stderr
			assert 'UPDATED' in stdout
		finally:
			if process.poll() is None:
				process.kill()
				process.communicate()

			memory.unset(key, owner_id)


	# Preserve the final committed deletion across normal child-process exit.
	# ----------------------------------------------------------------------
	@classmethod
	def test_exit_delivery(cls):
		o.V.transport_exit_probe = {'participant': 'active'}
		branch   = o.V.transport_exit_probe
		received = a.Future()
		resource = a.Resource({branch.id})
		o.services.ObjectChangeQueue._queue.flush()
		assert branch['participant'] == 'active'
		cls._observe(resource, partial(cls._publish_exit, received))

		script = '''
import sys
from types import SimpleNamespace
from almasi import o

type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start(multiprocess=True)
del o.V.transport_exit_probe['participant']
'''
		try:
			result = subprocess.run(
				[sys.executable, '-c', script, o.__app__.__lib_path__],
				capture_output = True,
				text           = True,
				timeout        = 15
			)
			assert result.returncode == 0, result.stdout + result.stderr
			received.get_result(timeout=5)
			assert 'participant' not in branch
		finally:
			cls._release(resource)
			del o.V.transport_exit_probe

	# Deliver a single observation without claiming ownership of the producer.
	# ----------------------------------------------------------------------
	@staticmethod
	def _publish_exit(received, changes):
		if not received.is_done():
			received.set_result(changes)



if __name__ == '__main__':
	with tempfile.TemporaryDirectory(prefix='o_transport_') as directory:
		type(o).__app__ = SimpleNamespace(__lib_path__=directory)
		o.start(multiprocess=True)
		runpy.run_path(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'tester.py'))
		TestTransport.run()
