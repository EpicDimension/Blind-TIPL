#include <stddef.h>
#include <string.h>

#include <emscripten.h>
#include <sqlite3.h>

#include "console_opfs.h"

enum { DATABASE_FILE, JOURNAL_FILE, FILE_COUNT };
enum { OPFS_QUOTA_EXCEEDED = -2 };

static const sqlite3_int64 max_offset = 9007199254740991LL;
static const char database_path[] = PID_OPFS_PATH;
static const char journal_path[] = PID_OPFS_PATH "-journal";
static int quota_exceeded;

int pid_opfs_take_quota_exceeded(void) {
    const int result = quota_exceeded;
    quota_exceeded = 0;
    return result;
}

static int opfs_full(void) {
    quota_exceeded = 1;
    return SQLITE_FULL;
}

EM_JS(int, pid_opfs_read, (int file, void *data, int size, double offset), {
    const start = data >>> 0;
    return Module['pidOpfs'].read(file, HEAPU8.subarray(start, start + size), offset);
});

EM_JS(int, pid_opfs_write, (int file, const void *data, int size, double offset), {
    const start = data >>> 0;
    return Module['pidOpfs'].write(file, HEAPU8.subarray(start, start + size), offset);
});

EM_JS(int, pid_opfs_truncate, (int file, double size), {
    return Module['pidOpfs'].truncate(file, size);
});

EM_JS(int, pid_opfs_flush, (int file), {
    return Module['pidOpfs'].flush(file);
});

EM_JS(double, pid_opfs_size, (int file), {
    return Module['pidOpfs'].size(file);
});

typedef struct {
    sqlite3_file base;
    int file;
    int lock;
    int read_only;
} OpfsFile;

/* The worker holds exclusive OPFS handles and the origin's Web Lock.
   Reject a second live SQLite handle to the same file within the worker,
   so the lock state here only needs to track this connection. */
static unsigned char opened[FILE_COUNT];

static int file_id(const char *path) {
    if (path && strcmp(path, database_path) == 0) return DATABASE_FILE;
    if (path && strcmp(path, journal_path) == 0) return JOURNAL_FILE;
    return -1;
}

static int opfs_close(sqlite3_file *file) {
    opened[((OpfsFile *)file)->file] = 0;
    return SQLITE_OK;
}

static int opfs_read(sqlite3_file *file, void *data, int size, sqlite3_int64 offset) {
    if (size < 0 || offset < 0 || offset > max_offset - size) return SQLITE_IOERR_READ;
    const int id = ((OpfsFile *)file)->file;
    unsigned char *out = data;
    while (size > 0) {
        const int got = pid_opfs_read(id, out, size, (double)offset);
        if (got < 0 || got > size) return SQLITE_IOERR_READ;
        if (got == 0) {
            const double length = pid_opfs_size(id);
            if (length < 0 || (double)offset < length) return SQLITE_IOERR_READ;
            memset(out, 0, (size_t)size);
            return SQLITE_IOERR_SHORT_READ;
        }
        out += got;
        offset += got;
        size -= got;
    }
    return SQLITE_OK;
}

static int opfs_write(sqlite3_file *file, const void *data, int size, sqlite3_int64 offset) {
    const OpfsFile *opfs = (OpfsFile *)file;
    if (opfs->read_only) return SQLITE_READONLY;
    if (size < 0 || offset < 0 || offset > max_offset - size) return SQLITE_IOERR_WRITE;
    const unsigned char *in = data;
    while (size > 0) {
        const int wrote = pid_opfs_write(opfs->file, in, size, (double)offset);
        if (wrote == OPFS_QUOTA_EXCEEDED) return opfs_full();
        if (wrote <= 0 || wrote > size) return SQLITE_IOERR_WRITE;
        in += wrote;
        offset += wrote;
        size -= wrote;
    }
    return SQLITE_OK;
}

static int opfs_truncate(sqlite3_file *file, sqlite3_int64 size) {
    const OpfsFile *opfs = (OpfsFile *)file;
    if (opfs->read_only) return SQLITE_READONLY;
    if (size < 0 || size > max_offset) return SQLITE_IOERR_TRUNCATE;
    const int result = pid_opfs_truncate(opfs->file, (double)size);
    if (result == OPFS_QUOTA_EXCEEDED) return opfs_full();
    return result == 0 ? SQLITE_OK : SQLITE_IOERR_TRUNCATE;
}

static int opfs_sync(sqlite3_file *file, int flags) {
    (void)flags;
    return pid_opfs_flush(((OpfsFile *)file)->file) == 0 ? SQLITE_OK : SQLITE_IOERR_FSYNC;
}

static int opfs_size(sqlite3_file *file, sqlite3_int64 *size) {
    const double length = pid_opfs_size(((OpfsFile *)file)->file);
    if (length < 0 || length > (double)max_offset) return SQLITE_IOERR_FSTAT;
    *size = (sqlite3_int64)length;
    return SQLITE_OK;
}

static int opfs_lock(sqlite3_file *file, int lock) {
    OpfsFile *opfs = (OpfsFile *)file;
    if (opfs->lock < lock) opfs->lock = lock;
    return SQLITE_OK;
}

static int opfs_unlock(sqlite3_file *file, int lock) {
    OpfsFile *opfs = (OpfsFile *)file;
    if (opfs->lock > lock) opfs->lock = lock;
    return SQLITE_OK;
}

static int opfs_reserved_lock(sqlite3_file *file, int *reserved) {
    *reserved = ((OpfsFile *)file)->lock >= SQLITE_LOCK_RESERVED;
    return SQLITE_OK;
}

static int opfs_file_control(sqlite3_file *file, int op, void *arg) {
    if (op != SQLITE_FCNTL_LOCKSTATE) return SQLITE_NOTFOUND;
    *(int *)arg = ((OpfsFile *)file)->lock;
    return SQLITE_OK;
}

static int opfs_sector_size(sqlite3_file *file) {
    (void)file;
    return 4096;
}

static int opfs_device_characteristics(sqlite3_file *file) {
    (void)file;
    return 0;
}

static const sqlite3_io_methods opfs_methods = {
    .iVersion = 1,
    .xClose = opfs_close,
    .xRead = opfs_read,
    .xWrite = opfs_write,
    .xTruncate = opfs_truncate,
    .xSync = opfs_sync,
    .xFileSize = opfs_size,
    .xLock = opfs_lock,
    .xUnlock = opfs_unlock,
    .xCheckReservedLock = opfs_reserved_lock,
    .xFileControl = opfs_file_control,
    .xSectorSize = opfs_sector_size,
    .xDeviceCharacteristics = opfs_device_characteristics,
};

static int opfs_open(sqlite3_vfs *vfs, const char *path, sqlite3_file *file, int flags, int *out_flags) {
    (void)vfs;
    OpfsFile *opfs = (OpfsFile *)file;
    memset(opfs, 0, sizeof(*opfs));
    const int id = file_id(path);
    if (id < 0 || (flags & SQLITE_OPEN_DELETEONCLOSE)) return SQLITE_CANTOPEN;
    const int kind = id == DATABASE_FILE ? SQLITE_OPEN_MAIN_DB : SQLITE_OPEN_MAIN_JOURNAL;
    if (!(flags & kind)) return SQLITE_CANTOPEN;
    if (opened[id]) return SQLITE_BUSY;

    const double length = pid_opfs_size(id);
    if (length < 0) return SQLITE_CANTOPEN;
    const int exists = id == DATABASE_FILE || length > 0;
    if (!exists && !(flags & SQLITE_OPEN_CREATE)) return SQLITE_CANTOPEN;
    if (exists && (flags & SQLITE_OPEN_EXCLUSIVE)) return SQLITE_CANTOPEN;

    opened[id] = 1;
    opfs->file = id;
    opfs->read_only = (flags & SQLITE_OPEN_READONLY) != 0;
    opfs->base.pMethods = &opfs_methods;
    if (out_flags) *out_flags = flags;
    return SQLITE_OK;
}

static int opfs_delete(sqlite3_vfs *vfs, const char *path, int sync_dir) {
    (void)vfs;
    (void)sync_dir;
    const int id = file_id(path);
    if (id < 0) return SQLITE_IOERR_DELETE_NOENT;
    if (id != JOURNAL_FILE || opened[id]) return SQLITE_IOERR_DELETE;
    /* The journal's physical entry stays available for synchronous xOpen. */
    if (pid_opfs_truncate(id, 0) != 0 || pid_opfs_flush(id) != 0) return SQLITE_IOERR_DELETE;
    return SQLITE_OK;
}

static int opfs_access(sqlite3_vfs *vfs, const char *path, int flags, int *out) {
    (void)vfs;
    (void)flags;
    const int id = file_id(path);
    *out = 0;
    if (id < 0) return SQLITE_OK;
    const double length = pid_opfs_size(id);
    if (length < 0) return SQLITE_IOERR_ACCESS;
    *out = id == DATABASE_FILE || length > 0;
    return SQLITE_OK;
}

static int opfs_full_path(sqlite3_vfs *vfs, const char *path, int size, char *out) {
    (void)vfs;
    if (file_id(path) < 0) return SQLITE_CANTOPEN;
    const size_t length = strlen(path) + 1;
    if (size <= 0 || length > (size_t)size) return SQLITE_CANTOPEN;
    memcpy(out, path, length);
    return SQLITE_OK;
}

static int opfs_randomness(sqlite3_vfs *vfs, int size, char *out) {
    sqlite3_vfs *base = vfs->pAppData;
    return base->xRandomness(base, size, out);
}

static int opfs_sleep(sqlite3_vfs *vfs, int microseconds) {
    sqlite3_vfs *base = vfs->pAppData;
    return base->xSleep(base, microseconds);
}

static int opfs_time(sqlite3_vfs *vfs, double *out) {
    sqlite3_vfs *base = vfs->pAppData;
    return base->xCurrentTime(base, out);
}

static int opfs_time64(sqlite3_vfs *vfs, sqlite3_int64 *out) {
    sqlite3_vfs *base = vfs->pAppData;
    if (base->iVersion >= 2 && base->xCurrentTimeInt64) return base->xCurrentTimeInt64(base, out);
    double now;
    const int result = base->xCurrentTime(base, &now);
    if (result == SQLITE_OK) *out = (sqlite3_int64)(now * 86400000.0);
    return result;
}

static sqlite3_vfs opfs_vfs = {
    .iVersion = 2,
    .szOsFile = sizeof(OpfsFile),
    .mxPathname = 64,
    .zName = PID_OPFS_VFS,
    .xOpen = opfs_open,
    .xDelete = opfs_delete,
    .xAccess = opfs_access,
    .xFullPathname = opfs_full_path,
    .xRandomness = opfs_randomness,
    .xSleep = opfs_sleep,
    .xCurrentTime = opfs_time,
    .xCurrentTimeInt64 = opfs_time64,
};

int pid_opfs_register(void) {
    if (sqlite3_vfs_find(opfs_vfs.zName) == &opfs_vfs) return SQLITE_OK;
    opfs_vfs.pAppData = sqlite3_vfs_find(NULL);
    if (!opfs_vfs.pAppData) return SQLITE_ERROR;
    return sqlite3_vfs_register(&opfs_vfs, 0);
}
