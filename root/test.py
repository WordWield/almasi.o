import os
import tempfile

from types import SimpleNamespace

from almasi import o

assert o.__name__ == 'almasi.o'
assert os.path.basename(o.__lib_file__) == 'main.py'

with tempfile.TemporaryDirectory(prefix='o_test_') as directory:
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start()

	import tester
	o.tester.run()
