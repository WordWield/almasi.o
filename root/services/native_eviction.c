/*
 * Atomic CPython cache release; the two exact primitive aliases are detached
 * only when they own the last two strong references. The returned tuple
 * holds the wrapper until its durable membership has been retired.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>

#ifdef Py_GIL_DISABLED
#error This primitive requires GIL-enabled CPython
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

	/* Allocation may run cyclic GC, so allocate before checking aliases. */
	PyObject *released = PyTuple_New(1);
	if (!released)
		return NULL;

	PyObject *value = PyDict_GetItemWithError(cache, id);
	if (!value || PyDict_GetItemWithError(cache, proto) != value) {
		Py_DECREF(released);
		if (PyErr_Occurred())
			return NULL;
		Py_RETURN_FALSE;
	}

	if (PyType_Check(value) || Py_TYPE(value)->tp_finalize ||
	    Py_TYPE(value)->tp_del || Py_REFCNT(value) != 2 ||
	    (Py_TYPE(value)->tp_weaklistoffset &&
	     *PyObject_GET_WEAKREFS_LISTPTR(value))) {
		Py_DECREF(released);
		Py_RETURN_FALSE;
	}

	/* No allocation, Python callback or GIL release between admission
	 * and alias deletion. Keep deallocation outside the ownership transfer. */
	Py_INCREF(value);
	PyTuple_SET_ITEM(released, 0, value);

	if (PyDict_DelItem(cache, id) < 0 || PyDict_DelItem(cache, proto) < 0) {
		Py_DECREF(released);
		return NULL;
	}

	return released;
}

static PyMethodDef methods[] = {
	{"evict", evict, METH_VARARGS, "Detach a cache-exclusive wrapper."},
	{NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
	PyModuleDef_HEAD_INIT, "native_eviction", NULL, -1, methods
};

PyMODINIT_FUNC PyInit_native_eviction(void) {
	return PyModule_Create(&module);
}
