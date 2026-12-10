/*
 * Experimental CPython-only primitive for atomic release of two cache aliases.
 * Requires a GIL-enabled interpreter and a registry containing only exact int
 * and str keys, with ordinary Python object deallocation semantics.
 * Never calls O or removes a persistent record.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <errno.h>
#include <sys/file.h>
#include <time.h>
#include <unistd.h>

#ifdef Py_GIL_DISABLED
#error This experiment requires GIL-enabled CPython
#endif

static PyObject *evict(PyObject *self, PyObject *args) {
	PyObject *cache, *id, *proto;

	if (!PyArg_ParseTuple(args, "OOO", &cache, &id, &proto))
		return NULL;

	if (!PyDict_CheckExact(cache) || !PyLong_CheckExact(id) ||
	    !PyUnicode_CheckExact(proto)) {
		PyErr_SetString(PyExc_TypeError, "Expected dict, int and str");
		return NULL;
	}

	PyObject *value = PyDict_GetItemWithError(cache, id);

	if (!value) {
		if (PyErr_Occurred())
			return NULL;
		Py_RETURN_FALSE;
	}

	if (PyDict_GetItemWithError(cache, proto) != value) {
		if (PyErr_Occurred())
			return NULL;
		Py_RETURN_FALSE;
	}

	if (PyType_Check(value) || Py_TYPE(value)->tp_finalize ||
	    Py_TYPE(value)->tp_del || Py_REFCNT(value) != 2)
		Py_RETURN_FALSE;

	if (Py_TYPE(value)->tp_weaklistoffset &&
	    *PyObject_GET_WEAKREFS_LISTPTR(value))
		Py_RETURN_FALSE;

	/*
	 * Hold the object until both aliases are gone. Exact primitive keys
	 * cannot reenter Python during deletion; GIL excludes acquisition.
	 * Outgoing object finalizers may run only on the final release.
	 */
	Py_INCREF(value);

	if (PyDict_DelItem(cache, id) < 0 ||
	    PyDict_DelItem(cache, proto) < 0) {
		Py_DECREF(value);
		return NULL;
	}

	Py_DECREF(value);
	Py_RETURN_TRUE;
}

/*
 * Experimental rendezvous: acknowledge while holding the GIL, then wait
 * for the existing admission lock to become available. Timeout is a test
 * failure, not permission to resume during a production sweep.
 */
static PyObject *park(PyObject *self, PyObject *args) {
	int gate, ready;

	if (!PyArg_ParseTuple(args, "ii", &gate, &ready))
		return NULL;

	if (write(ready, "1", 1) != 1)
		return PyErr_SetFromErrno(PyExc_OSError);

	const struct timespec interval = {0, 10000000};

	for (int attempt = 0; attempt < 1500; ++attempt) {
		if (flock(gate, LOCK_SH | LOCK_NB) == 0) {
			if (flock(gate, LOCK_UN) < 0)
				return PyErr_SetFromErrno(PyExc_OSError);
			Py_RETURN_NONE;
		}

		if (errno != EWOULDBLOCK && errno != EAGAIN && errno != EINTR)
			return PyErr_SetFromErrno(PyExc_OSError);

		nanosleep(&interval, NULL);
	}

	PyErr_SetString(PyExc_TimeoutError, "Experimental rendezvous timed out");
	return NULL;
}

static PyMethodDef methods[] = {
	{"evict", evict, METH_VARARGS, "Release a cache-exclusive wrapper."},
	{"park", park, METH_VARARGS, "Hold the GIL until the admission lock is released."},
	{NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
	PyModuleDef_HEAD_INIT, "native_eviction", NULL, -1, methods
};

PyMODINIT_FUNC PyInit_native_eviction(void) {
	return PyModule_Create(&module);
}
