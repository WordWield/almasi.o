# ==============================================================================
# TEST NATIVE EVICTION
# ==============================================================================
# PURPOSE:
# Verify that a single GIL-held operation can release O's cache-only wrappers
# without a reference-acquisition race or new work in ordinary O operations.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Isolated native compilation and correctness checks.
# Delegates: Cache ownership to O and atomic release to the experimental C API.
# ==============================================================================

import os
import shlex
import subprocess
import sys
import sysconfig
import tempfile
import unittest


class TestNativeEviction(unittest.TestCase):

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Verify cache release, persistent survival and canonical identity in native O.
	# ----------------------------------------------------------------------
	def test_atomic_cache_eviction(self):
		source = '''
import gc
import sys
import weakref

from threading import Event, Thread
from types import SimpleNamespace

from almasi import o
from native_eviction import evict


# Acquire the existing canonical wrapper and hold it across eviction.
# ----------------------------------------------------------------------
def read_live():
	node = o.services.Entity.get(identifier)
	acquired.set()

	assert release.wait(10)

	observed.append(cache[identifier] is node and cache[proto] is node)


class Holder:

	def __init__(self, node):
		self.node  = node
		self.cycle = self

	def __del__(self):
		resurrected.append(self.node)
		resolved.append(o.services.Entity.get(self.node.id))


type(o).__app__ = SimpleNamespace(__lib_path__=sys.argv[1])
o.start()

cache = o.services.Cache.entities
node  = o.List([81])

identifier = node.id
proto      = node.__proto__

assert cache[identifier] is cache[proto] is node
assert not evict(cache, identifier, proto)

del node

assert evict(cache, identifier, proto)
assert identifier not in cache and proto not in cache
assert o.services.Memory.has(proto)
assert o.services.Id.has(identifier)

node = o.services.Entity.get(identifier)

assert node[0] == 81
assert cache[identifier] is cache[proto] is node

observer = weakref.ref(node)
del node

assert not evict(cache, identifier, proto)
assert observer() is cache[identifier]

del observer

assert evict(cache, identifier, proto)

# A live acquisition through ordinary O lookup must defeat eviction.
# --------------------------------------------------------------
for index in range(100):
	node       = o.List([index])
	identifier = node.id
	proto      = node.__proto__

	del node

	acquired = Event()
	release  = Event()
	observed = []
	thread   = Thread(target=read_live)

	thread.start()

	try:
		assert acquired.wait(10)
		assert not evict(cache, identifier, proto)
	finally:
		release.set()
		thread.join(10)

	assert not thread.is_alive()
	assert observed == [True]
	assert evict(cache, identifier, proto)
	assert o.services.Memory.has(proto)

# Native cycle finalizers must resolve the still-live O wrapper by identity.
# --------------------------------------------------------------
gc.disable()

try:
	resurrected = []
	resolved    = []
	holder      = Holder(o.Dict({'value': 17}))
	identifier  = holder.node.id
	proto       = holder.node.__proto__

	del holder

	assert not evict(cache, identifier, proto)

	gc.collect()

	assert len(resurrected) == len(resolved) == 1
	assert resurrected[0] is resolved[0] is cache[identifier] is cache[proto]
	assert resurrected[0]['value'] == 17

	resurrected.clear()
	resolved.clear()
finally:
	gc.enable()

assert evict(cache, identifier, proto)
assert o.services.Memory.has(proto)

print('Native O eviction: persistent survival, 100 live acquisitions, finalizer identity')
'''

		with tempfile.TemporaryDirectory(prefix='o_native_eviction_') as directory:
			compiler = shlex.split(sysconfig.get_config_var('LDSHARED'))
			include  = sysconfig.get_path('include')
			suffix   = sysconfig.get_config_var('EXT_SUFFIX')
			module   = os.path.join(directory, 'native_eviction' + suffix)
			code     = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'native_eviction.c')

			build = subprocess.run(
				compiler + ['-I' + include, code, '-o', module],
				capture_output = True,
				text           = True,
				timeout        = 60,
			)

			self.assertEqual(build.returncode, 0, build.stdout + build.stderr)

			result = subprocess.run(
				[sys.executable, '-c', source, directory],
				cwd            = directory,
				capture_output = True,
				text           = True,
				timeout        = 90,
			)

			self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
			print(result.stdout)
