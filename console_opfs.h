#ifndef PID_WEB_OPFS_H
#define PID_WEB_OPFS_H

#define PID_OPFS_VFS "pid-opfs"
#define PID_OPFS_PATH "/pid-cache.sqlite"

#ifdef __cplusplus
extern "C" {
#endif
int pid_opfs_register(void);
int pid_opfs_take_quota_exceeded(void);
#ifdef __cplusplus
}
#endif

#endif
