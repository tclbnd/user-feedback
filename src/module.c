#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include "core.h"

static int view_column(PyObject *column, Py_buffer *view, const char *format, size_t width) {
    if (PyObject_GetBuffer(column, view, PyBUF_FORMAT | PyBUF_C_CONTIGUOUS) < 0)
        return 0;
    if (view->ndim != 1 || (size_t)view->itemsize != width ||
        strcmp(view->format, format)) {
        PyErr_SetString(PyExc_ValueError, "expected contiguous native columns");
        return 0;
    }
    return 1;
}

static PyObject *audit(PyObject *self, PyObject *args) {
    (void)self;
    if (!PyTuple_Check(args)) {
        PyErr_SetString(PyExc_TypeError, "expected a tuple of shards");
        return NULL;
    }
    const size_t n = (size_t)PyTuple_GET_SIZE(args);
    if (n > SIZE_MAX / (4 * sizeof(Py_buffer))) return PyErr_NoMemory();
    Span *spans = calloc(n ? n : 1, sizeof(*spans));
    Py_buffer *views = calloc(n ? 4 * n : 1, sizeof(*views));
    void **copies = calloc(n ? 4 * n : 1, sizeof(*copies));
    PyObject *result = NULL;
    if (!spans || !views || !copies) {
        PyErr_NoMemory();
        goto done;
    }

    for (size_t s = 0; s < n; s++) {
        PyObject *shard = PyTuple_GET_ITEM(args, (Py_ssize_t)s);
        if (!PyTuple_Check(shard) || PyTuple_GET_SIZE(shard) != 4) {
            PyErr_SetString(PyExc_ValueError, "each shard needs four columns");
            goto done;
        }
        Py_buffer *v = views + 4 * s;
        const void *data[4];
        for (size_t c = 0; c < 4; c++) {
            size_t width = c == 3 ? 4 : 8;
            if (!view_column(PyTuple_GET_ITEM(shard, (Py_ssize_t)c), &v[c], c == 3 ? "I" : "d", width))
                goto done;
            if (v[c].len / v[c].itemsize != v[0].len / v[0].itemsize) {
                PyErr_SetString(PyExc_ValueError, "columns must have equal lengths");
                goto done;
            }
            data[c] = v[c].buf;
            if (v[c].len && (uintptr_t)v[c].buf % width) {
                void *aligned = malloc((size_t)v[c].len);
                if (!aligned) {
                    PyErr_NoMemory();
                    goto done;
                }
                memcpy(aligned, v[c].buf, (size_t)v[c].len);
                copies[4 * s + c] = aligned;
                data[c] = aligned;
            }
        }
        spans[s] = (Span){data[0], data[1], data[2], data[3], (size_t)(v[0].len / 8)};
    }

    Report r;
    int error = corr_report(spans, n, &r);
    if (error == CORR_MEMORY)
        PyErr_NoMemory();
    else if (error == CORR_INPUT)
        PyErr_SetString(PyExc_ValueError, "invalid values or no positive weight");
    else
        result = Py_BuildValue("{s:d,s:d,s:d,s:n}", "partial", r.partial, "spearman", r.spearman,
                               "concordance", r.concordance, "n_effective", (Py_ssize_t)r.count);

done:
    if (views)
        for (size_t i = 0; i < 4 * n; i++)
            if (views[i].obj) PyBuffer_Release(&views[i]);
    if (copies)
        for (size_t i = 0; i < 4 * n; i++) free(copies[i]);
    free(copies);
    free(views);
    free(spans);
    return result;
}

static PyObject *fixture(PyObject *self, PyObject *unused) {
    (void)self;
    (void)unused;
    const size_t n = 500000;
    PyObject *columns = PyTuple_New(4);
    if (!columns) return NULL;
    for (size_t i = 0; i < 4; i++) {
        PyObject *column = PyByteArray_FromStringAndSize(NULL, (Py_ssize_t)(n * (i == 3 ? 4 : 8)));
        if (!column) {
            Py_DECREF(columns);
            return NULL;
        }
        PyTuple_SET_ITEM(columns, (Py_ssize_t)i, column);
    }
    corr_fixture((double *)PyByteArray_AS_STRING(PyTuple_GET_ITEM(columns, 0)),
                 (double *)PyByteArray_AS_STRING(PyTuple_GET_ITEM(columns, 1)),
                 (double *)PyByteArray_AS_STRING(PyTuple_GET_ITEM(columns, 2)),
                 (uint32_t *)PyByteArray_AS_STRING(PyTuple_GET_ITEM(columns, 3)), n);
    return columns;
}

static PyMethodDef methods[] = {
    {"audit", audit, METH_O, NULL},
    {"fixture", fixture, METH_NOARGS, NULL},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_corrcore", NULL, -1, methods, NULL, NULL, NULL, NULL
};

PyMODINIT_FUNC PyInit__corrcore(void) {
    return PyModule_Create(&module);
}
