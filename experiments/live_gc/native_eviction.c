/*
 * Experimental CPython-only primitive for atomic release of two cache aliases.
 * Requires a GIL-enabled interpreter and a registry containing only exact int
 * and str keys, with ordinary Python object deallocation semantics.
 * Never calls O or removes a persistent record.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>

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

static PyMethodDef methods[] = {
	{"evict", evict, METH_VARARGS, "Release a cache-exclusive wrapper."},
	{NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
	PyModuleDef_HEAD_INIT, "native_eviction", NULL, -1, methods
};

PyMODINIT_FUNC PyInit_native_eviction(void) {
	return PyModule_Create(&module);
}
